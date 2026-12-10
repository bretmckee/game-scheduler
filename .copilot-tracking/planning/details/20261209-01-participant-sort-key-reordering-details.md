<!-- markdownlint-disable-file -->

# Task Details: Single sort-key participant ordering

## Research Reference

**Source Research**: .copilot-tracking/research/20261209-01-participant-sort-key-reordering-research.md

Abbreviation R(a-b) = research Lines a-b. Section map: Files R(7-31), Search R(33-39), Root cause R(53-57), Design items 1-11 R(59-78), Findings R(82-92), Examples R(94-128), Migration R(130-145), Testing R(165-173).

Phase-boundary strategy (every phase passes `uv run pytest tests/unit`, `uv run mypy shared/ services/`, and frontend gates when touched): additive schema first (nullable `sort_key`, keep `position`), writers set BOTH old and new fields, then readers switch and NOT NULL lands, then old column/sentinel removal, then frontend. TDD per phase: stub + xfail tests, implement + remove xfail. Integration/e2e tests are written after the fact (no xfail), run with `scripts/run-integration-tests.sh |& tee output-integration.txt` / `scripts/run-e2e-tests.sh |& tee output-e2e.txt`. Never run `pytest --testmon`. Never persist Discord names.

## Phase 1: Foundations (additive, no behaviour change)

### Task 1.1: Public MAX_PRIORITY_ROLES and SignupMethod role-priority property

Rename `_MAX_PRIORITY_ROLES` to public `MAX_PRIORITY_ROLES` in shared/schemas/template.py and update its users. Add exhaustive-dict `uses_role_priority` property on `SignupMethod` (same style as `display_name`; ROLE_BASED true, every other member explicitly false). Stub (NotImplementedError) + xfail tests first, then implement.

- **Files**:
  - shared/schemas/template.py - rename constant (line 28) and references
  - shared/models/signup_method.py - add `uses_role_priority`
  - tests/unit/shared/models/test_signup_method.py (create or extend) - iterate every `SignupMethod` member, assert it declares a value, assert only ROLE_BASED is true
- **Success**: new-member test fails loudly if a member is undeclared; unit tests + mypy green
- **Research References**: R(15), R(62), R(14), R(39)
- **Dependencies**: none

### Task 1.2: Ordering helper module (pure functions)

Create shared/utils/participant_ordering.py: constants `TIER_US`, `HOST_OFFSET_US`, `STEP_US`; `role_offset(index)`; `top_key`; `below_key`; `placement_keys(existing_keys_in_requested_order, markers, now_us)` (top-to-bottom placement incl. no-room nudge of following keys by a few µs, bottom cap `min(upper + 1 s, now)` else `upper + 1 µs`); `moved_rows(current_keys_in_requested_order)` (complement of longest increasing subsequence, fixed tie-break re-keying the lower row of an adjacent swap); `join_key(now_us, role_index_or_none, uses_role_priority)`. Pure, no DB access. Stubs first, xfail tests, then implement.

- **Files**:
  - shared/utils/participant_ordering.py - new module (copyright header per .github/instructions/copyright-headers.instructions.md)
  - tests/unit/shared/utils/test_participant_ordering.py - placement table, LIS cases, no-reorder writes no keys, bottom cap, join offsets, host keys negative and within BIGINT
- **Success**: placement table cases from R(169) all covered with real assertions; self-join always last; role joiner never passes a host-tier key
- **Research References**: R(61-63), R(65-70), R(86), R(96-113), R(150)
- **Dependencies**: Task 1.1 (MAX_PRIORITY_ROLES)

## Phase 2: Additive migration, model columns, backfill

### Task 2.1: Backfill module and failing integration test scaffolding

Create a shared backfill module (e.g. shared/database/participant_sort_key_backfill.py) exposing SQL constants and/or a Python function `compute_sort_keys(rows, signup_method_uses_roles)`: per game ordered by old `(position_type, position, joined_at, id)`, key = `max(joined_us - offset(type, role index from position), prev + 1)`; `is_selected` backfill = first `max_players` HOST_ADDED rows in old order for HOST_SELECTED_WITH_WAITLIST games only. Pure Python function gets unit TDD (stub, xfail, implement); integration test executes it against hand-inserted rows (convention in tests/integration/test_template_signup_method_backfill_migration.py).

