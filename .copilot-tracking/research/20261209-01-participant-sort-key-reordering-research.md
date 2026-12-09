<!-- markdownlint-disable-file -->

# Task Research Notes: Single sort-key participant ordering (host "bookmark" reordering)

## Research Executed

### File Analysis

- shared/models/participant.py:48-108
  - `ParticipantType` HOST_ADDED=8000 / ROLE_MATCHED=16000 / SELF_ADDED=24000 (docstring: TS mirror in frontend/src/types/index.ts). `UNPOSITIONED_SENTINEL=32767` (58). `position_type` SmallInteger (80), `position` SmallInteger (88), `joined_at` naive datetime `default=utc_now, server_default=func.now()` (79). Constraints `participant_identity_check`, `unique_game_participant (game_session_id, user_id)` (95-108).
- shared/utils/participant_sorting.py:101-190
  - `resolve_role_position` (101-120) returns `(ROLE_MATCHED, index)` or `(SELF_ADDED, SENTINEL)`. `sort_participants` key `(position_type, position, joined_at)` (142). `partition_participants` (146+): waitlist mode `confirmed = host_added[:max]`, `overflow = host_added[max:] + other` (175-178); other modes slice the sorted list.
- shared/models/game.py:125-127 — `GameSession.participants` relationship has no `order_by`; ordering is Python-side only. `template_id` nullable (55).
- shared/models/signup_method.py:30-50 — `StrEnum`; `display_name`/`description` use a dict keyed on `self.value` (missing member raises KeyError).
- shared/schemas/template.py:28 — `_MAX_PRIORITY_ROLES = 8` is module-private (leading underscore); needs a public name to be shared. Validation (43-70): priority roles set ⇒ default ROLE_BASED and allowed methods ROLE_BASED-only.
- services/api/services/games.py
  - `_create_participant_records` (300-336): HOST_ADDED, `position` 1..N.
  - `_separate_existing_and_new_participants` (1480-1500), `_update_participant_positions` (1502-1525), `_update_prefilled_participants` (1527-1600): waitlist mode promotes payload SELF_ADDED rows to HOST_ADDED (1551-1561: the silent-confirm bug); ROLE_BASED demotes ROLE_MATCHED to SELF_ADDED (1565-1575); sets `position` on every referenced row (1583).
  - `_add_new_mentions` (1636-1740): adopts an already-seated user's row (converts to HOST_ADDED, sets position, 1696-1701), else inserts HOST_ADDED rows (1705-1718).
  - `_capture_old_state` (1905-1930): snapshot rows copy `position`, `position_type`, `joined_at` (1919-1922) and feed `partition_participants` (1925); must also copy `sort_key` and the selection flag.
  - `update_game`: capture old state, removals (2232), prefilled participants (2236), refresh, `_detect_and_notify_transitions` (2253). Clone carryover uses `partition_participants` (1061).
  - `join_game` (2343-2455): idempotent return of existing row (2380-2392), blocks HOST_SELECTED (2421-2425), inserts with passed `position_type`/`position` (2427-2434); no transition detection, no lock.
