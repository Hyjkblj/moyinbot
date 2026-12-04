# CoreAgent Document Workflow Implementation Plan

> **For agentic workers:** Implement tasks in sequence in the current Moyin workspace. CoreAgent sources are beside the Moyin repository. Keep edits to that shared source directory separate from the tracked Moyin changes.

**Goal:** Use a bounded TypeScript CoreAgent job to extract cited workflow requirements from authorized upload evidence, then deterministically compile and save a concise native OA draft.

**Architecture:** Reuse CoreAgent's `inspect_document` and `read_evidence` tools and add a pure `validate_requirement_plan` tool. Moyin launches the bounded Node job, independently validates the result, compiles submission requirements into native OA configuration and reuses the existing signed workspace, draft, teacher review, roster and publish path.

**Tech Stack:** CoreAgent TypeScript, Node 24 ESM, existing DOCX/PDF evidence blocks and OCR, Moyin Python/FastAPI, existing JSON workspace and OA SQLite records.

**Spec:** `docs/superpowers/specs/2026-12-04-teacher-document-flow-coreagent-design.md`

## Global Constraints

- CoreAgent receives only the selected teacher model configuration and evidence references from the current authorized workspace.
- CoreAgent tools cannot save, review, create, update or publish a workflow.
- The existing `schemaVersion: "1.0"` workspace and published/native flow configuration remain readable.
- The host revalidates the complete requirement plan and compiled graph before draft save, review and publish.
- No SQL tables, model-management UI or automatic publication are added.
- No existing saved OA draft, published process or student submission is rewritten.
- Do not access or send data to external servers during local implementation.

## Review Focus

- Invalid, untrusted or omitted evidence refs are rejected before plan use.
- Duplicate action groups with different deadlines, reviewers or outputs are not merged.
- Explicit optional fields remain optional in native form and derived answer schemas.
- Unspecified prose order never creates workflow dependencies.
- Tool limit, timeout, cancellation and malformed final JSON never fall back to LLM-authored native graph JSON.

## Files and Interfaces

- Modify `../agent-harness-core/src/index.ts` to export the new workflow-authoring job, plan parser and tool registration API.
- Create `../agent-harness-core/src/plugins/workflow-authoring/types.ts` for the RequirementPlan and evidence catalog contracts.
- Create `../agent-harness-core/src/plugins/workflow-authoring/requirement-plan.ts` for strict runtime validation.
- Create `../agent-harness-core/src/plugins/workflow-authoring/tools.ts` for `validate_requirement_plan` on a per-job registry.
- Create `../agent-harness-core/src/plugins/workflow-authoring/run-job.ts` for the bounded stateless Agent job reusing document tools.
- No new test suite or browser automation is introduced for this task. Verify CoreAgent by TypeScript build/typecheck and verify the Moyin integration by bounded synthetic business-logic probes and source audit.
- Create `backend/runtime/memory-agent/workflow-authoring-job-runner.mts` as a fixed JSON stdin/stdout entry point importing the packaged Core bundle.
- Add the required compiled CoreAgent JavaScript subset below `backend/runtime/memory-agent/core/` so the shipped Moyin runtime does not depend on an adjacent developer checkout.
- Create `backend/app/services/flow_import_core_agent.py` to validate model configuration, bound JSON/process I/O, timeouts and cancellation, and parse a strict runner receipt.
- Create `backend/app/domain/flow_import_requirements.py` for the host-side RequirementPlan contract, normalization and deterministic compiler.
- Modify `backend/app/services/flow_import_workspace.py` to select the new pipeline for new workspaces, retain the 1.0 signed workspace envelope, project analysis for existing UI fields and maintain legacy generation for existing version-1 workspaces.
- Modify `backend/app/domain/flow_import.py` so form fields accept both explicit boolean values for `required`, while preserving all other native validation.
- Modify `backend/app/repositories/flow_imports.py` to persist RequirementPlan/coverage in existing `authoring_meta_json` and reject review approval when required operations remain uncovered.
- Modify `backend/app/api/routes/flow_imports.py` and `frontend/src/features/academic-flow/flowImportsApi.ts` only if a public pipeline/requirement schema contract is needed. No new endpoints are introduced.
- Modify `frontend/src/features/academic-flow/DocumentFlowImport.tsx` and `DocumentWorkspaceEvidence.tsx` to present actual authoring stage, compiled student actions, source links and blocking issues.
- Update `docs/document-flow-import-usage.md` with the current CoreAgent path and compatibility behavior.

