import { useEffect, useRef, useState } from "react";
import { randomUuid } from "../../utils/randomUuid";
import type { ServerFlow } from "./api";
import { authApi } from "../auth/authApi";
import { modelCardsApi, type ModelCard } from "../admin/modelCardsApi";
import { flowImportsApi, importStatusLabels, processingImportStates, type FlowImport, type ImportWorkspace, type StudentTaskPlan, type WorkspaceStage } from "./flowImportsApi";
import { listWorkspaces, removeWorkspace, storeWorkspace } from "./importWorkspaceStore";
import { ImportEvidence } from "./ImportEvidence";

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
  const dialog = useRef<HTMLDialogElement>(null);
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
  const controller = useRef<AbortController | null>(null);
  const operation = useRef(0);
  const mounted = useRef(true);
  const task = workspace ?? savedTask;

  useEffect(() => {
    if (!workspace || workspace.editorJson === undefined) return;
    const timer = setTimeout(() => { void storeWorkspace(workspace).catch((reason) => {
      if (mounted.current) setStorageWarning(errorMessage(reason));
    }); }, 400);
    return () => clearTimeout(timer);
  }, [workspace]);

  useEffect(() => {
    mounted.current = true;
    dialog.current?.showModal();
    return () => { mounted.current = false; operation.current += 1; controller.current?.abort(); };
  }, []);
  useEffect(() => {
    let cancelled = false;
    Promise.all([authApi.me("teacher"), modelCardsApi.list(), flowImportsApi.list()]).then(async ([identity, models, imports]) => {
      if (cancelled) return;
      setOwnerId(identity.id); setCards(models.cards); setTasks(imports);
      try { const drafts = await listWorkspaces(identity.id); if (!cancelled) setLocalDrafts(drafts); }
      catch (reason) { if (!cancelled) setStorageWarning(errorMessage(reason)); }
    }).catch((reason: unknown) => { if (!cancelled) setError(errorMessage(reason)); });
    return () => { cancelled = true; };
  }, []);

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
    finally { if (mounted.current && epoch === operation.current) { setBusy(false); setSaving(false); controller.current = null; } }
  };
  const current = (signal: AbortSignal, epoch: number) => mounted.current && !signal.aborted && epoch === operation.current;
  const pipeline = async (initial: ImportWorkspace, signal: AbortSignal, epoch: number) => {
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
    operation.current += 1; controller.current?.abort(); controller.current = null; setBusy(false);
  };
  const close = () => {
    if (saving) return;
    if (workspace) void storeWorkspace(workspace).catch(() => {});
    stop(); onClose();
  };
  const refreshLists = async () => {
    const imports = await flowImportsApi.list();
    if (mounted.current) setTasks(imports);
    if (ownerId !== null) {
      try { const drafts = await listWorkspaces(ownerId); if (mounted.current) setLocalDrafts(drafts); }
      catch (reason) { if (mounted.current) setStorageWarning(errorMessage(reason)); }
    }
  };
  const stageIndex = task ? task.status.startsWith("PARSING") || task.status === "UPLOADED" ? 0
    : task.status.startsWith("ANALYZING") ? 1 : task.status.startsWith("GENERATING") || task.status.startsWith("VALIDATING") ? 2 : 3 : -1;
  const expired = workspace ? Date.parse(workspace.expiresAt) <= Date.now() : false;
  return <dialog ref={dialog} className="document-import-dialog" onCancel={(event) => { event.preventDefault(); close(); }}>
    <header><div><h2>从文档创建流程</h2><p>上传原文，分析和编辑候选，暂存后创建 OA 草稿。</p></div><button type="button" aria-label="关闭文档导入" disabled={saving} onClick={close}>×</button></header>
    <ol className="document-import-stages">{["文档解析", "AI 业务分析", "流程组装与校验", "暂存、微调与发布"].map((label, i) => <li key={label} className={stageIndex === i ? "is-current" : ""}>{i + 1}. {label}</li>)}</ol>
    {error ? <p role="alert" className="dialog-error">{error}</p> : null}
    {storageWarning ? <p role="alert" className="document-import-warnings">{storageWarning}</p> : null}
    {!task ? <div className="document-import-setup">
      <label>上传文档<input type="file" multiple disabled={busy} accept=".docx,.pdf" onChange={(event) => setFiles(Array.from(event.target.files ?? []))} /></label>
      <p>支持 1–3 份 DOCX 或有文本层的 PDF，总大小不超过 50 MB。扫描件请先 OCR。</p>
      <label>生成模型<select disabled={busy} value={cardId} onChange={(event) => setCardId(event.target.value)}><option value="">选择你的模型卡</option>{cards.map((card) => <option key={card.id} value={card.id} disabled={!card.hasApiKey || !card.model}>{card.name} · {card.model || "未配置"}</option>)}</select></label>
      <p>文档内容会提交给所选模型处理。<a href="/admin/models" target="_blank" rel="noreferrer">管理模型卡 ↗</a></p>
      <button type="button" className="primary-action" disabled={busy || !files.length || !cardId || ownerId === null || localDrafts.length >= 5} onClick={() => void perform(async (signal, epoch) => {
        if (files.length > 3 || files.reduce((sum, file) => sum + file.size, 0) > 50 * 1024 * 1024) throw new Error("请选择 1–3 份文件，总大小不超过 50 MB");
        const draft = await flowImportsApi.upload(files, cardId, randomUuid(), signal);
        if (!current(signal, epoch)) return;
        await persist(draft);
        await pipeline(draft, signal, epoch);
      })}>{busy ? "上传中…" : "上传并开始分析"}</button>
      <p>未暂存内容在此浏览器保留最多 48 小时；关闭页面会停止后续分析，恢复后可继续。</p>
      <h3>本机未暂存草稿</h3>{localDrafts.length ? localDrafts.map((draft) => <div className="document-import-history-row" key={draft.id}>
        <button className="document-import-history" type="button" disabled={busy} onClick={() => { setWorkspace(draft); setEditing(draft.editorJson !== undefined); setJson(draft.editorJson ?? ""); setTaskPlan(null); }}><span>{draft.documents.map((doc) => doc.fileName).join("、")}</span><small>{importStatusLabels[draft.status]} · 到期 {new Date(draft.expiresAt).toLocaleString()}</small></button>
        <button className="document-import-delete" type="button" disabled={busy} onClick={() => void perform(async () => {
          if (!window.confirm("放弃这份本机草稿并清理未保存的原文？")) return;
          try { await flowImportsApi.discardWorkspace(draft); }
          catch { setStorageWarning("原文暂未清理，系统将在到期后重试清理。"); }
          await removeWorkspace(draft.id); setLocalDrafts((values) => values.filter((value) => value.id !== draft.id));
        })}>放弃</button></div>) : <p>暂无本机草稿。</p>}
      <h3>已暂存的导入记录</h3>{tasks.length ? tasks.map((item) => <div className="document-import-history-row" key={item.id}>
        <button className="document-import-history" type="button" disabled={busy} onClick={() => void perform(async () => { setSavedTask(await flowImportsApi.get(item.id)); setEditing(false); setTaskPlan(null); })}><span>{item.documents.map((doc) => doc.fileName).join("、")}</span><small>{importStatusLabels[item.status]}</small></button>
        <button type="button" className="document-import-delete" disabled={busy || Boolean(item.flowId) || processingImportStates.has(item.status)} title={item.flowId ? "请先删除关联的 OA 流程，保留原文与审核依据" : undefined} onClick={() => void perform(async () => { if (!window.confirm("删除这条导入记录？未被其他记录引用的原文会进入清理队列。")) return; await flowImportsApi.delete(item.id); setTasks((values) => values.filter((value) => value.id !== item.id)); })}>删除</button>
      </div>) : <p>暂无导入记录。</p>}
    </div> : <>
      <div className="document-import-status" role="status"><strong>{importStatusLabels[task.status] ?? task.status}</strong><span>{workspace ? "本机草稿 · 尚未暂存" : "已暂存"} · 候选版本 {task.version}</span>
        {workspace ? <small>有效期至 {new Date(workspace.expiresAt).toLocaleString()}；暂存后保留原文。</small> : processingSaved ? <small>已有任务在后台处理。</small> : null}
      </div>
      {expired ? <p role="alert" className="dialog-error">本机草稿已过期，请返回并重新上传。已暂存的流程可从记录列表打开。</p> : null}
      {task.failure ? <p role="alert" className="dialog-error">{task.failure.errorMessage}</p> : null}
      <ImportEvidence task={task} resolveDocument={workspace ? (id) => flowImportsApi.workspaceDocument(workspace, id) : undefined} />
      {editing ? <label className="document-import-json">编辑候选 JSON<textarea disabled={busy} spellCheck={false} value={json} onChange={(event) => {
        setJson(event.target.value);
        if (workspace) setWorkspace({ ...workspace, editorJson: event.target.value, updatedAt: new Date().toISOString() });
      }} /><button type="button" disabled={busy || expired} onClick={() => void perform(async (signal, epoch) => {
        const candidate = JSON.parse(json) as NonNullable<FlowImport["candidate"]>;
        if (workspace) {
          const edited = { ...workspace, candidate, rawCandidate: undefined, editorJson: undefined, validation: { manualEdit: true }, status: "VALIDATING", version: workspace.version + 1 };
          const next = await flowImportsApi.stage(edited, "validate", signal);
          if (current(signal, epoch)) { await persist(next); setEditing(false); }
        } else { setSavedTask(await flowImportsApi.edit(task, candidate)); setEditing(false); }
      })}>{workspace ? "校验 JSON" : "保存并重新校验"}</button></label> : null}
      {task.flowId ? <StudentTaskPreview taskPlan={taskPlan} onLoad={() => void perform(async () => setTaskPlan(await flowImportsApi.studentTasks(task.id)))} /> : null}
      <footer>
        <button type="button" disabled={busy} onClick={() => { setWorkspace(null); setSavedTask(null); setEditing(false); void refreshLists().catch((reason) => setError(errorMessage(reason))); }}>返回列表</button>
        {busy && workspace && !saving ? <button type="button" onClick={stop}>停止分析</button> : null}
        {workspace ? <>
          <button type="button" className="document-import-delete" disabled={busy} onClick={() => void perform(async () => {
            if (!window.confirm("放弃这份本机草稿并清理未保存的原文？")) return;
            try { await flowImportsApi.discardWorkspace(workspace); }
            catch { setStorageWarning("原文暂未清理，系统将在到期后重试清理。"); }
            await removeWorkspace(workspace.id); setWorkspace(null); setEditing(false); await refreshLists();
          })}>放弃草稿</button>
          {nextStage(workspace.status) ? <button type="button" disabled={busy || expired || editing || workspace.editorJson !== undefined} onClick={() => void perform((signal, epoch) => pipeline(workspace, signal, epoch))}>继续分析</button> : null}
        </> : task.status.endsWith("_FAILED") && task.status !== "PUBLISHING_FAILED" ? <button type="button" disabled={busy} onClick={() => void perform(async () => setSavedTask(await flowImportsApi.retry(task)))}>重试当前阶段</button> : null}
        {!task.flowId && ["PENDING_REVIEW", "VALIDATING_FAILED", "REJECTED"].includes(task.status) ? <button type="button" disabled={busy || expired} onClick={() => {
          if (editing) {
            if (workspace) void persist({ ...workspace, editorJson: undefined });
            setEditing(false);
          } else { setJson(workspace?.editorJson ?? JSON.stringify(task.rawCandidate ?? task.candidate, null, 2)); setEditing(true); }
        }}>{editing ? "取消 JSON 修改" : "编辑候选 JSON"}</button> : null}
        {workspace && task.status === "PENDING_REVIEW" && task.validation?.valid ? <button type="button" className="primary-action" disabled={busy || expired || editing || workspace.editorJson !== undefined} onClick={() => void perform(async (signal, epoch) => {
          setSaving(true);
          const result = await flowImportsApi.saveWorkspace(workspace, signal);
          if (!current(signal, epoch)) return;
          try { await removeWorkspace(workspace.id); } catch { /* Local cleanup cannot undo the committed save. */ }
          setWorkspace(null); setSavedTask(result.task); onCreated(result.flow);
        })}>{saving ? "暂存中…" : "暂存并进入设计器"}</button> : !workspace && (task.status === "PENDING_REVIEW" || task.flowId) ? <button type="button" className="primary-action" disabled={busy} onClick={() => void perform(async (signal, epoch) => {
          setSaving(true);
          const flow = await flowImportsApi.attach(task);
          if (current(signal, epoch)) onCreated(flow);
        })}>{busy ? "打开中…" : "进入设计器微调与审核"}</button> : null}
      </footer>
    </>}
  </dialog>;
}

function StudentTaskPreview({ taskPlan, onLoad }: { taskPlan: StudentTaskPlan | null; onLoad: () => void }) {
  if (!taskPlan) return <section className="student-task-preview"><h3>学生任务预览</h3><p>按当前名单计算每名学生实际需要完成的任务。</p><button type="button" onClick={onLoad}>计算学生任务</button></section>;
  return <section className="student-task-preview"><h3>学生任务预览</h3><p>共 {taskPlan.studentCount} 名学生，{taskPlan.taskCount} 项任务。</p>
    {taskPlan.students.slice(0, 20).map((student) => <article key={student.studentId}><strong>{student.name}（{student.studentNo}）</strong><ul>{student.tasks.map((item) => <li key={item.id}>□ {item.title}{item.deadline ? ` · 截止 ${item.deadline}` : ""}{item.reviewRequired ? " · 需审核" : ""}</li>)}</ul></article>)}
    {taskPlan.studentCount > 20 ? <small>仅显示前 20 名，发布前可导出完整计划。</small> : null}</section>;
}
