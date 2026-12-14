import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";

import { previewAnswerSheetRules, validateDisplayRules } from "../src/features/academic-flow/answerSheetRules.ts";

const fixture = JSON.parse(readFileSync(
  new URL("../../backend/tests/fixtures/answer_sheet_rules_v1.json", import.meta.url), "utf8",
));
const { questions, forms, rules } = fixture;

for (const sample of fixture.cases) {
  test(sample.name, () => {
    const answers = structuredClone(sample.answers);
    const result = previewAnswerSheetRules(
      { ...rules, visibleWhen: sample.conditions ?? rules.visibleWhen },
      questions, forms, answers, sample.approved,
    );
    assert.deepEqual(result.states, sample.states);
    assert.deepEqual(result.visibleIds, sample.visible);
    assert.deepEqual(result.answers, Object.fromEntries(
      sample.kept.map((id: string) => [id, sample.answers[id]]),
    ));
    assert.deepEqual(answers, sample.answers);
  });
}

test("前题改回原选项时按上次裁剪后的答案重算", () => {
  const [first, changed] = fixture.cases;
  const before = previewAnswerSheetRules(rules, questions, forms, first.answers, first.approved);
  const hidden = previewAnswerSheetRules(rules, questions, forms,
    { ...before.answers, q1: changed.answers.q1 }, first.approved);
  const restored = previewAnswerSheetRules(rules, questions, forms,
    { ...hidden.answers, q1: first.answers.q1 }, first.approved);
  assert.deepEqual(restored.visibleIds, ["q1", "q2"]);
  assert.deepEqual(restored.answers, { q1: first.answers.q1 });
});

test("引用失效或协议失配时停止预览", () => {
  assert.throws(() => previewAnswerSheetRules(
    { ...rules, conditionVersion: 2 } as typeof rules, questions, forms, {}, {},
  ), /版本/);
  assert.throws(() => previewAnswerSheetRules(
    rules, questions.toReversed(), forms, {}, {},
  ), /前序/);
  assert.throws(() => previewAnswerSheetRules(rules, questions, [], {}, {}), /字段/);
  assert.throws(() => previewAnswerSheetRules(rules, questions.slice(0, 2), forms, {}, {}), /目标/);
});

test("发布前拒绝失效来源、后序引用、全条件和失效选项", () => {
  validateDisplayRules(rules, questions, forms);
  const change = (tree: unknown) => ({ conditionVersion: 1 as const, visibleWhen: { q2: tree } });
  assert.throws(() => validateDisplayRules(change({ source: { kind: "question", questionId: "q3" }, operator: "is_answered" }) as typeof rules, questions, forms));
  assert.throws(() => validateDisplayRules(change({ source: { kind: "question", questionId: "q1" }, operator: "equals", value: "missing" }) as typeof rules, questions, forms));
  assert.throws(() => validateDisplayRules({ conditionVersion: 1, visibleWhen: {
    q1: rules.visibleWhen.q2, q2: rules.visibleWhen.q2, q3: rules.visibleWhen.q2,
  } }, questions, forms));
  assert.throws(() => validateDisplayRules(rules, questions, []));
});

test("旧版多空题的存在判断需完成所有空", () => {
  const questions = [
    { id: "q1", type: "fill_blank" as const, blanks: [{ id: "a" }, { id: "b" }] },
    { id: "q2", type: "fill_blank" as const },
  ];
  const rules = { conditionVersion: 1 as const, visibleWhen: {
    q2: { source: { kind: "question" as const, questionId: "q1" }, operator: "is_answered" as const },
  } };
  assert.deepEqual(previewAnswerSheetRules(rules, questions, [], { q1: { blankValues: { a: "1" } } }, {}).visibleIds, ["q1"]);
  assert.deepEqual(previewAnswerSheetRules(rules, questions, [], { q1: { blankValues: { a: "1", b: "2" } } }, {}).visibleIds, ["q1", "q2"]);
});
