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


"""E2E: a host reorder saved through the API is the order the Discord embed shows."""

import json
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import text

from tests.e2e.conftest import TimeoutType, wait_for_game_message_id

pytestmark = pytest.mark.e2e

NAMES = ["Alpha", "Bravo", "Charlie"]


def _name_order(message) -> list[str]:
    """Return NAMES in the order they appear across the embed's fields."""
    text_value = "\n".join(field.value or "" for field in message.embeds[0].fields)
    return sorted((n for n in NAMES if n in text_value), key=text_value.index)


@pytest.mark.timeout(180)
@pytest.mark.asyncio
async def test_host_reorder_is_shown_in_embed(
    authenticated_admin_client,
    admin_db,
    discord_helper,
    discord_channel_id,
    discord_guild_id,
    synced_guild,
    test_timeouts,
):
    result = await admin_db.execute(
        text(
            "SELECT t.id FROM game_templates t "
            "JOIN guild_configurations g ON g.id = t.guild_id "
            "WHERE g.guild_id = :guild_id AND t.is_default = true"
        ),
        {"guild_id": discord_guild_id},
    )
    template_id = result.scalar_one()
    game_title = f"E2E Reorder {uuid4().hex[:8]}"

    response = await authenticated_admin_client.post(
        "/api/v1/games",
        data={
            "template_id": template_id,
            "title": game_title,
            "scheduled_at": (datetime.now(UTC) + timedelta(hours=2)).isoformat(),
            "max_players": "4",
            "initial_participants": json.dumps(NAMES),
        },
    )
    assert response.status_code == 201, f"Failed to create game: {response.text}"
    game_id = response.json()["id"]

    message_id = await wait_for_game_message_id(
        admin_db, game_id, timeout=test_timeouts[TimeoutType.DB_WRITE]
    )
    message = await discord_helper.wait_for_message(
        channel_id=discord_channel_id,
        message_id=message_id,
        timeout=test_timeouts[TimeoutType.MESSAGE_CREATE],
    )
    assert _name_order(message) == NAMES

    result = await admin_db.execute(
        text(
            "SELECT display_name, id FROM game_participants "
            "WHERE game_session_id = :game_id ORDER BY sort_key"
        ),
        {"game_id": game_id},
    )
    ids = dict(result.fetchall())
    reordered = ["Charlie", "Alpha", "Bravo"]

    update = await authenticated_admin_client.put(
        f"/api/v1/games/{game_id}",
        data={"participants": json.dumps([{"participant_id": ids[n]} for n in reordered])},
    )
    assert update.status_code == 200, f"Failed to reorder: {update.text}"
    assert [p["display_name"] for p in update.json()["participants"]] == reordered

    updated = await discord_helper.wait_for_message_update(
        channel_id=discord_channel_id,
        message_id=message_id,
        check_func=lambda msg: bool(msg.embeds) and _name_order(msg) == reordered,
        timeout=test_timeouts[TimeoutType.MESSAGE_UPDATE] + 5,
        interval=2.0,
        description="embed to show the host's saved order",
    )
    assert _name_order(updated) == reordered
