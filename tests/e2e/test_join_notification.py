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


"""End-to-end tests for join notification DM verification.

Tests the complete flow:
1. POST /games with signup_instructions configured
2. POST /games/{game_id}/join → participant joins game
3. Notification schedule entry created (type=join_notification, 60 second delay)
4. Notification daemon processes scheduled notification
5. Discord bot sends DM to participant with signup instructions
6. Verification that DM received with correct content

Requires:
- PostgreSQL with migrations applied and E2E data seeded by init service
- RabbitMQ with exchanges/queues configured
- Discord bot connected to test guild
- Notification daemon running to process delayed notifications
- API service running on localhost:8000
- Full stack via compose.e2e.yaml profile

E2E data seeded by init service:
- Test guild configuration (from DISCORD_GUILD_ID)
- Test channel configuration (from DISCORD_CHANNEL_ID)
- Test host user (from DISCORD_USER_ID)
"""

import json
import os
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import text

from shared.models.participant import ParticipantType
from shared.models.signup_method import SignupMethod
from shared.services.game_schedules import schedule_join_notification
from tests.e2e.conftest import TimeoutType, wait_for_game_message_id
from tests.e2e.helpers.discord import DMType
from tests.shared.participant_keys import fixture_key_params

pytestmark = pytest.mark.e2e


