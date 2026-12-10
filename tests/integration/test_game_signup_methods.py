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


"""Integration tests for game creation with signup methods.

Tests verify the complete API → Database → RabbitMQ flow for signup method
propagation. These tests ensure that signup_method values flow correctly
through the entire HTTP/auth/service/messaging stack.

Uses fake Discord credentials since integration tests don't connect to Discord.
"""

import json
import uuid as _uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import text

from shared.models.participant import ParticipantType
from shared.models.signup_method import SignupMethod
from shared.utils.discord_tokens import extract_bot_discord_id
from tests.shared.participant_keys import fixture_key_params

pytestmark = pytest.mark.integration

# Test Discord token (format valid but doesn't need to work - no Discord connection)
TEST_DISCORD_TOKEN = "MTQ0NDA3ODM4NjM4MDAxMzY0OA.GvmbbW.fake_token_for_integration_tests"
TEST_BOT_DISCORD_ID = extract_bot_discord_id(TEST_DISCORD_TOKEN)
PLAYER_FAKE_TOKEN = "MTQ0NDA3ODM4NjM4MDAxMzY0OA.GvmbbW.fake_token_for_joining_player"


def _create_test_user(create_user):
    """Helper to create test user for API requests."""
    return create_user(discord_user_id=TEST_BOT_DISCORD_ID)


def _create_test_template(
    create_guild, create_channel, create_template, seed_redis_cache, test_user
):
    """Helper to create test template with signup method configuration."""
    guild_discord_id = "123456789012345678"
    channel_discord_id = "987654321098765432"
    bot_manager_role_id = "999888777666555444"

    guild = create_guild(discord_guild_id=guild_discord_id, bot_manager_roles=[bot_manager_role_id])
    channel = create_channel(guild_id=guild["id"], discord_channel_id=channel_discord_id)

    # Seed Redis cache with all test data
    seed_redis_cache(
        user_discord_id=test_user["discord_id"],
        guild_discord_id=guild_discord_id,
        channel_discord_id=channel_discord_id,
        user_roles=[bot_manager_role_id, guild_discord_id],
        bot_manager_roles=[bot_manager_role_id],
    )

    template = create_template(
        guild_id=guild["id"],
        channel_id=channel["id"],
        name="INT_TEST Template",
        description="Integration test template",
        allowed_signup_methods=[
            SignupMethod.SELF_SIGNUP.value,
            SignupMethod.HOST_SELECTED.value,
        ],
        default_signup_method=SignupMethod.HOST_SELECTED.value,
    )

    return {
        "id": template["id"],
        "guild_id": guild_discord_id,  # Discord guild ID
        "channel_id": channel_discord_id,  # Discord channel ID
        "guild_config_id": guild["id"],  # UUID FK
        "channel_config_id": channel["id"],  # UUID FK
    }


def test_api_creates_game_with_explicit_signup_method_in_rabbitmq_message(
    admin_db_sync,
    create_user,
    create_guild,
    create_channel,
    create_template,
    seed_redis_cache,
    create_authenticated_client,
):
    """
    Verify API game creation with explicit signup method produces correct bot_action_queue row.

    Flow: HTTP POST → API (authenticated) → Database → bot_action_queue → Bot
    Validates that signup_method flows through entire stack including HTTP layer.
    """
    test_user = _create_test_user(create_user)
    test_template = _create_test_template(
        create_guild, create_channel, create_template, seed_redis_cache, test_user
    )
    authenticated_client = create_authenticated_client(TEST_DISCORD_TOKEN, TEST_BOT_DISCORD_ID)

    scheduled_at = (datetime.now(UTC) + timedelta(days=1)).isoformat()

    response = authenticated_client.post(
        "/api/v1/games",
        data={
            "template_id": test_template["id"],
            "title": "INT_TEST Game with Self Signup",
            "scheduled_at": scheduled_at,
            "signup_method": SignupMethod.SELF_SIGNUP.value,
        },
    )

    assert response.status_code in (200, 201), f"API error: {response.text}"
    game_data = response.json()
    assert game_data["signup_method"] == SignupMethod.SELF_SIGNUP.value
    game_id = game_data["id"]

    # Verify database record
    result = admin_db_sync.execute(
        text("SELECT signup_method FROM game_sessions WHERE id = :game_id"),
        {"game_id": game_id},
    ).fetchone()
    assert result is not None, "Game not found in database"
    assert result[0] == SignupMethod.SELF_SIGNUP.value

    # Verify bot_action_queue row was enqueued for the bot
    bot_row = admin_db_sync.execute(
        text(
            "SELECT action_type, game_id FROM bot_action_queue "
            "WHERE action_type = 'game_created' AND game_id = :game_id"
        ),
        {"game_id": game_id},
    ).fetchone()
    assert bot_row is not None, "No game_created row found in bot_action_queue"
    assert bot_row[1] == game_id


