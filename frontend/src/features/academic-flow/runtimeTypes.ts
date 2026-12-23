import type { AcademicFlowEdge, AcademicFlowNode, AnswerSheetGrade } from "../../types";

export type PublishedFlow = {
  configHash: string;
  flowId: string;
  flowVersionId: string;
  versionNo: number;
};

export type RevisionImpactSource = {
  addedNodeIds: string[];
  affectedStudentCount: number;
  changedNodeIds: string[];
  invalidatedNodeIds: string[];
  predecessorChangedNodeIds: string[];
  status: "disabled" | "published";
  versionId: string;
  versionNo: number;
};

export type RevisionImpact = {
  hasChanges: boolean;
  addedNodeIds: string[];
  affectedStudentCount: number;
  changedNodeIds: string[];
  currentVersionId: string | null;
  currentVersionNo: number | null;
  draftConfigHash: string;
  invalidatedNodeIds: string[];
  nextVersionNo: number;
  predecessorChangedNodeIds: string[];
  sourceVersionImpacts: RevisionImpactSource[];
};

export type RuntimeNodeStatus =
  | "skipped"
  | "approved"
  | "audit_error"
  | "available"
  | "draft"
  | "expired"
  | "locked"
  | "rejected"
  | "reviewing"
  | "scheduled"
  | "submitted";

export type RuntimeNodeTemplate = {
  assetId: string;
  contentType: string;
  originalName: string;
  sizeBytes: number;
};

export type RuntimeScanFile = {
  contentType: string;
  fileId: string;
  order: number;
  originalName: string;
  pageCount: number;
  sizeBytes: number;
};

export type MemoryAuditField = {
  locator: { fieldId?: string; fileId?: string; sheet?: string; cell?: string; headerCell?: string; part?: number;
    format?: string; page?: number; block?: number; row?: number; column?: number; line?: number; textStart?: number; textEnd?: number };
  excerpt?: string;
  label: string;
  status: "matched" | "no_comparable" | "unaligned" | "conflict" | "confirmed" | "reviewing";
};

export const memoryAuditLabels: Record<MemoryAuditField["status"], string> = {
  matched: "一致", no_comparable: "无可比记忆", unaligned: "未能对齐",
  conflict: "待确认", confirmed: "已确认", reviewing: "审核中",
};

export type RuntimeNodeAudit = {
  fieldResults?: MemoryAuditField[];
  consistencyOutcome?: "pending" | "inconclusive" | "incomplete" | "conflict" | "step_passed" | "passed" | null;
  attemptCount: number;
  canRetry: boolean;
  details: Record<string, unknown> | null;
  reason: string | null;
  status: RuntimeNodeStatus;
  protocolVersion?: number;
  processingState?: string | null;
  confirmation?: {
    submissionId: string;
    targetFingerprint: string;
    conflictFingerprint: string;
    items: { itemRef: string; locator: { fieldId?: string; sheet?: string; cell?: string } }[];
  } | null;
};

export type MemoryFillItem = {
  itemRef: string;
  fieldId: string;
  fieldLabel: string;
  value: string | number | boolean | {
    selectedOptionId?: string;
    selectedOptionIds?: string[];
    otherText?: string | null;
  };
  sheetName?: string;
  cellAddress?: string;
  memoryStatus: "active" | "proposed";
  sourceDescription: string;
};

export type MemoryFillPreviewPayload = {
  fillPlanRef: string;
  draftRevision: number;
  items: MemoryFillItem[];
};

export type MemoryFillPreviewResponse = {
  operationId: string;
  status: "queued" | "running" | "ready" | "empty" | "failed" | "cancelled" | "applied" | "expired";
  preview?: MemoryFillPreviewPayload;
  // The current service returns these fields at the top level. Keep them
  // optional so clients can consume the nested contract as it rolls out.
  fillPlanRef?: string;
  draftRevision?: number;
  items?: MemoryFillItem[];
};

export type MemoryFillApplyReceipt = {
  operationId: string;
  status: "applied" | "processing" | "failed" | "cancelled";
  draftRevision?: number;
  fieldIds?: string[];
  fileId?: string;
  sha256?: string;
  artifactRef?: string;
};

export type RuntimeAuditHistoryEntry = {
  id: string;
  attemptNo: number;
  scriptName: string;
  score?: number;
  stepIndex?: number;
  passed: boolean;
  reason: string;
  reviewedAt: string | null;
};

export type ExcelMemoryState = {
  status: "queued" | "running" | "ready" | "empty" | "failed";
  originalDownloaded: boolean;
  copy: {
    fileId: string; fileName: string; sizeBytes: number; downloaded: boolean; confirmed: boolean;
    memoryHeaders?: { sheet: string; headerCell: string; label: string; detail: string; title?: string }[];
  } | null;
};

