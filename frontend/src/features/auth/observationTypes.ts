export type StudentObservationSection = "tasks" | "learning" | "timeline";
export type Tone = "good" | "muted" | "bad" | "neutral";
export type TaskNode = {
  nodeId: string | null; nodeKey: string; name: string; kind: string; state: string;
  required: boolean; submitted: boolean; dueAt: string | null; overdue: boolean; canOpen: boolean;
};
export type TaskFlow = {
  flowId: string; name: string; requiredNodes: number; completedNodes: number;
  submittedNodes: number; submissionRequiredNodes?: number; submissionCoverage: number | null;
  approvedAttempts: number; decidedAttempts: number; attemptPassRate: number | null;
  submissionCount: number; currentSubmissionCount?: number; overdueNodes: number;
  pendingReviewNodes?: number; availableNodes?: number; medianSubmitHours: number | null;
  nodes?: TaskNode[];
  grades: { nodeName: string; score: number | null; maxScore: number | null }[];
};
export type ScoreCategory = { category: string; label: string; awardedPoints: number; maxPoints: number };
export type ScorePoint = {
  id: string; attemptNo: number; submittedAt: string; score: number; maxScore: number;
  categories: ScoreCategory[];
};
export type ScoreSeries = {
  id: string; flowId: string; flowName: string; nodeId: string; nodeName: string;
  resetEpoch: number; rubricId: string; recalculated: boolean; passingScore?: number | null; points: ScorePoint[];
};
export type BehaviorMetric = { id: string; label: string; numerator: number; denominator: number };
export type LearningAnalysis = {
  status: string; message: string; windowStart?: string; windowEnd?: string;
  categories?: (ScoreCategory & { categoryId: string; rubricGeneration: number; taskCount: number;
    questionCount: number; correctQuestions: number; scoreRate: number | null })[];
  practice?: { taskNodes?: number; submissionCount?: number; repeatedNodes?: number; rejectionThenApprovedNodes?: number };
  subsequentAttempts?: { comparedNodes?: number; improvedNodes?: number; unchangedNodes?: number; decreasedNodes?: number };
  scoreSeries?: ScoreSeries[]; behaviorMetrics?: BehaviorMetric[];
  partial?: boolean; notes?: string[];
};
export type TimelineEvent = {
  id: string; at: string; title: string; kind: "submission" | "review" | "operation";
  flowId: string | null; flowName: string | null; nodeId: string | null; nodeName: string | null;
  submissionId: string | null; attemptNo: number | null; status: string | null;
  steps: { title: string; at: string }[]; hasMoreSteps?: boolean; score?: number | null; maxScore?: number | null;
};
export type TimelinePage = { items: TimelineEvent[]; nextCursor: unknown[] | null; partial?: boolean };
export type Activity = {
  month: string; asOf: string; coverageStart: string | null; coverageEnd: string | null; partial: boolean;
  days: { date: string; submissionCount: number | null }[]; submissionCount: number; activeDays: number;
};
export type Observations = {
  taskPerformance: { asOf: string; flows: TaskFlow[] };
  assessmentPreference: { enabled: boolean; trainingAllowed: boolean; version: number };
  learningAnalysis: LearningAnalysis;
};
export const formatNumber = (value: number) => Number.isInteger(value) ? String(value) : value.toFixed(1);
export const ratio = (numerator: number, denominator: number) => denominator > 0 ? Math.min(1, Math.max(0, numerator / denominator)) : null;
export function localDate(value: string) {
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? "—" : new Intl.DateTimeFormat("sv-SE", { timeZone: "Asia/Shanghai" }).format(date);
}
export function dateText(value: string | null | undefined, withTime = false) {
  if (!value) return "—";
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? "—" : date.toLocaleString("zh-CN", {
    timeZone: "Asia/Shanghai", month: "2-digit", day: "2-digit", ...(withTime ? { hour: "2-digit", minute: "2-digit", hour12: false } : {}),
  });
}
export const stateLabel = (state: string) => ({ approved: "已完成", completed: "已完成", pending_review: "待审核",
  submitted: "待审核", reviewing: "待审核", rejected: "待修改", open: "可填写", available: "可填写", in_progress: "填写中", draft: "草稿",
  scheduled: "未到开放时间", expired: "已截止", audit_error: "审核异常", locked: "未开放", not_started: "待开始", waiting: "未开放", skipped: "已跳过" }[state] ?? "待处理");
export function observationHeaders(subject?: string): Record<string, string> {
  const generation = subject?.split(":")[1];
  return generation?.startsWith("g_") ? { "X-Moyin-User-Generation": generation } : {};
}
export async function loadObservation<T>(path: string, signal?: AbortSignal, subject?: string): Promise<T> {
  const response = await fetch(path, { credentials: "include", cache: "no-store", signal, headers: observationHeaders(subject) });
  if (response.status === 409) throw new Error("当前账号已切换，请重新打开个人记录。");
  if (!response.ok) throw new Error(response.status === 401 || response.status === 403 ? "登录状态已变化，请重新登录。" : "记录暂时无法读取，请重试。");
  return response.json() as Promise<T>;
}
