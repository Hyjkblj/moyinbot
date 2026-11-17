import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { createPortal } from "react-dom";
import { ApiError, workflowApi } from "./api";
import { saveDownload } from "./download";
import type { ExportJob } from "./runtimeTypes";
import { WorkAssistantContext, type AssistantQuestion, type WorkAssistantSession } from "./WorkAssistantContext";
import { useFillingPreview } from "./useFillingPreview";
import { StudentAssistantContent } from "./StudentAssistantContent";
import { TeacherAssistantContent } from "./TeacherAssistantContent";
import { AssistantChat } from "./AssistantChat";
import { AssistantIcon } from "./AssistantIcon";
import { ExportTaskList } from "./ExportTaskList";
import { homepageChatContext, isAssistantActionAllowed, type AssistantAction } from "./assistantProtocol";
import "./workAssistant.css";


type ExportTasksValue = {
  jobs: ExportJob[];
  submitting: string[];
  start: (versionId: string) => void;
  openTasks: () => void;
};
const ExportTasksContext = createContext<ExportTasksValue | null>(null);
export function useExportTasks() {
  const value = useContext(ExportTasksContext);
  if (!value) throw new Error("ExportTasksProvider is required");
  return value;
}

export function ExportTasksProvider({ teacherId, audience, visible, children, onOpenStudentFlow, onOpenTeacherFlow, pageKey, currentFlowId, currentInstanceId }: {
  teacherId: number | string | null; audience: "teacher" | "student"; visible: boolean; children: ReactNode;
  onOpenStudentFlow?: (flowId: string) => Promise<void>;
  onOpenTeacherFlow?: (flowId: string) => void;
  pageKey: string;
  currentFlowId?: string | null;
  currentInstanceId?: string | null;
}) {
  const [jobs, setJobs] = useState<ExportJob[]>([]);
  const [submitting, setSubmitting] = useState<string[]>([]);
  const [open, setOpen] = useState(false);
  const [session, setSession] = useState<WorkAssistantSession | null>(null);
  const currentSession = audience === "student" && visible && session?.kind === "student_node" ? session : null;
  const teacherSession = audience === "teacher" && visible && session?.kind === "teacher_flow" ? session : null;
  const taskKey = currentSession ? JSON.stringify([currentSession.kind, currentSession.nodeInstanceId, currentSession.flowVersionId,
    currentSession.attemptNo, currentSession.status, currentSession.deadline, currentSession.textFieldIds]) : teacherSession?.key ?? "no-task";
  const [question, setQuestion] = useState<AssistantQuestion | null>(null);
  const [chatScope, setChatScope] = useState<"general" | "task">("general");
  const questionSequence = useRef(0);
  const [exportJobId, setExportJobId] = useState<string | null>(null);
  const [businessRevision, setBusinessRevision] = useState(0);
  const register = useCallback((next: WorkAssistantSession) => {
    setSession(next);
    return () => setSession((current) => current === next ? null : current);
  }, []);
  const [tab, setTab] = useState<"notifications" | "chat" | "companions">("notifications");
  const ask = useCallback((message: string, fieldIds?: string[]) => {
    setExportJobId(null);
    setChatScope("task");
    setQuestion({ id: ++questionSequence.current, message, fieldIds });
    setTab("chat"); setOpen(true);
  }, []);
  const notifyBusinessChange = useCallback(() => setBusinessRevision((value) => value + 1), []);
  const workspaceValue = useMemo(() => ({ open, register, ask, notifyBusinessChange }), [open, register, ask, notifyBusinessChange]);
  useEffect(() => { setExportJobId(null); setQuestion(null); }, [pageKey, taskKey]);
  const launcherRef = useRef<HTMLButtonElement>(null);
  const closePanel = useCallback(() => { setOpen(false); window.requestAnimationFrame(() => launcherRef.current?.focus()); }, []);
  const [size, setSize] = useState({ width: 360, height: 440 });
  const resizeOrigin = useRef<{ x: number; y: number; width: number; height: number } | null>(null);
  const resize = (width: number, height: number) => setSize({
    width: Math.min(Math.max(280, width), Math.max(0, window.innerWidth - 40)),
    height: Math.min(Math.max(280, height), Math.max(0, window.innerHeight - 110)),
  });
  const openTasks = useCallback(() => { setTab("notifications"); setOpen(true); }, []);
  const activeVisit = currentSession?.visitKey;
  useEffect(() => {
    if (!open || !activeVisit) return;
    const frame = window.requestAnimationFrame(() => currentSession?.host.querySelector<HTMLElement>(".export-task-panel > header > button")?.focus());
    return () => window.cancelAnimationFrame(frame);
    // Keep input-driven context updates from moving focus back to the panel header.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, activeVisit]);
  useEffect(() => {
    if (!open || !visible) return;
    const close = (event: KeyboardEvent) => {
      if (event.key !== "Escape" || event.defaultPrevented || event.isComposing) return;
      if (document.querySelector('dialog[open], [role="alertdialog"]')) return;
      event.preventDefault();
      event.stopPropagation();
      closePanel();
    };
    window.addEventListener("keydown", close, true);
    return () => window.removeEventListener("keydown", close, true);
  }, [open, visible, closePanel]);
  const fillingPreview = useFillingPreview(currentSession, open && tab === "notifications");
  const readyCount = fillingPreview.data?.items.filter((item) => item.status === "ready"
    && currentSession?.emptyFieldIds.includes(item.fieldId)).length ?? 0;
  const [nudgeVisit, setNudgeVisit] = useState("");
  const nudged = useRef(new Set<string>());
  useEffect(() => {
    if (!currentSession) { nudged.current.clear(); setNudgeVisit(""); return; }
    if (!readyCount || open || nudged.current.has(currentSession.visitKey)) return;
    nudged.current.add(currentSession.visitKey);
    setNudgeVisit(currentSession.visitKey);
  }, [currentSession, readyCount, open]);
  useEffect(() => {
    if (!nudgeVisit) return;
    const timer = window.setTimeout(() => setNudgeVisit(""), 8_000);
    return () => window.clearTimeout(timer);
  }, [nudgeVisit]);
  const locate = (fieldId: string) => {
    if (!currentSession) return;
    if (window.matchMedia("(max-width: 980px)").matches) setOpen(false);
    currentSession.locate(fieldId);
  };
  const [error, setError] = useState("");
  const [downloading, setDownloading] = useState<string | null>(null);
  const activeRequests = useRef(new Set<string>());
  const downloadBusy = useRef(false);
  const attemptedDownloads = useRef(new Set<string>());
  const alive = useRef(true);
  useEffect(() => { alive.current = true; return () => { alive.current = false; }; }, []);
  const refresh = useCallback(async () => {
    const next = await workflowApi.listExportJobs();
    if (alive.current) setJobs(next);
  }, []);
  useEffect(() => {
    if (teacherId === null || audience !== "teacher" || !visible) return;
    let cancelled = false;
    let timer: ReturnType<typeof setTimeout>;
    const poll = async () => {
      try {
        const next = await workflowApi.listExportJobs();
        if (!cancelled) setJobs(next);
      } catch (reason) {
        if (!cancelled) setError(reason instanceof Error ? reason.message : "导出任务读取失败");
        if (reason instanceof ApiError && [401, 403].includes(reason.status)) {
          if (!cancelled) setJobs([]);
          return;
        }
      }
      if (!cancelled) timer = setTimeout(() => void poll(), 3000);
    };
    void poll();
    return () => { cancelled = true; clearTimeout(timer); };
  }, [teacherId, audience, visible]);
  const start = async (versionId: string) => {
    if (teacherId === null || activeRequests.current.has(versionId)) return;
    openTasks();
    setError("");
    if (jobs.some((job) => job.versionId === versionId && ["pending", "running"].includes(job.status))) return;
    activeRequests.current.add(versionId);
    setSubmitting((current) => [...current, versionId]);
    try {
      const job = await workflowApi.createExportJob(versionId);
      if (alive.current) setJobs((current) => [job, ...current.filter((item) => item.id !== job.id)]);
    } catch (reason) {
      if (alive.current) setError(reason instanceof Error ? reason.message : "创建导出任务失败");
    } finally {
      activeRequests.current.delete(versionId);
      if (alive.current) setSubmitting((current) => current.filter((id) => id !== versionId));
    }
  };
  const seen = useCallback(async (id: string) => {
    try {
      await workflowApi.markExportJobSeen(id);
      if (alive.current) setJobs((current) => current.map((job) => job.id === id ? { ...job, seen: true } : job));
    } catch (reason) { if (alive.current) setError(reason instanceof Error ? reason.message : "更新提醒失败"); }
  }, []);
  const download = useCallback(async (job: ExportJob, automatic = false) => {
    if (downloadBusy.current || teacherId === null) return;
    downloadBusy.current = true;
    attemptedDownloads.current.add(job.id);
    if (!automatic) openTasks();
    setDownloading(job.id);
    setError("");
    try {
      const result = await workflowApi.downloadExportJob(job.id);
      if (!alive.current) return;
      saveDownload(result.blob, result.filename);
      await seen(job.id);
    } catch (reason) {
      if (alive.current) {
        setError(reason instanceof Error ? reason.message : "下载失败，请重试");
        openTasks();
      }
    } finally {
      downloadBusy.current = false;
      if (alive.current) setDownloading(null);
    }
  }, [teacherId, openTasks, seen]);
  useEffect(() => {
    if (!visible || teacherId === null || downloading) return;
    const next = jobs.find((job) => job.status === "completed" && !job.seen
      && !attemptedDownloads.current.has(job.id));
    if (next) void download(next, true);
  }, [jobs, downloading, visible, teacherId, download]);
  const running = jobs.filter((job) => ["pending", "running"].includes(job.status)).length;
  const unread = jobs.filter((job) => !job.seen && ["completed", "failed"].includes(job.status));
  const notice = unread[0];
  const selectedJob = audience === "teacher" ? jobs.find((job) => job.id === exportJobId) : undefined;
  const availableChatSession: WorkAssistantSession | null = selectedJob ? {
    kind: "teacher_export", key: `export:${selectedJob.id}:${selectedJob.status}`, jobId: selectedJob.id, flowName: selectedJob.flowName,
  } : currentSession ?? teacherSession;
  const chatSession = chatScope === "task" ? availableChatSession : null;
  const onAction = (action: AssistantAction, target = chatSession) => {
    if (!target) return;
    const scope = target.kind === "student_node" ? { kind: target.kind, nodeInstanceId: target.nodeInstanceId, fieldIds: target.textFieldIds }
      : target.kind === "teacher_flow" ? { kind: target.kind, flowId: target.flowId, versionId: target.versionId, reviewNodeKeys: target.reviewNodeKeys } : { kind: target.kind };
    if (!isAssistantActionAllowed(action, scope)) return;
    if (action.kind === "open_export_tasks") { openTasks(); return; }
    if (target.kind === "student_node") {
      if (action.kind === "locate_field" && action.fieldId) locate(action.fieldId);
      if (action.kind === "open_review_detail") { setOpen(false); target.openReview(); }
    } else if (target.kind === "teacher_flow") {
      setOpen(false);
      if (action.kind === "open_flow") target.openFlow();
      if (action.kind === "open_review_queue" && action.nodeKey) target.openReview(action.nodeKey);
    }
  };
  const assistant = visible ? <div className={`export-task-center${currentSession ? " is-runtime-assistant" : ""}${audience === "teacher" ? " is-teacher-assistant" : ""}`} onMouseDown={(event) => event.stopPropagation()}>
      <button ref={launcherRef} type="button" className="export-task-launcher" onClick={() => setOpen((value) => !value)} aria-expanded={open} aria-controls="work-assistant-panel" aria-label={audience === "student" ? `工作助手${readyCount ? `，${readyCount} 项填写参考` : ""}` : `工作助手，${running} 个任务进行中，${unread.length} 条未读通知`} title="工作助手">
        <svg viewBox="0 0 24 24" width="26" height="26" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
          <rect x="4" y="7" width="16" height="13" rx="4" /><path d="M12 3v4M2 12v4m20-4v4M9 16h6" /><circle cx="9" cy="12" r=".8" /><circle cx="15" cy="12" r=".8" />
        </svg>
        {unread.length > 0 && <span className="assistant-unread" aria-hidden="true">{unread.length > 99 ? "99+" : unread.length}</span>}
        {running > 0 && <span className="assistant-running" aria-hidden="true" />}
        {audience === "student" && readyCount > 0 && <span className="assistant-reference-dot" aria-hidden="true" />}
      </button>
      {!open && readyCount > 0 && nudgeVisit === currentSession?.visitKey && <section className="assistant-reference-nudge" role="status">
        <button onClick={openTasks} type="button">有 {readyCount} 项历史参考 · 查看</button>
        <button aria-label="关闭参考提示" onClick={() => setNudgeVisit("")} type="button">×</button>
      </section>}
      {notice && !open && <section className="export-task-toast" role="status">
        <strong>{notice.status === "completed" ? "材料已打包" : "材料打包失败"}</strong>
        <p>{notice.flowName}</p>
        {notice.status === "failed" && <p>{notice.error}</p>}
        <div className="export-task-actions">
          {notice.status === "completed" ? <button type="button" disabled={!!downloading} onClick={() => void download(notice)}>{downloading === notice.id ? "正在下载…" : "下载 ZIP"}</button> : <button type="button" onClick={() => void start(notice.versionId)}>重试</button>}
          <button type="button" onClick={() => void seen(notice.id)}>知道了</button>
        </div>
      </section>}
      <section id="work-assistant-panel" className="export-task-panel" aria-label="工作助手" style={{ width: size.width, height: size.height, display: open ? undefined : "none" }}>
        <button type="button" className="assistant-resize" aria-label="调整弹窗大小，使用方向键或拖动" title="拖动调整大小"
          onPointerDown={(event) => {
            const bounds = event.currentTarget.parentElement!.getBoundingClientRect();
            resizeOrigin.current = { x: event.clientX, y: event.clientY, width: bounds.width, height: bounds.height };
            event.currentTarget.setPointerCapture(event.pointerId);
          }}
          onPointerMove={(event) => {
            const origin = resizeOrigin.current;
            if (origin) resize(origin.width + origin.x - event.clientX, origin.height + origin.y - event.clientY);
          }}
          onPointerUp={() => { resizeOrigin.current = null; }}
          onPointerCancel={() => { resizeOrigin.current = null; }}
          onLostPointerCapture={() => { resizeOrigin.current = null; }}
          onKeyDown={(event) => {
            if (!["ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown"].includes(event.key)) return;
            event.preventDefault();
            resize(size.width + (event.key === "ArrowLeft" ? 20 : event.key === "ArrowRight" ? -20 : 0),
              size.height + (event.key === "ArrowUp" ? 20 : event.key === "ArrowDown" ? -20 : 0));
          }}>{audience === "teacher" ? <AssistantIcon name="resize" size={14} /> : "⤢"}</button>
        <header><div>{audience === "teacher" && <span className="assistant-brand-mark"><AssistantIcon name="assistant" size={22} /></span>}<strong>工作助手</strong></div><button type="button" onClick={closePanel} aria-label="收起工作助手">{audience === "teacher" ? <AssistantIcon name="close" /> : currentSession ? "返回填写" : "−"}</button></header>
        <nav className="assistant-tabs" aria-label="助手栏目">
          <button type="button" aria-pressed={tab === "notifications"} onClick={() => setTab("notifications")}>{audience === "teacher" && <AssistantIcon name="bell" size={16} />}通知{unread.length > 0 ? ` · ${unread.length}` : ""}</button>
          <button type="button" aria-pressed={tab === "chat"} onClick={() => setTab("chat")}>{audience === "teacher" && <AssistantIcon name="chat" size={16} />}Chat</button>
          <button type="button" aria-pressed={tab === "companions"} onClick={() => setTab("companions")}>{audience === "teacher" && <AssistantIcon name="companions" size={16} />}伙伴</button>
        </nav>
        {tab === "companions" && <div className="assistant-placeholder">
          {audience === "teacher" && <span className="assistant-empty-mark"><AssistantIcon name="companions" size={32} /></span>}
          <strong>伙伴</strong>
          <span>暂未开放</span>
          {audience !== "teacher" && <p>未来在这里与宠物和 Agent 互动。</p>}
        </div>}
        <div className="assistant-chat-pane" hidden={tab !== "chat"}>
          {availableChatSession && <div className="assistant-scope-options" aria-label="对话范围">
            <button type="button" aria-pressed={!chatSession} onClick={() => { setChatScope("general"); setExportJobId(null); setQuestion(null); }}>通用对话</button>
            <button type="button" aria-pressed={!!chatSession} onClick={() => { setChatScope("task"); setQuestion(null); }}>当前任务</button>
          </div>}
          {selectedJob && teacherSession && chatScope === "task" && <button className="assistant-return-task" type="button" onClick={() => { setExportJobId(null); setQuestion(null); }}>返回当前流程问答</button>}
          <AssistantChat key={chatSession ? selectedJob ? chatSession.key : taskKey : `general:${audience}:${pageKey}`} session={chatSession} audience={audience} active={open && tab === "chat"} question={chatSession ? question : null} onAction={onAction} generalContext={homepageChatContext(audience, currentFlowId, currentInstanceId)} />
        </div>
        {open && tab === "notifications" && (audience === "student" ? <StudentAssistantContent session={currentSession} preview={fillingPreview} onLocate={locate} onAsk={ask}
          onOpenFlow={onOpenStudentFlow ? async (flowId) => { await onOpenStudentFlow(flowId); setOpen(false); } : undefined} />
          : <TeacherAssistantContent session={teacherSession ? { ...teacherSession, openProgress: () => { setOpen(false); teacherSession.openProgress(); } } : null} revision={businessRevision} onAsk={ask} onAction={(action) => onAction(action, teacherSession)}
            onOpenFlow={onOpenTeacherFlow ? (flowId) => { onOpenTeacherFlow(flowId); setOpen(false); } : undefined}>
            <ExportTaskList jobs={jobs} error={error} downloading={downloading} submitting={submitting}
              onRefresh={() => void refresh().then(() => setError("")).catch(() => {})}
              onDownload={(job) => void download(job)} onStart={(id) => void start(id)} onSeen={(id) => void seen(id)}
              onAsk={(job) => { setExportJobId(job.id); setChatScope("task"); setQuestion({ id: ++questionSequence.current, message: "请解释这项导出任务的状态，以及下一步该如何处理。" }); setTab("chat"); setOpen(true); }} />
          </TeacherAssistantContent>)}
      </section>
    </div> : null;
  return <ExportTasksContext.Provider value={{ jobs, submitting, start: (id) => void start(id), openTasks }}>
    <WorkAssistantContext.Provider value={workspaceValue}>
      {children}
      {currentSession ? createPortal(assistant, currentSession.host) : assistant}
    </WorkAssistantContext.Provider>
  </ExportTasksContext.Provider>;
}