def test_api_uses_template_default_signup_method_when_not_specified(
    admin_db_sync,
    create_user,
    create_guild,
    create_channel,
    create_template,
    seed_redis_cache,
    create_authenticated_client,
):
    """
    Verify API game creation without explicit signup method uses template default.

    Template has default_signup_method=HOST_SELECTED, should be used automatically.
    """
    test_user = _create_test_user(create_user)
    test_template = _create_test_template(
        create_guild, create_channel, create_template, seed_redis_cache, test_user
    )
    authenticated_client = create_authenticated_client(TEST_DISCORD_TOKEN, TEST_BOT_DISCORD_ID)

    scheduled_at = (datetime.now(UTC) + timedelta(days=1)).isoformat()

    response = authenticated_client.post(
        "/api/v1/games",
        data={
            "template_id": test_template["id"],
            "title": "INT_TEST Game with Template Default",
            "scheduled_at": scheduled_at,
        },
    )

    assert response.status_code in (200, 201), f"API error: {response.text}"
    game_data = response.json()
    assert game_data["signup_method"] == SignupMethod.HOST_SELECTED.value

    game_id = game_data["id"]

    # Verify database
    result = admin_db_sync.execute(
        text("SELECT signup_method FROM game_sessions WHERE id = :game_id"),
        {"game_id": game_id},
    ).fetchone()
    assert result[0] == SignupMethod.HOST_SELECTED.value

    # Verify bot_action_queue row was enqueued
    bot_row = admin_db_sync.execute(
        text(
            "SELECT action_type FROM bot_action_queue "
            "WHERE action_type = 'game_created' AND game_id = :game_id"
        ),
        {"game_id": game_id},
    ).fetchone()
    assert bot_row is not None, "No game_created row found in bot_action_queue"


def _create_waitlist_template(
    create_guild, create_channel, create_template, seed_redis_cache, test_user
):
    """Helper to create a template allowing HOST_SELECTED_WITH_WAITLIST."""
    guild_discord_id = "111222333444555666"
    channel_discord_id = "666555444333222111"
    bot_manager_role_id = "777666555444333222"

    guild = create_guild(discord_guild_id=guild_discord_id, bot_manager_roles=[bot_manager_role_id])
    channel = create_channel(guild_id=guild["id"], discord_channel_id=channel_discord_id)

    seed_redis_cache(
        user_discord_id=test_user["discord_id"],
        guild_discord_id=guild_discord_id,
        channel_discord_id=channel_discord_id,
        user_roles=[bot_manager_role_id, guild_discord_id],
        bot_manager_roles=[bot_manager_role_id],
    )

    template = create_template(
        guild_id=guild["id"],
        channel_id=channel["id"],
        name="INT_TEST Waitlist Template",
        description="Integration test template with waitlist support",
        allowed_signup_methods=[SignupMethod.HOST_SELECTED_WITH_WAITLIST.value],
        default_signup_method=SignupMethod.HOST_SELECTED_WITH_WAITLIST.value,
    )

    return {
        "id": template["id"],
        "guild_id": guild_discord_id,
        "channel_id": channel_discord_id,
        "guild_config_id": guild["id"],
        "channel_config_id": channel["id"],
    }


def _insert_user_participant(
    admin_db_sync,
    game_id: str,
    user_id: str,
    position: int,
    position_type: ParticipantType = ParticipantType.SELF_ADDED,
) -> str:
    """Insert a participant linked to a real user."""
    participant_id = str(_uuid.uuid4())
    admin_db_sync.execute(
        text(
            "INSERT INTO game_participants "
            "(id, game_session_id, user_id, position, position_type, joined_at, "
            "sort_key, is_selected) "
            "VALUES (:id, :game_id, :user_id, :position, :position_type, :joined_at, "
            "(extract(epoch FROM clock_timestamp()) * 1000000)::bigint "
            "- :tier_offset, :is_selected)"
        ),
        {
            "id": participant_id,
            "game_id": game_id,
            "user_id": user_id,
            "position": position,
            "position_type": position_type,
            **fixture_key_params(position_type),
            "joined_at": datetime.now(UTC),
        },
    )
    admin_db_sync.commit()
    return participant_id


