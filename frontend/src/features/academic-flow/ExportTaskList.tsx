import type { ExportJob } from "./runtimeTypes";
import { AssistantIcon } from "./AssistantIcon";

const labels = { pending: "排队中", running: "正在打包", completed: "已完成", failed: "失败", expired: "已过期" };

export function ExportTaskList({ jobs, error, downloading, submitting, onRefresh, onDownload, onStart, onSeen, onAsk }: {
  jobs: ExportJob[];
  error: string;
  downloading: string | null;
  submitting: string[];
  onRefresh: () => void;
  onDownload: (job: ExportJob) => void;
  onStart: (versionId: string) => void;
  onSeen: (id: string) => void;
  onAsk?: (job: ExportJob) => void;
}) {
  return <>
    <h3><AssistantIcon name="export" size={17} />我的导出任务</h3>
    {error && <p role="alert" className="export-task-error">{error} <button type="button" onClick={onRefresh}>刷新</button></p>}
    {!jobs.length && <p className="export-task-help">暂无导出任务</p>}
    <div className="export-task-list">{jobs.map((job) => <article key={job.id}>
      <div className="export-task-heading"><strong>{job.flowName}</strong><span className={`export-task-state is-${job.status}`}>{labels[job.status]}</span></div>
      <small>{new Date(job.createdAt).toLocaleString("zh-CN")}</small>
      {job.status === "completed" && job.expiresAt && <small>有效至 {new Date(job.expiresAt).toLocaleString("zh-CN")}</small>}
      {job.error && <p className="export-task-error">{job.error}</p>}
      <div className="export-task-actions">
        {job.status === "completed" && <button type="button" className="assistant-primary" disabled={!!downloading} onClick={() => onDownload(job)}><AssistantIcon name="export" size={15} />{downloading === job.id ? "正在下载…" : "下载 ZIP"}</button>}
        {["failed", "expired", "completed"].includes(job.status) && <button type="button" disabled={submitting.includes(job.versionId) || jobs.some((item) => item.versionId === job.versionId && ["pending", "running"].includes(item.status))} onClick={() => onStart(job.versionId)}>{job.status === "failed" ? "重试" : "重新打包"}</button>}
        {!job.seen && ["completed", "failed"].includes(job.status) && <button type="button" onClick={() => onSeen(job.id)}>标为已读</button>}
        {onAsk && <button type="button" onClick={() => onAsk(job)}>问助手</button>}
      </div>
    </article>)}</div>
  </>;
}
