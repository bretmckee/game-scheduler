# Copyright 2025-2026 Bret McKee
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in all
# copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.


"""Unit tests for editor saves of the ordered participant list."""

import datetime
import hashlib
import uuid
from unittest.mock import ANY, AsyncMock, MagicMock, call, patch

import pytest
from sqlalchemy.dialects import postgresql

from services.api.services import games as games_service
from services.api.services import participant_resolver as resolver_module
from shared.models import game as game_model
from shared.models import participant as participant_model
from shared.models import user as user_model
from shared.models.participant import ParticipantType
from shared.models.signup_method import SignupMethod
from shared.schemas import game as game_schemas
from shared.utils.participant_ordering import HOST_OFFSET_US, STEP_US, TIER_US

NOW_US = 1_800_000_000_000_000
SECOND_US = 1_000_000


def _existing(row: participant_model.GameParticipant) -> game_schemas.ExistingParticipantItem:
    return game_schemas.ExistingParticipantItem(participant_id=row.id)


def _mention(text: str) -> game_schemas.MentionParticipantItem:
    return game_schemas.MentionParticipantItem(mention=text)


def _row(
    game_id: str,
    sort_key: int | None,
    *,
    position_type: ParticipantType = ParticipantType.SELF_ADDED,
    user: user_model.User | None = None,
    display_name: str | None = None,
    is_selected: bool = False,
) -> participant_model.GameParticipant:
    if user is None and display_name is None:
        user = user_model.User(id=str(uuid.uuid4()), discord_id=str(uuid.uuid4().int)[:18])
    row = participant_model.GameParticipant(
        id=str(uuid.uuid4()),
        game_session_id=game_id,
        user_id=user.id if user else None,
        display_name=display_name,
        position_type=position_type,
        position=0,
        sort_key=sort_key,
        is_selected=is_selected,
    )
    row.user = user
    return row


def _game(
    sample_guild,
    sample_channel,
    sample_user,
    signup_method: SignupMethod = SignupMethod.SELF_SIGNUP,
    max_players: int = 10,
) -> game_model.GameSession:
    game = game_model.GameSession(
        id=str(uuid.uuid4()),
        title="Edit Game",
        scheduled_at=datetime.datetime.now(datetime.UTC).replace(tzinfo=None),
        guild_id=sample_guild.id,
        channel_id=sample_channel.id,
        host_id=sample_user.id,
        max_players=max_players,
        status="SCHEDULED",
        signup_method=signup_method.value,
        participants=[],
    )
    game.guild = sample_guild
    game.channel = sample_channel
    game.host = sample_user
    return game


def _placeholder_resolution(mentions):
    return (
        [{"type": "placeholder", "display_name": m, "original_input": m} for m in mentions],
        [],
    )


@pytest.fixture
def now_us():
    """Pin the database clock read by editor saves."""
    with patch.object(
        games_service, "database_now_us", new=AsyncMock(return_value=NOW_US)
    ) as mock_now:
        yield mock_now


@pytest.fixture
def placeholder_resolver(mock_participant_resolver):
    """Resolve every typed-in mention to a placeholder of the same name."""
    mock_participant_resolver.resolve_initial_participants.side_effect = (
        lambda _guild_id, mentions: _placeholder_resolution(mentions)
    )
    return mock_participant_resolver


def _draw(seed: int, *labels: object) -> int:
    """Deterministic pseudo-random integer for property-test case generation."""
    digest = hashlib.blake2b(repr((seed, *labels)).encode(), digest_size=8).digest()
    return int.from_bytes(digest, "big")


def _longest_increasing_run(values: list[int]) -> int:
    """Length of the longest strictly increasing subsequence (independent oracle)."""
    best = [1] * len(values)
    for i in range(len(values)):
        for j in range(i):
            if values[j] < values[i]:
                best[i] = max(best[i], best[j] + 1)
    return max(best, default=0)


def _key_order(game: game_model.GameSession) -> list[participant_model.GameParticipant]:
    return sorted(game.participants, key=lambda p: p.sort_key)


def _executed_sql(mock_db) -> list[str]:
    return [str(c.args[0]) for c in mock_db.execute.call_args_list]


# lock_game_row


