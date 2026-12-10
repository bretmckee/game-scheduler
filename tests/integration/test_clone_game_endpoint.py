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


"""Integration tests for the POST /{game_id}/clone endpoint.

Verifies the complete HTTP → API → Database → RabbitMQ flow for game cloning.
Tests that:
- A cloned game appears in the database with correct fields
- Participants are carried over when requested
- A GAME_CREATED event is published to RabbitMQ
- Non-host users receive 403 Forbidden
"""

import asyncio
import base64
import json
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select, text
from sqlalchemy.orm import selectinload

from shared.cache.client import RedisClient
from shared.cache.keys import CacheKeys
from shared.models import GameStatus
from shared.models.game import GameSession
from shared.models.participant import GameParticipant, ParticipantType
from shared.services.game_schedules import clone_game_for_recurrence
from shared.utils.discord_tokens import extract_bot_discord_id
from tests.shared.participant_keys import fixture_key_params

pytestmark = pytest.mark.integration

TEST_DISCORD_TOKEN = "MTQ0NDA3ODM4NjM4MDAxMzY0OA.GvmbbW.fake_token_for_integration_tests"
TEST_BOT_DISCORD_ID = extract_bot_discord_id(TEST_DISCORD_TOKEN)

OTHER_DISCORD_TOKEN = "MTQ0NDA3ODM4NjM4MDAxMzYxMQ.Hxyzab.other_fake_token_for_tests"
OTHER_BOT_DISCORD_ID = extract_bot_discord_id(OTHER_DISCORD_TOKEN)


def _make_discord_token(discord_id: str) -> str:
    """Build a fake bot-token string whose first segment decodes to `discord_id`.

    Used for Phase 7 tests needing a *non*-bot-manager host identity distinct
    from TEST_BOT_DISCORD_ID/OTHER_BOT_DISCORD_ID (both of which are always
    seeded as bot managers by `_setup_environment`).
    """
    encoded_id = base64.b64encode(discord_id.encode()).decode().rstrip("=")
    return f"{encoded_id}.GvzzzZ.fake_token_for_integration_tests"


HOST_ONLY_DISCORD_ID = "329555000000000099"
HOST_ONLY_DISCORD_TOKEN = _make_discord_token(HOST_ONLY_DISCORD_ID)


def _seed_guild_member(guild_discord_id: str, user_discord_id: str) -> None:
    """Seed a minimal member-projection entry for one Discord user.

    Phase 5's carryover tests submit a clone request's `participants` list
    using Discord internal mention format (`<@discord_id>`), which
    create_game's real participant-resolution pipeline resolves via the
    guild member projection cache rather than the database -- so the
    resubmitted source participant must exist there too.
    """

    async def _seed() -> None:
        redis_client = RedisClient()
        await redis_client.connect()
        try:
            gen = await redis_client.get(CacheKeys.proj_gen()) or "1"
            await redis_client.set_json(
                CacheKeys.proj_member(gen, guild_discord_id, user_discord_id),
                {
                    "roles": [],
                    "nick": None,
                    "global_name": None,
                    "username": user_discord_id,
                    "avatar_url": None,
                },
            )
        finally:
            await redis_client.disconnect()

    asyncio.run(_seed())


def _setup_environment(
    create_user,
    create_guild,
    create_channel,
    create_template,
    seed_redis_cache,
    allowed_signup_methods: list[str] | None = None,
):
    """Create guild, channel, user and Redis cache entries for one test."""
    guild_discord_id = "223456789012345678"
    channel_discord_id = "887654321098765432"
    bot_manager_role_id = "199888777666555444"

    test_user = create_user(discord_user_id=TEST_BOT_DISCORD_ID)
    guild = create_guild(discord_guild_id=guild_discord_id, bot_manager_roles=[bot_manager_role_id])
    channel = create_channel(guild_id=guild["id"], discord_channel_id=channel_discord_id)

    seed_redis_cache(
        user_discord_id=TEST_BOT_DISCORD_ID,
        guild_discord_id=guild_discord_id,
        channel_discord_id=channel_discord_id,
        user_roles=[bot_manager_role_id, guild_discord_id],
        bot_manager_roles=[bot_manager_role_id],
    )

    template = create_template(
        guild_id=guild["id"],
        channel_id=channel["id"],
        name="Clone INT_TEST Template",
        description="Integration test template for clone tests",
        allowed_signup_methods=allowed_signup_methods,
    )

    return {
        "user": test_user,
        "guild": guild,
        "channel": channel,
        "template": template,
        "guild_discord_id": guild_discord_id,
        "channel_discord_id": channel_discord_id,
    }


def test_clone_game_endpoint_returns_201_with_new_game(
    admin_db_sync,
    create_user,
    create_guild,
    create_channel,
    create_template,
    create_game,
    seed_redis_cache,
    create_authenticated_client,
):
    """POST /{game_id}/clone must return 201 with a new GameResponse in the DB."""
    env = _setup_environment(
        create_user, create_guild, create_channel, create_template, seed_redis_cache
    )
    authenticated_client = create_authenticated_client(TEST_DISCORD_TOKEN, TEST_BOT_DISCORD_ID)

    source_game = create_game(
        guild_id=env["guild"]["id"],
        channel_id=env["channel"]["id"],
        host_id=env["user"]["id"],
        template_id=env["template"]["id"],
        title="Source Game For Clone Test",
    )

    clone_at = (datetime.now(UTC) + timedelta(days=14)).isoformat()

    response = authenticated_client.post(
        f"/api/v1/games/{source_game['id']}/clone",
        data={
            "scheduled_at": clone_at,
            "player_carryover": "NO",
            "waitlist_carryover": "NO",
        },
    )

    assert response.status_code == 201, f"Expected 201, got {response.status_code}: {response.text}"
    game_data = response.json()
    new_game_id = game_data["id"]

    assert new_game_id != source_game["id"], "Cloned game must have a different ID"
    assert game_data["title"] == source_game["title"]

    result = admin_db_sync.execute(
        text("SELECT id, title, status FROM game_sessions WHERE id = :game_id"),
        {"game_id": new_game_id},
    ).fetchone()

    assert result is not None, "Cloned game not found in database"
    assert result[1] == source_game["title"]
    assert result[2] == GameStatus.SCHEDULED


def test_clone_game_endpoint_past_scheduled_at_returns_422_and_persists_nothing(
    admin_db_sync,
    create_user,
    create_guild,
    create_channel,
    create_template,
    create_game,
    seed_redis_cache,
    create_authenticated_client,
):
    """POST /{game_id}/clone with a past scheduled_at is a 422 and creates no row."""
    env = _setup_environment(
        create_user, create_guild, create_channel, create_template, seed_redis_cache
    )
    authenticated_client = create_authenticated_client(TEST_DISCORD_TOKEN, TEST_BOT_DISCORD_ID)

    source_game = create_game(
        guild_id=env["guild"]["id"],
        channel_id=env["channel"]["id"],
        host_id=env["user"]["id"],
        template_id=env["template"]["id"],
        title="Source Game For Past Clone Test",
    )

    response = authenticated_client.post(
        f"/api/v1/games/{source_game['id']}/clone",
        data={
            "scheduled_at": (datetime.now(UTC) - timedelta(hours=1)).isoformat(),
            "player_carryover": "NO",
            "waitlist_carryover": "NO",
        },
    )

    assert response.status_code == 422, f"Expected 422, got {response.status_code}: {response.text}"
    assert response.json()["detail"] == "Scheduled at: must be in the future"

    game_count = admin_db_sync.execute(
        text("SELECT COUNT(*) FROM game_sessions WHERE id != :source_id"),
        {"source_id": source_game["id"]},
    ).scalar_one()
    assert game_count == 0, "No new game must be created for a past scheduled_at"


