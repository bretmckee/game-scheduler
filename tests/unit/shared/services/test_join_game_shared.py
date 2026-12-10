# Copyright 2026 Bret McKee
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


"""Tests for the shared button-join core."""

import datetime
from collections.abc import Iterator
from unittest.mock import AsyncMock, MagicMock, call, patch

import pytest
from sqlalchemy.exc import IntegrityError

from shared.models.participant import UNPOSITIONED_SENTINEL, GameParticipant, ParticipantType
from shared.models.signup_method import SignupMethod
from shared.models.user import User
from shared.services.join_game import MAX_JOIN_ATTEMPTS, database_now_us, join_participant
from shared.utils.participant_ordering import role_offset

NOW_US = 1_800_000_000_000_000
GAME_ID = "game-uuid-1"
ROLE_A = "111"
ROLE_B = "222"


def _integrity_error(constraint: str) -> IntegrityError:
    return IntegrityError(
        "INSERT INTO game_participants ...",
        {},
        Exception(f'duplicate key value violates unique constraint "{constraint}"'),
    )


def _existing(discord_id: str, sort_key: int) -> MagicMock:
    participant = MagicMock()
    participant.user = MagicMock()
    participant.user.discord_id = discord_id
    participant.position_type = ParticipantType.SELF_ADDED
    participant.position = UNPOSITIONED_SENTINEL
    participant.joined_at = datetime.datetime(2026, 1, 1, tzinfo=datetime.UTC)
    participant.sort_key = sort_key
    return participant


def _make_game(
    signup_method: SignupMethod = SignupMethod.SELF_SIGNUP,
    priority_role_ids: list[str] | None = None,
    has_template: bool = True,
    participants: list[MagicMock] | None = None,
) -> MagicMock:
    game = MagicMock()
    game.id = GAME_ID
    game.max_players = 4
    game.signup_method = signup_method.value
    if has_template:
        game.template = MagicMock()
        game.template.signup_priority_role_ids = priority_role_ids
    else:
        game.template = None
    game.participants = participants if participants is not None else []
    return game


def _make_db(flush_side_effect: list[object] | None = None) -> MagicMock:
    db = MagicMock()
    now_result = MagicMock()
    now_result.scalar_one.return_value = NOW_US
    db.execute = AsyncMock(return_value=now_result)
    db.add = MagicMock()
    db.flush = AsyncMock(side_effect=flush_side_effect)
    db.refresh = AsyncMock()

    def _savepoint() -> MagicMock:
        ctx = MagicMock()
        ctx.__aenter__ = AsyncMock(return_value=None)
        ctx.__aexit__ = AsyncMock(return_value=False)
        return ctx

    db.begin_nested = MagicMock(side_effect=_savepoint)
    return db


@pytest.fixture
def user() -> User:
    return User(id="user-uuid-1", discord_id="999000111")


@pytest.fixture
def mock_transitions() -> Iterator[AsyncMock]:
    with patch(
        "shared.services.join_game.waitlist_transitions.detect_and_notify_transitions",
        new_callable=AsyncMock,
        return_value=(set(), set()),
    ) as mock:
        yield mock


@pytest.mark.asyncio
async def test_database_now_us_reads_clock_timestamp() -> None:
    db = _make_db()

    result = await database_now_us(db)

    assert result == NOW_US
    sql = str(db.execute.call_args.args[0])
    assert "clock_timestamp()" in sql


@pytest.mark.asyncio
async def test_self_join_key_is_now_and_lands_last(user, mock_transitions) -> None:
    game = _make_game(
        participants=[_existing("a", NOW_US - 10), _existing("b", NOW_US - 5)],
    )
    db = _make_db()

    participant = await join_participant(db, game, user, [])

    assert isinstance(participant, GameParticipant)
    assert participant.sort_key == NOW_US
    assert participant.sort_key > max(p.sort_key for p in game.participants)
    assert participant.position_type == ParticipantType.SELF_ADDED
    assert participant.position == UNPOSITIONED_SENTINEL
    assert participant.game_session_id == GAME_ID
    assert participant.user is user
    db.add.assert_called_once_with(participant)


