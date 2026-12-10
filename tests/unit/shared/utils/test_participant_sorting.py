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


"""Tests for participant sorting utilities."""

from types import SimpleNamespace

from shared.models.participant import ParticipantType
from shared.models.signup_method import SignupMethod
from shared.utils.games import DEFAULT_MAX_PLAYERS
from shared.utils.participant_ordering import HOST_OFFSET_US
from shared.utils.participant_sorting import (
    PartitionedParticipants,
    partition_participants,
    resolve_role_position,
    sort_participants,
)

NOW_US = 1_800_000_000_000_000
WAITLIST = SignupMethod.HOST_SELECTED_WITH_WAITLIST


def make_participant(
    name: str,
    sort_key: int,
    *,
    discord_id: str | None = None,
    is_selected: bool = False,
    position_type: int = ParticipantType.SELF_ADDED,
) -> SimpleNamespace:
    """Build a participant stand-in carrying only the fields ordering reads."""
    user = SimpleNamespace(discord_id=discord_id) if discord_id else None
    return SimpleNamespace(
        id=name,
        sort_key=sort_key,
        is_selected=is_selected,
        position_type=position_type,
        user=user,
        display_name=None if user else name,
    )


def players(count: int) -> list[SimpleNamespace]:
    """Return ``count`` real-user participants already in key order."""
    return [make_participant(f"p{i}", NOW_US + i, discord_id=f"discord_{i}") for i in range(count)]


class TestSortParticipants:
    """sort_participants orders by sort_key alone."""

    def test_empty_list_returns_empty(self):
        assert sort_participants([]) == []

    def test_sorts_ascending_by_key_regardless_of_input_order(self):
        a = make_participant("a", NOW_US + 1)
        b = make_participant("b", NOW_US + 2)
        c = make_participant("c", NOW_US + 3)

        assert sort_participants([c, a, b]) == [a, b, c]

    def test_host_tier_negative_keys_sort_first(self):
        host = make_participant(
            "host", NOW_US - HOST_OFFSET_US, position_type=ParticipantType.HOST_ADDED
        )
        joiner = make_participant("joiner", NOW_US)

        assert sort_participants([joiner, host]) == [host, joiner]

    def test_position_type_does_not_affect_order(self):
        """A self-added row dragged above a host-added row stays above it."""
        dragged = make_participant("dragged", NOW_US - 10, position_type=ParticipantType.SELF_ADDED)
        host = make_participant("host", NOW_US, position_type=ParticipantType.HOST_ADDED)
        role = make_participant("role", NOW_US + 10, position_type=ParticipantType.ROLE_MATCHED)

        assert sort_participants([role, host, dragged]) == [dragged, host, role]

    def test_does_not_mutate_input(self):
        a = make_participant("a", NOW_US + 1)
        b = make_participant("b", NOW_US + 2)
        given = [b, a]

        sort_participants(given)

        assert given == [b, a]