def test_clone_game_endpoint_non_host_receives_403(
    admin_db_sync,
    create_user,
    create_guild,
    create_channel,
    create_template,
    create_game,
    seed_redis_cache,
    create_authenticated_client,
):
    """POST /{game_id}/clone by a non-host non-manager user must return 403."""
    env = _setup_environment(
        create_user, create_guild, create_channel, create_template, seed_redis_cache
    )

    source_game = create_game(
        guild_id=env["guild"]["id"],
        channel_id=env["channel"]["id"],
        host_id=env["user"]["id"],
        template_id=env["template"]["id"],
        title="Source Game Forbidden Clone",
    )

    create_user(discord_user_id=OTHER_BOT_DISCORD_ID)
    # Seed cache with no bot_manager roles for the other user
    seed_redis_cache(
        user_discord_id=OTHER_BOT_DISCORD_ID,
        guild_discord_id=env["guild_discord_id"],
        channel_discord_id=env["channel_discord_id"],
        user_roles=[env["guild_discord_id"]],
        bot_manager_roles=[],
    )

    non_host_client = create_authenticated_client(OTHER_DISCORD_TOKEN, OTHER_BOT_DISCORD_ID)

    clone_at = (datetime.now(UTC) + timedelta(days=14)).isoformat()

    response = non_host_client.post(
        f"/api/v1/games/{source_game['id']}/clone",
        data={
            "scheduled_at": clone_at,
            "player_carryover": "NO",
            "waitlist_carryover": "NO",
        },
    )

    assert response.status_code == 403, (
        f"Expected 403 Forbidden, got {response.status_code}: {response.text}"
    )


def test_clone_game_endpoint_publishes_game_created_event(
    admin_db_sync,
    create_user,
    create_guild,
    create_channel,
    create_template,
    create_game,
    seed_redis_cache,
    create_authenticated_client,
):
    """POST /{game_id}/clone must enqueue a game_created row in bot_action_queue."""
    env = _setup_environment(
        create_user, create_guild, create_channel, create_template, seed_redis_cache
    )
    authenticated_client = create_authenticated_client(TEST_DISCORD_TOKEN, TEST_BOT_DISCORD_ID)

    source_game = create_game(
        guild_id=env["guild"]["id"],
        channel_id=env["channel"]["id"],
        host_id=env["user"]["id"],
        template_id=env["template"]["id"],
        title="Source Game For Event Test",
    )

    clone_at = (datetime.now(UTC) + timedelta(days=14)).isoformat()

    response = authenticated_client.post(
        f"/api/v1/games/{source_game['id']}/clone",
        data={
            "scheduled_at": clone_at,
            "player_carryover": "NO",
            "waitlist_carryover": "NO",
        },
    )

    assert response.status_code == 201, f"Expected 201, got {response.status_code}: {response.text}"

    cloned_game_id = response.json()["id"]
    bot_row = admin_db_sync.execute(
        text(
            "SELECT action_type, game_id FROM bot_action_queue "
            "WHERE action_type = 'game_created' AND game_id = :game_id"
        ),
        {"game_id": cloned_game_id},
    ).fetchone()

    assert bot_row is not None, "No game_created row found in bot_action_queue"
    assert bot_row[1] == cloned_game_id, "bot_action_queue must reference the new cloned game ID"


def test_clone_game_endpoint_yes_carryover_copies_new_game_participants(
    admin_db_sync,
    create_user,
    create_guild,
    create_channel,
    create_template,
    create_game,
    seed_redis_cache,
    create_authenticated_client,
):
    """POST /{game_id}/clone with YES player carryover must copy participants to the new game.

    As of Phase 5, roster membership on the new game comes from the submitted
    `participants` list (create_game's own initial_participants pipeline);
    player_carryover=YES only determines whether the resubmitted source
    participant is *eligible* for deadline carryover, matched by discord_id
    against the source game's own confirmed/overflow partition.
    """
    env = _setup_environment(
        create_user, create_guild, create_channel, create_template, seed_redis_cache
    )
    authenticated_client = create_authenticated_client(TEST_DISCORD_TOKEN, TEST_BOT_DISCORD_ID)

    source_game = create_game(
        guild_id=env["guild"]["id"],
        channel_id=env["channel"]["id"],
        host_id=env["user"]["id"],
        template_id=env["template"]["id"],
        title="Source Game With Participants",
        max_players=4,
    )

    # Insert a participant directly into the source game
    participant_user = create_user(discord_user_id="321000000000000001")
    admin_db_sync.execute(
        text(
            "INSERT INTO game_participants "
            "(id, game_session_id, user_id, position, position_type, sort_key, is_selected) "
            "VALUES (:id, :game_id, :user_id, :position, :position_type, "
            "(extract(epoch FROM clock_timestamp()) * 1000000)::bigint "
            "- :tier_offset, :is_selected)"
        ),
        {
            "id": "test-participant-uuid-clone",
            "game_id": source_game["id"],
            "user_id": participant_user["id"],
            "position": 1,
            "position_type": ParticipantType.HOST_ADDED,
            **fixture_key_params(ParticipantType.HOST_ADDED),
        },
    )
    admin_db_sync.commit()
    _seed_guild_member(env["guild_discord_id"], participant_user["discord_id"])

    clone_at = (datetime.now(UTC) + timedelta(days=14)).isoformat()

    response = authenticated_client.post(
        f"/api/v1/games/{source_game['id']}/clone",
        data={
            "scheduled_at": clone_at,
            "player_carryover": "YES",
            "waitlist_carryover": "NO",
            "participants": json.dumps([f"<@{participant_user['discord_id']}>"]),
        },
    )

    assert response.status_code == 201, f"Expected 201, got {response.status_code}: {response.text}"
    new_game_id = response.json()["id"]

    participants = admin_db_sync.execute(
        text(
            "SELECT user_id, position, position_type FROM game_participants "
            "WHERE game_session_id = :game_id ORDER BY position"
        ),
        {"game_id": new_game_id},
    ).fetchall()

    assert len(participants) == 1, f"Expected 1 carried-over participant, got {len(participants)}"
    assert participants[0][0] == participant_user["id"]
    assert participants[0][1] == 1
    assert participants[0][2] == ParticipantType.HOST_ADDED


