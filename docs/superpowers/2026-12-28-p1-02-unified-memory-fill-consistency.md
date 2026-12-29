# P1-02: unified-user memory fill and consistency closure

## Goal

Remove account-source eligibility from personal-memory prefill and consistency review. Every valid receiver uses the server-resolved `(userId, userGeneration)` plus the current task assignment. Legacy numeric IDs remain internal, namespaced compatibility anchors only.

## Required runtime paths

1. Automatic form prefill on flow entry and node unlock: discover fields, capture an authorized personal memory snapshot, resolve deterministic/model matches under the existing evidence rules, recheck the current target, write a draft, and record the actual operation receipt/event.
2. Explicit memory-fill preview/apply: bind the operation, source revisions, assignment revision, target attempt and draft revision to the canonical user; revalidate all of them before applying; preserve idempotency and workbook stage leases.
3. Consistency review: discover prior approved sources for the same canonical user, include verified unified-task evidence where policy permits, run existing reference validation and conflict confirmation, and bind decisions to the current submission, content, assignment revision and user generation.
4. Revocation, reassignment, account deletion and generation change: stop queued/running work from reading or writing; never carry a confirmation or result to a new generation.

## Data model and migration

- Add canonical user identity columns to memory prefill and memory-fill operation/apply receipts, with `user_id` and `user_generation` both present or both absent.
- Keep the legacy student FK nullable for historical rows and legacy adapters; do not synthesize a student row for a receiver who has none.
- Add uniqueness that includes canonical pair, target node, attempt and operation. SQLite nullable unique behavior must not permit duplicate canonical jobs; use a partial unique index for canonical pairs and preserve the existing legacy unique index.
- Add canonical identity to memory flow outbox events, or migrate the event owner contract so a user-owned event does not require a legacy FK. Preserve receipts and retry state.
- Migrate historical rows losslessly. Resolve old rows through an active, namespaced user mapping; unresolved or ambiguous rows remain explicitly deferred and cannot be claimed as canonical jobs.
- Migration must be idempotent, preserve leases/status/receipts, and validate schema before worker startup.

## Authorization and source rules

- Resolve the current task from its node instance, active roster entry, exact flow/version, receiver pair and assignment revision.
- Exclude preview instances, stale/deleted user generations, revoked or mismatched assignments, unavailable branches, closed windows, answer-sheet private keys and non-approved submissions.
- Preserve separate privacy scopes: only the user's authorized personal memories and task evidence. Do not expose private chat to workflow review unless the existing consent and purpose contract explicitly authorizes it.
- Keep `coverage=partial` distinct from no matches; model/parse/storage failures must remain retryable failures and cannot become an empty-memory pass.
- A user's other role or numeric ID must not grant access or block an assigned receiver capability.

## Implementation order

1. Define canonical identity helpers and additive SQLite migration/constraints for queue, operation, apply and outbox records.
2. Refactor the target snapshot and evidence collector to accept a canonical user pair and assignment fence; retain old function signatures as compatibility adapters.
3. Route explicit preview/apply through canonical operations and receipts.
4. Route automatic prefill enqueue, worker claim, result commit and completion UI status through the same canonical owner.
5. Route consistency snapshot, worker claim/finish, confirmation and review transition capture through the same canonical owner.
6. Update audit documentation and tests for two unrelated users, legacy-ID collision, no legacy student FK, revocation, generation change, stale content/attempt, duplicate operation and worker lease recovery.

## Implementation record: automatic form prefill slice

- The four durable memory-fill tables now accept nullable legacy ownership plus an all-or-nothing `user_id`/`user_generation` pair and `assignment_revision`. Canonical partial unique indexes prevent duplicate jobs and operations. Existing non-null-FK tables are rebuilt idempotently and existing rows are copied without synthesizing user accounts.
- Unified flow entry and branch unlock enqueue form prefill through the active bound receiver pair when `student_account_id` is null. The worker re-resolves the assignment, generation, published version, node availability and current draft before reading or writing.
- Canonical prefill reads only the existing verified unified-task memory projection, applies the same bounded semantic matcher and text-field checks, writes the draft, and emits a user-owned memory outbox event. The event dispatcher and graph lifecycle owner now handle canonical rows without a legacy FK.
- Legacy account-backed queue, source and worker behavior remains available as a compatibility adapter. Explicit preview/apply, workbook stages and consistency review are not yet migrated.

