import assert from "node:assert/strict";
import test from "node:test";

import { mergeMemoryPrefilledDraft } from "../src/features/academic-flow/memoryPrefillDraft.ts";

test("merges background memory values without replacing student edits", () => {
  const currentDraft = {
    major: "",
    className: "学生修改的班级",
    note: "学生填写的说明",
  };
  const serverDraft = {
    major: "软件工程",
    className: "软件工程3班",
    note: "服务器旧值",
  };

  const merged = mergeMemoryPrefilledDraft(
    currentDraft,
    serverDraft,
    [
      { id: "major", answerKey: "major" },
      { id: "class", answerKey: "className" },
      { id: "note", answerKey: "note" },
    ],
    ["major", "class", "note"],
    new Set(["className", "note"]),
  );

  assert.deepEqual(merged, {
    major: "软件工程",
    className: "学生修改的班级",
    note: "学生填写的说明",
  });
});

test("merges only fields carrying memory-fill lineage", () => {
  const currentDraft = { major: "", note: "" };
  const serverDraft = { major: "软件工程", note: "不应自动复制" };

  const merged = mergeMemoryPrefilledDraft(
    currentDraft,
    serverDraft,
    [
      { id: "major", answerKey: "major" },
      { id: "note", answerKey: "note" },
    ],
    ["major"],
    new Set(),
  );

  assert.deepEqual(merged, { major: "软件工程", note: "" });
});