def test_clone_game_endpoint_yes_with_deadline_creates_action_and_notification_schedules(
    admin_db_sync,
    create_user,
    create_guild,
    create_channel,
    create_template,
    create_game,
    seed_redis_cache,
    create_authenticated_client,
):
    """YES_WITH_DEADLINE carryover creates ParticipantActionSchedule
    and clone_confirmation records.

    As of Phase 5, the resubmitted source participant must also appear in the
    clone request's `participants` list -- create_game's own
    initial_participants pipeline builds the new game's roster "for free",
    and _apply_deadline_carryover only fires for participants present in
    both that submission and the source game's matching carryover-eligible
    group (matched by discord_id).
    """
    env = _setup_environment(
        create_user, create_guild, create_channel, create_template, seed_redis_cache
    )
    authenticated_client = create_authenticated_client(TEST_DISCORD_TOKEN, TEST_BOT_DISCORD_ID)

    source_game = create_game(
        guild_id=env["guild"]["id"],
        channel_id=env["channel"]["id"],
        host_id=env["user"]["id"],
        template_id=env["template"]["id"],
        title="Source Game YES_WITH_DEADLINE",
        max_players=4,
    )

    participant_user = create_user(discord_user_id="329000000000000007")
    admin_db_sync.execute(
        text(
            "INSERT INTO game_participants "
            "(id, game_session_id, user_id, position, position_type, sort_key, is_selected) "
            "VALUES (:id, :game_id, :user_id, :position, :position_type, "
            "(extract(epoch FROM clock_timestamp()) * 1000000)::bigint "
            "- :tier_offset, :is_selected)"
        ),
        {
            "id": "test-participant-uuid-deadline",
            "game_id": source_game["id"],
            "user_id": participant_user["id"],
            "position": 1,
            "position_type": ParticipantType.HOST_ADDED,
            **fixture_key_params(ParticipantType.HOST_ADDED),
        },
    )
    admin_db_sync.commit()
    _seed_guild_member(env["guild_discord_id"], participant_user["discord_id"])

    deadline = (datetime.now(UTC) + timedelta(days=1)).isoformat()
    clone_at = (datetime.now(UTC) + timedelta(days=14)).isoformat()

    response = authenticated_client.post(
        f"/api/v1/games/{source_game['id']}/clone",
        data={
            "scheduled_at": clone_at,
            "player_carryover": "YES_WITH_DEADLINE",
            "player_deadline": deadline,
            "waitlist_carryover": "NO",
            "participants": json.dumps([f"<@{participant_user['discord_id']}>"]),
        },
    )

    assert response.status_code == 201, f"Expected 201, got {response.status_code}: {response.text}"
    new_game_id = response.json()["id"]

    # Verify participant was carried over
    new_participant = admin_db_sync.execute(
        text(
            "SELECT id, user_id FROM game_participants "
            "WHERE game_session_id = :game_id AND user_id = :user_id"
        ),
        {"game_id": new_game_id, "user_id": participant_user["id"]},
    ).fetchone()
    assert new_participant is not None, "Carried-over participant must exist in the new game"
    new_participant_id = new_participant[0]

    # Verify ParticipantActionSchedule created
    action_schedule = admin_db_sync.execute(
        text(
            "SELECT action, action_time FROM participant_action_schedule "
            "WHERE participant_id = :participant_id"
        ),
        {"participant_id": new_participant_id},
    ).fetchone()
    assert action_schedule is not None, "ParticipantActionSchedule must be created"
    assert action_schedule[0] == "drop", "Action must be 'drop'"

    # Verify clone_confirmation NotificationSchedule created
    notif_schedule = admin_db_sync.execute(
        text(
            "SELECT notification_type FROM notification_schedule "
            "WHERE game_id = :game_id AND participant_id = :participant_id "
            "AND notification_type = 'clone_confirmation'"
        ),
        {"game_id": new_game_id, "participant_id": new_participant_id},
    ).fetchone()
    assert notif_schedule is not None, "NotificationSchedule must be created"
    assert notif_schedule[0] == "clone_confirmation", (
        "Notification type must be 'clone_confirmation'"
    )


def test_clone_game_endpoint_unresolvable_mention_in_override_returns_422(
    admin_db_sync,
    create_user,
    create_guild,
    create_channel,
    create_template,
    create_game,
    seed_redis_cache,
    create_authenticated_client,
):
    """An unresolvable @mention in an overridden free-text field must surface as a 422
    with error: "invalid_mentions", now that clone_game delegates free-text resolution
    to create_game's own _resolve_free_text_fields_for_create pipeline.
    """
    env = _setup_environment(
        create_user, create_guild, create_channel, create_template, seed_redis_cache
    )
    authenticated_client = create_authenticated_client(TEST_DISCORD_TOKEN, TEST_BOT_DISCORD_ID)

    source_game = create_game(
        guild_id=env["guild"]["id"],
        channel_id=env["channel"]["id"],
        host_id=env["user"]["id"],
        template_id=env["template"]["id"],
        title="Source Game For Invalid Mention Test",
    )

    clone_at = (datetime.now(UTC) + timedelta(days=14)).isoformat()

    response = authenticated_client.post(
        f"/api/v1/games/{source_game['id']}/clone",
        data={
            "scheduled_at": clone_at,
            "player_carryover": "NO",
            "waitlist_carryover": "NO",
            "description": "Come play with @nonexistent_user_xyz",
        },
    )

    assert response.status_code == 422, (
        f"Expected 422 invalid_mentions, got {response.status_code}: {response.text}"
    )
    detail = response.json()["detail"]
    assert detail["error"] == "invalid_mentions", detail


def test_clone_game_endpoint_with_uploaded_thumbnail_uses_new_image_not_ref_copy(
    admin_db_sync,
    create_user,
    create_guild,
    create_channel,
    create_template,
    seed_redis_cache,
    create_authenticated_client,
):
    """POST /{game_id}/clone with a real thumbnail file attached must store a freshly
    uploaded image on the new game rather than carrying over the source's thumbnail
    by reference.
    """
    env = _setup_environment(
        create_user, create_guild, create_channel, create_template, seed_redis_cache
    )
    authenticated_client = create_authenticated_client(TEST_DISCORD_TOKEN, TEST_BOT_DISCORD_ID)

    source_scheduled_at = (datetime.now(UTC) + timedelta(days=7)).isoformat()
    source_response = authenticated_client.post(
        "/api/v1/games",
        data={
            "template_id": env["template"]["id"],
            "title": "Source Game With Thumbnail",
            "scheduled_at": source_scheduled_at,
        },
        files={"thumbnail": ("source.png", b"\x89PNG\r\n\x1a\n" + b"\x00" * 16, "image/png")},
    )
    assert source_response.status_code == 201, (
        f"Expected 201, got {source_response.status_code}: {source_response.text}"
    )
    source_game = source_response.json()
    source_thumbnail_id = source_game["thumbnail_id"]
    assert source_thumbnail_id is not None, "Source game must have a stored thumbnail"

    clone_at = (datetime.now(UTC) + timedelta(days=14)).isoformat()

    response = authenticated_client.post(
        f"/api/v1/games/{source_game['id']}/clone",
        data={
            "scheduled_at": clone_at,
            "player_carryover": "NO",
            "waitlist_carryover": "NO",
        },
        files={"thumbnail": ("clone.png", b"\x89PNG\r\n\x1a\n" + b"\x11" * 16, "image/png")},
    )

    assert response.status_code == 201, f"Expected 201, got {response.status_code}: {response.text}"
    new_game = response.json()
    new_thumbnail_id = new_game["thumbnail_id"]

    assert new_thumbnail_id is not None, "Cloned game must have a stored thumbnail"
    assert new_thumbnail_id != source_thumbnail_id, (
        "A new thumbnail upload must not be a reference copy of the source's thumbnail"
    )

    source_image_ref_count = admin_db_sync.execute(
        text("SELECT reference_count FROM game_images WHERE id = :id"),
        {"id": source_thumbnail_id},
    ).scalar_one()
    assert source_image_ref_count == 1, (
        "Source thumbnail's reference count must stay at 1 -- it was not ref-copied"
    )


