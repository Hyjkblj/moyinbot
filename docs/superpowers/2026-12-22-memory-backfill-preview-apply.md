# Historical Memory Backfill Preview and Apply

## Scope

Historical extraction is split into a read-only plan and an explicit apply operation. The periodic extension worker may create or reuse a preview plan, but it does not advance a cursor and does not enqueue MemoryAgent jobs.

## Behavior

- A student backfill run is identified by subject and cutoff. Repeating the same cutoff reuses the same run.
- Preview discovery reads a page without changing run progress.
- Apply is the only operation that creates jobs and advances the run cursor.
- Job and operation IDs are deterministic for a run and flow instance, so retries do not duplicate work.
- A preview run cannot enqueue extraction.
- Unified `task.completed` events have an independent preview/apply plan. Apply revalidates each source through the normal MemoryAgent session loader, so revoked or stale events are skipped.

## Verification

The historical backfill regression covers stable plans, read-only preview behavior, explicit apply, deterministic retry behavior, and periodic discovery not advancing progress. The real Core/owner worker integration remains the source of truth for model-free extraction execution and is run separately with the deterministic provider fixture.
