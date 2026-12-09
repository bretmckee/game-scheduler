---
description: 'Implement the single sort-key participant ordering plan phase by phase'
---

<!-- markdownlint-disable-file -->

# Implementation Prompt: Single sort-key participant ordering

## Implementation Instructions

### Step 1: Create Changes Tracking File

You WILL create `20261209-01-participant-sort-key-reordering-changes.md` in `.copilot-tracking/planning/changes/` if it does not exist.

### Step 2: Execute Implementation

You WILL follow `.github/instructions/task-implementation.instructions.md`
You WILL systematically implement `.copilot-tracking/planning/plans/20261209-01-participant-sort-key-reordering.plan.md` task-by-task, reading the referenced details lines and research for each task.
You WILL follow ALL project standards and conventions:

- `.github/instructions/python.instructions.md` for all Python code
- `.github/instructions/test-driven-development.instructions.md` (stub, xfail tests, implement, remove xfail)
- `.github/instructions/unit-tests.instructions.md` and `.github/instructions/integration-tests.instructions.md`
- `.github/instructions/fastapi-transaction-patterns.instructions.md` for services/routes
- `.github/instructions/reactjs.instructions.md` and `typescript-5-es2022.instructions.md` for frontend
- `.github/instructions/self-explanatory-code-commenting.instructions.md` for commenting style
- `.github/instructions/copyright-headers.instructions.md` for new files

Project rules: never run `pytest --testmon`; never persist Discord names; integration/e2e scripts are runnable (capture with `tee`).

**CRITICAL**: By default, you WILL stop after each Phase and each Task for user review. The user may tell you to run through multiple phases or tasks without stopping; follow whatever cadence they specify.
**CRITICAL**: You WILL NOT commit changes unless the user explicitly tells you to commit. Completing a phase does NOT trigger a commit. Announce completion and wait.

When the user requests a commit, use this format for phase commits:

```
feat: Phase N - {description, including feature context if non-obvious}

- {change bullet}

Rationale: {why this phase does what it does}
```

**CRITICAL**: Before marking any Phase complete, verify ALL applicable gates pass:

- `uv run pytest tests/unit`
- `uv run mypy shared/ services/`
- `cd frontend && npm run build` (if frontend files changed)
- `cd frontend && npm run test` (if frontend files changed)
- `scripts/run-integration-tests.sh |& tee output-integration.txt` (if integration tests written or modified; see `.github/instructions/test-execution.instructions.md`)
- `scripts/run-e2e-tests.sh |& tee output-e2e.txt` (if e2e tests written or modified)

A phase is not done until all applicable gates are green. Never import modules created in a later phase; never change a signature without updating every caller in the same phase.

### Step 3: Cleanup

When ALL Phases are checked off (`[x]`):

1. Provide a markdown link to `.copilot-tracking/planning/changes/20261209-01-participant-sort-key-reordering-changes.md` and a brief summary of changes (spacing around lists; wrap file references in markdown links).
2. Provide markdown links to `.copilot-tracking/planning/plans/20261209-01-participant-sort-key-reordering.plan.md`, `.copilot-tracking/planning/details/20261209-01-participant-sort-key-reordering-details.md`, and `.copilot-tracking/research/20261209-01-participant-sort-key-reordering-research.md`, and recommend cleaning them up.

## Success Criteria

- [ ] Changes tracking file created and updated continuously
- [ ] All plan items implemented with working code
- [ ] All detailed specifications satisfied
- [ ] Project conventions followed; new and modified code passes lint and has unit tests
- [ ] Line numbers updated if any referenced files changed
