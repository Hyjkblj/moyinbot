export type AssistantAction = {
  id: string;
  kind: "locate_field" | "open_student_flow" | "open_review_detail" | "open_flow" | "open_review_queue" | "open_export_tasks";
  label: string;
  fieldId?: string;
  flowId?: string;
  nodeInstanceId?: string;
  versionId?: string;
  nodeKey?: string;
};

export type ChatContext =
  | { kind: "general"; currentFlowId?: string; currentInstanceId?: string }
  | { kind: "student_node"; nodeInstanceId: string; fieldIds: string[] }
  | { kind: "teacher_flow"; flowId: string; scope: "saved_draft" | "published_version"; versionId?: string; nodeKey?: string }
  | { kind: "teacher_export"; jobId: string };

export type AssistantReply = {
  requestId: string;
  contextKey: string;
  conversationId?: string;
  conversationRevision?: number;
  sourceCapacityReached?: boolean;
  asOf: string;
  answer: string;
  facts: { id: string; label: string; value: string | number | null; unit?: string; basis: string }[];
  citations: { id: string; label: string; excerpt: string }[];
  actions: AssistantAction[];
  degraded: boolean;
  historyMode?: "ordinary" | "refresh";
};

export type TeacherAssistantSummary = {
  flowId: string;
  versionId: string;
  flowName: string;
  asOf: string;
  complete: boolean;
  unavailableReason: string | null;
  participantCount: number | null;
  completedCount: number | null;
  inProgressCount: number | null;
  notEnteredCount: number | null;
  manualReviewItemCount: number | null;
  manualReviewStudentCount: number | null;
  actions: AssistantAction[];
};

export type TeacherAssistantFlows = {
  items: {
    flowId: string;
    versionId: string;
    flowName: string;
    versionNo: number;
    publishedAt: string;
    participantCount: number;
    completedCount: number;
    inProgressCount: number;
    notEnteredCount: number;
  }[];
  hasMore: boolean;
  asOf: string;
};

export type ChatTurn = { message: string; reply: AssistantReply };

export type StuBuddyConversation = {
  conversationId: string;
  revision: number;
  captureEnabled: boolean;
  captureAllowed: boolean;
  sourceCapacityReached: boolean;
  continuationAllowed: boolean;
  continuationEnabled: boolean;
  turns: ChatTurn[];
};

export function homepageChatContext(audience: "student" | "teacher", flowId?: string | null, instanceId?: string | null): Extract<ChatContext, { kind: "general" }> {
  return audience === "teacher" && flowId ? { kind: "general", currentFlowId: flowId }
    : audience === "student" && instanceId ? { kind: "general", currentInstanceId: instanceId } : { kind: "general" };
}

// Browser history is untrusted input; send only bounded, complete user/assistant pairs.
export function assistantHistory(turns: ChatTurn[]) {
  const messages: { role: "user" | "assistant"; content: string }[] = [];
  let length = 0;
  for (const turn of turns.slice(-4).reverse()) {
    const pair = [
      { role: "user" as const, content: turn.message },
      { role: "assistant" as const, content: turn.reply.citations.some((citation) => citation.id === "workspace-flows")
        ? "上一轮为系统只读流程查询，具体结果未附带；请以当前查询为准。"
        : turn.reply.citations.some((citation) => citation.id.startsWith("memory-"))
          ? "上一轮使用了个人记忆，具体内容未附带。追问时请重新检索。"
          : turn.reply.answer.slice(0, 2_000) },
    ];
    const size = pair.reduce((sum, entry) => sum + entry.content.length, 0);
    if (length + size > 8_000) break;
    messages.unshift(...pair);
    length += size;
  }
  return messages;
}

export type ActionScope = {
  kind: ChatContext["kind"];
  flowId?: string;
  versionId?: string;
  nodeInstanceId?: string;
  fieldIds?: string[];
  reviewNodeKeys?: string[];
};

// Even a well-formed model response may only navigate within the mounted task.
export function isAssistantActionAllowed(action: AssistantAction, scope: ActionScope): boolean {
  if (scope.kind === "general") return false;
  if (scope.kind === "student_node") {
    if (action.kind === "locate_field") return Boolean(action.fieldId && scope.fieldIds?.includes(action.fieldId));
    if (action.kind === "open_review_detail") return Boolean(scope.nodeInstanceId && action.nodeInstanceId === scope.nodeInstanceId);
    return false;
  }
  if (action.kind === "open_export_tasks") return true;
  if (scope.kind !== "teacher_flow") return false;
  if (action.kind === "open_flow") return Boolean(scope.flowId && action.flowId === scope.flowId);
  if (action.kind === "open_review_queue") {
    return Boolean(scope.versionId && action.versionId === scope.versionId && action.nodeKey
      && scope.reviewNodeKeys?.includes(action.nodeKey));
  }
  return false;
}