export type RuntimeNodeInstance = {
  automaticExcelMemory?: boolean;
  auditHistory?: RuntimeAuditHistoryEntry[];
  reviewTimeline?: { attemptNo: number; steps: {
    index: number; kind: string; status: string; audit: RuntimeAuditHistoryEntry | null;
    annotations: { id: string; remark: string; publishedAt: string; files: ManualFeedbackFile[]; passed?: boolean; corrected?: boolean }[];
  }[] }[];
  reviewStage?: "ai" | "manual" | null;
  approvedAt: string | null;
  feedback?: ManualFeedback[];
  sourceReviews?: ManualSourceReview[];
  manualReview?: { remark: string; reviewedAt: string } | null;
  audit: RuntimeNodeAudit | null;
  attemptNo: number;
  attemptsRemaining: number | null;
  requiresResubmission?: boolean;
  progressResetReason?: string | null;
  draft: Record<string, unknown>;
  draftRevision?: number;
  memoryPrefillStatus?: "queued" | "running" | "completed" | "failed" | null;
  draftMemoryFill?: { fieldId: string; status: "active" | "proposed"; sourceDescription: string }[];
  submissionMemoryFill?: RuntimeNodeInstance["draftMemoryFill"];
  draftMemoryFileSources?: {
    fieldId: string;
    fieldLabel: string;
    sheetName: string;
    cellAddress: string;
    status: "active" | "proposed";
    sourceDescription: string;
  }[];
  effectiveDeadline: string | null;
  effectiveStartAt: string | null;
  id: string;
  answerSheetVisibleIds?: string[];
  gradeUnavailableReason?: string | null;
  grade: AnswerSheetGrade | null;
  nodeKey: string;
  status: RuntimeNodeStatus;
  submission: Record<string, unknown>;
  submittedAt: string | null;
  template: RuntimeNodeTemplate | null;
  templateDownloaded: boolean;
};

export type RuntimeFlowInstance = {
  config: { edges: AcademicFlowEdge[]; nodes: AcademicFlowNode[]; personalizedDescription?: boolean };
  description: string;
  flowId: string;
  flowVersionId: string;
  id: string;
  name: string;
  nodeInstances: RuntimeNodeInstance[];
  status: "completed" | "in_progress";
  student: { name: string; studentNo: string };
};

export type WorkflowProgressStudent = {
  approvedCount: number;
  expiredCount: number;
  instanceId: string | null;
  lastActiveAt: string | null;
  name: string;
  nodes: WorkflowProgressNode[];
  rosterId: number;
  status: "completed" | "in_progress" | "not_entered";
  studentNo: string;
  totalCount: number;
};

export type WorkflowProgressNode = {
  effectiveDeadline: string | null;
  globalDeadline: string | null;
  nodeKey: string;
  nodeInstanceId: string;
  overrideDeadline: string | null;
  status: RuntimeNodeStatus;
  title: string;
};

export type TeacherSubmissionDetail = {
  answerSheetGrade: AnswerSheetGrade | null;
  attemptNo: number;
  auditJobStatus: "failed" | "pending" | "running" | "succeeded" | null;
  canManualApprove: boolean;
  mode: "answer_sheet" | "pass_fail" | "score" | null;
  nodeInstanceId: string;
  nodeTitle: string;
  passed: boolean | null;
  reason: string | null;
  reviewSource: "ai" | "manual" | null;
  scans: Array<RuntimeScanFile & { url: string }>;
  score: number | null;
  status: RuntimeNodeStatus;
  student: { name: string; studentNo: string };
  submissionId: string | null;
  submission: Record<string, unknown>;
  threshold: number | null;
};

export type WorkflowProgress = {
  flowVersionId: string;
  name: string;
  students: WorkflowProgressStudent[];
};

export type ManualReviewStudent = {
  canReview?: boolean;
  canAmend?: boolean;
  id: number;
  name: string;
  studentNo: string;
  nodeInstanceId: string | null;
  status: RuntimeNodeStatus;
};
export type ManualReviewQueue = {
  title: string;
  requirement: string;
  students: ManualReviewStudent[];
};
export type ManualSourceReview = { nodeKey: string; title: string; approved: boolean; rejected: boolean; remark: string; reviewedAt: string | null };
export type ManualFeedbackFile = { id: string; sourceFileId: string; sourceNodeKey: string | null; sourceName: string; name: string; sizeBytes: number };
export type ManualFeedback = { id: string; remark: string; publishedAt: string; historical: boolean; files: ManualFeedbackFile[] };
export type ManualFeedbackDraft = { revision: number; remark: string; files: ManualFeedbackFile[] };
export type ManualReviewDetail = {
  previewFiles: Array<{ id: string; original_name: string; size_bytes: number; content_version?: string }>;
  referenceFiles?: Array<{ id: string; label: string; original_name: string; url: string }>;
  canReview?: boolean;
  canAmend?: boolean;
  sourceReviews: ManualSourceReview[];
  feedbackDraft: ManualFeedbackDraft;
  feedback: ManualFeedback[];
  nodeInstanceId: string;
  title: string;
  requirement: string;
  student: { name: string; studentNo: string };
  status: RuntimeNodeStatus;
  evidenceHash: string;
  priorAiResults?: Array<{ step: number; scriptName: string; passed: boolean; reason: string }>;
  sources: Array<{
    nodeKey: string;
    title: string;
    kind: AcademicFlowNode["kind"];
    requirement: string;
    infoFields: AcademicFlowNode["infoFields"];
    answerSheet: AcademicFlowNode["answerSheet"] | null;
    status: RuntimeNodeStatus;
    submissionId: string | null;
    submittedAt: string | null;
    submission: Record<string, unknown>;
    audit: { passed?: boolean; reason?: string; details?: Record<string, unknown> } | null;
    auditParams: Record<string, unknown>;
    answerSheetVisibleIds?: string[];
  gradeUnavailableReason?: string | null;
  grade: AnswerSheetGrade | null;
    manualReview: { remark: string; reviewedAt: string } | null;
    files: Array<{ id: string; original_name: string; size_bytes: number; url: string }>;
  }>;
  history: Array<{ id: string; remark: string; reviewedAt: string; teacherName: string; passed?: boolean }>;
};

export type ExportJob = {
  id: string;
  versionId: string;
  flowName: string;
  status: "pending" | "running" | "completed" | "failed" | "expired";
  error: string | null;
  filename: string | null;
  createdAt: string;
  finishedAt: string | null;
  expiresAt: string | null;
  seen: boolean;
};
