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
- shared/utils/participant_sort_key_backfill.py - One-off backfill shared by migration and tests: `compute_sort_keys(participants, signup_method, max_players)` walks one game in legacy `(position_type, position, joined_at, id)` order with key = `max(joined_us - tier_offset, prev + 1)` and sets `is_selected` on the first `max_players` HOST_ADDED rows of waitlist-mode games; `backfill_participant_sort_keys(connection)` reads all rows, groups per game, and issues one executemany UPDATE.
  - Placed in shared/utils/ (not shared/database/ as the plan suggested) to match the sibling template_signup_method_backfill.py and rewards_migration.py modules.
  - A ROLE_MATCHED row whose stored index is outside `0..MAX_PRIORITY_ROLES-1` gets no role offset instead of raising.
- tests/unit/shared/utils/test_participant_sort_key_backfill.py - 17 tests: dragged SELF_SIGNUP order, position-ordered HOST_ADDED host-tier keys, role offsets only for ROLE_BASED, role-index-before-join-time order, out-of-range role index, id tie-break with strictly increasing keys, waitlist selection (incl. default max_players), no selection for other methods, per-game grouping and UPDATE params via a mocked connection.
- alembic/versions/e9c49444a069_add_participant_sort_key.py - Migration 1 (down_revision 310018d6a131): adds nullable `sort_key` BIGINT and `is_selected` BOOLEAN NOT NULL DEFAULT false, runs the backfill, then adds `unique_game_sort_key` UNIQUE(game_session_id, sort_key) DEFERRABLE INITIALLY IMMEDIATE. Downgrade drops all three; verified downgrade -1 / upgrade head round trip.
- tests/integration/test_participant_sort_key_migration.py - 8 tests against real Postgres on seeded legacy rows: dragged SELF_SIGNUP order equals legacy SQL order, position-ordered HOST_ADDED keys, role offsets only for ROLE_BASED, waitlist `is_selected` only in waitlist-mode games, constraint is deferrable/initially immediate, deferred swap commits, deferred duplicate fails at commit.

### Modified

- shared/schemas/template.py - Renamed `_MAX_PRIORITY_ROLES` to public `MAX_PRIORITY_ROLES` so ordering code can share it.
- shared/models/signup_method.py - Added exhaustive-dict `uses_role_priority` property (True only for ROLE_BASED).
- tests/unit/shared/models/test_signup_method.py - Added per-member declaration test and only-ROLE_BASED test for `uses_role_priority`.
- shared/models/participant.py - Added nullable `sort_key` (BigInteger), `is_selected` (default False, server default false), and the deferrable `unique_game_sort_key` constraint to `__table_args__`; relationship ordering unchanged in this phase.

### Removed