@pytest.mark.asyncio
async def test_lock_game_row_selects_game_row_for_update(mock_db):
    """The lock is a SELECT ... FOR UPDATE on the one game row."""
    await games_service.lock_game_row(mock_db, "game-123")

    mock_db.execute.assert_awaited_once()
    stmt = mock_db.execute.await_args.args[0]
    compiled = stmt.compile(dialect=postgresql.dialect())
    assert "FOR UPDATE" in str(compiled)
    assert "game_sessions" in str(compiled)
    assert list(compiled.params.values()) == ["game-123"]


@pytest.mark.asyncio
async def test_update_game_locks_row_before_loading_participants(game_service, mock_db):
    """A save carrying participants locks the game row before reading the game."""
    order = MagicMock()
    with (
        patch.object(games_service, "lock_game_row", new=AsyncMock()) as mock_lock,
        patch.object(game_service, "get_game", new=AsyncMock(return_value=None)) as mock_get,
    ):
        order.attach_mock(mock_lock, "lock")
        order.attach_mock(mock_get, "get_game")
        with pytest.raises(ValueError, match="Game not found"):
            await game_service.update_game(
                game_id="game-123",
                update_data=game_schemas.GameUpdateRequest(participants=[]),
                current_user=MagicMock(),
                role_service=AsyncMock(),
            )

    mock_lock.assert_awaited_once_with(mock_db, "game-123")
    mock_get.assert_awaited_once_with("game-123")
    assert order.mock_calls == [call.lock(mock_db, "game-123"), call.get_game("game-123")]


@pytest.mark.asyncio
async def test_update_game_without_participants_takes_no_lock(game_service):
    """Saves that do not touch the participant list do not lock the row."""
    with (
        patch.object(games_service, "lock_game_row", new=AsyncMock()) as mock_lock,
        patch.object(game_service, "get_game", new=AsyncMock(return_value=None)),
        pytest.raises(ValueError, match="Game not found"),
    ):
        await game_service.update_game(
            game_id="game-123",
            update_data=game_schemas.GameUpdateRequest(title="New"),
            current_user=MagicMock(),
            role_service=AsyncMock(),
        )

    mock_lock.assert_not_awaited()


# Ordering


@pytest.mark.asyncio
@pytest.mark.parametrize("seed", range(25))
async def test_saved_order_equals_submitted_order_then_untouched_rows(
    seed,
    game_service,
    mock_db,
    now_us,
    placeholder_resolver,
    sample_guild,
    sample_channel,
    sample_user,
):
    """WYSIWYG: key order is the submitted order, then rows absent from the payload.

    Existing rows span the host, role, and self-signup tiers; typed-in names
    are inserted at random positions; rows that joined after the editor loaded
    are absent from the payload and must stay below everything submitted.
    Keys are a second apart, so there is always room to place a row and only
    rows outside a longest in-order run may be re-keyed.
    """
    game = _game(sample_guild, sample_channel, sample_user, SignupMethod.ROLE_BASED)
    keys = sorted(
        [NOW_US - HOST_OFFSET_US + i * SECOND_US for i in range(3)]
        + [NOW_US - 3 * TIER_US + i * SECOND_US for i in range(3)]
        + [NOW_US - 3600 * SECOND_US + i * SECOND_US for i in range(4)]
    )
    existing = [_row(game.id, k) for k in keys]
    untouched = [
        _row(game.id, NOW_US - 10 * SECOND_US),
        _row(game.id, NOW_US - 5 * SECOND_US),
    ]
    game.participants = [*existing, *untouched]

    submitted: list[object] = sorted(
        existing, key=lambda r: _draw(seed, "order", keys.index(r.sort_key))
    )
    for name in ("New A", "New B", "New C"):
        submitted.insert(_draw(seed, "insert", name) % (len(submitted) + 1), name)
    payload = [
        _mention(entry) if isinstance(entry, str) else _existing(entry) for entry in submitted
    ]
    submitted_keys = [entry.sort_key for entry in submitted if not isinstance(entry, str)]

    await game_service._update_prefilled_participants(game, payload)

    final = _key_order(game)
    expected_labels = [entry if isinstance(entry, str) else entry.id for entry in submitted] + [
        u.id for u in untouched
    ]
    actual_labels = [p.display_name if p.user is None else p.id for p in final]
    assert actual_labels == expected_labels
    assert len({p.sort_key for p in game.participants}) == len(game.participants)
    rekeyed = [r for r, original in zip(existing, keys, strict=True) if r.sort_key != original]
    assert len(rekeyed) == len(existing) - _longest_increasing_run(submitted_keys)


