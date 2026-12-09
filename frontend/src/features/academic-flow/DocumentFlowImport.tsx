import { DocumentWorkspaceButton } from "./DocumentWorkspaceButton";
import { useEffect, useRef, useState } from "react";
import { randomUuid } from "../../utils/randomUuid";
import { ApiError, type ServerFlow } from "./api";
import { authApi } from "../auth/authApi";
import { modelCardsApi, type ModelCard } from "../admin/modelCardsApi";
import { flowImportsApi, importStatusLabels, planReanalyzeCode, processingImportStates, type FlowImport, type ImportWorkspace, type StudentTaskPlan, type WorkspaceStage } from "./flowImportsApi";
import { listWorkspaces, removeWorkspace, storeWorkspace } from "./importWorkspaceStore";
import { DocumentImportSetup } from "./DocumentImportSetup";
import { DocumentWorkspaceEvidence } from "./DocumentWorkspaceEvidence";
import { DocumentGenerationProgress } from "./DocumentGenerationProgress";
import "./documentFlowWorkspace.css";

function errorMessage(reason: unknown) {
  return reason instanceof Error ? reason.message : "操作失败，请重试";
}
const stageStatuses: Record<WorkspaceStage, string> = { parse: "PARSING", analyze: "ANALYZING", generate: "GENERATING", validate: "VALIDATING" };
function nextStage(status: string): WorkspaceStage | null {
  if (status === "UPLOADED" || status.startsWith("PARSING")) return "parse";
  if (status.startsWith("ANALYZING")) return "analyze";
  if (status.startsWith("GENERATING")) return "generate";
  if (status.startsWith("VALIDATING")) return "validate";
  return null;
}