def test_host_selected_with_waitlist_signup_method_db_roundtrip(
    admin_db_sync,
    create_user,
    create_guild,
    create_channel,
    create_template,
    seed_redis_cache,
    create_authenticated_client,
):
    """
    Verify HOST_SELECTED_WITH_WAITLIST signup method persists through the full API → DB stack.

    Flow: HTTP POST → API (authenticated) → Database → value survives round trip
    """
    test_user = _create_test_user(create_user)
    test_template = _create_waitlist_template(
        create_guild, create_channel, create_template, seed_redis_cache, test_user
    )
    authenticated_client = create_authenticated_client(TEST_DISCORD_TOKEN, TEST_BOT_DISCORD_ID)

    scheduled_at = (datetime.now(UTC) + timedelta(days=1)).isoformat()

    response = authenticated_client.post(
        "/api/v1/games",
        data={
            "template_id": test_template["id"],
            "title": "INT_TEST HOST_SELECTED_WITH_WAITLIST Roundtrip",
            "scheduled_at": scheduled_at,
            "signup_method": SignupMethod.HOST_SELECTED_WITH_WAITLIST.value,
        },
    )

    assert response.status_code in (200, 201), f"API error: {response.text}"
    game_data = response.json()
    assert game_data["signup_method"] == SignupMethod.HOST_SELECTED_WITH_WAITLIST.value
    game_id = game_data["id"]

    result = admin_db_sync.execute(
        text("SELECT signup_method FROM game_sessions WHERE id = :game_id"),
        {"game_id": game_id},
    ).fetchone()
    assert result is not None, "Game not found in database"
    assert result[0] == SignupMethod.HOST_SELECTED_WITH_WAITLIST.value


def test_update_prefilled_selects_self_added_participant(
    admin_db_sync,
    create_user,
    create_guild,
    create_channel,
    create_template,
    seed_redis_cache,
    create_authenticated_client,
):
    """
    Verify that listing a SELF_ADDED participant in the PUT confirmed list selects
    them in HOST_SELECTED_WITH_WAITLIST games without changing how they were added.

    Flow: create game → insert SELF_ADDED participant via SQL → PUT with the
    participant in ``confirmed`` → DB shows is_selected and the type is still SELF_ADDED.
    """
    test_user = _create_test_user(create_user)
    test_template = _create_waitlist_template(
        create_guild, create_channel, create_template, seed_redis_cache, test_user
    )
    authenticated_client = create_authenticated_client(TEST_DISCORD_TOKEN, TEST_BOT_DISCORD_ID)

    scheduled_at = (datetime.now(UTC) + timedelta(days=1)).isoformat()

    create_response = authenticated_client.post(
        "/api/v1/games",
        data={
            "template_id": test_template["id"],
            "title": "INT_TEST Prefilled Upsert",
            "scheduled_at": scheduled_at,
            "signup_method": SignupMethod.HOST_SELECTED_WITH_WAITLIST.value,
            "max_players": "2",
        },
    )
    assert create_response.status_code in (200, 201), f"Create error: {create_response.text}"
    game_id = create_response.json()["id"]

    player_user = create_user()
    participant_id = _insert_user_participant(admin_db_sync, game_id, player_user["id"], position=1)

    update_response = authenticated_client.put(
        f"/api/v1/games/{game_id}",
        data={
            "participants": json.dumps({
                "confirmed": [{"participant_id": participant_id}],
                "waitlist": [],
            }),
        },
    )
    assert update_response.status_code == 200, f"Update error: {update_response.text}"

    result = admin_db_sync.execute(
        text("SELECT position_type, is_selected FROM game_participants WHERE id = :participant_id"),
        {"participant_id": participant_id},
    ).fetchone()
    assert result is not None, "Participant not found in database"
    assert result[1] is True, "Participant listed in confirmed must be selected"
    assert result[0] == ParticipantType.SELF_ADDED, f"Expected SELF_ADDED but got {result[0]}"