@pytest.mark.asyncio
async def test_unchanged_order_writes_no_keys(
    game_service, mock_db, now_us, sample_guild, sample_channel, sample_user
):
    """A save that neither reorders nor adds rows reads no clock and writes no keys."""
    game = _game(sample_guild, sample_channel, sample_user)
    rows = [_row(game.id, NOW_US - i * SECOND_US) for i in (30, 20, 10)]
    game.participants = list(rows)

    await game_service._update_prefilled_participants(game, [_existing(r) for r in rows])

    assert [r.sort_key for r in rows] == [
        NOW_US - 30 * SECOND_US,
        NOW_US - 20 * SECOND_US,
        NOW_US - 10 * SECOND_US,
    ]
    now_us.assert_not_awaited()
    assert not any("SET CONSTRAINTS" in sql for sql in _executed_sql(mock_db))


@pytest.mark.asyncio
async def test_moving_rows_defers_unique_key_check(
    game_service, mock_db, now_us, sample_guild, sample_channel, sample_user
):
    """Re-keying existing rows defers unique_game_sort_key so swaps and nudges commit."""
    game = _game(sample_guild, sample_channel, sample_user)
    first, second = _row(game.id, NOW_US - 20), _row(game.id, NOW_US - 10)
    game.participants = [first, second]

    await game_service._update_prefilled_participants(game, [_existing(second), _existing(first)])

    assert "SET CONSTRAINTS unique_game_sort_key DEFERRED" in _executed_sql(mock_db)
    assert second.sort_key < first.sort_key


@pytest.mark.asyncio
async def test_drag_to_top_lands_in_host_tier(
    game_service, mock_db, now_us, sample_guild, sample_channel, sample_user
):
    """Dropping a self-signup row at position #1 keys it at the top of the host tier."""
    game = _game(sample_guild, sample_channel, sample_user)
    first = _row(game.id, NOW_US - 100 * SECOND_US)
    second = _row(game.id, NOW_US - 80 * SECOND_US)
    dragged = _row(game.id, NOW_US - 50 * SECOND_US)
    game.participants = [first, second, dragged]

    await game_service._update_prefilled_participants(
        game, [_existing(dragged), _existing(first), _existing(second)]
    )

    assert dragged.sort_key == NOW_US - HOST_OFFSET_US
    assert (first.sort_key, second.sort_key) == (NOW_US - 100 * SECOND_US, NOW_US - 80 * SECOND_US)
    assert dragged.position_type == ParticipantType.SELF_ADDED


@pytest.mark.asyncio
async def test_drag_to_bottom_is_capped_at_database_now(
    game_service, mock_db, now_us, sample_guild, sample_channel, sample_user
):
    """A bottom drop never lands in the future, so a later joiner sorts below it."""
    game = _game(sample_guild, sample_channel, sample_user)
    dragged = _row(game.id, NOW_US - 500)
    last = _row(game.id, NOW_US - 100)
    game.participants = [dragged, last]

    await game_service._update_prefilled_participants(game, [_existing(last), _existing(dragged)])

    assert dragged.sort_key == NOW_US
    assert last.sort_key == NOW_US - 100


@pytest.mark.asyncio
async def test_typed_in_name_at_bottom_stays_at_bottom(
    game_service, mock_db, now_us, placeholder_resolver, sample_guild, sample_channel, sample_user
):
    """A new typed-in name placed last keys at most now and keeps HOST_ADDED origin."""
    game = _game(sample_guild, sample_channel, sample_user)
    rows = [_row(game.id, NOW_US - 30 * SECOND_US), _row(game.id, NOW_US - 20 * SECOND_US)]
    game.participants = list(rows)

    await game_service._update_prefilled_participants(
        game, [_existing(rows[0]), _existing(rows[1]), _mention("Bookmark")]
    )

    bookmark = next(p for p in game.participants if p.display_name == "Bookmark")
    assert bookmark.sort_key == NOW_US - 20 * SECOND_US + STEP_US
    assert bookmark.sort_key <= NOW_US
    assert bookmark.position_type == ParticipantType.HOST_ADDED
    assert [p.display_name for p in _key_order(game)][-1] == "Bookmark"
    mock_db.add.assert_called_once_with(bookmark)


