# P1-01: unified-user historical flow backfill

## Goal

Make completed historical task sessions discoverable and extractable for every currently valid user, including completed unified assignments whose `flow_instances.student_account_id` is null. The service identity is the server-resolved `(userId, userGeneration)` pair. Legacy account IDs may only be used to resolve an existing account mapping.

## Current evidence

- P0 reviewer and export authorization regression passed 25 isolated tests on 2026-12-28, including numeric-ID collision, stale generation, revocation, worker recheck, and HTTP access.
- Live flow capture already accepts a unified user pair and stores submission, attachment, and review evidence in that user's Memory Session.
- Historical backfill discovery still selects only `flow_instances.student_account_id` joined to `student_accounts`.
- Backfill can create a dry-run plan, but its old path cannot call `_session_scope` for a receiver with no legacy student foreign key.
- The extension worker starts preview plans only. Applying a historical backfill remains an explicit operation; this work preserves that privacy and load boundary.

## Implementation

1. Add canonical-user backfill operations for plan creation, stable paged discovery, queueing, and coverage. Resolve the internal Memory namespace with the current user mapping and generation.
2. Discover completed ordinary flows from either a currently mapped legacy account or a currently bound unified roster assignment. Exclude previews, unfinished/future flows, inactive legacy anchors, invalid mappings, and revoked unified assignments.
3. Reuse the existing Memory Session append, completion validation, extraction job format, idempotent coverage receipts, and range cursor. Keep the existing numeric adapter for old internal callers.
4. Update worker discovery to enumerate unique active user-generation pairs, rather than treating one legacy account table as the user directory.
5. Keep backfill discovery dry-run by default. Do not invoke a model, send notifications, or mutate submitted task state.

## Acceptance

- A synthetic user with a completed legacy-backed flow and a synthetic user with a completed unified assignment and no legacy FK are both discovered under their canonical generations.
- Another user's flow, a stale generation, a revoked assignment, a preview, an unfinished flow, and a completion after the cutoff are excluded.
- Pagination is stable, repeated plans are idempotent, dry-run plans cannot enqueue, explicit apply creates one extraction job per eligible flow, and coverage advances only after processing.
- Queue scope and Memory Session evidence retain the canonical user-generation pair; no model call or external message is made.
- Run the focused backfill/session/worker tests, then the broader P1 memory regression set and Ruff on changed Python files.

## Ruling

Historical apply remains explicit and dry-run discovery remains the worker default — changing that would run model-backed extraction over retained personal records without a separately reviewed rollout boundary.
