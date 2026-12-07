import assert from "node:assert/strict";
import test from "node:test";

import {
  findContentTemplateVariableHighlights,
  type MemoryFieldDescriptor,
} from "../src/features/academic-flow/contentTemplateVariableHighlight.ts";

const fields: MemoryFieldDescriptor[] = [
  { key: "major", label: "所学专业", semanticKeys: ["专业", "专业名称"] },
  { key: "advisor", label: "指导教师姓名", semanticKeys: ["导师", "指导老师"] },
];

test("matches a template variable to a semantic memory field without exact naming", () => {
  const result = findContentTemplateVariableHighlights(
    "专业：{{专业名称}}\n导师：{{导师}}",
    fields,
  );

  assert.deepEqual(result.map((item) => item.status), ["matched", "matched"]);
  assert.equal(result[0]?.matchedField?.key, "major");
  assert.equal(result[1]?.matchedField?.key, "advisor");
});

test("reports ambiguity and missing fields without exposing values", () => {
  const result = findContentTemplateVariableHighlights(
    "{{导师}} {{课程}}",
    [
      { key: "advisor-1", label: "导师", semanticKeys: ["指导教师"] },
      { key: "advisor-2", label: "项目导师", semanticKeys: ["导师"] },
    ],
  );

  assert.deepEqual(result.map((item) => item.status), ["ambiguous", "unavailable"]);
  assert.equal(result[0]?.candidates.length, 2);
  assert.equal(result[0]?.matchedField, undefined);
});

test("keeps Markdown and code braces outside variable spans", () => {
  const result = findContentTemplateVariableHighlights(
    "`{{代码}}`\n正文 {{姓名 | default(\"同学\")}}",
    [{ key: "name", label: "学生姓名", semanticKeys: ["姓名"] }],
  );

  assert.equal(result.length, 1);
  assert.equal(result[0]?.name, "姓名");
  assert.equal(result[0]?.start, "`{{代码}}`\n正文 ".length);
});