@pytest.mark.asyncio
async def test_unknown_ids_are_ignored(
    game_service, mock_db, now_us, sample_guild, sample_channel, sample_user
):
    """An id that is not a participant of this game is skipped without error."""
    game = _game(sample_guild, sample_channel, sample_user)
    first, second = _row(game.id, NOW_US - 20), _row(game.id, NOW_US - 10)
    game.participants = [first, second]

    await game_service._update_prefilled_participants(
        game,
        [
            _existing(second),
            game_schemas.ExistingParticipantItem(participant_id=str(uuid.uuid4())),
            _existing(first),
        ],
    )

    assert _key_order(game) == [second, first]
    assert len(game.participants) == 2


@pytest.mark.asyncio
async def test_rows_absent_from_payload_keep_their_keys(
    game_service, mock_db, now_us, sample_guild, sample_channel, sample_user
):
    """Omission is not removal: an absent row is neither deleted nor re-keyed."""
    game = _game(sample_guild, sample_channel, sample_user)
    first, second = _row(game.id, NOW_US - 30), _row(game.id, NOW_US - 20)
    absent = _row(game.id, NOW_US - 10, position_type=ParticipantType.HOST_ADDED)
    game.participants = [first, second, absent]

    await game_service._update_prefilled_participants(game, [_existing(second), _existing(first)])

    assert absent.sort_key == NOW_US - 10
    assert absent.position_type == ParticipantType.HOST_ADDED
    mock_db.delete.assert_not_called()


@pytest.mark.asyncio
async def test_legacy_position_written_as_submitted_index(
    game_service, mock_db, now_us, sample_guild, sample_channel, sample_user
):
    """Until the position column is dropped, it mirrors the 1-based submitted index."""
    game = _game(sample_guild, sample_channel, sample_user)
    rows = [_row(game.id, NOW_US - i) for i in (30, 20, 10)]
    game.participants = list(rows)

    await game_service._update_prefilled_participants(
        game, [_existing(rows[2]), _existing(rows[0]), _existing(rows[1])]
    )

    assert [rows[2].position, rows[0].position, rows[1].position] == [1, 2, 3]


# Origin type is never changed by a drag


@pytest.mark.asyncio
async def test_role_based_drag_keeps_role_matched_type(
    game_service, mock_db, now_us, sample_guild, sample_channel, sample_user
):
    """Dragging a role-matched row below a self-signup row moves it without re-typing it."""
    game = _game(sample_guild, sample_channel, sample_user, SignupMethod.ROLE_BASED)
    role_row = _row(game.id, NOW_US - 2 * TIER_US, position_type=ParticipantType.ROLE_MATCHED)
    self_row = _row(game.id, NOW_US - 10 * SECOND_US)
    game.participants = [role_row, self_row]

    await game_service._update_prefilled_participants(
        game, [_existing(self_row), _existing(role_row)]
    )

    assert role_row.position_type == ParticipantType.ROLE_MATCHED
    assert _key_order(game) == [self_row, role_row]


# Waitlist-mode selection


def _waitlist_game(sample_guild, sample_channel, sample_user):
    game = _game(
        sample_guild,
        sample_channel,
        sample_user,
        SignupMethod.HOST_SELECTED_WITH_WAITLIST,
        max_players=2,
    )
    host_one = _row(
        game.id,
        NOW_US - HOST_OFFSET_US,
        position_type=ParticipantType.HOST_ADDED,
        is_selected=True,
    )
    host_two = _row(
        game.id,
        NOW_US - HOST_OFFSET_US + SECOND_US,
        position_type=ParticipantType.HOST_ADDED,
        is_selected=True,
    )
    wait_one = _row(game.id, NOW_US - 20 * SECOND_US)
    wait_two = _row(game.id, NOW_US - 10 * SECOND_US)
    game.participants = [host_one, host_two, wait_one, wait_two]
    return game, host_one, host_two, wait_one, wait_two


