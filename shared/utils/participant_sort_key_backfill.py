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


"""One-off backfill of participant ``sort_key`` and ``is_selected`` from legacy ordering.

Shared between the Alembic migrations that run it and the tests that exercise
it directly, so the two can't drift. ``backfill_participant_sort_keys`` keys
every row once; ``fill_missing_sort_keys`` later keys only rows still NULL
(written by an older release) so it never undoes a host reorder.

Both read the legacy ``position`` column, so they only work at the migration
revisions that still have it; migration 6f768833308f drops it.

Each game's rows are walked in the legacy ``(position_type, position,
joined_at, id)`` order. A row's key is its join time minus its tier offset, but
never at or above the previous row's key: a plain formula would break the
legacy order for self-signups a host dragged in SELF_SIGNUP games and for
HOST_ADDED rows ordered by position rather than join time.
"""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from itertools import groupby
from operator import attrgetter

from sqlalchemy import Connection, text

from shared.models.participant import ParticipantType
from shared.models.signup_method import SignupMethod
from shared.schemas.template import MAX_PRIORITY_ROLES
from shared.utils.games import resolve_max_players
from shared.utils.participant_ordering import HOST_OFFSET_US, role_offset

_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_ONE_US = timedelta(microseconds=1)

SELECT_LEGACY_PARTICIPANTS_SQL = """
    SELECT p.game_session_id, g.signup_method, g.max_players,
           p.id, p.position_type, p.position, p.joined_at
    FROM game_participants p
    JOIN game_sessions g ON g.id = p.game_session_id
    ORDER BY p.game_session_id
"""

SELECT_GAMES_MISSING_SORT_KEYS_SQL = """
    SELECT p.game_session_id, g.signup_method,
           p.id, p.position_type, p.position, p.joined_at, p.sort_key
    FROM game_participants p
    JOIN game_sessions g ON g.id = p.game_session_id
    WHERE p.game_session_id IN (
        SELECT game_session_id FROM game_participants WHERE sort_key IS NULL
    )
    ORDER BY p.game_session_id
"""

UPDATE_SORT_KEY_SQL = """
    UPDATE game_participants
    SET sort_key = :sort_key, is_selected = :is_selected
    WHERE id = :id
"""


@dataclass(frozen=True)
class LegacyParticipant:
    """The legacy ordering fields of one participant row."""

    id: str
    position_type: int
    position: int
    joined_at: datetime


@dataclass(frozen=True)
class BackfilledParticipant:
    """The new ordering fields computed for one participant row."""

    id: str
    sort_key: int
    is_selected: bool


def compute_sort_keys(
    participants: list[LegacyParticipant],
    signup_method: str,
    max_players: int | None,
) -> list[BackfilledParticipant]:
    """Return new ordering fields for one game's participants, in legacy order.

    Keys are strictly increasing in the returned order. ``is_selected`` is set
    only for HOST_SELECTED_WITH_WAITLIST games, on the first ``max_players``
    HOST_ADDED rows, matching the legacy waitlist-mode partition.
    """
    uses_role_priority = SignupMethod(signup_method).uses_role_priority
    selecting = signup_method == SignupMethod.HOST_SELECTED_WITH_WAITLIST
    seats_left = resolve_max_players(max_players)
    legacy_order = sorted(participants, key=_legacy_order)

    result: list[BackfilledParticipant] = []
    previous_key: int | None = None
    for participant in legacy_order:
        key = _joined_us(participant.joined_at) - _tier_offset(participant, uses_role_priority)
        if previous_key is not None and key <= previous_key:
            key = previous_key + 1
        previous_key = key

        is_selected = False
        if selecting and participant.position_type == ParticipantType.HOST_ADDED and seats_left:
            is_selected = True
            seats_left -= 1
        result.append(BackfilledParticipant(participant.id, key, is_selected))
    return result


def compute_missing_sort_keys(
    missing: list[LegacyParticipant],
    taken_keys: set[int],
    signup_method: str,
) -> list[BackfilledParticipant]:
    """Key rows a pre-sort_key writer left NULL, without touching keyed rows.

    Missing rows are chained in legacy order from their join time minus tier
    offset, then bumped past any key the game already holds. In waitlist-mode
    games a HOST_ADDED row is selected, which is what its legacy type meant.
    """
    uses_role_priority = SignupMethod(signup_method).uses_role_priority
    selecting = signup_method == SignupMethod.HOST_SELECTED_WITH_WAITLIST
    taken = set(taken_keys)

    result: list[BackfilledParticipant] = []
    previous_key: int | None = None
    for participant in sorted(missing, key=_legacy_order):
        key = _joined_us(participant.joined_at) - _tier_offset(participant, uses_role_priority)
        if previous_key is not None and key <= previous_key:
            key = previous_key + 1
        while key in taken:
            key += 1
        taken.add(key)
        previous_key = key
        is_selected = selecting and participant.position_type == ParticipantType.HOST_ADDED
        result.append(BackfilledParticipant(participant.id, key, is_selected))
    return result


def fill_missing_sort_keys(connection: Connection) -> None:
    """Key every participant whose ``sort_key`` is still NULL."""
    rows = connection.execute(text(SELECT_GAMES_MISSING_SORT_KEYS_SQL)).all()

    updates: list[dict[str, object]] = []
    for _, game_rows in groupby(rows, key=attrgetter("game_session_id")):
        game_rows_list = list(game_rows)
        missing = [
            LegacyParticipant(r.id, r.position_type, r.position, r.joined_at)
            for r in game_rows_list
            if r.sort_key is None
        ]
        taken = {r.sort_key for r in game_rows_list if r.sort_key is not None}
        updates.extend(
            {"id": b.id, "sort_key": b.sort_key, "is_selected": b.is_selected}
            for b in compute_missing_sort_keys(missing, taken, game_rows_list[0].signup_method)
        )

    if updates:
        connection.execute(text(UPDATE_SORT_KEY_SQL), updates)


def backfill_participant_sort_keys(connection: Connection) -> None:
    """Write ``sort_key`` and ``is_selected`` for every participant of every game."""
    rows = connection.execute(text(SELECT_LEGACY_PARTICIPANTS_SQL)).all()

    updates: list[dict[str, object]] = []
    for _, game_rows in groupby(rows, key=attrgetter("game_session_id")):
        game_rows_list = list(game_rows)
        legacy = [
            LegacyParticipant(r.id, r.position_type, r.position, r.joined_at)
            for r in game_rows_list
        ]
        game = game_rows_list[0]
        updates.extend(
            {"id": b.id, "sort_key": b.sort_key, "is_selected": b.is_selected}
            for b in compute_sort_keys(legacy, game.signup_method, game.max_players)
        )

    if updates:
        connection.execute(text(UPDATE_SORT_KEY_SQL), updates)


def _legacy_order(participant: LegacyParticipant) -> tuple[int, int, datetime, str]:
    return (participant.position_type, participant.position, participant.joined_at, participant.id)


def _joined_us(joined_at: datetime) -> int:
    # joined_at is stored naive and written as UTC (see shared.models.base.utc_now).
    aware = joined_at if joined_at.tzinfo else joined_at.replace(tzinfo=UTC)
    return (aware - _EPOCH) // _ONE_US


def _tier_offset(participant: LegacyParticipant, uses_role_priority: bool) -> int:
    if participant.position_type == ParticipantType.HOST_ADDED:
        return HOST_OFFSET_US
    if (
        participant.position_type == ParticipantType.ROLE_MATCHED
        and uses_role_priority
        and 0 <= participant.position < MAX_PRIORITY_ROLES
    ):
        return role_offset(participant.position)
    return 0
