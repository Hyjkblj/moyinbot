import { MemoryDocumentFeedback } from "./MemoryDocumentFeedback";
import { DialogCloseButton } from "../../components/ui/DialogCloseButton";
import { StatefulButton, type ButtonState } from "../../components/ui/StatefulButton";
import { nodeReferences } from "./nodeReferences";
import type { NodeTemplateAsset } from "../../types";
import { saveExcelMemoryFile, saveStudentFile } from "./saveStudentFile";
import { FileReviewDialog } from "./FileReviewDialog";
import { hasSequentialManualReview } from "./FileReviewStepsEditor";
import { ManualFeedbackList } from "./ManualFeedbackList";
import { ManualReviewDialog } from "./ManualReviewDialog";
import { useCallback, useEffect, useId, useLayoutEffect, useMemo, useRef, useState, type DragEvent as ReactDragEvent } from "react";
import Markdown from "react-markdown";
import { CompletedReviewFeedback, ReviewProgress } from "./ReviewProgress";
import { AnnouncementMarkdown } from "./AnnouncementMarkdown";
import { PersonalizedContent } from "./PersonalizedContent";
import { FileFormatIcon } from "./FileFormatIcon";

import type { AcademicFlowNode } from "../../types";
import { ApiError, FLOW_PREVIEW_TOKEN_KEY, workflowApi } from "./api";
import { MemoryWorkbookHeaders } from "./MemoryWorkbookHeaders";
import type { MemoryAuditField } from "./runtimeTypes";
import { formatFormAnswer, normalizeFormFields, validateFormAnswers } from "./formFields";
import { useWorkAssistant } from "./WorkAssistantContext";
import { answerSheetMaxScore, validateAnswerSheetSubmission } from "./answerSheet";
import { projectAnswerSheetAnswers } from "./answerSheetAnswerProjection";
import { getVisibleAnswerSheetQuestions } from "./answerSheetConditions";
import { AnswerSheetGradeResult, countUnansweredQuestions, RuntimeAnswerSheet } from "./RuntimeAnswerSheet";
import { ReadonlyFormFields, RuntimeFormFields } from "./RuntimeFormFields";
import "./studentFormDialog.css";
import {
  getScanFilenameError,
  getScanSubmitBlocker,
  ScanUploadWorkspace,
} from "./ScanUploadWorkspace";
import type {
  ExcelMemoryState,
  MemoryFillPreviewResponse,
  MemoryFillPreviewPayload,
  RuntimeFlowInstance,
  RuntimeNodeInstance,
  RuntimeScanFile,
  RuntimeNodeStatus,
} from "./runtimeTypes";
import { StudentFlowTopology } from "./StudentFlowTopology";
import { useTaskSequenceCapture } from "./useTaskSequenceCapture";

const statusLabels: Record<RuntimeNodeStatus, string> = {
  skipped: "未选择",
  approved: "已通过",
  audit_error: "审核异常",
  available: "可填写",
  draft: "已暂存",
  expired: "已截止",
  locked: "待开放",
  rejected: "已退回",
  reviewing: "审核中",
  scheduled: "定时开放",
  submitted: "已提交",
};

const writableStatuses = new Set<RuntimeNodeStatus>(["available", "draft", "rejected"]);