- services/api/routes/games.py — `_resolve_join_position` (165-176) and `_resolve_role_position_for_user` (384-405) read live `game.template.signup_priority_role_ids`; seats endpoint (750-765); join route (1093-1118); `ParticipantResponse` built with `position_type`/`position` at 1117-1118, 1249-1250, 1287-1291; `_build_game_response` partitions at 1358.
- services/bot/handlers/join_game.py:85-100, 189-211 — direct ORM insert, commit, bare `IntegrityError` treated as duplicate join (98-102); `_resolve_bot_role_position` reads live template roles (202). No transition detection.
- shared/services/leave_game.py:91-107 — host-dropout DM keyed on `position_type == HOST_ADDED`; transitions through `waitlist_transitions.detect_and_notify_transitions` (shared/services/waitlist_transitions.py:~95-135: partitions old vs new, DMs promoted/demoted).
- shared/services/game_schedules.py:245-260 — recurrence clone copies `partitioned.confirmed` with `position_type` and renumbered `position`.
- shared/schemas/participant.py:49-52 (`position_type`, `position`), shared/schemas/game.py:167-170 (update `participants: list[dict[str,str|int]]`), 257, 316 (`ParticipantSeatResponse.position`, derived display index, unaffected).
- services/bot/events/handlers.py — `partition_participants` at 379, 699, 741, 1405, 1457; stale docstring at 507. services/bot/bot.py:339 and services/api/routes/guilds.py:282 `position` = Discord role position (unrelated).
- Frontend: frontend/src/pages/EditGame.tsx:50-105 (`isReplacedParticipant`, `buildParticipantsPayload` disturbed prefix, `position: preFillPosition`); frontend/src/components/GameForm.tsx:281-338 (`buildParticipantList`; waitlist mode flags, HOST_ADDED-first re-sort at 323-330, `isReadOnly` at 336); frontend/src/components/EditableParticipantList.tsx:39,83,99,114,140 (`isExplicitlyPositioned`); frontend/src/components/ParticipantList.tsx:74,112 ("Added by host" label); frontend/src/types/index.ts:140-141 (`Participant.position_type/position`; 149/196 seat position unrelated).
- Alembic: head `310018d6a131` (`uv run alembic heads`). Style: typed `revision`/`down_revision` constants, `op.*` plus raw `op.execute` (alembic/versions/f3a2c1d8e9b7_add_participant_action_schedule.py; position history 8438728f8184, 77f802eecfc5). RLS already on game_participants (13625652ab09:49).
- Migration-test convention: backfill SQL lives in a shared module as constants and integration tests execute those constants against hand-inserted rows (tests/integration/test_template_signup_method_backfill_migration.py:1-30; also test_participant_action_schedule_migration.py, test_rewards_migration.py).

### Code Search Results