## Implementation Tasks

### Task 1: CoreAgent RequirementPlan tool and runner

- Define the strict plan schema, enums, reference validation and operation-group compatibility checks.
- Register `validate_requirement_plan` beside the existing per-job `inspect_document` and `read_evidence` tools.
- Implement `runWorkflowAuthoringJob` with a fresh bounded registry and ephemeral `SessionStore`. It accepts no SessionSnapshot or persistent session storage, enforces the existing 20-call/96-KiB document budgets, caps the loop at 8 model steps and rejects `max_steps` or non-JSON output.
- Export the runner and plan types from `src/index.ts`.
- Compile CoreAgent and identify only the runtime JavaScript modules needed by the Moyin job runner.

### Task 2: Moyin bounded runner and deterministic compiler

- Add a Node entry point accepting a strict bounded JSON job on stdin and emitting exactly one bounded RequirementPlan receipt on stdout.
- Implement the Python process adapter using the selected authorized model-card settings. Filter environment variables, bound request/response size, cap wall time, propagate task cancellation and suppress secret-bearing stderr.
- Build the host validator and compiler. Group only compatible same-opportunity requirements of the same native action. Preserve all evidence refs. Build explicit dependencies only. Attach teacher review requirements to existing file manual-review configuration.
- Compile only the native kinds supported by current `flow_import.runtime_config`. Return an explicit blocking issue for requirements with no current representation.
- Remove the generated-field `required: const true` restriction and preserve boolean optionality when compiling form schemas.
- Keep the “read notice and download sources” attachment merge as the existing host-side save operation.

### Task 3: Signed workspace and legacy compatibility

- Bind a server-selected `pipelineVersion` into upload-time HMAC workspace claims. Do not trust a browser-edited pipeline selector.
- Run `parse → CoreAgent authoring → deterministic compile → validation` through the existing bounded workspace request flow.
- Sign the host-accepted RequirementPlan after checking the CoreAgent read receipt. Verify the plan before compilation, candidate validation and initial save.
- Keep parsing, token, object hash and browser persistence contracts at workspace `schemaVersion: "1.0"`. Old workspaces without a pipeline claim continue through the legacy analyze/generate path.
- Let an older CoreAgent workspace obtain a plan signature by reanalyzing its existing signed evidence. Match save retries on workspace inputs, plan and candidate.
- Allow candidate-edit validation to validate the edited native candidate without an Agent call or silent overwrite.
- Persist the RequirementPlan, compiler version and source-to-node mapping in existing JSON metadata and expose them only to the owning teacher.
- Enforce unresolved blocking requirements again at saved-draft review/hash approval. Publication still requires explicit teacher approval and the existing active roster.

### Task 4: Teacher result projection and usage documentation

- Make generation status labels and progress reflect the real CoreAgent and compiler stages.
- Show the effective student route and actual submit actions before technical annotations. Show the exact source links for each action and its fields.
- Identify merged evidence, compatible submission groups, unresolved conflicts and unsupported actions without exposing tool arguments or internal traces.
- Update user documentation with the existing design, new requirements workflow, recovery semantics and teacher release controls.

### Task 5: Business audit and local handoff

- Perform the source-level business audit required by Moyin `AGENTS.md` without starting a real model call, sending documents externally or using browser automation.
- Audit Core-to-runner JSON bounds, workspace HMAC compatibility, final native graph, draft idempotency, teacher-review hash and explicit-publish boundaries.
- Compare the packaged JavaScript with the existing CoreAgent build. The user owns the end-to-end acceptance using the teacher entry, model card and OSS. The final code pass uses static source and diff review.

## Completion Criteria

- CoreAgent source exports a workflow-authoring job with only two authorized read tools and one pure plan validator.
- A bounded job yields an independently validated RequirementPlan or a safe retryable failure.
- The host compiler merges only compatible repeat operations, preserves optional fields and evidence, and compiles no unrepresented behavior.
- New generated drafts reuse current OA persistence and review enforcement, while legacy draft records remain readable.
- The packaged runtime matches the CoreAgent build. The design and teacher instructions describe the implemented workflow and its acceptance boundary.
