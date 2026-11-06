import { request, type ServerFlow } from "./api";

export const importStatusLabels: Record<string, string> = {
  UPLOADED: "等待解析", PARSING: "解析文档", ANALYZING: "AI 业务分析", GENERATING: "组装流程",
  VALIDATING: "校验流程", PENDING_REVIEW: "待人工微调审核", APPROVED: "审核已通过",
  REJECTED: "已驳回", PUBLISHING: "正在发布", PUBLISHED: "已发布",
  PARSING_FAILED: "解析失败", ANALYZING_FAILED: "分析失败", GENERATING_FAILED: "生成失败",
  VALIDATING_FAILED: "校验失败", PUBLISHING_FAILED: "发布失败",
};
export const processingImportStates = new Set(["UPLOADED", "PARSING", "ANALYZING", "GENERATING", "VALIDATING", "PUBLISHING"]);

export type EvidenceBlock = {
  blockId: string; documentId: string; type: string; text: string;
  page: number | null; locator: string | null; textHash: string;
};
export type FlowImport = {
  id: string; status: string; version: number; flowId: string | null; modelCardId: string;
  createdAt: string; updatedAt: string; reviewedAt: string | null; attempts: number;
  publishedVersionId: string | null;
  documents: Array<{ documentId: string; fileName: string; mediaType: string; sha256: string; sizeBytes: number }>;
  failure: { errorMessage: string; errorCode: string; failedStage: string; retryable: boolean } | null;
  extraction?: { blocks?: EvidenceBlock[] };
  analysis?: { title?: string; summary?: string; questions?: string[]; requirements?: Array<{ id: string; action: string; role: string | null; evidenceRefs: string[] }> };
  candidate?: { schemaVersion?: string; title?: string; description?: string; config?: { nodes: Array<{ id: string; title: string; kind: string }>; edges: unknown[] };
    annotations?: Array<{ nodeId: string; fieldId: string | null; confidence: number; evidenceRefs: string[]; note: string }>; questions?: string[] };
  rawCandidate?: Record<string, unknown>;
  validation?: { valid?: boolean; errors?: Array<{ path: string; message: string }>; warnings?: string[]; formSchemas?: Record<string, unknown> };
  events?: Array<{ id: number; action: string; createdAt: string }>;
  draftHash?: string | null; approvalCurrent?: boolean; reviewError?: string;
};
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
  upload: (files: File[], modelCardId: string, key: string) => {
    const body = new FormData();
    files.forEach((file) => body.append("files", file));
    body.append("modelCardId", modelCardId);
    return request<FlowImport>(base, { method: "POST", headers: { "Idempotency-Key": key }, body });
  },
  retry: (task: FlowImport) => request<FlowImport>(`${base}/${task.id}/retry`, { method: "POST", body: JSON.stringify({ expectedVersion: task.version }) }),
  edit: (task: FlowImport, candidate: unknown) => request<FlowImport>(`${base}/${task.id}/candidate`, { method: "PUT", body: JSON.stringify({ expectedVersion: task.version, candidate }) }),
  attach: (task: FlowImport) => request<ServerFlow>(`${base}/${task.id}/save-draft`, { method: "POST", body: JSON.stringify({ expectedVersion: task.version }) }),
  review: (task: FlowImport, decision: "approve" | "reject", comment: string) => request<FlowImport>(`${base}/${task.id}/review`, { method: "POST", body: JSON.stringify({ expectedVersion: task.version, expectedDraftHash: task.draftHash, decision, comment, confirmed: true }) }),
  document: (taskId: string, documentId: string) => request<{ url: string }>(`${base}/${taskId}/documents/${documentId}`),
  studentTasks: (taskId: string) => request<StudentTaskPlan>(`${base}/${taskId}/student-tasks`),
  delete: (taskId: string) => request<void>(`${base}/${encodeURIComponent(taskId)}`, { method: "DELETE" }),
};
