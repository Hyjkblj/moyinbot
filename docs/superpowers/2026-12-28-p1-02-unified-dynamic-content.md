# P1-02: dynamic content for canonical user receivers

## Goal

Allow a currently authorized unified receiver to receive personalized dynamic workflow content from that user's approved, evidence-backed memories even when the workflow instance has no legacy `student_account_id`. A user's role in another account table must not determine whether personalization is available.

## Boundaries

- Resolve the owner from the server-issued `userId + userGeneration` pair and verify the active bound roster assignment on each read and worker claim/finish.
- Keep published version, flow status, target-node visibility, source hash, memory revision, evidence digests, and approved submission checks.
- Continue rejecting preview-token requests. Never return raw candidate values or model inputs to the browser.
- Preserve the legacy student-account path and its existing persisted job format.
- Do not call a real model or alter task submissions.

## Implementation

1. Add a user-pair source accessor for active unified assignments and current receiver identity.
2. Let dynamic-content jobs persist either a legacy account identity or a canonical user pair, and re-resolve the matching identity before capture, freshness checks, and completion.
3. For a canonical user without a legacy student account, read only the already-supported unified task memory projection; do not infer an account ID or use another user's legacy sources.
4. Preserve default-template fallback when no valid candidate exists or the bounded worker cannot render.
5. Update the audit status to record this completed slice and the remaining P1-02 fill/consistency gaps.

## Implementation record

- Added a source accessor bound to the current receiver pair, assignment, published flow, and visible target node.
- Dynamic rendering jobs created for a unified receiver without a matching student FK now carry the canonical user-generation pair and are re-resolved at worker claim and completion. Their candidate set comes only from the existing verified unified-task memory projection.
- Receivers with a valid matching legacy student anchor continue through the original account-backed path. Teacher preview remains blocked at the route boundary; empty or ineligible memory still uses the published template fallback.
- Product tests and runtime/model checks were not run per `AGENTS.md`; only code-path and authorization review plus diff validation were performed.

## Validation

The repository's `AGENTS.md` directs code work to use business-logic audit only during implementation and not run tests. Validate changed call paths, identity fences, queue transitions, and `git diff --check`; do not run models, browser checks, or deployment.
