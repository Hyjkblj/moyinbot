export type Screen =
  | "profile"
  | "authForgot"
  | "authLogin"
  | "authRegister"
  | "adminDatabase"
  | "adminUsers"
  | "adminAuditScripts"
  | "adminGroupFlowGrants"
  | "adminModels"
  | "home"
  | "workflowTemplates"
  | "academicFlow"
  | "academicFlowDetail"
  | "academicFlowStudentRuntime"
  | "login"
  | "reset"
  | "changePassword"
  | "studentChangePassword"
  | "studentHome"
  | "teacherInvitation"
  | "teacherInvitationsAdmin"
  | "workspace";
export type Tab = "edit" | "stats" | "settings" | "fill";
export type Source = "导入" | "临时添加";
export type SubmitStatus = "未提交" | "已提交" | "已覆盖";
export type CheckStatus = "-" | "待检查" | "检查中" | "检查成功" | "检查失败";

export type Student = {
  name: string;
  studentNo: string;
  className: string;
  source: Source;
  submitStatus: SubmitStatus;
  checkStatus: CheckStatus;
  fileName?: string;
  submitCount: number;
};

export type DraftStudent = {
  name: string;
  studentNo: string;
  className: string;
};

export type StudentAccount = {
  name: string;
  password: string;
  studentNo: string;
};

export type AuditScriptType = "js" | "mjs" | "none" | "py";
export type AcademicFlowNodeStatus = "approved" | "disabled" | "pending" | "ready";
export type AcademicFlowNodeKind = "branch" | "or_gate" | "announcement" | "answer_sheet" | "confirmation" | "file" | "form";
export type AcademicFlowPort = `branch:${string}` | "bottom" | "left" | "right" | "top";
export type FormFieldType = "text" | "textarea" | "radio" | "checkbox";

export type AnswerSheetQuestionType = "fill_blank" | "multiple_choice" | "single_choice";

export type AnswerSheetOption = {
  content: string;
  id: string;
};

export type AnswerSheetQuestionCondition = {
  fieldId?: string;
  nodeId?: string;
  operator: "equals" | "not_equals" | "contains" | "not_contains";
  questionId?: string;
  source: "form_field" | "question";
  value: string;
};

export type LegacyAnswerSheetQuestionCondition = {
  confirmed?: boolean;
  expression: string;
  optimizedAt?: string;
  source?: string;
  variables: Array<{ expression: string; ref: string }>;
};

export type StoredAnswerSheetQuestionCondition =
  | AnswerSheetQuestionCondition
  | LegacyAnswerSheetQuestionCondition;

export type AnswerSheetSelectionQuestion = {
  content: string;
  condition?: StoredAnswerSheetQuestionCondition;
  id: string;
  options: AnswerSheetOption[];
  points: number;
  required: boolean;
} & ({ type: "multiple_choice" } | { type: "single_choice" });

export type AnswerSheetBlank = {
  id: string;
  points: number;
};

export type AnswerSheetLegacyFillBlankQuestion = {
  blanks: AnswerSheetBlank[];
  content: string;
  condition?: StoredAnswerSheetQuestionCondition;
  id: string;
  required: boolean;
  type: "fill_blank";
};

export type AnswerSheetSingleMarkdownFillBlankQuestion = {
  content: string;
  condition?: StoredAnswerSheetQuestionCondition;
  format: "single_markdown_exact";
  id: string;
  points: number;
  required: boolean;
  type: "fill_blank";
};

export type AnswerSheetFillBlankQuestion =
  | AnswerSheetLegacyFillBlankQuestion
  | AnswerSheetSingleMarkdownFillBlankQuestion;

export type AnswerSheetQuestion = AnswerSheetSelectionQuestion | AnswerSheetFillBlankQuestion;

export type AnswerSheetAuthoring = {
  manuscriptVersion: 1;
  manuscript: string;
  compiledRuleHash: string;
  stale?: boolean;
};

export type AnswerSheetConfig = {
  displayRules?: import("./features/academic-flow/answerSheetRules").DisplayRulesV1;
  displaySources?: Array<{ id: string; kind: "form"; title: string; infoFields: FormFieldConfig[] }>;
  gradingPolicy: {
    scoringMode?: "equal_100";
    feedback: "full_after_deadline" | "question_result" | "score_only";
    maxAttempts: number | null;
    /** Ignored legacy field retained in published configurations. */
    passingScore?: number;
  };
  questions: AnswerSheetQuestion[];
  schemaVersion: "1.0" | "2.0" | "3.0";
};

export type AnswerSheetPrivateAnswer =
  | { correctOptionId: string; type: "single_choice" }
  | { correctOptionIds: string[]; mode: "exact_set"; type: "multiple_choice" }
  | {
      blanks: Record<string, { acceptedAnswers: string[]; caseSensitive: boolean }>;
      type: "fill_blank";
    }
  | {
      answerMarkdown: string;
      format: "single_markdown_exact";
      type: "fill_blank";
    }
  | {
      acceptedAnswerMarkdowns: string[];
      format: "single_markdown_exact";
      type: "fill_blank";
    };

export type AnswerSheetPrivateKey = {
  answers: Record<string, AnswerSheetPrivateAnswer>;
  graderVersion: "answer-sheet-v1" | "answer-sheet-v2" | "answer-sheet-v3";
  schemaVersion: "1.0" | "2.0" | "3.0";
};

