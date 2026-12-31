export type AuthRole = "student" | "teacher";
export type SystemRole = "user" | "system_admin";

export type AccountCandidate = {
  choice: AuthRole;
  displayName: string;
  systemRole: SystemRole;
};

export type AuthIdentity = {
  userId?: string;
  userGeneration?: string;
  employeeNo?: string;
  id: number;
  mustChangePassword?: boolean;
  phoneBound?: boolean;
  name: string;
  role?: "super_admin" | "teacher";
  studentNo?: string;
};

export type RoleCredentials = {
  identifier: string;
  name: string;
  password: string;
};

export type AccountSession = AuthIdentity & {
  userId?: string;
  userGeneration?: string;
  accountType: AuthRole;
  systemRole: SystemRole;
  capabilities: string[];
  restrictedActions: string[];
};

export type StudentFlowSummary = {
  flowId: string;
  instanceId: string | null;
  publishedAt: string;
  lastActiveAt: string | null;
  name: string;
  status: "completed" | "in_progress" | "not_started" | "rejected";
};

export class AuthApiError extends Error {
  constructor(
    public status: number,
    message: string,
    public code?: string,
    public candidates: AccountCandidate[] = [],
  ) {
    super(message);
  }
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(path, {
    ...init,
    credentials: "include",
    headers: init?.body ? { "Content-Type": "application/json", ...init.headers } : init?.headers,
  });
  if (!response.ok) {
    const body = (await response.json().catch(() => null)) as {
      detail?: string | { message?: string; code?: string; candidates?: AccountCandidate[] };
    } | null;
    const detail = body?.detail;
    if (typeof detail === "string") throw new AuthApiError(response.status, detail);
    throw new AuthApiError(response.status, detail?.message ?? "请求失败", detail?.code, detail?.candidates);
  }
  if (response.status === 204) return undefined as T;
  return response.json() as Promise<T>;
}

let pendingAccountMutation: Promise<unknown> = Promise.resolve();

function changeAccount<T>(operation: () => Promise<T>): Promise<T> {
  const next = pendingAccountMutation.then(operation);
  pendingAccountMutation = next.catch(() => undefined);
  return next;
}

export const authApi = {
  changeTeacherPassword(newPassword: string) {
    return request<AuthIdentity>("/api/auth/teacher/change-password", { method: "POST", body: JSON.stringify({ newPassword }) });
  },
  changeStudentPassword(newPassword: string) {
    return request<AuthIdentity>("/api/auth/student/change-password", {
      method: "POST",
      body: JSON.stringify({ newPassword }),
    });
  },
  login(credentials: RoleCredentials, credentialChoice?: AuthRole) {
    return changeAccount(() => request<AccountSession>("/api/auth/account-login", {
      method: "POST",
      body: JSON.stringify({ ...credentials, credentialChoice }),
    }));
  },
  registerStudent(credentials: RoleCredentials) {
    return changeAccount(() => request<AuthIdentity>("/api/auth/student/register", {
      method: "POST",
      body: JSON.stringify({ studentNo: credentials.identifier, name: credentials.name, password: credentials.password }),
    }));
  },
  me(role: AuthRole, signal?: AbortSignal) {
    return request<AuthIdentity>(`/api/auth/${role}/me`, { signal });
  },
  currentAccount(signal?: AbortSignal) {
    return request<AccountSession>("/api/auth/account-session", { signal });
  },
  logout() {
    return changeAccount(() => request<void>("/api/auth/account-session", { method: "DELETE" }));
  },
  studentFlows() {
    return request<StudentFlowSummary[]>("/api/workflow-runtime/flows");
  },
  workspaceFlows() {
    return request<StudentFlowSummary[]>("/api/workflow-runtime/flows");
  },
};
