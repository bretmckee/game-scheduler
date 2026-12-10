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


"""Game management service with business logic.

Handles game CRUD operations, participant management, and event publishing.
"""

import datetime
import json
import logging
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from sqlalchemy import func, text
from sqlalchemy import inspect as sa_inspect
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select
from sqlalchemy.orm import selectinload

from services.api.auth import roles as roles_module
from services.api.schemas.clone_game import CarryoverOption, CloneGameRequest
from services.api.services import channel_resolver as channel_resolver_module
from services.api.services import emoji_resolver as emoji_resolver_module
from services.api.services import notification_schedule as notification_schedule_service
from services.api.services import participant_resolver as resolver_module
from shared.discord import client as discord_client_module
from shared.models import channel as channel_model
from shared.models import game as game_model
from shared.models import game_status_schedule as game_status_schedule_model
from shared.models import guild as guild_model
from shared.models import notification_schedule as notification_schedule_model
from shared.models import participant as participant_model
from shared.models import template as template_model
from shared.models import user as user_model
from shared.models.base import utc_now
from shared.models.bot_action_queue import BotActionQueue
from shared.models.message_refresh_queue import MessageRefreshQueue
from shared.models.participant import ParticipantType
from shared.models.participant_action_schedule import ParticipantActionSchedule
from shared.models.signup_method import SignupMethod
from shared.schemas import auth as auth_schemas
from shared.schemas import game as game_schemas
from shared.services import game_change_notifications, waitlist_transitions
from shared.services.game_cancellation import cancel_game as cancel_game_service
from shared.services.game_schedules import (
    clone_game_for_recurrence,
    schedule_join_notification,
    schedule_join_notifications_for_game,
)
from shared.services.image_storage import (
    increment_image_ref,
    release_image,
    store_image,
)
from shared.services.join_game import database_now_us, join_participant
from shared.services.leave_game import leave_game_and_notify
from shared.utils.games import resolve_max_players
from shared.utils.participant_ordering import moved_rows, placement_keys
from shared.utils.participant_sorting import (
    PartitionedParticipants,
    partition_participants,
)

logger = logging.getLogger(__name__)

# Default game duration when expected_duration_minutes is not set
DEFAULT_GAME_DURATION_MINUTES = 60

# Human-readable labels for free-text fields, used to tell the user which field a
# channel-mention validation error came from.
_FREE_TEXT_FIELD_LABELS = {
    "where": "Location",
    "description": "Description",
    "signup_instructions": "Signup Instructions",
}

# Sort rank for each status: lower rank sorts first.
# SCHEDULED and IN_PROGRESS sort ascending by scheduled_at (soonest first);
# COMPLETED and CANCELLED sort descending (most recently ended first).
_STATUS_ORDER: dict[str, int] = {
    game_model.GameStatus.SCHEDULED.value: 0,
    game_model.GameStatus.IN_PROGRESS.value: 1,
    game_model.GameStatus.COMPLETED.value: 2,
    game_model.GameStatus.CANCELLED.value: 3,
    game_model.GameStatus.ARCHIVED.value: 4,
}


def _game_sort_key(game: game_model.GameSession) -> tuple[int, float]:
    rank = _STATUS_ORDER.get(game.status, 99)
    ts = game.scheduled_at.timestamp() if game.scheduled_at else 0.0
    # Negate timestamp for COMPLETED/CANCELLED so most recently ended sorts first.
    descending_statuses = (
        game_model.GameStatus.COMPLETED.value,
        game_model.GameStatus.CANCELLED.value,
        game_model.GameStatus.ARCHIVED.value,
    )
    if game.status in descending_statuses:
        ts = -ts
    return (rank, ts)


async def lock_game_row(db: AsyncSession, game_id: str) -> None:
    """Serialize editor saves of one game by locking its row (SELECT ... FOR UPDATE).

    Placement keys are derived from the keys read during a save, so two
    concurrent saves must not interleave. Button joins take no lock: their keys
    come from the database clock. The lock is held until the caller's
    transaction ends. Does not commit.
    """
    await db.execute(
        select(game_model.GameSession.id)
        .where(game_model.GameSession.id == game_id)
        .with_for_update()
    )


@dataclass
class _PayloadRow:
    """One row of an editor save, in submitted order."""

    row: participant_model.GameParticipant | None
    """Existing row, or None for a new typed-in row built from ``resolved``."""
    resolved: dict[str, Any] | None
    selected: bool | None
    """True/False for the confirmed/waitlist list; None for a plain list."""
    adopted: bool = False
    """A typed mention of a user who already holds this row."""


def _mention_payload_row(
    resolved: dict[str, Any],
    selected: bool | None,
    by_discord_id: dict[str, participant_model.GameParticipant],
) -> _PayloadRow:
    """Return an adopted seated row for a resolved mention, or a new-row entry."""
    seated = by_discord_id.get(resolved["discord_id"]) if resolved["type"] == "discord" else None
    if seated is not None:
        return _PayloadRow(seated, None, selected, adopted=True)
    return _PayloadRow(None, resolved, selected)


def _dedupe_payload_rows(candidates: list[_PayloadRow | None]) -> list[_PayloadRow]:
    """Drop unknown ids and repeated rows; an adopting mention wins over an id entry."""
    adopted_ids = {c.row.id for c in candidates if c is not None and c.adopted and c.row}
    payload_rows: list[_PayloadRow] = []
    listed_ids: set[str] = set()
    for candidate in candidates:
        if candidate is None:
            continue
        row = candidate.row
        if row is not None:
            if row.id in listed_ids or (not candidate.adopted and row.id in adopted_ids):
                continue
            listed_ids.add(row.id)
        payload_rows.append(candidate)
    return payload_rows


def _apply_payload_row_fields(
    row: participant_model.GameParticipant,
    payload_row: _PayloadRow,
    position: int,
    *,
    apply_selection: bool,
) -> None:
    """Set origin, selection, and legacy position on a row from an editor save.

    A drag never changes ``position_type``; only adopting a seated user by a
    typed mention makes the row host-added.
    """
    if payload_row.adopted:
        row.position_type = ParticipantType.HOST_ADDED
    if apply_selection:
        row.is_selected = bool(payload_row.selected)
        # Legacy: the old partition treats HOST_ADDED as selected; removed once
        # readers partition by is_selected.
        if payload_row.selected and row.position_type == ParticipantType.SELF_ADDED:
            row.position_type = ParticipantType.HOST_ADDED
    # Legacy: kept for readers that still sort by position.
    if row.position != position:
        row.position = position


@dataclass
class GameMediaAttachments:
    """Media attachments for game creation."""

    thumbnail_data: bytes | None = None
    thumbnail_mime_type: str | None = None
    image_data: bytes | None = None
    image_mime_type: str | None = None