@pytest.mark.asyncio
async def test_drag_within_waitlist_never_changes_confirmed_set(
    game_service, mock_db, now_us, sample_guild, sample_channel, sample_user
):
    """Reordering the waitlist re-keys rows but leaves every selection flag and type alone."""
    game, host_one, host_two, wait_one, wait_two = _waitlist_game(
        sample_guild, sample_channel, sample_user
    )

    await game_service._update_prefilled_participants(
        game,
        game_schemas.ParticipantSelection(
            confirmed=[_existing(host_one), _existing(host_two)],
            waitlist=[_existing(wait_two), _existing(wait_one)],
        ),
    )

    assert [p.is_selected for p in (host_one, host_two, wait_one, wait_two)] == [
        True,
        True,
        False,
        False,
    ]
    assert wait_one.position_type == ParticipantType.SELF_ADDED
    assert wait_two.position_type == ParticipantType.SELF_ADDED
    assert _key_order(game) == [host_one, host_two, wait_two, wait_one]


@pytest.mark.asyncio
async def test_deselect_clears_flag_and_leaves_type(
    game_service, mock_db, now_us, sample_guild, sample_channel, sample_user
):
    """Moving a host-added row to the waitlist deselects it; its origin type is unchanged."""
    game, host_one, host_two, wait_one, wait_two = _waitlist_game(
        sample_guild, sample_channel, sample_user
    )

    await game_service._update_prefilled_participants(
        game,
        game_schemas.ParticipantSelection(
            confirmed=[_existing(host_one)],
            waitlist=[_existing(host_two), _existing(wait_one), _existing(wait_two)],
        ),
    )

    assert host_two.is_selected is False
    assert host_two.position_type == ParticipantType.HOST_ADDED


@pytest.mark.asyncio
async def test_select_from_waitlist_sets_flag(
    game_service, mock_db, now_us, sample_guild, sample_channel, sample_user
):
    """Moving a waitlisted row into the confirmed list selects it.

    Until readers partition by ``is_selected`` (Phase 5) the row is also given
    the legacy HOST_ADDED type that the old partition treats as selected.
    """
    game, host_one, host_two, wait_one, wait_two = _waitlist_game(
        sample_guild, sample_channel, sample_user
    )

    await game_service._update_prefilled_participants(
        game,
        game_schemas.ParticipantSelection(
            confirmed=[_existing(host_one), _existing(wait_one)],
            waitlist=[_existing(host_two), _existing(wait_two)],
        ),
    )

    assert wait_one.is_selected is True
    assert host_two.is_selected is False
    assert wait_one.position_type == ParticipantType.HOST_ADDED
    assert _key_order(game) == [host_one, wait_one, host_two, wait_two]


@pytest.mark.asyncio
async def test_new_mention_in_confirmed_list_is_selected(
    game_service, mock_db, now_us, placeholder_resolver, sample_guild, sample_channel, sample_user
):
    """A typed-in name in the confirmed list is created selected; in the waitlist, not."""
    game, host_one, host_two, wait_one, wait_two = _waitlist_game(
        sample_guild, sample_channel, sample_user
    )

    await game_service._update_prefilled_participants(
        game,
        game_schemas.ParticipantSelection(
            confirmed=[_existing(host_one), _existing(host_two), _mention("Picked")],
            waitlist=[_existing(wait_one), _existing(wait_two), _mention("Maybe")],
        ),
    )

    by_name = {p.display_name: p for p in game.participants if p.display_name}
    assert by_name["Picked"].is_selected is True
    assert by_name["Maybe"].is_selected is False


@pytest.mark.asyncio
async def test_plain_list_on_waitlist_game_leaves_selection(
    game_service, mock_db, now_us, sample_guild, sample_channel, sample_user
):
    """A plain ordered list reorders a waitlist-mode game without touching selection."""
    game, host_one, host_two, wait_one, wait_two = _waitlist_game(
        sample_guild, sample_channel, sample_user
    )

    await game_service._update_prefilled_participants(
        game, [_existing(wait_one), _existing(host_one), _existing(host_two), _existing(wait_two)]
    )

    assert [p.is_selected for p in (host_one, host_two, wait_one, wait_two)] == [
        True,
        True,
        False,
        False,
    ]
    assert wait_one.position_type == ParticipantType.SELF_ADDED


