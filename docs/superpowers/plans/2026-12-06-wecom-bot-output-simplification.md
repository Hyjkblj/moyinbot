# WeCom Bot Output Simplification Implementation Plan

> **For agentic workers:** Implement the approved design in this document task by task.

**Goal:** Simplify Moyin business replies in WeCom and keep internal identifiers out of visible chat text.

**Architecture:** Keep identifiers in signed API operations and internal state. Render flows, progress, notices, and group-draft status with human-readable names and business facts. Add a signed, exact-scope group-task listing endpoint so status lookup does not require a task UUID.

**Tech Stack:** Python, FastAPI, AstrBot plugin, existing JSON extension-state repository.

**Spec:** `docs/wecom-bot-output-simplification-2026-12-06.md`

## Global Constraints

- Keep channel, adapter, group, and sender checks on group-task lookups.
- Preserve existing command behavior and support previously issued UUID status queries.
- Display confirmed names, states, counts, deadlines, and next actions without internal identifiers.
- Follow `moyin/AGENTS.md`. Do not run tests or use browser automation during implementation. Perform a business-logic and source audit.
- Preserve unrelated existing workspace changes and work on the current branch.

## Review Focus

- A sender from another WeCom account, adapter, or group must not list or read a task.
- A revoked or changed teacher grant must not make its previous tasks visible.
- Multiple recent tasks must be distinguishable by document, class, or creation time without UUIDs.
- A creation request whose outcome is still pending must remain queryable without implying success or inviting duplicate creation.
- Existing flow titles with the generated task suffix must not reveal that suffix in bot replies.

## Files

- `integrations/astrbot_plugin_moyin/main.py` formats command replies and model context.
- `integrations/astrbot_plugin_moyin/actions.py` formats flow titles and business states.
- `integrations/astrbot_plugin_moyin/group_drafts.py` formats group-draft replies and status requests.
- `integrations/astrbot_plugin_moyin/client.py` calls the signed task-list endpoint.
- `integrations/astrbot_plugin_moyin/notification_worker.py` formats proactive notices and their entry points.
- `backend/app/repositories/group_flow_tasks.py` lists tasks within the current grant scope.
- `backend/app/api/routes/bot_group_flows.py` exposes the signed list endpoint.
- Existing tests under `integrations/tests` and `backend/tests` will receive matching assertions. They will not be executed under the repository's current task instructions.
- `integrations/astrbot_plugin_moyin/README.md`, `docs/group-document-draft-usage-2026-11-15.md`, and the approved output-simplification spec will reflect the new chat flow.

## Tasks

### Task 1: Simplify private command and business replies

Update `/moyin flows` and `/moyin status` to show readable flow titles and localized states without flow or instance IDs. Reuse the existing state labels for natural-language summaries and remove the generated eight-character group-task suffix from displayed flow titles. Extend the Moyin context guidance to use names and labels instead of internal identifiers.

Update `test_moyin_commands.py` with assertions that flow and instance IDs are absent while names and states remain.

### Task 2: Add exact-scope group task listing

Add a repository operation that verifies the current grant, filters tasks by all four scope fields, excludes tasks whose grant revision is stale, and returns recent public task summaries in creation-time order. Expose it through signed `GET /api/bot/group-flow-tasks?adapter_id=...&group_id=...`.

Update `test_group_flow_tasks.py` to cover a successful scoped listing and rejection for another sender and group.

### Task 3: Make group-draft replies identifier-free

Add a client method for the signed list endpoint. Recognize `查询建流程` with an optional document or class keyword. Resolve unqualified queries to the most recent task and qualified queries within the current group and sender. Keep UUID queries working for compatibility. Render success, pending, and failure using document/class names, status, and the next action without task IDs, flow IDs, or ID-bearing paths.

Update `test_group_drafts.py` for the no-ID query, legacy UUID compatibility, pending-result wording, and absence of identifiers in visible replies.

### Task 4: Simplify notifications and display-path guidance

Render generated group-flow titles without their internal suffix. Replace ID-bearing flow deep links or `open` commands in proactive messages with the generic student entry or `/moyin flows`, while retaining genuine deadlines and concise filing references.

Update `test_notification_worker.py` for generic entry fallback and identifier-free wording.

### Task 5: Update user-facing documentation and audit outputs

Update plugin and group-draft usage documentation to describe the no-ID status query. Mark the approved scope document as locally implemented only after the source audit. Review all changed business reply paths and related diff for identifier leakage and preserved action guidance. Do not restart an already-running service if the repository launcher would interrupt its JSON owner or conflict with active ports.

**Verification:** Perform the repository-permitted static and business-logic review. Do not claim test-suite or live WeCom acceptance.
