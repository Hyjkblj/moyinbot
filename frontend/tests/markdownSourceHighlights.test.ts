import assert from "node:assert/strict";
import test from "node:test";

import {
  markdownSourceHighlightSegments,
  type MemoryFieldDescriptor,
} from "../src/features/academic-flow/contentTemplateVariableHighlight.ts";

test("source highlights preserve editable Markdown and only mark variable tokens", () => {
  const source = "通知 {{学生姓名}}，保留 `{{代码}}`。\n\n```md\n{{代码块}}\n```\n未知 {{课程名}}";
  const fields: MemoryFieldDescriptor[] = [
    { key: "identity:name", label: "学生姓名", semanticKeys: ["姓名"] },
  ];

  const segments = markdownSourceHighlightSegments(source, fields);

  assert.equal(segments.map((segment) => segment.text).join(""), source);
  assert.deepEqual(
    segments.filter((segment) => segment.highlight).map((segment) => [segment.text, segment.highlight?.status]),
    [["{{学生姓名}}", "matched"], ["{{课程名}}", "unavailable"]],
  );
});
