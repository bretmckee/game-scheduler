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


"""Participant sorting utilities for consistent ordering across services."""

from dataclasses import dataclass
from typing import TYPE_CHECKING

from shared.models.signup_method import SignupMethod
from shared.utils.games import DEFAULT_MAX_PLAYERS

if TYPE_CHECKING:
    from shared.models.participant import GameParticipant


@dataclass
class PartitionedParticipants:
    """Result of partitioning participants into confirmed and overflow groups.

    This provides a single source of truth for participant ordering that accounts
    for placeholders, ensuring consistent behavior across bot formatters, API
    services, and notification logic.

    Participants are sorted by sort_key before partitioning into confirmed and
    overflow groups based on max_players (and is_selected in waitlist mode).
    """

    all_sorted: list["GameParticipant"]
    """All participants sorted by sort_key"""

    confirmed: list["GameParticipant"]
    """Participants in confirmed slots, in key order"""

    overflow: list["GameParticipant"]
    """Participants in overflow/waitlist, in key order"""

    confirmed_real_user_ids: set[str]
    """Discord IDs of confirmed participants with user accounts"""

    overflow_real_user_ids: set[str]
    """Discord IDs of overflow participants with user accounts"""

    def cleared_waitlist(self, previous: "PartitionedParticipants") -> set[str]:
        """
        Identify users who cleared the waitlist (promoted from overflow to confirmed).

        Compares this state with a previous state to find users who were in overflow
        before but are now in confirmed participants.

        Args:
            previous: Previous PartitionedParticipants state

        Returns:
            Set of Discord IDs of users promoted from overflow to confirmed
        """
        return {
            discord_id
            for discord_id in previous.overflow_real_user_ids
            if discord_id in self.confirmed_real_user_ids
        }

    def entered_waitlist(self, previous: "PartitionedParticipants") -> set[str]:
        """
        Identify users who entered the waitlist (demoted from confirmed to overflow).

        Compares this state with a previous state to find users who were in confirmed
        before but are now in overflow.

        Args:
            previous: Previous PartitionedParticipants state

        Returns:
            Set of Discord IDs of users demoted from confirmed to overflow
        """
        return {
            discord_id
            for discord_id in previous.confirmed_real_user_ids
            if discord_id in self.overflow_real_user_ids
        }


def resolve_role_position(user_role_ids: list[str], priority_role_ids: list[str]) -> int | None:
    """Return the index of the user's highest-priority role, or None.

    Checks priority_role_ids in order and returns the index of the first role
    the user holds (0 = highest priority).

    Args:
        user_role_ids: Role IDs the user holds in the guild
        priority_role_ids: Ordered list of priority role IDs from the game template

    Returns:
        Index into priority_role_ids of the first match, or None when the user
        holds none of them (or the list is empty)
    """
    user_role_set = set(user_role_ids)
    for index, role_id in enumerate(priority_role_ids):
        if role_id in user_role_set:
            return index
    return None


def sort_participants(participants: list["GameParticipant"]) -> list["GameParticipant"]:
    """Return participants in display order (ascending sort_key).

    The key already encodes tier (host, priority role, self-signup) and every
    host reorder, so no other field takes part in ordering.
    """
    return sorted(participants, key=lambda p: p.sort_key)


def partition_participants(
    participants: list["GameParticipant"],
    max_players: int | None = None,
    signup_method: str | SignupMethod = SignupMethod.SELF_SIGNUP,
) -> PartitionedParticipants:
    """Sort and partition participants into confirmed and overflow groups.

    This function handles both real users and placeholder participants,
    ensuring consistent ordering logic across the application.

    Args:
        participants: List of all participants (including placeholders)
        max_players: Maximum confirmed participants (defaults to DEFAULT_MAX_PLAYERS if None)
        signup_method: Signup method governing partition logic

    Returns:
        PartitionedParticipants with sorted lists and pre-computed ID sets

    Example:
        >>> partitioned = partition_participants(
        ...     game.participants, game.max_players, game.signup_method
        ... )
        >>> confirmed_ids = partitioned.confirmed_real_user_ids
        >>> overflow_ids = partitioned.overflow_real_user_ids
    """
    max_players = max_players or DEFAULT_MAX_PLAYERS
    sorted_all = sort_participants(participants)

    if signup_method == SignupMethod.HOST_SELECTED_WITH_WAITLIST:
        # Selection, not origin, confirms a row; everyone else waits in key order.
        confirmed = [p for p in sorted_all if p.is_selected][:max_players]
        confirmed_rows = {id(p) for p in confirmed}
        overflow = [p for p in sorted_all if id(p) not in confirmed_rows]
    else:
        confirmed = sorted_all[:max_players]
        overflow = sorted_all[max_players:]

    confirmed_ids = {p.user.discord_id for p in confirmed if p.user and p.user.discord_id}
    overflow_ids = {p.user.discord_id for p in overflow if p.user and p.user.discord_id}

    return PartitionedParticipants(
        all_sorted=sorted_all,
        confirmed=confirmed,
        overflow=overflow,
        confirmed_real_user_ids=confirmed_ids,
        overflow_real_user_ids=overflow_ids,
    )
