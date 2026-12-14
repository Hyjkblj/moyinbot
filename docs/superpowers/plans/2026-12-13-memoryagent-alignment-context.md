# MemoryAgent Alignment Context Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Improve MemoryAgent V3 alignment by attaching source-verified business identity context to current observations and authorized historical facts, while keeping existing V3 jobs frozen.

**Architecture:** Keep Python as the authorization and projection host and TypeScript as the constrained model client. New V3 policies carry an alignment-context version. Current form/XLSX projections expose only narrowly recognized, source-located business identifiers. Historical candidate groups use identifiers only after verifying the linked entity and its approved source evidence, and otherwise remain isolated by entity reference. Snapshot and candidate revisions continue to fence stale progress.

**Tech Stack:** Python 3.11, SQLite/extension JSON owner, Node.js 24.18.0, TypeScript.

**Spec:** `docs/memory-agent-alignment-context-design-2026-12-12.md`; business rules inherit B01–B16 from `docs/memory-agent-unified-consistency-design-2026-12-11.md`.

## Global Constraints

- New jobs use the added context contract. Existing V3 jobs without the context-version field keep their original request and comparison-group behavior.
- Context is data, never model instructions. It contains only evidence-verified identifier values and source-located labels.
- Missing or ambiguous semantic identity follows B12 and skips only that pairing. Technical read/model/coverage failures remain incomplete and retryable.
- The model cannot supply identity, alter comparison keys, invent references, or override a host result.
- Apply changes only to MemoryAgent consistency files and tests. Preserve all unrelated working-tree changes and runtime artifacts.
- During implementation, follow the repository rule to defer test execution until all scoped edits are complete. Then run the complete applicable focused Python and Node verification and report actual results.

## Review Focus

- Multiple project/course identifiers in one form or row must not be attached to unrelated observations. Test ambiguous identifiers are omitted.
- An entity identifier absent from approved source evidence must never affect candidate grouping. Test unsupported and stale source cases.
- Different entities with identical field labels must remain in separate comparison groups. Test stable-ID grouping and entity-reference fallback.
- Old V3 policy snapshots must not receive or depend on new context fields. Test missing and current context versions.
- Changes to a linked entity must invalidate saved progress through the existing Memory revision fence. Test the candidate epoch changes when entity records change.

---

### Task 1: Source-located observation context

**Files:**
- Modify: `backend/app/domain/memory_consistency.py`
- Modify: `backend/app/services/memory_submission_projection.py`
- Test: `backend/tests/test_memory_submission_projection.py`
- Test: `backend/tests/test_memory_consistency_v3_upgrade.py`

**Interfaces:**
- `compile_consistency()` adds `alignmentContextVersion: 1` only to newly compiled V3 policies.
- `project_submission(data, cursor=None, limit=32, *, context_version=0)` preserves its current behavior for version 0 and adds `businessEntities` to observation context for version 1.
- XLSX `businessEntities` are inferred only from a single unambiguous identifier in the same data row under an explicit recognized header. Form identifiers are attached only when a single unambiguous identifier of the recognized entity type is present in the frozen form submission.

- [ ] Add tests for same-project form context, multiple project IDs in one form, explicit XLSX headers on separate data rows, multiple IDs in one row, no-ID input, and the default legacy projection.
- [ ] Add a policy test proving only new V3 policy compilation emits context version 1 and legacy/V2 policies do not.
- [ ] Implement small exact label maps for project, course, exam, assessment, and program identifiers. Preserve original identifier strings, including leading zeros.
- [ ] Include context evidence locators in the observation snapshot hash through the existing frozen submission fingerprint.

### Task 2: Evidence-verified historical identity and V3 alignment

**Files:**
- Modify: `backend/app/domain/memory_fact_semantics.py`
- Modify: `backend/app/repositories/memory_variable_projection.py`
- Modify: `backend/app/services/memory_consistency_v3.py`
- Modify: `backend/runtime/memory-agent/consistency-protocol.mts`
- Modify: `backend/runtime/memory-agent/audit-job-runner.mts`
- Test: `backend/tests/test_memory_consistency_v3_protocol.py`
- Test: `backend/tests/test_memory_consistency_v3_runtime.py`
- Test: new `backend/tests/test_memory_variable_projection.py`
- Test: `backend/tests/test_memory_consistency_v3_protocol.mts`

**Interfaces:**
- `semantic_descriptor(content, source_context, subject_context=None)` exposes an optional host-verified entity type and identifier set.
- `comparison_key(descriptor, source_identity, subject_identity=None)` includes the verified entity identity when present. If no stable identifier is verified, candidate groups are fenced by the linked `subjectMemoryRef`.
- `candidate_page(..., context_version=0)` returns the existing shape for frozen V3 policies. For version 1 it validates linked entity ownership, status, permitted use, validity and approved evidence before emitting subject context.
- `run_comparison()` reads the context version from the frozen policy and supplies it to both submission and candidate projection. The context is included in the existing candidate/snapshot fingerprints.
- TypeScript input types and the V3 prompt describe entity type, verified identifiers, source context, and the same-fact/unrelated/identity-unconfirmed outcomes. Output protocol remains unchanged.

- [ ] Add projection tests for verified form identifier evidence, unsupported identifiers, revoked/unavailable sources, wrong entity type, and no-identifier entity-reference isolation.
- [ ] Add aggregate tests where the same entity and attribute produce a match, where a different entity with the same label is unrelated, and where an ambiguous identity skips without blocking another valid pairing.
- [ ] Add runtime tests proving version 0 batches contain no added context and version 1 batches carry both historical and current context. Verify changed candidate epochs invalidate old progress.
- [ ] Implement historical identifier verification by reopening the entity's own evidence support through existing scoped source authorization. Accept only exact identifier label/value pairs from approved form submissions, or explicit label/value pairs present together in an authorized XLSX text fragment.
- [ ] Derive separate historical comparison groups from verified entity IDs. Never merge distinct IDs or fall back to the value currently under comparison as entity identity.
- [ ] Add the context fields to the TypeScript `ComparisonPair` type and prompt. Continue to validate model result references and coverage with the existing protocol.

## Implementation results

- New V3 jobs freeze context version 1. Older jobs keep their original projection, fingerprints, and provider prompt.
- Current form and XLSX values carry identifier and period evidence when the field or row is unambiguous. Historical candidates recover context from the approved fact source or a linked entity with independently authorized evidence.
- Terminal writes recheck historical candidates inside the owner and SQL transaction. Confirmation requeues a changed snapshot and leaves new conflicts available for confirmation.
- The host settles unambiguous unrelated pairs. The v1 model call returns only one judgment, which the Node runner binds to the issued pair and validates as a V3 page.

## Verification

- 123 focused Python tests and 28 Node 24.18.0 tests passed. The Python run emitted the existing Starlette TestClient deprecation warning.
- The local development entry point returned HTTP 200 for the health check and student shell. Three authenticated form submissions through the Vite proxy used real DeepSeek with isolated synthetic history. The same project matched, a changed name entered confirmation and then passed, and a different project produced zero conflicts.
- The two-row XLSX upload and submission used the production HTTP handlers in ASGI, an isolated storage double, and real DeepSeek. Only the expected project matched.
- Production deployment, browser interaction, live OSS, and automatic extraction followed by another real-model match remain outside the verified results.