@pytest.mark.asyncio
async def test_selection_payload_on_other_game_only_orders(
    game_service, mock_db, now_us, sample_guild, sample_channel, sample_user
):
    """Outside waitlist mode, confirmed then waitlist is just the order; flags are untouched."""
    game = _game(sample_guild, sample_channel, sample_user, SignupMethod.HOST_SELECTED)
    first, second = _row(game.id, NOW_US - 20), _row(game.id, NOW_US - 10)
    game.participants = [first, second]

    await game_service._update_prefilled_participants(
        game,
        game_schemas.ParticipantSelection(
            confirmed=[_existing(second)], waitlist=[_existing(first)]
        ),
    )

    assert _key_order(game) == [second, first]
    assert first.is_selected is False
    assert second.is_selected is False
    assert second.position_type == ParticipantType.SELF_ADDED


# Mentions


@pytest.mark.asyncio
async def test_mention_of_seated_user_adopts_and_places_their_row(
    game_service,
    mock_db,
    mock_participant_resolver,
    now_us,
    sample_guild,
    sample_channel,
    sample_user,
):
    """A typed mention of a seated user moves their row there as host-added; no second row."""
    game = _game(sample_guild, sample_channel, sample_user)
    seated_user = user_model.User(id=str(uuid.uuid4()), discord_id="999888777666555444")
    first = _row(game.id, NOW_US - 30 * SECOND_US)
    seated = _row(game.id, NOW_US - 10 * SECOND_US, user=seated_user)
    game.participants = [first, seated]
    mock_participant_resolver.resolve_initial_participants.return_value = (
        [
            {
                "type": "discord",
                "discord_id": "999888777666555444",
                "original_input": "<@999888777666555444>",
            }
        ],
        [],
    )

    await game_service._update_prefilled_participants(
        game, [_mention("<@999888777666555444>"), _existing(first), _existing(seated)]
    )

    mock_participant_resolver.resolve_initial_participants.assert_awaited_once_with(
        "123456789", ["<@999888777666555444>"]
    )
    mock_db.add.assert_not_called()
    mock_participant_resolver.ensure_user_exists.assert_not_awaited()
    assert seated.position_type == ParticipantType.HOST_ADDED
    assert _key_order(game) == [seated, first]
    assert len(game.participants) == 2


@pytest.mark.asyncio
async def test_new_discord_mention_creates_row_and_schedules_join_notification(
    game_service,
    mock_db,
    mock_participant_resolver,
    now_us,
    sample_guild,
    sample_channel,
    sample_user,
):
    """A brand-new @mention gets a host-added row and a join notification."""
    game = _game(sample_guild, sample_channel, sample_user, SignupMethod.HOST_SELECTED)
    new_user = user_model.User(id=str(uuid.uuid4()), discord_id="111222333444555666")
    mock_participant_resolver.resolve_initial_participants.return_value = (
        [
            {
                "type": "discord",
                "discord_id": "111222333444555666",
                "original_input": "<@111222333444555666>",
            }
        ],
        [],
    )
    mock_participant_resolver.ensure_user_exists = AsyncMock(return_value=new_user)

    with patch(
        "services.api.services.games.schedule_join_notification", new_callable=AsyncMock
    ) as mock_schedule:
        await game_service._update_prefilled_participants(game, [_mention("<@111222333444555666>")])

    created = mock_db.add.call_args.args[0]
    assert created.user_id == new_user.id
    assert created.position_type == ParticipantType.HOST_ADDED
    assert created.sort_key == NOW_US - HOST_OFFSET_US
    assert game.participants == [created]
    mock_schedule.assert_awaited_once_with(
        db=mock_db,
        game_id=game.id,
        participant_id=ANY,
        game_scheduled_at=game.scheduled_at,
        delay_seconds=60,
    )


