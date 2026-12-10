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


"""Keys are epoch microseconds; ``NOW`` is a fixed realistic clock value (~2027)."""

import itertools

import pytest

from shared.schemas.template import MAX_PRIORITY_ROLES
from shared.utils.participant_ordering import (
    HOST_OFFSET_US,
    STEP_US,
    TIER_US,
    below_key,
    join_key,
    moved_rows,
    placement_keys,
    role_offset,
    top_key,
)

NOW = 1_800_000_000_000_000
BIGINT_MIN = -(2**63)
BIGINT_MAX = 2**63 - 1
HOST_TOP = NOW - HOST_OFFSET_US


def _strictly_increasing(keys: list[int]) -> bool:
    return all(a < b for a, b in itertools.pairwise(keys))


def test_host_tier_key_is_negative_and_within_bigint() -> None:
    key = top_key(None, NOW)
    assert key == NOW - HOST_OFFSET_US
    assert BIGINT_MIN < key < 0


def test_highest_role_tier_stays_far_above_host_tier() -> None:
    """Every role tier is many tiers away from the host tier, so they never overlap."""
    assert role_offset(0) * 100 < HOST_OFFSET_US


@pytest.mark.parametrize(
    ("index", "expected"),
    [
        (0, MAX_PRIORITY_ROLES * TIER_US),
        (1, (MAX_PRIORITY_ROLES - 1) * TIER_US),
        (MAX_PRIORITY_ROLES - 1, TIER_US),
    ],
)
def test_role_offset_ranks_lower_index_higher(index: int, expected: int) -> None:
    assert role_offset(index) == expected


@pytest.mark.parametrize("index", [-1, MAX_PRIORITY_ROLES])
def test_role_offset_rejects_out_of_range_index(index: int) -> None:
    with pytest.raises(ValueError, match="role index"):
        role_offset(index)


def test_top_key_above_non_host_first_row_uses_host_tier() -> None:
    first = NOW - 10 * STEP_US
    assert top_key(first, NOW) == HOST_TOP


def test_top_key_above_host_tier_first_row_goes_one_step_higher() -> None:
    first = HOST_TOP - 5 * STEP_US
    assert top_key(first, NOW) == first - STEP_US


def test_top_key_on_empty_list_uses_host_tier() -> None:
    assert top_key(None, NOW) == HOST_TOP


def test_below_key_wide_gap_caps_at_one_step() -> None:
    assert below_key(1_000, 1_000 + 10 * STEP_US, NOW) == 1_000 + STEP_US


def test_below_key_narrow_gap_takes_midpoint() -> None:
    assert below_key(1_000, 1_010, NOW) == 1_005


def test_below_key_no_room_returns_upper_plus_one() -> None:
    assert below_key(1_000, 1_001, NOW) == 1_001


def test_below_key_bottom_far_from_now_adds_one_step() -> None:
    upper = NOW - 10 * STEP_US
    assert below_key(upper, None, NOW) == upper + STEP_US


def test_below_key_bottom_near_now_is_capped_at_now() -> None:
    """A bottom bookmark must not sit in the future, or a later joiner would sort above it."""
    upper = NOW - 100
    assert below_key(upper, None, NOW) == NOW


@pytest.mark.parametrize("upper", [NOW, NOW + 50])
def test_below_key_bottom_at_or_past_now_adds_one_microsecond(upper: int) -> None:
    assert below_key(upper, None, NOW) == upper + 1


def test_moved_rows_no_reorder_moves_nothing() -> None:
    assert moved_rows([10, 20, 30, 40]) == set()


def test_moved_rows_empty_list() -> None:
    assert moved_rows([]) == set()


def test_moved_rows_row_dragged_to_top() -> None:
    assert moved_rows([40, 10, 20, 30]) == {0}


def test_moved_rows_row_dragged_to_bottom() -> None:
    assert moved_rows([20, 30, 40, 10]) == {3}


def test_moved_rows_adjacent_swap_rekeys_lower_row() -> None:
    assert moved_rows([20, 10]) == {1}
    assert moved_rows([10, 30, 20, 40]) == {2}


def test_moved_rows_multiple_moves() -> None:
    # 50 dragged to top, 20 dragged to bottom; 10, 30, 40 stay in order.
    assert moved_rows([50, 10, 30, 40, 20]) == {0, 4}


def test_moved_rows_reversed_list_keeps_only_first() -> None:
    assert moved_rows([40, 30, 20, 10]) == {1, 2, 3}


def test_placement_no_rows_to_place_returns_keys_unchanged() -> None:
    keys = [10, 20, 30]
    assert placement_keys(keys, set(), NOW) == keys


