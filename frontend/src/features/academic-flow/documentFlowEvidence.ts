import type { FlowImport } from "./flowImportsApi";

export function getDocumentReviewDetails(task: FlowImport) {
  const planById = new Map((task.requirementPlan?.requirements ?? []).map(item => [item.id, item]));
  const issues = task.requirementReviewIssues ?? task.requirementCoverage?.issues ?? [];
  const blocking = issues.map(issue => {
    const affected = issue.requirementIds.map(id => planById.get(id)).filter(item => item !== undefined);
    return {
      ...issue,
      titles: affected.map(item => item.title),
      details: affected.flatMap(item => item.action === "unsupported" && item.question ? [item.question] : []),
      evidenceRefs: [...new Set(affected.flatMap(item => [
        ...item.evidenceRefs,
        ...item.fields.flatMap(field => field.evidenceRefs),
        ...item.materials.flatMap(material => material.evidenceRefs),
        ...item.branchOptions.flatMap(option => option.evidenceRefs),
      ]))],
    };
  });
  const blockingMessages = new Set(blocking.flatMap(issue => [issue.message, ...issue.details]));
  const warnings = [...new Set([
    ...(task.extraction?.blocks?.some(block => block.extractionMethod === "ocr")
      ? ["部分正文由本地 OCR 识别，请对照原文核对数字、日期和表格。"] : []),
    ...(task.validation?.warnings ?? []),
    ...(task.analysis?.questions ?? []),
    ...(task.candidate?.questions ?? []),
  ])].filter(message => !blockingMessages.has(message));
  return { planById, blocking, warnings };
}