- **Files**:
  - shared/database/participant_sort_key_backfill.py - new (confirm the right shared package by inspecting siblings)
  - tests/unit/shared/database/test_participant_sort_key_backfill.py - dragged SELF_SIGNUP game, position-ordered HOST_ADDED, role offsets only when game signup_method ROLE_BASED, strictly increasing keys, selected flags
  - tests/integration/test_participant_sort_key_migration.py - written after Task 2.2 lands (no xfail); seeded old-format rows covering: dragged SELF_SIGNUP game, position-ordered HOST_ADDED rows, role offsets only for ROLE_BASED games, `is_selected` = first `max_players` HOST_ADDED rows in waitlist-mode games only, `unique_game_sort_key` is DEFERRABLE (a swap of two keys inside one transaction commits; a duplicate at commit fails)
- **Success**: order preserved in all seeded scenarios; keys strictly increasing per game; `is_selected` matches the old partition
- **Research References**: R(76), R(139-145), R(31), R(169-170)
- **Dependencies**: Phase 1

### Task 2.2: Alembic migration 1 and model columns

New revision (down_revision `310018d6a131`; re-check `uv run alembic heads`): add `sort_key` BIGINT NULLABLE, `is_selected` BOOLEAN NOT NULL server_default false; run backfill (Python loop per game); add `unique_game_sort_key` UNIQUE(game_session_id, sort_key) DEFERRABLE INITIALLY IMMEDIATE. `position`/`position_type` untouched. Model: `sort_key: Mapped[int | None]`, `is_selected: Mapped[bool]` (default False); relationship stays unordered here. Alembic style per R(30). Update model docstring comments minimally (full stale-text cleanup in Phase 6).

- **Files**:
  - alembic/versions/NEWREV_add_participant_sort_key.py - new
  - shared/models/participant.py - add columns and constraint to `__table_args__`
- **Success**: `uv run alembic upgrade head` / downgrade works; integration migration test green; unit + mypy green; unit fixtures constructing `GameParticipant` still work (nullable)
- **Research References**: R(9), R(61), R(76), R(132-145)
- **Dependencies**: Task 2.1

## Phase 3: Button joins write sort_key (API and bot)

### Task 3.1: Shared join function with savepoint retry (stub + xfail tests)

Create shared/services/join_game.py (shared with bot and API): `join_participant(db, game, user, now source = SQL clock_timestamp())` that (1) snapshots `partition_participants`, (2) computes key = `now - offset`, offset only if `game.signup_method.uses_role_priority` and role index found (template may be None), (3) inserts inside `db.begin_nested()`, on `IntegrityError` mentioning `unique_game_sort_key` retries at key + 1 µs (bounded attempts), re-raise others (including `unique_game_participant`), (4) refreshes participants, (5) calls `waitlist_transitions.detect_and_notify_transitions`. Continue to also set legacy `position_type`/`position` using existing `resolve_role_position` so unmigrated readers keep working.

- **Files**:
  - shared/services/join_game.py - new
  - tests/unit/shared/services/test_join_game.py - xfail-first: key offsets, self-join last, collision retry at +1 µs lands below bookmark, non-sort-key IntegrityError re-raised, transition detection called with pre-insert snapshot, template None -> offset 0, non-ROLE_BASED game ignores template roles
- **Success**: tests pass after implementation with xfail removed
- **Research References**: R(63), R(73), R(85), R(87), R(89-90), R(115-128)
- **Dependencies**: Phase 1, Phase 2

### Task 3.2: Wire API join_game and bot join handler

API `GameService.join_game` (games.py:2343-2455) and routes `_resolve_join_position` (routes/games.py:165-176) / `_resolve_role_position_for_user` (384-405) delegate to the shared function; keep idempotent existing-row return and HOST_SELECTED block. Bot services/bot/handlers/join_game.py:85-100,189-211: delegate to shared function; bare IntegrityError path distinguishes constraint names (only `unique_game_participant` means duplicate join). Update existing unit tests for these callers in the same task.