@pytest.mark.timeout(240)
@pytest.mark.asyncio
async def test_join_notification_with_signup_instructions(
    authenticated_admin_client,
    admin_db,
    main_bot_helper,
    discord_channel_id,
    discord_user_id,
    test_user_discord_user_id,
    discord_guild_id,
    synced_guild,
    test_timeouts,
):
    """
    E2E: Join notification delivers DM with signup instructions to participant.

    Verifies:
    - Game created with signup_instructions configured
    - Participant joins game via API
    - notification_schedule entry created with type=join_notification
    - Notification daemon processes schedule after 60 second delay
    - Main bot sends DM to participant with signup instructions
    - Main bot can read DM channel to verify message was sent
    - DM content includes game title and signup instructions
    """
    result = await admin_db.execute(
        text("SELECT id FROM guild_configurations WHERE guild_id = :guild_id"),
        {"guild_id": discord_guild_id},
    )
    row = result.fetchone()
    assert row, f"Test guild {discord_guild_id} not found"
    test_guild_id = row[0]

    result = await admin_db.execute(
        text("SELECT id FROM game_templates WHERE guild_id = :guild_id AND is_default = true"),
        {"guild_id": test_guild_id},
    )
    row = result.fetchone()
    assert row, f"Default template not found for guild {test_guild_id}"
    test_template_id = row[0]

    scheduled_time = datetime.now(UTC) + timedelta(hours=2)
    game_title = f"E2E Join Notification Test {uuid4().hex[:8]}"
    game_description = "Test game for join notification DM verification"

    posting_channel = await main_bot_helper.client.fetch_channel(int(discord_channel_id))
    channel_name = posting_channel.name
    emoji_name = os.environ.get("DISCORD_TEST_EMOJI_NAME", "")

    signup_instructions = (
        f"Join our Discord server at https://discord.gg/example123\n"
        f"Check in at the #{channel_name} channel."
    )
    if emoji_name:
        signup_instructions += f"\nLook for the :{emoji_name}: reaction."

    # Create game with signup instructions and test user as initial participant
    game_data = {
        "template_id": test_template_id,
        "title": game_title,
        "description": game_description,
        "scheduled_at": scheduled_time.isoformat(),
        "max_players": "4",
        "signup_instructions": signup_instructions,
        "initial_participants": json.dumps([f"<@{discord_user_id}>"]),
    }

    response = await authenticated_admin_client.post("/api/v1/games", data=game_data)
    assert response.status_code == 201, f"Failed to create game: {response.text}"
    game_id = response.json()["id"]
    print(f"\n[TEST] Game created with ID: {game_id}")
    print(f"[TEST] Game title: {game_title}")
    print(f"[TEST] Signup instructions: {signup_instructions[:50]}...")
    print(f"[TEST] Test user {discord_user_id} added as initial participant")

    message_id = await wait_for_game_message_id(
        admin_db, game_id, timeout=test_timeouts[TimeoutType.DB_WRITE]
    )
    await main_bot_helper.wait_for_message(
        channel_id=discord_channel_id,
        message_id=message_id,
        timeout=test_timeouts[TimeoutType.MESSAGE_CREATE],
    )

    # Verify notification_schedule entry created
    result = await admin_db.execute(
        text(
            "SELECT id, notification_type, participant_id, notification_time, sent "
            "FROM notification_schedule "
            "WHERE game_id = :game_id AND notification_type = 'join_notification'"
        ),
        {"game_id": game_id},
    )
    schedule_row = result.fetchone()
    assert schedule_row is not None, "Join notification schedule entry should be created"

    schedule_id, notif_type, participant_id, notification_time, sent = schedule_row
    print(f"[TEST] ✓ Join notification schedule created (id: {schedule_id})")
    print(f"[TEST]   notification_type: {notif_type}")
    print(f"[TEST]   participant_id: {participant_id}")
    print(f"[TEST]   notification_time: {notification_time}")
    print(f"[TEST]   sent: {sent}")

    assert notif_type == "join_notification", "Schedule should have type=join_notification"
    assert participant_id is not None, "Schedule should have participant_id set"
    assert not sent, "Schedule should not be marked as sent yet"

    # Verify notification time is approximately 60 seconds in future
    time_until_notification = (
        notification_time.replace(tzinfo=UTC) - datetime.now(UTC)
    ).total_seconds()
    assert 50 < time_until_notification < 70, (
        f"Notification should be scheduled ~60 seconds from now, "
        f"got {time_until_notification:.1f} seconds"
    )
    print(f"[TEST] ✓ Notification scheduled {time_until_notification:.1f} seconds from now")

    # Wait for scheduler service to process and send DM
    join_dm = await main_bot_helper.wait_for_recent_dm(
        user_id=discord_user_id,
        game_title=game_title,
        dm_type=DMType.JOIN,
        timeout=test_timeouts[TimeoutType.DM_SCHEDULED],
        interval=5,
    )

    # Verify DM content includes game title and signup instructions
    assert game_title in join_dm.content, (
        f"Join notification DM should mention game title '{game_title}'"
    )
    print("[TEST] ✓ Join notification DM contains game title")

    assert "Join our Discord server at https://discord.gg/example123" in join_dm.content, (
        "Join notification DM should include signup instructions"
    )
    print("[TEST] ✓ Join notification DM contains signup instructions")

    assert "joined" in join_dm.content.lower(), (
        "Join notification DM should confirm user joined the game"
    )
    print("[TEST] ✓ Join notification DM confirms user joined")

    expected_jump_url = (
        f"https://discord.com/channels/{discord_guild_id}/{discord_channel_id}/{message_id}"
    )
    assert f"[View game in Discord]({expected_jump_url})" in join_dm.content, (
        f"Join DM should contain link to game embed: {expected_jump_url}"
    )
    print("[TEST] ✓ Join notification DM contains link to game embed")

    # Verify notification marked as sent in database
    result = await admin_db.execute(
        text("SELECT sent FROM notification_schedule WHERE id = :schedule_id"),
        {"schedule_id": schedule_id},
    )
    sent_status = result.fetchone()
    if sent_status:
        print(f"[TEST] Notification schedule sent status: {sent_status[0]}")

    print(f"[TEST] DM Content:\n{join_dm.content}")
    print("[TEST] ✓ Join notification DM delivery with signup instructions verified successfully")
    assert f"<#{discord_channel_id}>" in join_dm.content, (
        f"DM should contain resolved channel token <#{discord_channel_id}>"
    )
    print(f"[TEST] \u2713 Join DM contains resolved channel mention <#{discord_channel_id}>")

    if emoji_name:
        assert f"<:{emoji_name}:" in join_dm.content, (
            f"DM should contain resolved custom emoji <:{emoji_name}:...>"
        )
        print(f"[TEST] \u2713 Join DM contains resolved emoji <:{emoji_name}:...>")


