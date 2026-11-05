export type Scale = {
  id: string; version: string; title: string; available: boolean; unavailableReason?: string;
  sourceUrl: string; minAge: number; maxAge: number;
};
export type Consent = { version: string; text: string; retentionDays: number };
export type Catalog = {
  scales: Scale[]; consent: Consent; supportAvailable: boolean;
  contacts: Array<{ title: string; url?: string; phone?: string }>;
};
export type Session = {
  id: string; scaleId: string; version: string; title: string;
  items: Array<{ id: string; text: string }>;
  choices: Array<{ value: number; label: string }>;
};
export type Result = {
  id: string; title: string; score: number; rawScore: number;
  interpretation: string; completedAt: string; expiresAt: string;
};
export type SupportRequest = {
  id: string; status: string; version: number; createdAt: string;
  reason?: string; sharedResult?: Result; staffNote?: string;
  studentName?: string; studentNo?: string;
};

export async function psychologyApi<T>(path: string, method = "GET", body?: unknown, signal?: AbortSignal): Promise<T> {
  const response = await fetch(`/api${path}`, {
    method, credentials: "same-origin", cache: "no-store", signal,
    headers: body === undefined ? undefined : { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (!response.ok) {
    const payload = await response.json().catch(() => null);
    throw new Error(typeof payload?.detail === "string" ? payload.detail : "操作未完成，请稍后重试。");
  }
  if (response.status === 204) return undefined as T;
  return response.json() as Promise<T>;
}

export const statusLabel: Record<string, string> = {
  pending: "等待接洽", accepted: "已受理", contacted: "已联系", closed: "已结束",
  withdrawn: "已撤回", expired: "已过期",
};
