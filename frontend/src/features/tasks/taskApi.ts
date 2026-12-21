import type { AuthRole } from "../auth/authApi";

export type TaskUser = {
  userId: string; userGeneration: string; displayName: string; restrictedActions: string[]; capabilities?: string[];
};
export type TaskAvailability = {
  enabled: boolean; driveEnabled?: boolean; visibilityEnabled?: boolean; memoryEnabled?: boolean; workspaceEnabled?: boolean;
};
export type TaskBox = "received" | "published" | "visible";
type TaskStatus = "draft" | "published" | "archived";
export type TaskVisibility = "private" | "organization" | "authenticated";
export type ResultVisibility = "publisher_and_receiver" | "receiver_only";
export type StepKind = "form" | "confirmation";
export type TaskNode = { kind: StepKind; resultVisibility: ResultVisibility; deadlineAt?: string };
export type TaskFile = {
  fileId: string;
  originalName: string;
  contentType: string;
  sizeBytes: number;
  createdAt: string;
  revision: number;
};
export type DriveFile = TaskFile & { state: "ready" | "deleting" };
export type DrivePage = {
  items: DriveFile[];
  nextCursor: string | null;
  quotaBytes: number;
  usedBytes: number;
  reservedBytes: number;
  maxFileBytes: number;
};
export type FileOperation = {
  operationId: string;
  status: "pending" | "ready" | "failed";
  errorCode?: string;
};
export type TaskSummary = {
  taskId: string; name: string; status: TaskStatus; updatedAt?: string; executionStatus?: string;
  visibility: TaskVisibility; relation: "viewer" | "publisher" | "receiver" | "publisher_receiver"; allowedActions: string[];
};
export type TaskDetail = TaskSummary & {
  description: string;
  publisherName: string | null;
  node?: TaskNode;
  aclRevision?: number;
  organizationIds?: string[];
  includeDescendants?: boolean;
  draftRevision?: number;
  draftConfigHash?: string;
  recipientRevision?: number;
  attachments?: TaskFile[];
  assignment?: { id: number; revision: number; instanceId: string | null };
};
export type TaskDraft = {
  name: string;
  description: string;
  stepKind: StepKind;
  resultVisibility: ResultVisibility;
  deadlineAt: string | null;
};
export type DirectoryUser = { userId: string; displayName: string; accountHint: string; userGeneration?: string };
export type OrganizationType = "organization" | "campus" | "college" | "program" | "class" | "department";
export type Organization = {
  orgId: string; parentId: string | null; name: string; type: OrganizationType; status: "active" | "archived"; revision: number;
};
export type OrganizationDirectory = { items: Organization[]; organizationRevision: number; canManage: boolean };
export type OrganizationMember = { userId: string; userGeneration: string; displayName: string };
export type MemberPage = { items: OrganizationMember[]; nextAfterUserId: string | null; organizationRevision: number };
export type RecipientPreview = {
  previewRef: string; digest: string; count: number; sample: string[]; expiresAt: string; organizationRevision: number;
};
export type ClassImportPreview = {
  digest: string; organizationRevision: number; conflicts: string[];
  items: { name: string; matchedCount: number; unmatchedCount: number }[];
};
export type TaskPayload = { response?: string; confirmed?: boolean };
export type TaskRecipient = {
  id: number;
  userId: string;
  displayName: string;
  revision: number;
  status: "active" | "revoked";
  executionStatus: string;
  submission?: TaskPayload;
  submissionFiles?: TaskFile[];
};
export type TaskInstance = {
  instanceId: string;
  nodeInstanceId: string;
  node: TaskNode;
  nodeStatus: string;
  assignmentRevision: number;
  draftRevision: number;
  draft: TaskPayload | null;
  submission: TaskPayload | null;
  files?: TaskFile[];
  allowedActions: string[];
};

export type MemoryEvent = {
  eventId: string; eventType: string; occurredAt: string; sessionRef: string;
  relation: "publisher" | "receiver" | "drive"; sourceAvailable: boolean; title?: string;
};
export type MemoryPage = {
  items: MemoryEvent[]; nextCursor: string | null; status: "ready" | "syncing" | "paused";
  coverage: "complete" | "partial"; legacyAvailable: boolean;
};
export type MemorySource = { title: string } & (
  { kind: "task" | "submission"; taskId: string; description: string; submission?: TaskPayload; attachments?: TaskFile[] }
  | { kind: "drive"; file: DriveFile }
);
export type LegacyMemoryPage = {
  items: { instanceId: string; sessionRef: string; title: string; lastActiveAt: string; hasHistory: boolean }[];
  nextBefore: string | null;
};
export type LegacyMemorySource = {
  sessionRef: string; title: string; flowId: string; coverage: "complete" | "partial";
  events: { eventRef: string; eventType: string; occurredAt: string }[];
  memories: { memoryRef: string; content: unknown; evidenceRefs: string[]; sourceSessionRefs: string[] }[];
};

export class TaskApiError extends Error {
  constructor(
    public status: number,
    public code: string,
    message: string,
    public candidates: { choice: AuthRole; displayName: string }[] = [],
  ) {
    super(message);
  }
}

let expectedGeneration: string | undefined;