def test_placement_empty_list() -> None:
    assert placement_keys([], set(), NOW) == []


def test_placement_all_new_rows_chain_down_from_host_top() -> None:
    """Game creation pre-fill: first row at host top, the rest one step apart."""
    assert placement_keys([None, None, None], set(), NOW) == [
        HOST_TOP,
        HOST_TOP + STEP_US,
        HOST_TOP + 2 * STEP_US,
    ]


def test_placement_row_moved_to_top_takes_host_tier() -> None:
    a, b, c = NOW - 300, NOW - 200, NOW - 100
    assert placement_keys([c, a, b], {0}, NOW) == [HOST_TOP, a, b]


def test_placement_row_moved_to_top_above_host_tier_row() -> None:
    host = HOST_TOP - 7 * STEP_US
    self_join = NOW - 100
    assert placement_keys([self_join, host], {0}, NOW) == [host - STEP_US, host]


def test_placement_row_moved_to_middle_splits_gap() -> None:
    keys = [1_000, 9_000, 1_010]
    assert placement_keys(keys, {1}, NOW) == [1_000, 1_005, 1_010]


def test_placement_consecutive_placed_rows_share_gap_to_next_fixed_row() -> None:
    assert placement_keys([1_000, None, None, 1_100], set(), NOW) == [
        1_000,
        1_050,
        1_075,
        1_100,
    ]


def test_placement_no_room_nudges_following_keys_by_microseconds() -> None:
    keys = [1_000, None, 1_001, 1_002, 5_000]
    assert placement_keys(keys, set(), NOW) == [1_000, 1_001, 1_002, 1_003, 5_000]


def test_placement_row_moved_to_bottom_near_now_is_capped_at_now() -> None:
    """A bookmark dragged to the bottom stays above anyone who joins afterwards."""
    a, b = NOW - 500, NOW - 100
    result = placement_keys([b, a], {1}, NOW)
    assert result == [b, NOW]
    assert join_key(NOW + 1, None, uses_role_priority=False) > result[-1]


def test_placement_typed_in_row_at_bottom_stays_at_bottom() -> None:
    a, b = NOW - 50 * STEP_US, NOW - 40 * STEP_US
    result = placement_keys([a, b, None], set(), NOW)
    assert result == [a, b, b + STEP_US]


def test_placement_result_preserves_requested_order() -> None:
    """WYSIWYG: sorting by the returned keys reproduces the requested order."""
    current = [70, 10, None, 40, 20, 30, None, 60, 50]
    to_place = moved_rows([k for k in current if k is not None])
    existing_positions = [i for i, k in enumerate(current) if k is not None]
    to_place_positions = {existing_positions[i] for i in to_place}

    result = placement_keys(current, to_place_positions, NOW)

    assert _strictly_increasing(result)
    assert len(result) == len(current)


def test_placement_unplaced_rows_keep_keys_when_room_exists() -> None:
    keys = [100, 5_000, 200_000, 300_000]
    result = placement_keys(keys, {1}, NOW)
    assert result[0] == 100
    assert result[2:] == [200_000, 300_000]


def test_self_join_key_is_now() -> None:
    assert join_key(NOW, None, uses_role_priority=False) == NOW


def test_self_join_always_lands_last() -> None:
    existing = [HOST_TOP, NOW - role_offset(0), NOW - 1]
    assert join_key(NOW, None, uses_role_priority=True) > max(existing)


def test_role_join_key_applies_role_offset() -> None:
    assert join_key(NOW, 2, uses_role_priority=True) == NOW - role_offset(2)


def test_role_index_ignored_when_signup_method_has_no_role_priority() -> None:
    assert join_key(NOW, 0, uses_role_priority=False) == NOW


def test_role_joiner_sorts_above_earlier_self_signups() -> None:
    earlier_self_join = join_key(NOW - 30 * 24 * 3600 * 1_000_000, None, uses_role_priority=True)
    role_join = join_key(NOW, MAX_PRIORITY_ROLES - 1, uses_role_priority=True)
    assert role_join < earlier_self_join


def test_higher_priority_role_sorts_above_lower_priority_role() -> None:
    low = join_key(NOW - STEP_US, 3, uses_role_priority=True)
    high = join_key(NOW, 1, uses_role_priority=True)
    assert high < low


def test_role_joiner_never_passes_host_tier_row() -> None:
    """A top-priority joiner decades later still sorts below a host-tier placement."""
    host_row = top_key(None, NOW)
    much_later = NOW + 50 * TIER_US
    assert join_key(much_later, 0, uses_role_priority=True) > host_row