## Implementation record: explicit form fill and consistency slice

- Explicit form memory-fill preview, read, cancel and apply now accept a canonical receiver session. The operation scope, target hash, source revisions, assignment revision, draft revision and idempotent receipt remain bound to the current user pair. A stale/revoked/reassigned target cannot apply the old plan. Canonical workbook preview/apply now uses the receiver-owned artifact path; full runtime evidence remains open.
- Canonical submitted drafts carry the same lineage and accepted-use event as legacy drafts. Submission capture and the memory outbox can use the canonical receiver pair, including a receiver who has no legacy student FK.
- Consistency jobs now resolve either a validated student FK or a validated canonical receiver assignment. Their memory snapshot admits the existing verified unified-task projection, reviews both legacy and receiver-owned files, and review transition capture preserves the canonical user pair. Confirmation receipts can be stored under the pair and are checked against assignment revision and current submission fingerprints.
- The legacy numeric adapters are retained; they are not used to authorize canonical rows.

## Acceptance evidence

- User A with a unified assignment and no `student_account_id` can receive a valid personal prefill and pass the same configured consistency steps as an equivalent legacy-backed user.
- User B, stale generations, revoked/reassigned targets, previews, stale submissions and replayed operation IDs cannot read/apply/confirm A's result.
- Durable rows and Memory Session events retain canonical identity, assignment revision, source evidence hashes, draft/submission revision and idempotent receipts.
- Worker claim/finish rechecks authorization and target fingerprints. Failure is visible and retryable; no bypass or synthetic legacy identity is used.
- Migration preserves existing receipts and safely defers unmappable legacy records.

## Validation constraints

Follow `AGENTS.md`: business-logic audit during implementation, no tests while modifying this feature, no Docker. At completion, run the repository-approved local startup path if its fixed dependencies are installed; report unverified runtime, model, browser and migration behavior separately.

## Implementation record: canonical Excel artifact slice

- Workbook target resolution now accepts the canonical receiver pair and checks the receiver-owned template download event plus pending `receiver_uploaded_files` rows. It no longer requires a legacy `student_account_id` for target discovery.
- Canonical workbook previews use the same assignment, generation, draft and memory source fences as form previews. Apply requests are queued with the canonical pair and assignment revision; the worker revalidates the lease and current target before staging the XLSX.
- Staged workbooks use a canonical owner-scoped artifact identity. Finalization registers the generated workbook in `receiver_uploaded_files`, writes the draft lineage, emits the canonical memory outbox event, and records an idempotent receipt. Failed staging cleanup uses a canonical lease and preserves any already-attached receiver file.
- Legacy workbook APIs and worker calls remain compatibility adapters. Full browser, real model, submission-gate, retry, migration and server deployment evidence remains open.

## Validation record: canonical Excel artifact slice

- Project environment was installed with Python 3.11.15, uv 0.11.25 and Node.js 24.18.0; backend dependencies and both npm lockfiles installed successfully.
- Focused memory-fill and workbook tests passed: 25 tests in `test_memory_fill_application_queue.py`, `test_memory_fill_workbook.py` and `test_memory_agent_fill.py`.
- `test_unified_review_steps.py` now reaches application setup, but 19 cases remain blocked by the test environment's missing HTTPS memory-review model configuration; 9 non-model cases passed. Real canonical workbook end-to-end behavior is therefore not yet claimed as accepted.

## Implementation record: canonical automatic Excel worker and submit gate slice

- `excel_memory_jobs` now discovers active bound receiver instances without joining `student_accounts`. Canonical jobs persist `userId`, `userGeneration`, node instance and assignment revision; claim and finish re-resolve the current receiver assignment and generation before reading memory or accepting an artifact.
- Canonical worker memory collection uses the receiver-owned global variable projection. Automatic workbook staging preserves the canonical owner pair, version and assignment fence in its artifact identity, so a generated copy cannot be adopted by another user or generation.
- Unified file submission now runs the same original-download, worker-status and confirmed-copy gate for canonical receivers. Canonical copy confirmation calls the receiver receipt path. Legacy student jobs and routes remain compatibility adapters.
- Existing extension-state Excel job tests plus the memory-fill/workbook tests passed. A full real worker retry, browser download/confirmation, submit and review flow remains open because the broad unified suite still lacks its HTTPS review-model fixture.