async function request<T>(path: string, options?: RequestInit): Promise<T> {
  const headers = new Headers(options?.headers);
  if (typeof options?.body === "string") headers.set("Content-Type", "application/json");
  if (expectedGeneration) headers.set("X-Moyin-User-Generation", expectedGeneration);
  const response = await fetch("/api" + path, {
    credentials: "include",
    ...options,
    headers,
  });
  if (!response.ok) {
    const error = (await response.json().catch(() => null))?.detail;
    throw new TaskApiError(
      response.status, error?.code ?? "",
      error?.message ?? (typeof error === "string" ? error : "任务请求失败"),
      error?.candidates,
    );
  }
  return response.json() as Promise<T>;
}

export const taskApi = {
  pinUser: (user: TaskUser | null) => { expectedGeneration = user?.userGeneration; },
  availability: (signal?: AbortSignal) => request<TaskAvailability>("/tasks/availability", { signal }),
  currentUser: (signal?: AbortSignal) => request<TaskUser>("/me", { signal }),
  selectUser: (choice?: AuthRole) => request<TaskUser>("/auth/user-session", {
    method: "POST", body: JSON.stringify({ credentialChoice: choice }),
  }),
  list: (box: TaskBox, query: string, cursor?: string) => request<{ items: TaskSummary[]; nextCursor: string | null; total: number }>(
    "/tasks?" + new URLSearchParams({ box, query, ...(cursor ? { cursor } : {}) }),
  ),
  detail: (id: string) => request<TaskDetail>("/tasks/" + id),
  people: (query: string) => request<{ items: DirectoryUser[]; truncated: boolean }>(
    "/users/search?" + new URLSearchParams({ query }),
  ),
  organizations: () => request<OrganizationDirectory>("/organizations"),
  organizationMembers: (id: string, after?: string, revision?: number) => request<MemberPage>(
    "/organizations/" + encodeURIComponent(id) + "/members?" + new URLSearchParams(after ? {
      afterUserId: after, organizationRevision: String(revision),
    } : {}),
  ),
  classImportPreview: () => request<ClassImportPreview>("/organizations/import-preview"),
  recipients: (id: string, afterId = 0) => request<{ items: TaskRecipient[]; nextAfterId: number | null }>(
    "/tasks/" + id + "/recipients?afterId=" + afterId,
  ),
  instance: (id: string) => request<TaskInstance>("/task-instances/" + id),
  memory: (sessionRef?: string, cursor?: string, signal?: AbortSignal) => request<MemoryPage>(
    "/me/memory/timeline?" + new URLSearchParams({ ...(sessionRef ? { sessionRef } : {}), ...(cursor ? { cursor } : {}) }),
    { signal },
  ),
  memorySource: (id: string, signal?: AbortSignal) => request<MemorySource>(
    "/me/memory/events/" + encodeURIComponent(id) + "/source", { signal },
  ),
  legacyMemory: (before?: string, signal?: AbortSignal) => request<LegacyMemoryPage>(
    "/me/memory/legacy-sessions?" + new URLSearchParams(before ? { before } : {}), { signal },
  ),
  legacyMemorySource: (instanceId: string, signal?: AbortSignal) => request<LegacyMemorySource>(
    "/me/memory/legacy-sessions/" + encodeURIComponent(instanceId), { signal },
  ),
  drive: (query = "", cursor?: string) => request<DrivePage>(
    "/me/drive?" + new URLSearchParams({ query, ...(cursor ? { cursor } : {}) }),
  ),
  operation: (id: string) => request<FileOperation>("/file-operations/" + id),
  contentUrl: (id: string, source: "drive" | "task") => {
    const path = source === "drive" ? "/api/me/drive/files/" : "/api/task-files/";
    const fence = expectedGeneration ? "?" + new URLSearchParams({ generation: expectedGeneration }) : "";
    return path + encodeURIComponent(id) + "/content" + fence;
  },
  write: <T>(method: string, path: string, body: string | FormData | undefined, key: string) => request<T>(
    path, { method, body, headers: { "Idempotency-Key": key } },
  ),
};

const fileErrors: Record<string, string> = {
  AUTHORIZATION_CHANGED: "文件访问权限已变化，请刷新任务",
  RESOURCE_NOT_FOUND: "任务、分配或文件已变化，请刷新",
  REVISION_CONFLICT: "任务或文件已更新，请刷新",
  SOURCE_CHANGED: "源文件已修改或删除，请重新选择",
  TASK_NOT_EDITABLE: "当前任务已无法修改附件",
  TASK_EXPIRED: "该任务已超过截止时间",
  TASK_FILE_LIMIT: "任务附件数量或容量已达上限",
  SESSION_REQUIRED: "会话已失效，请重新登录",
  UPLOAD_INTERRUPTED: "上传中断，请重新选择文件",
};

export async function waitForFileOperation(initial: FileOperation) {
  let operation = initial;
  for (let attempt = 0; operation.status === "pending" && attempt < 25; attempt++) {
    await new Promise(resolve => window.setTimeout(resolve, 1000));
    operation = await taskApi.operation(operation.operationId);
  }
  if (operation.status === "failed") {
    const code = operation.errorCode ?? "FILE_OPERATION_FAILED";
    throw new TaskApiError(409, code, fileErrors[code] ?? "文件操作失败，请重试");
  }
  if (operation.status === "pending") {
    throw new TaskApiError(202, "FILE_OPERATION_PENDING", "文件仍在后台处理。请稍后刷新，或重试当前操作查看结果。");
  }
}