def test_demotion_notification_published_when_participant_demoted(
    admin_db_sync,
    create_user,
    create_guild,
    create_channel,
    create_template,
    seed_redis_cache,
    create_authenticated_client,
):
    """
    Verify demotion notification is enqueued in bot_action_queue when max_players is reduced.

    Flow: create game (max_players=2) → add 2 HOST_ADDED participants → PUT max_players=1
    → assert waitlist_demotion send_dm row in bot_action_queue.
    """
    test_user = _create_test_user(create_user)
    test_template = _create_waitlist_template(
        create_guild, create_channel, create_template, seed_redis_cache, test_user
    )
    authenticated_client = create_authenticated_client(TEST_DISCORD_TOKEN, TEST_BOT_DISCORD_ID)

    scheduled_at = (datetime.now(UTC) + timedelta(days=1)).isoformat()

    create_response = authenticated_client.post(
        "/api/v1/games",
        data={
            "template_id": test_template["id"],
            "title": "INT_TEST Demotion Notification",
            "scheduled_at": scheduled_at,
            "signup_method": SignupMethod.HOST_SELECTED_WITH_WAITLIST.value,
            "max_players": "2",
        },
    )
    assert create_response.status_code in (200, 201), f"Create error: {create_response.text}"
    game_id = create_response.json()["id"]

    user_a = create_user()
    user_b = create_user()
    _insert_user_participant(
        admin_db_sync, game_id, user_a["id"], position=1, position_type=ParticipantType.HOST_ADDED
    )
    _insert_user_participant(
        admin_db_sync, game_id, user_b["id"], position=2, position_type=ParticipantType.HOST_ADDED
    )

    update_response = authenticated_client.put(
        f"/api/v1/games/{game_id}",
        data={"max_players": "1"},
    )
    assert update_response.status_code == 200, f"Update error: {update_response.text}"

    # Verify demotion send_dm row in bot_action_queue
    demotion_rows = admin_db_sync.execute(
        text(
            "SELECT action_type, discord_id, payload FROM bot_action_queue "
            "WHERE action_type = 'send_dm' AND game_id = :game_id"
        ),
        {"game_id": game_id},
    ).fetchall()

    assert len(demotion_rows) >= 1, "No demotion notification found in bot_action_queue"
    payloads = [row[2] for row in demotion_rows]
    assert any(p.get("notification_type") == "waitlist_demotion" for p in payloads), (
        f"Expected waitlist_demotion but got: {payloads}"
    )


def test_api_creates_host_selected_game_with_initial_participants(
    admin_db_sync,
    create_user,
    create_guild,
    create_channel,
    create_template,
    seed_redis_cache,
    create_authenticated_client,
):
    """
    Verify HOST_SELECTED games can be created with pre-populated participants.

    Tests integration between signup_method and initial_participants features.
    Validates that HOST_SELECTED mode works correctly with participant pre-population.
    """
    test_user = _create_test_user(create_user)
    test_template = _create_test_template(
        create_guild, create_channel, create_template, seed_redis_cache, test_user
    )
    authenticated_client = create_authenticated_client(TEST_DISCORD_TOKEN, TEST_BOT_DISCORD_ID)

    scheduled_at = (datetime.now(UTC) + timedelta(days=1)).isoformat()

    # Create game with HOST_SELECTED and two placeholder participants
    # Using placeholders (not @mentions) to avoid Discord API calls
    response = authenticated_client.post(
        "/api/v1/games",
        data={
            "template_id": test_template["id"],
            "title": "INT_TEST Host Selected with Participants",
            "scheduled_at": scheduled_at,
            "signup_method": SignupMethod.HOST_SELECTED.value,
            "initial_participants": json.dumps(["Player One", "Player Two"]),
        },
    )

    assert response.status_code in (200, 201), f"API error: {response.text}"
    game_data = response.json()
    assert game_data["signup_method"] == SignupMethod.HOST_SELECTED.value
    assert game_data["participant_count"] == 2, "Should have 2 pre-populated participants"

    game_id = game_data["id"]

    # Verify database has participants with correct position_type
    results = admin_db_sync.execute(
        text(
            "SELECT position_type, position, display_name FROM game_participants "
            "WHERE game_session_id = :game_id ORDER BY position"
        ),
        {"game_id": game_id},
    ).fetchall()

    assert len(results) == 2, "Should have 2 participants in database"
    for result in results:
        assert result[0] == ParticipantType.HOST_ADDED, (
            "Participants should have HOST_ADDED position_type"
        )
        assert result[1] > 0, "Participants should have positive positions"
        assert result[2] in [
            "Player One",
            "Player Two",
        ], f"Unexpected participant: {result[2]}"

    # Verify bot_action_queue row was enqueued for the bot
    bot_row = admin_db_sync.execute(
        text(
            "SELECT action_type FROM bot_action_queue "
            "WHERE action_type = 'game_created' AND game_id = :game_id"
        ),
        {"game_id": game_id},
    ).fetchone()
    assert bot_row is not None, "No game_created row found in bot_action_queue"


