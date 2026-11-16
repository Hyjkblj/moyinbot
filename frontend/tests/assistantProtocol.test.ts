import assert from "node:assert/strict";
import test from "node:test";
import { assistantHistory, isAssistantActionAllowed, type AssistantAction, type AssistantReply } from "../src/features/academic-flow/assistantProtocol.ts";

const action = (kind: AssistantAction["kind"], rest: Partial<AssistantAction> = {}): AssistantAction => ({ id: "a", label: "打开", kind, ...rest });
const reply = (answer: string): AssistantReply => ({ requestId: "r", contextKey: "c", asOf: "2026-11-16", answer, facts: [], citations: [], actions: [], degraded: false });

test("student actions are limited to this node and its fields", () => {
  const scope = { kind: "student_node" as const, nodeInstanceId: "own-node", fieldIds: ["count"] };
  assert.equal(isAssistantActionAllowed(action("locate_field", { fieldId: "count" }), scope), true);
  assert.equal(isAssistantActionAllowed(action("locate_field", { fieldId: "other" }), scope), false);
  assert.equal(isAssistantActionAllowed(action("open_review_detail", { nodeInstanceId: "own-node" }), scope), true);
  assert.equal(isAssistantActionAllowed(action("open_review_detail", { nodeInstanceId: "another-node" }), scope), false);
  assert.equal(isAssistantActionAllowed(action("open_flow", { flowId: "own" }), scope), false);
  assert.equal(isAssistantActionAllowed(action("open_student_flow", { flowId: "unregistered-flow" }), scope), false);
  assert.equal(isAssistantActionAllowed(action("open_review_detail"), { kind: "student_node" }), false);
});

test("teacher navigation rejects different flows, versions and unregistered review nodes", () => {
  const scope = { kind: "teacher_flow" as const, flowId: "own", versionId: "v1", reviewNodeKeys: ["manual"] };
  assert.equal(isAssistantActionAllowed(action("open_flow", { flowId: "own" }), scope), true);
  assert.equal(isAssistantActionAllowed(action("open_flow", { flowId: "foreign" }), scope), false);
  assert.equal(isAssistantActionAllowed(action("open_review_queue", { versionId: "v1", nodeKey: "manual" }), scope), true);
  assert.equal(isAssistantActionAllowed(action("open_review_queue", { versionId: "v2", nodeKey: "manual" }), scope), false);
  assert.equal(isAssistantActionAllowed(action("open_review_queue", { versionId: "v1", nodeKey: "unknown" }), scope), false);
  assert.equal(isAssistantActionAllowed(action("open_export_tasks"), scope), true);
  assert.equal(isAssistantActionAllowed(action("open_flow"), { kind: "teacher_flow" }), false);
  assert.equal(isAssistantActionAllowed(action("locate_field", { fieldId: "count" }), scope), false);
});

test("export chat only returns to the teacher export list", () => {
  assert.equal(isAssistantActionAllowed(action("open_export_tasks"), { kind: "teacher_export" }), true);
  assert.equal(isAssistantActionAllowed(action("open_flow", { flowId: "own" }), { kind: "teacher_export" }), false);
});

test("general chat cannot offer business navigation or actions", () => {
  for (const kind of ["locate_field", "open_student_flow", "open_review_detail", "open_flow", "open_review_queue", "open_export_tasks"] as const) {
    assert.equal(isAssistantActionAllowed(action(kind, {
      flowId: "own", versionId: "v1", nodeInstanceId: "own-node", fieldId: "count", nodeKey: "manual",
    }), { kind: "general" }), false);
  }
});

test("history keeps at most four complete pairs in chronological order", () => {
  const turns = Array.from({ length: 7 }, (_, i) => ({ message: `q${i}`, reply: reply(`a${i}`) }));
  const history = assistantHistory(turns);
  assert.equal(history.length, 8);
  assert.deepEqual(history.slice(0, 2), [{ role: "user", content: "q3" }, { role: "assistant", content: "a3" }]);
  assert.equal(history.at(-1)?.content, "a6");
});

test("history bounds long model text and never includes server facts or actions", () => {
  const data = assistantHistory(Array.from({ length: 4 }, () => ({ message: "q".repeat(2_000), reply: reply("a".repeat(4_000)) })));
  assert.equal(data.length, 4);
  assert.ok(data.every((item) => item.content.length <= 2_000));
  assert.ok(data.reduce((total, item) => total + item.content.length, 0) <= 8_000);
  assert.ok(data.every((item) => Object.keys(item).sort().join(",") === "content,role"));
});
