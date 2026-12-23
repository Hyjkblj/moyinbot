import { useEffect, useRef, useState } from "react";
import type { FormEvent, ReactNode } from "react";
import { randomUuid } from "../../utils/randomUuid";
import { taskApi, TaskApiError, waitForFileOperation } from "./taskApi";
import type { DriveFile, DrivePage, FileOperation, TaskFile } from "./taskApi";

function message(error: unknown) {
  return error instanceof Error ? error.message : "文件请求失败，请稍后重试";
}

function size(bytes: number) {
  if (bytes >= 1024 ** 3) return (bytes / 1024 ** 3).toLocaleString("zh-CN", { maximumFractionDigits: 2 }) + " GiB";
  if (bytes >= 1024 ** 2) return (bytes / 1024 ** 2).toLocaleString("zh-CN", { maximumFractionDigits: 1 }) + " MiB";
  if (bytes >= 1024) return (bytes / 1024).toLocaleString("zh-CN", { maximumFractionDigits: 1 }) + " KiB";
  return bytes + " B";
}

function useDrivePage() {
  const [query, setQuery] = useState("");
  const [page, setPage] = useState<DrivePage | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const sequence = useRef(0);

  async function load(search = query, cursor?: string) {
    const current = ++sequence.current;
    setLoading(true);
    setError("");
    try {
      const next = await taskApi.drive(search, cursor);
      if (current === sequence.current) setPage(previous => ({
        ...next, items: cursor && previous ? [...previous.items, ...next.items] : next.items,
      }));
    } catch (failure) {
      if (current === sequence.current) setError(message(failure));
    } finally {
      if (current === sequence.current) setLoading(false);
    }
  }

  useEffect(() => {
    void load(query);
    return () => { sequence.current++; };
  }, [query]);

  function searchFor(search: string) {
    if (search === query) void load(search);
    else setQuery(search);
  }

  return { page, loading, error, query, searchFor, load };
}

function SearchFiles({ onSearch, busy }: { onSearch: (query: string) => void; busy: boolean }) {
  const [text, setText] = useState("");
  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    onSearch(text.trim());
  }
  return <form className="task-inline" onSubmit={submit}>
    <input aria-label="搜索文件名" placeholder="搜索文件名" maxLength={255}
      value={text} onChange={event => setText(event.target.value)} />
    <button type="submit" disabled={busy}>搜索</button>
  </form>;
}

function FileRows<T extends TaskFile>({ files, actions }: { files: T[]; actions: (file: T) => ReactNode }) {
  return <ul className="task-drive-files">{files.map(file => <li key={file.fileId}>
    <div><span>{file.originalName}</span><small>{size(file.sizeBytes)}</small></div>
    <div className="task-actions">{actions(file)}</div>
  </li>)}</ul>;
}

export function DrivePanel({ title = "个人云盘" }: { title?: string }) {
  const drive = useDrivePage();
  const [localFile, setLocalFile] = useState<File | null>(null);
  const [rename, setRename] = useState<{ file: DriveFile; name: string } | null>(null);
  const [deleting, setDeleting] = useState<DriveFile | null>(null);
  const [busy, setBusy] = useState(false);
  const [feedback, setFeedback] = useState("");
  const [error, setError] = useState("");
  const input = useRef<HTMLInputElement>(null);
  const uploadKey = useRef<string | null>(null);
  const submitting = useRef(false);

  async function run(action: () => Promise<void>) {
    if (submitting.current) return;
    submitting.current = true;
    setBusy(true);
    setError("");
    setFeedback("");
    try {
      await action();
    } catch (failure) {
      setError(message(failure));
    } finally {
      submitting.current = false;
      setBusy(false);
    }
  }

  function upload(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!localFile) return;
    const body = new FormData();
    body.set("file", localFile);
    void run(async () => {
      uploadKey.current ??= randomUuid();
      try {
        const operation = await taskApi.write<FileOperation>("POST", "/me/drive/files", body, uploadKey.current);
        await waitForFileOperation(operation);
      } catch (failure) {
        if (failure instanceof TaskApiError && failure.status === 409) uploadKey.current = null;
        await drive.load();
        throw failure;
      }
      uploadKey.current = null;
      setLocalFile(null);
      if (input.current) input.current.value = "";
      setFeedback("文件已上传");
      await drive.load();
    });
  }

  function download(file: DriveFile) {
    return <a href={taskApi.contentUrl(file.fileId, "drive")} download={file.originalName}>下载</a>;
  }

  const page = drive.page;
  const pending = page?.reservedBytes ?? 0;
  return <section className="drive-panel" aria-label={title}>
    <div className="drive-breadcrumb"><strong>{title}</strong></div>
    <div className="drive-tools workflow-page-tools">
      <button type="button" disabled={busy || drive.loading} onClick={() => void drive.load()}>刷新</button>
    </div>
    <div>
      {page && <div className="task-drive-quota">
        <label>已用 {size(page.usedBytes)} / {size(page.quotaBytes)}{pending > 0 && ` · 处理中 ${size(pending)}`}
          <progress value={Math.min(page.quotaBytes, page.usedBytes + pending)} max={page.quotaBytes} />
        </label>
      </div>}
      <form className="task-inline task-drive-upload" onSubmit={upload}>
        <input ref={input} aria-label="选择要上传的文件" type="file" disabled={busy}
          onChange={event => {
            uploadKey.current = null;
            setLocalFile(event.target.files?.[0] ?? null);
          }} />
        <button className="task-primary" type="submit" disabled={busy || !localFile}>上传文件</button>
        {page && <small>单文件上限 {size(page.maxFileBytes)}</small>}
      </form>
      <SearchFiles onSearch={drive.searchFor} busy={busy || drive.loading} />
      {(error || drive.error) && <p role="alert" className="task-error">{error || drive.error}</p>}
      {feedback && <p role="status" className="task-status">{feedback}</p>}
      {drive.loading && <p role="status">正在读取云盘…</p>}
      {!drive.loading && page?.items.length === 0 && <p className="task-muted">{drive.query ? "没有匹配的文件" : "云盘里还没有文件"}</p>}
      <FileRows files={page?.items ?? []} actions={file =>
        file.state === "deleting" ? <small>正在删除</small> : <>
          {download(file)}
          <button type="button" disabled={busy} onClick={() => { setDeleting(null); setRename({ file, name: file.originalName }); }}>
            重命名
          </button>
          <button type="button" disabled={busy} onClick={() => { setRename(null); setDeleting(file); }}>删除</button>
        </>} />
      {page?.nextCursor && <button type="button" disabled={busy || drive.loading}
        onClick={() => void drive.load(drive.query, page.nextCursor ?? undefined)}>加载更多文件</button>}
      {rename && <form className="task-inline task-section" onSubmit={event => {
        event.preventDefault();
        void run(async () => {
          await taskApi.write("PATCH", "/me/drive/files/" + encodeURIComponent(rename.file.fileId), JSON.stringify({
            name: rename.name, expectedRevision: rename.file.revision,
          }), randomUuid());
          setRename(null);
          await drive.load();
        });
      }}>
        <input aria-label="新文件名" required maxLength={255} value={rename.name} disabled={busy}
          onChange={event => setRename({ ...rename, name: event.target.value })} />
        <button type="submit" disabled={busy}>保存名称</button>
        <button type="button" disabled={busy} onClick={() => setRename(null)}>取消</button>
      </form>}
      {deleting && <div className="task-actions task-section">
        <span>删除「{deleting.originalName}」？</span>
        <button className="task-danger" type="button" disabled={busy} onClick={() => void run(async () => {
          const operation = await taskApi.write<FileOperation>("DELETE", "/me/drive/files/" + encodeURIComponent(deleting.fileId),
            JSON.stringify({ expectedRevision: deleting.revision }), randomUuid());
          setFeedback(operation.status === "ready" ? "文件已删除" : "已开始删除文件");
          setDeleting(null);
          await drive.load();
        })}>确认删除</button>
        <button type="button" disabled={busy} onClick={() => setDeleting(null)}>取消</button>
      </div>}
    </div>
  </section>;
}