class GameService:
    """Service for game session management."""

    def __init__(
        self,
        db: AsyncSession,
        discord_client: discord_client_module.DiscordAPIClient | None = None,
        participant_resolver: resolver_module.ParticipantResolver | None = None,
        channel_resolver: channel_resolver_module.ChannelResolver | None = None,
        emoji_resolver: emoji_resolver_module.EmojiResolver | None = None,
    ) -> None:
        self.db = db
        self.discord_client = discord_client
        self.participant_resolver = participant_resolver
        self.channel_resolver = channel_resolver
        self.emoji_resolver = emoji_resolver

    async def _verify_bot_manager_permission(
        self,
        requester_user_id: str,
        guild_id: str,
    ) -> None:
        """Verify requester has bot manager permission."""
        requester_result = await self.db.execute(
            select(user_model.User).where(user_model.User.id == requester_user_id)
        )
        requester_user = requester_result.scalar_one_or_none()
        if requester_user is None:
            msg = f"Requester user not found for ID: {requester_user_id}"
            raise ValueError(msg)

        role_service = roles_module.get_role_service()
        is_bot_manager = await role_service.check_bot_manager_permission(
            requester_user.discord_id,
            guild_id,
            self.db,
        )

        if not is_bot_manager:
            msg = "Only bot managers can specify the game host"
            raise ValueError(msg)

    async def _resolve_and_validate_host_participant(
        self,
        host_mention: str,
        guild_id: str,
    ) -> dict[str, Any]:
        """Resolve host mention to a Discord user participant."""
        (
            resolved_hosts,
            validation_errors,
        ) = await self.participant_resolver.resolve_initial_participants(
            guild_id,
            [host_mention],
        )

        if validation_errors:
            raise resolver_module.ValidationError(
                invalid_mentions=validation_errors,
                valid_participants=[],
            )

        if not resolved_hosts:
            msg = f"Could not resolve host: {host_mention}"
            raise ValueError(msg)

        if resolved_hosts[0].get("type") != "discord":
            raise resolver_module.ValidationError(
                invalid_mentions=[
                    {
                        "input": host_mention,
                        "reason": (
                            "Game host must be a Discord user (use @username format). "
                            "Placeholder strings are not allowed for the host field."
                        ),
                        "suggestions": [],
                    }
                ],
                valid_participants=[],
            )

        return resolved_hosts[0]

    async def _get_or_create_user_by_discord_id(
        self,
        discord_id: str,
    ) -> user_model.User:
        """Get existing user or create new one for Discord ID."""
        host_user_result = await self.db.execute(
            select(user_model.User).where(user_model.User.discord_id == discord_id)
        )
        resolved_host_user = host_user_result.scalar_one_or_none()

        if resolved_host_user is None:
            resolved_host_user = user_model.User(
                id=user_model.generate_uuid(),
                discord_id=discord_id,
            )
            self.db.add(resolved_host_user)
            await self.db.flush()

        return resolved_host_user

    async def _resolve_game_host(
        self,
        game_data: game_schemas.GameCreateRequest,
        guild_config: guild_model.GuildConfiguration,
        requester_user_id: str,
        default_host_user_id: str | None = None,
    ) -> tuple[str, user_model.User]:
        """
        Resolve game host, handling override for bot managers.

        Args:
            game_data: Game creation data with optional host override
            guild_config: Guild configuration for permission checks
            requester_user_id: Database user ID of request initiator; also the
                bot-manager-permission-check subject when game_data.host is set
            default_host_user_id: Database user ID to use as the host when
                game_data.host is not set. Defaults to requester_user_id when
                omitted, preserving prior behavior. Callers (e.g. clone_game)
                can pass a different value to decouple "who is requesting this"
                from "who should host by default".

        Returns:
            Tuple of (host_user_id, host_user_object)

        Raises:
            ValueError: If user lacks bot manager permission or host cannot be resolved
            ValidationError: If host mention is invalid or not a Discord user
        """
        actual_host_user_id = (
            default_host_user_id if default_host_user_id is not None else requester_user_id
        )

        if game_data.host and game_data.host.strip():
            await self._verify_bot_manager_permission(
                requester_user_id,
                guild_config.guild_id,
            )

            try:
                resolved_host = await self._resolve_and_validate_host_participant(
                    game_data.host,
                    guild_config.guild_id,
                )

                host_discord_id = resolved_host["discord_id"]
                resolved_host_user = await self._get_or_create_user_by_discord_id(host_discord_id)
                actual_host_user_id = resolved_host_user.id

            except resolver_module.ValidationError:
                raise
            except Exception as e:
                msg = f"Failed to resolve host mention: {e!s}"
                raise ValueError(msg) from e

        host_result = await self.db.execute(
            select(user_model.User).where(user_model.User.id == actual_host_user_id)
        )
        host_user = host_result.scalar_one_or_none()
        if host_user is None:
            msg = f"Host user not found for ID: {actual_host_user_id}"
            raise ValueError(msg)

        return actual_host_user_id, host_user

    async def _create_participant_records(
        self,
        game: game_model.GameSession,
        valid_participants: list[dict[str, Any]],
    ) -> None:
        """
        Create participant records for pre-filled participants.

        Handles both Discord users and placeholder participants. Rows are keyed
        top to bottom from an empty list: the first at the top of the host tier,
        the rest chained just below. In host-selected-with-waitlist games every
        pre-filled row starts selected.

        Args:
            game: Newly flushed game session
            valid_participants: List of validated participant data dictionaries
        """
        game_id = game.id
        sort_keys: list[int] = []
        if valid_participants:
            sort_keys = placement_keys(
                [None] * len(valid_participants), set(), await database_now_us(self.db)
            )
        is_selected = game.signup_method == SignupMethod.HOST_SELECTED_WITH_WAITLIST
        for position, (participant_data, sort_key) in enumerate(
            zip(valid_participants, sort_keys, strict=True), start=1
        ):
            if participant_data["type"] == "discord":
                user = await self.participant_resolver.ensure_user_exists(
                    self.db, participant_data["discord_id"]
                )
                participant = participant_model.GameParticipant(
                    game_session_id=game_id,
                    user_id=user.id,
                    display_name=None,
                    position_type=ParticipantType.HOST_ADDED,
                    position=position,
                    sort_key=sort_key,
                    is_selected=is_selected,
                )
            else:  # placeholder
                participant = participant_model.GameParticipant(
                    game_session_id=game_id,
                    user_id=None,
                    display_name=participant_data["display_name"],
                    position_type=ParticipantType.HOST_ADDED,
                    position=position,
                    sort_key=sort_key,
                    is_selected=is_selected,
                )
            self.db.add(participant)

        await self.db.flush()

    async def _create_game_status_schedules(
        self,
        game: game_model.GameSession,
        expected_duration_minutes: int | None,
    ) -> None:
        """
        Create status transition schedules for scheduled games.

        Creates IN_PROGRESS transition at scheduled time and COMPLETED transition
        at scheduled time + duration. Only creates schedules if game is SCHEDULED.

        Args:
            game: The game session to create schedules for
            expected_duration_minutes: Expected game duration, uses default if None
        """
        if game.status != game_model.GameStatus.SCHEDULED.value:
            return

        # Create IN_PROGRESS transition at scheduled time
        in_progress_schedule = game_status_schedule_model.GameStatusSchedule(
            id=str(uuid.uuid4()),
            game_id=game.id,
            target_status=game_model.GameStatus.IN_PROGRESS.value,
            transition_time=game.scheduled_at,
            executed=False,
        )
        self.db.add(in_progress_schedule)

        # Create COMPLETED transition at scheduled time + duration
        duration_minutes = expected_duration_minutes or DEFAULT_GAME_DURATION_MINUTES
        completion_time = game.scheduled_at + datetime.timedelta(minutes=duration_minutes)

        completed_schedule = game_status_schedule_model.GameStatusSchedule(
            id=str(uuid.uuid4()),
            game_id=game.id,
            target_status=game_model.GameStatus.COMPLETED.value,
            transition_time=completion_time,
            executed=False,
        )
        self.db.add(completed_schedule)

    def _resolve_template_fields(
        self,
        game_data: game_schemas.GameCreateRequest,
        template: template_model.GameTemplate,
    ) -> dict[str, Any]:
        """
        Resolve game fields from request data and template defaults.

        Returns:
            Dictionary of resolved field values with keys: max_players,
            reminder_minutes, expected_duration_minutes, where,
            signup_instructions, signup_method
        """
        max_players = resolve_max_players(
            game_data.max_players if game_data.max_players is not None else template.max_players
        )
        reminder_minutes = (
            game_data.reminder_minutes
            if game_data.reminder_minutes is not None
            else (template.reminder_minutes or [60, 15])
        )
        expected_duration_minutes = (
            game_data.expected_duration_minutes
            if game_data.expected_duration_minutes is not None
            else template.expected_duration_minutes
        )
        where = game_data.where if game_data.where is not None else template.where
        signup_instructions = (
            game_data.signup_instructions
            if game_data.signup_instructions is not None
            else template.signup_instructions
        )

        signup_method = (
            game_data.signup_method
            or template.default_signup_method
            or SignupMethod.SELF_SIGNUP.value
        )

        # Validate signup method against template's allowed list if specified
        if template.allowed_signup_methods and signup_method not in template.allowed_signup_methods:
            allowed_str = ", ".join(template.allowed_signup_methods)
            msg = (
                f"Signup method '{signup_method}' not allowed for this template. "
                f"Allowed methods: {allowed_str}"
            )
            raise ValueError(msg)

        return {
            "max_players": max_players,
            "reminder_minutes": reminder_minutes,
            "expected_duration_minutes": expected_duration_minutes,
            "where": where,
            "signup_instructions": signup_instructions,
            "signup_method": signup_method,
        }

    async def _load_game_dependencies(
        self, template_id: str
    ) -> tuple[
        template_model.GameTemplate,
        guild_model.GuildConfiguration,
        channel_model.ChannelConfiguration,
    ]:
        """
        Load and validate template, guild, and channel configurations.

        Args:
            template_id: Template UUID to load dependencies for

        Returns:
            Tuple of (template, guild_config, channel_config)

        Raises:
            ValueError: If template, guild config, or channel config not found
        """
        template_result = await self.db.execute(
            select(template_model.GameTemplate).where(template_model.GameTemplate.id == template_id)
        )
        template = template_result.scalar_one_or_none()
        if template is None:
            msg = f"Template not found for ID: {template_id}"
            raise ValueError(msg)

        guild_result = await self.db.execute(
            select(guild_model.GuildConfiguration).where(
                guild_model.GuildConfiguration.id == template.guild_id
            )
        )
        guild_config = guild_result.scalar_one_or_none()
        if guild_config is None:
            msg = f"Guild configuration not found for ID: {template.guild_id}"
            raise ValueError(msg)

        channel_result = await self.db.execute(
            select(channel_model.ChannelConfiguration).where(
                channel_model.ChannelConfiguration.id == template.channel_id
            )
        )
        channel_config = channel_result.scalar_one_or_none()
        if channel_config is None:
            msg = f"Channel configuration not found for ID: {template.channel_id}"
            raise ValueError(msg)

        return template, guild_config, channel_config

    async def _build_game_session(
        self,
        game_data: game_schemas.GameCreateRequest,
        template: template_model.GameTemplate,
        guild_config: guild_model.GuildConfiguration,
        host_user: user_model.User,
        resolved_fields: dict[str, Any],
        media: GameMediaAttachments,
    ) -> game_model.GameSession:
        """
        Build GameSession instance with normalized data.

        Stores image data in game_images table and links via foreign keys.

        Args:
            game_data: Game creation request data
            template: Game template configuration
            guild_config: Guild configuration
            host_user: Host user record
            resolved_fields: Resolved template field values
            media: Media attachment data (thumbnail and banner image)

        Returns:
            GameSession instance ready for persistence
        """
        channel_id = template.channel_id
        notify_role_ids = template.notify_role_ids
        allowed_player_role_ids = template.allowed_player_role_ids

        # Database stores timestamps as naive UTC, so convert timezone-aware inputs
        if game_data.scheduled_at.tzinfo is not None:
            scheduled_at_naive = game_data.scheduled_at.astimezone(datetime.UTC).replace(
                tzinfo=None
            )
        else:
            scheduled_at_naive = game_data.scheduled_at

        # Store images and get IDs (handles deduplication automatically)
        thumbnail_id = None
        if media.thumbnail_data:
            logger.info(
                "_build_game_session: Storing thumbnail, size=%s",
                len(media.thumbnail_data),
            )
            thumbnail_id = await store_image(
                self.db, media.thumbnail_data, media.thumbnail_mime_type or "image/png"
            )
            logger.info("_build_game_session: Thumbnail stored with ID %s", thumbnail_id)

        banner_image_id = None
        if media.image_data:
            logger.info("_build_game_session: Storing banner, size=%s", len(media.image_data))
            banner_image_id = await store_image(
                self.db, media.image_data, media.image_mime_type or "image/png"
            )
            logger.info("_build_game_session: Banner stored with ID %s", banner_image_id)

        return game_model.GameSession(
            id=game_model.generate_uuid(),
            title=resolved_fields.get("title", game_data.title),
            description=resolved_fields.get("description", game_data.description),
            signup_instructions=resolved_fields["signup_instructions"],
            scheduled_at=scheduled_at_naive,
            where=resolved_fields["where"],
            template_id=template.id,
            guild_id=guild_config.id,
            channel_id=channel_id,
            archive_delay_seconds=template.archive_delay_seconds,
            archive_channel_id=template.archive_channel_id,
            remind_host_rewards=(
                game_data.remind_host_rewards
                if game_data.remind_host_rewards is not None
                else template.remind_host_rewards
            ),
            # No template default exists for this flag; absent means off.
            reminders_as_dms=bool(game_data.reminders_as_dms),
            host_id=host_user.id,
            max_players=resolved_fields["max_players"],
            reminder_minutes=resolved_fields["reminder_minutes"],
            expected_duration_minutes=resolved_fields["expected_duration_minutes"],
            notify_role_ids=notify_role_ids,
            allowed_player_role_ids=allowed_player_role_ids,
            signup_method=resolved_fields["signup_method"],
            status=game_model.GameStatus.SCHEDULED.value,
            thumbnail_id=thumbnail_id,
            banner_image_id=banner_image_id,
            post_at=(
                game_data.post_at.astimezone(datetime.UTC).replace(tzinfo=None)
                if game_data.post_at is not None and game_data.post_at.tzinfo is not None
                else game_data.post_at
            ),
            recur_rule=game_data.recur_rule or None,
        )

    async def _setup_game_schedules(
        self,
        game: game_model.GameSession,
        reminder_minutes: list[int],
    ) -> None:
        """
        Set up announcement schedules (join notifications, reminders).

        Status-transition schedules (IN_PROGRESS/COMPLETED) are created
        unconditionally at game creation time and must not be created here.

        Args:
            game: Game session to schedule notifications for
            reminder_minutes: List of minutes before game to send reminders
        """
        # Schedule join notifications for newly added participants
        await schedule_join_notifications_for_game(self.db, game)

        # Populate reminder notification schedule
        schedule_service = notification_schedule_service.NotificationScheduleService(self.db)
        await schedule_service.populate_schedule(game, reminder_minutes)

    async def _resolve_free_text_fields_for_create(
        self,
        resolved_fields: dict[str, Any],
        guild_id: str,
    ) -> None:
        """
        Resolve channel mentions and @mention tokens in free-text fields for game creation.

        Mutates resolved_fields in place. Raises ValidationError if any mentions
        cannot be resolved.

        Labeled <@id|label> / <#id|label> tokens in description and
        signup_instructions are collapsed to bare <@id> / <#id> first.

        Channel resolution:
          - where: always resolved when non-empty
          - description, signup_instructions: only when '#' present

        @mention resolution:
          - description, signup_instructions: only when '@' present

        Args:
            resolved_fields: Dict of resolved template+request field values
            guild_id: Discord guild snowflake ID

        Raises:
            resolver_module.ValidationError: If any channel or @mention cannot be resolved
        """
        all_errors: list[dict] = []

        for field_key in ("description", "signup_instructions"):
            resolved_fields[field_key] = channel_resolver_module.collapse_mention_tokens(
                resolved_fields[field_key]
            )

        if resolved_fields["where"]:
            resolved_value, errors = await self.channel_resolver.resolve_channel_mentions(
                resolved_fields["where"],
                guild_id,
                field_label=_FREE_TEXT_FIELD_LABELS["where"],
            )
            resolved_fields["where"] = resolved_value
            all_errors.extend(errors)

        for field_key in ("description", "signup_instructions"):
            value = resolved_fields[field_key]
            if value and "#" in value:
                resolved_value, errors = await self.channel_resolver.resolve_channel_mentions(
                    value,
                    guild_id,
                    field_label=_FREE_TEXT_FIELD_LABELS[field_key],
                )
                resolved_fields[field_key] = resolved_value
                all_errors.extend(errors)

        for field_key in ("description", "signup_instructions"):
            value = resolved_fields[field_key]
            if value and "@" in value:
                resolved_value, errors = await self.participant_resolver.resolve_mentions_in_text(
                    value,
                    guild_id,
                )
                resolved_fields[field_key] = resolved_value
                all_errors.extend(errors)

        all_errors.extend(await self._resolve_emoji_fields(resolved_fields, guild_id))

        if all_errors:
            raise resolver_module.ValidationError(
                invalid_mentions=all_errors,
                valid_participants=[],
            )

    async def _resolve_emoji_fields(
        self,
        resolved_fields: dict[str, Any],
        guild_id: str,
    ) -> list[dict]:
        """Apply emoji resolution to description and signup_instructions if emoji_resolver set."""
        if not self.emoji_resolver:
            return []
        all_errors: list[dict] = []
        for field_key in ("title", "description", "signup_instructions"):
            value = resolved_fields[field_key]
            if value and ":" in value:
                resolved_value, errors = await self.emoji_resolver.resolve_emoji_mentions(
                    value,
                    guild_id,
                )
                resolved_fields[field_key] = resolved_value
                all_errors.extend(errors)
        return all_errors

    async def create_game(
        self,
        game_data: game_schemas.GameCreateRequest,
        host_user_id: str,
        default_host_user_id: str | None = None,
        thumbnail_data: bytes | None = None,
        thumbnail_mime_type: str | None = None,
        image_data: bytes | None = None,
        image_mime_type: str | None = None,
    ) -> game_model.GameSession:
        """
        Create new game session from template with optional pre-populated participants.

        Does not commit. Caller must commit transaction.

        Args:
            game_data: Game creation data with template_id
            host_user_id: Requesting user's database user ID (UUID); also the
                bot-manager-permission-check subject when game_data.host is set
            default_host_user_id: Database user ID to use as the host when
                game_data.host is not set. Defaults to host_user_id when
                omitted, preserving prior behavior for existing callers.
            thumbnail_data: Optional thumbnail image binary data
            thumbnail_mime_type: Optional thumbnail MIME type
            image_data: Optional banner image binary data
            image_mime_type: Optional banner MIME type

        Returns:
            Created game session

        Raises:
            ValidationError: If @mentions cannot be resolved
            ValueError: If template not found or user unauthorized
        """
        if game_data.post_at is not None and game_data.post_at >= game_data.scheduled_at:
            msg = "post_at must be before scheduled_at"
            raise ValueError(msg)

        # Load template, guild, and channel configurations
        template, guild_config, channel_config = await self._load_game_dependencies(
            game_data.template_id
        )

        # Resolve host (handles bot manager override)
        host_override = bool(game_data.host and game_data.host.strip())
        _actual_host_user_id, host_user = await self._resolve_game_host(
            game_data, guild_config, host_user_id, default_host_user_id
        )

        # Check if user can host games with this template.
        # When a bot manager assigns a different host and the template has no
        # role restrictions, any guild member may be designated as host — the
        # manager permission was already verified inside _resolve_game_host.
        # If the template specifies allowed_host_role_ids, those still apply.
        if not host_override or template.allowed_host_role_ids:
            role_service = roles_module.get_role_service()
            can_host = await role_service.check_game_host_permission(
                host_user.discord_id,
                guild_config.guild_id,
                self.db,
                template.allowed_host_role_ids,
            )
            if not can_host:
                msg = "User does not have permission to create games with this template"
                raise ValueError(msg)

        # Resolve field values from request and template
        resolved_fields = self._resolve_template_fields(game_data, template)
        resolved_fields["description"] = game_data.description
        resolved_fields["title"] = game_data.title

        # Resolve channel and @mention tokens in all free-text fields.
        await self._resolve_free_text_fields_for_create(resolved_fields, guild_config.guild_id)

        # Resolve initial participants if provided
        valid_participants: list[dict[str, Any]] = []
        if game_data.initial_participants:
            (
                valid_participants,
                validation_errors,
            ) = await self.participant_resolver.resolve_initial_participants(
                guild_config.guild_id,
                game_data.initial_participants,
            )

            # A brand-new game has no seats yet, so only within-request duplicates
            # are possible here -- but typing one user twice in pre-filled
            # participants would still trip unique_game_participant at flush time
            # as an unhandled IntegrityError (500), so reject it up front like the
            # edit path does.
            validation_errors.extend(self._within_request_duplicate_errors(valid_participants))

            if validation_errors:
                # Raise validation error with all form data
                raise resolver_module.ValidationError(
                    invalid_mentions=validation_errors,
                    valid_participants=[p["original_input"] for p in valid_participants],
                )

        # Build game session with media attachments
        media = GameMediaAttachments(
            thumbnail_data=thumbnail_data,
            thumbnail_mime_type=thumbnail_mime_type,
            image_data=image_data,
            image_mime_type=image_mime_type,
        )

        game = await self._build_game_session(
            game_data, template, guild_config, host_user, resolved_fields, media
        )

        return await self._persist_and_publish(
            game, valid_participants, resolved_fields, channel_config
        )

    async def _persist_and_publish(
        self,
        game: game_model.GameSession,
        participants: list[dict[str, Any]],
        resolved_fields: dict[str, Any],
        channel_config: channel_model.ChannelConfiguration,
    ) -> game_model.GameSession:
        """
        Persist a new game session with participants and fire the GAME_CREATED event.

        Extracted from create_game steps 5-8 so clone_game can reuse the same
        persistence and publishing logic.

        Args:
            game: Constructed but not yet added GameSession instance
            participants: Validated participant data dicts (same format as create_game uses)
            resolved_fields: Dict containing reminder_minutes and expected_duration_minutes
            channel_config: Channel configuration for the event payload

        Returns:
            Reloaded game session with all relationships loaded
        """
        self.db.add(game)
        await self.db.flush()

        await self._create_participant_records(game, participants)

        # Reload with participants before schedule setup to avoid lazy-load errors
        result = await self.db.execute(
            select(game_model.GameSession)
            .where(game_model.GameSession.id == game.id)
            .options(
                selectinload(game_model.GameSession.participants).selectinload(
                    participant_model.GameParticipant.user
                )
            )
        )
        game = result.scalar_one()

        deferred = game.post_at is not None and game.post_at > datetime.datetime.now(
            datetime.UTC
        ).replace(tzinfo=None)

        # Status schedules are always created at game creation time, regardless of
        # whether the announcement is deferred. They depend only on scheduled_at, not
        # on the game being publicly visible. The announcement loop must not recreate
        # them later or it will hit the unique constraint.
        await self._create_game_status_schedules(game, resolved_fields["expected_duration_minutes"])

        if not deferred:
            await self._setup_game_schedules(
                game,
                resolved_fields["reminder_minutes"],
            )

        game = await self.get_game(game.id)
        if game is None:
            msg = "Failed to reload created game"
            raise ValueError(msg)

        if not deferred:
            await self._publish_game_created(game, channel_config)

        return game

    async def get_game(self, game_id: str) -> game_model.GameSession | None:
        """
        Get game session by ID with participants, guild, and channel loaded.

        Args:
            game_id: Game session UUID

        Returns:
            Game session or None if not found
        """
        result = await self.db.execute(
            select(game_model.GameSession)
            .options(
                selectinload(game_model.GameSession.host),
                selectinload(game_model.GameSession.guild),
                selectinload(game_model.GameSession.channel),
                selectinload(game_model.GameSession.template),
                selectinload(game_model.GameSession.participants).selectinload(
                    participant_model.GameParticipant.user
                ),
            )
            .where(game_model.GameSession.id == game_id)
        )
        return result.scalar_one_or_none()

    async def clone_game(
        self,
        source_game_id: str,
        clone_data: CloneGameRequest,
        current_user: auth_schemas.CurrentUser,
        role_service: roles_module.RoleVerificationService,
        thumbnail_data: bytes | None = None,
        thumbnail_mime_type: str | None = None,
        image_data: bytes | None = None,
        image_mime_type: str | None = None,
    ) -> game_model.GameSession:
        """
        Clone an existing game session by delegating to create_game.

        Builds a fully-resolved GameCreateRequest from the submitted clone
        request (falling back to source_game's values for any field the host
        did not override) and delegates the entire mechanical pipeline --
        template loading, host resolution and permission checks, free-text
        mention/channel resolution, participant resolution, roster creation,
        and deferred/immediate publish -- to create_game. Raw thumbnail/image
        bytes are forwarded straight through to create_game's own raw-upload
        path unchanged; image carry-over by reference is layered on top
        afterward only for whichever of thumbnail/image had no new upload,
        since create_game has no ref-copy concept of its own.

        Does not commit. Caller must commit transaction.

        Args:
            source_game_id: ID of the game to clone
            clone_data: Clone request with overrides, scheduled_at, and
                carryover options
            current_user: Authenticated user making the request
            role_service: Role verification service for permission check
            thumbnail_data: Optional new thumbnail image binary data;
                forwarded to create_game unchanged. When None, the source
                game's thumbnail (if any) is carried over by reference.
            thumbnail_mime_type: Optional new thumbnail MIME type
            image_data: Optional new banner image binary data; forwarded to
                create_game unchanged. When None, the source game's banner
                image (if any) is carried over by reference.
            image_mime_type: Optional new banner image MIME type

        Returns:
            New game session

        Raises:
            ValueError: If source game not found, user lacks permission to
                clone, or create_game rejects the constructed request (e.g.
                template not found, host lacks permission)
            ValidationError: If an @mention in the constructed request cannot
                be resolved
        """
        source_game = await self.get_game(source_game_id)
        if source_game is None:
            msg = f"Game {source_game_id!r} not found"
            raise ValueError(msg)

        from services.api.dependencies import (  # noqa: PLC0415
            permissions as permissions_deps,
        )

        can_manage = await permissions_deps.can_manage_game(
            game_host_id=source_game.host.discord_id,
            guild_id=source_game.guild.guild_id,
            current_user=current_user,
            role_service=role_service,
            db=self.db,
        )
        if not can_manage:
            msg = (
                "You don't have permission to clone this game. "
                "Only the host, Bot Managers, or guild admins can clone games."
            )
            raise ValueError(msg)

        game_data = game_schemas.GameCreateRequest(
            template_id=source_game.template_id,
            title=clone_data.title if clone_data.title is not None else source_game.title,
            scheduled_at=clone_data.scheduled_at,
            description=(
                clone_data.description
                if clone_data.description is not None
                else source_game.description
            ),
            max_players=(
                clone_data.max_players
                if clone_data.max_players is not None
                else source_game.max_players
            ),
            expected_duration_minutes=(
                clone_data.expected_duration_minutes
                if clone_data.expected_duration_minutes is not None
                else source_game.expected_duration_minutes
            ),
            reminder_minutes=(
                clone_data.reminder_minutes
                if clone_data.reminder_minutes is not None
                else source_game.reminder_minutes
            ),
            where=clone_data.where if clone_data.where is not None else source_game.where,
            signup_instructions=(
                clone_data.signup_instructions
                if clone_data.signup_instructions is not None
                else source_game.signup_instructions
            ),
            initial_participants=clone_data.participants,
            host=clone_data.host,
            signup_method=(
                clone_data.signup_method
                if clone_data.signup_method is not None
                else source_game.signup_method
            ),
            remind_host_rewards=(
                clone_data.remind_host_rewards
                if clone_data.remind_host_rewards is not None
                else source_game.remind_host_rewards
            ),
            reminders_as_dms=(
                clone_data.reminders_as_dms
                if clone_data.reminders_as_dms is not None
                else source_game.reminders_as_dms
            ),
            post_at=clone_data.post_at,
            recur_rule=clone_data.recur_rule
            if clone_data.recur_rule is not None
            else source_game.recur_rule,
        )

        new_game = await self.create_game(
            game_data,
            host_user_id=current_user.user.id,
            default_host_user_id=source_game.host_id,
            thumbnail_data=thumbnail_data,
            thumbnail_mime_type=thumbnail_mime_type,
            image_data=image_data,
            image_mime_type=image_mime_type,
        )

        # Images carry over by reference only for whichever field had no new
        # upload -- when thumbnail_data/image_data is provided, create_game's own
        # _build_game_session already called store_image and set
        # thumbnail_id/banner_image_id on new_game, so these guards correctly
        # leave those fields alone.
        if thumbnail_data is None and source_game.thumbnail_id is not None:
            new_game.thumbnail_id = source_game.thumbnail_id
            await increment_image_ref(self.db, source_game.thumbnail_id)
        if image_data is None and source_game.banner_image_id is not None:
            new_game.banner_image_id = source_game.banner_image_id
            await increment_image_ref(self.db, source_game.banner_image_id)
        if (thumbnail_data is None and source_game.thumbnail_id) or (
            image_data is None and source_game.banner_image_id
        ):
            self.db.add(new_game)
            await self.db.flush()

        # Deadline-carryover eligibility is a fact about the source game alone:
        # who was confirmed/waitlisted there, per the source's own max_players/
        # signup_method -- independent of the new game's (possibly overridden)
        # capacity. That eligible set is then intersected with the roster the
        # host actually submitted (new_game.participants, already built "for
        # free" by the delegated create_game() call above) by discord_id, since
        # both point at the same canonical User row for a given Discord account.
        partitioned = partition_participants(
            source_game.participants,
            source_game.max_players,
            signup_method=source_game.signup_method,
        )
        submitted_discord_ids = {p.user.discord_id for p in new_game.participants if p.user}

        carry_options = {CarryoverOption.YES, CarryoverOption.YES_WITH_DEADLINE}
        players_to_carry = (
            [
                sp
                for sp in partitioned.confirmed
                if sp.user and sp.user.discord_id in submitted_discord_ids
            ]
            if clone_data.player_carryover in carry_options
            else []
        )
        waitlist_to_carry = (
            [
                sp
                for sp in partitioned.overflow
                if sp.user and sp.user.discord_id in submitted_discord_ids
            ]
            if clone_data.waitlist_carryover in carry_options
            else []
        )

        await self._apply_deadline_carryover(
            new_game=new_game,
            players_to_carry=players_to_carry,
            waitlist_to_carry=waitlist_to_carry,
            clone_data=clone_data,
        )

        return new_game

    async def _system_clone_for_recurrence(
        self,
        db: AsyncSession,
        source: game_model.GameSession,
        next_at: datetime.datetime,
    ) -> game_model.GameSession:
        return await clone_game_for_recurrence(db, source, next_at)

    def _add_participant_carryover_schedules(
        self,
        new_game: game_model.GameSession,
        source_participant: participant_model.GameParticipant,
        new_participant_by_user: dict[str, participant_model.GameParticipant],
        deadline_naive: datetime.datetime,
    ) -> bool:
        """Add action and notification schedule for one carried-over participant.

        Returns True if records were added, False if the participant was not found
        in the new game (which is logged as a warning).
        """
        new_participant = new_participant_by_user.get(source_participant.user_id)
        if new_participant is None:
            logger.warning(
                "Cannot find new participant for user %s in game %s; skipping deadline",
                source_participant.user_id,
                new_game.id,
            )
            return False

        self.db.add(
            ParticipantActionSchedule(
                game_id=new_game.id,
                participant_id=new_participant.id,
                action="drop",
                action_time=deadline_naive,
            )
        )

        self.db.add(
            notification_schedule_model.NotificationSchedule(
                game_id=new_game.id,
                participant_id=new_participant.id,
                notification_type="clone_confirmation",
                notification_time=utc_now() + datetime.timedelta(seconds=60),
                sent=False,
                game_scheduled_at=new_game.scheduled_at,
                reminder_minutes=None,
            )
        )

        return True

    def _process_carryover_group(
        self,
        new_game: game_model.GameSession,
        source_participants: list[participant_model.GameParticipant],
        deadline: datetime.datetime,
        new_participant_by_user: dict[str, participant_model.GameParticipant],
    ) -> bool:
        """Apply carryover schedules for one group. Returns True if any record was added."""
        deadline_naive = (
            deadline.astimezone(datetime.UTC).replace(tzinfo=None) if deadline.tzinfo else deadline
        )
        need_notify = False
        for source_participant in source_participants:
            need_notify |= self._add_participant_carryover_schedules(
                new_game, source_participant, new_participant_by_user, deadline_naive
            )
        return need_notify

    async def _apply_deadline_carryover(
        self,
        new_game: game_model.GameSession,
        players_to_carry: list[participant_model.GameParticipant],
        waitlist_to_carry: list[participant_model.GameParticipant],
        clone_data: CloneGameRequest,
    ) -> None:
        """
        Create ParticipantActionSchedule and clone_confirmation notifications
        for participants carried over with YES_WITH_DEADLINE.

        Sends pg_notify after inserting records so the scheduler service
        wakes up and schedules the nearest deadline.

        Does not commit. Caller must commit.

        Args:
            new_game: Newly cloned game session (with participants loaded)
            players_to_carry: Source confirmed players carrying over
            waitlist_to_carry: Source waitlist players carrying over
            clone_data: Clone request containing deadlines
        """
        player_with_deadline = clone_data.player_carryover == CarryoverOption.YES_WITH_DEADLINE
        waitlist_with_deadline = clone_data.waitlist_carryover == CarryoverOption.YES_WITH_DEADLINE

        if not player_with_deadline and not waitlist_with_deadline:
            return

        new_participant_by_user: dict[str, participant_model.GameParticipant] = {
            p.user_id: p for p in new_game.participants
        }

        groups: list[tuple[list[participant_model.GameParticipant], datetime.datetime | None]] = []
        if player_with_deadline:
            groups.append((players_to_carry, clone_data.player_deadline))
        if waitlist_with_deadline:
            groups.append((waitlist_to_carry, clone_data.waitlist_deadline))

        need_notify = False
        for source_participants, deadline in groups:
            if deadline and source_participants:
                need_notify |= self._process_carryover_group(
                    new_game, source_participants, deadline, new_participant_by_user
                )

        if need_notify:
            await self.db.flush()
            await self.db.execute(
                text("SELECT pg_notify('participant_action_schedule_changed', '')")
            )
            logger.info(
                "Scheduled deadline carryover for %d participant(s) in game %s",
                sum(len(g[0]) for g in groups if g[1]),
                new_game.id,
            )

    async def list_games(
        self,
        guild_id: str | None = None,
        channel_id: str | None = None,
        status: list[str] | None = None,
        role: str | None = None,
        user_id: str | None = None,
        limit: int = 25,
        offset: int = 0,
    ) -> tuple[list[game_model.GameSession], int]:
        """
        List games with optional filters.

        Args:
            guild_id: Filter by guild UUID
            channel_id: Filter by channel UUID
            status: Filter by one or more statuses (SCHEDULED, IN_PROGRESS, etc.)
            role: Filter by caller's role — "host" returns only games the user hosts;
                  "participant" returns only games where the user is a non-host participant
            user_id: DB UUID of the calling user; required when role is set
            limit: Maximum results (default 25)
            offset: Results offset

        Returns:
            Tuple of (games list, total count)
        """
        query = select(game_model.GameSession).options(
            selectinload(game_model.GameSession.host),
            selectinload(game_model.GameSession.guild),
            selectinload(game_model.GameSession.channel),
            selectinload(game_model.GameSession.participants).selectinload(
                participant_model.GameParticipant.user
            ),
        )

        if guild_id:
            query = query.where(game_model.GameSession.guild_id == guild_id)
        if channel_id:
            query = query.where(game_model.GameSession.channel_id == channel_id)
        if status:
            query = query.where(game_model.GameSession.status.in_(status))

        # Get total count
        count_query = select(func.count(game_model.GameSession.id))
        if guild_id:
            count_query = count_query.where(game_model.GameSession.guild_id == guild_id)
        if channel_id:
            count_query = count_query.where(game_model.GameSession.channel_id == channel_id)
        if status:
            count_query = count_query.where(game_model.GameSession.status.in_(status))

        if role == "host" and user_id:
            query = query.where(game_model.GameSession.host_id == user_id)
            count_query = count_query.where(game_model.GameSession.host_id == user_id)
        elif role == "participant" and user_id:
            participant_subquery = select(participant_model.GameParticipant.game_session_id).where(
                participant_model.GameParticipant.user_id == user_id
            )
            query = query.where(game_model.GameSession.id.in_(participant_subquery))
            count_query = count_query.where(game_model.GameSession.id.in_(participant_subquery))

        total_result = await self.db.execute(count_query)
        total = total_result.scalar() or 0

        # Get paginated results
        query = query.limit(limit).offset(offset)
        result = await self.db.execute(query)
        games = result.scalars().all()

        if status:
            games = [g for g in games if g.status in status]

        return sorted(games, key=_game_sort_key), total

    def _update_simple_text_fields(
        self,
        game: game_model.GameSession,
        update_data: game_schemas.GameUpdateRequest,
    ) -> None:
        """
        Update simple text fields that don't affect schedules.

        Args:
            game: Game session to update
            update_data: Update data
        """
        if update_data.title is not None:
            game.title = update_data.title
        if update_data.description is not None:
            game.description = update_data.description
        if update_data.signup_instructions is not None:
            game.signup_instructions = update_data.signup_instructions
        if update_data.where is not None:
            game.where = update_data.where
        if update_data.rewards is not None:
            game.rewards = update_data.rewards or None
        if update_data.recur_rule is not None:
            game.recur_rule = update_data.recur_rule or None

    def _update_scheduled_at_field(
        self,
        game: game_model.GameSession,
        update_data: game_schemas.GameUpdateRequest,
    ) -> bool:
        """
        Update scheduled_at field with timezone handling.

        Args:
            game: Game session to update
            update_data: Update data

        Returns:
            True if schedule needs update, False otherwise
        """
        if update_data.scheduled_at is None:
            return False

        if update_data.scheduled_at.tzinfo is not None:
            game.scheduled_at = update_data.scheduled_at.astimezone(datetime.UTC).replace(
                tzinfo=None
            )
        else:
            game.scheduled_at = update_data.scheduled_at
        return True

    def _update_schedule_affecting_fields(
        self,
        game: game_model.GameSession,
        update_data: game_schemas.GameUpdateRequest,
    ) -> bool:
        """
        Update fields that affect notification schedules.

        Args:
            game: Game session to update
            update_data: Update data

        Returns:
            True if schedule needs update, False otherwise
        """
        schedule_needs_update = False

        if update_data.reminder_minutes is not None:
            game.reminder_minutes = update_data.reminder_minutes
            schedule_needs_update = True

        return schedule_needs_update

    def _update_remaining_fields(
        self,
        game: game_model.GameSession,
        update_data: game_schemas.GameUpdateRequest,
    ) -> bool:
        """
        Update remaining fields (max_players, duration, roles, status, signup_method,
        remind_host_rewards, reminders_as_dms, archive_delay_seconds).

        Args:
            game: Game session to update
            update_data: Update data

        Returns:
            True if status schedule needs update, False otherwise
        """
        status_schedule_needs_update = False

        if update_data.max_players is not None:
            game.max_players = update_data.max_players
        if update_data.expected_duration_minutes is not None:
            game.expected_duration_minutes = update_data.expected_duration_minutes
            status_schedule_needs_update = True
        if update_data.notify_role_ids is not None:
            game.notify_role_ids = update_data.notify_role_ids
        if update_data.status is not None:
            game.status = update_data.status
            status_schedule_needs_update = True
        if update_data.signup_method is not None:
            game.signup_method = update_data.signup_method
        if update_data.remind_host_rewards is not None:
            game.remind_host_rewards = update_data.remind_host_rewards
        if update_data.reminders_as_dms is not None:
            game.reminders_as_dms = update_data.reminders_as_dms
        if update_data.archive_delay_seconds is not None:
            game.archive_delay_seconds = update_data.archive_delay_seconds
            status_schedule_needs_update = True

        return status_schedule_needs_update

    def _update_game_fields(
        self,
        game: game_model.GameSession,
        update_data: game_schemas.GameUpdateRequest,
    ) -> tuple[bool, bool]:
        """
        Update game fields from request data.

        Args:
            game: Game session to update
            update_data: Update data

        Returns:
            Tuple of (schedule_needs_update, status_schedule_needs_update)
        """
        # Update simple text fields that don't affect schedules
        self._update_simple_text_fields(game, update_data)

        # Update scheduled_at with timezone handling (affects both schedules)
        scheduled_at_updated = self._update_scheduled_at_field(game, update_data)

        # Update fields that affect notification schedules
        schedule_needs_update = self._update_schedule_affecting_fields(game, update_data)

        # Update remaining fields (max_players, duration, roles, status, signup_method)
        status_schedule_needs_update = self._update_remaining_fields(game, update_data)

        # Update post_at when explicitly provided and clear_post_at is not requested
        if update_data.post_at is not None and not update_data.clear_post_at:
            game.post_at = (
                update_data.post_at.astimezone(datetime.UTC).replace(tzinfo=None)
                if update_data.post_at.tzinfo is not None
                else update_data.post_at
            )

        # scheduled_at affects both schedules
        if scheduled_at_updated:
            schedule_needs_update = True
            status_schedule_needs_update = True

        return schedule_needs_update, status_schedule_needs_update

    async def _remove_participants(
        self,
        game: game_model.GameSession,
        participant_ids: list[str],
    ) -> None:
        """
        Remove specified participants from game.

        Args:
            game: Game session
            participant_ids: List of participant IDs to remove
        """
        for participant_id in participant_ids:
            result = await self.db.execute(
                select(participant_model.GameParticipant)
                .where(
                    participant_model.GameParticipant.id == participant_id,
                    participant_model.GameParticipant.game_session_id == game.id,
                )
                .options(selectinload(participant_model.GameParticipant.user))
            )
            participant = result.scalar_one_or_none()
            if participant:
                await self._publish_player_removed(game, participant)
                await self.db.delete(participant)
        await self.db.flush()

    async def _update_prefilled_participants(
        self,
        game: game_model.GameSession,
        participants: list[game_schemas.ParticipantOrderItem] | game_schemas.ParticipantSelection,
    ) -> None:
        """
        Apply the editor's ordered participant list to the game.

        Does not commit. Caller must commit transaction. Caller must hold the
        game row lock (``lock_game_row``) taken before ``game.participants`` was
        loaded.

        Args:
            game: Game session with participants (and their users) and guild loaded
            participants: Rows top to bottom, or confirmed and waitlist lists

        Raises:
            ValidationError: If @mentions cannot be resolved, or the same user's
                 mention appears twice in this submit
        """
        is_selection = isinstance(participants, game_schemas.ParticipantSelection)
        if isinstance(participants, game_schemas.ParticipantSelection):
            entries: list[tuple[game_schemas.ParticipantOrderItem, bool | None]] = [
                *((item, True) for item in participants.confirmed),
                *((item, False) for item in participants.waitlist),
            ]
        else:
            entries = [(item, None) for item in participants]
        # Outside waitlist mode the two lists are just the order; selection is ignored.
        apply_selection = (
            is_selection and game.signup_method == SignupMethod.HOST_SELECTED_WITH_WAITLIST
        )

        payload_rows = await self._build_payload_rows(game, entries)
        final_keys = await self._payload_sort_keys(payload_rows)

        new_participants: list[participant_model.GameParticipant] = []
        for position, (payload_row, sort_key) in enumerate(
            zip(payload_rows, final_keys, strict=True), start=1
        ):
            row = payload_row.row
            if row is None:
                row = await self._new_host_added_row(game, payload_row.resolved or {}, sort_key)
                new_participants.append(row)
            elif row.sort_key != sort_key:
                row.sort_key = sort_key
            _apply_payload_row_fields(row, payload_row, position, apply_selection=apply_selection)

        await self.db.flush()

        # Schedule a join notification for each participant just created here --
        # not the whole of game.participants, which may already contain other
        # participants scheduled (and notified) on a previous edit.
        for new_participant in new_participants:
            if new_participant.user_id:
                await schedule_join_notification(
                    db=self.db,
                    game_id=game.id,
                    participant_id=new_participant.id,
                    game_scheduled_at=game.scheduled_at,
                    delay_seconds=60,
                )

    async def _build_payload_rows(
        self,
        game: game_model.GameSession,
        entries: list[tuple[game_schemas.ParticipantOrderItem, bool | None]],
    ) -> list[_PayloadRow]:
        """
        Match submitted items to rows, in order, before anything is mutated.

        Unknown ids and repeats of an already-listed row are skipped. A mention of
        a user who already holds a seat adopts that row; an id entry for the same
        row is then skipped so the mention decides where it goes.

        Raises:
            ValidationError: If @mentions cannot be resolved, or the same user's
                 mention appears twice in this submit
        """
        mentions = [
            item.mention
            for item, _ in entries
            if isinstance(item, game_schemas.MentionParticipantItem)
        ]
        resolved = iter(await self._resolve_payload_mentions(game, mentions) if mentions else [])

        # Rows removed earlier in this request are flushed but may still sit in
        # the loaded collection.
        current = [p for p in game.participants if not sa_inspect(p).was_deleted]
        by_id = {p.id: p for p in current}
        by_discord_id = {p.user.discord_id: p for p in current if p.user and p.user.discord_id}

        candidates: list[_PayloadRow | None] = []
        for item, selected in entries:
            if isinstance(item, game_schemas.MentionParticipantItem):
                candidates.append(_mention_payload_row(next(resolved), selected, by_discord_id))
            else:
                row = by_id.get(item.participant_id)
                candidates.append(_PayloadRow(row, None, selected) if row is not None else None)
        return _dedupe_payload_rows(candidates)

    async def _payload_sort_keys(self, payload_rows: list[_PayloadRow]) -> list[int | None]:
        """
        Return the final key per payload row, re-keying only what moved.

        Existing rows outside a longest increasing run of current keys are the
        moved rows; they, adopted rows, and new rows get placement keys. A save
        with no reorder and no new rows reads no clock and changes no key.
        """
        current: list[int | None] = [
            payload_row.row.sort_key if payload_row.row is not None else None
            for payload_row in payload_rows
        ]
        adopted = {i for i, payload_row in enumerate(payload_rows) if payload_row.adopted}
        ranked = [i for i, key in enumerate(current) if key is not None and i not in adopted]
        ranked_keys = [key for i, key in enumerate(current) if key is not None and i not in adopted]
        to_place = adopted | {ranked[j] for j in moved_rows(ranked_keys)}

        if not to_place and None not in current:
            return current

        final: list[int | None] = list(
            placement_keys(current, to_place, await database_now_us(self.db))
        )
        if any(
            payload_row.row is not None and payload_row.row.sort_key != key
            for payload_row, key in zip(payload_rows, final, strict=True)
        ):
            # Shifting several rows can momentarily duplicate a key mid-flush.
            await self.db.execute(text("SET CONSTRAINTS unique_game_sort_key DEFERRED"))
        return final

    async def _new_host_added_row(
        self,
        game: game_model.GameSession,
        resolved: dict[str, Any],
        sort_key: int | None,
    ) -> participant_model.GameParticipant:
        """Create, add, and attach a host-added row for a typed-in mention."""
        if resolved["type"] == "discord":
            user = await self.participant_resolver.ensure_user_exists(
                self.db, resolved["discord_id"]
            )
            row = participant_model.GameParticipant(
                game_session_id=game.id,
                user_id=user.id,
                display_name=None,
                position_type=ParticipantType.HOST_ADDED,
                position=0,
                sort_key=sort_key,
            )
        else:
            row = participant_model.GameParticipant(
                game_session_id=game.id,
                user_id=None,
                display_name=resolved["display_name"],
                position_type=ParticipantType.HOST_ADDED,
                position=0,
                sort_key=sort_key,
            )
        self.db.add(row)
        # Setting the FK alone does not update an already-loaded collection, so
        # append explicitly to keep game.participants consistent for later readers.
        game.participants.append(row)
        return row

    def _within_request_duplicate_errors(
        self, resolved_participants: list[dict[str, Any]]
    ) -> list[dict]:
        """
        Find mentions that list the same Discord user more than once in one submit.

        Two entries resolving to the same user produce two rows for one
        (game_session_id, user_id) pair. Left unchecked the flush raises
        IntegrityError past the route's narrow error mapping, crashing the submit
        as a bare 500 / generic "Failed to submit" banner instead of an actionable
        per-field validation error. Mentions resolving to users who already occupy
        seats are NOT flagged here -- the editor save adopts their existing row in
        place (converted and moved), so no second insert is ever created.

        Args:
            resolved_participants: Successfully resolved participant dicts from the
                resolver (type/discord_id/display_name/original_input)

        Returns:
            List of invalid_mention error dicts (input/reason/suggestions); empty
            when every resolved user appears at most once in this request
        """
        seen_this_request: set[str] = set()
        errors: list[dict] = []

        for participant_data in resolved_participants:
            discord_id = participant_data.get("discord_id")
            # Placeholder rows have no linked user and cannot collide on identity.
            if not discord_id:
                continue
            if discord_id in seen_this_request:
                errors.append({
                    "input": str(participant_data.get("original_input", "")),
                    "reason": "This user is listed more than once",
                    "suggestions": [],
                })
            else:
                seen_this_request.add(discord_id)

        return errors

    async def _resolve_payload_mentions(
        self, game: game_model.GameSession, mentions: list[str]
    ) -> list[dict[str, Any]]:
        """
        Resolve typed-in mentions, one result per mention in the same order.

        Raises:
            ValidationError: If any mention cannot be resolved, or two mentions
                 resolve to the same Discord user
        """
        (
            valid_participants,
            validation_errors,
        ) = await self.participant_resolver.resolve_initial_participants(
            game.guild.guild_id,
            mentions,
        )

        # A within-request duplicate is just as fatal as an unresolvable mention: without
        # this pre-check the flush would raise IntegrityError past the route's narrow
        # error mapping, crashing the whole edit with no useful message.
        validation_errors.extend(self._within_request_duplicate_errors(valid_participants))

        if validation_errors:
            raise resolver_module.ValidationError(
                invalid_mentions=validation_errors,
                valid_participants=[p["original_input"] for p in valid_participants],
            )
        return valid_participants

    async def _update_status_schedules(
        self,
        game: game_model.GameSession,
    ) -> None:
        """
        Update status transition schedules for game.

        Args:
            game: Game session
        """
        status_schedule_result = await self.db.execute(
            select(game_status_schedule_model.GameStatusSchedule).where(
                game_status_schedule_model.GameStatusSchedule.game_id == game.id
            )
        )
        status_schedules = status_schedule_result.scalars().all()

        if game.status == game_model.GameStatus.SCHEDULED.value:
            await self._ensure_in_progress_schedule(game, status_schedules)
            await self._ensure_completed_schedule(game, status_schedules)
        elif game.status == game_model.GameStatus.IN_PROGRESS.value:
            await self._ensure_completed_schedule(game, status_schedules)
            await self._delete_schedules_with_target(
                status_schedules, game_model.GameStatus.IN_PROGRESS.value
            )
        elif game.status == game_model.GameStatus.COMPLETED.value:
            await self._ensure_archived_schedule_if_configured(game, status_schedules)
            await self._delete_schedules_with_target(
                status_schedules, game_model.GameStatus.COMPLETED.value
            )
        else:
            # ARCHIVED, CANCELLED — no future transitions
            for schedule in status_schedules:
                await self.db.delete(schedule)

    async def _delete_schedules_with_target(
        self,
        status_schedules: Sequence[game_status_schedule_model.GameStatusSchedule],
        target_status: str,
    ) -> None:
        for schedule in status_schedules:
            if schedule.target_status == target_status:
                await self.db.delete(schedule)

    async def _ensure_in_progress_schedule(
        self,
        game: game_model.GameSession,
        status_schedules: Sequence[game_status_schedule_model.GameStatusSchedule],
    ) -> None:
        """
        Ensure IN_PROGRESS status schedule exists and is up to date.

        Args:
            game: Game session
            status_schedules: Existing status schedules
        """
        in_progress_schedule = next(
            (
                s
                for s in status_schedules
                if s.target_status == game_model.GameStatus.IN_PROGRESS.value
            ),
            None,
        )
        if in_progress_schedule:
            in_progress_schedule.transition_time = game.scheduled_at
            in_progress_schedule.executed = False
        else:
            in_progress_schedule = game_status_schedule_model.GameStatusSchedule(
                id=str(uuid.uuid4()),
                game_id=game.id,
                target_status=game_model.GameStatus.IN_PROGRESS.value,
                transition_time=game.scheduled_at,
                executed=False,
            )
            self.db.add(in_progress_schedule)

    async def _ensure_completed_schedule(
        self,
        game: game_model.GameSession,
        status_schedules: Sequence[game_status_schedule_model.GameStatusSchedule],
    ) -> None:
        """
        Ensure COMPLETED status schedule exists and is up to date.

        Args:
            game: Game session
            status_schedules: Existing status schedules
        """
        completed_schedule = next(
            (
                s
                for s in status_schedules
                if s.target_status == game_model.GameStatus.COMPLETED.value
            ),
            None,
        )
        duration_minutes = (
            game.expected_duration_minutes
            if game.expected_duration_minutes is not None
            else DEFAULT_GAME_DURATION_MINUTES
        )
        completion_time = game.scheduled_at + datetime.timedelta(minutes=duration_minutes)

        if completed_schedule:
            completed_schedule.transition_time = completion_time
            completed_schedule.executed = False
        else:
            completed_schedule = game_status_schedule_model.GameStatusSchedule(
                id=str(uuid.uuid4()),
                game_id=game.id,
                target_status=game_model.GameStatus.COMPLETED.value,
                transition_time=completion_time,
                executed=False,
            )
            self.db.add(completed_schedule)

    async def _ensure_archived_schedule_if_configured(
        self,
        game: game_model.GameSession,
        status_schedules: Sequence[game_status_schedule_model.GameStatusSchedule],
    ) -> None:
        """
        Upsert an ARCHIVED status schedule if the game has archive_delay_seconds configured.

        Args:
            game: Game session
            status_schedules: Existing status schedules
        """
        if game.archive_delay_seconds is None:
            return

        archived_schedule = next(
            (
                s
                for s in status_schedules
                if s.target_status == game_model.GameStatus.ARCHIVED.value
            ),
            None,
        )
        archive_time = utc_now() + datetime.timedelta(seconds=game.archive_delay_seconds)

        if archived_schedule:
            archived_schedule.transition_time = archive_time
            archived_schedule.executed = False
        else:
            self.db.add(
                game_status_schedule_model.GameStatusSchedule(
                    id=str(uuid.uuid4()),
                    game_id=game.id,
                    target_status=game_model.GameStatus.ARCHIVED.value,
                    transition_time=archive_time,
                    executed=False,
                )
            )

    def _capture_old_state(
        self, game: game_model.GameSession
    ) -> tuple[int, list[participant_model.GameParticipant], PartitionedParticipants]:
        """
        Capture game participant state before updates for promotion detection.

        Args:
            game: Game session before updates

        Returns:
            Tuple of (old_max_players, old_participants_snapshot, old_partitioned)
        """
        old_max_players = resolve_max_players(game.max_players)
        old_participants_snapshot = [
            participant_model.GameParticipant(
                id=p.id,
                game_session_id=p.game_session_id,
                user_id=p.user_id,
                user=p.user,
                display_name=p.display_name,
                position=p.position,
                position_type=p.position_type,
                joined_at=p.joined_at,
                sort_key=p.sort_key,
                is_selected=p.is_selected,
            )
            for p in game.participants
        ]
        old_partitioned = partition_participants(
            old_participants_snapshot, old_max_players, signup_method=game.signup_method
        )
        return old_max_players, old_participants_snapshot, old_partitioned

    async def _update_image_fields(
        self,
        game: game_model.GameSession,
        thumbnail_data: bytes | None,
        thumbnail_mime_type: str | None,
        image_data: bytes | None,
        image_mime_type: str | None,
    ) -> None:
        """
        Update game thumbnail and banner images with reference counting.

        Releases old images (decrements reference count) before storing new ones.
        Images are automatically deleted when reference count reaches zero.

        Args:
            game: Game session to update
            thumbnail_data: Optional thumbnail binary data (empty bytes to remove)
            thumbnail_mime_type: Optional thumbnail MIME type
            image_data: Optional banner image binary data (empty bytes to remove)
            image_mime_type: Optional banner MIME type
        """
        if thumbnail_data is not None:
            if thumbnail_data == b"":
                # Remove thumbnail: release old image
                await release_image(self.db, game.thumbnail_id)
                game.thumbnail_id = None
            else:
                # Replace thumbnail: release old, store new
                await release_image(self.db, game.thumbnail_id)
                game.thumbnail_id = await store_image(
                    self.db, thumbnail_data, thumbnail_mime_type or "image/png"
                )

        if image_data is not None:
            if image_data == b"":
                # Remove banner: release old image
                await release_image(self.db, game.banner_image_id)
                game.banner_image_id = None
            else:
                # Replace banner: release old, store new
                await release_image(self.db, game.banner_image_id)
                game.banner_image_id = await store_image(
                    self.db, image_data, image_mime_type or "image/png"
                )

    async def _process_game_update_schedules(
        self,
        game: game_model.GameSession,
        schedule_needs_update: bool,
        status_schedule_needs_update: bool,
    ) -> None:
        """
        Update notification and status transition schedules if needed.

        Args:
            game: Game session
            schedule_needs_update: Whether notification schedule needs update
            status_schedule_needs_update: Whether status schedule needs update
        """
        if schedule_needs_update:
            reminder_minutes = (
                game.reminder_minutes if game.reminder_minutes is not None else [60, 15]
            )
            schedule_service = notification_schedule_service.NotificationScheduleService(self.db)
            await schedule_service.update_schedule(game, reminder_minutes)

        if status_schedule_needs_update:
            await self._update_status_schedules(game)

    async def _detect_and_notify_transitions(
        self,
        game: game_model.GameSession,
        old_partitioned: PartitionedParticipants,
    ) -> None:
        """
        Detect waitlist transitions and notify affected users.

        Args:
            game: Updated game session
            old_partitioned: Partitioned participants before update
        """
        await waitlist_transitions.detect_and_notify_transitions(self.db, game, old_partitioned)

    @staticmethod
    def _collapse_mention_tokens_for_update(
        game: game_model.GameSession,
        update_data: game_schemas.GameUpdateRequest,
    ) -> None:
        """Collapse labeled mention tokens in updated description / signup_instructions."""
        if update_data.description is not None:
            game.description = channel_resolver_module.collapse_mention_tokens(game.description)
        if update_data.signup_instructions is not None:
            game.signup_instructions = channel_resolver_module.collapse_mention_tokens(
                game.signup_instructions
            )

    async def _resolve_channel_mentions_for_update(
        self,
        game: game_model.GameSession,
        update_data: game_schemas.GameUpdateRequest,
    ) -> None:
        """
        Resolve channel mentions in updated free-text fields and mutate game in place.

        Resolves where (always, when updated), description and signup_instructions
        (only when '#' is present). Raises ValidationError if any channel mentions
        cannot be resolved.

        Args:
            game: Game session to mutate
            update_data: Incoming update data

        Raises:
            resolver_module.ValidationError: If any channel mentions cannot be resolved
        """
        all_channel_errors: list[dict] = []

        if update_data.where is not None and game.where:
            resolved_value, errors = await self.channel_resolver.resolve_channel_mentions(
                game.where,
                game.guild.guild_id,
                field_label=_FREE_TEXT_FIELD_LABELS["where"],
            )
            game.where = resolved_value
            all_channel_errors.extend(errors)

        for field_name, is_updated in (
            ("description", update_data.description is not None),
            ("signup_instructions", update_data.signup_instructions is not None),
        ):
            if is_updated:
                current_value = getattr(game, field_name)
                if current_value and "#" in current_value:
                    resolved_value, errors = await self.channel_resolver.resolve_channel_mentions(
                        current_value,
                        game.guild.guild_id,
                        field_label=_FREE_TEXT_FIELD_LABELS[field_name],
                    )
                    setattr(game, field_name, resolved_value)
                    all_channel_errors.extend(errors)

        if all_channel_errors:
            raise resolver_module.ValidationError(
                invalid_mentions=all_channel_errors,
                valid_participants=[],
            )

    async def _resolve_mentions_for_update(
        self,
        game: game_model.GameSession,
        update_data: game_schemas.GameUpdateRequest,
    ) -> None:
        """
        Resolve @mention tokens in updated free-text fields and mutate game in place.

        Applies to description and signup_instructions when they are being updated
        and contain @ tokens. Raises ValidationError if any mentions cannot be
        resolved.

        Args:
            game: Game session to mutate
            update_data: Incoming update data

        Raises:
            resolver_module.ValidationError: If any @mentions cannot be resolved
        """
        all_mention_errors: list[dict] = []

        for field_name, is_updated in (
            ("description", update_data.description is not None),
            ("signup_instructions", update_data.signup_instructions is not None),
        ):
            if is_updated:
                current_value = getattr(game, field_name)
                if current_value and "@" in current_value:
                    (
                        resolved_value,
                        errors,
                    ) = await self.participant_resolver.resolve_mentions_in_text(
                        current_value,
                        game.guild.guild_id,
                    )
                    setattr(game, field_name, resolved_value)
                    all_mention_errors.extend(errors)

        if all_mention_errors:
            raise resolver_module.ValidationError(
                invalid_mentions=all_mention_errors,
                valid_participants=[],
            )

    async def _resolve_emoji_fields_for_update(
        self,
        game: game_model.GameSession,
        update_data: game_schemas.GameUpdateRequest,
    ) -> None:
        """Resolve :emoji_name: tokens in updated title, description, and signup_instructions."""
        if not self.emoji_resolver:
            return
        for field_name, is_updated in (
            ("title", update_data.title is not None),
            ("description", update_data.description is not None),
            ("signup_instructions", update_data.signup_instructions is not None),
        ):
            if is_updated:
                current_value = getattr(game, field_name)
                if current_value and ":" in current_value:
                    resolved_value, _ = await self.emoji_resolver.resolve_emoji_mentions(
                        current_value,
                        game.guild.guild_id,
                    )
                    setattr(game, field_name, resolved_value)

    async def update_game(
        self,
        game_id: str,
        update_data: game_schemas.GameUpdateRequest,
        current_user: auth_schemas.CurrentUser,
        role_service: roles_module.RoleVerificationService,
        thumbnail_data: bytes | None = None,
        thumbnail_mime_type: str | None = None,
        image_data: bytes | None = None,
        image_mime_type: str | None = None,
    ) -> game_model.GameSession:
        """
        Update game session with Bot Manager authorization.

        Does not commit. Caller must commit transaction.

        Args:
            game_id: Game session UUID
            update_data: Update data
            current_user: Current authenticated user (CurrentUser schema)
            role_service: Role verification service
            thumbnail_data: Optional thumbnail image binary data (empty bytes to remove)
            thumbnail_mime_type: Optional thumbnail MIME type (empty string to remove)
            image_data: Optional banner image binary data (empty bytes to remove)
            image_mime_type: Optional banner MIME type (empty string to remove)

        Returns:
            Updated game session

        Raises:
            ValueError: If game not found or user lacks permission
        """
        # Lock before loading so the participant keys read below cannot be
        # changed by a concurrent save until this transaction ends.
        if update_data.participants is not None:
            await lock_game_row(self.db, game_id)

        game = await self.get_game(game_id)
        if game is None:
            msg = "Game not found"
            raise ValueError(msg)

        from services.api.dependencies import (  # noqa: PLC0415
            permissions as permissions_deps,
        )

        # Check authorization: host, Bot Manager, or admin
        can_manage = await permissions_deps.can_manage_game(
            game_host_id=game.host.discord_id,
            guild_id=game.guild.guild_id,
            current_user=current_user,
            role_service=role_service,
            db=self.db,
        )

        if not can_manage:
            msg = (
                "You don't have permission to update this game. "
                "Only the host, Bot Managers, or guild admins can edit games."
            )
            raise ValueError(msg)

        # Capture current participant state for promotion detection
        (
            _old_max_players,
            _old_participants_snapshot,
            old_partitioned,
        ) = self._capture_old_state(game)
        old_notify = game_change_notifications.capture_notify_snapshot(game)

        # Update game fields
        schedule_needs_update, status_schedule_needs_update = self._update_game_fields(
            game, update_data
        )

        # Labeled tokens must be collapsed before any scanner sees them
        self._collapse_mention_tokens_for_update(game, update_data)

        # Resolve channel mentions in updated free-text fields
        await self._resolve_channel_mentions_for_update(game, update_data)

        # Resolve @mention tokens in updated free-text fields
        await self._resolve_mentions_for_update(game, update_data)

        # Resolve :emoji_name: tokens in updated free-text fields
        await self._resolve_emoji_fields_for_update(game, update_data)

        # Update images if provided
        await self._update_image_fields(
            game, thumbnail_data, thumbnail_mime_type, image_data, image_mime_type
        )

        # Handle participant removals
        if update_data.removed_participant_ids:
            await self._remove_participants(game, update_data.removed_participant_ids)

        # Handle participant updates
        if update_data.participants is not None:
            await self._update_prefilled_participants(game, update_data.participants)

        # Update schedules if needed
        await self._process_game_update_schedules(
            game, schedule_needs_update, status_schedule_needs_update
        )

        # Refresh game object to get updated relationships from database
        await self.db.refresh(game, ["participants"])

        # Reload game with all relationships
        game = await self.get_game(game.id)
        if game is None:
            msg = "Failed to reload updated game"
            raise ValueError(msg)

        # Detect promotions/demotions and notify affected users
        await self._detect_and_notify_transitions(game, old_partitioned)

        # When clearing post_at on a not-yet-announced game, announce immediately.
        # Also handles recurrence clones where post_at=NULL but recur_rule is set.
        if (
            update_data.clear_post_at
            and game.message_id is None
            and (game.post_at is not None or game.recur_rule is not None)
        ):
            if game.post_at is None:
                game.post_at = datetime.datetime.now(datetime.UTC).replace(tzinfo=None)
            else:
                game.post_at = None
            reminder_minutes = (
                game.reminder_minutes if game.reminder_minutes is not None else [60, 15]
            )
            await self._setup_game_schedules(game, reminder_minutes)
            await self._publish_game_created(game, game.channel)
            return game

        # Only publish updated event for games that have already been announced
        if game.message_id is not None:
            await game_change_notifications.notify_participants_of_changes(
                self.db, game, old_notify
            )
            await self._publish_game_updated(game)

        return game

    async def delete_game(
        self,
        game_id: str,
        current_user: auth_schemas.CurrentUser,
        role_service: roles_module.RoleVerificationService,
    ) -> None:
        """
        Cancel game session with Bot Manager authorization.

        Does not commit. Caller must commit transaction.

        Args:
            game_id: Game session UUID
            current_user: Current authenticated user (CurrentUser schema)
            role_service: Role verification service

        Raises:
            ValueError: If game not found or user lacks permission
        """
        game = await self.get_game(game_id)
        if game is None:
            msg = "Game not found"
            raise ValueError(msg)

        from services.api.dependencies import (  # noqa: PLC0415
            permissions as permissions_deps,
        )

        # Check authorization: host, Bot Manager, or admin
        can_manage = await permissions_deps.can_manage_game(
            game_host_id=game.host.discord_id,
            guild_id=game.guild.guild_id,
            current_user=current_user,
            role_service=role_service,
            db=self.db,
        )

        if not can_manage:
            msg = (
                "You don't have permission to cancel this game. "
                "Only the host, Bot Managers, or guild admins can cancel games."
            )
            raise ValueError(msg)

        await self._delete_game_internal(game)

    async def _delete_game_internal(self, game: game_model.GameSession) -> None:
        """
        Delete a game without auth checks.

        Releases image references, deletes the game row, and enqueues the
        cancellation action in bot_action_queue. Used by both ``delete_game``
        (after auth) and the bot embed-deletion handler which bypasses HTTP auth.

        Does not commit. Caller must commit transaction.

        Args:
            game: Game session model instance to delete
        """
        await cancel_game_service(self.db, game)

    async def join_game(
        self,
        game_id: str,
        user_discord_id: str,
        user_role_ids: Sequence[str] = (),
    ) -> participant_model.GameParticipant:
        """
        Join game as participant.

        Does not commit. Caller must commit transaction.

        Args:
            game_id: Game session UUID
            user_discord_id: User's Discord ID
            user_role_ids: Guild role ids the user holds, used to rank the join
                when the game's template lists priority roles

        Returns:
            Created participant record

        Raises:
            ValueError: If already joined, game full, or game not scheduled
        """
        game = await self.get_game(game_id)
        if game is None:
            msg = "Game not found"
            raise ValueError(msg)

        if game.status != game_model.GameStatus.SCHEDULED.value:
            msg = "Game is not open for joining"
            raise ValueError(msg)

        # Get user (create if not exists)
        user = await self.participant_resolver.ensure_user_exists(self.db, user_discord_id)

        # Check if user is already a participant (idempotent operation)
        existing_participant_result = await self.db.execute(
            select(participant_model.GameParticipant).where(
                participant_model.GameParticipant.game_session_id == game_id,
                participant_model.GameParticipant.user_id == user.id,
            )
        )
        existing_participant = existing_participant_result.scalar_one_or_none()
        if existing_participant is not None:
            logger.info(
                "User already in game (idempotent join): game_id=%s, user_id=%s",
                game_id,
                user.id,
            )
            return existing_participant

        # Verify guild and channel configuration exist before allowing the join
        guild_result = await self.db.execute(
            select(guild_model.GuildConfiguration).where(
                guild_model.GuildConfiguration.id == game.guild_id
            )
        )
        guild_config = guild_result.scalar_one_or_none()
        if guild_config is None:
            msg = f"Guild configuration not found for ID: {game.guild_id}"
            raise ValueError(msg)

        channel_result = await self.db.execute(
            select(channel_model.ChannelConfiguration).where(
                channel_model.ChannelConfiguration.id == game.channel_id
            )
        )
        channel_config = channel_result.scalar_one_or_none()
        if channel_config is None:
            msg = f"Channel configuration not found for ID: {game.channel_id}"
            raise ValueError(msg)

        # HOST_SELECTED games never accept self-joins - only the host adds
        # participants (the join button is disabled client-side for this method).
        # Every other signup method (SELF_SIGNUP, HOST_SELECTED_WITH_WAITLIST,
        # ROLE_BASED) always accepts the join regardless of capacity; a
        # participant past max_players simply lands in the overflow/waitlist
        # group computed by partition_participants rather than being rejected.
        if game.signup_method == SignupMethod.HOST_SELECTED:
            msg = "This game does not accept self-signups; only the host can add participants"
            raise ValueError(msg)

        participant = await join_participant(self.db, game, user, user_role_ids)

        # Create delayed join notification schedule
        await schedule_join_notification(
            db=self.db,
            game_id=game_id,
            participant_id=participant.id,
            game_scheduled_at=game.scheduled_at,
            delay_seconds=60,
        )

        # Reload game with relationships for event publishing
        game = await self.get_game(game_id)
        if game is None:
            msg = "Failed to reload game after join"
            raise ValueError(msg)

        # Publish game.updated event
        await self._publish_game_updated(game)

        return participant

    async def leave_game(
        self,
        game_id: str,
        user_discord_id: str,
    ) -> None:
        """
        Leave game as participant.

        Does not commit. Caller must commit transaction.

        Args:
            game_id: Game session UUID
            user_discord_id: User's Discord ID

        Raises:
            ValueError: If not a participant or game completed
        """
        logger.info(
            "leave_game service: game_id=%s, user_discord_id=%s",
            game_id,
            user_discord_id,
        )
        game = await self.get_game(game_id)
        if game is None:
            logger.error("Game not found: %s", game_id)
            msg = "Game not found"
            raise ValueError(msg)

        if game.status == game_model.GameStatus.COMPLETED.value:
            logger.error("Cannot leave completed game: %s", game_id)
            msg = "Cannot leave completed game"
            raise ValueError(msg)

        # Get user
        user_result = await self.db.execute(
            select(user_model.User).where(user_model.User.discord_id == user_discord_id)
        )
        user = user_result.scalar_one_or_none()
        if user is None:
            logger.error("User not found: discord_id=%s", user_discord_id)
            msg = "User not found"
            raise ValueError(msg)

        logger.info("Found user: id=%s, discord_id=%s", user.id, user.discord_id)

        # Find participant
        participant_result = await self.db.execute(
            select(participant_model.GameParticipant).where(
                participant_model.GameParticipant.game_session_id == game_id,
                participant_model.GameParticipant.user_id == user.id,
            )
        )
        participant = participant_result.scalar_one_or_none()
        if participant is None:
            logger.info(
                "User not in game (already left or never joined): game_id=%s, user_id=%s",
                game_id,
                user.id,
            )
            return

        logger.info("Found participant: id=%s, deleting...", participant.id)

        game = await leave_game_and_notify(self.db, game, participant)

        # Publish game.updated event
        await self._publish_game_updated(game)

    async def _publish_game_created(
        self,
        game: game_model.GameSession,
        channel_config: channel_model.ChannelConfiguration,
    ) -> None:
        """Enqueue a game_created action in bot_action_queue."""
        self.db.add(
            BotActionQueue(
                action_type="game_created",
                game_id=game.id,
                channel_id=channel_config.channel_id,
            )
        )
        logger.info("Enqueued game_created action for game %s", game.id)

    async def _publish_game_updated(self, game: game_model.GameSession) -> None:
        """Upsert a message_refresh_queue row and notify SSE clients via pg_notify."""
        channel_id = game.channel.channel_id
        stmt = (
            pg_insert(MessageRefreshQueue)
            .values(game_id=game.id, channel_id=channel_id)
            .on_conflict_do_update(
                index_elements=["channel_id", "game_id"],
                set_={"enqueued_at": func.now()},
            )
        )
        await self.db.execute(stmt)

        payload = json.dumps({"game_id": game.id, "guild_id": game.guild_id})
        await self.db.execute(
            text("SELECT pg_notify('game_updated_sse', :payload)").bindparams(payload=payload)
        )
        logger.info("Queued message refresh and notified SSE for game %s", game.id)

    async def _publish_player_removed(
        self,
        game: game_model.GameSession,
        participant: participant_model.GameParticipant,
    ) -> None:
        """Enqueue a player_removed action in bot_action_queue."""
        self.db.add(
            BotActionQueue(
                action_type="player_removed",
                game_id=game.id,
                discord_id=participant.user.discord_id if participant.user else None,
                message_id=game.message_id or "",
                channel_id=game.channel.channel_id,
                payload={
                    "display_name": participant.display_name,
                    "game_title": game.title,
                    "game_scheduled_at": (
                        game.scheduled_at.isoformat() if game.scheduled_at else None
                    ),
                },
            )
        )
        logger.info(
            "Enqueued player_removed action for participant %s from game %s",
            participant.id,
            game.id,
        )
