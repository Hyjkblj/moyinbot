import { useEffect, useRef, useState } from "react";
import { TaskApiError, taskApi } from "./taskApi";
import type { LegacyMemoryPage, LegacyMemorySource, MemoryEvent, MemoryPage, MemorySource } from "./taskApi";
import { errorMessage } from "./useTaskAction";

const eventLabels = {
  "task.published": "发布任务",
  "task.received": "收到任务",
  "task.entered": "打开任务",
  "task.submitted": "提交任务",
  "task.completed": "完成任务",
  "task.submission_received": "收到办理结果",
  "task.access_revoked": "任务访问已撤销",
  "drive.file_registered": "文件存入云盘",
  "flow.entered": "打开流程",
  "flow.completed": "完成流程",
  "flow.node_submitted": "提交节点",
  "flow.node_approved": "节点通过",
  "attachment.registered": "提交附件",
} as Record<string, string>;

const roles = { publisher: "发布者", receiver: "接收者", drive: "个人云盘" };

function formatTime(value: string) {
  return new Date(value).toLocaleString("zh-CN", { dateStyle: "medium", timeStyle: "short" });
}

export function MemoryTimeline() {
  const [page, setPage] = useState<MemoryPage | null>(null);
  const [session, setSession] = useState<string>();
  const [sourceId, setSourceId] = useState<string>();
  const [legacy, setLegacy] = useState(false);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const request = useRef<AbortController | null>(null);

  async function load(cursor?: string, refresh = false) {
    request.current?.abort();
    const controller = new AbortController();
    request.current = controller;
    if (!refresh) setLoading(true);
    setError("");
    try {
      const result = await taskApi.memory(session, cursor, controller.signal);
      if (!controller.signal.aborted) {
        setPage(previous => cursor && previous ? { ...result, items: [...previous.items, ...result.items] } : result);
      }
    } catch (failure) {
      if (controller.signal.aborted) return;
      setSourceId(undefined);
      setPage(null);
      if (cursor && failure instanceof TaskApiError && failure.code === "AUTHORIZATION_CHANGED") {
        await load();
      } else {
        setError(errorMessage(failure));
      }
    } finally {
      if (!controller.signal.aborted) setLoading(false);
    }
  }

  useEffect(() => {
    setPage(null);
    setSourceId(undefined);
    void load();
    return () => request.current?.abort();
  }, [session]);

  useEffect(() => {
    if (legacy) return;
    function refresh() {
      if (document.visibilityState === "visible") {
        setSourceId(undefined);
        void load(undefined, true);
      }
    }
    window.addEventListener("focus", refresh);
    const timer = page?.status === "syncing" && !sourceId && !loading
      ? window.setTimeout(refresh, 2500) : undefined;
    return () => {
      window.removeEventListener("focus", refresh);
      window.clearTimeout(timer);
    };
  }, [page, sourceId, loading, session, legacy]);

  return <main className="task-board">
    <div className="task-heading">
      <h1>我的记忆</h1>
      {page?.legacyAvailable && <button type="button" aria-pressed={legacy} onClick={() => {
        setLegacy(value => !value);
        setSourceId(undefined);
      }}>{legacy ? "返回任务活动" : "历史流程记忆"}</button>}
    </div>
    {legacy && page?.legacyAvailable ? <LegacyMemory /> : <section className="task-panel" aria-label="本人活动时间线">
      <div className="task-heading">
        <h2>{session ? "同一来源的活动" : "活动时间线"}</h2>
        <div className="task-actions">
          {session && <button type="button" onClick={() => setSession(undefined)}>全部活动</button>}
          <button type="button" disabled={loading} onClick={() => { setSourceId(undefined); void load(); }}>刷新记忆</button>
        </div>
      </div>
      {page?.status === "syncing" && <p className="task-muted" role="status">活动正在同步…</p>}
      {page?.status === "paused" && <p className="task-muted" role="status">部分活动等待同步恢复</p>}
      {page?.status === "ready" && page.coverage === "partial" && <p className="task-muted">部分活动暂不可用</p>}
      {error && <p className="task-error" role="alert">{error}</p>}
      {loading && <p className="task-muted" role="status">正在读取记忆…</p>}
      {page && !page.items.length && !page.nextCursor && page.coverage === "complete" && <p className="task-muted">还没有活动记录</p>}
      <ol className="task-memory-events">
        {page?.items.map(event => <li key={event.eventId}>
          <div className="task-memory-row">
            <div>
              <strong>{eventLabels[event.eventType] ?? event.eventType}</strong>
              <small>{roles[event.relation]} · <time dateTime={event.occurredAt}>{formatTime(event.occurredAt)}</time></small>
              {event.title && <p>{event.title}</p>}
              {!event.sourceAvailable && event.eventType !== "task.access_revoked" && <p className="task-muted">来源已不可访问</p>}
            </div>
            <div className="task-actions">
              {event.sourceAvailable && <button type="button" aria-expanded={sourceId === event.eventId}
                onClick={() => setSourceId(previous => previous === event.eventId ? undefined : event.eventId)}>
                {sourceId === event.eventId ? "收起来源" : "查看来源"}
              </button>}
              {!session && <button type="button" onClick={() => setSession(event.sessionRef)}>同一来源</button>}
            </div>
          </div>
          {sourceId === event.eventId && event.sourceAvailable && <SourceDetail event={event} />}
        </li>)}
      </ol>
      {page?.nextCursor && <button type="button" disabled={loading} onClick={() => void load(page.nextCursor ?? undefined)}>加载更多</button>}
    </section>}
  </main>;
}