- **Files**:
  - services/api/services/games.py, services/api/routes/games.py, services/bot/handlers/join_game.py - delegate
  - tests/unit/services/api/services/test_games_service.py, tests/unit/services/api/routes/test_games_helpers.py, bot join handler unit tests, tests/unit/shared/services/test_waitlist_transitions.py (as affected) - update
  - tests/integration/test_game_signup_methods.py, test_button_handler.py - role joiner bumps last confirmed with queued demotion DM (API and bot paths); same-µs collision retry on real Postgres; add after implementation
- **Success**: sort_key populated on every button join; demotion DM sent on role-based bump; unit/mypy/integration green
- **Research References**: R(22-24), R(73), R(85), R(87), R(170)
- **Dependencies**: Task 3.1

## Phase 4: Editor, create, and clone write sort_key; ordered request schema

### Task 4.1: Game-row lock helper and request schema (stub + xfail)

Add `lock_game_row(db, game_id)` using `SELECT ... FOR UPDATE` (services layer, flush only per fastapi-transaction-patterns). Change update request `participants` (shared/schemas/game.py:167-170) to ordered items `{participant_id}` or `{mention}`, two lists (`confirmed`, `waitlist`) for HOST_SELECTED_WITH_WAITLIST; invalid/mixed items are validation errors. Keep legacy dict acceptance out: schema cutover is a single release with Phase 7 frontend.

- **Files**:
  - shared/schemas/game.py - new item/list models
  - services/api/services/games.py - lock helper
  - tests/unit/shared/schemas/test_game_schema.py - valid/invalid item shapes
- **Success**: schema validation unit tests pass; mypy green
- **Research References**: R(64), R(92), R(27), R(38)
- **Dependencies**: Phase 3

### Task 4.2: Rewrite editor save and pre-fill placement

Rewrite `_separate_existing_and_new_participants`, `_update_participant_positions`, `_update_prefilled_participants`, `_add_new_mentions` (games.py:1480-1740) to: lock game row; compute moved rows via `moved_rows`; assign placement keys via `placement_keys` (typed-in rows HOST_ADDED, adoption of seated user = moved row); set `is_selected` from `confirmed`/`waitlist` lists (waitlist mode only); never change `position_type` on drag (remove waitlist promotion at 1551-1561 and ROLE_MATCHED demotion at 1565-1575); unknown ids ignored; rows absent from payload keep keys; removals unchanged. Also write legacy `position` for old readers until Phase 6. `_create_participant_records` (300-336): chain keys from empty list (first at `now - host_offset`). Update `_capture_old_state` (1905-1930) to copy `sort_key`, `is_selected`.

- **Files**:
  - services/api/services/games.py - rewrite as above
  - tests/unit/services/api/services/test_games_edit_participants.py, test_games_promotion.py, test_participant_creation_order.py, test_games_service.py, tests/unit/api/services/test_games.py - update; new xfail-first cases: WYSIWYG property test, no-reorder writes no keys, typed-in name at bottom stays bottom, drag within waitlist never changes confirmed set, deselect leaves type, bottom-drop cap
  - tests/integration/test_games_crud.py, test_games_mention_round_trip.py - migrate existing payloads to ordered items; add: round-trip order; `FOR UPDATE` serialising two saves; mid-edit joiner lands at bottom
  - Existing integration/e2e callers of the old `{mention|participant_id, position}` payload, migrated in this task: tests/e2e/test_join_notification.py (548, 669), tests/e2e/test_waitlist_promotion.py (339), tests/e2e/test_clone_game_e2e.py (149, plain mention list); re-run `grep -rn '"participants"' tests/integration tests/e2e` to catch any others
- **Success**: sorted order equals submitted order then untouched rows; no type changes on drag; unit/mypy/integration/e2e green (`scripts/run-e2e-tests.sh |& tee output-e2e.txt`)
- **Research References**: R(17-20), R(21), R(64-72), R(74), R(86), R(88), R(90), R(169-170)
- **Dependencies**: Task 4.1

### Task 4.3: Recurrence clone and create-from-clone carry sort_key

