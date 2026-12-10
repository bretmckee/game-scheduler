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


"""Integration tests for ButtonHandler.handle_interaction dispatch logic.

Tests the routing in ButtonHandler.handle_interaction (lines 44, 55-78) by
calling it with real game data so the dispatch falls through to the actual
join/leave handlers running against the real DB.

Exception-path and pure-guard tests use minimal mocks where no DB is involved.
"""

import json
import uuid
from unittest.mock import AsyncMock, MagicMock, patch

import discord
import pytest
from sqlalchemy import text

from services.bot.handlers.button_handler import ButtonHandler
from shared.database import BotAsyncSessionLocal, bot_engine
from shared.models.participant import ParticipantType
from shared.models.signup_method import SignupMethod
from shared.utils.status_transitions import GameStatus
from tests.shared.participant_keys import fixture_key_params

pytestmark = pytest.mark.integration

JOIN_DISCORD_ID = "700000000000000001"
LEAVE_DISCORD_ID = "700000000000000002"


def _make_interaction(custom_id: str | None, discord_user_id: str) -> MagicMock:
    interaction = MagicMock()
    interaction.user = MagicMock()
    interaction.user.id = int(discord_user_id)
    interaction.user.global_name = None
    interaction.user.name = f"TestUser{discord_user_id[-4:]}"
    interaction.user.display_avatar = None
    interaction.user.send = AsyncMock()
    interaction.response = MagicMock()
    interaction.response.is_done = MagicMock(return_value=False)
    interaction.response.defer = AsyncMock()
    interaction.response.send_message = AsyncMock()
    interaction.data = {"custom_id": custom_id} if custom_id is not None else None
    return interaction


@pytest.fixture
def handler() -> ButtonHandler:
    return ButtonHandler()


@pytest.fixture(autouse=True)
async def _cleanup_engines():
    yield
    await bot_engine.dispose()


@pytest.fixture
def test_game(create_guild, create_channel, create_user, create_game):
    guild = create_guild(discord_guild_id="700111111111111111")
    channel = create_channel(guild_id=guild["id"], discord_channel_id="700222222222222222")
    host = create_user(discord_user_id="700333333333333333")
    game = create_game(
        guild_id=guild["id"],
        channel_id=channel["id"],
        host_id=host["id"],
        title="Button Handler Integration Test Game",
        status=GameStatus.SCHEDULED,
    )
    assert game
    return {"guild": guild, "channel": channel, "host": host, "game": game}


def _patch_join_db():
    def _bypass():
        return BotAsyncSessionLocal()

    return patch("services.bot.handlers.join_game.get_db_session", side_effect=_bypass)


def _patch_leave_db():
    def _bypass():
        return BotAsyncSessionLocal()

    return patch("services.bot.handlers.leave_game.get_db_session", side_effect=_bypass)


# -- Dispatch path tests (cover lines 55-75 in button_handler.py) ---------------


@pytest.mark.asyncio
async def test_join_game_custom_id_creates_participant(
    handler, test_game, create_user, admin_db_sync
) -> None:
    """join_game_ prefix dispatches to handle_join_game; participant row is created."""
    player = create_user(discord_user_id=JOIN_DISCORD_ID)
    game = test_game["game"]
    interaction = _make_interaction(f"join_game_{game['id']}", JOIN_DISCORD_ID)

    with _patch_join_db():
        await handler.handle_interaction(interaction)

    rows = admin_db_sync.execute(
        text(
            "SELECT id FROM game_participants "
            "WHERE game_session_id = :game_id AND user_id = :user_id"
        ),
        {"game_id": game["id"], "user_id": player["id"]},
    ).fetchall()
    assert len(rows) == 1, "Participant must be created via join_game_ dispatch"
    mrq_row = admin_db_sync.execute(
        text("SELECT game_id FROM message_refresh_queue WHERE game_id = :game_id"),
        {"game_id": game["id"]},
    ).fetchone()
    assert mrq_row is not None, "message_refresh_queue row must exist after join"