class TestPartitionParticipants:
    """partition_participants slices the key order for non-waitlist methods."""

    def test_confirmed_is_first_max_players_in_key_order(self):
        p0, p1, p2, p3, p4 = players(5)

        result = partition_participants([p4, p2, p0, p3, p1], max_players=3)

        assert result.all_sorted == [p0, p1, p2, p3, p4]
        assert result.confirmed == [p0, p1, p2]
        assert result.overflow == [p3, p4]
        assert result.confirmed_real_user_ids == {"discord_0", "discord_1", "discord_2"}
        assert result.overflow_real_user_ids == {"discord_3", "discord_4"}

    def test_placeholder_occupies_confirmed_slot(self):
        placeholder = make_participant("Reserved", NOW_US - HOST_OFFSET_US)
        user1, user2 = players(2)

        result = partition_participants([user2, user1, placeholder], max_players=2)

        assert result.confirmed == [placeholder, user1]
        assert result.overflow == [user2]
        assert result.confirmed_real_user_ids == {"discord_0"}
        assert result.overflow_real_user_ids == {"discord_1"}

    def test_placeholder_in_overflow_not_in_id_sets(self):
        user1, user2 = players(2)
        placeholder = make_participant("Reserved", NOW_US + 100)

        result = partition_participants([placeholder, user2, user1], max_players=2)

        assert result.overflow == [placeholder]
        assert result.confirmed_real_user_ids == {"discord_0", "discord_1"}
        assert result.overflow_real_user_ids == set()

    def test_is_selected_ignored_outside_waitlist_mode(self):
        a = make_participant("a", NOW_US + 1, discord_id="a")
        b = make_participant("b", NOW_US + 2, discord_id="b", is_selected=True)

        result = partition_participants(
            [b, a], max_players=1, signup_method=SignupMethod.ROLE_BASED
        )

        assert result.confirmed == [a]
        assert result.overflow == [b]

    def test_empty_list(self):
        result = partition_participants([], max_players=5)

        assert result.all_sorted == []
        assert result.confirmed == []
        assert result.overflow == []
        assert result.confirmed_real_user_ids == set()
        assert result.overflow_real_user_ids == set()

    def test_default_max_players_when_none(self):
        everyone = players(15)

        result = partition_participants(list(reversed(everyone)), max_players=None)

        assert result.confirmed == everyone[:DEFAULT_MAX_PLAYERS]
        assert result.overflow == everyone[DEFAULT_MAX_PLAYERS:]

    def test_max_players_zero_uses_default(self):
        (only,) = players(1)

        result = partition_participants([only], max_players=0)

        assert result.confirmed == [only]
        assert result.overflow == []

    def test_max_players_exceeds_count(self):
        everyone = players(3)

        result = partition_participants(list(reversed(everyone)), max_players=10)

        assert result.confirmed == everyone
        assert result.overflow == []

    def test_id_sets_skip_rows_without_discord_id(self):
        with_id = make_participant("u1", NOW_US + 1, discord_id="discord_1")
        no_discord_id = make_participant("u2", NOW_US + 2)
        no_discord_id.user = SimpleNamespace(discord_id=None)
        placeholder = make_participant("u3", NOW_US + 3)
        overflow_user = make_participant("u4", NOW_US + 4, discord_id="discord_4")

        result = partition_participants(
            [overflow_user, placeholder, no_discord_id, with_id], max_players=2
        )

        assert result.confirmed == [with_id, no_discord_id]
        assert result.confirmed_real_user_ids == {"discord_1"}
        assert result.overflow_real_user_ids == {"discord_4"}

    def test_returns_partitioned_participants(self):
        assert isinstance(partition_participants([], max_players=1), PartitionedParticipants)


class TestWaitlistModePartition:
    """HOST_SELECTED_WITH_WAITLIST: confirmed = first max selected rows in key order."""

    def test_selected_rows_confirmed_rest_overflow_in_key_order(self):
        a = make_participant("a", NOW_US + 1, discord_id="a", is_selected=True)
        b = make_participant("b", NOW_US + 2, discord_id="b")
        c = make_participant("c", NOW_US + 3, discord_id="c", is_selected=True)
        d = make_participant("d", NOW_US + 4, discord_id="d")

        result = partition_participants([d, c, b, a], max_players=5, signup_method=WAITLIST)

        assert result.all_sorted == [a, b, c, d]
        assert result.confirmed == [a, c]
        assert result.overflow == [b, d]

    def test_excess_selected_rows_keep_key_order_in_overflow(self):
        """A selected row past max_players sits in the waitlist where its key puts it."""
        a = make_participant("a", NOW_US + 1, is_selected=True)
        b = make_participant("b", NOW_US + 2, is_selected=True)
        c = make_participant("c", NOW_US + 3)
        d = make_participant("d", NOW_US + 4, is_selected=True)

        result = partition_participants([a, b, c, d], max_players=2, signup_method=WAITLIST)

        assert result.confirmed == [a, b]
        assert result.overflow == [c, d]

    def test_selection_not_origin_decides_confirmation(self):
        host_unselected = make_participant(
            "host", NOW_US + 1, discord_id="host", position_type=ParticipantType.HOST_ADDED
        )
        self_selected = make_participant(
            "self",
            NOW_US + 2,
            discord_id="self",
            is_selected=True,
            position_type=ParticipantType.SELF_ADDED,
        )

        result = partition_participants(
            [host_unselected, self_selected], max_players=5, signup_method=WAITLIST
        )

        assert result.confirmed_real_user_ids == {"self"}
        assert result.overflow_real_user_ids == {"host"}

    def test_no_selected_rows_puts_everyone_in_overflow(self):
        a = make_participant("a", NOW_US + 1, discord_id="a")
        b = make_participant("b", NOW_US + 2, discord_id="b")

        result = partition_participants([b, a], max_players=5, signup_method=WAITLIST)

        assert result.confirmed == []
        assert result.overflow == [a, b]

    def test_accepts_signup_method_as_string(self):
        a = make_participant("a", NOW_US + 1)
        b = make_participant("b", NOW_US + 2, is_selected=True)

        result = partition_participants([a, b], max_players=5, signup_method=WAITLIST.value)

        assert result.confirmed == [b]
        assert result.overflow == [a]