shared/services/game_schedules.py:245-260 copies `sort_key` as-is and `is_selected` for `partitioned.confirmed` rows only (preserve existing behaviour); clone via `create_game` inherits Task 4.2. Update tests/unit/shared/services/test_game_schedules.py, tests/unit/services/test_clone_game.py, test_system_clone_for_recurrence.py; integration test_clone_game_endpoint.py (recurring copy preserves order).

- **Files**: shared/services/game_schedules.py plus tests above
- **Success**: copied keys unique per new game and order preserved
- **Research References**: R(26), R(75), R(21)
- **Dependencies**: Task 4.2

## Phase 5: Readers switch to sort_key; NOT NULL migration

### Task 5.1: Sorting and partition by key and selection (stub + xfail)

Because readers now sort by `sort_key`, every test that builds participant rows without one breaks in this task, so ALL fixtures (unit factories, integration `GameParticipant(...)` construction, e2e raw `INSERT INTO game_participants`) gain a `sort_key` (and `is_selected` where waitlist mode matters) here, not in 5.2. `sort_participants` becomes `sorted(key=sort_key)`; `partition_participants` for waitlist mode: confirmed = first `max_players` rows with `is_selected` in key order, waitlist = remainder in key order; other modes slice sorted list. `resolve_role_position` returns role index or None (callers from Phase 3 updated). `GameParticipant` relationship gets `order_by="GameParticipant.sort_key"`. `_capture_old_state` uses new fields (done in 4.2, verify). Remove the temporary legacy write in `_apply_payload_row_fields` (services/api/services/games.py) that re-types a SELF_ADDED row listed in `confirmed` to HOST_ADDED in waitlist mode (kept in Phase 4 only because readers still partitioned by type), and update the unit test `test_select_from_waitlist_sets_flag` and integration `test_update_prefilled_upserts_self_added_participant` that assert it. Update all five bot handlers.py callers (379, 699, 741, 1405, 1457), waitlist_transitions.py, leave_game.py, routes/games.py:726/1333 only where they depend on ordering semantics.

- **Files**:
  - shared/utils/participant_sorting.py, shared/models/game.py, shared/models/participant.py
  - tests/unit/shared/utils/test_participant_sorting.py (39 tests: rewrite to key/selection semantics), tests/unit/shared/services/test_leave_game_shared.py, test_waitlist_transitions.py, bot test_handlers_*.py, routes tests test_games_participant_seats.py, test_games_participant_count.py; all unit fixtures/factories building `GameParticipant`
  - Integration fixtures building participants: test_leave_game.py, test_leave_game_promotion.py, test_participant_seats_endpoint.py, test_games_list_seating.py, test_game_change_notification.py, test_participant_drop_event.py, test_player_removed_queue.py, test_notification_schedule.py, test_scheduler_loop.py, test_guild_queries_integration.py, services/api/services/test_game_image_integration.py, test_button_handler.py, test_clone_game_endpoint.py, test_games_crud.py, test_game_signup_methods.py, test_games_mention_round_trip.py (re-run `grep -rln 'GameParticipant(\|INSERT INTO game_participants' tests` to confirm)
  - E2E raw inserts: tests/e2e/test_join_notification.py (423), tests/e2e/test_waitlist_promotion.py (320)
- **Success**: waitlist partition matches editor order; dropout DM still keyed on HOST_ADDED origin; unit/mypy/integration/e2e green
- **Research References**: R(11-12), R(20), R(23-25), R(36), R(72), R(84), R(88-89)
- **Dependencies**: Phase 4

### Task 5.2: Migration 2 - NOT NULL sort_key and model tightening

Second revision: SET NOT NULL on `sort_key` (defensively fill any remaining NULL via the shared backfill first); model becomes `Mapped[int]` (fixtures already supply `sort_key` from Task 5.1; fix any mypy fallout here). Run the full integration and e2e suites (R(170-171)); add e2e tests: role-based higher-priority joiner via real bot bumps last confirmed with DM; host reorder via API then embed order.

- **Files**:
  - alembic/versions/NEWREV_participant_sort_key_not_null.py - new
  - shared/models/participant.py; tests/e2e/test_role_based_signup.py, test_waitlist_promotion.py (new e2e cases)
