<!-- markdownlint-disable-file -->

# Release Changes: Single sort-key participant ordering

**Related Plan**: 20261209-01-participant-sort-key-reordering.plan.md
**Implementation Date**: 2026-12-10

## Summary

Replace the coupled `(position_type, position, joined_at)` participant ordering with one tier-encoded BIGINT `sort_key` plus an `is_selected` flag for waitlist mode.

## Changes

### Added

- shared/utils/participant_ordering.py - Pure key arithmetic (TIER_US, HOST_OFFSET_US, STEP_US, role_offset, top_key, below_key, moved_rows, placement_keys, join_key) for the tier-encoded sort key; no DB or clock access.
  - Interface detail beyond the plan: `placement_keys(keys, to_place, now_us)` takes existing keys in requested order with `None` for new typed-in rows plus a set of moved-row indices (the plan's "markers"), and returns the full final key list so callers diff it for writes; `role_offset` raises ValueError outside `0..MAX_PRIORITY_ROLES-1`.
  - `moved_rows` keeps the lexicographically smallest longest increasing subsequence (O(n^2), games have ~100 rows), which re-keys the lower row of an adjacent swap.
- tests/unit/shared/utils/test_participant_ordering.py - 43 tests covering the placement table (top above host/non-host row, middle, bottom, no-room nudge, bottom cap at now, typed-in bottom row), LIS cases, no-reorder writes nothing, join offsets, and host keys negative within BIGINT.

### Modified

- shared/schemas/template.py - Renamed `_MAX_PRIORITY_ROLES` to public `MAX_PRIORITY_ROLES` so ordering code can share it.
- shared/models/signup_method.py - Added exhaustive-dict `uses_role_priority` property (True only for ROLE_BASED).
- tests/unit/shared/models/test_signup_method.py - Added per-member declaration test and only-ROLE_BASED test for `uses_role_priority`.

### Removed
