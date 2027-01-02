# Notification Direct Task Links Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Open a notified task directly, preserving its destination across login.

**Architecture:** Notification responses include one task target; the AstrBot renderer retains only that allow-listed target. The unified workspace enters a published flow after authentication and then navigates to the resulting runtime instance.

**Tech Stack:** FastAPI, Python AstrBot plugin, React/TypeScript.

**Spec:** `docs/superpowers/specs/2027-01-02-notification-direct-task-links-design.md`

## Global Constraints

- Keep notification links as navigation targets; do not store personal SSO tokens in durable events.
- Preserve receiver assignment, user-generation, and instance authorization checks in existing backend APIs.
- Do not expand scope to mobile behavior.
- No tests or browser checks are run during this change; perform source and diff review only.

## Review Focus

- Malformed task identifiers: only bounded alphanumeric, underscore, or hyphen identifiers reach the client.
- Extra or hostile query parameters: the plugin keeps only one allow-listed target.
- Existing-instance notification: the direct runtime route must take precedence over a flow-entry target.
- Login needed: the same-origin `next` destination must retain `openFlow` until authentication completes.
- Assignment revoked or stale: task entry must fail through the existing API and show a return path.

---

### Task 1: Build task-specific notification links

**Files:**
- Modify: `backend/app/api/routes/bot.py`
- Modify: `integrations/astrbot_plugin_moyin/notification_worker.py`
- Test: `backend/tests/test_personal_filling_notifications.py`
- Test: `integrations/tests/test_notification_worker.py`

- [x] Generate `instanceId` for existing-instance events and `openFlow` for published-flow events.
- [x] Keep the canonical workspace path and strip every unrelated query parameter in the plugin renderer.
- [x] Add coverage for direct targets, instance precedence, and discarded query parameters.

### Task 2: Preserve and open the target after login

**Files:**
- Modify: `frontend/src/App.tsx`

- [x] After authenticated workspace restore, call `workflowApi.enterFlow(openFlow)` once for the active user generation.
- [x] Replace `openFlow` with the returned `instanceId` and render the runtime route.
- [x] Show an access/entry error with a route back to received tasks if entry fails.

### Task 3: Review the change

**Files:**
- Review: the files above and this plan/spec.

- [x] Inspect the final diff for login-return, task-target filtering, and authorization behavior.
- [x] Run `git diff --check` only; do not run tests or browser checks.