export function StudentRuntimePage({
  initialInstance,
  instanceId,
  onHome,
  preview = false,
  sequenceEnabled = true,
}: {
  initialInstance?: RuntimeFlowInstance | null;
  instanceId: string;
  onHome: () => void;
  preview?: boolean;
  sequenceEnabled?: boolean;
}) {
  const sequenceCapture = useTaskSequenceCapture(instanceId, preview || !sequenceEnabled);
  const [instance, setInstance] = useState<RuntimeFlowInstance | null>(initialInstance ?? null);
  const [drafts, setDrafts] = useState<Record<string, Record<string, unknown>>>({});
  const [notice, setNotice] = useState("");
  const [actionWarning, setActionWarning] = useState("");
  const [busyNodeId, setBusyNodeId] = useState<string | null>(null);
  const [previewReviewNode, setPreviewReviewNode] = useState<string | null>(null);
  const [activeNodeKey, setActiveNodeKey] = useState<string | null>(null);
  const [amendingNodeId, setAmendingNodeId] = useState<string | null>(null);
  const [fieldErrorsByNode, setFieldErrorsByNode] = useState<
    Record<string, Record<string, string>>
  >({});
  const formDraftRevisions = useRef(new Map<string, number>());
  const formDraftChanges = useRef(new Map<string, Record<string, unknown>>());
  const locallyUploadedFiles = useRef(new Set<string>());
  const nodeOpenRequest = useRef(0);

  useEffect(() => {
    if (initialInstance?.id === instanceId) {
      if (!preview) {
        workflowApi.prepareMemoryFill(instanceId).then(setInstance).catch(() => undefined);
      }
      return;
    }
    let cancelled = false;
    (preview ? workflowApi.getInstance(instanceId) : workflowApi.prepareMemoryFill(instanceId))
      .then((value) => {
        if (!cancelled) setInstance(value);
      })
      .catch((reason: Error) => {
        if (!cancelled) setNotice(reason.message);
      });
    return () => {
      cancelled = true;
    };
  }, [initialInstance, instanceId]);

  useEffect(() => {
    if (!instance) return;
    setDrafts((current) => {
      const next = { ...current };
      for (const node of instance.nodeInstances) {
        if (!(node.id in next)) {
          const configNode = instance.config.nodes.find((item) => item.id === node.nodeKey);
          next[node.id] = configNode?.kind === "branch" && node.requiresResubmission && node.draft.branchId
            ? node.draft
            : configNode?.kind === "branch" && node.submission.branchId
            ? node.submission
            : configNode?.kind === "answer_sheet" && Object.keys(node.draft).length === 0
              ? node.submission
              : node.draft;
        }
      }
      return next;
    });
  }, [instance]);

  const isAwaitingReview = Boolean(
    instance?.nodeInstances.some(
      (node) => node.status === "reviewing" || node.status === "submitted",
    ),
  );
  const isPreparingMemory = Boolean(
    instance?.nodeInstances.some((node) => node.memoryPrefillStatus === "queued"
      || node.memoryPrefillStatus === "running"),
  );

  useEffect(() => {
    if (!isPreparingMemory) return;
    let cancelled = false;
    const refresh = () => {
      const requestVersion = nodeOpenRequest.current;
      void workflowApi.getInstance(instanceId).then((value) => {
        if (!cancelled && requestVersion === nodeOpenRequest.current) setInstance(value);
      }).catch(() => undefined);
    };
    const timer = window.setInterval(refresh, 1_000);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
  }, [instanceId, isPreparingMemory]);

  useEffect(() => {
    if (!isAwaitingReview) return;
    let cancelled = false;
    const poll = () => {
      const openVersion = nodeOpenRequest.current;
      workflowApi
        .getInstance(instanceId)
        .then((value) => {
          if (!cancelled && openVersion === nodeOpenRequest.current) {
            setInstance(value);
            setNotice("");
          }
        })
        .catch(() => {
          if (!cancelled && openVersion === nodeOpenRequest.current) {
            setNotice("审核状态暂时无法刷新，系统将自动重试");
          }
        });
    };
    const timer = window.setInterval(poll, 2_000);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
  }, [instanceId, isAwaitingReview]);

  useEffect(() => {
    const nextStart = instance?.nodeInstances
      .filter((node) => node.status === "scheduled" && node.effectiveStartAt)
      .map((node) => new Date(node.effectiveStartAt as string).getTime())
      .filter((value) => Number.isFinite(value) && value > Date.now())
      .sort((left, right) => left - right)[0];
    if (!nextStart) return;
    const delay = Math.min(nextStart - Date.now() + 250, 2_147_000_000);
    const timer = window.setTimeout(() => {
      const openVersion = nodeOpenRequest.current;
      workflowApi.getInstance(instanceId).then((value) => {
        if (openVersion === nodeOpenRequest.current) setInstance(value);
      }).catch((reason: Error) => {
        if (openVersion === nodeOpenRequest.current) setNotice(reason.message);
      });
    }, delay);
    return () => window.clearTimeout(timer);
  }, [instance, instanceId]);

  const runtimeByKey = useMemo(
    () => new Map(instance?.nodeInstances.map((node) => [node.nodeKey, node]) ?? []),
    [instance],
  );
  const activeNode = instance?.config.nodes.find((node) => node.id === activeNodeKey) ?? null;
  const activeRuntime = activeNodeKey ? runtimeByKey.get(activeNodeKey) ?? null : null;

  const openNode = (nodeKey: string) => {
    nodeOpenRequest.current += 1;
    setActiveNodeKey(nodeKey);
  };

  const beginFormAmendment = (runtime: RuntimeNodeInstance) => {
    const initialDraft = Object.keys(runtime.draft).length > 0
      ? runtime.draft
      : runtime.submission;
    setDrafts((current) => ({
      ...current,
      [runtime.id]: structuredClone(initialDraft),
    }));
    formDraftChanges.current.delete(runtime.id);
    setAmendingNodeId(runtime.id);
  };

  const recoverMemoryPrefillRace = async (
    runtimeId: string,
  ): Promise<{ payload: Record<string, unknown>; revision: number } | null> => {
    const changes = formDraftChanges.current.get(runtimeId);
    if (!changes || Object.keys(changes).length === 0) return null;
    const latest = await workflowApi.getInstance(instanceId);
    const latestRuntime = latest.nodeInstances.find((node) => node.id === runtimeId);
    const latestNode = latest.config.nodes.find((node) => node.id === latestRuntime?.nodeKey);
    if (!latestRuntime || latestNode?.kind !== "form" || !latestRuntime.draftMemoryFill?.length) return null;
    const payload = { ...latestRuntime.draft, ...changes };
    setInstance(latest);
    setDrafts((current) => ({ ...current, [runtimeId]: payload }));
    formDraftRevisions.current.set(runtimeId, latestRuntime.draftRevision ?? 0);
    return { payload, revision: latestRuntime.draftRevision ?? 0 };
  };

  const isStaleDraftError = (reason: unknown): reason is ApiError =>
    reason instanceof ApiError && reason.status === 409 && reason.message.includes("草稿已更新");

  const updateDraft = (
    runtimeId: string,
    field: string,
    value: unknown,
    fieldId?: string,
    initialDraft?: Record<string, unknown>,
  ) => {
    sequenceCapture.change(runtimeId, field, (initialDraft ?? drafts[runtimeId])?.[field], value, fieldId);
    setDrafts((current) => ({
      ...current,
      [runtimeId]: { ...(initialDraft ?? current[runtimeId] ?? {}), [field]: value },
    }));
    if (fieldId) {
      setFieldErrorsByNode((current) => {
        if (!current[runtimeId]?.[fieldId]) return current;
        const nextNodeErrors = { ...current[runtimeId] };
        delete nextNodeErrors[fieldId];
        return { ...current, [runtimeId]: nextNodeErrors };
      });
    }
  };

  const refreshRuntimeDraft = async (runtimeId: string) => {
    const next = await workflowApi.getInstance(instanceId);
    setInstance(next);
    const updated = next.nodeInstances.find((node) => node.id === runtimeId);
    if (updated) {
      setDrafts((current) => ({
        ...current,
        [runtimeId]: updated.draft,
      }));
      formDraftRevisions.current.delete(runtimeId);
      formDraftChanges.current.delete(runtimeId);
      locallyUploadedFiles.current.delete(runtimeId);
      setFieldErrorsByNode((current) => ({ ...current, [runtimeId]: {} }));
    }
  };

  const save = async (runtime: RuntimeNodeInstance) => {
    sequenceCapture.flush();
    setBusyNodeId(runtime.id);
    setNotice("");
    setActionWarning("");
    try {
      let payload = activeDraft(runtime);
      let revision = formDraftRevisions.current.get(runtime.id) ?? runtime.draftRevision;
      let next;
      try {
        next = await workflowApi.saveNodeDraft(runtime.id, payload, revision);
      } catch (reason) {
        if (!isStaleDraftError(reason)) throw reason;
        const recovered = await recoverMemoryPrefillRace(runtime.id);
        if (!recovered) throw reason;
        payload = recovered.payload;
        revision = recovered.revision;
        next = await workflowApi.saveNodeDraft(runtime.id, payload, revision);
      }
      setInstance(next);
      const saved = next.nodeInstances.find((node) => node.id === runtime.id);
      if (saved && getDraftFile(saved.draft.file)?.fileId === getDraftFile(drafts[runtime.id]?.file)?.fileId) {
        locallyUploadedFiles.current.delete(runtime.id);
      }
      if (saved && next.config.nodes.find((node) => node.id === runtime.nodeKey)?.kind === "form") {
        formDraftRevisions.current.delete(runtime.id);
        formDraftChanges.current.delete(runtime.id);
        setDrafts((current) => ({ ...current, [runtime.id]: saved.draft }));
      }
      return true;
    } catch (reason) {
      setActionWarning(reason instanceof Error ? reason.message : "暂存失败");
      return false;
    } finally {
      setBusyNodeId(null);
    }
  };

  const uploadFile = async (runtime: RuntimeNodeInstance, file: File) => {
    setBusyNodeId(runtime.id);
    setNotice("");
    try {
      const uploaded = await workflowApi.uploadFile(runtime.id, file);
      locallyUploadedFiles.current.add(runtime.id);
      setDrafts((current) => ({
        ...current,
        [runtime.id]: {
          ...(current[runtime.id] ?? {}),
          file: {
            fileId: uploaded.fileId,
            name: uploaded.originalName,
            size: uploaded.sizeBytes,
            type: uploaded.contentType,
          },
        },
      }));
      if (uploaded.filenameWarnings?.length) {
        setNotice(uploaded.filenameWarnings.join(" "));
      }
    } catch (reason) {
      const message = reason instanceof Error ? reason.message : "文件上传失败";
      setNotice("");
      throw reason instanceof Error ? reason : new Error(message);
    } finally {
      setBusyNodeId(null);
    }
  };

  const submit = async (runtime: RuntimeNodeInstance) => {
    sequenceCapture.flush();
    setBusyNodeId(runtime.id);
    setNotice("");
    setActionWarning("");
    try {
      let payload = activeDraft(runtime);
      let revision = formDraftRevisions.current.get(runtime.id) ?? runtime.draftRevision;
      const idempotencyKey = `${runtime.id}-${Date.now()}`;
      let next;
      try {
        next = await workflowApi.submitNode(
          runtime.id, payload, idempotencyKey, revision,
        );
      } catch (reason) {
        if (!isStaleDraftError(reason)) throw reason;
        const recovered = await recoverMemoryPrefillRace(runtime.id);
        if (!recovered) throw reason;
        payload = recovered.payload;
        revision = recovered.revision;
        next = await workflowApi.submitNode(runtime.id, payload, idempotencyKey, revision);
      }
      setInstance(next);
      formDraftRevisions.current.delete(runtime.id);
      formDraftChanges.current.delete(runtime.id);
      locallyUploadedFiles.current.delete(runtime.id);
      setFieldErrorsByNode((current) => ({ ...current, [runtime.id]: {} }));
      const submittedNode = next.nodeInstances.find((node) => node.id === runtime.id);
      const submittedConfigNode = next.config.nodes.find((node) => node.id === runtime.nodeKey);
      if (submittedConfigNode?.kind === "answer_sheet" && submittedNode) {
        setDrafts((current) => ({
          ...current,
          [runtime.id]: Object.keys(submittedNode.draft).length > 0
            ? submittedNode.draft
            : submittedNode.submission,
        }));
      }
      if (submittedNode?.status === "approved") {
        setAmendingNodeId(null);
      }
      return true;
    } catch (reason) {
      if (reason instanceof ApiError && Object.keys(reason.fieldErrors).length > 0) {
        sequenceCapture.validation(runtime.id, reason.fieldErrors);
        setFieldErrorsByNode((current) => ({
          ...current,
          [runtime.id]: reason.fieldErrors,
        }));
      }
      setActionWarning(reason instanceof Error ? reason.message : "提交失败");
      return false;
    } finally {
      setBusyNodeId(null);
    }
  };

  const activeDraft = (runtime: RuntimeNodeInstance) => {
    if (activeNode?.kind === "form" && !formDraftRevisions.current.has(runtime.id) && amendingNodeId !== runtime.id) {
      return runtime.draft;
    }
    if (activeNode?.kind === "file" && !locallyUploadedFiles.current.has(runtime.id)) return runtime.draft;
    return drafts[runtime.id] ?? runtime.draft;
  };

  const confirmConsistency = async (runtime: RuntimeNodeInstance) => {
    const confirmation = runtime.audit?.confirmation;
    if (!confirmation) return;
    setBusyNodeId(runtime.id);
    setNotice("");
    setActionWarning("");
    try {
      await workflowApi.confirmConsistency(runtime.id, {
        operationId: crypto.randomUUID(),
        submissionId: confirmation.submissionId,
        targetFingerprint: confirmation.targetFingerprint,
        conflictFingerprint: confirmation.conflictFingerprint,
        items: confirmation.items.map((item) => ({ itemRef: item.itemRef })),
      });
      setInstance(await workflowApi.getInstance(instanceId));
    } catch (reason) {
      setActionWarning(reason instanceof Error ? reason.message : "确认失败，请稍后重试");
    } finally {
      setBusyNodeId(null);
    }
  };

  const retryAudit = async (runtime: RuntimeNodeInstance) => {
    setBusyNodeId(runtime.id);
    setNotice("");
    setActionWarning("");
    try {
      setInstance(await workflowApi.retryAudit(runtime.id));
    } catch (reason) {
      setActionWarning(reason instanceof Error ? reason.message : "重新审核失败");
    } finally {
      setBusyNodeId(null);
    }
  };

  const downloadTemplate = async (runtime: RuntimeNodeInstance) => {
    setBusyNodeId(runtime.id);
    setNotice("");
    setActionWarning("");
    try {
      if (!await saveStudentFile("template", runtime.id, runtime.template?.originalName || "填写模板")) return;
      await workflowApi.downloadNodeTemplate(runtime.id);
      setInstance(await workflowApi.getInstance(instanceId));
    } catch (reason) {
      setActionWarning(reason instanceof Error ? reason.message : "模板下载失败");
    } finally {
      setBusyNodeId(null);
    }
  };

  const downloadFile = async (runtime: RuntimeNodeInstance, fileId: string) => {
    setBusyNodeId(runtime.id);
    setNotice("");
    setActionWarning("");
    try {
      const candidates = [runtime.draft.file, runtime.submission.file, ...(Array.isArray(runtime.submission.scans) ? runtime.submission.scans : [])];
      const file = candidates.find((item) => item && typeof item === "object" && "fileId" in item && item.fileId === fileId) as { name?: string } | undefined;
      await saveStudentFile("file", fileId, file?.name || "下载文件");
    } catch (reason) {
      setActionWarning(reason instanceof Error ? reason.message : "文件下载失败");
    } finally {
      setBusyNodeId(null);
    }
  };

  if (!instance) {
    return (
      <main className="student-runtime-page">
        <section className="runtime-loading">
          <strong>正在读取填写进度</strong>
          <p>{notice || "请稍候"}</p>
        </section>
      </main>
    );
  }

  return (
    <main className="student-runtime-page" onBlurCapture={sequenceCapture.flush}
      onCompositionStartCapture={sequenceCapture.onCompositionStart} onCompositionEndCapture={sequenceCapture.onCompositionEnd}>
      {sequenceCapture.captureNotice ? <p role="status">{sequenceCapture.captureNotice}</p> : null}
      <header className="student-runtime-header runtime-header-redesign">
        <button
          aria-label={preview ? "关闭预览" : "返回我的流程"}
          className="runtime-home-button"
          onClick={() => {
            if (!preview) {
              onHome();
              return;
            }
            window.sessionStorage.removeItem(FLOW_PREVIEW_TOKEN_KEY);
            window.close();
          }}
          title={preview ? "关闭预览" : "返回首页"}
          type="button"
        >
          <svg aria-hidden="true" viewBox="0 0 24 24">
            <path d="M15 18l-6-6 6-6" />
          </svg>
        </button>
        <h1 className="runtime-inline-title" title={instance.name}>{instance.name}</h1>
        <strong className={`runtime-overall-status ${instance.status}`}>{instance.status === "completed" ? "全部完成" : "填写中"}</strong>
        <span className="runtime-inline-progress">{instance.nodeInstances.filter(node => node.status === "approved").length} / {instance.nodeInstances.filter(node => node.status !== "skipped").length}<span> 已通过</span></span>
        {instance.description && <details className="runtime-header-description">
          <summary aria-label="流程说明"><span aria-hidden="true">ⓘ</span><span className="runtime-description-label">说明</span></summary>
          {instance.config.personalizedDescription && !preview ? <PersonalizedContent key={instance.id} instanceId={instance.id} /> : <p>{instance.description}</p>}
        </details>}
        <div className="runtime-inline-identity" aria-label={preview ? "学生预览身份" : "学生身份"}>
          <span aria-hidden="true" className="runtime-student-avatar">{instance.student.name.slice(0, 1) || "学"}</span>
          <strong>{instance.student.name}</strong><small>{instance.student.studentNo}</small>
        </div>
      </header>
      {notice ? (
        <section className="runtime-notice" aria-live="polite">
          {notice}
        </section>
      ) : null}
      <StudentFlowTopology
        edges={instance.config.edges}
        nodes={instance.config.nodes}
        onOpenNode={(nodeKey) => void openNode(nodeKey)}
        preview={preview}
        runtimeNodes={instance.nodeInstances}
      />
      {activeNode && activeRuntime ? (
        <RuntimeNodeDialog
          amendingApprovedForm={amendingNodeId === activeRuntime.id}
          busy={busyNodeId === activeRuntime.id}
          draft={activeDraft(activeRuntime)}
          hasUnsavedFormEdits={formDraftRevisions.current.has(activeRuntime.id)}
          fieldErrors={fieldErrorsByNode[activeRuntime.id] ?? {}}
          key={activeRuntime.id}
          instanceId={instance.id}
          flowName={instance.name}
          flowVersionId={instance.flowVersionId}
          formConditionValues={getRuntimeFormConditionValues(instance)}
          studentIdentity={instance.student}
          preview={preview}
          node={activeNode}
          onBeginFormAmendment={() => beginFormAmendment(activeRuntime)}
          onClose={() => {
            nodeOpenRequest.current += 1;
            setActiveNodeKey(null);
            setAmendingNodeId(null);
          }}
          onDownloadFile={(fileId) => void downloadFile(activeRuntime, fileId)}
          onDownloadTemplate={() => void downloadTemplate(activeRuntime)}
          onMemoryFillApplied={() => refreshRuntimeDraft(activeRuntime.id)}
          onSave={() => save(activeRuntime)}
          onRetryAudit={() => void retryAudit(activeRuntime)}
          onConfirmConsistency={() => void confirmConsistency(activeRuntime)}
          onRefreshGrade={async () => { setInstance(await workflowApi.getInstance(instanceId)); }}
          onValidationFailed={(errors) => sequenceCapture.validation(activeRuntime.id, errors)}
          onSubmit={() => submit(activeRuntime)}
          onUploadFile={(file) => uploadFile(activeRuntime, file)}
          onUpdate={(field, value, fieldId) => {
            const initialDraft = activeDraft(activeRuntime);
            if (activeNode.kind === "form" && !formDraftRevisions.current.has(activeRuntime.id)) {
              formDraftRevisions.current.set(activeRuntime.id, activeRuntime.draftRevision ?? 0);
            }
            if (activeNode.kind === "form") {
              const changes = formDraftChanges.current.get(activeRuntime.id) ?? {};
              changes[field] = value;
              formDraftChanges.current.set(activeRuntime.id, changes);
            }
            updateDraft(activeRuntime.id, field, value, fieldId, activeNode.kind === "form" ? initialDraft : undefined);
          }}
          onPreviewReview={preview && hasSequentialManualReview(activeNode) ? () => setPreviewReviewNode(activeNode.id) : undefined}
          runtime={activeRuntime}
        />
      ) : null}
      {previewReviewNode ? (() => {
        const closeReview = () => { setPreviewReviewNode(null); void workflowApi.getInstance(instanceId).then(setInstance).catch((reason: Error) => setNotice(reason.message)); };
        return hasSequentialManualReview(instance.config.nodes.find((node) => node.id === previewReviewNode))
          ? <FileReviewDialog nodeKey={previewReviewNode} versionId={instance.flowVersionId} allowBulkDownload={false} onClose={closeReview} />
          : <ManualReviewDialog nodeKey={previewReviewNode} versionId={instance.flowVersionId} onClose={closeReview} />;
      })() : null}
      {actionWarning ? (
        <RuntimeWarningDialog
          category="操作提示"
          idPrefix="runtime-action-warning"
          message={actionWarning}
          onClose={() => setActionWarning("")}
          title="操作未完成"
        />
      ) : null}
    </main>
  );
}