function SourceDetail({ event }: { event: MemoryEvent }) {
  const [source, setSource] = useState<MemorySource | null>(null);
  const [error, setError] = useState("");
  useEffect(() => {
    const request = new AbortController();
    void taskApi.memorySource(event.eventId, request.signal).then(result => {
      if (!request.signal.aborted) setSource(result);
    }).catch(failure => {
      if (!request.signal.aborted) setError(errorMessage(failure));
    });
    return () => request.abort();
  }, [event.eventId]);

  return <div className="task-memory-source">
    {error ? <p className="task-error" role="alert">{error}</p> : !source ? <p role="status">正在核验来源…</p> :
      source.kind === "drive" ? <a href={taskApi.contentUrl(source.file.fileId, "drive")}>下载 {source.file.originalName}</a> : <>
        <p className="task-description">{source.description}</p>
        {source.submission && <p className="task-description">
          {source.submission.response ?? (source.submission.confirmed ? "已确认完成" : "")}
        </p>}
        {source.attachments?.map(file => <p key={file.fileId}>
          <a href={taskApi.contentUrl(file.fileId, "task")}>{file.originalName}</a>
        </p>)}
        <a href={"/tasks?" + new URLSearchParams({ taskId: source.taskId })}>打开任务</a>
      </>}
  </div>;
}

function LegacyMemory() {
  const [page, setPage] = useState<LegacyMemoryPage | null>(null);
  const [selected, setSelected] = useState<string>();
  const [busy, setBusy] = useState(true);
  const [error, setError] = useState("");
  const request = useRef<AbortController | null>(null);

  async function load(before?: string) {
    request.current?.abort();
    const controller = new AbortController();
    request.current = controller;
    setBusy(true);
    setError("");
    try {
      const result = await taskApi.legacyMemory(before, controller.signal);
      if (!controller.signal.aborted) {
        setPage(previous => before && previous ? { ...result, items: [...previous.items, ...result.items] } : result);
      }
    } catch (failure) {
      if (!controller.signal.aborted) {
        setPage(null);
        setSelected(undefined);
        setError(errorMessage(failure));
      }
    } finally {
      if (!controller.signal.aborted) setBusy(false);
    }
  }

  useEffect(() => {
    void load();
    return () => request.current?.abort();
  }, []);

  return <section className="task-panel" aria-label="历史流程记忆">
    <div className="task-heading">
      <h2>历史流程记忆</h2>
      <button type="button" disabled={busy} onClick={() => { setSelected(undefined); void load(); }}>刷新历史</button>
    </div>
    {error && <p className="task-error" role="alert">{error}</p>}
    {busy && <p role="status">正在读取历史流程…</p>}
    {page && !page.items.length && <p className="task-muted">没有可访问的历史流程</p>}
    <ul className="task-memory-events">
      {page?.items.map(item => <li key={item.instanceId}>
        <div className="task-memory-row">
          <div><strong>{item.title}</strong><small>{formatTime(item.lastActiveAt)}</small></div>
          {item.hasHistory && <button type="button" aria-expanded={selected === item.instanceId}
            onClick={() => setSelected(previous => previous === item.instanceId ? undefined : item.instanceId)}>
            {selected === item.instanceId ? "收起记录" : "查看记录"}
          </button>}
        </div>
        {selected === item.instanceId && <LegacySource instanceId={item.instanceId} />}
      </li>)}
    </ul>
    {page?.nextBefore && <button type="button" disabled={busy} onClick={() => void load(page.nextBefore ?? undefined)}>加载更多</button>}
  </section>;
}

function LegacySource({ instanceId }: { instanceId: string }) {
  const [source, setSource] = useState<LegacyMemorySource | null>(null);
  const [error, setError] = useState("");
  useEffect(() => {
    const request = new AbortController();
    void taskApi.legacyMemorySource(instanceId, request.signal).then(result => {
      if (!request.signal.aborted) setSource(result);
    }).catch(failure => {
      if (!request.signal.aborted) setError(errorMessage(failure));
    });
    return () => request.abort();
  }, [instanceId]);

  if (error) return <p className="task-error" role="alert">{error}</p>;
  if (!source) return <p role="status">正在核验历史来源…</p>;
  return <div className="task-memory-source">
    {source.coverage === "partial" && <p className="task-muted">当前展示可核验的部分历史记录</p>}
    {source.events.length > 0 && <ul>
      {source.events.map(event => <li key={event.eventRef}>
        {eventLabels[event.eventType] ?? event.eventType} · {formatTime(event.occurredAt)}
      </li>)}
    </ul>}
    {source.memories.length > 0 && <ul>
      {source.memories.map(memory => <li key={memory.memoryRef}>
        {typeof memory.content === "string" ? memory.content : JSON.stringify(memory.content)}
      </li>)}
    </ul>}
    <a href={"/student/flows/" + encodeURIComponent(source.flowId)}>打开原流程</a>
  </div>;
}
