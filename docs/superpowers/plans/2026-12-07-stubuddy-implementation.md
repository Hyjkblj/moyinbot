# StuBuddy implementation plan

The user approved scheme B. Implement inline on the current branch. Preserve existing workspace edits. The repository requires two checkpoint commits, no intermediate commits, no test suites or browser plugins during implementation, and a local restart through `deploy/run_dev.sh`.

## Deliverables

- [x] Student tabs become 通知 / StuBuddy with compatible saved ordering. Teacher tabs retain their existing behavior.
- [x] Add authenticated conversation endpoints backed by the existing JSON owner. Restore the current conversation after reload, keep 24 turns, and support new conversation and clear.
- [x] Check owner, conversation revision, request fingerprint and a bounded pending lease. Revalidate business and personal data before returning related replies.
- [x] Capture `stubuddy_chat` user events and assistant generation receipts atomically with completed turns. Use Session event envelopes, episode boundaries and source watermarks. Provide a capture switch and filter sensitive messages before extraction.
- [x] Extend MemoryAgent discovery, reading, evidence verification and deletion fences. Clear revokes unconfirmed sources and preserves the evidence required by confirmed memories.
- [x] Hide StuBuddy citations while retaining server checks and business facts. Replace stale historical answers and use placeholders for prior business or memory answers in model history.

## Implementation choices

StuBuddy login depends on the Moyin student account and its generation. The owner journal and checkpoint store the conversation and Session records in one transaction. Each student can retain up to 64 source episodes with 32 captured turns per episode. Conversation remains available at capacity and the UI reports the limit. Capture defaults on and has a visible off switch. Clear revokes unconfirmed sources and pending extraction for the current conversation. New conversation closes the previous episode for extraction. Private erasure fences prior web records using the existing independent privacy ledger.

## Verification boundaries

Verify Python compilation, Ruff name and import checks, Node syntax, TypeScript, and a frontend build. Restart through `deploy/run_dev.sh` and check health, the student entry point, anonymous rejection and preview rejection. Authenticated student interaction, external model responses, and end-to-end extraction require separate acceptance.

Python compilation and selected Ruff checks passed for 12 backend files. Node 24.18.0 syntax checks, TypeScript no-emit and the 745-module Vite build passed. Vite reported its large-chunk warning. After `deploy/run_dev.sh`, `/api/health` returned `{"status":"ok"}` and `/student` returned 200. The conversation and control endpoints returned 401 for anonymous requests, and conversation rejected the preview header with 403. Private responses used `Cache-Control: no-store`.

Committed implementation as `919f5a0` (`feat: unify student assistant as StuBuddy`). The real-model, authenticated-student and MemoryAgent end-to-end paths still need corresponding runtime evidence.