def test_clone_game_endpoint_field_overrides_apply_and_unmentioned_fields_inherit(
    admin_db_sync,
    create_user,
    create_guild,
    create_channel,
    create_template,
    create_game,
    seed_redis_cache,
    create_authenticated_client,
):
    """Overriding a subset of fields must apply exactly those overrides while every
    unmentioned field falls back to source_game's own resolved value.
    """
    env = _setup_environment(
        create_user,
        create_guild,
        create_channel,
        create_template,
        seed_redis_cache,
        allowed_signup_methods=["SELF_SIGNUP", "HOST_SELECTED"],
    )
    authenticated_client = create_authenticated_client(TEST_DISCORD_TOKEN, TEST_BOT_DISCORD_ID)

    source_game = create_game(
        guild_id=env["guild"]["id"],
        channel_id=env["channel"]["id"],
        host_id=env["user"]["id"],
        template_id=env["template"]["id"],
        title="Original Title",
        max_players=4,
    )
    # create_game's fixture has no `where` parameter -- set it directly so we
    # have a distinguishing, source-only value to assert inheritance against.
    admin_db_sync.execute(
        text('UPDATE game_sessions SET "where" = :where WHERE id = :id'),
        {"where": "Original Location", "id": source_game["id"]},
    )
    admin_db_sync.commit()

    clone_at = (datetime.now(UTC) + timedelta(days=14)).isoformat()

    response = authenticated_client.post(
        f"/api/v1/games/{source_game['id']}/clone",
        data={
            "scheduled_at": clone_at,
            "player_carryover": "NO",
            "waitlist_carryover": "NO",
            "title": "Overridden Title",
            "description": "Overridden description",
            "max_players": "6",
            "signup_method": "HOST_SELECTED",
        },
    )

    assert response.status_code == 201, f"Expected 201, got {response.status_code}: {response.text}"
    game_data = response.json()

    assert game_data["title"] == "Overridden Title"
    assert game_data["description"] == "Overridden description"
    assert game_data["max_players"] == 6
    assert game_data["signup_method"] == "HOST_SELECTED"
    # Unmentioned field must inherit source_game's own value, not a default.
    assert game_data["where"] == "Original Location"

    persisted = admin_db_sync.execute(
        text('SELECT max_players, signup_method, "where" FROM game_sessions WHERE id = :id'),
        {"id": game_data["id"]},
    ).fetchone()
    assert persisted[0] == 6
    assert persisted[1] == "HOST_SELECTED"
    assert persisted[2] == "Original Location"


def test_clone_game_endpoint_bot_manager_host_override_succeeds(
    admin_db_sync,
    create_user,
    create_guild,
    create_channel,
    create_template,
    create_game,
    seed_redis_cache,
    create_authenticated_client,
):
    """A bot manager overriding `host` with a valid mention must get that mentioned
    user as the new game's host -- with no template role restrictions, the
    Phase 3/4 host-role recheck is skipped entirely for an overridden host
    (`create_game`'s `not host_override or template.allowed_host_role_ids` guard).
    """
    env = _setup_environment(
        create_user, create_guild, create_channel, create_template, seed_redis_cache
    )
    authenticated_client = create_authenticated_client(TEST_DISCORD_TOKEN, TEST_BOT_DISCORD_ID)

    source_game = create_game(
        guild_id=env["guild"]["id"],
        channel_id=env["channel"]["id"],
        host_id=env["user"]["id"],
        template_id=env["template"]["id"],
        title="Source Game For Host Override",
    )

    new_host_discord_id = "329555000000000001"
    new_host_user = create_user(discord_user_id=new_host_discord_id)
    _seed_guild_member(env["guild_discord_id"], new_host_discord_id)

    clone_at = (datetime.now(UTC) + timedelta(days=14)).isoformat()

    response = authenticated_client.post(
        f"/api/v1/games/{source_game['id']}/clone",
        data={
            "scheduled_at": clone_at,
            "player_carryover": "NO",
            "waitlist_carryover": "NO",
            "host": f"<@{new_host_discord_id}>",
        },
    )

    assert response.status_code == 201, f"Expected 201, got {response.status_code}: {response.text}"
    game_data = response.json()
    assert game_data["host"]["discord_id"] == new_host_discord_id
    assert game_data["host"]["user_id"] == new_host_user["id"]

    persisted_host_id = admin_db_sync.execute(
        text("SELECT host_id FROM game_sessions WHERE id = :id"),
        {"id": game_data["id"]},
    ).scalar_one()
    assert persisted_host_id == new_host_user["id"]


def test_clone_game_endpoint_non_bot_manager_host_override_returns_403(
    admin_db_sync,
    create_user,
    create_guild,
    create_channel,
    create_template,
    create_game,
    seed_redis_cache,
    create_authenticated_client,
):
    """A non-bot-manager host attempting to override `host` while cloning their own
    game must be rejected exactly as create_game rejects it today
    (`_verify_bot_manager_permission`'s "Only bot managers..." ValueError, 403).
    """
    env = _setup_environment(
        create_user, create_guild, create_channel, create_template, seed_redis_cache
    )

    host_only_user = create_user(discord_user_id=HOST_ONLY_DISCORD_ID)
    seed_redis_cache(
        user_discord_id=HOST_ONLY_DISCORD_ID,
        guild_discord_id=env["guild_discord_id"],
        channel_discord_id=env["channel_discord_id"],
        user_roles=[env["guild_discord_id"]],
        bot_manager_roles=[],
    )
    host_only_client = create_authenticated_client(HOST_ONLY_DISCORD_TOKEN, HOST_ONLY_DISCORD_ID)

    source_game = create_game(
        guild_id=env["guild"]["id"],
        channel_id=env["channel"]["id"],
        host_id=host_only_user["id"],
        template_id=env["template"]["id"],
        title="Source Game Non-Manager Host Override Attempt",
    )

    other_discord_id = "329555000000000002"
    create_user(discord_user_id=other_discord_id)
    _seed_guild_member(env["guild_discord_id"], other_discord_id)

    clone_at = (datetime.now(UTC) + timedelta(days=14)).isoformat()

    response = host_only_client.post(
        f"/api/v1/games/{source_game['id']}/clone",
        data={
            "scheduled_at": clone_at,
            "player_carryover": "NO",
            "waitlist_carryover": "NO",
            "host": f"<@{other_discord_id}>",
        },
    )

    assert response.status_code == 403, (
        f"Expected 403 Forbidden, got {response.status_code}: {response.text}"
    )
    assert "bot manager" in response.json()["detail"].lower()


