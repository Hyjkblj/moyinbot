import { request, type ServerFlow } from "./api";

export const importStatusLabels: Record<string, string> = {
  UPLOADED: "等待解析", PARSING: "解析文档", ANALYZING: "AI 业务分析", GENERATING: "组装流程",
  VALIDATING: "校验流程", PENDING_REVIEW: "待人工微调审核", APPROVED: "审核已通过",
  REJECTED: "已驳回", PUBLISHING: "正在发布", PUBLISHED: "已发布",
  PARSING_FAILED: "解析失败", ANALYZING_FAILED: "分析失败", GENERATING_FAILED: "生成失败",
  VALIDATING_FAILED: "校验失败", PUBLISHING_FAILED: "发布失败",
};
export const processingImportStates = new Set(["UPLOADED", "PARSING", "ANALYZING", "GENERATING", "VALIDATING", "PUBLISHING"]);
export const planReanalyzeCode = "REQUIREMENT_PLAN_REANALYZE";

export type EvidenceBlock = {
  blockId: string; documentId: string; type: string; text: string;
  page: number | null; locator: string | null; textHash: string;
  extractionMethod?: "text" | "ocr"; confidence?: number;
};
export type RequirementPlan = {
  schemaVersion: "2.0";
  title: string;
  summary: string;
  requirements: Array<{
    id: string;
    actor: "student" | "teacher";
    action: "instruction" | "submit_form" | "upload_file" | "teacher_review" | "manual_choice" | "unsupported";
    title: string;
    deliverable: string;
    submissionGroupId: string | null;
    fields: Array<{ id: string; label: string; type: "text" | "textarea" | "radio" | "checkbox"; required: boolean; options: Array<{ id: string; label: string }>; evidenceRefs: string[] }>;
    materials: Array<{ label: string; formats: string[]; evidenceRefs: string[] }>;
    deadlineText: string | null;
    dependsOn: string[];
    targetRequirementIds: string[];
    branchOptions: Array<{ id: string; label: string; targetRequirementIds: string[]; evidenceRefs: string[] }>;
    evidenceRefs: string[];
    confidence: number;
    question: string | null;
  }>;
  questions: string[];
};
export type FlowImport = {
  id: string; status: string; version: number; flowId: string | null; modelCardId: string;
  createdAt: string; updatedAt: string; reviewedAt: string | null; attempts: number;
  publishedVersionId: string | null;
  documents: Array<{ documentId: string; fileName: string; mediaType: string; sha256: string; sizeBytes: number }>;
  failure: { errorMessage: string; errorCode: string; failedStage: string; retryable: boolean } | null;
  extraction?: { blocks?: EvidenceBlock[] };
  pipelineVersion?: "legacy-v1" | "coreagent-requirements-v2";
  requirementPlan?: RequirementPlan;
  requirementCoverage?: {
    compilerVersion?: string;
    requirementNodeMap?: Record<string, string[]>;
    unmappedRequirementIds?: string[];
    unsupportedRequirementIds?: string[];
    issues?: Array<{ code: string; requirementIds: string[]; message: string }>;
  };
  analysis?: { title?: string; summary?: string; questions?: string[]; requirements?: Array<{
    id: string; action: string; role: string | null; fields?: string[]; materials?: string[];
    dependsOn?: string[]; evidenceRefs: string[];
  }> };
  candidate?: { schemaVersion?: string; title?: string; description?: string; config?: { nodes: Array<{
    id: string; title: string; kind: string; requirement?: string; fileExtensions?: string;
    fileReviewSteps?: Array<"ai" | "manual" | { id: string; kind: "ai" | "manual" }>;
    infoFields?: Array<{ id: string; label: string; type: string; required: boolean }>;
    branches?: Array<{ id: string; label: string }>;
    deadlineAt?: string | null;
    manualReview?: boolean;
  }>; edges: Array<{ id?: string; source: string; target: string; sourcePort?: string; targetPort?: string }> };
    annotations?: Array<{ nodeId: string; fieldId: string | null; confidence: number; evidenceRefs: string[]; note: string }>; questions?: string[] };
  rawCandidate?: Record<string, unknown>;
  validation?: { valid?: boolean; manualEdit?: boolean; errors?: Array<{ path: string; message: string }>; warnings?: string[]; formSchemas?: Record<string, unknown> };
  events?: Array<{ id: number | string; action: string; createdAt: string }>;
  draftHash?: string | null; approvalCurrent?: boolean; reviewError?: string;
  requirementReviewIssues?: Array<{ code: string; requirementIds: string[]; message: string }>;
  sourceNotice?: { nodeId: string; files: Array<{ fileName: string; sizeBytes: number }> };
};
export type ImportWorkspace = FlowImport & {
  schemaVersion: "1.0";
  pipelineVersion?: "legacy-v1" | "coreagent-requirements-v2";
  ownerId: number;
  workspaceToken: string;
  expiresAt: string;
  editorJson?: string;
  processingMs?: number; // Browser-only active processing time; never used for authorization.
};
export type WorkspaceStage = "parse" | "analyze" | "generate" | "validate";
export type StudentTaskPlan = {
  schemaVersion: string;
  studentCount: number;
  taskCount: number;
  students: Array<{ studentId: string; studentNo: string; name: string; tasks: Array<{ id: string; title: string; instruction: string; kind: string; status: string; deadline: string | null; reviewRequired: boolean }>; conflicts: string[]; unresolvedQuestions: string[] }>;
};
const base = "/api/flow-imports";
export const flowImportsApi = {
  list: () => request<FlowImport[]>(base),
  get: (id: string) => request<FlowImport>(`${base}/${encodeURIComponent(id)}`),
  byFlow: (id: string) => request<FlowImport | null>(`${base}/by-flow/${encodeURIComponent(id)}`),
  upload: (files: File[], modelCardId: string, draftId: string, signal?: AbortSignal) => {
    const body = new FormData();
    files.forEach((file) => body.append("files", file));
    body.append("modelCardId", modelCardId);
    body.append("draftId", draftId);
    return request<ImportWorkspace>(`${base}/workspace`, { method: "POST", body, signal });
  },
  stage: (draft: ImportWorkspace, stage: WorkspaceStage, signal?: AbortSignal) => request<ImportWorkspace>(`${base}/workspace/stage/${stage}`, {
    method: "POST", body: JSON.stringify({ draft }), signal,
  }),
  saveWorkspace: (draft: ImportWorkspace, signal?: AbortSignal) => request<{ task: FlowImport; flow: ServerFlow }>(`${base}/workspace/save-draft`, {
    method: "POST", body: JSON.stringify({ draft }), signal,
  }),
  discardWorkspace: (draft: ImportWorkspace) => request<void>(`${base}/workspace`, { method: "DELETE", body: JSON.stringify({ draft }) }),
  workspaceDocument: (draft: ImportWorkspace, documentId: string) => request<{ url: string }>(`${base}/workspace/documents/${encodeURIComponent(documentId)}`, {
    method: "POST", body: JSON.stringify({ draft }),
  }),
  retry: (task: FlowImport) => request<FlowImport>(`${base}/${task.id}/retry`, { method: "POST", body: JSON.stringify({ expectedVersion: task.version }) }),
  edit: (task: FlowImport, candidate: unknown) => request<FlowImport>(`${base}/${task.id}/candidate`, { method: "PUT", body: JSON.stringify({ expectedVersion: task.version, candidate }) }),
  attach: (task: FlowImport) => request<ServerFlow>(`${base}/${task.id}/save-draft`, { method: "POST", body: JSON.stringify({ expectedVersion: task.version }) }),
  review: (task: FlowImport, decision: "approve" | "reject", comment: string) => request<FlowImport>(`${base}/${task.id}/review`, { method: "POST", body: JSON.stringify({ expectedVersion: task.version, expectedDraftHash: task.draftHash, decision, comment, confirmed: true }) }),
  document: (taskId: string, documentId: string) => request<{ url: string }>(`${base}/${taskId}/documents/${documentId}`),
  studentTasks: (taskId: string) => request<StudentTaskPlan>(`${base}/${taskId}/student-tasks`),
  delete: (taskId: string) => request<void>(`${base}/${encodeURIComponent(taskId)}`, { method: "DELETE" }),
};
