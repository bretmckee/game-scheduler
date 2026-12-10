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


"""Shared button-join core for the API and the bot.

A button join takes no lock and reads no list: its key is the database clock
minus the joiner's tier offset, so it sorts into place among existing rows and
anyone pushed past ``max_players`` is bumped by plain sorting. Same-microsecond
collisions on ``unique_game_sort_key`` retry one microsecond later, so a joiner
always lands below a row that already holds its key.
"""

import logging
from collections.abc import Sequence

from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import set_committed_value

from shared.models.game import GameSession
from shared.models.participant import UNPOSITIONED_SENTINEL, GameParticipant, ParticipantType
from shared.models.signup_method import SignupMethod
from shared.models.user import User
from shared.services import waitlist_transitions
from shared.utils.games import resolve_max_players
from shared.utils.participant_ordering import join_key
from shared.utils.participant_sorting import partition_participants, resolve_role_position

logger = logging.getLogger(__name__)

MAX_JOIN_ATTEMPTS = 5
SORT_KEY_CONSTRAINT = "unique_game_sort_key"

_NOW_US_SQL = text("SELECT (extract(epoch FROM clock_timestamp()) * 1000000)::bigint")


async def database_now_us(db: AsyncSession) -> int:
    """Return the database wall clock in epoch microseconds.

    The API and the bot both write keys, so "now" always comes from Postgres
    ``clock_timestamp()`` (not transaction-start ``now()`` or a Python clock).
    """
    result = await db.execute(_NOW_US_SQL)
    return int(result.scalar_one())


def is_sort_key_collision(exc: IntegrityError) -> bool:
    """Return True when ``exc`` is a violation of ``unique_game_sort_key``."""
    return SORT_KEY_CONSTRAINT in str(exc.orig)


async def join_participant(
    db: AsyncSession,
    game: GameSession,
    user: User,
    user_role_ids: Sequence[str],
) -> GameParticipant:
    """Insert a self-join participant and notify waitlist transitions.

    Precondition: ``game`` has ``participants`` (with ``.user``), ``template``,
    ``guild`` and ``channel`` loaded. Does not commit; caller must commit.

    Args:
        db: Async database session.
        game: Game being joined.
        user: Joining user.
        user_role_ids: Guild role ids the user holds; only consulted when the
            game's template lists priority roles.

    Returns:
        The inserted participant.

    Raises:
        IntegrityError: The user already joined (``unique_game_participant``),
            or every key-collision retry failed.
    """
    old_partitioned = partition_participants(
        game.participants, resolve_max_players(game.max_players), signup_method=game.signup_method
    )

    priority_role_ids = (game.template.signup_priority_role_ids or []) if game.template else []
    role_index = resolve_role_position(list(user_role_ids), priority_role_ids)
    # Legacy position fields stay written until the position column is dropped.
    if role_index is None:
        position_type, position = ParticipantType.SELF_ADDED, UNPOSITIONED_SENTINEL
    else:
        position_type, position = ParticipantType.ROLE_MATCHED, role_index
    sort_key = join_key(
        await database_now_us(db),
        role_index,
        SignupMethod(game.signup_method).uses_role_priority,
    )

    participant = await _insert_with_retry(db, game, user, position_type, position, sort_key)

    await db.refresh(game, ["participants"])
    await waitlist_transitions.detect_and_notify_transitions(db, game, old_partitioned)
    return participant


async def _insert_with_retry(
    db: AsyncSession,
    game: GameSession,
    user: User,
    position_type: int,
    position: int,
    sort_key: int,
) -> GameParticipant:
    # unique_game_sort_key is deferrable, so it cannot be an ON CONFLICT arbiter;
    # each attempt runs in a savepoint so a collision leaves the outer
    # transaction usable.
    for attempt in range(1, MAX_JOIN_ATTEMPTS + 1):
        participant = GameParticipant(
            game_session_id=game.id,
            user_id=user.id,
            display_name=None,
            position_type=position_type,
            position=position,
            sort_key=sort_key + attempt - 1,
        )
        try:
            async with db.begin_nested():
                db.add(participant)
                await db.flush()
        except IntegrityError as exc:
            if not is_sort_key_collision(exc) or attempt == MAX_JOIN_ATTEMPTS:
                raise
            logger.info(
                "sort_key collision joining game %s at %s; retrying",
                game.id,
                participant.sort_key,
            )
        else:
            # Populate the relationship without backref events so partitioning
            # can read participant.user without an async lazy load, and a
            # rolled-back attempt is never cascaded back in via user.participations.
            set_committed_value(participant, "user", user)
            return participant
    msg = "unreachable: join retry loop exited without returning or raising"
    raise AssertionError(msg)