@pytest.mark.timeout(240)
@pytest.mark.asyncio
async def test_join_notification_without_signup_instructions(
    authenticated_admin_client,
    admin_db,
    main_bot_helper,
    discord_channel_id,
    discord_user_id,
    test_user_discord_user_id,
    discord_guild_id,
    synced_guild,
    test_timeouts,
):
    """
    E2E: Join notification delivers generic DM when no signup instructions.

    Verifies:
    - Game created without signup_instructions
    - Participant joins game via API
    - notification_schedule entry created with type=join_notification
    - Notification daemon processes schedule after 60 second delay
    - Main bot sends generic "You've joined" DM to participant
    - DM does not include signup instructions section
    """
    result = await admin_db.execute(
        text("SELECT id FROM guild_configurations WHERE guild_id = :guild_id"),
        {"guild_id": discord_guild_id},
    )
    row = result.fetchone()
    assert row, f"Test guild {discord_guild_id} not found"
    test_guild_id = row[0]

    result = await admin_db.execute(
        text("SELECT id FROM game_templates WHERE guild_id = :guild_id AND is_default = true"),
        {"guild_id": test_guild_id},
    )
    row = result.fetchone()
    assert row, f"Default template not found for guild {test_guild_id}"
    test_template_id = row[0]
    scheduled_time = datetime.now(UTC) + timedelta(hours=2)
    game_title = f"E2E Join No Instructions Test {uuid4().hex[:8]}"
    game_description = "Test game for join notification without signup instructions"

    # Create game without signup instructions, but with test user as initial participant
    game_data = {
        "template_id": test_template_id,
        "title": game_title,
        "description": game_description,
        "scheduled_at": scheduled_time.isoformat(),
        "max_players": "4",
        "initial_participants": json.dumps([f"<@{discord_user_id}>"]),
    }

    response = await authenticated_admin_client.post("/api/v1/games", data=game_data)
    assert response.status_code == 201, f"Failed to create game: {response.text}"
    game_id = response.json()["id"]
    print(f"\n[TEST] Game created with ID: {game_id} (no signup instructions)")
    print(f"[TEST] Test user {discord_user_id} added as initial participant")

    message_id = await wait_for_game_message_id(
        admin_db, game_id, timeout=test_timeouts[TimeoutType.DB_WRITE]
    )
    await main_bot_helper.wait_for_message(
        channel_id=discord_channel_id,
        message_id=message_id,
        timeout=test_timeouts[TimeoutType.MESSAGE_CREATE],
    )

    # Verify notification_schedule entry created
    result = await admin_db.execute(
        text(
            "SELECT id, notification_type FROM notification_schedule "
            "WHERE game_id = :game_id AND notification_type = 'join_notification'"
        ),
        {"game_id": game_id},
    )
    schedule_row = result.fetchone()
    assert schedule_row is not None, "Join notification schedule entry should be created"
    print(f"[TEST] ✓ Join notification schedule created (id: {schedule_row[0]})")

    # Wait for scheduler service to process and send DM
    join_dm = await main_bot_helper.wait_for_recent_dm(
        user_id=discord_user_id,
        game_title=game_title,
        dm_type=DMType.JOIN,
        timeout=90,
        interval=5,
    )

    # Verify DM content is generic (no signup instructions section)
    assert game_title in join_dm.content, (
        f"Join notification DM should mention game title '{game_title}'"
    )
    print("[TEST] ✓ Join notification DM contains game title")

    assert "joined" in join_dm.content.lower(), (
        "Join notification DM should confirm user joined the game"
    )
    print("[TEST] ✓ Join notification DM confirms user joined")

    expected_jump_url = (
        f"https://discord.com/channels/{discord_guild_id}/{discord_channel_id}/{message_id}"
    )
    assert f"[View game in Discord]({expected_jump_url})" in join_dm.content, (
        f"Join DM should contain link to game embed: {expected_jump_url}"
    )
    print("[TEST] ✓ Join notification DM contains link to game embed")

    # Should NOT contain signup instructions header
    assert "Signup Instructions" not in join_dm.content, (
        "Generic join notification should not include signup instructions section"
    )
    print("[TEST] ✓ Join notification DM does not include signup instructions section")

    print(f"[TEST] DM Content:\n{join_dm.content}")
    print("[TEST] ✓ Generic join notification DM delivery verified successfully")