## Implementation record: unified file identity and receiver upload semantics slice

- Receiver file authorization now resolves the active canonical pair against either a matching student account anchor or teacher account anchor, instead of requiring the teacher credential table. Published user attributes are exposed as `user_number` and `user_name`; legacy `student_no`/`student_name` fields remain compatibility aliases at the upload boundary.
- Canonical file uploads now run the published `fileIdentityRule` instead of skipping it. Existing `{{学号}}`/`{{姓名}}` patterns remain compatible, while tasks can declare `{{用户编号}}`/`{{用户姓名}}` so a receiver's number is not mislabeled as a student number. Document identity review accepts the corresponding `userNumber`/`userName` fields and aliases such as 工号.
- Consistency snapshots now derive identity values with the same user-aware fallback (`student account`, `teacher account`, then roster snapshot) for document identity checks. Physical legacy and receiver file tables remain storage adapters; authorization and submission file reads continue to use the canonical receiver pair.

## Implementation record: canonical subject aliases and lifecycle cleanup slice

- The canonical subject resolver now exposes the legacy storage subject plus the historical `user:{userId}:{userGeneration}` alias when an account anchor has both values. Deletion summaries and purge projection cleanup cover both namespaces, so pre-migration Excel jobs and receipts cannot survive under the old user-prefixed key.
- SQL user deletion scope now includes `memory_prefill_jobs`, `memory_fill_operations`, `memory_fill_apply_jobs` and `memory_flow_event_outbox` through their node-instance ownership graph, alongside receiver files and template receipts. Existing account and generation fences remain in force.
- Freeze and restore-fence paths now revoke legacy alias bindings, bind codes and outbox events, while maintenance skips `user:` aliases instead of creating invalid deletion tombstones. The alias and deletion changes preserve the legacy subject as the internal compatibility owner; they do not merge users or generations.
- The existing private-task, unified-drive and memory-operation target suite passed 47 tests; the new SQL-delete/tombstone/projection lifecycle regression suite passed 3 tests, and the restore-fence tests plus two gateway cases passed on isolated reruns. A low-load server-level replay also passed deletion, owner restart cleanup, same-generation restore fencing and new-generation isolation against a temporary SQLite database. Production OSS cleanup and a full file/in-flight-work deletion replay remain open.

## Implementation record: canonical receiver template download archive

- `receiver_files` now records committed template download, replacement upload, scan add/delete and scan reorder operations as idempotent Flow Session operations for the `(userId,userGeneration)` pair. File IDs and reorder operation IDs keep repeated operations distinct while retries remain safe. The SQL receipt remains authoritative, so a temporary JSON owner outage only defers the Session event and does not fail the file operation.
- This closes the receiver file-operation archive split for users without a historical student FK. It does not claim full source coverage or real model extraction acceptance.

## Implementation record: canonical model card ownership slice

- Model connection routes now receive the server-resolved flow actor and require a valid `(userId,userGeneration)` pair. Model cards add canonical owner columns and backfill them from legacy teacher accounts; legacy `owner_teacher_id` remains only as an adapter for older cards and internal callers.
- Model card list/save/delete/test/balance/discovery queries require the same canonical owner pair. Published flow model lookup prefers the publisher user pair when present, then falls back to the namespaced legacy owner.
- This is a code slice only. Model connection HTTP, flow authoring, preview and real model execution still need the later low-load validation pass.

## Implementation record: canonical flow preview owner check

- Flow preview creation now accepts the server flow actor and checks the published flow owner by `(publisher_user_id,publisher_user_generation)` before using the legacy `owner_id` adapter. Existing preview rows and preview credentials remain storage compatibility objects for this slice.

## Implementation record: canonical notification event owner path

- Notification publication, review and deadline generation now handle receiver instances with no legacy student FK by resolving the active `(userId,userGeneration)` pair into the durable outbox. Legacy student events remain compatible, and affect-state projection only runs where a student storage subject exists.

## Implementation record: canonical graph projection refresh

- Graph projection discovery and worker refresh now recognize both `student:` and `teacher:` canonical subjects. A user-pair bootstrap command rechecks the active account generation before rebuilding the projection, so a teacher receiver without a student FK no longer leaves a permanent dirty marker.
