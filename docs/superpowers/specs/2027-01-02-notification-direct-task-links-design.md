# Notification Direct Task Links

## Intent

Let a recipient open a task notification directly into the assigned task. If the recipient needs to sign in, keep the task destination through login and open it immediately afterward.

## Goals and constraints

- Published-task links carry a flow target; existing-instance notifications carry the current instance target.
- Task entry and instance reads continue through the current authenticated APIs, which enforce the receiver assignment and user generation.
- Durable notifications contain no personal SSO token. This link is a navigation target, not an authorization grant.
- Invalid or revoked targets show a clear failure and a route back to the receiver's task list.
- Mobile layout and behavior are out of scope.

## Approaches

- **Pass a task target and enter it after login (chosen):** keep the existing login and authenticated task-entry path; no eager instance creation and no credential in the message.
- **Create instances when publishing:** gives a concrete instance URL, but creates business records before the receiver opens the task and changes the existing lazy-entry behavior.
- **Put a recipient SSO token in each notification:** could reduce login steps, but adds bearer credentials to durable events and message previews. It is not needed to preserve the task destination through normal login.

## Design

The backend builds a canonical receiver-workspace URL with either `openFlow` or `instanceId`. The AstrBot renderer preserves only one validated target parameter and discards the rest of the supplied URL path and query. The workspace auto-enters `openFlow` for the authenticated account, then replaces it with the returned `instanceId`. Existing `instanceId` links open the runtime page directly. The existing login redirect keeps the complete same-origin workspace destination, so login returns to the requested task.

## Remaining calls

Use the current flow-entry API for newly published tasks and rely on its idempotent assignment-scoped instance behavior. A failed entry stays on a clear error page with a link back to assigned tasks.