@pytest.mark.asyncio
async def test_leave_game_custom_id_removes_participant(
    handler, test_game, create_user, admin_db_sync
) -> None:
    """leave_game_ prefix dispatches to handle_leave_game; participant row is deleted."""
    player = create_user(discord_user_id=LEAVE_DISCORD_ID)
    game = test_game["game"]

    # Insert participant row manually so leave has something to delete
    participant_id = str(uuid.uuid4())
    admin_db_sync.execute(
        text(
            "INSERT INTO game_participants "
            "(id, game_session_id, user_id, position, position_type, sort_key, is_selected) "
            "VALUES (:id, :game_id, :user_id, :position, :position_type, "
            "(extract(epoch FROM clock_timestamp()) * 1000000)::bigint "
            "- :tier_offset, :is_selected)"
        ),
        {
            "id": participant_id,
            "game_id": game["id"],
            "user_id": player["id"],
            "position": 1,
            "position_type": 1,
            **fixture_key_params(1),
        },
    )
    admin_db_sync.commit()

    interaction = _make_interaction(f"leave_game_{game['id']}", LEAVE_DISCORD_ID)

    with _patch_leave_db():
        await handler.handle_interaction(interaction)

    rows = admin_db_sync.execute(
        text("SELECT id FROM game_participants WHERE id = :id"), {"id": participant_id}
    ).fetchall()
    assert len(rows) == 0, "Participant must be deleted via leave_game_ dispatch"
    mrq_row = admin_db_sync.execute(
        text("SELECT game_id FROM message_refresh_queue WHERE game_id = :game_id"),
        {"game_id": game["id"]},
    ).fetchone()
    assert mrq_row is not None, "message_refresh_queue row must exist after leave"


# -- Pure-logic guard tests (no DB; cover early-return branches) ---------------


@pytest.mark.asyncio
async def test_missing_data_returns_early(handler: ButtonHandler) -> None:
    """Interaction with None data returns before dispatching to any handler."""
    interaction = _make_interaction(None, JOIN_DISCORD_ID)
    interaction.data = None

    join_path = "services.bot.handlers.button_handler.handle_join_game"
    leave_path = "services.bot.handlers.button_handler.handle_leave_game"
    with (
        patch(join_path, new=AsyncMock()) as mock_join,
        patch(leave_path, new=AsyncMock()) as mock_leave,
    ):
        await handler.handle_interaction(interaction)

    mock_join.assert_not_called()
    mock_leave.assert_not_called()


@pytest.mark.asyncio
async def test_non_game_custom_id_returns_early(handler: ButtonHandler) -> None:
    """Unrecognised custom_id prefix is ignored without dispatching."""
    interaction = _make_interaction("other_button_abc", JOIN_DISCORD_ID)

    join_path = "services.bot.handlers.button_handler.handle_join_game"
    leave_path = "services.bot.handlers.button_handler.handle_leave_game"
    with (
        patch(join_path, new=AsyncMock()) as mock_join,
        patch(leave_path, new=AsyncMock()) as mock_leave,
    ):
        await handler.handle_interaction(interaction)

    mock_join.assert_not_called()
    mock_leave.assert_not_called()


# -- Exception-path test (cover lines 76-78) ----------------------------------------


@pytest.mark.asyncio
async def test_exception_in_handler_triggers_error_response(
    handler: ButtonHandler, test_game
) -> None:
    """Unhandled exception sends ephemeral error message while response is not done."""
    game_id = test_game["game"]["id"]
    interaction = _make_interaction(f"join_game_{game_id}", JOIN_DISCORD_ID)
    interaction.response.is_done = MagicMock(return_value=False)

    with patch(
        "services.bot.handlers.button_handler.handle_join_game",
        side_effect=RuntimeError("simulated failure"),
    ):
        await handler.handle_interaction(interaction)

    interaction.response.send_message.assert_called_once()
    assert interaction.response.send_message.call_args.kwargs.get("ephemeral") is True


# -- sort_key writes through the shared join function ---------------------------

ROLE_GUILD_DISCORD_ID = "700444444444444444"
PRIORITY_ROLE_ID = "700555555555555555"
ROLE_JOINER_DISCORD_ID = "700000000000000011"
CONFIRMED_DISCORD_ID = "700000000000000012"
BOOKMARK_SORT_KEY = 1_800_000_000_000_000


def _make_member_interaction(custom_id: str, discord_user_id: str, role_ids: list[str]):
    interaction = _make_interaction(custom_id, discord_user_id)
    member = MagicMock(spec=discord.Member)
    member.id = int(discord_user_id)
    member.roles = [MagicMock(id=int(role_id)) for role_id in role_ids]
    member.send = AsyncMock()
    interaction.user = member
    interaction.guild_id = int(ROLE_GUILD_DISCORD_ID)
    return interaction


def _insert_participant(
    admin_db_sync, game_id: str, user_id: str, sort_key: int | None = None
) -> None:
    """Insert a SELF_ADDED participant keyed at ``sort_key`` (default: database now)."""
    admin_db_sync.execute(
        text(
            "INSERT INTO game_participants "
            "(id, game_session_id, user_id, position, position_type, sort_key) "
            "VALUES (:id, :game_id, :user_id, 32767, :position_type, "
            "COALESCE(CAST(:sort_key AS BIGINT), "
            "(extract(epoch FROM clock_timestamp()) * 1000000)::bigint))"
        ),
        {
            "id": str(uuid.uuid4()),
            "game_id": game_id,
            "user_id": user_id,
            "position_type": ParticipantType.SELF_ADDED,
            "sort_key": sort_key,
        },
    )
    admin_db_sync.commit()


