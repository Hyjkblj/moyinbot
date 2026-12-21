import type { AuthRole } from "../auth/authApi";

export type TaskUser = { userId: string; userGeneration: string; displayName: string; restrictedActions: string[] };
export type TaskBox = "received" | "published";
type TaskStatus = "draft" | "published" | "archived";
export type ResultVisibility = "publisher_and_receiver" | "receiver_only";
export type StepKind = "form" | "confirmation";
export type TaskNode = { kind: StepKind; resultVisibility: ResultVisibility; deadlineAt?: string };
export type TaskSummary = { taskId: string; name: string; status: TaskStatus; updatedAt: string; executionStatus?: string };
export type TaskDetail = TaskSummary & {
  description: string;
  publisherName: string | null;
  node: TaskNode;
  relation: "publisher" | "receiver" | "publisher_receiver";
  aclRevision: number;
  draftRevision?: number;
  draftConfigHash?: string;
  recipientRevision?: number;
  allowedActions: string[];
  assignment?: { id: number; revision: number; instanceId: string | null };
};
export type TaskDraft = {
  name: string;
  description: string;
  stepKind: StepKind;
  resultVisibility: ResultVisibility;
  deadlineAt: string | null;
};
export type DirectoryUser = { userId: string; displayName: string; accountHint: string };
export type TaskPayload = { response?: string; confirmed?: boolean };
export type TaskRecipient = {
  id: number;
  userId: string;
  displayName: string;
  revision: number;
  status: "active" | "revoked";
  executionStatus: string;
  submission?: TaskPayload;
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
  allowedActions: string[];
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
  if (options?.body !== undefined) headers.set("Content-Type", "application/json");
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
  availability: () => request<{ enabled: boolean }>("/tasks/availability"),
  currentUser: () => request<TaskUser>("/me"),
  selectUser: (choice?: AuthRole) => request<TaskUser>("/auth/user-session", {
    method: "POST", body: JSON.stringify({ credentialChoice: choice }),
  }),
  list: (box: TaskBox, query: string, cursor?: string) => request<{ items: TaskSummary[]; nextCursor: string | null }>(
    "/tasks?" + new URLSearchParams({ box, query, ...(cursor ? { cursor } : {}) }),
  ),
  detail: (id: string) => request<TaskDetail>("/tasks/" + id),
  people: (query: string) => request<{ items: DirectoryUser[]; truncated: boolean }>(
    "/users/search?" + new URLSearchParams({ query }),
  ),
  recipients: (id: string, afterId = 0) => request<{ items: TaskRecipient[]; nextAfterId: number | null }>(
    "/tasks/" + id + "/recipients?afterId=" + afterId,
  ),
  instance: (id: string) => request<TaskInstance>("/task-instances/" + id),
  write: <T>(method: string, path: string, body: string | undefined, key: string) => request<T>(
    path, { method, body, headers: { "Idempotency-Key": key } },
  ),
};
