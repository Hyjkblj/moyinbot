import { createContext, useContext } from "react";

export type AssistantSession = {
  kind: "student_node";
  key: string;
  visitKey: string;
  instanceId: string;
  flowVersionId: string;
  flowName: string;
  nodeInstanceId: string;
  nodeKey: string;
  nodeTitle: string;
  attemptNo: number;
  status: string;
  statusLabel: string;
  auditSummary: string | null;
  deadline: string | null;
  referenceEnabled: boolean;
  textFieldIds: string[];
  emptyFieldIds: string[];
  host: HTMLElement;
  locate: (fieldId: string) => void;
  openReview: () => void;
};

export type TeacherFlowSession = {
  kind: "teacher_flow";
  key: string;
  flowId: string;
  flowName: string;
  scope: "saved_draft" | "published_version";
  versionId?: string;
  publishedVersionId?: string;
  nodeKey?: string;
  nodeTitle?: string;
  reviewNodeKeys: string[];
  changeScope: (scope: "saved_draft" | "published_version") => void;
  openFlow: () => void;
  openProgress: () => void;
  openReview: (nodeKey: string) => void;
};

export type TeacherExportSession = {
  kind: "teacher_export";
  key: string;
  jobId: string;
  flowName: string;
};

export type WorkAssistantSession = AssistantSession | TeacherFlowSession | TeacherExportSession;
export type AssistantQuestion = { id: number; message: string; fieldIds?: string[] };

type WorkAssistantValue = {
  open: boolean;
  register: (session: WorkAssistantSession) => () => void;
  ask: (message: string, fieldIds?: string[]) => void;
  notifyBusinessChange: () => void;
};

export const WorkAssistantContext = createContext<WorkAssistantValue | null>(null);

export function useWorkAssistant() {
  const value = useContext(WorkAssistantContext);
  if (!value) throw new Error("Work assistant provider is required");
  return value;
}

export type FillingReference = {
  fieldId: string;
  fieldLabel: string;
  status: "ready" | "unmapped" | "insufficient_evidence" | "conflict";
  suggestedValue: string | null;
  unit?: string;
  operation?: "latest_value" | "count_distinct_events";
  basis: string;
};

export type FillingPreview = {
  status: "ready" | "empty" | "unavailable";
  instanceId: string;
  flowVersionId: string;
  nodeInstanceId: string;
  nodeKey: string;
  attemptNo: number;
  asOf: string;
  items: FillingReference[];
  hasMore: boolean;
};