export default function DocumentFlowImport({ onClose, onCreated }: { onClose: () => void; onCreated: (flow: ServerFlow) => void }) {
  const heading = useRef<HTMLHeadingElement>(null);
  const [cards, setCards] = useState<ModelCard[]>([]);
  const [cardId, setCardId] = useState("");
  const [files, setFiles] = useState<File[]>([]);
  const [ownerId, setOwnerId] = useState<number | null>(null);
  const [tasks, setTasks] = useState<FlowImport[]>([]);
  const [localDrafts, setLocalDrafts] = useState<ImportWorkspace[]>([]);
  const [workspace, setWorkspace] = useState<ImportWorkspace | null>(null);
  const [savedTask, setSavedTask] = useState<FlowImport | null>(null);
  const [busy, setBusy] = useState(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const [storageWarning, setStorageWarning] = useState("");
  const [json, setJson] = useState("");
  const [editing, setEditing] = useState(false);
  const [taskPlan, setTaskPlan] = useState<StudentTaskPlan | null>(null);
  const [showRecords, setShowRecords] = useState(false);
  const [modelsLoading, setModelsLoading] = useState(true);
  const [recordsError, setRecordsError] = useState("");
  const [modelError, setModelError] = useState("");
  const [elapsed, setElapsed] = useState(0);
  const clock = useRef<{ id: string; accumulated: number; started: number | null }>({ id: "", accumulated: 0, started: null });
  const latestWorkspace = useRef<ImportWorkspace | null>(null);
  latestWorkspace.current = workspace;
  const clockMs = () => clock.current.accumulated + (clock.current.started === null ? 0 : performance.now() - clock.current.started);
  const freezeClock = () => {
    if (clock.current.started === null) return;
    clock.current.accumulated = clockMs(); clock.current.started = null;
    const draft = latestWorkspace.current;
    if (draft?.id === clock.current.id) {
      const timed = { ...draft, processingMs: Math.floor(clock.current.accumulated) };
      latestWorkspace.current = timed;
      if (mounted.current) { setWorkspace(timed); setElapsed(Math.floor(clock.current.accumulated / 1000)); }
      void storeWorkspace(timed).catch(() => {});
    }
  };
  const [reload, setReload] = useState(0);
  const controller = useRef<AbortController | null>(null);
  const operation = useRef(0);
  const mounted = useRef(true);
  const task = workspace ?? savedTask;

  useEffect(() => {
    if (!workspace) return;
    const timer = setTimeout(() => { void storeWorkspace(workspace).catch((reason) => {
      if (mounted.current) setStorageWarning(errorMessage(reason));
    }); }, 400);
    return () => clearTimeout(timer);
  }, [workspace]);

  useEffect(() => {
    mounted.current = true;
    heading.current?.focus();
    return () => { mounted.current = false; freezeClock(); operation.current += 1; controller.current?.abort(); };
  }, []);
  useEffect(() => {
    let cancelled = false;
    authApi.me("teacher").then(async identity => {
      if (cancelled) return;
      setOwnerId(identity.id);
      const results = await Promise.allSettled([modelCardsApi.list(), flowImportsApi.list()] as const);
      if (cancelled) return;
      const [models, imports] = results;
      if (models.status === "fulfilled") { setCards(models.value.cards); setModelError(""); }
      else setModelError(errorMessage(models.reason));
      if (imports.status === "fulfilled") { setTasks(imports.value); setRecordsError(""); }
      else setRecordsError(errorMessage(imports.reason));
      setModelsLoading(false);
      try { const drafts = await listWorkspaces(identity.id); if (!cancelled) setLocalDrafts(drafts); }
      catch (reason) { if (!cancelled) setStorageWarning(errorMessage(reason)); }
    }).catch((reason: unknown) => { if (!cancelled) { setError(errorMessage(reason)); setModelsLoading(false); } });
    return () => { cancelled = true; };
  }, [reload]);

  useEffect(() => {
    if (!busy) return;
    const timer = setInterval(() => setElapsed(Math.floor(clockMs() / 1000)), 1000);
    return () => clearInterval(timer);
  }, [busy]);
  useEffect(() => {
    if (!workspace && !busy) return;
    const leave = (event: BeforeUnloadEvent) => { event.preventDefault(); event.returnValue = ""; };
    window.addEventListener("beforeunload", leave);
    return () => window.removeEventListener("beforeunload", leave);
  }, [workspace, busy]);

  // Only older persisted imports need polling. New workspaces are JSON request chains.
  const savedId = savedTask?.id;
  const processingSaved = Boolean(savedTask && processingImportStates.has(savedTask.status));
  useEffect(() => {
    if (!savedId || !processingSaved) return;
    let cancelled = false;
    let timer: ReturnType<typeof setTimeout>;
    const poll = async () => {
      try {
        const next = await flowImportsApi.get(savedId);
        if (!cancelled) { setSavedTask(next); if (processingImportStates.has(next.status)) timer = setTimeout(poll, 2000); }
      } catch (reason) { if (!cancelled) { setError(errorMessage(reason)); timer = setTimeout(poll, 5000); } }
    };
    timer = setTimeout(poll, 1000);
    return () => { cancelled = true; clearTimeout(timer); };
  }, [savedId, processingSaved]);

  const persist = async (draft: ImportWorkspace) => {
    if (!mounted.current) return;
    if (clock.current.id === draft.id) draft = { ...draft, processingMs: Math.floor(clockMs()) };
    latestWorkspace.current = draft;
    setWorkspace(draft);
    try { await storeWorkspace(draft); if (mounted.current) setStorageWarning(""); }
    catch (reason) { if (mounted.current) setStorageWarning(`${errorMessage(reason)}；请保持本页打开并及时暂存。`); }
  };
  const perform = async (action: (signal: AbortSignal, epoch: number) => Promise<void>) => {
    const epoch = ++operation.current;
    const abort = new AbortController(); controller.current = abort;
    setBusy(true); setError("");
    try { await action(abort.signal, epoch); }
    catch (reason) { if (mounted.current && epoch === operation.current && !abort.signal.aborted) setError(errorMessage(reason)); }
    finally { if (mounted.current && epoch === operation.current) { freezeClock(); setBusy(false); setSaving(false); controller.current = null; } }
  };
  const current = (signal: AbortSignal, epoch: number) => mounted.current && !signal.aborted && epoch === operation.current;
  const pipeline = async (initial: ImportWorkspace, signal: AbortSignal, epoch: number) => {
    const previousMs = typeof initial.processingMs === "number" && Number.isFinite(initial.processingMs) ? Math.max(0, initial.processingMs) : 0;
    clock.current = { id: initial.id, accumulated: previousMs, started: performance.now() };
    setElapsed(Math.floor(previousMs / 1000));
    let draft = initial;
    while (current(signal, epoch)) {
      const stage = nextStage(draft.status);
      if (!stage) break;
      const status = stageStatuses[stage];
      draft = { ...draft, status, failure: null, updatedAt: new Date().toISOString() };
      await persist(draft);
      if (!current(signal, epoch)) return;
      try {
        const next = await flowImportsApi.stage(draft, stage, signal);
        if (!current(signal, epoch)) return;
        draft = next;
        await persist(draft);
        if (draft.status.endsWith("_FAILED")) return;
      } catch (reason) {
        if (!current(signal, epoch)) return;
        await persist({ ...draft, status: `${status}_FAILED`, failure: {
          errorCode: "STAGE_FAILED", errorMessage: errorMessage(reason), failedStage: status, retryable: true,
        } });
        throw reason;
      }
    }
  };
  const stop = () => {
    freezeClock(); operation.current += 1; controller.current?.abort(); controller.current = null; setBusy(false);
  };
  const close = () => {
    if (saving) return;
    if ((busy || workspace) && !window.confirm("离开将停止后续分析。未保存为流程的内容仅保存在本浏览器，最长 48 小时；浏览器存储不可用时无法恢复。确认返回？")) return;
    if (workspace) void storeWorkspace(workspace).catch(() => {});
    stop(); onClose();
  };
  const refreshLists = async () => {
    const imports = await flowImportsApi.list();
    if (mounted.current) { setTasks(imports); setRecordsError(""); }
    if (ownerId !== null) {
      try { const drafts = await listWorkspaces(ownerId); if (mounted.current) setLocalDrafts(drafts); }
      catch (reason) { if (mounted.current) setStorageWarning(errorMessage(reason)); }
    }
  };

  const expired = workspace ? Date.parse(workspace.expiresAt) <= Date.now() : false;
  const selectedModel = cards.find(card => card.id === cardId && card.hasApiKey && card.model);
  const startReason = modelsLoading ? "正在读取模型配置…" : modelError ? "请重试读取模型配置。" : ownerId === null ? "请先恢复教师登录状态。"
    : localDrafts.length >= 5 ? "本机恢复记录已满（5 份），请在创建记录中继续或放弃旧记录。"
    : !files.length ? "请选择要生成流程的文档。" : !selectedModel ? "请选择可用模型。" : "";
  const generating = Boolean(task && !saving && (
    busy || (!task.failure && nextStage(task.status) && !task.candidate?.config)
  ));
  const currentStep = !task ? 0 : generating ? 1 : 2;
  const steps = ["上传文档", "生成草稿", "核对结果", "进入设计器"];
  const technicalStep = !task || task.status === "UPLOADED" || task.status.startsWith("PARSING") ? 0
    : task.status.startsWith("ANALYZING") ? 1 : task.status.startsWith("GENERATING") ? 2 : 3;
  const backToSetup = async () => {
    if (busy || saving) return;
    if (workspace) await persist(workspace);
    setWorkspace(null); setSavedTask(null); setEditing(false); setShowRecords(true); setError("");
    await refreshLists();
  };
  return <section className="document-workspace" aria-labelledby="dw-title" aria-busy={busy}>
    <header className="dw-header">
      <div><DocumentWorkspaceButton icon="back" type="button" className="dw-back dw-quiet" disabled={saving} onClick={close}>返回教务流程</DocumentWorkspaceButton><h1 id="dw-title" ref={heading} tabIndex={-1}>从文档创建流程</h1></div>
      <DocumentWorkspaceButton icon="history" className={showRecords ? "dw-selected" : ""} aria-pressed={showRecords} type="button" disabled={busy || saving} onClick={() => { setShowRecords(value => !value); void refreshLists().catch(reason => setRecordsError(errorMessage(reason))); }}>{showRecords ? "返回当前创建" : `创建记录${localDrafts.length ? `（可继续 ${localDrafts.length} 份）` : ""}`}</DocumentWorkspaceButton>
    </header>
    {!showRecords ? <ol className={`dw-steps${generating ? " is-compact" : ""}`} aria-label="创建阶段">{steps.map((label, i) => <li key={label} className={i === currentStep ? "is-current" : i < currentStep ? "is-complete" : ""} aria-current={i === currentStep ? "step" : undefined}><span>{i + 1}</span><strong>{label}</strong></li>)}</ol> : null}
    {error ? <p role="alert" className="dw-error">{error}</p> : null}
    {storageWarning ? <p role="alert" className="dw-warning">本机恢复记录不可用：{storageWarning}</p> : null}
    {showRecords ? <section className="dw-records" aria-label="创建记录">
      <div className="dw-record-toolbar"><DocumentWorkspaceButton icon="refresh" type="button" disabled={busy} onClick={() => { setReload(value => value + 1); void refreshLists().catch(reason => setRecordsError(errorMessage(reason))); }}>刷新记录</DocumentWorkspaceButton></div>
      {recordsError ? <p role="alert" className="dw-error">记录读取失败：{recordsError}</p> : null}
      {modelsLoading ? <p role="status">正在读取创建记录…</p> : !localDrafts.length && !tasks.length && !recordsError ? <div className="dw-empty"><h3>还没有创建记录</h3><DocumentWorkspaceButton icon="upload" type="button" onClick={() => setShowRecords(false)}>上传文档，开始创建</DocumentWorkspaceButton></div> : null}
      {localDrafts.length ? <><h3>本机恢复记录</h3>{localDrafts.map(draft => <article className="dw-record" key={draft.id}>
        <div><strong>{draft.candidate?.title || draft.documents.map(doc => doc.fileName).join("、")}</strong><p>{importStatusLabels[draft.status]} · 到期 {new Date(draft.expiresAt).toLocaleString()}</p></div>
        <DocumentWorkspaceButton icon="play" type="button" disabled={busy} onClick={() => { setWorkspace(draft); setElapsed(Math.floor((draft.processingMs ?? 0) / 1000)); setSavedTask(null); setEditing(draft.editorJson !== undefined); setJson(draft.editorJson ?? ""); setTaskPlan(null); setShowRecords(false); setError(""); }}>继续</DocumentWorkspaceButton>
        <DocumentWorkspaceButton icon="trash" type="button" className="dw-danger" disabled={busy} onClick={() => void perform(async () => {
          if (!window.confirm("放弃这份本机记录并清理未保存原文？")) return;
          try { await flowImportsApi.discardWorkspace(draft); } catch { setStorageWarning("原文暂未清理，将在到期后重试。"); }
          await removeWorkspace(draft.id); if (workspace?.id === draft.id) { setWorkspace(null); setEditing(false); }
          setLocalDrafts(values => values.filter(value => value.id !== draft.id));
        })}>放弃</DocumentWorkspaceButton>
      </article>)}</> : null}
      {tasks.length ? <>{tasks.map(item => <article className="dw-record" key={item.id}>
        <div><strong>{item.documents.map(doc => doc.fileName).join("、")}</strong><p>{importStatusLabels[item.status]} · {new Date(item.updatedAt).toLocaleString()}</p></div>
        <DocumentWorkspaceButton icon="search" type="button" disabled={busy} onClick={() => void perform(async () => { setSavedTask(await flowImportsApi.get(item.id)); setWorkspace(null); setEditing(false); setTaskPlan(null); setShowRecords(false); })}>查看</DocumentWorkspaceButton>
      </article>)}</> : null}
    </section> : !task ? <>
      {modelError ? <p className="dw-error" role="alert">模型读取失败：{modelError}<DocumentWorkspaceButton icon="refresh" type="button" onClick={() => { setModelsLoading(true); setReload(value => value + 1); }}>重试</DocumentWorkspaceButton></p> : null}
      <DocumentImportSetup files={files} onFiles={setFiles} cards={cards} cardId={cardId} onCard={setCardId} disabled={busy} reason={startReason} loading={modelsLoading} onRefresh={() => { setModelsLoading(true); setReload(value => value + 1); }} />
      <footer className="dw-footer"><div className="dw-primary-actions"><DocumentWorkspaceButton icon="arrow" pending={busy} type="button" className="primary-action" aria-describedby={startReason ? "dw-start-reason" : undefined} disabled={busy || Boolean(startReason)} onClick={() => void perform(async (signal, epoch) => {
        if (files.length > 3 || files.some(file => !/\.(docx|pdf)$/i.test(file.name) || !file.size) || files.reduce((sum, file) => sum + file.size, 0) > 50 * 1024 * 1024) throw new Error("请选择 1–3 份非空 DOCX/PDF，总大小不超过 50 MiB");
        const draft = await flowImportsApi.upload(files, cardId, randomUuid(), signal);
        if (!current(signal, epoch)) return;
        await persist(draft); await pipeline(draft, signal, epoch);
      })}>{busy ? "正在上传…" : "开始生成草稿"}</DocumentWorkspaceButton></div></footer>
    </> : <>
      {!generating ? <div className="dw-status" role="status"><strong>{saving ? "正在保存草稿" : importStatusLabels[task.status] ?? task.status}</strong></div> : null}
      {expired ? <p className="dw-error" role="alert">本机工作区已过期。若之前保存响应中断，可用原内容重试保存以核对已有草稿；其余情况请重新上传。</p> : null}
      {task.failure ? <p className="dw-error" role="alert">{task.failure.errorMessage}</p> : null}
      {generating ? <DocumentGenerationProgress stage={technicalStep} running={busy} elapsed={elapsed} documents={task.documents} />
        : <DocumentWorkspaceEvidence key={task.id} task={task} resolveDocument={workspace ? id => flowImportsApi.workspaceDocument(workspace, id) : undefined} />}
      {editing ? <section className="dw-json"><h2>高级：编辑候选 JSON</h2><label htmlFor="dw-candidate">候选数据</label><textarea id="dw-candidate" disabled={busy} spellCheck={false} value={json} onChange={event => { setJson(event.target.value); if (workspace) setWorkspace({ ...workspace, editorJson: event.target.value, updatedAt: new Date().toISOString() }); }} /><p className="dw-muted">人工修改后仅校验，不自动让模型覆盖。</p><DocumentWorkspaceButton icon="check" type="button" disabled={busy || expired} onClick={() => void perform(async (signal, epoch) => {
        const candidate = JSON.parse(json) as NonNullable<FlowImport["candidate"]>;
        if (workspace) {
          const edited = { ...workspace, candidate, rawCandidate: undefined, editorJson: undefined, validation: { manualEdit: true }, status: "VALIDATING", version: workspace.version + 1 };
          const next = await flowImportsApi.stage(edited, "validate", signal);
          if (current(signal, epoch)) { await persist(next); setEditing(false); }
        } else { setSavedTask(await flowImportsApi.edit(task, candidate)); setEditing(false); }
      })}>校验候选数据</DocumentWorkspaceButton></section> : null}
      {task.flowId ? <StudentTaskPreview taskPlan={taskPlan} onLoad={() => void perform(async () => setTaskPlan(await flowImportsApi.studentTasks(task.id)))} /> : null}
      <footer className="dw-footer"><div className="dw-secondary-actions">
        <DocumentWorkspaceButton icon="history" type="button" disabled={busy} onClick={() => void backToSetup().catch(reason => setError(errorMessage(reason)))}>创建记录</DocumentWorkspaceButton>
        {busy && workspace && !saving ? <DocumentWorkspaceButton icon="stop" className="dw-stop" type="button" title="已发送至模型的请求仍可能计费" onClick={stop}>停止分析</DocumentWorkspaceButton> : null}
        {workspace ? <DocumentWorkspaceButton icon="trash" type="button" className="dw-danger" disabled={busy} onClick={() => void perform(async () => {
          if (!window.confirm("放弃当前记录并清理未保存原文？")) return;
          try { await flowImportsApi.discardWorkspace(workspace); } catch { setStorageWarning("原文暂未清理，将在到期后重试。"); }
          await removeWorkspace(workspace.id); setWorkspace(null); setEditing(false); await refreshLists();
        })}>放弃</DocumentWorkspaceButton> : null}
        {!task.flowId && ["PENDING_REVIEW", "VALIDATING_FAILED", "REJECTED"].includes(task.status) ? <DocumentWorkspaceButton icon="code" className="dw-quiet" type="button" disabled={busy || expired} onClick={() => {
          if (editing) { if (workspace) void persist({ ...workspace, editorJson: undefined }); setEditing(false); }
          else { setJson(workspace?.editorJson ?? JSON.stringify(task.rawCandidate ?? task.candidate, null, 2)); setEditing(true); }
        }}>{editing ? "取消 JSON 修改" : "高级：候选 JSON"}</DocumentWorkspaceButton> : null}
      </div><div className="dw-primary-actions">
        {!busy && workspace && nextStage(workspace.status) ? <DocumentWorkspaceButton icon="play" type="button" className="primary-action" disabled={busy || expired || editing || workspace.editorJson !== undefined || workspace.failure?.retryable === false} onClick={() => void perform((signal, epoch) => pipeline(workspace, signal, epoch))}>{workspace.failure?.errorCode === planReanalyzeCode ? "重新分析原文" : "继续生成"}</DocumentWorkspaceButton> : null}
        {!workspace && task.status.endsWith("_FAILED") && task.status !== "PUBLISHING_FAILED" && task.failure?.retryable !== false ? <DocumentWorkspaceButton icon="refresh" type="button" disabled={busy} onClick={() => void perform(async () => setSavedTask(await flowImportsApi.retry(task)))}>重试当前阶段</DocumentWorkspaceButton> : null}
        {workspace && task.status === "PENDING_REVIEW" && task.validation?.valid ? <DocumentWorkspaceButton icon="arrow" type="button" className="primary-action" disabled={busy || editing || workspace.editorJson !== undefined} onClick={() => void perform(async (signal, epoch) => {
          setSaving(true);
          try {
            const result = await flowImportsApi.saveWorkspace(workspace, signal);
            if (!current(signal, epoch)) return;
            try { await removeWorkspace(workspace.id); } catch { /* A local cleanup failure cannot undo a saved draft. */ }
            setWorkspace(null); setSavedTask(result.task); onCreated(result.flow);
          } catch (reason) {
            if (!current(signal, epoch)) return;
            if (reason instanceof ApiError && reason.fieldErrors.requirementPlan === planReanalyzeCode) {
              await persist({ ...workspace, status: "ANALYZING_FAILED", failure: {
                errorCode: planReanalyzeCode, errorMessage: reason.message,
                failedStage: "ANALYZING", retryable: true,
              } });
              return;
            }
            throw new Error(`${errorMessage(reason)}。若响应中断，保存结果可能已生效；请用当前原内容重试保存或查看创建记录，不要重复上传。`);
          }
        })}>{saving ? "正在保存…" : "保存草稿并进入设计器"}</DocumentWorkspaceButton> : !workspace && (task.status === "PENDING_REVIEW" || task.flowId) ? <DocumentWorkspaceButton icon="arrow" type="button" className="primary-action" disabled={busy} onClick={() => void perform(async (signal, epoch) => { setSaving(true); const flow = await flowImportsApi.attach(task); if (current(signal, epoch)) onCreated(flow); })}>{busy ? "打开中…" : "打开现有设计器"}</DocumentWorkspaceButton> : null}
      </div></footer>
    </>}
  </section>;
}

function StudentTaskPreview({ taskPlan, onLoad }: { taskPlan: StudentTaskPlan | null; onLoad: () => void }) {
  if (!taskPlan) return <section className="student-task-preview"><h3>学生任务预览</h3><p>按当前名单计算每名学生实际需要完成的任务。</p><DocumentWorkspaceButton icon="flow" type="button" onClick={onLoad}>计算学生任务</DocumentWorkspaceButton></section>;
  return <section className="student-task-preview"><h3>学生任务预览</h3><p>共 {taskPlan.studentCount} 名学生，{taskPlan.taskCount} 项任务。</p>
    {taskPlan.students.slice(0, 20).map((student) => <article key={student.studentId}><strong>{student.name}（{student.studentNo}）</strong><ul>{student.tasks.map((item) => <li key={item.id}>□ {item.title}{item.deadline ? ` · 截止 ${item.deadline}` : ""}{item.reviewRequired ? " · 需审核" : ""}</li>)}</ul></article>)}
    {taskPlan.studentCount > 20 ? <small>仅显示前 20 名，发布前可导出完整计划。</small> : null}</section>;
}