- `position_type|\.position\b|UNPOSITIONED_SENTINEL|sort_participants|partition_participants` over services/ shared/ frontend/src
  - Writers of `position`/`position_type`: API create, API edit (`_update_prefilled_participants`, `_add_new_mentions`), API `join_game`, bot join, recurrence clone. Readers: `sort_participants`/`partition_participants` (bot handlers.py x5, waitlist_transitions.py:111, leave_game.py:93, game_schedules.py:245, games.py:1061/1925, routes/games.py:750/1358), leave-game DM, API response builders, frontend labels/editability. `sort_participants` re-exported in shared/utils/**init**.py:34,57.
  - No other `joined_at` ordering readers; no `order_by` on participants anywhere. services/bot/formatters/game_message.py consumes pre-partitioned lists (no direct reads). No clone_game schema file; clone goes through `GameService.create_game` and inherits `_create_participant_records`.
- `with_for_update`: only queue/image rows (bot_action_listener.py:153, announcement_loop.py:150,168, image_storage.py); no game-row lock exists.
- Template propagation: services/api/services/template_service.py:171-191 `update_template` only `setattr`s the template; nothing copies priority roles onto games; join code reads the live template (routes/games.py:170, bot join_game.py:202); `game.template` may be None. Template schema permits a priority-roles edit together with a ROLE_BASED-only method change, so existing SELF_SIGNUP games could start getting role-ranked joins if keyed on the live template; keying role offsets on the game's own `signup_method` closes this.

### External Research

- Source: https://www.postgresql.org/docs/current/functions-datetime.html — `now()` is transaction start time; `clock_timestamp()` is wall-clock at call time (hence `clock_timestamp()` for all keys).
- Source: https://www.postgresql.org/docs/current/sql-createtable.html — DEFERRABLE unique constraints (and, per INSERT docs, they cannot be ON CONFLICT arbiters, hence savepoint + retry). Cited from documentation knowledge, not re-fetched this run.

### Project Conventions

- Standards referenced: python.instructions.md, test-driven-development.instructions.md, unit-tests.instructions.md, integration-tests.instructions.md, fastapi-transaction-patterns.instructions.md (services flush, routes commit), reactjs/typescript instructions.
- Memory rules: never persist Discord names (only ids/keys stored); never run `pytest --testmon` manually; e2e/integration scripts are runnable (capture with `tee`).

## Key Discoveries

### Root cause (verified)

- Sort is `(position_type, position, joined_at)` (participant_sorting.py:142); `position` is meaningful only inside its type group, so there is no single list. A row dragged to the bottom of a SELF_ADDED/ROLE_BASED game is not re-tiered, so it sorts by tier and "reappears near the top".
- Latent bug: waitlist mode promotes payload SELF_ADDED rows to HOST_ADDED (games.py:1551-1561) and `confirmed = host_added[:max_players]` (participant_sorting.py:175-177), so a drag within the waitlist can silently confirm someone.
- `HOST_ADDED` is overloaded: sort tier, "Added by host" label (ParticipantList.tsx:74,112), mention editability (GameForm.tsx:336), host-dropout DM (leave_game.py:103), waitlist-mode selection (participant_sorting.py:175).

### Final design

1. **One sort key.** `sort_key BIGINT NOT NULL` (epoch microseconds); ordering everywhere is `ORDER BY sort_key` only (no id/joined_at tie-break). `UNIQUE (game_session_id, sort_key) DEFERRABLE INITIALLY IMMEDIATE` (name e.g. `unique_game_sort_key`). Deferrable constraints cannot be ON CONFLICT arbiters, so inserts run in a savepoint (`db.begin_nested()`); on a violation of THAT constraint, a button join retries at key + 1 µs (a later join must always sort lower; 1 µs in the future is harmless), and an editor placement key is recomputed from the current neighbours under the save lock. All "now" values are Postgres `clock_timestamp()` (`(extract(epoch from clock_timestamp())*1000000)::bigint`); never Python time, because API and bot both write.
2. **Keys encode the tier.** `key = clock_timestamp() - offset(type, role)` with `TIER` = 1 year in µs (3.156e13). Self-signup offset 0. Priority role index i (0 = highest): `(MAX_PRIORITY_ROLES - i) * TIER` (MAX = 8 today, make the constant public in shared/schemas/template.py). Host offset `1000 * TIER` (about 3.2e16 µs; current epoch µs about 1.8e15, so host keys are negative, well inside BIGINT). Tiers a year apart never overlap within a game. Role offsets apply only when the game's own `signup_method` is ROLE_BASED. Implement as an exhaustive dict on `SignupMethod` (style of `display_name`/`description`, e.g. a `uses_role_priority` property) plus a unit test iterating every member, so a new method must declare it.
3. **Button joins (bot and API).** Key = `now - offset`; no list read, no lock. Role joiners sort into place by key; whoever falls past `max_players` is bumped by plain sorting. A self-join (offset 0) is always last.
4. **Editor saves.** UI sends ordered lists and receives ordered lists; it never sees keys. Waitlist mode sends two lists (`confirmed`, `waitlist`). Items are `{participant_id}` (existing) or `{mention}` (new typed-in name/placeholder). Backend, under a new game-row `SELECT ... FOR UPDATE` helper (saves only):
   - Among existing rows, the out-of-order ones are the moved rows: complement of the longest increasing subsequence of current keys taken in requested order, with a fixed tie-break for adjacent swaps (re-key the lower row). A save with no reorder and no new rows writes no keys.
   - Moved rows and new typed-in rows get placement keys, processed top to bottom:
     - Position #1 (or empty list): `min(first_key - step, clock_now - host_offset)`; dropping at the top always means host tier and the very top.
     - Below another row: `upper + min(gap/2, 1 s)` where gap is to the next row; if no room, nudge following keys down by a µs or two (local, tiny, never tier-sized).
   - New typed-in rows keep `position_type = HOST_ADDED` (origin: label, editable mention, dropout DM); their key comes only from placement. A host may place someone in a lower tier; then role joiners can go above or bump them (accepted).
   - Rows not in the payload keep their keys (mid-edit joiners stay at the bottom); unknown ids ignored; removals stay on `removed_participant_ids`. `position_type` is never changed by drags.
   - Adoption of an already-seated user by a typed mention (games.py:1696-1701) stays a "moved row": same row, placement key, and (origin) HOST_ADDED as today.
5. **Waitlist-mode selection.** New boolean `is_selected` column (server default false), separate from `position_type`. Rows in `confirmed` are set true; rows in `waitlist` false; type untouched. Partition: `confirmed` = first `max_players` selected rows in key order; waitlist = everything else in key order (this also makes the waitlist order match what the editor shows). Other signup methods ignore the flag. Backfill from the current partition.
6. **Notifications.** One shared join function for the bot and API paths: snapshot `partition_participants` before the insert, insert via savepoint retry, refresh participants, then call `waitlist_transitions.detect_and_notify_transitions` (same pattern as `update_game` and `leave_game`). Fixes an existing gap: neither path calls transition detection today, so role-based joins that push someone to the waitlist send no DM.
7. **Game creation pre-fill.** Same placement rule starting from an empty list: first row at `now - host_offset`, rest chained just under. Clone goes through `create_game`, so it inherits this.
8. **Recurring games.** Copy `sort_key` as-is from the source (keeps order and tier; later joiners still land below, since their key is the new now). Copy `is_selected` where relevant. Note: only `partitioned.confirmed` rows are copied today (game_schedules.py:250), preserved.
9. **Migration.** Add `sort_key` (nullable), `is_selected`; backfill per game in the current `(position_type, position, joined_at)` order (one-off `id` tie-break allowed): each row gets `joined_at - offset(type, role index from position)` if that exceeds the previous row's key, else `previous + 1 µs`. Plain formula is insufficient because of self-signups dragged in SELF_SIGNUP games and position-ordered HOST_ADDED rows. `joined_at` is a naive timestamp assumed UTC (utc_now), converted with `extract(epoch from joined_at)`. Role offsets in the backfill use the game's own `signup_method` ROLE_BASED. Then SET NOT NULL, add the unique constraint after backfill, backfill `is_selected` from the current partition (waitlist-mode games only: first `max_players` HOST_ADDED rows in old order), drop `position`, drop `UNPOSITIONED_SENTINEL` (all readers listed above and the TS type must change together). Put the SQL (or a Python backfill function) in a shared constants module for an integration test, per the repo convention.
10. **Frontend.** Display API order (remove the sort at GameForm.tsx:323-330); remove `isExplicitlyPositioned`/disturbed prefix (EditGame.tsx:75-105, EditableParticipantList.tsx, GameForm.tsx); send ordered items (two lists in waitlist mode); keep `ParticipantType` TS enum for origin/labels; drop `position` from `Participant` (types/index.ts:141).
11. **Out of scope follow-up (recorded).** A cutoff divider in the editor at `max_players` plus a client-side confirmation on Save listing who will be promoted/demoted and DM'd, shown only when the confirmed set changed (possible because screen order equals saved order). A backend dry run was judged not worth it.

Rejected approaches (one line): type-based ordering (promoting dragged rows to HOST_ADDED, per-type position) and a separate rank column with a bump algorithm; both keep coupled ordering mechanisms and add complexity the tier-encoded key avoids.

### Findings and contradictions to account for in implementation

- **No `order_by` on the relationship** (game.py:125): add `order_by="GameParticipant.sort_key"` and make `sort_participants` `sorted(key=sort_key)`; `_capture_old_state` must copy `sort_key` and `is_selected` (games.py:1919-1922).
- **Bot `IntegrityError`** (join_game.py:98-102) is treated as duplicate join; must inspect the constraint name (`unique_game_participant` vs `unique_game_sort_key`) so only the latter retries.
- **Bottom-drop bookmark can exceed DB now.** `upper + min(gap/2, 1 s)` with no row below has no gap bound; if the last row is near now, the placement key can be up to 1 s in the future, so a joiner arriving within that second would sort ABOVE the bookmark, defeating the "mid-edit joiner lands at the bottom" goal. Cap: with no following row, use `min(upper + 1 s, clock_now)`; if that does not exceed `upper`, use `upper + 1 µs`. Related edge (resolved): button-join collision retry is key + 1 µs, so a joiner whose key equals a bookmark's lands below it, never above.
- **Template roles are read live.** Both join paths must stop reading `game.template.signup_priority_role_ids` for the tier decision alone: the role index still comes from the template list (`resolve_role_position` becomes "index or None"), but role offsets apply only if the game's signup_method says so. `game.template` may be None, in which case offset 0.
- **Waitlist partition is not key-ordered today** (participant_sorting.py:178 `host_added[max:] + other`); the selected-flag partition (design 5) fixes it.
- **Dropout DM** (leave_game.py:103) keys on `position_type == HOST_ADDED`; dragged self-joiners no longer become HOST_ADDED, so their later leave no longer sends "removed by host" (desirable, the November panic scenario). Moving a row to the waitlist no longer changes type, so a host-added row keeps the DM.
- **Serialization of saves and joins.** Joins take no lock and the editor save locks only against other saves; concurrent joins are safe because their keys are `now - offset` and the unique constraint plus savepoint retry handles same-µs collisions. A role join can still land between a save's reads and writes; the save's placement keys are derived from keys read under the lock, and a joiner's key is independent, so ordering of payload rows among themselves is preserved. Joiners may interleave with a host-tier row only if the host placed that row in a lower tier (accepted).
- **Stale text to update:** services/bot/events/handlers.py:507 docstring; participant.py:51-58, 83-90 comments; participant_sorting.py docstrings (43-48, 124-140); shared/schemas/game.py:169 and shared/schemas/participant.py:49-52 descriptions; GameForm.tsx:281 comment.
- **Response schemas:** `ParticipantResponse` drops `position` (keys never exposed); keep `position_type`. `ParticipantSeatResponse.position` unchanged. Update request `participants` becomes ordered items (two lists in waitlist mode); invalid/mixed items are validation errors.

### Complete Examples

Placement keys (pure function, unit-testable; inputs are the ordered existing keys plus markers for rows needing placement):

```python
TIER_US = 365 * 24 * 3600 * 1_000_000
HOST_OFFSET_US = 1000 * TIER_US
STEP_US = 1_000_000

def role_offset(index: int) -> int:
    return (MAX_PRIORITY_ROLES - index) * TIER_US

def top_key(first_key: int | None, now_us: int) -> int:
    host_top = now_us - HOST_OFFSET_US
    return host_top if first_key is None else min(first_key - STEP_US, host_top)

def below_key(upper: int, next_key: int | None, now_us: int) -> int:
    gap = (next_key if next_key is not None else min(upper + STEP_US, now_us)) - upper
    return upper + max(1, min(gap // 2, STEP_US)) if next_key is not None else upper + max(1, gap)
```

Savepoint insert with constraint-name discrimination:

```python
for attempt in range(MAX_ATTEMPTS):
    try:
        async with db.begin_nested():
            db.add(participant)
            await db.flush()
        break
    except IntegrityError as exc:
        if "unique_game_sort_key" not in str(exc.orig):
            raise
        participant.sort_key -= 1
```

### Configuration Examples

Migration skeleton (down_revision = "310018d6a131"):

```python
op.add_column("game_participants", sa.Column("sort_key", sa.BigInteger(), nullable=True))
op.add_column("game_participants",
    sa.Column("is_selected", sa.Boolean(), server_default=sa.text("false"), nullable=False))
# per-game ordered backfill (SQL/Python in shared module): key_i = max(joined_us - offset_i, key_{i-1} + 1)
op.alter_column("game_participants", "sort_key", nullable=False)
op.create_unique_constraint("unique_game_sort_key", "game_participants",
    ["game_session_id", "sort_key"], deferrable=True, initially="IMMEDIATE")
op.drop_column("game_participants", "position")
```

The running-max recurrence cannot be a single window-function UPDATE easily; implement it as a Python loop over rows per game inside the migration (games have about 100 rows) or a recursive CTE, and test through the shared function.

### Technical Requirements

- No new third-party software; no version recommendation applies.
- BIGINT range comfortably holds `now - 1000 years`.
- `is_selected` only meaningful for HOST_SELECTED_WITH_WAITLIST; other methods ignore it.

## Recommended Approach

Implement the final design above in order (TDD for Python; vitest for TS):

1. Public `MAX_PRIORITY_ROLES`; `SignupMethod` exhaustive role-offset property + unit test; offset helpers and pure placement functions in a new shared module (e.g. shared/utils/participant_ordering.py).
2. Model + Alembic migration (`sort_key`, `is_selected`, constraint, backfill, drop `position`/sentinel); relationship `order_by`.
3. `sort_participants` by `sort_key`; selection-based waitlist partition; `resolve_role_position` returns role index or None.
4. Shared join function (savepoint retry, transitions snapshot/detect) used by API `join_game` and bot handler; constraint-name discrimination.
5. Editor save: game-row lock helper, LIS moved-row detection, placement, `is_selected` updates, `_add_new_mentions`/`_update_prefilled_participants` rewrite, `_create_participant_records`, `_capture_old_state`.
6. Recurrence clone copies `sort_key`/`is_selected`; schemas and response builders.
7. Frontend payload/display changes.

### Testing Strategy

| Level       | Existing tests affected                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                     | New tests needed                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                    | What only this level proves                                                                                                                                   |
| ----------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Unit        | tests/unit/shared/utils/test_participant_sorting.py (39 tests); tests/unit/services/api/services/test_games_edit_participants.py, test_games_promotion.py, test_participant_creation_order.py, test_games_service.py; tests/unit/api/services/test_games.py; tests/unit/shared/services/test_leave_game_shared.py, test_waitlist_transitions.py, test_game_schedules.py; tests/unit/services/test_clone_game.py, test_system_clone_for_recurrence.py; tests/unit/services/api/routes/test_games_helpers.py, test_games_participant_seats.py, test_games_participant_count.py; bot: test_handlers_game_reminder.py, test_handlers_join_notification.py, test_handlers_misc.py; tests/unit/shared/schemas/test_game_schema.py | Placement table (top with host-tier first row, top with non-host first row, middle, bottom, no-room nudge of following keys by a few µs); typed-in name at the bottom stays at the bottom; WYSIWYG property test (sorted order equals submitted order, then untouched non-payload rows in old relative order); no-reorder save writes no keys; unknown ids ignored; role joiner key sorts above self-signups and never passes host-tier rows; self-join always last; exhaustive SignupMethod role-offset mapping test over every member; waitlist-mode partition (confirmed = first max selected in key order; drag within waitlist never changes confirmed set; deselect leaves `position_type` unchanged); button-join collision retry at key + 1 µs (joiner colliding with a bottom bookmark lands below it); bot distinguishes `unique_game_participant` from `unique_game_sort_key`; bottom-drop cap at DB now | Branch logic and key arithmetic in isolation                                                                                                                  |
| Integration | tests/integration/test_game_signup_methods.py, test_games_crud.py, test_leave_game.py, test_leave_game_promotion.py, test_participant_seats_endpoint.py, test_games_list_seating.py, test_games_mention_round_trip.py, test_clone_game_endpoint.py, test_button_handler.py, test_game_change_notification.py, test_participant_drop_event.py, test_player_removed_queue.py, test_notification_schedule.py, test_scheduler_loop.py, test_guild_queries_integration.py, test_game_image_integration.py                                                                                                                                                                                                                        | Migration test executing the shared backfill on seeded old rows: order preserved per game including a dragged SELF_SIGNUP game and position-ordered HOST_ADDED rows, `is_selected` from old partition, unique constraint deferrable; real-Postgres same-µs collision retry through savepoint; `FOR UPDATE` serializing two saves; mid-edit joiner lands at bottom; role joiner bumps last confirmed with a queued demotion DM (API and bot paths); recurring copy preserves order                                                                                                                                                                                                                                                                                                                                                                                                                                   | Real SQL: deferrable constraint and savepoint semantics, `clock_timestamp()` keys, row lock, migration correctness, DM enqueue through `waitlist_transitions` |
| E2E         | tests/e2e/test_role_based_signup.py, test_waitlist_promotion.py, test_join_notification.py, test_gateway_cache_e2e.py                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                       | Role-based full game: higher-priority joiner via real bot button bumps the last confirmed and the demoted user receives the DM; host reorder via API then Discord embed shows the saved order                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                       | Discord-visible ordering and DM delivery through the real bot join path                                                                                       |

Frontend (vitest): update frontend/src/components/**tests**/GameForm.test.tsx, GameForm.mentions.test.tsx, ParticipantList.test.tsx, frontend/src/pages/**tests**/EditGame.test.tsx, EditGame.archiveBranches.test.tsx, CloneGame.test.tsx, GameDetails*.test.tsx, BrowseGames.test.tsx, GameCard*.test.tsx (fixtures carry `position`); add tests: payload is ordered items only, two lists in waitlist mode, no `isExplicitlyPositioned`, form shows API order unsorted.

## Implementation Guidance

- **Objectives**: host can drag anyone to the true bottom as a bookmark with later joiners below it; role priority and bumping fall out of sorting; waitlist selection decoupled from origin; role-based bumps send DMs.
- **Key Tasks**: see Recommended Approach steps 1-7; update the stale comments listed; record the follow-up.
- **Dependencies**: Postgres `clock_timestamp()`, deferrable unique constraints, SQLAlchemy `begin_nested`/`with_for_update`, existing `waitlist_transitions`; Alembic head `310018d6a131`; public `MAX_PRIORITY_ROLES`.
- **Success Criteria**: sorted order equals submitted order then untouched rows; mid-edit joiners last; role joiners never pass host-tier rows and bump via plain sorting with DMs; waitlist drags never change the confirmed set; no code orders by `position_type`, `position`, or `joined_at`; every `SignupMethod` declares role-offset behaviour; migration preserves order.