def test_clone_game_endpoint_source_host_no_longer_eligible_returns_403(
    admin_db_sync,
    create_user,
    create_guild,
    create_channel,
    create_template,
    create_game,
    seed_redis_cache,
    create_authenticated_client,
):
    """Cloning without a host override re-checks the carried-over host against the
    template's host-role requirements (Phase 4's intentional, new host-role
    recheck) -- a non-bot-manager host with no qualifying role must be rejected
    with the same "does not have permission" error create_game raises today,
    even though today's clone_game (pre-redesign) never performed this check
    at all.
    """
    env = _setup_environment(
        create_user, create_guild, create_channel, create_template, seed_redis_cache
    )

    # A non-bot-manager host with no bot-manager role and (since the template
    # has no allowed_host_role_ids) no qualifying role at all -- ineligible to
    # host under create_game's own check_game_host_permission.
    ineligible_host = create_user(discord_user_id=HOST_ONLY_DISCORD_ID)
    seed_redis_cache(
        user_discord_id=HOST_ONLY_DISCORD_ID,
        guild_discord_id=env["guild_discord_id"],
        channel_discord_id=env["channel_discord_id"],
        user_roles=[env["guild_discord_id"]],
        bot_manager_roles=[],
    )
    ineligible_host_client = create_authenticated_client(
        HOST_ONLY_DISCORD_TOKEN, HOST_ONLY_DISCORD_ID
    )

    source_game = create_game(
        guild_id=env["guild"]["id"],
        channel_id=env["channel"]["id"],
        host_id=ineligible_host["id"],
        template_id=env["template"]["id"],
        title="Source Game With Ineligible Host",
    )

    clone_at = (datetime.now(UTC) + timedelta(days=14)).isoformat()

    # The ineligible host clones their own game (can_manage_game passes since
    # they are the host); create_game's delegated host-role recheck must still
    # reject it.
    response = ineligible_host_client.post(
        f"/api/v1/games/{source_game['id']}/clone",
        data={
            "scheduled_at": clone_at,
            "player_carryover": "NO",
            "waitlist_carryover": "NO",
        },
    )

    assert response.status_code == 403, (
        f"Expected 403 Forbidden, got {response.status_code}: {response.text}"
    )
    assert "permission" in response.json()["detail"].lower()

    # No new game must have been created.
    game_count = admin_db_sync.execute(
        text("SELECT COUNT(*) FROM game_sessions WHERE host_id = :host_id AND id != :source_id"),
        {"host_id": ineligible_host["id"], "source_id": source_game["id"]},
    ).scalar_one()
    assert game_count == 0


def test_clone_game_endpoint_deleted_template_returns_404(
    admin_db_sync,
    create_user,
    create_guild,
    create_channel,
    create_template,
    create_game,
    seed_redis_cache,
    create_authenticated_client,
):
    """Cloning a game whose template is no longer available must surface as a 404
    (Design Note 9's accepted trade-off), not a 500 or silent success.

    game_sessions.template_id has a plain (non-cascading) foreign key to
    game_templates, so a referenced template row cannot normally be deleted
    out from under a game. This test genuinely deletes the template anyway,
    momentarily dropping and restoring the FK constraint around the delete,
    so the source game keeps a real (now-dangling) template_id string and
    clone_game's delegated create_game() takes the exact same "Template not
    found" ValueError path (via a real DB lookup miss) a production incident
    of this kind would hit -- not the unrelated Pydantic input-validation
    error a null template_id would raise instead.
    """
    env = _setup_environment(
        create_user, create_guild, create_channel, create_template, seed_redis_cache
    )
    authenticated_client = create_authenticated_client(TEST_DISCORD_TOKEN, TEST_BOT_DISCORD_ID)

    source_game = create_game(
        guild_id=env["guild"]["id"],
        channel_id=env["channel"]["id"],
        host_id=env["user"]["id"],
        template_id=env["template"]["id"],
        title="Source Game With Vanished Template",
    )

    fk_name = admin_db_sync.execute(
        text(
            "SELECT tc.constraint_name FROM information_schema.table_constraints tc "
            "JOIN information_schema.key_column_usage kcu "
            "ON tc.constraint_name = kcu.constraint_name "
            "WHERE tc.table_name = 'game_sessions' AND tc.constraint_type = 'FOREIGN KEY' "
            "AND kcu.column_name = 'template_id'"
        )
    ).scalar_one()
    admin_db_sync.execute(text(f'ALTER TABLE game_sessions DROP CONSTRAINT "{fk_name}"'))
    admin_db_sync.execute(
        text("DELETE FROM game_templates WHERE id = :id"), {"id": env["template"]["id"]}
    )
    # NOT VALID: the source game's own template_id row is now intentionally
    # dangling (that's the scenario under test), so a normal ADD CONSTRAINT
    # would fail re-validating it against every existing row.
    admin_db_sync.execute(
        text(
            f'ALTER TABLE game_sessions ADD CONSTRAINT "{fk_name}" '
            "FOREIGN KEY (template_id) REFERENCES game_templates(id) NOT VALID"
        )
    )
    admin_db_sync.commit()

    clone_at = (datetime.now(UTC) + timedelta(days=14)).isoformat()

    response = authenticated_client.post(
        f"/api/v1/games/{source_game['id']}/clone",
        data={
            "scheduled_at": clone_at,
            "player_carryover": "NO",
            "waitlist_carryover": "NO",
        },
    )

    assert response.status_code == 404, (
        f"Expected 404 Not Found, got {response.status_code}: {response.text}"
    )


