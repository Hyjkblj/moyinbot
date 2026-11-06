import { useEffect, useRef, useState } from "react";
import type { ServerFlow } from "./api";
import { modelCardsApi, type ModelCard } from "../admin/modelCardsApi";
import { flowImportsApi, importStatusLabels, processingImportStates, type FlowImport, type StudentTaskPlan } from "./flowImportsApi";
import { ImportEvidence } from "./ImportEvidence";

function errorMessage(reason: unknown) {
  return reason instanceof Error ? reason.message : "操作失败，请重试";
}

export default function DocumentFlowImport({ onClose, onCreated }: { onClose: () => void; onCreated: (flow: ServerFlow) => void }) {
  const dialog = useRef<HTMLDialogElement>(null);
  const [cards, setCards] = useState<ModelCard[]>([]);
  const [cardId, setCardId] = useState("");
  const [files, setFiles] = useState<File[]>([]);
  const [tasks, setTasks] = useState<FlowImport[]>([]);
  const [task, setTask] = useState<FlowImport | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [json, setJson] = useState("");
  const [editing, setEditing] = useState(false);
  const [taskPlan, setTaskPlan] = useState<StudentTaskPlan | null>(null);
  const uploadKey = useRef(crypto.randomUUID());
  useEffect(() => { dialog.current?.showModal(); }, []);
  useEffect(() => {
    let cancelled = false;
    Promise.all([modelCardsApi.list(), flowImportsApi.list()]).then(([models, imports]) => {
      if (cancelled) return;
      setCards(models.cards);
      setTasks(imports);
    }).catch((reason: unknown) => { if (!cancelled) setError(errorMessage(reason)); });
    return () => { cancelled = true; };
  }, []);
  const taskId = task?.id;
  const processing = Boolean(task && processingImportStates.has(task.status));
  useEffect(() => {
    if (!taskId || !processing) return;
    let cancelled = false;
    let timer: ReturnType<typeof setTimeout>;
    const poll = async () => {
      try {
        const next = await flowImportsApi.get(taskId);
        if (!cancelled) {
          setTask(next);
          if (processingImportStates.has(next.status)) timer = setTimeout(poll, 2000);
        }
      } catch (reason) { if (!cancelled) { setError(errorMessage(reason)); timer = setTimeout(poll, 5000); } }
    };
    timer = setTimeout(poll, 1000);
    return () => { cancelled = true; clearTimeout(timer); };
  }, [taskId, processing]);
  const perform = async (action: () => Promise<void>) => {
    setBusy(true); setError("");
    try { await action(); } catch (reason) { setError(errorMessage(reason)); } finally { setBusy(false); }
  };
  const stages = ["PARSING", "ANALYZING", "GENERATING", "PENDING_REVIEW"];
  const moduleLabels = ["文档解析", "AI 业务分析", "流程组装与校验", "人工微调与发布"];
  const currentIndex = task ? task.status.startsWith("PARSING") || task.status === "UPLOADED" ? 0
    : task.status.startsWith("ANALYZING") ? 1 : task.status.startsWith("GENERATING") || task.status.startsWith("VALIDATING") ? 2 : 3 : -1;
  return <dialog ref={dialog} className="document-import-dialog" onCancel={(event) => { if (busy) event.preventDefault(); else onClose(); }}>
    <header><div><h2>从文档创建流程</h2><p>上传要求文档，生成草稿，人工确认后发布。</p></div><button type="button" aria-label="关闭文档导入" disabled={busy} onClick={onClose}>×</button></header>
    <ol className="document-import-stages">{stages.map((stage, i) => <li key={stage} className={currentIndex === i ? "is-current" : ""}>{i + 1}. {moduleLabels[i]}</li>)}</ol>
    {error ? <p role="alert" className="dialog-error">{error}</p> : null}
    {!task ? <div className="document-import-setup">
      <label>上传文档<input type="file" multiple accept=".docx,.pdf" onChange={(event) => { setFiles(Array.from(event.target.files ?? [])); uploadKey.current = crypto.randomUUID(); }} /></label>
      <p>支持 1–3 份 DOCX 或有文本层的 PDF，总大小不超过 50 MB。扫描件请先 OCR。</p>
      <label>生成模型<select value={cardId} onChange={(event) => { setCardId(event.target.value); uploadKey.current = crypto.randomUUID(); }}><option value="">选择你的模型卡</option>{cards.map((card) => <option key={card.id} value={card.id} disabled={!card.hasApiKey || !card.model}>{card.name} · {card.model || "未配置"}</option>)}</select></label>
      <p>文档内容会提交给所选模型处理。<a href="/admin/models" target="_blank" rel="noreferrer">管理模型卡 ↗</a></p>
      <button type="button" className="primary-action" disabled={busy || !files.length || !cardId} onClick={() => void perform(async () => {
        if (files.length > 3 || files.reduce((sum, file) => sum + file.size, 0) > 50 * 1024 * 1024) throw new Error("请选择 1–3 份文件，总大小不超过 50 MB");
        setTask(await flowImportsApi.upload(files, cardId, uploadKey.current));
      })}>{busy ? "上传中…" : "上传并开始分析"}</button>
      <h3>继续已有任务</h3>{tasks.length ? tasks.map((item) => <div className="document-import-history-row" key={item.id}><button className="document-import-history" type="button" disabled={busy} onClick={() => void perform(async () => { setTask(await flowImportsApi.get(item.id)); setEditing(false); })}><span>{item.documents.map((doc) => doc.fileName).join("、")}</span><small>{importStatusLabels[item.status]}</small></button><button type="button" className="document-import-delete" disabled={busy || processingImportStates.has(item.status)} onClick={() => void perform(async () => { if (!window.confirm("删除这条任务记录？原文也会进入清理队列。")) return; await flowImportsApi.delete(item.id); setTasks((current) => current.filter((candidate) => candidate.id !== item.id)); })}>删除</button></div>) : <p>暂无导入记录。</p>}
    </div> : <>
      <div className="document-import-status" role="status"><strong>{importStatusLabels[task.status] ?? task.status}</strong><span>候选版本 {task.version}</span>{processing ? <small>可以关闭窗口，后台会继续处理。</small> : null}</div>
      {task.failure ? <p role="alert" className="dialog-error">{task.failure.errorMessage}</p> : null}
      <ImportEvidence task={task} />
      {editing ? <label className="document-import-json">编辑候选 JSON<textarea spellCheck={false} value={json} onChange={(event) => setJson(event.target.value)} /><button type="button" disabled={busy} onClick={() => void perform(async () => { const next = await flowImportsApi.edit(task, JSON.parse(json)); setTask(next); setEditing(false); })}>保存并重新校验</button></label> : null}
      {task.flowId ? <StudentTaskPreview taskPlan={taskPlan} onLoad={() => void perform(async () => setTaskPlan(await flowImportsApi.studentTasks(task.id)))} /> : null}
      <footer>
        <button type="button" disabled={busy} onClick={() => { setTask(null); setEditing(false); void flowImportsApi.list().then(setTasks).catch(() => {}); }}>返回任务列表</button>
        {!task.flowId && ["PENDING_REVIEW", "VALIDATING_FAILED", "REJECTED"].includes(task.status) ? <button type="button" disabled={busy} onClick={() => { setJson(JSON.stringify(task.rawCandidate ?? task.candidate, null, 2)); setEditing((value) => !value); }}>编辑候选 JSON</button> : null}
        {task.status.endsWith("_FAILED") && task.status !== "PUBLISHING_FAILED" ? <button type="button" disabled={busy} onClick={() => void perform(async () => { setTask(await flowImportsApi.retry(task)); })}>重试当前阶段</button> : null}
        {task.status === "PENDING_REVIEW" || task.flowId ? <button type="button" className="primary-action" disabled={busy} onClick={() => void perform(async () => { onCreated(await flowImportsApi.attach(task)); })}>{busy ? "打开中…" : "进入设计器微调与审核"}</button> : null}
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
