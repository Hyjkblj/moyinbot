import type { AcademicFlowEdge, AcademicFlowNode, AnswerSheetPrivateKey } from "../../types";

import { validateDisplayRules } from "./answerSheetRules";
import { normalizeFormFields } from "./formFields";
import { validateAnswerSheetAuthoring } from "./answerSheet";
import {
  getUpstreamAnswerSheetFormSources,
  isAnswerSheetQuestionCondition,
} from "./answerSheetConditions";

export type AnswerSheetPublishIssue = {
  message: string;
  nodeId: string;
};

export function getAnswerSheetPublishIssue(
  nodes: AcademicFlowNode[],
  answerSheetKeys: Record<string, AnswerSheetPrivateKey>,
  edges: AcademicFlowEdge[] = [],
): AnswerSheetPublishIssue | null {
  for (const node of nodes) {
    if (node.kind !== "answer_sheet") continue;
    const prefix = `答题卡“${node.title || "未命名答题卡"}”`;
    if (!node.answerSheet) {
      return { message: `${prefix}缺少题目配置`, nodeId: node.id };
    }
    const key = answerSheetKeys[node.id];
    if (!key) {
      return { message: `${prefix}缺少标准答案配置`, nodeId: node.id };
    }
    const formSources = getUpstreamAnswerSheetFormSources(nodes, edges, node.id);
    if (node.answerSheet.displayRules) {
      try {
        const upstream = new Set(formSources.map(field => field.nodeId));
        const forms = nodes.filter(n => upstream.has(n.id)).map(n => ({ id: n.id, infoFields: normalizeFormFields(n.infoFields) }));
        validateDisplayRules(node.answerSheet.displayRules, node.answerSheet.questions, forms);
        if (node.answerSheet.questions.some(q => q.condition)) throw new Error("新旧条件不能混用");
        for (const source of node.answerSheet.displaySources ?? []) {
          const actual = forms.find(f => f.id === source.id);
          if (!actual || JSON.stringify(actual.infoFields) !== JSON.stringify(normalizeFormFields(source.infoFields))) {
            throw new Error("上游字段定义已变化，请重新解析题稿或确认规则来源");
          }
        }
      } catch (cause) {
        return { message: prefix + (cause instanceof Error ? cause.message : "显示规则无效"), nodeId: node.id };
      }
    }
    for (const [index, question] of node.answerSheet.questions.entries()) {
      const condition = question.condition;
      if (!isAnswerSheetQuestionCondition(condition) || condition.source !== "form_field") continue;
      const source = formSources.find((field) => (
        field.nodeId === condition.nodeId && field.fieldId === condition.fieldId
      ));
      if (!source) {
        return {
          message: `${prefix}第 ${index + 1} 题引用的信息表字段已失效，请重新选择条件来源`,
          nodeId: node.id,
        };
      }
      if (source.options.length && !source.options.some((option) => option.id === condition.value)) {
        return {
          message: `${prefix}第 ${index + 1} 题引用的信息表选项已失效，请重新设置比较内容`,
          nodeId: node.id,
        };
      }
      const allowedOperators = source.fieldType === "checkbox"
        ? ["contains", "not_contains"]
        : source.fieldType === "radio"
          ? ["equals", "not_equals"]
          : ["equals", "not_equals", "contains", "not_contains"];
      if (!allowedOperators.includes(condition.operator)) {
        return {
          message: `${prefix}第 ${index + 1} 题的条件比较方式与来源字段类型不匹配`,
          nodeId: node.id,
        };
      }
    }
    if (node.answerSheet.gradingPolicy.feedback === "full_after_deadline" && !node.deadlineAt) {
      return {
        message: `${prefix}选择了“截止后显示标准答案”，请先设置截止时间`,
        nodeId: node.id,
      };
    }
    if (node.answerSheet.questions.length && node.answerSheet.questions.every(
      (question) => isAnswerSheetQuestionCondition(question.condition),
    )) {
      return {
        message: `${prefix}至少需要一道始终显示的题目`,
        nodeId: node.id,
      };
    }

    const errors = validateAnswerSheetAuthoring(node.answerSheet, key);
    const orderedErrorIds = [
      ...node.answerSheet.questions.map((question) => question.id),
      "_questions",
      "_policy",
    ];
    const errorId = orderedErrorIds.find((id) => errors[id]?.length);
    if (!errorId) continue;
    const questionIndex = node.answerSheet.questions.findIndex(
      (question) => question.id === errorId,
    );
    const location = questionIndex >= 0 ? `第 ${questionIndex + 1} 题：` : "：";
    return {
      message: `${prefix}${location}${errors[errorId][0]}`,
      nodeId: node.id,
    };
  }
  return null;
}