def test_self_signup_join_succeeds_past_max_players(
    admin_db_sync,
    create_user,
    create_guild,
    create_channel,
    create_template,
    seed_redis_cache,
    create_authenticated_client,
):
    """
    POST /{game_id}/join succeeds for a SELF_SIGNUP game already at max_players.

    Regression test: join_game() used to reject any self-join once
    participant_count >= max_players, regardless of signup method. A
    SELF_SIGNUP game must waitlist the joiner instead of rejecting the join.
    """
    test_user = _create_test_user(create_user)
    test_template = _create_test_template(
        create_guild, create_channel, create_template, seed_redis_cache, test_user
    )

    joiner = create_user()
    prefilled_user = create_user()

    # RLS requires the joining user's guild membership to be cached before
    # create_authenticated_client() runs its own event loop, otherwise
    # get_db_with_user_guilds() resolves an empty guild list and the game is
    # invisible to this session ("Game not found") even though it exists.
    seed_redis_cache(
        user_discord_id=joiner["discord_id"],
        guild_discord_id=test_template["guild_id"],
        channel_discord_id=test_template["channel_id"],
    )

    bot_manager_client = create_authenticated_client(TEST_DISCORD_TOKEN, TEST_BOT_DISCORD_ID)

    scheduled_at = (datetime.now(UTC) + timedelta(days=1)).isoformat()
    create_resp = bot_manager_client.post(
        "/api/v1/games",
        data={
            "template_id": test_template["id"],
            "title": "INT_TEST Self Signup Past Capacity",
            "scheduled_at": scheduled_at,
            "signup_method": SignupMethod.SELF_SIGNUP.value,
            "max_players": "1",
        },
    )
    assert create_resp.status_code in (200, 201), f"Create failed: {create_resp.text}"
    game_id = create_resp.json()["id"]

    # Fill the single confirmed slot directly so the game is already "full"
    # before the real joiner attempts to join via the API.
    _insert_user_participant(
        admin_db_sync,
        game_id,
        prefilled_user["id"],
        position=1,
        position_type=ParticipantType.SELF_ADDED,
    )

    joiner_client = create_authenticated_client(PLAYER_FAKE_TOKEN, joiner["discord_id"])
    join_resp = joiner_client.post(f"/api/v1/games/{game_id}/join")

    assert join_resp.status_code == 200, (
        f"Expected join past capacity to succeed and waitlist the user, "
        f"got {join_resp.status_code}: {join_resp.text}"
    )
    assert join_resp.json()["discord_id"] == joiner["discord_id"]

    participant_count = admin_db_sync.execute(
        text(
            "SELECT COUNT(*) FROM game_participants "
            "WHERE game_session_id = :game_id AND user_id IS NOT NULL"
        ),
        {"game_id": game_id},
    ).scalar()
    assert participant_count == 2, "Both the pre-filled participant and the joiner must be present"


def test_host_selected_self_join_rejected_via_api(
    create_user,
    create_guild,
    create_channel,
    create_template,
    seed_redis_cache,
    create_authenticated_client,
):
    """
    POST /{game_id}/join returns 400 for a HOST_SELECTED game.

    HOST_SELECTED games never accept self-joins - only the host adds
    participants - independent of how many players are already in the game.
    """
    test_user = _create_test_user(create_user)
    test_template = _create_test_template(
        create_guild, create_channel, create_template, seed_redis_cache, test_user
    )

    joiner = create_user()
    seed_redis_cache(
        user_discord_id=joiner["discord_id"],
        guild_discord_id=test_template["guild_id"],
        channel_discord_id=test_template["channel_id"],
    )

    bot_manager_client = create_authenticated_client(TEST_DISCORD_TOKEN, TEST_BOT_DISCORD_ID)

    scheduled_at = (datetime.now(UTC) + timedelta(days=1)).isoformat()
    create_resp = bot_manager_client.post(
        "/api/v1/games",
        data={
            "template_id": test_template["id"],
            "title": "INT_TEST Host Selected Rejects Self Join",
            "scheduled_at": scheduled_at,
            "signup_method": SignupMethod.HOST_SELECTED.value,
        },
    )
    assert create_resp.status_code in (200, 201), f"Create failed: {create_resp.text}"
    game_id = create_resp.json()["id"]

    joiner_client = create_authenticated_client(PLAYER_FAKE_TOKEN, joiner["discord_id"])
    join_resp = joiner_client.post(f"/api/v1/games/{game_id}/join")

    assert join_resp.status_code == 400, (
        f"Expected self-join to a HOST_SELECTED game to be rejected, "
        f"got {join_resp.status_code}: {join_resp.text}"
    )
    assert "does not accept self-signups" in join_resp.json()["detail"]