- **Success**: upgrade/downgrade clean; unit/mypy/integration/e2e green
- **Research References**: R(76), R(139-141), R(171)
- **Dependencies**: Task 5.1

## Phase 6: Remove position and sentinel; stale text and responses

### Task 6.1: Drop position column, sentinel, and every reader/writer

Third revision (or extend migration order) drops `position`; remove `UNPOSITIONED_SENTINEL`, legacy `position` writes (Phases 3-4), `ParticipantResponse.position` (shared/schemas/participant.py:49-52, routes/games.py:1092-1093,1224-1225,1262-1266). Keep `position_type` and `ParticipantSeatResponse.position`. Update every test referencing `position`. Remove stale text: handlers.py:507 docstring, participant.py comments, participant_sorting.py docstrings, schema descriptions. Verify `grep -rn "UNPOSITIONED_SENTINEL\|\.position\b" services shared` shows only Discord role/seat position uses and nothing orders by `position_type`, `position`, `joined_at`.

- **Files**: shared/models/participant.py, shared/utils/participant_sorting.py, shared/utils/**init**.py, shared/schemas/participant.py, shared/schemas/game.py, services/api/routes/games.py, services/api/services/games.py, services/bot/events/handlers.py, new alembic revision, affected tests (R(169-171))
  - Integration/e2e tests that write the `position` column or assert `position` in responses: every file from the Task 5.1 integration list, tests/e2e/test_join_notification.py and test_waitlist_promotion.py (drop `position` from raw inserts), tests/e2e/test_role_based_signup.py (rewrite `test_role_based_join_stores_correct_position` to assert `position_type` plus order/`sort_key` offset instead of `position`); confirm with `grep -rn 'position' tests/integration tests/e2e`, leaving Discord role/seat/embed-column `position` uses alone
- **Success**: grep criterion above; unit/mypy/integration/e2e green
- **Research References**: R(9-11), R(23), R(27-28), R(91-92), R(142)
- **Dependencies**: Phase 5

## Phase 7: Frontend

### Task 7.1: Payload and display (test.failing first)

EditGame.tsx:50-105: remove `isReplacedParticipant`/disturbed-prefix logic; send ordered items (`participant_id` or `mention`), two lists in waitlist mode. GameForm.tsx:281-338: display API order unsorted (remove 323-330 sort), keep `isReadOnly` on origin type, update comment. EditableParticipantList.tsx: remove `isExplicitlyPositioned`. types/index.ts:140-141: drop `Participant.position`, keep `ParticipantType` enum. Update fixtures in GameForm.test.tsx, GameForm.mentions.test.tsx, ParticipantList.test.tsx, EditGame.test.tsx, EditGame.archiveBranches.test.tsx, CloneGame.test.tsx, GameDetails*.test.tsx, BrowseGames.test.tsx, GameCard*.test.tsx; add tests: payload ordered items only, two lists in waitlist mode, form shows API order unsorted.

- **Files**: frontend/src/pages/EditGame.tsx, frontend/src/components/GameForm.tsx, EditableParticipantList.tsx, ParticipantList.tsx (label unaffected), frontend/src/types/index.ts, tests above
- **Success**: `cd frontend && npm run build` and `npm run test` green
- **Research References**: R(29), R(77), R(173)
- **Dependencies**: Phase 4 request schema; Phase 6 response shape

### Task 7.2: Record follow-up

Add a short note (in the changes file at implementation time) of the out-of-scope cutoff divider and Save confirmation dialog. No code.

- **Research References**: R(78)
- **Dependencies**: Task 7.1

## Dependencies

- Postgres `clock_timestamp()`, deferrable unique constraints, SQLAlchemy `begin_nested`/`with_for_update`, Alembic head `310018d6a131`, existing `waitlist_transitions`

## Success Criteria

- Sorted order equals submitted order then untouched rows; mid-edit joiners last; role joiners bump via plain sorting with DMs; waitlist drags never change confirmed set; no code orders by `position_type`, `position`, or `joined_at`; every `SignupMethod` declares role-offset behaviour; migration preserves order (R(180))
