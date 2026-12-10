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


"""Integration tests for handle_participant_drop_due against a real database.

Verifies that the handler deletes the target participant record and upserts
a message_refresh_queue row when called with valid event data.

Note: These tests call the handler directly (not via RabbitMQ dispatch) because
the bot container is not part of the integration environment — it requires a real
Discord token. Event dispatch registration is verified separately in unit tests.
"""

import uuid
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest
from sqlalchemy import text

from services.bot.handlers.participant_drop import handle_participant_drop_due
from shared.database import bot_engine
from shared.models.participant import ParticipantType
from tests.shared.participant_keys import fixture_key_params

pytestmark = pytest.mark.integration

PLAYER_DISCORD_ID = "444000000000000001"


def _insert_participant(admin_db_sync, game_id: str, user_id: str) -> str:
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
            "game_id": game_id,
            "user_id": user_id,
            "position": 1,
            "position_type": ParticipantType.HOST_ADDED,
            **fixture_key_params(ParticipantType.HOST_ADDED),
        },
    )
    admin_db_sync.commit()
    return participant_id


@pytest.fixture(autouse=True)
async def _cleanup_engines():
    """Dispose engine pools after each test for clean event loop state."""
    yield
    await bot_engine.dispose()


@pytest.mark.asyncio
async def test_handler_removes_participant_from_db(
    admin_db_sync,
    create_user,
    create_guild,
    create_channel,
    create_game,
):
    """handle_participant_drop_due deletes the participant row and upserts message_refresh_queue."""
    guild = create_guild(discord_guild_id="333000000000000001")
    channel = create_channel(guild_id=guild["id"], discord_channel_id="333000000000000002")
    host = create_user(discord_user_id="333000000000000003")
    player = create_user(discord_user_id=PLAYER_DISCORD_ID)

    game = create_game(
        guild_id=guild["id"],
        channel_id=channel["id"],
        host_id=host["id"],
        title="Drop Integration Test Game",
    )
    participant_id = _insert_participant(admin_db_sync, game["id"], player["id"])

    rows_before = admin_db_sync.execute(
        text("SELECT id FROM game_participants WHERE id = :id"),
        {"id": participant_id},
    ).fetchall()
    assert len(rows_before) == 1, "Participant must exist before the handler runs"

    mock_bot = MagicMock(spec=discord.Client)
    mock_bot.fetch_user = AsyncMock(return_value=AsyncMock())

    data = {"game_id": game["id"], "participant_id": participant_id}

    await handle_participant_drop_due(data, mock_bot)

    rows_after = admin_db_sync.execute(
        text("SELECT id FROM game_participants WHERE id = :id"),
        {"id": participant_id},
    ).fetchall()
    assert len(rows_after) == 0, "Participant must be deleted after the handler runs"

    mrq_row = admin_db_sync.execute(
        text("SELECT game_id FROM message_refresh_queue WHERE game_id = :game_id"),
        {"game_id": game["id"]},
    ).fetchone()
    assert mrq_row is not None, "message_refresh_queue row must exist after the handler runs"


@pytest.mark.asyncio
async def test_handler_is_idempotent_when_participant_missing(
    admin_db_sync,
    create_user,
    create_guild,
    create_channel,
    create_game,
):
    """handle_participant_drop_due must not raise or upsert when participant is already gone."""
    guild = create_guild(discord_guild_id="334000000000000001")
    channel = create_channel(guild_id=guild["id"], discord_channel_id="334000000000000002")
    host = create_user(discord_user_id="334000000000000003")

    game = create_game(
        guild_id=guild["id"],
        channel_id=channel["id"],
        host_id=host["id"],
        title="Idempotent Drop Test",
    )

    missing_participant_id = str(uuid.uuid4())

    mock_bot = MagicMock(spec=discord.Client)
    mock_bot.fetch_user = AsyncMock(return_value=AsyncMock())

    data = {"game_id": game["id"], "participant_id": missing_participant_id}

    await handle_participant_drop_due(data, mock_bot)

    mrq_rows = admin_db_sync.execute(
        text("SELECT game_id FROM message_refresh_queue WHERE game_id = :game_id"),
        {"game_id": game["id"]},
    ).fetchall()
    assert len(mrq_rows) == 0, "No message_refresh_queue row when participant was not found"
