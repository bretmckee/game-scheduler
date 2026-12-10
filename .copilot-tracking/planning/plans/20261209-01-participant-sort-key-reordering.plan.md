---
applyTo: '.copilot-tracking/planning/changes/20261209-01-participant-sort-key-reordering-changes.md'
---

<!-- markdownlint-disable-file -->

# Task Checklist: Single sort-key participant ordering

## Overview

Replace the coupled `(position_type, position, joined_at)` participant ordering with one tier-encoded BIGINT `sort_key` (plus an `is_selected` flag for waitlist mode) so host drag-reordering, role priority, and bumping all fall out of plain sorting.

## Objectives

- Host can drag anyone to the true bottom as a bookmark; later joiners land below it
- Role priority and bumping come from key sorting; role-based bumps send waitlist DMs
- Waitlist selection decoupled from participant origin; drags never change the confirmed set
- Migration preserves existing order; `position` and `UNPOSITIONED_SENTINEL` removed

## Research Summary

### Project Files

- shared/utils/participant_sorting.py - current sort/partition logic
- services/api/services/games.py - create/edit/join writers
- services/bot/handlers/join_game.py - bot join writer
- frontend/src/pages/EditGame.tsx, frontend/src/components/GameForm.tsx - payload and display

### External References

- .copilot-tracking/research/20261209-01-participant-sort-key-reordering-research.md - verified design, findings, testing strategy (design items R59-78, findings R82-92)

### Standards References

- .github/instructions/test-driven-development.instructions.md - TDD phase structure
- .github/instructions/python.instructions.md, unit-tests.instructions.md, integration-tests.instructions.md
- .github/instructions/fastapi-transaction-patterns.instructions.md - services flush, routes commit

## Implementation Checklist

### [x] Phase 1: Foundations (additive, no behaviour change)

- [x] Task 1.1: Public MAX_PRIORITY_ROLES and SignupMethod.uses_role_priority (stub, xfail tests, implement)
  - Details: .copilot-tracking/planning/details/20261209-01-participant-sort-key-reordering-details.md (Lines 15-26)

- [x] Task 1.2: Pure ordering helper module shared/utils/participant_ordering.py (stub, xfail tests, implement)
  - Details: .copilot-tracking/planning/details/20261209-01-participant-sort-key-reordering-details.md (Lines 27-37)

### [x] Phase 2: Additive migration, model columns, backfill

- [x] Task 2.1: Backfill module with unit tests and integration test
  - Details: .copilot-tracking/planning/details/20261209-01-participant-sort-key-reordering-details.md (Lines 40-51)

- [x] Task 2.2: Alembic migration 1 (nullable sort_key, is_selected, unique constraint) and model columns
  - Details: .copilot-tracking/planning/details/20261209-01-participant-sort-key-reordering-details.md (Lines 52-62)

### [x] Phase 3: Button joins write sort_key (API and bot)

- [x] Task 3.1: Shared join function with savepoint retry and transition detection (stub, xfail, implement)
  - Details: .copilot-tracking/planning/details/20261209-01-participant-sort-key-reordering-details.md (Lines 65-75)

- [x] Task 3.2: Wire API join_game and bot join handler; update callers and tests
  - Details: .copilot-tracking/planning/details/20261209-01-participant-sort-key-reordering-details.md (Lines 76-87)

### [ ] Phase 4: Editor, create, and clone write sort_key; ordered request schema

- [ ] Task 4.1: Game-row lock helper and ordered-items request schema
  - Details: .copilot-tracking/planning/details/20261209-01-participant-sort-key-reordering-details.md (Lines 90-101)

- [ ] Task 4.2: Rewrite editor save, mention adoption, create pre-fill placement
  - Details: .copilot-tracking/planning/details/20261209-01-participant-sort-key-reordering-details.md (Lines 102-114)

- [ ] Task 4.3: Recurrence clone carries sort_key and is_selected
  - Details: .copilot-tracking/planning/details/20261209-01-participant-sort-key-reordering-details.md (Lines 115-123)

### [ ] Phase 5: Readers switch to sort_key; NOT NULL migration

- [ ] Task 5.1: sort_participants/partition_participants by key and selection; relationship order_by; all unit/integration/e2e fixtures supply sort_key
  - Details: .copilot-tracking/planning/details/20261209-01-participant-sort-key-reordering-details.md (Lines 126-138)

- [ ] Task 5.2: Migration 2 (NOT NULL), model tightening, new e2e tests
  - Details: .copilot-tracking/planning/details/20261209-01-participant-sort-key-reordering-details.md (Lines 139-149)

### [ ] Phase 6: Remove position and sentinel; stale text and responses

- [ ] Task 6.1: Drop position column, UNPOSITIONED_SENTINEL, response field, stale comments
  - Details: .copilot-tracking/planning/details/20261209-01-participant-sort-key-reordering-details.md (Lines 152-161)

### [ ] Phase 7: Frontend

- [ ] Task 7.1: Ordered payload, API-order display, remove isExplicitlyPositioned, drop Participant.position
  - Details: .copilot-tracking/planning/details/20261209-01-participant-sort-key-reordering-details.md (Lines 164-172)

- [ ] Task 7.2: Record out-of-scope follow-up (cutoff divider and Save confirmation)
  - Details: .copilot-tracking/planning/details/20261209-01-participant-sort-key-reordering-details.md (Lines 173-178)

## Dependencies

- Postgres clock_timestamp(), deferrable unique constraints, SQLAlchemy begin_nested/with_for_update
- Alembic head 310018d6a131 (re-verify before Phase 2)
- Existing shared/services/waitlist_transitions.py

## Success Criteria

- Sorted order equals submitted order, then untouched rows in old relative order
- Mid-edit joiners land last; role joiners bump via sorting with DMs; never pass host-tier rows
- Waitlist drags never change the confirmed set
- No code orders by position_type, position, or joined_at
- Every SignupMethod declares role-offset behaviour
- Every phase passes pytest tests/unit, mypy shared/ services/, and frontend build/test when touched
- Every phase that touches integration or e2e tests (2, 3, 4, 5, 6) runs and passes those suites; existing tests are migrated in the same phase that breaks them