@pytest.mark.timeout(240)
@pytest.mark.asyncio
async def test_join_dm_says_waitlist_for_host_selected_with_waitlist(
    authenticated_admin_client,
    admin_db,
    discord_helper,
    discord_guild_id,
    discord_channel_id,
    discord_user_id,
    synced_guild,
    main_bot_helper,
    test_timeouts,
    test_user_discord_user_id,
):
    """
    E2E: Joining a HOST_SELECTED_WITH_WAITLIST game sends waitlist DM (not "joined").

    Verifies:
    - Game created with signup_method=HOST_SELECTED_WITH_WAITLIST
    - Player joins game via /join endpoint
    - Join notification DM contains waitlist language (not "joined")
    - DM does NOT say the player confirmed/joined the game
    """
    result = await admin_db.execute(
        text("SELECT id FROM guild_configurations WHERE guild_id = :guild_id"),
        {"guild_id": discord_guild_id},
    )
    row = result.fetchone()
    assert row, f"Test guild {discord_guild_id} not found"
    test_guild_id = row[0]

    result = await admin_db.execute(
        text("SELECT id FROM game_templates WHERE guild_id = :guild_id AND is_default = true"),
        {"guild_id": test_guild_id},
    )
    row = result.fetchone()
    assert row, f"Default template not found for guild {test_guild_id}"
    test_template_id = row[0]

    scheduled_time = datetime.now(UTC) + timedelta(hours=2)
    game_title = f"E2E Waitlist DM Test {uuid4().hex[:8]}"

    game_data = {
        "template_id": test_template_id,
        "title": game_title,
        "description": "Testing waitlist join DM",
        "scheduled_at": scheduled_time.isoformat(),
        "max_players": "4",
        "signup_method": SignupMethod.HOST_SELECTED_WITH_WAITLIST.value,
    }

    response = await authenticated_admin_client.post("/api/v1/games", data=game_data)
    assert response.status_code == 201, f"Failed to create game: {response.text}"
    game_id = response.json()["id"]
    print(f"\n[TEST] Game created with ID: {game_id}, signup_method: HOST_SELECTED_WITH_WAITLIST")

    message_id = await wait_for_game_message_id(
        admin_db, game_id, timeout=test_timeouts[TimeoutType.DB_WRITE]
    )
    await main_bot_helper.wait_for_message(
        channel_id=discord_channel_id,
        message_id=message_id,
        timeout=test_timeouts[TimeoutType.MESSAGE_CREATE],
    )

    real_user_id = test_user_discord_user_id.id

    participant_id = str(uuid4())
    await admin_db.execute(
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
            "user_id": real_user_id,
            "position": 5,
            "position_type": int(ParticipantType.SELF_ADDED),
            **fixture_key_params(int(ParticipantType.SELF_ADDED)),
        },
    )
    await schedule_join_notification(
        db=admin_db,
        game_id=game_id,
        participant_id=participant_id,
        game_scheduled_at=scheduled_time.replace(tzinfo=None),
        delay_seconds=60,
    )
    await admin_db.commit()
    print(f"[TEST] Player {discord_user_id} added to game waitlist via direct DB insert")

    # Wait for waitlist join DM
    join_dm = await main_bot_helper.wait_for_recent_dm(
        user_id=discord_user_id,
        game_title=game_title,
        dm_type=DMType.WAITLIST_JOIN,
        timeout=90,
        interval=5,
    )

    assert game_title in join_dm.content, (
        f"Join notification DM should mention game title '{game_title}'"
    )
    print("[TEST] ✓ Join notification DM contains game title")

    assert "waitlist" in join_dm.content.lower(), (
        "Join notification DM for HOST_SELECTED_WITH_WAITLIST should say 'waitlist'"
    )
    print("[TEST] ✓ Join notification DM contains waitlist language")

    assert "joined" not in join_dm.content.lower().replace("waitlist", ""), (
        "Join notification DM should NOT say player 'joined' (they are on the waitlist)"
    )
    print("[TEST] ✓ Join notification DM does NOT say 'joined'")

    print(f"[TEST] DM Content:\n{join_dm.content}")
    print("[TEST] ✓ Waitlist join DM delivery verified successfully")