export type AnswerSheetQuestionResult = {
  awardedPoints: number;
  blankResults?: Array<{
    awardedPoints: number;
    blankId: string;
    correct: boolean;
    maxPoints: number;
  }>;
  correct: boolean;
  maxPoints: number;
  questionId: string;
};

export type AnswerSheetGrade = {
  graderVersion: "answer-sheet-v1" | "answer-sheet-v2" | "answer-sheet-v3";
  maxScore: number;
  passed: boolean;
  questionResults?: AnswerSheetQuestionResult[];
  schemaVersion: "1.0" | "2.0" | "3.0";
  score: number;
  standardAnswers?: Record<string, AnswerSheetPrivateAnswer>;
};

export type FormFieldOption = {
  id: string;
  label: string;
};

export type FormField = {
  allowOther?: boolean;
  id: string;
  label: string;
  maxLength?: number;
  maxSelections?: number;
  minLength?: number;
  minSelections?: number;
  options?: FormFieldOption[];
  required: boolean;
  type: FormFieldType;
};

export type FormFieldConfig = string | FormField;

export type NodeTemplateAsset = {
  assetId: string;
  contentType: string;
  originalName: string;
  sha256: string;
  sizeBytes: number;
};

export type FileReviewStep = {
  id: string;
  kind: "ai" | "score" | "manual";
  auditScriptId?: string;
  auditScriptName?: string;
  auditScriptType?: AuditScriptType;
  auditScriptParams?: Record<string, string | number | boolean>;
  auditScriptAcceptedExtensions?: string[];
  auditModelCardId?: string;
};

export type FileReviewConfigHistory = Record<string, {
  order: number;
  step: FileReviewStep;
  scripts: Record<string, Pick<FileReviewStep, "auditScriptParams" | "auditModelCardId">>;
}>;

export type AcademicFlowNode = {
  contentTemplates?: { requirement?: { format: "memory-markdown-v1" } };
  personalizedRequirement?: boolean;
  consistencyReview?: {
    mode: "observe" | "enforce";
    ruleText: string;
    generatedRuleText?: string;
    ruleSource?: "manual" | "llm";
    generatedAt?: string;
    modelCardId?: string;
    cells?: { sheet: string; cell: string; label: string }[];
  };
  fileReviewConfigHistory?: FileReviewConfigHistory;
  fileReviewSteps?: Array<"ai" | "manual" | FileReviewStep>;
  branches?: Array<{ id: string; label: string }>;
  answerSheet?: AnswerSheetConfig;
  answerSheetAuthoring?: AnswerSheetAuthoring;
  auditScriptAcceptedExtensions?: string[];
  auditScriptId?: string;
  auditModelCardId?: string;
  auditScriptName: string;
  auditScriptType: AuditScriptType;
  auditScriptParams?: Record<string, string | number | boolean>;
  deadlineAt?: string | null;
  fileExtensions: string;
  fileIdentityRule?: {
    filenamePattern: string;
    mode: "strict" | "warn";
    verifyDocumentIdentity: boolean;
    documentIdentityFields?: ("studentNo" | "name")[];
  };
  fileLimitMb: string;
  id: string;
  infoFields: FormFieldConfig[];
  kind: AcademicFlowNodeKind;
  memoryFill?: {
    fields?: {
      fieldId: string;
      predicate: string;
      sourcePolicy?: "approved_flow" | "student_chat";
      sourceForm?: { flowVersionId: string; nodeKey: string; fieldId: string };
    }[];
    cells?: { fieldId: string; sheetName: string; cellAddress: string }[];
    templateSha256?: string;
  };
  requirement: string;
  scanAuditEnabled?: boolean;
  scanAuditMode?: "pass_fail" | "score";
  scanAuditPrompt?: string;
  scanAuditThreshold?: number;
  startAt?: string | null;
  status: AcademicFlowNodeStatus;
  templateAsset?: NodeTemplateAsset | null;
  referenceAsset?: NodeTemplateAsset | null;
  referenceAssets?: NodeTemplateAsset[];
  title: string;
  x: number;
  y: number;
};

export type AcademicFlowEdge = {
  id: string;
  source: string;
  sourcePort?: AcademicFlowPort;
  target: string;
  targetPort?: AcademicFlowPort;
};

export type AcademicFlowConfig = {
  contentTemplates?: { description?: { format: "memory-markdown-v1"; source?: string } };
  personalizedDescription?: boolean;
  edges: AcademicFlowEdge[];
  nodes: AcademicFlowNode[];
};

export type AcademicProcess = {
  editableNodeFields?: Partial<Record<AcademicFlowNodeKind, Array<keyof AcademicFlowNode>>>;
  answerSheetKeys: Record<string, AnswerSheetPrivateKey>;
  createdAt: string;
  description: string;
  draftConfig: AcademicFlowConfig;
  edges: AcademicFlowEdge[];
  hasUnpublishedChanges: boolean;
  groupId: string | null;
  id: string;
  name: string;
  nodes: AcademicFlowNode[];
  published: boolean;
  publishedNodeIds: string[];
  publishedVersionId?: string;
  publishedVersionNo?: number;
  serverId?: string;
};

export type Stats = {
  failed: number;
  overwritten: number;
  submitted: number;
  temporary: number;
  total: number;
  unsubmitted: number;
};