def test_role_joiner_bumps_last_confirmed_and_queues_demotion_dm(
    admin_db_sync,
    create_user,
    create_guild,
    create_channel,
    create_template,
    seed_redis_cache,
    create_authenticated_client,
):
    """
    A priority-role join via the API sorts above a self-signup and DMs the bumped player.

    The joiner's sort_key carries the role offset, so in a full ROLE_BASED game
    the previously confirmed self-signup falls to the waitlist and a
    waitlist_demotion send_dm row is queued for them in the same transaction.
    """
    test_user = _create_test_user(create_user)
    test_template = _create_test_template(
        create_guild, create_channel, create_template, seed_redis_cache, test_user
    )
    priority_role_id = "555444333222111000"

    joiner = create_user()
    confirmed_user = create_user()
    seed_redis_cache(
        user_discord_id=joiner["discord_id"],
        guild_discord_id=test_template["guild_id"],
        channel_discord_id=test_template["channel_id"],
        user_roles=[test_template["guild_id"], priority_role_id],
    )

    bot_manager_client = create_authenticated_client(TEST_DISCORD_TOKEN, TEST_BOT_DISCORD_ID)
    scheduled_at = (datetime.now(UTC) + timedelta(days=1)).isoformat()
    create_resp = bot_manager_client.post(
        "/api/v1/games",
        data={
            "template_id": test_template["id"],
            "title": "INT_TEST Role Joiner Bump",
            "scheduled_at": scheduled_at,
            "signup_method": SignupMethod.SELF_SIGNUP.value,
            "max_players": "1",
        },
    )
    assert create_resp.status_code in (200, 201), f"Create failed: {create_resp.text}"
    game_id = create_resp.json()["id"]

    admin_db_sync.execute(
        text("UPDATE game_templates SET signup_priority_role_ids = :roles WHERE id = :id"),
        {"roles": json.dumps([priority_role_id]), "id": test_template["id"]},
    )
    admin_db_sync.execute(
        text("UPDATE game_sessions SET signup_method = :method WHERE id = :id"),
        {"method": SignupMethod.ROLE_BASED.value, "id": game_id},
    )
    confirmed_id = str(_uuid.uuid4())
    admin_db_sync.execute(
        text(
            "INSERT INTO game_participants "
            "(id, game_session_id, user_id, position, position_type, sort_key) "
            "VALUES (:id, :game_id, :user_id, 32767, :position_type, "
            "(extract(epoch FROM clock_timestamp()) * 1000000)::bigint)"
        ),
        {
            "id": confirmed_id,
            "game_id": game_id,
            "user_id": confirmed_user["id"],
            "position_type": ParticipantType.SELF_ADDED,
        },
    )
    admin_db_sync.commit()

    joiner_client = create_authenticated_client(PLAYER_FAKE_TOKEN, joiner["discord_id"])
    join_resp = joiner_client.post(f"/api/v1/games/{game_id}/join")
    assert join_resp.status_code == 200, f"Join failed: {join_resp.text}"

    rows = admin_db_sync.execute(
        text(
            "SELECT user_id, sort_key, position_type FROM game_participants "
            "WHERE game_session_id = :game_id ORDER BY sort_key"
        ),
        {"game_id": game_id},
    ).fetchall()
    assert [r.user_id for r in rows] == [joiner["id"], confirmed_user["id"]]
    assert rows[0].position_type == ParticipantType.ROLE_MATCHED

    dm_rows = admin_db_sync.execute(
        text(
            "SELECT discord_id, payload->>'notification_type' AS kind FROM bot_action_queue "
            "WHERE game_id = :game_id AND action_type = 'send_dm'"
        ),
        {"game_id": game_id},
    ).fetchall()
    assert [(r.discord_id, r.kind) for r in dm_rows] == [
        (confirmed_user["discord_id"], "waitlist_demotion")
    ]