def test_clone_game_endpoint_submitted_roster_drops_one_adds_one_with_deadline_carryover(
    admin_db_sync,
    create_user,
    create_guild,
    create_channel,
    create_template,
    create_game,
    seed_redis_cache,
    create_authenticated_client,
):
    """A submitted participant list that drops one source participant and adds a
    brand-new one must (a) build the new game's roster from exactly the
    submitted list, in submitted order, and (b) only create a deadline-carryover
    schedule for the resubmitted participant who also has a source-side
    carryover-eligible match -- the dropped participant gets no schedule (never
    even makes it onto the new game), and the brand-new participant gets no
    schedule either (no source-side match), per Phase 5's submitted-list-driven
    semantics.
    """
    env = _setup_environment(
        create_user, create_guild, create_channel, create_template, seed_redis_cache
    )
    authenticated_client = create_authenticated_client(TEST_DISCORD_TOKEN, TEST_BOT_DISCORD_ID)

    source_game = create_game(
        guild_id=env["guild"]["id"],
        channel_id=env["channel"]["id"],
        host_id=env["user"]["id"],
        template_id=env["template"]["id"],
        title="Source Game Roster Drop And Add",
        max_players=4,
    )

    dropped_user = create_user(discord_user_id="329555000000000010")
    kept_user = create_user(discord_user_id="329555000000000011")
    admin_db_sync.execute(
        text(
            "INSERT INTO game_participants "
            "(id, game_session_id, user_id, position, position_type, sort_key, is_selected) "
            "VALUES (:id, :game_id, :user_id, :position, :position_type, "
            "(extract(epoch FROM clock_timestamp()) * 1000000)::bigint "
            "- :tier_offset, :is_selected)"
        ),
        {
            "id": "test-participant-uuid-dropped",
            "game_id": source_game["id"],
            "user_id": dropped_user["id"],
            "position": 1,
            "position_type": ParticipantType.HOST_ADDED,
            **fixture_key_params(ParticipantType.HOST_ADDED),
        },
    )
    admin_db_sync.execute(
        text(
            "INSERT INTO game_participants "
            "(id, game_session_id, user_id, position, position_type, sort_key, is_selected) "
            "VALUES (:id, :game_id, :user_id, :position, :position_type, "
            "(extract(epoch FROM clock_timestamp()) * 1000000)::bigint "
            "- :tier_offset, :is_selected)"
        ),
        {
            "id": "test-participant-uuid-kept",
            "game_id": source_game["id"],
            "user_id": kept_user["id"],
            "position": 2,
            "position_type": ParticipantType.HOST_ADDED,
            **fixture_key_params(ParticipantType.HOST_ADDED),
        },
    )
    admin_db_sync.commit()
    _seed_guild_member(env["guild_discord_id"], kept_user["discord_id"])

    new_user = create_user(discord_user_id="329555000000000012")
    _seed_guild_member(env["guild_discord_id"], new_user["discord_id"])

    deadline = (datetime.now(UTC) + timedelta(days=1)).isoformat()
    clone_at = (datetime.now(UTC) + timedelta(days=14)).isoformat()

    response = authenticated_client.post(
        f"/api/v1/games/{source_game['id']}/clone",
        data={
            "scheduled_at": clone_at,
            "player_carryover": "YES_WITH_DEADLINE",
            "player_deadline": deadline,
            "waitlist_carryover": "NO",
            "participants": json.dumps([
                f"<@{kept_user['discord_id']}>",
                f"<@{new_user['discord_id']}>",
            ]),
        },
    )

    assert response.status_code == 201, f"Expected 201, got {response.status_code}: {response.text}"
    new_game_id = response.json()["id"]

    roster = admin_db_sync.execute(
        text(
            "SELECT user_id, position FROM game_participants "
            "WHERE game_session_id = :game_id ORDER BY position"
        ),
        {"game_id": new_game_id},
    ).fetchall()

    assert [row[0] for row in roster] == [kept_user["id"], new_user["id"]], (
        "Roster must contain exactly the submitted participants, in submitted order"
    )

    kept_participant_id = admin_db_sync.execute(
        text(
            "SELECT id FROM game_participants "
            "WHERE game_session_id = :game_id AND user_id = :user_id"
        ),
        {"game_id": new_game_id, "user_id": kept_user["id"]},
    ).scalar_one()
    new_participant_id = admin_db_sync.execute(
        text(
            "SELECT id FROM game_participants "
            "WHERE game_session_id = :game_id AND user_id = :user_id"
        ),
        {"game_id": new_game_id, "user_id": new_user["id"]},
    ).scalar_one()

    schedules = admin_db_sync.execute(
        text(
            "SELECT participant_id FROM participant_action_schedule "
            "WHERE participant_id IN (:kept_id, :new_id)"
        ),
        {"kept_id": kept_participant_id, "new_id": new_participant_id},
    ).fetchall()

    assert [row[0] for row in schedules] == [kept_participant_id], (
        "Only the resubmitted participant with a source-side carryover match "
        "gets a deadline schedule; the brand-new participant must not"
    )


def test_clone_game_endpoint_future_post_at_defers_publish(
    admin_db_sync,
    create_user,
    create_guild,
    create_channel,
    create_template,
    create_game,
    seed_redis_cache,
    create_authenticated_client,
):
    """A future post_at must result in the cloned game being created with no
    immediate bot_action_queue row -- create_game's existing deferred-publish
    branch, exercised end-to-end through clone_game's delegation.
    """
    env = _setup_environment(
        create_user, create_guild, create_channel, create_template, seed_redis_cache
    )
    authenticated_client = create_authenticated_client(TEST_DISCORD_TOKEN, TEST_BOT_DISCORD_ID)

    source_game = create_game(
        guild_id=env["guild"]["id"],
        channel_id=env["channel"]["id"],
        host_id=env["user"]["id"],
        template_id=env["template"]["id"],
        title="Source Game For Deferred Publish",
    )

    post_at = (datetime.now(UTC) + timedelta(days=1)).isoformat()
    clone_at = (datetime.now(UTC) + timedelta(days=14)).isoformat()

    response = authenticated_client.post(
        f"/api/v1/games/{source_game['id']}/clone",
        data={
            "scheduled_at": clone_at,
            "post_at": post_at,
            "player_carryover": "NO",
            "waitlist_carryover": "NO",
        },
    )

    assert response.status_code == 201, f"Expected 201, got {response.status_code}: {response.text}"
    new_game_id = response.json()["id"]
    assert response.json()["post_at"] is not None, (
        "Deferred game must still have a concrete post_at"
    )

    bot_row = admin_db_sync.execute(
        text(
            "SELECT action_type FROM bot_action_queue "
            "WHERE action_type = 'game_created' AND game_id = :game_id"
        ),
        {"game_id": new_game_id},
    ).fetchone()

    assert bot_row is None, (
        "A deferred (future post_at) clone must not enqueue an immediate game_created event"
    )

    game_status = admin_db_sync.execute(
        text("SELECT status FROM game_sessions WHERE id = :id"),
        {"id": new_game_id},
    ).scalar_one()
    assert game_status == GameStatus.SCHEDULED


