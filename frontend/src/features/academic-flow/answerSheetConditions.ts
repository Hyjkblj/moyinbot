import type {
  AcademicFlowEdge,
  AcademicFlowNode,
  AnswerSheetConfig,
  AnswerSheetQuestion,
  AnswerSheetQuestionCondition,
  StoredAnswerSheetQuestionCondition,
  FormFieldOption,
} from "../../types";
import { previewAnswerSheetRules } from "./answerSheetRules";
import { normalizeFormFields } from "./formFields";

export type AnswerSheetFormConditionSource = {
  fieldId: string;
  fieldLabel: string;
  fieldType: "checkbox" | "radio" | "textarea" | "text";
  nodeId: string;
  nodeTitle: string;
  options: FormFieldOption[];
};

export function isAnswerSheetQuestionCondition(
  condition: StoredAnswerSheetQuestionCondition | undefined,
): condition is AnswerSheetQuestionCondition {
  if (!condition || !["question", "form_field"].includes(condition.source ?? "")) return false;
  const candidate = condition as Partial<AnswerSheetQuestionCondition> & { expression?: string };
  if (candidate.expression !== undefined || typeof candidate.value !== "string"
      || typeof candidate.operator !== "string") return false;
  return candidate.source === "question"
    ? typeof candidate.questionId === "string"
    : typeof candidate.nodeId === "string" && typeof candidate.fieldId === "string";
}

export function getUpstreamAnswerSheetFormSources(
  nodes: AcademicFlowNode[],
  edges: AcademicFlowEdge[],
  targetNodeId: string,
): AnswerSheetFormConditionSource[] {
  const upstreamIds = new Set<string>();
  const pending = [targetNodeId];
  while (pending.length) {
    const target = pending.pop();
    if (!target) continue;
    for (const edge of edges) {
      if (edge.target !== target || upstreamIds.has(edge.source)) continue;
      upstreamIds.add(edge.source);
      pending.push(edge.source);
    }
  }

  return nodes.flatMap((node) => {
    if (node.kind !== "form" || !upstreamIds.has(node.id)) return [];
    return normalizeFormFields(node.infoFields).map((field) => ({
      fieldId: field.id,
      fieldLabel: field.label,
      fieldType: field.type,
      nodeId: node.id,
      nodeTitle: node.title,
      options: [...(field.options ?? []), ...("allowOther" in field && field.allowOther ? [{ id: "other", label: "其他" }] : [])],
    }));
  });
}

export function getVisibleAnswerSheetQuestions(
  config: AnswerSheetConfig,
  answers: Record<string, unknown>,
  formValues: Record<string, Record<string, unknown>> = {},
): AnswerSheetQuestion[] {
  if (config.displayRules) {
    const result = previewAnswerSheetRules(config.displayRules, config.questions, (config.displaySources ?? []).map(form => ({ ...form, infoFields: normalizeFormFields(form.infoFields) })), answers, formValues);
    const ids = new Set(result.visibleIds);
    return config.questions.filter(question => ids.has(question.id));
  }
  const visible: AnswerSheetQuestion[] = [];
  const visibleIds = new Set<string>();
  for (const question of config.questions) {
    if (isAnswerSheetQuestionVisible(question, answers, formValues, visibleIds)) {
      visible.push(question);
      visibleIds.add(question.id);
    }
  }
  return visible;
}

export function isAnswerSheetQuestionVisible(
  question: AnswerSheetQuestion,
  answers: Record<string, unknown>,
  formValues: Record<string, Record<string, unknown>> = {},
  visibleQuestionIds?: Set<string>,
): boolean {
  const condition = question.condition;
  if (!condition) return true;
  if (!isAnswerSheetQuestionCondition(condition)) return true;
  if (condition.source === "question" && visibleQuestionIds
      && !visibleQuestionIds.has(condition.questionId ?? "")) return false;
  const sourceValue = condition.source === "question"
    ? answers[condition.questionId ?? ""]
    : formValues[condition.nodeId ?? ""]?.[condition.fieldId ?? ""];
  return conditionMatches(condition, sourceValue);
}

function conditionMatches(condition: AnswerSheetQuestionCondition, sourceValue: unknown): boolean {
  const scalar = readScalarAnswer(sourceValue);
  const expected = condition.value.trim();
  if (condition.operator === "equals") return scalar === expected;
  if (condition.operator === "not_equals") return scalar !== undefined && scalar !== expected;
  if (condition.operator === "contains") {
    return Array.isArray(scalar) ? scalar.includes(expected)
      : typeof scalar === "string" && scalar.includes(expected);
  }
  if (condition.operator === "not_contains") {
    return Array.isArray(scalar) ? !scalar.includes(expected)
      : typeof scalar === "string" && !scalar.includes(expected);
  }
  return false;
}

function readScalarAnswer(value: unknown): string | string[] | undefined {
  if (typeof value === "string") return value;
  if (!value || typeof value !== "object" || Array.isArray(value)) return undefined;
  const record = value as Record<string, unknown>;
  if (typeof record.selectedOptionId === "string") return record.selectedOptionId;
  if (typeof record.answerMarkdown === "string") return record.answerMarkdown.trim();
  if (Array.isArray(record.selectedOptionIds)) {
    return record.selectedOptionIds.filter((item): item is string => typeof item === "string");
  }
  return undefined;
}