@pytest.mark.asyncio
async def test_role_based_game_applies_role_offset(user, mock_transitions) -> None:
    game = _make_game(SignupMethod.ROLE_BASED, priority_role_ids=[ROLE_A, ROLE_B])
    db = _make_db()

    participant = await join_participant(db, game, user, [ROLE_B])

    assert participant.sort_key == NOW_US - role_offset(1)
    assert participant.position_type == ParticipantType.ROLE_MATCHED
    assert participant.position == 1


@pytest.mark.asyncio
async def test_role_based_game_without_matching_role_has_no_offset(user, mock_transitions) -> None:
    game = _make_game(SignupMethod.ROLE_BASED, priority_role_ids=[ROLE_A])
    db = _make_db()

    participant = await join_participant(db, game, user, ["unrelated"])

    assert participant.sort_key == NOW_US
    assert participant.position_type == ParticipantType.SELF_ADDED


@pytest.mark.asyncio
async def test_non_role_based_game_ignores_template_roles(user, mock_transitions) -> None:
    game = _make_game(SignupMethod.SELF_SIGNUP, priority_role_ids=[ROLE_A])
    db = _make_db()

    participant = await join_participant(db, game, user, [ROLE_A])

    assert participant.sort_key == NOW_US


@pytest.mark.asyncio
async def test_missing_template_means_no_offset(user, mock_transitions) -> None:
    game = _make_game(SignupMethod.ROLE_BASED, has_template=False)
    db = _make_db()

    participant = await join_participant(db, game, user, [ROLE_A])

    assert participant.sort_key == NOW_US
    assert participant.position_type == ParticipantType.SELF_ADDED


@pytest.mark.asyncio
async def test_sort_key_collision_retries_one_microsecond_later(user, mock_transitions) -> None:
    bookmark_key = NOW_US
    game = _make_game(participants=[_existing("bookmark", bookmark_key)])
    db = _make_db(flush_side_effect=[_integrity_error("unique_game_sort_key"), None])

    participant = await join_participant(db, game, user, [])

    assert participant.sort_key == bookmark_key + 1
    assert db.begin_nested.call_count == 2
    assert db.flush.await_count == 2
    added = [c.args[0] for c in db.add.call_args_list]
    assert [p.sort_key for p in added] == [bookmark_key, bookmark_key + 1]
    assert added[-1] is participant
    mock_transitions.assert_awaited_once()


@pytest.mark.asyncio
async def test_sort_key_collision_gives_up_after_bounded_attempts(user, mock_transitions) -> None:
    game = _make_game()
    db = _make_db(
        flush_side_effect=[_integrity_error("unique_game_sort_key")] * MAX_JOIN_ATTEMPTS,
    )

    with pytest.raises(IntegrityError, match="unique_game_sort_key"):
        await join_participant(db, game, user, [])

    assert db.flush.await_count == MAX_JOIN_ATTEMPTS
    mock_transitions.assert_not_awaited()


@pytest.mark.asyncio
async def test_duplicate_participant_error_is_reraised_without_retry(
    user, mock_transitions
) -> None:
    game = _make_game()
    db = _make_db(flush_side_effect=[_integrity_error("unique_game_participant")])

    with pytest.raises(IntegrityError, match="unique_game_participant"):
        await join_participant(db, game, user, [])

    assert db.flush.await_count == 1
    db.refresh.assert_not_awaited()
    mock_transitions.assert_not_awaited()


@pytest.mark.asyncio
async def test_transitions_detected_against_pre_insert_snapshot(user, mock_transitions) -> None:
    existing = [_existing("a", NOW_US - 10), _existing("b", NOW_US - 5)]
    game = _make_game(participants=list(existing))
    db = _make_db()
    order: list[str] = []
    db.refresh.side_effect = lambda *_args, **_kwargs: order.append("refresh")
    mock_transitions.side_effect = lambda *_args, **_kwargs: order.append("detect")

    await join_participant(db, game, user, [])

    assert db.refresh.await_args_list == [call(game, ["participants"])]
    mock_transitions.assert_awaited_once()
    called_db, called_game, old_partitioned = mock_transitions.await_args.args
    assert called_db is db
    assert called_game is game
    assert old_partitioned.all_sorted == existing
    assert order == ["refresh", "detect"]