def test_clone_game_endpoint_waitlist_carryover_with_real_overflow_partition(
    admin_db_sync,
    create_user,
    create_guild,
    create_channel,
    create_template,
    create_game,
    seed_redis_cache,
    create_authenticated_client,
):
    """YES_WITH_DEADLINE waitlist carryover must create deadline-carryover
    schedules for participants in partition_participants' real *overflow*
    group -- every other carryover integration test uses so few participants
    that everyone lands in the `confirmed` group, so the overflow/waitlist
    branch has never run against real DB-backed rows before. `player_carryover`
    is left at NO so this also proves group-level exclusion still applies to
    the confirmed group even though its members are resubmitted.
    """
    env = _setup_environment(
        create_user, create_guild, create_channel, create_template, seed_redis_cache
    )
    authenticated_client = create_authenticated_client(TEST_DISCORD_TOKEN, TEST_BOT_DISCORD_ID)

    source_game = create_game(
        guild_id=env["guild"]["id"],
        channel_id=env["channel"]["id"],
        host_id=env["user"]["id"],
        template_id=env["template"]["id"],
        title="Source Game With Real Overflow",
        max_players=2,
    )

    # Four participants at positions 1-4; with max_players=2 and the source
    # game's default SELF_SIGNUP method, partition_participants' default
    # branch puts positions 1-2 in `confirmed` and positions 3-4 in the real
    # `overflow` (waitlist) group.
    participants = []
    for i in range(1, 5):
        user = create_user(discord_user_id=f"329777000000000{i:03d}")
        admin_db_sync.execute(
            text(
                "INSERT INTO game_participants "
                "(id, game_session_id, user_id, position, position_type, sort_key, is_selected) "
                "VALUES (:id, :game_id, :user_id, :position, :position_type, "
                "(extract(epoch FROM clock_timestamp()) * 1000000)::bigint "
                "- :tier_offset, :is_selected)"
            ),
            {
                "id": f"test-participant-overflow-{i}",
                "game_id": source_game["id"],
                "user_id": user["id"],
                "position": i,
                "position_type": ParticipantType.HOST_ADDED,
                **fixture_key_params(ParticipantType.HOST_ADDED),
            },
        )
        _seed_guild_member(env["guild_discord_id"], user["discord_id"])
        participants.append(user)
    admin_db_sync.commit()

    confirmed_users = participants[:2]
    waitlisted_users = participants[2:]

    waitlist_deadline = (datetime.now(UTC) + timedelta(days=1)).isoformat()
    clone_at = (datetime.now(UTC) + timedelta(days=14)).isoformat()

    response = authenticated_client.post(
        f"/api/v1/games/{source_game['id']}/clone",
        data={
            "scheduled_at": clone_at,
            "player_carryover": "NO",
            "waitlist_carryover": "YES_WITH_DEADLINE",
            "waitlist_deadline": waitlist_deadline,
            "participants": json.dumps([f"<@{u['discord_id']}>" for u in participants]),
        },
    )

    assert response.status_code == 201, f"Expected 201, got {response.status_code}: {response.text}"
    new_game_id = response.json()["id"]

    def _participant_id(user_id: str) -> str:
        return admin_db_sync.execute(
            text(
                "SELECT id FROM game_participants "
                "WHERE game_session_id = :game_id AND user_id = :user_id"
            ),
            {"game_id": new_game_id, "user_id": user_id},
        ).scalar_one()

    waitlisted_participant_ids = {_participant_id(u["id"]) for u in waitlisted_users}
    confirmed_participant_ids = {_participant_id(u["id"]) for u in confirmed_users}

    scheduled_participant_ids = {
        row[0]
        for row in admin_db_sync.execute(
            text("SELECT participant_id FROM participant_action_schedule WHERE game_id = :game_id"),
            {"game_id": new_game_id},
        ).fetchall()
    }

    assert scheduled_participant_ids == waitlisted_participant_ids, (
        "Only the source game's real overflow/waitlist partition must get a "
        "deadline-carryover schedule when waitlist_carryover=YES_WITH_DEADLINE "
        "and player_carryover=NO"
    )
    assert not (scheduled_participant_ids & confirmed_participant_ids), (
        "Confirmed-group participants must not receive a waitlist deadline schedule"
    )


def test_clone_game_endpoint_host_override_lacking_required_role_returns_403(
    admin_db_sync,
    create_user,
    create_guild,
    create_channel,
    create_template,
    create_game,
    seed_redis_cache,
    create_authenticated_client,
):
    """A bot manager overriding `host` to a user who has none of the template's
    `allowed_host_role_ids` must be rejected with 403 -- proving the Phase 3/4
    host-role-permission recheck actually fires for a real role-restricted
    template through the full clone pipeline. The existing
    `test_clone_game_endpoint_bot_manager_host_override_succeeds` test's own
    docstring notes it deliberately uses a template with no role restriction,
    leaving this scenario (host override + role-restricted template) unexercised.
    """
    env = _setup_environment(
        create_user, create_guild, create_channel, create_template, seed_redis_cache
    )
    authenticated_client = create_authenticated_client(TEST_DISCORD_TOKEN, TEST_BOT_DISCORD_ID)

    required_role_id = "555444333222111000"
    admin_db_sync.execute(
        text("UPDATE game_templates SET allowed_host_role_ids = :ids WHERE id = :id"),
        {"ids": json.dumps([required_role_id]), "id": env["template"]["id"]},
    )
    admin_db_sync.commit()

    source_game = create_game(
        guild_id=env["guild"]["id"],
        channel_id=env["channel"]["id"],
        host_id=env["user"]["id"],
        template_id=env["template"]["id"],
        title="Source Game For Host Role Override Rejection",
    )

    new_host_discord_id = "329700000000000001"
    create_user(discord_user_id=new_host_discord_id)
    # _seed_guild_member seeds an empty roles list, so this user has neither
    # the template's required role nor bot-manager status.
    _seed_guild_member(env["guild_discord_id"], new_host_discord_id)

    clone_at = (datetime.now(UTC) + timedelta(days=14)).isoformat()

    response = authenticated_client.post(
        f"/api/v1/games/{source_game['id']}/clone",
        data={
            "scheduled_at": clone_at,
            "player_carryover": "NO",
            "waitlist_carryover": "NO",
            "host": f"<@{new_host_discord_id}>",
        },
    )

    assert response.status_code == 403, (
        f"Expected 403 Forbidden, got {response.status_code}: {response.text}"
    )
    assert "permission" in response.json()["detail"].lower()

    game_count = admin_db_sync.execute(
        text("SELECT COUNT(*) FROM game_sessions WHERE id != :source_id"),
        {"source_id": source_game["id"]},
    ).scalar_one()
    assert game_count == 0, "No new game must have been created when the host override is rejected"


def test_clone_game_endpoint_with_uploaded_banner_only_uses_new_image_and_carries_thumbnail(
    admin_db_sync,
    create_user,
    create_guild,
    create_channel,
    create_template,
    seed_redis_cache,
    create_authenticated_client,
):
    """POST /{game_id}/clone with only a new banner (`image`) file attached, and
    no `thumbnail` file, must store the freshly uploaded image as the new
    game's banner while still carrying the source game's thumbnail over by
    reference -- the symmetric case to the existing thumbnail-alone upload
    test (`test_clone_game_endpoint_with_uploaded_thumbnail_uses_new_image_not_ref_copy`).
    """
    env = _setup_environment(
        create_user, create_guild, create_channel, create_template, seed_redis_cache
    )
    authenticated_client = create_authenticated_client(TEST_DISCORD_TOKEN, TEST_BOT_DISCORD_ID)

    source_scheduled_at = (datetime.now(UTC) + timedelta(days=7)).isoformat()
    source_response = authenticated_client.post(
        "/api/v1/games",
        data={
            "template_id": env["template"]["id"],
            "title": "Source Game With Thumbnail And Banner",
            "scheduled_at": source_scheduled_at,
        },
        files={
            "thumbnail": ("source_thumb.png", b"\x89PNG\r\n\x1a\n" + b"\x00" * 16, "image/png"),
            "image": ("source_banner.png", b"\x89PNG\r\n\x1a\n" + b"\x22" * 16, "image/png"),
        },
    )
    assert source_response.status_code == 201, (
        f"Expected 201, got {source_response.status_code}: {source_response.text}"
    )
    source_game = source_response.json()
    source_thumbnail_id = source_game["thumbnail_id"]
    source_banner_id = source_game["banner_image_id"]
    assert source_thumbnail_id is not None, "Source game must have a stored thumbnail"
    assert source_banner_id is not None, "Source game must have a stored banner"

    clone_at = (datetime.now(UTC) + timedelta(days=14)).isoformat()

    response = authenticated_client.post(
        f"/api/v1/games/{source_game['id']}/clone",
        data={
            "scheduled_at": clone_at,
            "player_carryover": "NO",
            "waitlist_carryover": "NO",
        },
        files={"image": ("clone_banner.png", b"\x89PNG\r\n\x1a\n" + b"\x33" * 16, "image/png")},
    )

    assert response.status_code == 201, f"Expected 201, got {response.status_code}: {response.text}"
    new_game = response.json()

    assert new_game["banner_image_id"] is not None, "Cloned game must have a stored banner"
    assert new_game["banner_image_id"] != source_banner_id, (
        "A new banner upload must not be a reference copy of the source's banner"
    )
    assert new_game["thumbnail_id"] == source_thumbnail_id, (
        "With no thumbnail file attached, the source's thumbnail must be carried over by reference"
    )

    source_banner_ref_count = admin_db_sync.execute(
        text("SELECT reference_count FROM game_images WHERE id = :id"),
        {"id": source_banner_id},
    ).scalar_one()
    assert source_banner_ref_count == 1, (
        "Source banner's reference count must stay at 1 -- it was not ref-copied"
    )

    source_thumbnail_ref_count = admin_db_sync.execute(
        text("SELECT reference_count FROM game_images WHERE id = :id"),
        {"id": source_thumbnail_id},
    ).scalar_one()
    assert source_thumbnail_ref_count == 2, (
        "Source thumbnail's reference count must increment when carried over by reference"
    )