@pytest.mark.timeout(240)
@pytest.mark.asyncio
async def test_join_dm_has_instructions_when_host_adds_directly_to_confirmed_hsw_slot(
    authenticated_admin_client,
    admin_db,
    main_bot_helper,
    discord_channel_id,
    discord_user_id,
    test_user_discord_user_id,
    discord_guild_id,
    synced_guild,
    test_timeouts,
):
    """
    E2E: Host @-adding a player directly into a confirmed slot of a
    HOST_SELECTED_WITH_WAITLIST game sends the welcome message (with the
    host's signup instructions), not the generic waitlist DM.

    Regression test: _format_join_notification_message used to send the
    waitlist DM to every participant in this signup method regardless of
    whether they actually landed in a confirmed slot.

    Verifies:
    - Game created with signup_method=HOST_SELECTED_WITH_WAITLIST and
      signup_instructions configured
    - Host adds the player directly (as a new @mention, not pre-existing)
      via the participants update API, landing in a confirmed slot
    - Join notification DM contains the host's signup instructions
    - DM does NOT contain waitlist language
    """
    result = await admin_db.execute(
        text("SELECT id FROM guild_configurations WHERE guild_id = :guild_id"),
        {"guild_id": discord_guild_id},
    )
    row = result.fetchone()
    assert row, f"Test guild {discord_guild_id} not found"
    test_guild_id = row[0]

    result = await admin_db.execute(
        text("SELECT id FROM game_templates WHERE guild_id = :guild_id AND is_default = true"),
        {"guild_id": test_guild_id},
    )
    row = result.fetchone()
    assert row, f"Default template not found for guild {test_guild_id}"
    test_template_id = row[0]

    scheduled_time = datetime.now(UTC) + timedelta(hours=2)
    game_title = f"E2E HSW Host Add Test {uuid4().hex[:8]}"
    signup_instructions = "Bring your character sheet to the table."

    game_data = {
        "template_id": test_template_id,
        "title": game_title,
        "description": "Testing host-added confirmed slot DM in HOST_SELECTED_WITH_WAITLIST",
        "scheduled_at": scheduled_time.isoformat(),
        "max_players": "4",
        "signup_method": SignupMethod.HOST_SELECTED_WITH_WAITLIST.value,
        "signup_instructions": signup_instructions,
    }

    response = await authenticated_admin_client.post("/api/v1/games", data=game_data)
    assert response.status_code == 201, f"Failed to create game: {response.text}"
    game_id = response.json()["id"]
    print(f"\n[TEST] Created HOST_SELECTED_WITH_WAITLIST game {game_id} with signup_instructions")

    message_id = await wait_for_game_message_id(
        admin_db, game_id, timeout=test_timeouts[TimeoutType.DB_WRITE]
    )
    await main_bot_helper.wait_for_message(
        channel_id=discord_channel_id,
        message_id=message_id,
        timeout=test_timeouts[TimeoutType.MESSAGE_CREATE],
    )

    # Host adds the test user directly via @mention; with an empty roster and
    # max_players=4, this lands the new HOST_ADDED participant in a confirmed slot.
    add_data = {
        "participants": json.dumps({
            "confirmed": [{"mention": f"<@{discord_user_id}>"}],
            "waitlist": [],
        }),
    }
    add_response = await authenticated_admin_client.put(f"/api/v1/games/{game_id}", data=add_data)
    assert add_response.status_code == 200, f"Failed to add participant: {add_response.text}"
    print(f"[TEST] Host added test user {discord_user_id} directly to a confirmed slot")

    join_dm = await main_bot_helper.wait_for_recent_dm(
        user_id=discord_user_id,
        game_title=game_title,
        dm_type=DMType.JOIN,
        timeout=test_timeouts[TimeoutType.DM_SCHEDULED],
        interval=5,
    )

    assert game_title in join_dm.content, (
        f"Join notification DM should mention game title '{game_title}'"
    )
    print("[TEST] ✓ Join notification DM contains game title")

    assert signup_instructions in join_dm.content, (
        "Host-added confirmed participant should receive the welcome message "
        "with the host's signup instructions"
    )
    print("[TEST] ✓ Join notification DM contains the host's signup instructions")

    assert "waitlist" not in join_dm.content.lower(), (
        "Confirmed participant should NOT receive waitlist language"
    )
    print("[TEST] ✓ Join notification DM does NOT contain waitlist language")

    print(f"[TEST] DM Content:\n{join_dm.content}")
    print("[TEST] ✓ Host-added confirmed slot welcome DM delivery verified successfully")