@pytest.mark.asyncio
async def test_seated_placeholder_and_other_user_do_not_block_new_mention(
    game_service,
    mock_db,
    mock_participant_resolver,
    now_us,
    sample_guild,
    sample_channel,
    sample_user,
):
    """Only the given user's own seat is adopted; other seats never absorb a mention.

    The new row is the only one scheduled for a join notification -- the
    already-seated rows were notified when they first sat down.
    """
    game = _game(sample_guild, sample_channel, sample_user)
    placeholder = _row(game.id, NOW_US - 30, display_name="Seat Holder")
    other = _row(game.id, NOW_US - 20)
    game.participants = [placeholder, other]
    new_user = user_model.User(id=str(uuid.uuid4()), discord_id="111222333444555666")
    mock_participant_resolver.resolve_initial_participants.return_value = (
        [{"type": "discord", "discord_id": new_user.discord_id, "original_input": "@free"}],
        [],
    )
    mock_participant_resolver.ensure_user_exists = AsyncMock(return_value=new_user)

    with patch(
        "services.api.services.games.schedule_join_notification", new_callable=AsyncMock
    ) as mock_schedule:
        await game_service._update_prefilled_participants(
            game, [_existing(placeholder), _existing(other), _mention("@free")]
        )

    created = mock_db.add.call_args.args[0]
    assert created.user_id == new_user.id
    assert placeholder.display_name == "Seat Holder"
    assert other.position_type == ParticipantType.SELF_ADDED
    assert _key_order(game) == [placeholder, other, created]
    mock_schedule.assert_awaited_once_with(
        db=mock_db,
        game_id=game.id,
        participant_id=created.id,
        game_scheduled_at=game.scheduled_at,
        delay_seconds=60,
    )


@pytest.mark.asyncio
async def test_unresolvable_mention_rejects_without_mutating(
    game_service,
    mock_db,
    mock_participant_resolver,
    now_us,
    sample_guild,
    sample_channel,
    sample_user,
):
    """An unresolvable mention raises before any row is moved or added."""
    game = _game(sample_guild, sample_channel, sample_user)
    first, second = _row(game.id, NOW_US - 20), _row(game.id, NOW_US - 10)
    game.participants = [first, second]
    error = {"input": "@nobody", "reason": "User not found", "suggestions": []}
    mock_participant_resolver.resolve_initial_participants.return_value = ([], [error])

    with pytest.raises(resolver_module.ValidationError) as exc_info:
        await game_service._update_prefilled_participants(
            game, [_existing(second), _mention("@nobody"), _existing(first)]
        )

    assert exc_info.value.invalid_mentions == [error]
    assert (first.sort_key, second.sort_key) == (NOW_US - 20, NOW_US - 10)
    mock_db.add.assert_not_called()


@pytest.mark.asyncio
async def test_same_user_mentioned_twice_rejected(
    game_service,
    mock_db,
    mock_participant_resolver,
    now_us,
    sample_guild,
    sample_channel,
    sample_user,
):
    """Two mentions resolving to one Discord user are a validation error."""
    game = _game(sample_guild, sample_channel, sample_user)
    resolved = {"type": "discord", "discord_id": "111222333444555666", "original_input": "@a"}
    mock_participant_resolver.resolve_initial_participants.return_value = (
        [resolved, {**resolved, "original_input": "@b"}],
        [],
    )

    with pytest.raises(resolver_module.ValidationError) as exc_info:
        await game_service._update_prefilled_participants(game, [_mention("@a"), _mention("@b")])

    assert [e["input"] for e in exc_info.value.invalid_mentions] == ["@b"]
    mock_db.add.assert_not_called()


# update_game end to end


@pytest.mark.asyncio
async def test_update_game_applies_ordered_payload(
    game_service, mock_db, now_us, sample_guild, sample_channel, sample_user
):
    """update_game routes the parsed ordered payload into the editor save."""
    game = _game(sample_guild, sample_channel, sample_user)
    first, second = _row(game.id, NOW_US - 20), _row(game.id, NOW_US - 10)
    game.participants = [first, second]

    with (
        patch.object(games_service, "lock_game_row", new=AsyncMock()),
        patch.object(game_service, "get_game", new=AsyncMock(return_value=game)),
        patch("services.api.dependencies.permissions.can_manage_game", return_value=True),
    ):
        await game_service.update_game(
            game_id=game.id,
            update_data=game_schemas.GameUpdateRequest(
                participants=[{"participant_id": second.id}, {"participant_id": first.id}]
            ),
            current_user=MagicMock(),
            role_service=AsyncMock(),
        )

    assert second.sort_key < first.sort_key