export function DrivePicker({ busy, onPick }: { busy: boolean; onPick: (file: DriveFile) => void }) {
  const [expanded, setExpanded] = useState(false);
  return <div className="task-drive-picker">
    <button type="button" aria-expanded={expanded} disabled={busy} onClick={() => setExpanded(value => !value)}>
      {expanded ? "收起云盘" : "从个人云盘选择"}
    </button>
    {expanded && <DriveChoices busy={busy} onPick={onPick} />}
  </div>;
}

function DriveChoices({ busy, onPick }: { busy: boolean; onPick: (file: DriveFile) => void }) {
  const drive = useDrivePage();
  const files = drive.page?.items.filter(file => file.state === "ready") ?? [];
  return <div className="task-picker">
    <SearchFiles onSearch={drive.searchFor} busy={busy || drive.loading} />
    {drive.loading && <p role="status">正在读取云盘…</p>}
    {drive.error && <p role="alert" className="task-error">{drive.error}</p>}
    {!drive.loading && !drive.error && !files.length && <p className="task-muted">当前没有可选文件</p>}
    <FileRows files={files} actions={file => <button type="button" disabled={busy || drive.loading}
      onClick={() => onPick(file)}>选用</button>} />
    {drive.page?.nextCursor && <button type="button" disabled={busy || drive.loading}
      onClick={() => void drive.load(drive.query, drive.page?.nextCursor ?? undefined)}>更多文件</button>}
  </div>;
}

export function TaskFileList({ files, busy, onSave, onRemove }: {
  files: TaskFile[];
  busy: boolean;
  onSave?: (file: TaskFile) => Promise<boolean>;
  onRemove?: (file: TaskFile) => void;
}) {
  const [saved, setSaved] = useState<string[]>([]);
  return <FileRows files={files} actions={file => <>
    <a href={taskApi.contentUrl(file.fileId, "task")} download={file.originalName}>下载</a>
    {onSave && <button type="button" disabled={busy || saved.includes(file.fileId)} onClick={async () => {
      if (await onSave(file)) setSaved(previous => [...previous, file.fileId]);
    }}>{saved.includes(file.fileId) ? "已另存" : "另存到云盘"}</button>}
    {onRemove && <button type="button" disabled={busy} onClick={() => onRemove(file)}>移除</button>}
  </>} />;
}

export function SubmissionUpload({ busy, onUpload }: { busy: boolean; onUpload: (file: File) => Promise<boolean> }) {
  const [file, setFile] = useState<File | null>(null);
  const input = useRef<HTMLInputElement>(null);
  return <form className="task-inline task-drive-upload" onSubmit={async event => {
    event.preventDefault();
    if (file && await onUpload(file)) {
      setFile(null);
      if (input.current) input.current.value = "";
    }
  }}>
    <input ref={input} type="file" aria-label="选择提交附件" disabled={busy}
      onChange={event => setFile(event.target.files?.[0] ?? null)} />
    <button type="submit" disabled={busy || !file}>上传附件</button>
  </form>;
}