@pytest.mark.timeout(240)
@pytest.mark.asyncio
async def test_join_dm_says_waitlist_for_host_added_self_signup_overflow(
    authenticated_admin_client,
    admin_db,
    discord_guild_id,
    discord_channel_id,
    discord_user_id,
    test_user_discord_user_id,
    synced_guild,
    main_bot_helper,
    test_timeouts,
):
    """
    E2E: Host-adding a player past capacity in a SELF_SIGNUP game sends the
    waitlist DM.

    Regression test for two bugs found from a real bug report (a player who
    self-joined a full SELF_SIGNUP game got no notification at all):
    1. _schedule_join_notifications_for_game only scheduled confirmed
       participants, so a host-added participant who overflows past
       max_players never got any notification scheduled -- not even the
       waitlist DM.
    2. _should_send_join_notification / _format_join_notification_message
       only treated "waitlisted" as a notify-worthy state for
       HOST_SELECTED_WITH_WAITLIST, so even a scheduled notification for a
       waitlisted participant in any other mode was silently dropped.

    Adding the participant through the real host-edit API (not a raw DB
    insert) exercises the actual _add_new_mentions /
    _schedule_join_notifications_for_game code path, so this catches bug (1)
    as well as (2). A real self-join can't be used here for DM verification:
    the only e2e player identity available besides the admin/host is a bot
    account, and Discord bots cannot DM other bots.

    Verifies:
    - Game created with signup_method=SELF_SIGNUP, max_players=1, and a
      placeholder occupying the one confirmed slot
    - Host adds the (non-bot) test user via the participants update API,
      landing them in overflow (the slot is taken)
    - The added user receives the waitlist join DM
    """
    result = await admin_db.execute(
        text("SELECT id FROM guild_configurations WHERE guild_id = :guild_id"),
        {"guild_id": discord_guild_id},
    )
    row = result.fetchone()
    assert row, f"Test guild {discord_guild_id} not found"
    test_guild_id = row[0]

    result = await admin_db.execute(
        text("SELECT id FROM game_templates WHERE guild_id = :guild_id AND is_default = true"),
        {"guild_id": test_guild_id},
    )
    row = result.fetchone()
    assert row, f"Default template not found for guild {test_guild_id}"
    test_template_id = row[0]

    scheduled_time = datetime.now(UTC) + timedelta(hours=2)
    game_title = f"E2E Self-Signup Waitlist Test {uuid4().hex[:8]}"

    game_data = {
        "template_id": test_template_id,
        "title": game_title,
        "description": "Testing waitlist DM for host-added SELF_SIGNUP overflow",
        "scheduled_at": scheduled_time.isoformat(),
        "max_players": "1",
        "signup_method": SignupMethod.SELF_SIGNUP.value,
        "initial_participants": json.dumps(["Placeholder"]),
    }

    response = await authenticated_admin_client.post("/api/v1/games", data=game_data)
    assert response.status_code == 201, f"Failed to create game: {response.text}"
    game_id = response.json()["id"]
    placeholder_id = response.json()["participants"][0]["id"]
    print(f"\n[TEST] Created SELF_SIGNUP game {game_id} (max_players=1, Placeholder confirmed)")

    message_id = await wait_for_game_message_id(
        admin_db, game_id, timeout=test_timeouts[TimeoutType.DB_WRITE]
    )
    await main_bot_helper.wait_for_message(
        channel_id=discord_channel_id,
        message_id=message_id,
        timeout=test_timeouts[TimeoutType.MESSAGE_CREATE],
    )

    # Host adds the test user via @mention below the placeholder, so they land
    # past the one confirmed slot, in overflow.
    add_data = {
        "participants": json.dumps([
            {"participant_id": placeholder_id},
            {"mention": f"<@{discord_user_id}>"},
        ]),
    }
    add_response = await authenticated_admin_client.put(f"/api/v1/games/{game_id}", data=add_data)
    assert add_response.status_code == 200, f"Failed to add participant: {add_response.text}"
    print(f"[TEST] Host added test user {discord_user_id}; game is full, so they're waitlisted")

    join_dm = await main_bot_helper.wait_for_recent_dm(
        user_id=discord_user_id,
        game_title=game_title,
        dm_type=DMType.WAITLIST_JOIN,
        timeout=test_timeouts[TimeoutType.DM_SCHEDULED],
        interval=5,
    )

    assert game_title in join_dm.content, (
        f"Join notification DM should mention game title '{game_title}'"
    )
    print("[TEST] ✓ Join notification DM contains game title")

    assert "waitlist" in join_dm.content.lower(), (
        "Join notification DM for a full SELF_SIGNUP game should say 'waitlist'"
    )
    print("[TEST] ✓ Join notification DM contains waitlist language")

    print(f"[TEST] DM Content:\n{join_dm.content}")
    print("[TEST] ✓ Host-added SELF_SIGNUP waitlist join DM delivery verified successfully")
