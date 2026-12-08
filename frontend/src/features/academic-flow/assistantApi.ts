import { ApiError } from "./api";
import type { AssistantReply, ChatContext, StuBuddyConversation, TeacherAssistantFlows, TeacherAssistantSummary } from "./assistantProtocol";

async function assistantRequest<T>(path: string, init: RequestInit): Promise<T> {
  // This API never inherits a teacher's student-preview token from sessionStorage.
  const response = await fetch(path, { ...init, credentials: "include", cache: "no-store" });
  if (!response.ok) {
    const body = await response.json().catch(() => null) as { detail?: string | { message?: string } } | null;
    const detail = body?.detail;
    const message = typeof detail === "string" ? detail : detail?.message;
    throw new ApiError(response.status, message || (response.status === 429 ? "请求较多，请稍后再试。" : "助手暂时不可用，请稍后重试。"));
  }
  return response.json() as Promise<T>;
}

export function sendAssistantMessage(payload: {
  audience: "teacher" | "student";
  requestId: string;
  context: ChatContext;
  contextKey?: string;
  message: string;
  history: { role: "user" | "assistant"; content: string }[];
  conversationId?: string;
  conversationRevision?: number;
}, signal: AbortSignal) {
  return assistantRequest<AssistantReply>("/api/ai/assist", {
    method: "POST", signal, headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload),
  });
}

export function getTeacherAssistantSummary(versionId: string, signal: AbortSignal) {
  return assistantRequest<TeacherAssistantSummary>(`/api/workflow-admin/versions/${encodeURIComponent(versionId)}/assistant-summary`, { signal });
}

export function getTeacherAssistantFlows(offset: number, signal: AbortSignal) {
  return assistantRequest<TeacherAssistantFlows>(`/api/workflow-admin/assistant-flows?offset=${offset}&limit=20`, { signal });
}

export function getStuBuddyConversation(signal?: AbortSignal) {
  return assistantRequest<StuBuddyConversation>("/api/ai/assist/conversation", { signal });
}

export function controlStuBuddyConversation(payload: {
  conversationId: string;
  revision: number;
  action: "new" | "clear" | "capture" | "continuation";
  captureEnabled?: boolean;
  continuationEnabled?: boolean;
}, signal?: AbortSignal) {
  return assistantRequest<StuBuddyConversation>("/api/ai/assist/conversation/control", {
    method: "POST", signal, headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload),
  });
}