@pytest.fixture
def role_based_game(create_guild, create_channel, create_user, create_template, create_game):
    guild = create_guild(discord_guild_id=ROLE_GUILD_DISCORD_ID)
    channel = create_channel(guild_id=guild["id"], discord_channel_id="700666666666666666")
    host = create_user(discord_user_id="700777777777777777")
    template = create_template(guild_id=guild["id"], channel_id=channel["id"])
    return create_game(
        guild_id=guild["id"],
        channel_id=channel["id"],
        host_id=host["id"],
        template_id=template["id"],
        title="Role Based Button Join Game",
        status=GameStatus.SCHEDULED,
        max_players=1,
    ) | {"template_id": template["id"]}


def _make_role_based(admin_db_sync, game: dict) -> None:
    admin_db_sync.execute(
        text("UPDATE game_templates SET signup_priority_role_ids = :roles WHERE id = :id"),
        {"roles": json.dumps([PRIORITY_ROLE_ID]), "id": game["template_id"]},
    )
    admin_db_sync.execute(
        text("UPDATE game_sessions SET signup_method = :method WHERE id = :id"),
        {"method": SignupMethod.ROLE_BASED.value, "id": game["id"]},
    )
    admin_db_sync.commit()


def _patch_role_seeding():
    return patch(
        "services.bot.handlers.join_game.RoleChecker.seed_user_roles",
        new_callable=AsyncMock,
    )


@pytest.mark.asyncio
async def test_bot_role_joiner_bumps_last_confirmed_and_queues_demotion_dm(
    handler, role_based_game, create_user, admin_db_sync
) -> None:
    """A priority-role button join sorts above a self-signup and DMs the bumped player."""
    game = role_based_game
    _make_role_based(admin_db_sync, game)
    confirmed = create_user(discord_user_id=CONFIRMED_DISCORD_ID)
    joiner = create_user(discord_user_id=ROLE_JOINER_DISCORD_ID)
    _insert_participant(admin_db_sync, game["id"], confirmed["id"])
    interaction = _make_member_interaction(
        f"join_game_{game['id']}",
        ROLE_JOINER_DISCORD_ID,
        [ROLE_GUILD_DISCORD_ID, PRIORITY_ROLE_ID],
    )

    with _patch_join_db(), _patch_role_seeding():
        await handler.handle_interaction(interaction)

    rows = admin_db_sync.execute(
        text(
            "SELECT user_id, position_type FROM game_participants "
            "WHERE game_session_id = :game_id ORDER BY sort_key"
        ),
        {"game_id": game["id"]},
    ).fetchall()
    assert [r.user_id for r in rows] == [joiner["id"], confirmed["id"]]
    assert rows[0].position_type == ParticipantType.ROLE_MATCHED

    dm_rows = admin_db_sync.execute(
        text(
            "SELECT discord_id, payload->>'notification_type' AS kind FROM bot_action_queue "
            "WHERE game_id = :game_id AND action_type = 'send_dm'"
        ),
        {"game_id": game["id"]},
    ).fetchall()
    assert [(r.discord_id, r.kind) for r in dm_rows] == [
        (CONFIRMED_DISCORD_ID, "waitlist_demotion")
    ]


@pytest.mark.asyncio
async def test_bot_join_sort_key_collision_retries_below_bookmark(
    handler, test_game, create_user, admin_db_sync
) -> None:
    """A join whose key equals an existing row's key commits one microsecond below it."""
    game = test_game["game"]
    bookmark = create_user(discord_user_id=CONFIRMED_DISCORD_ID)
    joiner = create_user(discord_user_id=JOIN_DISCORD_ID)
    _insert_participant(admin_db_sync, game["id"], bookmark["id"], BOOKMARK_SORT_KEY)
    interaction = _make_interaction(f"join_game_{game['id']}", JOIN_DISCORD_ID)

    with (
        _patch_join_db(),
        patch(
            "shared.services.join_game.database_now_us",
            new_callable=AsyncMock,
            return_value=BOOKMARK_SORT_KEY,
        ),
    ):
        await handler.handle_interaction(interaction)

    rows = admin_db_sync.execute(
        text(
            "SELECT user_id, sort_key FROM game_participants "
            "WHERE game_session_id = :game_id ORDER BY sort_key"
        ),
        {"game_id": game["id"]},
    ).fetchall()
    assert [(r.user_id, r.sort_key) for r in rows] == [
        (bookmark["id"], BOOKMARK_SORT_KEY),
        (joiner["id"], BOOKMARK_SORT_KEY + 1),
    ]