class TestTransitions:
    """cleared_waitlist / entered_waitlist compare two partitions."""

    def test_cleared_waitlist_detects_promotion(self):
        user1, user2 = players(2)

        old = partition_participants([user1, user2], max_players=1)
        new = partition_participants([user1, user2], max_players=2)

        assert new.cleared_waitlist(old) == {"discord_1"}

    def test_cleared_waitlist_after_placeholder_removed(self):
        placeholder = make_participant("Reserved", NOW_US - 1)
        user1, user2 = players(2)

        old = partition_participants([placeholder, user1, user2], max_players=2)
        new = partition_participants([user1, user2], max_players=2)

        assert old.overflow_real_user_ids == {"discord_1"}
        assert new.cleared_waitlist(old) == {"discord_1"}

    def test_cleared_waitlist_multiple_promotions(self):
        everyone = players(4)

        old = partition_participants(everyone, max_players=1)
        new = partition_participants(everyone, max_players=3)

        assert new.cleared_waitlist(old) == {"discord_1", "discord_2"}

    def test_cleared_waitlist_no_change(self):
        everyone = players(2)

        old = partition_participants(everyone, max_players=1)
        new = partition_participants(everyone, max_players=1)

        assert new.cleared_waitlist(old) == set()

    def test_selecting_a_waitlisted_row_clears_it(self):
        a = make_participant("a", NOW_US + 1, discord_id="a")
        b = make_participant("b", NOW_US + 2, discord_id="b")
        old = partition_participants([a, b], max_players=5, signup_method=WAITLIST)

        b.is_selected = True
        new = partition_participants([a, b], max_players=5, signup_method=WAITLIST)

        assert new.cleared_waitlist(old) == {"b"}
        assert new.entered_waitlist(old) == set()

    def test_entered_waitlist_detects_demotion(self):
        everyone = players(2)

        old = partition_participants(everyone, max_players=2)
        new = partition_participants(everyone, max_players=1)

        assert new.entered_waitlist(old) == {"discord_1"}

    def test_entered_waitlist_empty_when_no_demotions(self):
        everyone = players(1)

        old = partition_participants(everyone, max_players=2)
        new = partition_participants(everyone, max_players=2)

        assert new.entered_waitlist(old) == set()

    def test_role_joiner_key_bumps_last_confirmed(self):
        """A lower (higher-priority) key pushes the last confirmed row to overflow."""
        first, last = players(2)
        old = partition_participants([first, last], max_players=2)

        role_joiner = make_participant("role", NOW_US - 1, discord_id="role")
        new = partition_participants([first, last, role_joiner], max_players=2)

        assert new.confirmed == [role_joiner, first]
        assert new.entered_waitlist(old) == {"discord_1"}


def test_role_matched_participant_type_value():
    """ROLE_MATCHED must sit between HOST_ADDED and SELF_ADDED."""
    assert ParticipantType.ROLE_MATCHED == 16000
    assert ParticipantType.HOST_ADDED < ParticipantType.ROLE_MATCHED < ParticipantType.SELF_ADDED


class TestResolveRolePosition:
    """resolve_role_position returns the first matching priority-role index or None."""

    def test_highest_priority_role_returns_zero(self):
        assert resolve_role_position(["role_a", "role_b"], ["role_a", "role_c"]) == 0

    def test_second_priority_role_returns_one(self):
        assert resolve_role_position(["role_b"], ["role_a", "role_b"]) == 1

    def test_no_matching_role_returns_none(self):
        assert resolve_role_position(["role_x"], ["role_a", "role_b"]) is None

    def test_empty_priority_list_returns_none(self):
        assert resolve_role_position(["role_a"], []) is None

    def test_first_priority_match_wins(self):
        assert resolve_role_position(["role_b", "role_a"], ["role_a", "role_b"]) == 0