function RuntimeNodeDialog({
  amendingApprovedForm,
  busy,
  draft,
  hasUnsavedFormEdits,
  fieldErrors,
  instanceId,
  flowName,
  flowVersionId,
  formConditionValues,
  preview,
  node,
  onPreviewReview,
  onBeginFormAmendment,
  onClose,
  onDownloadFile,
  onDownloadTemplate,
  onMemoryFillApplied,
  onSave,
  onRetryAudit,
  onConfirmConsistency,
  onRefreshGrade,
  onSubmit,
  onValidationFailed,
  onUploadFile,
  onUpdate,
  runtime,
  studentIdentity,
}: {
  amendingApprovedForm: boolean;
  busy: boolean;
  draft: Record<string, unknown>;
  hasUnsavedFormEdits: boolean;
  fieldErrors: Record<string, string>;
  instanceId: string;
  flowName: string;
  flowVersionId: string;
  formConditionValues: Record<string, Record<string, unknown>>;
  preview: boolean;
  node: AcademicFlowNode;
  onPreviewReview?: () => void;
  onBeginFormAmendment: () => void;
  onClose: () => void;
  onDownloadFile: (fileId: string) => void;
  onDownloadTemplate: () => void;
  onMemoryFillApplied: () => Promise<void>;
  onSave: () => Promise<boolean>;
  onRetryAudit: () => void;
  onConfirmConsistency: () => void;
  onRefreshGrade: () => Promise<void>;
  onSubmit: () => Promise<boolean>;
  onValidationFailed: (errors: Record<string, string>) => void;
  onUploadFile: (file: File) => Promise<void>;
  onUpdate: (field: string, value: unknown, fieldId?: string) => void;
  runtime: RuntimeNodeInstance;
  studentIdentity: { name: string; studentNo: string };
}) {
  const { open: assistantOpen, register } = useWorkAssistant();
  const [assistantHost, setAssistantHost] = useState<HTMLDivElement | null>(null);
  const workspaceRef = useRef<HTMLDivElement>(null);
  const visitKey = useId();
  // HY-MODIFIED: real request outcomes drive the two independent button states.
  const [actionStates, setActionStates] = useState<{ save: ButtonState; submit: ButtonState }>({ save: "idle", submit: "idle" });
  const actionPending = useRef(false);
  const actionGeneration = useRef(0);
  const identityFilenameHint = node.fileIdentityRule?.filenamePattern
    ?.split("{{学号}}").join(studentIdentity.studentNo)
    .split("{{姓名}}").join(studentIdentity.name);
  const actionResetTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  useEffect(() => () => {
    actionGeneration.current += 1;
    if (actionResetTimer.current !== null) clearTimeout(actionResetTimer.current);
  }, []);
  const runNodeAction = async (kind: "save" | "submit") => {
    if (actionPending.current || busy) return;
    actionPending.current = true;
    const generation = actionGeneration.current;
    if (actionResetTimer.current !== null) clearTimeout(actionResetTimer.current);
    setActionStates({ save: "idle", submit: "idle", [kind]: "loading" });
    try {
      const succeeded = await (kind === "save" ? onSave() : onSubmit());
      if (actionGeneration.current !== generation) return;
      setActionStates({ save: "idle", submit: "idle", [kind]: succeeded ? "success" : "error" });
      if (succeeded) {
        actionResetTimer.current = setTimeout(() => {
          setActionStates({ save: "idle", submit: "idle" });
        }, 2200);
      }
    } catch {
      if (actionGeneration.current === generation) {
        setActionStates({ save: "idle", submit: "idle", [kind]: "error" });
      }
    } finally {
      actionPending.current = false;
    }
  };
  useEffect(() => { workspaceRef.current?.querySelector<HTMLElement>(".runtime-node-dialog > header > button")?.focus(); }, []);
  useEffect(() => {
    const workspace = workspaceRef.current;
    if (!workspace) return;
    // Portal children share the DOM dialog, but not this component's React ancestry.
    const trapTab = (event: KeyboardEvent) => {
      if (event.key !== "Tab" || event.defaultPrevented || document.querySelector('dialog[open], [role="alertdialog"]')) return;
      const focusable = Array.from(workspace.querySelectorAll<HTMLElement>('button:not(:disabled), input:not(:disabled), textarea:not(:disabled), select:not(:disabled), summary, [tabindex="0"]'))
        .filter((element) => element.getClientRects().length > 0);
      const first = focusable[0], last = focusable[focusable.length - 1];
      if (event.shiftKey && (document.activeElement === first || !workspace.contains(document.activeElement))) {
        event.preventDefault(); last?.focus();
      } else if (!event.shiftKey && (document.activeElement === last || !workspace.contains(document.activeElement))) {
        event.preventDefault(); first?.focus();
      }
    };
    workspace.addEventListener("keydown", trapTab);
    return () => workspace.removeEventListener("keydown", trapTab);
  }, []);
  useEffect(() => {
    const handleEscape = (event: KeyboardEvent) => {
      if (event.key !== "Escape" || event.defaultPrevented || event.isComposing) return;
      if (document.querySelector('dialog[open], [role="alertdialog"]')) return;
      event.preventDefault();
      closeNode();
    };
    window.addEventListener("keydown", handleEscape);
    return () => window.removeEventListener("keydown", handleEscape);
  });

  const [isDraggingFile, setIsDraggingFile] = useState(false);
  const [isUploadingFile, setIsUploadingFile] = useState(false);
  const [fileWarning, setFileWarning] = useState<{
    message: string;
    title: string;
  } | null>(null);
  const [uploadingFileName, setUploadingFileName] = useState("");
  const [clock, setClock] = useState(Date.now());
  const [submitAttempted, setSubmitAttempted] = useState(false);
  const gradeDialogRef = useRef<HTMLDialogElement>(null);
  const [gradeLoading, setGradeLoading] = useState(false);
  const [gradeError, setGradeError] = useState("");
  const viewGrade = async () => {
    setGradeLoading(true);
    setGradeError("");
    gradeDialogRef.current?.showModal();
    try {
      await onRefreshGrade();
    } catch (reason) {
      setGradeError(reason instanceof Error ? reason.message : "分数加载失败，请重试");
    } finally {
      setGradeLoading(false);
    }
  };
  const submitConfirmationRef = useRef<HTMLDialogElement>(null);
  const [templateDownloadAttention, setTemplateDownloadAttention] = useState(false);
  const templateRowRef = useRef<HTMLElement>(null);
  const templateDownloadButtonRef = useRef<HTMLButtonElement>(null);
  const templateDownloadAttentionFrameRef = useRef<number | null>(null);
  const templateDownloadAttentionTimerRef = useRef<number | null>(null);
  const [touchedFieldIds, setTouchedFieldIds] = useState<Set<string>>(() => new Set());
  const [scanState, setScanState] = useState<{ scans: RuntimeScanFile[]; uploading: boolean }>({ scans: [], uploading: false });
  const updateScanState = useCallback((value: { scans: RuntimeScanFile[]; uploading: boolean }) => setScanState(value), []);
  const [replacingAuditMaterial, setReplacingAuditMaterial] = useState(false);
  const [memoryFillStatus, setMemoryFillStatus] = useState<MemoryFillPreviewResponse["status"] | null>(null);
  const [memoryFillPreview, setMemoryFillPreview] = useState<MemoryFillPreviewPayload | null>(null);
  const [memoryFillSelectedItemRefs, setMemoryFillSelectedItemRefs] = useState<Set<string>>(() => new Set());
  const [memoryFillBusy, setMemoryFillBusy] = useState(false);
  const [applyingMemoryFill, setApplyingMemoryFill] = useState(false);
  const [applicationUncertain, setApplicationUncertain] = useState(false);
  const [memoryFillError, setMemoryFillError] = useState("");
  const [editedMemoryFieldIds, setEditedMemoryFieldIds] = useState<Set<string>>(() => new Set());
  const memoryFillOperationRef = useRef<string | null>(null);
  const memoryFillPollTimerRef = useRef<number | null>(null);
  const pendingApplicationRef = useRef(false);
  const approvedForm = runtime.status === "approved" && node.kind === "form";
  const awaitingReview = runtime.status === "reviewing" || runtime.status === "submitted";
  const deadlinePassed = Boolean(
    runtime.effectiveDeadline
      && new Date(runtime.effectiveDeadline).getTime() <= clock,
  );
  const canReplaceAuditMaterial = runtime.status === "audit_error"
    && ["file", "confirmation"].includes(node.kind) && !deadlinePassed;
  const canAmendApprovedForm = approvedForm && !deadlinePassed;
  const canRetryApprovedAnswerSheet = runtime.status === "approved"
    && node.kind === "answer_sheet"
    && runtime.attemptsRemaining !== 0
    && !deadlinePassed;
  const writable = writableStatuses.has(runtime.status) || (
    approvedForm && amendingApprovedForm && !deadlinePassed
  ) || canRetryApprovedAnswerSheet || (canReplaceAuditMaterial && replacingAuditMaterial);
  const answerSheetAttemptsExhausted = node.kind === "answer_sheet"
    && runtime.attemptsRemaining === 0;
  const effectivelyWritable = writable && !answerSheetAttemptsExhausted;
  const expiredAnswerSheetSubmission = node.kind === "answer_sheet"
    && runtime.status === "expired"
    && Object.keys(runtime.submission).length > 0;
  const readonly = (runtime.status === "approved" || expiredAnswerSheetSubmission) && !writable;
  const completedBranch = readonly && node.kind === "branch";
  const completionLabel = expiredAnswerSheetSubmission
    ? "已截止 · 最后一次提交"
    : approvedForm ? "已完成 · 当前通过内容" : "已完成 · 提交内容已锁定";
  const answerSheetGradeCompletion = readonly && node.kind === "answer_sheet" && runtime.grade
    ? { label: completionLabel, submittedAt: formatDateTime(runtime.submittedAt) }
    : undefined;
  const displayedPayload = readonly || awaitingReview ? runtime.submission : draft;
  const fields = useMemo(() => normalizeFormFields(node.infoFields ?? [])
    .filter((field) => field.type === "text" || field.type === "textarea"), [node.infoFields]);
  const textIdsKey = JSON.stringify(fields.map((field) => field.id));
  const emptyIdsKey = JSON.stringify(fields.filter((field) => {
    const value = draft[field.answerKey];
    return value === null || value === undefined || (typeof value === "string" && !value.trim());
  }).map((field) => field.id));
  const referenceEnabled = !preview && node.kind === "form" && writableStatuses.has(runtime.status) && !deadlinePassed;
  const persistedRevision = useMemo(() => performance.now(), [runtime.draft]);
  const contextKey = JSON.stringify([instanceId, flowVersionId, runtime.id, runtime.attemptNo, runtime.status,
    runtime.effectiveDeadline, runtime.effectiveStartAt, persistedRevision, node.infoFields, referenceEnabled]);
  useLayoutEffect(() => {
    if (!assistantHost || preview) return;
    return register({
      kind: "student_node", key: contextKey, visitKey, instanceId, flowVersionId, flowName,
      nodeInstanceId: runtime.id, nodeKey: node.id, nodeTitle: node.title,
      attemptNo: runtime.attemptNo, status: runtime.status, statusLabel: statusLabels[runtime.status],
      auditSummary: runtime.status === "rejected" || runtime.status === "audit_error" ? runtime.audit?.reason ?? null : null,
      deadline: runtime.effectiveDeadline, referenceEnabled,
      textFieldIds: JSON.parse(textIdsKey) as string[], emptyFieldIds: JSON.parse(emptyIdsKey) as string[],
      host: assistantHost,
      locate: (fieldId) => window.requestAnimationFrame(() => {
        const field = Array.from(workspaceRef.current?.querySelectorAll<HTMLElement>("[data-form-field-id]") ?? [])
          .find((element) => element.dataset.formFieldId === fieldId);
        field?.scrollIntoView({ block: "center", behavior: window.matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth" });
        (field?.querySelector<HTMLElement>("input, textarea, select, button") ?? field)?.focus({ preventScroll: true });
      }),
      openReview: () => window.requestAnimationFrame(() => {
        const detail = workspaceRef.current?.querySelector<HTMLElement>("[data-assistant-review]");
        detail?.scrollIntoView({ block: "center", behavior: "auto" });
        detail?.focus({ preventScroll: true });
      }),
    });
  }, [assistantHost, register, contextKey, visitKey, instanceId, flowVersionId, flowName, runtime.id,
    runtime.attemptNo, runtime.status, runtime.effectiveDeadline, runtime.audit?.reason, node.id, node.title, referenceEnabled, textIdsKey, emptyIdsKey, preview]);
  useEffect(() => {
    if (!effectivelyWritable || !node.answerSheet?.displayRules) return;
    const previous = readRecord(draft.answers);
    const next = projectAnswerSheetAnswers(node.answerSheet, previous, formConditionValues);
    if (JSON.stringify(previous) !== JSON.stringify(next)) onUpdate("answers", next);
  }, [effectivelyWritable, node.answerSheet, draft.answers, formConditionValues, onUpdate]);
  const visibleAnswerSheetQuestions = node.kind === "answer_sheet" && node.answerSheet
    ? readonly && runtime.answerSheetVisibleIds ? node.answerSheet.questions.filter(q => runtime.answerSheetVisibleIds!.includes(q.id))
      : getVisibleAnswerSheetQuestions(
        node.answerSheet,
        readRecord(draft.answers),
        formConditionValues,
      )
    : [];
  const visibleAnswerSheetConfig = node.answerSheet
    ? { ...node.answerSheet, questions: visibleAnswerSheetQuestions }
    : null;
  const answerSheetTotalScore = node.kind === "answer_sheet" && visibleAnswerSheetConfig
    ? answerSheetMaxScore(visibleAnswerSheetConfig)
    : 0;
  const draftFile = getDraftFile(draft.file);
  const submittedFile = getDraftFile(runtime.submission.file);
  const needsFileReplacement = (runtime.status === "rejected" || runtime.status === "audit_error" || runtime.requiresResubmission) && Boolean(
    submittedFile?.fileId
      && (!draftFile?.fileId || draftFile.fileId === submittedFile.fileId),
  );
  const pendingFile = needsFileReplacement ? null : draftFile;
  const fileReady = Boolean(pendingFile?.fileId);
  const downloadableFile = readonly ? submittedFile : pendingFile ?? submittedFile;
  const downloadableFileId = typeof downloadableFile?.fileId === "string"
    ? downloadableFile.fileId
    : null;
  const downloadingPreviousFile = Boolean(
    downloadableFileId
      && downloadableFileId === submittedFile?.fileId
      && !fileReady,
  );
  const templateRequired = Boolean(runtime.template);
  const referenceFiles = nodeReferences(node);
  const automaticExcel = Boolean(runtime.automaticExcelMemory);
  const [excelState, setExcelState] = useState<ExcelMemoryState | null>(null);
  const [excelAction, setExcelAction] = useState(false);
  const [excelError, setExcelError] = useState("");
  const excelRequest = useRef(0);
  useEffect(() => {
    if (!automaticExcel || !effectivelyWritable) return;
    let disposed = false;
    let timer: number;
    const refresh = async () => {
      const sequence = ++excelRequest.current;
      try {
        const state = await workflowApi.excelMemoryState(runtime.id);
        if (!disposed && sequence === excelRequest.current) {
          setExcelState(state);
        }
      } catch (reason) {
        if (!disposed && sequence === excelRequest.current) {
          setExcelState(null);
        }
      } finally {
        if (!disposed) timer = window.setTimeout(refresh, 3500);
      }
    };
    void refresh();
    return () => {
      disposed = true;
      window.clearTimeout(timer);
    };
  }, [automaticExcel, effectivelyWritable, runtime.id]);
  const updateExcel = async (operation: () => Promise<ExcelMemoryState>) => {
    ++excelRequest.current;
    setExcelAction(true);
    setExcelError("");
    try {
      const state = await operation();
      ++excelRequest.current;
      setExcelState(state);
    } catch (reason) {
      setExcelError(reason instanceof Error ? reason.message : "Excel 操作失败，请重试");
    } finally {
      setExcelAction(false);
    }
  };
  const templateDownloaded = automaticExcel ? Boolean(excelState?.originalDownloaded) : runtime.templateDownloaded;
  const excelCopy = excelState?.copy;
  const excelSubmitBlocked = automaticExcel && (
    !excelState || ["queued", "running"].includes(excelState.status)
    || (excelState.status === "ready" && !excelCopy?.confirmed) || excelAction
  );
  const uploadUnlocked = !templateRequired || templateDownloaded;
  const fileBusy = busy || applyingMemoryFill || applicationUncertain || isUploadingFile || !uploadUnlocked;
  const scanRequired = node.kind === "confirmation" && (
    Boolean(runtime.template) || node.scanAuditEnabled === true || Boolean(node.fileReviewSteps?.length)
  );
  const scanBlocker = getScanSubmitBlocker({
    scanRequired,
    scans: scanState.scans,
    templateDownloaded: !runtime.template || runtime.templateDownloaded,
    uploading: scanState.uploading,
  });
  const scanFilenameError = scanRequired
    ? getScanFilenameError({
        filenames: scanState.scans.map((scan) => scan.originalName),
        templateFilename: runtime.template?.originalName ?? null,
      })
    : null;
  const unansweredCount = node.kind === "answer_sheet"
    ? countUnansweredQuestions(visibleAnswerSheetQuestions, draft)
    : 0;
  const answerSheetQuestionCount = visibleAnswerSheetQuestions.length;
  const answeredCount = node.kind === "answer_sheet"
    ? answerSheetQuestionCount - countUnansweredQuestions(visibleAnswerSheetQuestions, displayedPayload)
    : 0;
  const submitDisabled = busy || applyingMemoryFill || applicationUncertain
    || (node.kind === "branch" && !node.branches?.some((option) => option.id === draft.branchId))
    || (node.kind === "file" && (!uploadUnlocked || !fileReady || isUploadingFile || excelSubmitBlocked))
    || Boolean(scanBlocker);
  const clientFieldErrors = node.kind === "form"
    ? validateFormAnswers(node.infoFields, draft)
    : node.kind === "answer_sheet" && node.answerSheet
      ? validateAnswerSheetSubmission(node.answerSheet, draft, true, formConditionValues)
      : {};
  const configuredFieldIds = new Set(node.memoryFill?.fields
    ?.filter((field) => !field.sourceForm)
    .map((field) => field.fieldId));
  // The published acceptance flow may still carry the manual preview instruction.
  const requirement = node.kind === "form" && node.memoryFill?.fields?.some((field) => field.sourceForm)
    && node.requirement?.trim() === "先留空前三项，使用记忆填写获取建议。论文主要内容按实际情况填写。"
    ? "论文主要内容按实际情况填写。"
    : node.requirement;
  const normalizedFormFields = normalizeFormFields(node.infoFields ?? []);
  const memoryFillFieldIds = normalizedFormFields
    .filter((field) => configuredFieldIds.has(field.id) && isEmptyFormValue(draft[field.answerKey]))
    .map((field) => field.id);
  const workbookMemoryFill = !automaticExcel && node.kind === "file" && Boolean(node.memoryFill?.cells?.length)
    && Boolean(runtime.template && runtime.templateDownloaded);
  const memoryFillEnabled = !preview && writableStatuses.has(runtime.status) && !deadlinePassed
    && (workbookMemoryFill || (node.kind === "form" && configuredFieldIds.size > 0));
  const canStartMemoryFill = memoryFillEnabled && !busy && !isUploadingFile && !hasUnsavedFormEdits
    && (workbookMemoryFill ? !fileReady && !getDraftFile(runtime.draft.file)?.fileId : memoryFillFieldIds.length > 0);
  const displayedMemoryFill = preview ? [] : readonly || awaitingReview ? runtime.submissionMemoryFill ?? [] : (runtime.draftMemoryFill ?? []).filter((item) => {
    const field = normalizedFormFields.find(({ id }) => id === item.fieldId);
    return field && !editedMemoryFieldIds.has(item.fieldId)
      && formatFormAnswer(field, draft[field.answerKey]) === formatFormAnswer(field, runtime.draft[field.answerKey]);
  });
  const auditResults: MemoryAuditField[] = preview || runtime.requiresResubmission || replacingAuditMaterial
    ? [] : runtime.audit?.fieldResults ?? [];
  const formAuditResults = auditResults.filter((item) => normalizedFormFields.some((field) =>
    field.id === item.locator.fieldId
      && (readonly || JSON.stringify(displayedPayload[field.answerKey]) === JSON.stringify(runtime.submission[field.answerKey])),
  ));
  if (!preview && !runtime.requiresResubmission && runtime.audit?.consistencyOutcome && runtime.status === "reviewing" && !auditResults.length) {
    for (const field of normalizedFormFields) {
      const value = runtime.submission[field.answerKey];
      if (value != null && value !== "" && JSON.stringify(displayedPayload[field.answerKey]) === JSON.stringify(value)) {
        formAuditResults.push({ locator: { fieldId: field.id }, label: field.label, status: "reviewing" });
      }
    }
  }
  const workbookAuditResults = submittedFile?.fileId && (!pendingFile || pendingFile.fileId === submittedFile.fileId)
    ? auditResults.filter((item) => item.locator.fileId === submittedFile.fileId) : [];
  const auditDownloadHref = getDraftFileName(submittedFile).toLowerCase().endsWith(".xlsx") && workbookAuditResults.some((item) => item.locator.headerCell || item.label)
    && typeof submittedFile?.fileId === "string"
    ? `/api/workflow-runtime/node-instances/${encodeURIComponent(runtime.id)}/memory-audit-workbook/${encodeURIComponent(submittedFile.fileId)}`
    : "";
  const runtimeDraftFileId = getDraftFile(runtime.draft.file)?.fileId;
  const displayedMemoryFileSources = !preview && node.kind === "file"
    && typeof runtimeDraftFileId === "string"
    && pendingFile?.fileId === runtimeDraftFileId
    ? runtime.draftMemoryFileSources ?? []
    : [];
  const visibleFieldErrors = Object.fromEntries(
    Object.entries({ ...clientFieldErrors, ...fieldErrors }).filter(([fieldId]) =>
      submitAttempted || touchedFieldIds.has(fieldId) || Boolean(fieldErrors[fieldId]),
    ),
  );

  useEffect(() => {
    if (
      !(runtime.effectiveDeadline && (runtime.status === "audit_error" || writableStatuses.has(runtime.status)))
      && runtime.status !== "scheduled"
      && !(approvedForm && runtime.effectiveDeadline)
    ) return;
    const timer = window.setInterval(() => setClock(Date.now()), 1_000);
    return () => window.clearInterval(timer);
  }, [approvedForm, runtime.effectiveDeadline, runtime.status]);

  useEffect(() => {
    setSubmitAttempted(false);
    setTouchedFieldIds(new Set());
    setReplacingAuditMaterial(false);
    setEditedMemoryFieldIds(new Set());
  }, [runtime.attemptNo]);

  const stopMemoryFillPolling = () => {
    if (memoryFillPollTimerRef.current !== null) {
      window.clearTimeout(memoryFillPollTimerRef.current);
      memoryFillPollTimerRef.current = null;
    }
  };
  const resetMemoryFill = () => {
    stopMemoryFillPolling();
    setMemoryFillStatus(null);
    setMemoryFillPreview(null);
    setMemoryFillSelectedItemRefs(new Set());
    setMemoryFillBusy(false);
    setMemoryFillError("");
  };

  useEffect(() => {
    const operationId = memoryFillOperationRef.current;
    if (!operationId || pendingApplicationRef.current) return;
    memoryFillOperationRef.current = null;
    resetMemoryFill();
    setMemoryFillError("填写草稿已变化，请重新获取建议。");
    void workflowApi.cancelMemoryFillPreview(runtime.id, operationId).catch(() => undefined);
  }, [runtime.id, runtime.attemptNo, runtime.draftRevision, memoryFillEnabled, hasUnsavedFormEdits, fileReady]);

  useEffect(() => () => {
    stopMemoryFillPolling();
    const operationId = memoryFillOperationRef.current;
    memoryFillOperationRef.current = null;
    if (operationId && !pendingApplicationRef.current) {
      void workflowApi.cancelMemoryFillPreview(runtime.id, operationId).catch(() => undefined);
    }
  }, [runtime.id]);

  useEffect(() => {
    if (!runtime.templateDownloaded) return;
    if (templateDownloadAttentionFrameRef.current !== null) {
      window.cancelAnimationFrame(templateDownloadAttentionFrameRef.current);
      templateDownloadAttentionFrameRef.current = null;
    }
    if (templateDownloadAttentionTimerRef.current !== null) {
      window.clearTimeout(templateDownloadAttentionTimerRef.current);
      templateDownloadAttentionTimerRef.current = null;
    }
    setTemplateDownloadAttention(false);
  }, [runtime.templateDownloaded]);

  useEffect(() => () => {
    if (templateDownloadAttentionFrameRef.current !== null) {
      window.cancelAnimationFrame(templateDownloadAttentionFrameRef.current);
      templateDownloadAttentionFrameRef.current = null;
    }
    if (templateDownloadAttentionTimerRef.current !== null) {
      window.clearTimeout(templateDownloadAttentionTimerRef.current);
      templateDownloadAttentionTimerRef.current = null;
    }
  }, []);

  const uploadSelectedFile = async (file: File) => {
    setFileWarning(null);
    setUploadingFileName(file.name);
    setIsUploadingFile(true);
    try {
      await onUploadFile(file);
    } catch (reason) {
      setFileWarning({
        message: reason instanceof Error ? reason.message : "文件上传失败",
        title: "文件上传未通过",
      });
    } finally {
      setIsUploadingFile(false);
      setUploadingFileName("");
    }
  };

  const handleFileDrop = (event: ReactDragEvent<HTMLDivElement>) => {
    event.preventDefault();
    setIsDraggingFile(false);
    if (busy || isUploadingFile) return;
    const file = event.dataTransfer.files?.[0];
    if (file && !uploadUnlocked) { handleTemplateRequired(); return; }
    if (file && !fileBusy) void uploadSelectedFile(file);
  };

  const handleTemplateRequired = () => {
    if (templateDownloadAttentionFrameRef.current !== null) {
      window.cancelAnimationFrame(templateDownloadAttentionFrameRef.current);
      templateDownloadAttentionFrameRef.current = null;
    }
    if (templateDownloadAttentionTimerRef.current !== null) {
      window.clearTimeout(templateDownloadAttentionTimerRef.current);
      templateDownloadAttentionTimerRef.current = null;
    }
    setTemplateDownloadAttention(false);
    const reducedMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    templateRowRef.current?.scrollIntoView({ block: "nearest", behavior: reducedMotion ? "auto" : "smooth" });
    templateDownloadButtonRef.current?.focus({ preventScroll: true });
    templateDownloadAttentionFrameRef.current = window.requestAnimationFrame(() => {
      templateDownloadAttentionFrameRef.current = window.requestAnimationFrame(() => {
        templateDownloadAttentionFrameRef.current = null;
        setTemplateDownloadAttention(true);
        templateDownloadAttentionTimerRef.current = window.setTimeout(() => {
          setTemplateDownloadAttention(false);
          templateDownloadAttentionTimerRef.current = null;
        }, 3000);
      });
    });
  };

  const pollMemoryFillPreview = async (operationId: string) => {
    try {
      const response = await workflowApi.getMemoryFillPreview(runtime.id, operationId);
      if (memoryFillOperationRef.current !== operationId) return;
      const normalized = normalizeMemoryFillPreview(response);
      if (response.operationId !== operationId) throw new Error("填写预览与当前请求不匹配。");
      const preview = normalized.preview;
      if (normalized.status === "ready" && (!preview || preview.draftRevision !== runtime.draftRevision)) {
        setMemoryFillStatus("expired");
        setMemoryFillBusy(false);
        return;
      }
      setMemoryFillStatus(normalized.status);
      setMemoryFillPreview(preview);
      if (preview) setMemoryFillSelectedItemRefs(new Set(preview.items.map((item) => item.itemRef)));
      if (isMemoryFillTerminalStatus(normalized.status)) {
        setMemoryFillBusy(false);
        return;
      }
      memoryFillPollTimerRef.current = window.setTimeout(() => {
        void pollMemoryFillPreview(operationId);
      }, 1_000);
    } catch (reason) {
      if (memoryFillOperationRef.current !== operationId) return;
      setMemoryFillStatus(reason instanceof ApiError && reason.status === 409 ? "expired" : "failed");
      setMemoryFillError(reason instanceof Error ? reason.message : "记忆填写预览暂不可用");
      setMemoryFillBusy(false);
    }
  };

  const startMemoryFill = async () => {
    if (!canStartMemoryFill || memoryFillBusy || applyingMemoryFill || applicationUncertain) return;
    const previousOperationId = memoryFillOperationRef.current;
    resetMemoryFill();
    const operationId = createMemoryFillOperationId();
    memoryFillOperationRef.current = operationId;
    setMemoryFillStatus("queued");
    setMemoryFillPreview(null);
    setMemoryFillSelectedItemRefs(new Set());
    setMemoryFillError("");
    setMemoryFillBusy(true);
    try {
      if (previousOperationId) {
        await workflowApi.cancelMemoryFillPreview(runtime.id, previousOperationId).catch(() => undefined);
      }
      if (memoryFillOperationRef.current !== operationId) return;
      await workflowApi.createMemoryFillPreview(
        runtime.id, operationId, workbookMemoryFill ? [] : memoryFillFieldIds,
        workbookMemoryFill ? "workbook" : "form",
      );
      if (memoryFillOperationRef.current !== operationId) {
        await workflowApi.cancelMemoryFillPreview(runtime.id, operationId).catch(() => undefined);
        return;
      }
      await pollMemoryFillPreview(operationId);
    } catch (reason) {
      if (memoryFillOperationRef.current !== operationId) return;
      setMemoryFillStatus("failed");
      setMemoryFillError(reason instanceof Error ? reason.message : "记忆填写预览暂不可用");
      setMemoryFillBusy(false);
    }
  };

  const cancelMemoryFill = async () => {
    const operationId = memoryFillOperationRef.current;
    if (!operationId || applyingMemoryFill || applicationUncertain) return;
    memoryFillOperationRef.current = null;
    resetMemoryFill();
    try {
      await workflowApi.cancelMemoryFillPreview(runtime.id, operationId);
    } catch (reason) {
      if (!memoryFillOperationRef.current && !(reason instanceof ApiError && reason.status === 404)) {
        setMemoryFillError(reason instanceof Error ? reason.message : "取消记忆填写失败");
      }
    }
  };

  const closeNode = () => {
    if (!applyingMemoryFill) onClose();
  };

  const applyMemoryFill = async () => {
    const operationId = memoryFillOperationRef.current;
    if (!operationId || !memoryFillPreview || memoryFillSelectedItemRefs.size === 0 || applyingMemoryFill
      || (!applicationUncertain && (!canStartMemoryFill || memoryFillPreview.draftRevision !== runtime.draftRevision))) return;
    pendingApplicationRef.current = true;
    setApplyingMemoryFill(true);
    setMemoryFillError("");
    const body = {
      operationId,
      fillPlanRef: memoryFillPreview.fillPlanRef,
      itemRefs: [...memoryFillSelectedItemRefs],
      expectedDraftRevision: memoryFillPreview.draftRevision,
    };
    const signal = AbortSignal.timeout(65_000);
    const readStatus = async () => {
      const application = await workflowApi.getMemoryFillApplication(runtime.id, operationId, signal);
      if (application.operationId !== operationId) throw new Error("采用回执与当前请求不匹配。");
      return application.status;
    };
    let keepOperation = true;
    const submitApplication = async () => {
      try {
        const result = await workflowApi.applyMemoryFill(runtime.id, body, signal);
        if (result.operationId !== operationId) throw new Error("采用回执与当前请求不匹配。");
        return result.status;
      } catch (reason) {
        if (reason instanceof ApiError && reason.status < 500 && reason.status !== 429) {
          keepOperation = false;
        }
        throw reason;
      }
    };
    try {
      let status: Awaited<ReturnType<typeof readStatus>>;
      if (applicationUncertain) {
        status = await readStatus();
        if (status === "ready") {
          if (!canStartMemoryFill || runtime.draftRevision !== body.expectedDraftRevision) {
            keepOperation = false;
            throw new ApiError(409, "草稿已变化，请重新获取建议。");
          }
          status = await submitApplication();
        }
      } else {
        try {
          status = await submitApplication();
        } catch (reason) {
          if (!keepOperation || signal.aborted) throw reason;
          status = await readStatus();
        }
      }

      while (status === "processing" && memoryFillOperationRef.current === operationId) {
        await new Promise<void>((resolve) => window.setTimeout(resolve, 2_000));
        if (memoryFillOperationRef.current !== operationId) return;
        status = await readStatus();
      }
      if (memoryFillOperationRef.current !== operationId) return;
      if (status !== "applied") {
        if (status === "ready" || status === "queued" || status === "running") {
          throw new Error("暂未确认采用结果，请再次查询。");
        }
        keepOperation = false;
        const message = status === "failed" ? "采用记忆填写失败，请重新获取建议。"
          : status === "cancelled" ? "填写操作已取消，请重新获取建议。"
          : "填写预览已结束，请重新获取建议。";
        throw new Error(message);
      }
      await onMemoryFillApplied();
      memoryFillOperationRef.current = null;
      setApplicationUncertain(false);
      setEditedMemoryFieldIds(new Set());
      setMemoryFillStatus("applied");
      setMemoryFillPreview(null);
      setMemoryFillSelectedItemRefs(new Set());
    } catch (reason) {
      if (memoryFillOperationRef.current !== operationId) return;
      setApplicationUncertain(keepOperation);
      if (!keepOperation) {
        memoryFillOperationRef.current = null;
        resetMemoryFill();
      }
      setMemoryFillError(keepOperation
        ? "暂未确认采用结果，请再次查询。"
        : reason instanceof Error ? reason.message : "采用记忆填写失败，请重试。");
    } finally {
      pendingApplicationRef.current = memoryFillOperationRef.current === operationId;
      setApplyingMemoryFill(false);
    }
  };

  const handleSubmit = () => {
    if (submitDisabled || !effectivelyWritable) return;
    if ((node.kind === "form" || node.kind === "answer_sheet") && Object.keys(clientFieldErrors).length > 0) {
      onValidationFailed(clientFieldErrors);
      setSubmitAttempted(true);
      const firstFieldId = Object.keys(clientFieldErrors)[0];
      window.requestAnimationFrame(() => {
        document.querySelector<HTMLElement>(
          `[data-form-field-id="${firstFieldId}"]`,
        )?.focus();
      });
      return;
    }
    if (scanFilenameError) {
      setFileWarning({ message: scanFilenameError, title: "文件提交未通过" });
      return;
    }
    submitConfirmationRef.current?.showModal();
  };
  const materialsSection = <>
    {runtime.template || referenceFiles.length ? (
      <section className="runtime-materials" aria-label="填写资料">
        <h3>填写资料</h3>
        {referenceFiles.map((asset) => <NodeReferenceCard key={asset.assetId} asset={asset} nodeInstanceId={runtime.id} label={node.kind === "confirmation" ? "参考示例" : "填写参考"} compact />)}
        {runtime.template ? <section className={`runtime-material-row runtime-template-row${templateDownloadAttention ? " needs-attention" : ""}`} aria-label="填写模板" ref={templateRowRef}>
          <span className="runtime-template-cue" role="img" aria-label="请使用此模板" title="请使用此模板"><svg width="14" height="14" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><path d="M12 2 15 9 22 12 15 15 12 22 9 15 2 12 9 9Z" /></svg></span>
          <FileFormatIcon filename={runtime.template.originalName} />
          <div className="runtime-material-copy">
            <strong>{automaticExcel ? "教师原始模板" : node.kind === "confirmation" ? "签署模板" : "填写模板"}</strong>
            <p title={`${runtime.template.originalName} · ${formatFileSize(runtime.template.sizeBytes)}`}>{runtime.template.originalName}</p>
          </div>
          <small aria-live="polite" className={`runtime-material-status${templateDownloaded ? " is-downloaded" : ""}`}>{templateDownloaded ? "已下载" : templateDownloadAttention ? "请先下载" : "待下载"}</small>
          <button className={`runtime-material-download${templateDownloaded ? "" : " is-template-pending"}`} aria-label={templateDownloaded ? "重新下载模板" : "下载模板"} title={templateDownloaded ? "重新下载模板" : "下载模板"} disabled={busy || excelAction} onClick={() => {
            if (automaticExcel && runtime.template) {
              const filename = runtime.template.originalName;
              void updateExcel(() => saveExcelMemoryFile(runtime.id, "original", filename));
            } else onDownloadTemplate();
          }} ref={templateDownloadButtonRef} type="button">
            <svg aria-hidden="true" viewBox="0 0 24 24" fill="none"><path d="M12 3v12m-4-4 4 4 4-4M5 16v4h14v-4" /></svg>
          </button>
        </section> : null}
        {automaticExcel ? <>
          {excelCopy ? <>
            <section className="runtime-material-row" aria-label="Moyin 记忆填写副本">
              <FileFormatIcon filename={excelCopy.fileName} />
              <div className="runtime-material-copy">
                <strong>Moyin 记忆填写副本</strong>
                <p title={excelCopy.fileName}>{excelCopy.fileName}</p>
              </div>
              <small className="runtime-material-status">{excelCopy.downloaded ? "已下载" : "待下载"}</small>
              <button className="runtime-material-download" type="button" title="下载记忆填写副本" aria-label="下载记忆填写副本"
                disabled={busy || excelAction} onClick={() => void updateExcel(() => saveExcelMemoryFile(runtime.id, "copy", excelCopy.fileName))}>
                <svg aria-hidden="true" viewBox="0 0 24 24" fill="none"><path d="M12 3v12m-4-4 4 4 4-4M5 16v4h14v-4" /></svg>
              </button>
            </section>
            <label className="runtime-material-note">
              <input type="checkbox" checked={excelCopy.confirmed} disabled={!excelCopy.downloaded || excelCopy.confirmed || excelAction || busy}
                onChange={() => void updateExcel(() => workflowApi.confirmExcelCopy(runtime.id, excelCopy.fileId))} />
              我已核对记忆填写副本
            </label>
          </> : <div className="runtime-material-note">
            <span role="status">
            {excelState?.status === "empty" ? "暂无可自动填写的内容，可下载原始模板手工填写。"
              : excelState?.status === "failed" ? "副本生成失败，可下载原始模板手工填写。"
                : excelState ? "正在准备记忆填写副本。你可以先下载原始模板并上传最终稿。"
                  : "正在获取副本状态。"}
            </span>
            {excelState?.status === "failed" && effectivelyWritable ? <>
              {" "}<button type="button" disabled={excelAction || busy}
                onClick={() => void updateExcel(() => workflowApi.retryExcelMemory(runtime.id))}>重新生成</button>
            </> : null}
          </div>}
          {excelError ? <small className="runtime-material-note" role="alert">{excelError}</small> : null}
        </> : null}
      </section>
    ) : null}
    {referenceFiles.length ? <small className="runtime-material-note">填写参考为可选资料，不影响材料提交。</small> : null}
  </>;
  return (
    <div className="runtime-node-dialog-backdrop" onMouseDown={closeNode}>
      <div className={`runtime-workspace${!preview && assistantOpen ? " is-assistant-open" : ""}`} role="dialog" aria-modal="true" aria-label={node.title}
        ref={workspaceRef} onMouseDown={(event) => event.stopPropagation()}>
      <section
        className={`runtime-node-dialog ${runtime.status}${node.kind === "form" ? " runtime-form-dialog" : ""}${node.kind === "file" ? " runtime-file-dialog" : ""}${node.kind === "file" || (node.kind === "confirmation" && scanRequired) ? " runtime-material-dialog" : ""}${completedBranch ? " runtime-branch-completed-dialog" : ""}`}
        onMouseDown={(event) => event.stopPropagation()}
      >
        <header>
          <div>
            {completedBranch ? null : <span>{statusLabels[runtime.status]}</span>}
            <h2>{node.title}</h2>
            {node.kind !== "announcement" && requirement?.trim() ? <div className="runtime-node-description">
              <span className="runtime-description-icon" aria-hidden="true">!</span>
              {node.personalizedRequirement && !preview ? <PersonalizedContent key={`${instanceId}:${node.id}`} instanceId={instanceId} target={node.id} /> : <p>{requirement}</p>}
            </div> : null}
            {completedBranch ? <p className="runtime-branch-requirement">分支选择已完成，可返回流程查看对应任务。</p> : null}
            {node.kind === "answer_sheet" ? (
              <div className="runtime-answer-sheet-header-meta">
                <span>
                  总分 {answerSheetTotalScore} 分
                </span>
                <span>
                  {runtime.attemptsRemaining === null ? "截止前不限次" : `剩余 ${runtime.attemptsRemaining} 次`}
                </span>
                <span aria-live="polite">已答 {answeredCount} / {answerSheetQuestionCount}</span>
                {runtime.grade ? (
                  <button className="runtime-grade-trigger" disabled={gradeLoading} onClick={() => void viewGrade()} type="button">
                    查看节点分数
                  </button>
                ) : null}
              </div>
            ) : null}
          </div>
          <DialogCloseButton aria-label="关闭填写窗口" disabled={applyingMemoryFill} onClick={closeNode} type="button" />
        </header>
        {runtime.effectiveDeadline ? (
          <p className="runtime-deadline">
            截止时间：{new Date(runtime.effectiveDeadline).toLocaleString("zh-CN")}
          </p>
        ) : null}
        {runtime.status === "scheduled" && runtime.effectiveStartAt ? (
          <p className="runtime-scheduled-time">
            开放时间：{new Date(runtime.effectiveStartAt).toLocaleString("zh-CN")} · {formatCountdown(runtime.effectiveStartAt, clock)}
          </p>
        ) : null}
        {runtime.progressResetReason != null ? <p className="runtime-state-hint">教师已撤销通过，需要重新完成。{runtime.progressResetReason ? `原因：${runtime.progressResetReason}` : ""}</p> : null}
        {runtime.requiresResubmission && runtime.progressResetReason == null && runtime.status !== "approved" ? <p className="runtime-state-hint">前置材料已变更，本节点需要重新完成，原提交记录仍保留。</p> : null}
        <div data-assistant-review tabIndex={-1}>
        {runtime.audit && !replacingAuditMaterial && (runtime.audit.consistencyOutcome
          || (!awaitingReview && !(["file", "confirmation"].includes(node.kind) && runtime.reviewTimeline?.length && runtime.status !== "audit_error")))
          ? <AuditResult audit={runtime.audit} busy={busy}
              onConfirm={onConfirmConsistency} /> : null}
        {(node.kind === "file" || (node.kind === "confirmation" && Boolean(node.fileReviewSteps?.length))) && !awaitingReview ? <ReviewProgress runtime={runtime} onPreviewReview={onPreviewReview} /> : null}
        {["file", "confirmation"].includes(node.kind) && runtime.status === "approved" ? <CompletedReviewFeedback runtime={runtime} /> : null}
        {["file", "confirmation"].includes(node.kind) && !runtime.reviewTimeline?.length ? <ManualFeedbackList feedback={(runtime.feedback ?? []).filter((item) => !item.historical)} student /> : null}
        </div>
        {node.kind === "file" && !preview ? <MemoryDocumentFeedback audit={workbookAuditResults} /> : null}
        {node.kind === "file" && !preview ? <MemoryWorkbookHeaders
          fill={excelCopy?.memoryHeaders ?? []} audit={workbookAuditResults} downloadHref={auditDownloadHref}
        /> : null}
        {displayedMemoryFileSources.length ? (
          <section aria-label="Excel 记忆填写来源" className="runtime-memory-file-sources">
            <h3>Excel 记忆填写来源</h3>
            <ul>
              {displayedMemoryFileSources.map((source) => (
                <li key={source.fieldId}>
                  <div className="runtime-memory-file-source-heading">
                    <strong>{source.fieldLabel}</strong>
                    <span className="runtime-memory-fill-tag">记忆填写</span>
                    <span>{source.sheetName}!{source.cellAddress}</span>
                  </div>
                  <small className="runtime-memory-fill-source">
                    {source.status === "proposed" ? "待核实 · " : ""}{source.sourceDescription}
                  </small>
                </li>
              ))}
            </ul>
          </section>
        ) : null}
        {node.kind === "confirmation" && !scanRequired && writable ? referenceFiles.map((asset) => <NodeReferenceCard key={asset.assetId} asset={asset} nodeInstanceId={runtime.id} label="参考示例" />) : null}
        {node.kind === "announcement" && node.requirement?.trim() ? (
          <section aria-label="公告正文" className="runtime-announcement-body runtime-node-description">
            <span className="runtime-description-icon" aria-hidden="true">!</span>
            <div className="runtime-description-content">
            {node.personalizedRequirement && !preview ? <PersonalizedContent key={`${instanceId}:${node.id}`} instanceId={instanceId} target={node.id} /> : <AnnouncementMarkdown instanceId={instanceId} nodeId={node.id}>{node.requirement}</AnnouncementMarkdown>}
            </div>
          </section>
        ) : null}
        {completedBranch ? (
          <>
            <div className="runtime-branch-result">
              <span className="runtime-branch-approved"><span aria-hidden="true">✓</span> 已通过</span>
              <ReadonlySubmission instanceId={instanceId} node={node} formValues={formConditionValues} visibleIds={runtime.answerSheetVisibleIds} payload={displayedPayload} submittedAt={runtime.submittedAt} />
              <div className="runtime-branch-submitted"><span>提交时间</span><span>{formatDateTime(runtime.submittedAt)}</span></div>
              <p className="runtime-branch-locked">
                <svg aria-hidden="true" fill="none" viewBox="0 0 24 24"><rect x="5" y="10" width="14" height="11" rx="2" /><path d="M8 10V7a4 4 0 0 1 8 0v3" /></svg>
                提交内容已锁定，分支不可更改
              </p>
            </div>
            <footer className="runtime-branch-footer"><button className="primary-action" onClick={onClose} type="button">返回流程</button></footer>
          </>
        ) : readonly ? (
          <>
            {answerSheetGradeCompletion || (node.kind === "confirmation" && Array.isArray(displayedPayload.scans)) ? null : (
              <section className="runtime-completion-banner">
                <strong>{completionLabel}</strong>
                <span>提交时间：{formatDateTime(runtime.submittedAt)}</span>
              </section>
            )}
            {runtime.gradeUnavailableReason ? <p role="alert">{runtime.gradeUnavailableReason}</p> : null}
            <ReadonlySubmission instanceId={instanceId} node={node} formValues={formConditionValues} visibleIds={runtime.answerSheetVisibleIds} onDownloadFile={onDownloadFile} payload={displayedPayload} submittedAt={runtime.submittedAt} lockedSummary={node.kind === "confirmation"} memoryFill={displayedMemoryFill} memoryAudit={formAuditResults} />
            {canAmendApprovedForm ? (
              <div className="runtime-node-actions runtime-node-actions-readonly">
                <button
                  className="primary-action"
                  onClick={onBeginFormAmendment}
                  type="button"
                >
                  {Object.keys(runtime.draft).length > 0 ? "继续修改" : "修改内容"}
                </button>
              </div>
            ) : approvedForm ? (
              <p className="runtime-state-hint">节点已截止，如需修改请联系教师延期。</p>
            ) : null}
          </>
        ) : awaitingReview ? (
          <ReviewingSubmission instanceId={instanceId} node={node} onDownloadFile={onDownloadFile} runtime={runtime} onPreviewReview={onPreviewReview} memoryFill={displayedMemoryFill} memoryAudit={formAuditResults} />
        ) : effectivelyWritable ? (
          <div className="runtime-node-form">
          {node.kind === "branch" ? <fieldset className="runtime-branch-options" disabled={!effectivelyWritable || busy}>
            <legend>请选择一个分支</legend>
            {node.branches?.map((option) => <label key={option.id} className={draft.branchId === option.id ? "selected" : ""}>
              <input type="radio" name={`branch-${node.id}`} checked={draft.branchId === option.id}
                disabled={!runtime.requiresResubmission && Boolean(runtime.submission.branchId) && runtime.submission.branchId !== option.id}
                onChange={() => onUpdate("branchId", option.id)} />
              <span>{option.label}</span>
            </label>)}
            <small>{runtime.requiresResubmission ? "原选择已撤销，可重新选择分支。" : "提交后不可更改选择。"}</small>
          </fieldset> : null}
          {node.kind === "form" ? (
            <>
              <RuntimeFormFields
                disabled={busy || applyingMemoryFill || applicationUncertain}
                errors={visibleFieldErrors}
                fields={node.infoFields}
                memoryFill={displayedMemoryFill}
                memoryAudit={formAuditResults}
                onBlur={(fieldId) => setTouchedFieldIds((current) => new Set(current).add(fieldId))}
                onUpdate={(answerKey, value, fieldId) => {
                  if (fieldId) setEditedMemoryFieldIds((current) => new Set(current).add(fieldId));
                  onUpdate(answerKey, value, fieldId);
                }}
                payload={draft}
              />
            </>
          ) : null}
          {node.kind === "answer_sheet" ? (
            <RuntimeAnswerSheet
              errors={visibleFieldErrors}
              formValues={formConditionValues}
              instanceId={instanceId}
              node={node}
              onChange={(answers, fieldId) => onUpdate("answers", answers, fieldId)}
              payload={draft}
              readonly={false}
            />
          ) : null}
          {node.kind === "file" ? (
            <div className={`runtime-template-steps${templateRequired ? " has-template" : ""}`}>
            {materialsSection}
            <strong className="runtime-upload-step-title">上传已填写文件</strong>
            {identityFilenameHint ? (
              <small className="runtime-file-identity-hint">
                文件名建议使用：{identityFilenameHint}（扩展名按上传格式保留）
              </small>
            ) : null}
            <div
              className={`runtime-file-workspace${isDraggingFile ? " is-dragging" : ""}${isUploadingFile ? " is-uploading" : ""}${needsFileReplacement ? " is-rejected" : ""}${fileReady ? " is-ready" : ""}${busy || isUploadingFile ? " is-busy" : ""}`}
              role={!uploadUnlocked ? "button" : undefined}
              tabIndex={!uploadUnlocked ? busy || isUploadingFile ? -1 : 0 : undefined}
              aria-label={!uploadUnlocked ? "上传前请先下载填写模板" : undefined}
              onClickCapture={(event) => {
                if (!uploadUnlocked) {
                  event.preventDefault();
                  event.stopPropagation();
                  if (!busy && !isUploadingFile) handleTemplateRequired();
                }
              }}
              onKeyDown={(event) => {
                if (!uploadUnlocked && (event.key === "Enter" || event.key === " ")) {
                  event.preventDefault();
                  if (!busy && !isUploadingFile) handleTemplateRequired();
                }
              }}
              onDragEnter={(event) => {
                event.preventDefault();
                if (!fileBusy) setIsDraggingFile(true);
              }}
              onDragLeave={() => setIsDraggingFile(false)}
              onDragOver={(event) => event.preventDefault()}
              onDrop={handleFileDrop}
            >
              <label className="runtime-file-workspace-select">
              <input
                id={`runtime-file-input-${runtime.id}`}
                disabled={fileBusy}
                type="file"
                onChange={(event) => {
                  const file = event.target.files?.[0];
                  event.currentTarget.value = "";
                  if (file) void uploadSelectedFile(file);
                }}
              />
              <span aria-hidden="true" className="runtime-file-workspace-icon">
                {needsFileReplacement ? "!" : fileReady ? "✓" : "↑"}
              </span>
              <span className="runtime-file-workspace-copy" aria-live="polite">
                <strong>
                  {isUploadingFile
                    ? "正在上传文件"
                    : needsFileReplacement
                      ? runtime.status === "audit_error" ? "请选择替换文件，上传后重新提交" : "审核未通过，请重新上传文件"
                      : fileReady
                        ? "文件已上传，可提交"
                        : "点击选择或拖拽文件到此处"}
                </strong>
                <span className="runtime-file-workspace-filename">
                  <small>
                    {isUploadingFile
                      ? `${uploadingFileName}，请勿关闭窗口`
                      : needsFileReplacement
                        ? `${getDraftFileName(runtime.submission.file)} · ${formatFileSize(submittedFile?.size)}`
                        : fileReady
                          ? `${getDraftFileName(draft.file)} · ${formatFileSize(pendingFile?.size)}`
                          : "选择后将自动上传"}
                  </small>
                  {!isUploadingFile && displayedMemoryFileSources.length > 0 ? (
                    <span className="runtime-memory-fill-tag">记忆填写</span>
                  ) : null}
                </span>
              </span>
              </label>
              <div className="runtime-file-inline-actions">
              {fileReady || needsFileReplacement ? (
                <button type="button" disabled={fileBusy} className="runtime-file-workspace-action" onClick={() => document.getElementById(`runtime-file-input-${runtime.id}`)?.click()}>
                  {needsFileReplacement ? "重新上传" : "更换文件"}
                </button>
              ) : null}
            {downloadableFileId ? (
              <div className="runtime-uploaded-file-actions">
                <button
                  disabled={busy}
                  onClick={() => onDownloadFile(downloadableFileId)}
                  type="button"
                >
                  {downloadingPreviousFile ? "下载上次提交文件" : "下载已上传文件"}
                </button>
              </div>
            ) : null}
              </div>
            </div>
            </div>
          ) : null}
          {node.kind === "confirmation" && scanRequired ? (
            <div className={`runtime-template-steps${runtime.template ? " has-template" : ""}`}>
              {materialsSection}
              <strong className="runtime-upload-step-title">
                {runtime.template ? "上传签署后的扫描件" : "上传图片材料"}
              </strong>
              <ScanUploadWorkspace
                disabled={busy}
                nodeInstanceId={runtime.id}
                onDownload={onDownloadFile}
                onStateChange={updateScanState}
                onTemplateRequired={handleTemplateRequired}
                onFilenameWarning={(message) => setFileWarning({ message, title: "文件名称不符合要求" })}
                templateFilename={runtime.template?.originalName ?? null}
                templateLocked={Boolean(runtime.template && !runtime.templateDownloaded)}
              />
            </div>
          ) : null}
          {memoryFillEnabled ? (
            <section className="runtime-memory-fill-panel" aria-label="使用记忆填写">
              <div className="runtime-memory-fill-entry">
                <div>
                  <strong>使用记忆填写</strong>
                  {hasUnsavedFormEdits ? <small>请先暂存当前修改。</small> : null}
                  {workbookMemoryFill && (fileReady || getDraftFile(runtime.draft.file)?.fileId) ? <small>当前已有待提交附件。</small> : null}
                </div>
                <button
                  disabled={!canStartMemoryFill || memoryFillBusy || applyingMemoryFill || applicationUncertain}
                  onClick={() => void startMemoryFill()}
                  type="button"
                >
                  {memoryFillBusy && !memoryFillPreview ? "正在生成" : "获取建议"}
                </button>
              </div>
              {memoryFillStatus === "queued" || memoryFillStatus === "running" ? (
                <div className="runtime-memory-fill-progress">
                  <p className="runtime-memory-fill-status" role="status">正在生成填写建议，请稍候。</p>
                  <button onClick={() => void cancelMemoryFill()} type="button">取消</button>
                </div>
              ) : null}
              {memoryFillStatus === "empty" ? (
                <p className="runtime-memory-fill-status">当前没有可采用的记忆填写建议。</p>
              ) : null}
              {memoryFillStatus === "expired" ? (
                <p className="runtime-memory-fill-status" role="status">填写预览已过期，请重新获取建议。</p>
              ) : null}
              {memoryFillStatus === "applied" ? (
                <p className="runtime-memory-fill-status" role="status">{workbookMemoryFill ? "Excel 副本已保存到待提交附件。" : "选中字段已保存到草稿。"}</p>
              ) : null}
              {workbookMemoryFill && applyingMemoryFill ? (
                <p className="runtime-memory-fill-status" role="status">正在等待 Excel 副本生成结果。</p>
              ) : null}
              {memoryFillStatus === "failed" || memoryFillError ? (
                <p className="runtime-memory-fill-status is-error" role="alert">{memoryFillError || "记忆填写预览暂不可用，请稍后重试。"}</p>
              ) : null}
              {memoryFillPreview ? (
                <div className="runtime-memory-fill-preview">
                  <div className="runtime-memory-fill-preview-heading">
                    <strong>填写建议</strong>
                    <button disabled={applyingMemoryFill || applicationUncertain} onClick={() => void cancelMemoryFill()} type="button">取消</button>
                  </div>
                  <ul>
                    {memoryFillPreview.items.map((item) => {
                      const field = normalizedFormFields.find(({ id }) => id === item.fieldId);
                      const value = !workbookMemoryFill && field ? formatFormAnswer(field, item.value)
                        : typeof item.value === "boolean" ? (item.value ? "TRUE" : "FALSE")
                        : String(item.value);
                      return (
                        <li key={item.itemRef}>
                          <label>
                            <input
                              checked={memoryFillSelectedItemRefs.has(item.itemRef)}
                              disabled={applyingMemoryFill || applicationUncertain}
                              onChange={(event) => {
                                const { checked } = event.currentTarget;
                                setMemoryFillSelectedItemRefs((current) => {
                                  const next = new Set(current);
                                  if (checked) next.add(item.itemRef);
                                  else next.delete(item.itemRef);
                                  return next;
                                });
                              }}
                              type="checkbox"
                            />
                            <span>
                              <strong>{item.fieldLabel}{item.sheetName && item.cellAddress ? ` · ${item.sheetName}!${item.cellAddress}` : ""}</strong>
                              <span>{value}</span>
                              <small>{item.memoryStatus === "proposed" ? "待核实" : "active"} · {item.sourceDescription}</small>
                            </span>
                          </label>
                        </li>
                      );
                    })}
                  </ul>
                  <button
                    className="primary-action"
                    disabled={applyingMemoryFill || memoryFillSelectedItemRefs.size === 0
                      || (!applicationUncertain && (!canStartMemoryFill || runtime.draftRevision !== memoryFillPreview.draftRevision))}
                    onClick={() => void applyMemoryFill()}
                    type="button"
                  >
                    {applyingMemoryFill ? "正在处理" : applicationUncertain ? "查询采用结果" : workbookMemoryFill ? "生成 Excel 副本" : "采用选中字段"}
                  </button>
                </div>
              ) : null}
            </section>
          ) : null}
          <div className="runtime-node-actions">
            <StatefulButton disabled={fileBusy || actionStates.submit === "loading"} onClick={() => void runNodeAction("save")}
              state={actionStates.save} labels={{ loading: "暂存中", success: "已暂存", error: "重试暂存" }}>
              {amendingApprovedForm ? "暂存修改" : "暂存"}
            </StatefulButton>
            <div className="runtime-submit-control">
              <StatefulButton className="primary-action" state={actionStates.submit}
                labels={{ loading: "提交中", success: "已提交", error: "重试提交" }}
                disabled={submitDisabled || actionStates.save === "loading" || (node.kind === "answer_sheet" && Object.keys(clientFieldErrors).length > 0)} onClick={handleSubmit}>
                {isUploadingFile
                  ? "正在上传"
                  : amendingApprovedForm
                      ? "重新提交"
                      : "提交节点"}
              </StatefulButton>
              {node.kind === "answer_sheet" && unansweredCount === 0 && Object.keys(clientFieldErrors).length > 0 ? (
                <small>请检查答案后再提交</small>
              ) : null}
            </div>
          </div>
          </div>
        ) : answerSheetAttemptsExhausted ? (
          <p className="runtime-state-hint">已达到最大作答次数，当前成绩不能继续重答。</p>
        ) : runtime.status === "audit_error" ? (
          <div className="runtime-audit-retry">
            <p>{deadlinePassed ? "自动审核异常，当前已截止；如需更换材料，请联系教师。" : getStateHint(runtime.status)}</p>
            <div className="runtime-node-actions">
            {canReplaceAuditMaterial ? <button disabled={busy} onClick={() => setReplacingAuditMaterial(true)}>重新上传</button> : null}
            {runtime.audit?.canRetry ? <button className="primary-action" disabled={busy} onClick={onRetryAudit}>
              {busy ? "正在发起" : "重新审核"}
            </button> : null}
            </div>
          </div>
        ) : <p className="runtime-state-hint">{getStateHint(runtime.status)}</p>}
      </section>
      {!preview && <div className="runtime-assistant-host" ref={setAssistantHost} />}
      </div>
      <dialog
        aria-labelledby="runtime-submit-confirm-title"
        aria-describedby="runtime-submit-confirm-message"
        className="runtime-submit-confirm-dialog"
        onKeyDown={(event) => event.stopPropagation()}
        onMouseDown={(event) => event.stopPropagation()}
        ref={submitConfirmationRef}
      >
        <h3 id="runtime-submit-confirm-title">确认提交此节点？</h3>
        <div id="runtime-submit-confirm-message">
          <p className="runtime-submit-confirm-target">提交节点：<strong>{node.title}</strong></p>
          <SubmitConfirmationMessage
            amendingApprovedForm={amendingApprovedForm}
            draft={draft}
            node={node}
            runtime={runtime}
          />
        </div>
        <footer>
          <button autoFocus onClick={() => submitConfirmationRef.current?.close()} type="button">返回检查</button>
          <button
            className="primary-action"
            disabled={submitDisabled || !effectivelyWritable}
            onClick={() => {
              const dialog = submitConfirmationRef.current;
              if (!dialog?.open || submitDisabled || !effectivelyWritable) return;
              dialog.close();
              void runNodeAction("submit");
            }}
            type="button"
          >确认提交</button>
        </footer>
      </dialog>
      {node.kind === "answer_sheet" && runtime.grade ? (
        <dialog
          aria-label="节点分数"
          className="runtime-grade-dialog"
          onKeyDown={(event) => event.stopPropagation()}
          onMouseDown={(event) => {
            event.stopPropagation();
            if (event.target === event.currentTarget) gradeDialogRef.current?.close();
          }}
          ref={gradeDialogRef}
        >
          <header>
            <h3>节点分数</h3>
            <DialogCloseButton aria-label="关闭节点分数" onClick={() => gradeDialogRef.current?.close()} type="button" />
          </header>
          {gradeLoading ? <p role="status">正在计算最新分数…</p>
            : gradeError ? <p role="alert">{gradeError}</p>
            : <AnswerSheetGradeResult completion={answerSheetGradeCompletion} grade={runtime.grade} node={node} />}
        </dialog>
      ) : null}
      {fileWarning ? (
        <RuntimeWarningDialog
          category="文件校验"
          idPrefix="runtime-file-warning"
          message={fileWarning.message}
          onClose={() => setFileWarning(null)}
          title={fileWarning.title}
        />
      ) : null}
    </div>
  );
}

function getRuntimeFormConditionValues(
  instance: RuntimeFlowInstance,
): Record<string, Record<string, unknown>> {
  const formsById = new Map(instance.config.nodes
    .filter((node) => node.kind === "form")
    .map((node) => [node.id, node]));
  return Object.fromEntries(instance.nodeInstances.flatMap((runtime) => {
    const config = formsById.get(runtime.nodeKey);
    if (!config || runtime.status !== "approved") return [];
    const submission = readRecord(runtime.submission);
    const values = Object.fromEntries(
      normalizeFormFields(config.infoFields)
        .filter((field) => field.answerKey in submission)
        .map((field) => [field.id, submission[field.answerKey]]),
    );
    return [[config.id, values]];
  }));
}

function readRecord(value: unknown): Record<string, unknown> {
  return value !== null && typeof value === "object" && !Array.isArray(value)
    ? value as Record<string, unknown>
    : {};
}

function normalizeMemoryFillPreview(response: MemoryFillPreviewResponse): {
  status: MemoryFillPreviewResponse["status"];
  preview: MemoryFillPreviewPayload | null;
} {
  if (response.preview) {
    return { status: response.status, preview: response.preview };
  }
  if (response.fillPlanRef && response.items) {
    return {
      status: response.status,
      preview: {
        fillPlanRef: response.fillPlanRef,
        draftRevision: response.draftRevision ?? 0,
        items: response.items,
      },
    };
  }
  return { status: response.status, preview: null };
}

function isMemoryFillTerminalStatus(status: MemoryFillPreviewResponse["status"]): boolean {
  return status !== "queued" && status !== "running";
}

function isEmptyFormValue(value: unknown): boolean {
  if (value == null) return true;
  if (typeof value === "string") return !value.trim();
  if (typeof value !== "object") return false;
  if ("selectedOptionId" in value) return !value.selectedOptionId;
  return "selectedOptionIds" in value && Array.isArray(value.selectedOptionIds)
    && value.selectedOptionIds.length === 0;
}

function createMemoryFillOperationId(): string {
  if (typeof crypto !== "undefined" && typeof crypto.randomUUID === "function") {
    return crypto.randomUUID();
  }
  return `memory-fill-${Date.now()}-${Math.random().toString(36).slice(2)}`;
}

function SubmitConfirmationMessage({
  amendingApprovedForm,
  draft,
  node,
  runtime,
}: {
  amendingApprovedForm: boolean;
  draft: Record<string, unknown>;
  node: AcademicFlowNode;
  runtime: RuntimeNodeInstance;
}) {
  if (node.kind === "branch") {
    return (
      <>
        <p className="runtime-submit-confirm-detail">
          选择分支：<strong>{node.branches?.find((option) => option.id === draft.branchId)?.label}</strong>
        </p>
        <p>分支提交后不可更改，请确认选择无误。</p>
      </>
    );
  }
  if (node.kind === "answer_sheet") {
    return <p>{runtime.attemptsRemaining === null
      ? "系统将记录本次作答并立即判分，请确认答案无误。"
      : `本次提交将消耗 1 次作答机会，提交后剩余 ${Math.max(0, runtime.attemptsRemaining - 1)} 次。`}</p>;
  }
  if (node.auditScriptId || node.scanAuditEnabled || node.fileReviewSteps?.length) {
    return <p>提交后材料将进入审核流程，审核期间不能修改。</p>;
  }
  if (amendingApprovedForm) {
    return <p>重新提交后将更新当前通过内容，请确认修改无误。</p>;
  }
  return <p>提交后系统将保存当前内容并处理后续节点，请确认内容无误。</p>;
}

function ReviewingSubmission({
  instanceId,
  node,
  onDownloadFile,
  runtime,
  onPreviewReview,
  memoryFill,
  memoryAudit,
}: {
  instanceId: string;
  node: AcademicFlowNode;
  onDownloadFile: (fileId: string) => void;
  runtime: RuntimeNodeInstance;
  onPreviewReview?: () => void;
  memoryFill?: RuntimeNodeInstance["submissionMemoryFill"];
  memoryAudit?: MemoryAuditField[];
}) {
  const manual = runtime.reviewStage === "manual";
  const attemptCount = Math.max(1, runtime.attemptNo || 1);
  const hasStepProgress = (node.kind === "file" || node.kind === "confirmation")
    && runtime.reviewTimeline?.some((attempt) => attempt.attemptNo === runtime.attemptNo);
  const submittedAt = formatDateTime(runtime.submittedAt);
  const submittedAtLabel = submittedAt === "未记录"
    ? "提交时间暂未记录"
    : `提交于 ${submittedAt}`;
  return (
    <div className="runtime-reviewing-content">
      {!hasStepProgress ? <section aria-live="polite" className="runtime-reviewing-card">
        <span aria-hidden="true" className="runtime-reviewing-spinner" />
        <div className="runtime-reviewing-copy">
          <span>{manual ? "等待教师审核" : "审核处理中"}</span>
          <h3>{manual ? "材料已提交，等待流程发布者审核" : "材料已提交，正在自动审核"}</h3>
          <p>{manual ? submittedAtLabel : `第 ${attemptCount} 次审核 · ${submittedAtLabel}`}</p>
          <small>审核结果会自动刷新，你可以先关闭此窗口处理其他事项。</small>
        </div>
      </section> : null}
      {node.kind === "file" || (node.kind === "confirmation" && Boolean(node.fileReviewSteps?.length)) ? <ReviewProgress runtime={runtime} onPreviewReview={onPreviewReview} /> : null}
      <h3 className="runtime-reviewing-submission-title">本次提交内容</h3>
      <ReadonlySubmission
        instanceId={instanceId}
        node={node}
        visibleIds={runtime.answerSheetVisibleIds}
        onDownloadFile={onDownloadFile}
        payload={runtime.submission}
        submittedAt={runtime.submittedAt}
        memoryFill={memoryFill}
        memoryAudit={memoryAudit}
      />
    </div>
  );
}

function RuntimeWarningDialog({
  category,
  idPrefix,
  message,
  onClose,
  title,
}: {
  category: string;
  idPrefix: string;
  message: string;
  onClose: () => void;
  title: string;
}) {
  useEffect(() => {
    const handleEscape = (event: KeyboardEvent) => {
      if (event.key !== "Escape" || event.defaultPrevented || event.isComposing) return;
      event.preventDefault();
      onClose();
    };
    window.addEventListener("keydown", handleEscape);
    return () => window.removeEventListener("keydown", handleEscape);
  }, [onClose]);

  const messageId = `${idPrefix}-message`;
  const titleId = `${idPrefix}-title`;
  return (
    <div
      className="runtime-warning-backdrop"
      onMouseDown={(event) => event.stopPropagation()}
    >
      <section
        aria-describedby={messageId}
        aria-labelledby={titleId}
        aria-modal="true"
        className="runtime-warning-dialog"
        role="alertdialog"
      >
        <span aria-hidden="true" className="runtime-warning-icon">
          <svg fill="none" viewBox="0 0 24 24">
            <path d="M12 8v5" stroke="currentColor" strokeLinecap="round" strokeWidth="2" />
            <path d="M12 16.5h.01" stroke="currentColor" strokeLinecap="round" strokeWidth="2.5" />
            <path d="M10.3 4.4 3.2 17a2 2 0 0 0 1.75 3h14.1a2 2 0 0 0 1.75-3L13.7 4.4a1.95 1.95 0 0 0-3.4 0Z" stroke="currentColor" strokeLinejoin="round" strokeWidth="1.8" />
          </svg>
        </span>
        <div className="runtime-warning-copy">
          <span>{category}</span>
          <h3 id={titleId}>{title}</h3>
          <p id={messageId}>{message}</p>
        </div>
        <footer>
          <button autoFocus onClick={onClose} type="button">我知道了</button>
        </footer>
      </section>
    </div>
  );
}

function SubmissionDownloadButton({ filename, onDownload }: { filename: string; onDownload: () => void }) {
  return <button className="runtime-attachment-download" type="button" onClick={onDownload}
    title="下载文件" aria-label={`下载文件：${filename}`}>
    <svg aria-hidden="true" viewBox="0 0 24 24" fill="none"><path d="M12 3v12m-4-4 4 4 4-4M5 16v4h14v-4" /></svg>
  </button>;
}

function ReadonlySubmission({
  visibleIds,
  formValues = {},
  instanceId,
  node,
  onDownloadFile,
  payload,
  submittedAt,
  lockedSummary = false,
  memoryFill,
  memoryAudit,
}: {
  visibleIds?: string[];
  formValues?: Record<string, Record<string, unknown>>;
  instanceId: string;
  node: AcademicFlowNode;
  onDownloadFile?: (fileId: string) => void;
  payload: Record<string, unknown>;
  submittedAt: string | null;
  lockedSummary?: boolean;
  memoryFill?: RuntimeNodeInstance["submissionMemoryFill"];
  memoryAudit?: MemoryAuditField[];
}) {
  if (node.kind === "answer_sheet") {
    if (node.answerSheet?.displayRules && !visibleIds) return <p role="alert">显示快照缺失或失效，需要重新提交，请联系教师开放作答。</p>;
    return (
      <RuntimeAnswerSheet
        errors={{}}
        formValues={formValues}
        instanceId={instanceId}
        node={node}
        payload={payload}
        readonly
        visibleIds={visibleIds}
      />
    );
  }
  if (node.kind === "branch") return (
    <div className="runtime-branch-summary">
      <span className="runtime-branch-icon" aria-hidden="true">
        <svg fill="none" viewBox="0 0 24 24"><circle cx="6" cy="5" r="2" /><circle cx="6" cy="19" r="2" /><circle cx="18" cy="5" r="2" /><path d="M6 7v10M18 7a9 9 0 0 1-9 9H6" /></svg>
      </span>
      <div className="runtime-branch-selection"><span>已选择的分支</span><strong>{node.branches?.find((option) => option.id === payload.branchId)?.label ?? "未选择"}</strong></div>
      <svg className="runtime-branch-check" aria-hidden="true" fill="none" viewBox="0 0 24 24"><circle cx="12" cy="12" r="9" /><path d="m8 12 3 3 5-6" /></svg>
    </div>
  );
  if (node.kind === "form") {
    return <ReadonlyFormFields fields={node.infoFields} payload={payload} memoryFill={memoryFill} memoryAudit={memoryAudit} />;
  }
  if (node.kind === "file") {
    const file = payload.file;
    const fileData = file && typeof file === "object" ? file as Record<string, unknown> : {};
    const filename = formatSubmittedValue(fileData.name);
    const extension = typeof fileData.name === "string" ? fileData.name.match(/\.([a-z0-9]{1,6})$/i)?.[1].toUpperCase() : undefined;
    return (
      <section className="runtime-file-summary" aria-label="已提交文件">
        <div className="runtime-attachment-type" aria-hidden="true">
          <svg viewBox="0 0 24 24" fill="none"><path d="M14 3H6v18h12V7l-4-4Zm0 0v5h4M9 12h6m-6 4h6" /></svg>
          <span>{extension || "FILE"}</span>
        </div>
        <div className="runtime-attachment-details">
          <strong>{filename}</strong>
          <span>{formatFileSize(fileData.size)} · 已提交</span>
          <small>提交于 {formatDateTime(submittedAt)}</small>
        </div>
        {typeof fileData.fileId === "string" && onDownloadFile ? (
          <SubmissionDownloadButton filename={filename} onDownload={() => onDownloadFile(fileData.fileId as string)} />
        ) : null}
      </section>
    );
  }

  if (node.kind === "confirmation" && Array.isArray(payload.scans)) {
    const scans = Array.isArray(payload.scans) ? payload.scans : [];
    return <section className="runtime-readonly-submission runtime-readonly-confirmation runtime-submitted-files">
      <header className="runtime-submitted-files-heading">
        <h3>已提交文件</h3>
        {lockedSummary ? <><span className="runtime-submission-lock">已锁定</span>
          <small>提交时间：{formatDateTime(submittedAt)}</small></> : null}
      </header>
      <ul className="runtime-submitted-scan-list">{scans.map((value, index) => {
        const scan = value && typeof value === "object" ? value as Record<string, unknown> : {};
        const fileId = typeof scan.fileId === "string" ? scan.fileId : "";
        return <li key={fileId || index}><FileFormatIcon filename={formatSubmittedValue(scan.name)} /><span className="runtime-submitted-file-name" title={formatSubmittedValue(scan.name)}>{formatSubmittedValue(scan.name)}</span><small>{Number(scan.pageCount) > 0 ? `${formatSubmittedValue(scan.pageCount)} 页` : "页数未统计"}</small>{fileId && onDownloadFile ? <SubmissionDownloadButton filename={formatSubmittedValue(scan.name)} onDownload={() => onDownloadFile(fileId)} /> : null}</li>;
      })}</ul>
    </section>;
  }
  return (
    <section className="runtime-readonly-submission runtime-readonly-confirmation">
      <strong>已提交</strong>
    </section>
  );
}

function getStateHint(status: RuntimeNodeStatus) {
  if (status === "locked") return "需等待所有上游节点审核通过。";
  if (status === "scheduled") return "前置节点已完成，请等待到达起始时间。";
  if (status === "expired") return "节点已截止，请联系教师申请延期。";
  if (status === "reviewing" || status === "submitted") return "材料已提交，正在等待审核。";
  if (status === "audit_error") return "自动审核异常，可重试审核；如需更换材料，请重新上传后提交。";
  if (status === "approved") return "该节点已完成，提交内容已锁定。";
  return "请根据退回意见修改后重新提交。";
}

function formatCountdown(value: string, now: number) {
  const remaining = Math.max(0, new Date(value).getTime() - now);
  const minutes = Math.ceil(remaining / 60_000);
  if (minutes < 60) return `约 ${minutes} 分钟后开放`;
  const hours = Math.ceil(minutes / 60);
  if (hours < 48) return `约 ${hours} 小时后开放`;
  return `约 ${Math.ceil(hours / 24)} 天后开放`;
}

function formatSubmittedValue(value: unknown): string {
  if (value === null || value === undefined || value === "") return "未记录";
  return typeof value === "string" || typeof value === "number" || typeof value === "boolean"
    ? String(value)
    : "未记录";
}

function formatDateTime(value: string | null): string {
  if (!value) return "未记录";
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? "未记录" : date.toLocaleString("zh-CN");
}

function formatFileSize(value: unknown): string {
  if (typeof value !== "number" || !Number.isFinite(value) || value < 0) return "未记录";
  if (value < 1024) return `${value} B`;
  if (value < 1024 * 1024) return `${(value / 1024).toFixed(1)} KB`;
  return `${(value / (1024 * 1024)).toFixed(1)} MB`;
}

function AuditMarkdown({ value }: { value: string }) {
  return (
    <div className="runtime-audit-markdown">
      <Markdown
        skipHtml
        components={{
          a({ node: _node, ...props }) {
            return <a {...props} rel="noopener noreferrer" target="_blank" />;
          },
          img() {
            return null;
          },
        }}
      >
        {value}
      </Markdown>
    </div>
  );
}

function AuditResult({ audit, onConfirm, busy }: {
  audit: NonNullable<RuntimeNodeInstance["audit"]>;
  onConfirm: () => void;
  busy: boolean;
}) {
  const reason = audit.reason?.trim() ?? "";
  const visibleReason = audit.status === "reviewing" && !audit.consistencyOutcome
    ? ""
    : reason || (
      audit.status === "rejected"
        ? "审核未提供具体说明，请根据节点要求修改后重新提交。"
        : ""
    );
  if (!visibleReason && audit.status !== "reviewing") return null;
  return (
    <section className={`runtime-audit-result ${audit.status}`}>
      <strong>
        {audit.consistencyOutcome === "inconclusive" ? "暂无法核验"
          : audit.status === "reviewing" ? `自动审核中（第 ${audit.attemptCount || 1} 次执行）` : "审核结果"}
      </strong>
      {visibleReason ? <AuditMarkdown value={visibleReason} /> : null}
      {audit.confirmation ? (
        <button className="primary-action" disabled={busy} onClick={onConfirm} type="button">
          确认本次填写正确
        </button>
      ) : null}
      {audit.processingState === "paused_error" && audit.canRetry ? (
        <p className="runtime-state-hint">核对暂时未能完成，当前提交仍在审核中。</p>
      ) : null}
    </section>
  );
}

function getDraftFile(file: unknown): {
  fileId?: unknown;
  name?: unknown;
  originalName?: unknown;
  size?: unknown;
} | null {
  if (!file || typeof file !== "object") return null;
  return file as {
    fileId?: unknown;
    name?: unknown;
    originalName?: unknown;
    size?: unknown;
  };
}

function getDraftFileName(file: unknown): string {
  const value = getDraftFile(file);
  if (!value) return "尚未选择";
  if (typeof value.originalName === "string" && value.originalName) return value.originalName;
  if (typeof value.name === "string" && value.name) return value.name;
  return "尚未选择";
}


function NodeReferenceCard({ asset, nodeInstanceId, label, compact = false }: { asset: NodeTemplateAsset; nodeInstanceId: string; label: string; compact?: boolean }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const download = async () => {
    setBusy(true); setError("");
    try {
      await saveStudentFile("reference", nodeInstanceId, asset.originalName || label, asset.assetId);
    } catch (reason) { setError(reason instanceof Error ? reason.message : "参考文件下载失败"); }
    finally { setBusy(false); }
  };
  return <section className={compact ? "runtime-material-row" : "runtime-node-reference"} aria-label={label}>
    {compact ? <FileFormatIcon filename={asset.originalName} /> : null}
    <div className={compact ? "runtime-material-copy" : undefined}><strong>{label}</strong><p title={asset.originalName}>{asset.originalName}</p>{compact ? null : <small>可选参考资料，不影响材料提交。</small>}</div>
    {compact ? <small className="runtime-material-status">可选</small> : null}
    <button className="runtime-material-download" aria-label={busy ? "正在下载参考" : "下载参考"} title={busy ? "正在下载参考" : "下载参考"} aria-busy={busy} type="button" disabled={busy} onClick={() => void download()}><svg aria-hidden="true" viewBox="0 0 24 24" fill="none"><path d="M12 3v12m-4-4 4 4 4-4M5 16v4h14v-4" /></svg></button>
    {error ? <p role="alert" className="dialog-error">{error}</p> : null}
  </section>;
}