def test_clone_game_endpoint_creates_game_status_schedules(
    admin_db_sync,
    create_user,
    create_guild,
    create_channel,
    create_template,
    create_game,
    seed_redis_cache,
    create_authenticated_client,
):
    """POST /{game_id}/clone must create GameStatusSchedule rows (IN_PROGRESS and
    COMPLETED transitions) for the new game. Delegating to create_game gives
    clone_game this behavior for the first time -- the pre-redesign clone_game
    built its own GameSession directly and never called
    _create_game_status_schedules.
    """
    env = _setup_environment(
        create_user, create_guild, create_channel, create_template, seed_redis_cache
    )
    authenticated_client = create_authenticated_client(TEST_DISCORD_TOKEN, TEST_BOT_DISCORD_ID)

    source_game = create_game(
        guild_id=env["guild"]["id"],
        channel_id=env["channel"]["id"],
        host_id=env["user"]["id"],
        template_id=env["template"]["id"],
        title="Source Game For Status Schedule Test",
    )

    clone_at = (datetime.now(UTC) + timedelta(days=14)).isoformat()

    response = authenticated_client.post(
        f"/api/v1/games/{source_game['id']}/clone",
        data={
            "scheduled_at": clone_at,
            "player_carryover": "NO",
            "waitlist_carryover": "NO",
        },
    )

    assert response.status_code == 201, f"Expected 201, got {response.status_code}: {response.text}"
    new_game_id = response.json()["id"]

    schedules = admin_db_sync.execute(
        text(
            "SELECT target_status, transition_time FROM game_status_schedule "
            "WHERE game_id = :game_id ORDER BY target_status"
        ),
        {"game_id": new_game_id},
    ).fetchall()

    target_statuses = {row[0] for row in schedules}
    assert target_statuses == {"COMPLETED", "IN_PROGRESS"}, (
        "Cloning a game must create both IN_PROGRESS and COMPLETED "
        "GameStatusSchedule rows, mirroring create_game's own behavior"
    )

    schedule_by_status = {row[0]: row[1] for row in schedules}
    scheduled_at_dt = datetime.fromisoformat(clone_at)
    in_progress_time = schedule_by_status["IN_PROGRESS"]
    completed_time = schedule_by_status["COMPLETED"]
    if in_progress_time.tzinfo is None:
        in_progress_time = in_progress_time.replace(tzinfo=UTC)
    if completed_time.tzinfo is None:
        completed_time = completed_time.replace(tzinfo=UTC)

    assert in_progress_time == scheduled_at_dt, (
        "IN_PROGRESS transition must be scheduled at the new game's scheduled_at"
    )
    assert completed_time == scheduled_at_dt + timedelta(minutes=60), (
        "COMPLETED transition must default to scheduled_at + 60 minutes when no "
        "expected_duration_minutes is set on the template or clone request"
    )


@pytest.mark.asyncio
async def test_recurrence_clone_copies_confirmed_rows_with_source_keys(
    admin_db,
    admin_db_sync,
    create_user,
    create_guild,
    create_channel,
    create_template,
    create_game,
):
    """A recurring copy carries the confirmed rows' keys and selection, preserving order."""
    # Calls the shared service directly, so no API session or Redis seeding is needed.
    host = create_user()
    guild = create_guild()
    channel = create_channel(guild_id=guild["id"])
    template = create_template(guild_id=guild["id"], channel_id=channel["id"])
    source = create_game(
        guild_id=guild["id"],
        channel_id=channel["id"],
        host_id=host["id"],
        template_id=template["id"],
        title="Recurring Source",
        max_players=2,
    )
    host_key = -31_000_000_000_000_000
    rows = [
        (create_user()["id"], ParticipantType.HOST_ADDED, 1, host_key, True),
        (create_user()["id"], ParticipantType.SELF_ADDED, 32767, 1_700_000_000_000_000, False),
        (create_user()["id"], ParticipantType.SELF_ADDED, 32767, 1_700_000_001_000_000, False),
    ]
    for offset, (user_id, position_type, position, sort_key, is_selected) in enumerate(rows):
        admin_db_sync.execute(
            text(
                "INSERT INTO game_participants "
                "(id, game_session_id, user_id, position, position_type, joined_at, "
                "sort_key, is_selected) "
                "VALUES (gen_random_uuid(), :game_id, :user_id, :position, :position_type, "
                ":joined_at, :sort_key, :is_selected)"
            ),
            {
                "game_id": source["id"],
                "user_id": user_id,
                "position": position,
                "position_type": position_type,
                "joined_at": datetime.now(UTC) + timedelta(seconds=offset),
                "sort_key": sort_key,
                "is_selected": is_selected,
            },
        )
    admin_db_sync.commit()

    source_game = (
        await admin_db.execute(
            select(GameSession)
            .where(GameSession.id == source["id"])
            .options(selectinload(GameSession.participants).selectinload(GameParticipant.user))
        )
    ).scalar_one()

    clone = await clone_game_for_recurrence(
        admin_db, source_game, datetime.now(UTC) + timedelta(days=7)
    )

    copied = (
        await admin_db.execute(
            text(
                "SELECT user_id, sort_key, is_selected FROM game_participants "
                "WHERE game_session_id = :game_id ORDER BY sort_key"
            ),
            {"game_id": clone.id},
        )
    ).fetchall()
    assert [tuple(row) for row in copied] == [
        (rows[0][0], host_key, True),
        (rows[1][0], 1_700_000_000_000_000, False),
    ]
