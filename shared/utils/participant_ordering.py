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


"""Pure key arithmetic for the single sort-key participant ordering.

Participants are ordered by one integer ``sort_key`` (epoch microseconds,
ascending = higher in the list). The key encodes the tier: a key is "now" minus
an offset, and offsets are whole multiples of a year, so tiers never overlap
within a game:

- self-signup joiners: offset 0 (always below every earlier row)
- priority-role joiners: ``(MAX_PRIORITY_ROLES - index) * TIER_US``
- host placements at the top: ``HOST_OFFSET_US`` (about 1000 years, so the key
  is negative but far inside BIGINT range)

The functions here take "now" as an argument and never read a clock, because
both the API and the bot write keys and must share the database clock.
"""

from collections.abc import Sequence
from collections.abc import Set as AbstractSet

from shared.schemas.template import MAX_PRIORITY_ROLES

TIER_US = 365 * 24 * 3600 * 1_000_000
HOST_OFFSET_US = 1000 * TIER_US
STEP_US = 1_000_000


def role_offset(index: int) -> int:
    """Return the key offset for a priority role (index 0 is the highest priority).

    Raises:
        ValueError: index is outside ``0 <= index < MAX_PRIORITY_ROLES``.
    """
    if not 0 <= index < MAX_PRIORITY_ROLES:
        msg = f"role index {index} outside 0..{MAX_PRIORITY_ROLES - 1}"
        raise ValueError(msg)
    return (MAX_PRIORITY_ROLES - index) * TIER_US


def top_key(first_key: int | None, now_us: int) -> int:
    """Return the key for a row placed at position #1.

    The result is in the host tier and above ``first_key`` (the key of the row
    that will sit directly below it, or None for an empty list).
    """
    host_top = now_us - HOST_OFFSET_US
    if first_key is None:
        return host_top
    return min(first_key - STEP_US, host_top)


def below_key(upper: int, next_key: int | None, now_us: int) -> int:
    """Return the key for a row placed directly below the row keyed ``upper``.

    With a following row, the key lands at most ``STEP_US`` below ``upper`` and
    no further than half way to ``next_key``. When there is no room the result
    is ``upper + 1``, which may equal or pass ``next_key``; the caller must then
    shift the following keys (see ``placement_keys``).

    With no following row the key is capped at ``now_us`` so that anyone who
    joins afterwards sorts below it; if ``upper`` is already at or past
    ``now_us`` the result is ``upper + 1``.
    """
    if next_key is None:
        capped = min(upper + STEP_US, now_us)
        return capped if capped > upper else upper + 1
    return upper + max(1, min((next_key - upper) // 2, STEP_US))


def moved_rows(current_keys: Sequence[int]) -> set[int]:
    """Return the indices of rows that are out of order and need new keys.

    ``current_keys`` are the rows' existing keys listed in the requested order.
    The rows kept are a longest strictly increasing subsequence; everything
    else is "moved". Among equally long subsequences the lexicographically
    smallest set of indices is kept, so for an adjacent swap the lower row is
    the one re-keyed (and a swap never promotes the upper row to the top tier).
    """
    count = len(current_keys)
    # run_from[i] = length of the longest increasing run that starts at row i.
    # Computing it backwards lets the greedy pass below pick, at every step, the
    # earliest row that can still complete a longest run.
    run_from = [1] * count
    for i in range(count - 2, -1, -1):
        for j in range(i + 1, count):
            if current_keys[j] > current_keys[i] and run_from[j] + 1 > run_from[i]:
                run_from[i] = run_from[j] + 1

    kept: set[int] = set()
    remaining = max(run_from, default=0)
    last_key: int | None = None
    for i in range(count):
        if remaining == 0:
            break
        if run_from[i] == remaining and (last_key is None or current_keys[i] > last_key):
            kept.add(i)
            last_key = current_keys[i]
            remaining -= 1
    return set(range(count)) - kept


def placement_keys(
    keys: Sequence[int | None],
    to_place: AbstractSet[int],
    now_us: int,
) -> list[int]:
    """Return final, strictly increasing keys for rows in the requested order.

    Args:
        keys: Existing key per row in requested order; None marks a new row,
            which is always placed.
        to_place: Indices of existing rows that need a new placement key.
        now_us: Database clock in epoch microseconds.

    Returns:
        One key per row. Rows not placed keep their key unless a placement left
        no room above them, in which case they are shifted down by the few
        microseconds needed to stay strictly below the previous row.
    """
    result: list[int] = []
    for i, key in enumerate(keys):
        if key is None or i in to_place:
            next_key = _next_unplaced_key(keys, to_place, i + 1)
            if not result:
                result.append(top_key(next_key, now_us))
            else:
                result.append(below_key(result[-1], next_key, now_us))
        elif result and key <= result[-1]:
            result.append(result[-1] + 1)
        else:
            result.append(key)
    return result


def _next_unplaced_key(
    keys: Sequence[int | None], to_place: AbstractSet[int], start: int
) -> int | None:
    for i in range(start, len(keys)):
        key = keys[i]
        if key is not None and i not in to_place:
            return key
    return None


def join_key(now_us: int, role_index: int | None, uses_role_priority: bool) -> int:
    """Return the key for a button join at ``now_us``.

    The role offset applies only when the game's signup method uses role
    priority and the joiner holds a priority role; otherwise the joiner lands
    after every existing row.
    """
    if uses_role_priority and role_index is not None:
        return now_us - role_offset(role_index)
    return now_us
