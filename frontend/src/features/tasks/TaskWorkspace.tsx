import { useEffect, useRef, useState } from "react";
import type { FormEvent, ReactNode } from "react";
import { randomUuid } from "../../utils/randomUuid";
import type { AuthRole } from "../auth/authApi";
import { DriveNavIcon } from "../home/DriveNavIcon";
import { DrivePanel, DrivePicker, SubmissionUpload, TaskFileList } from "./DriveFiles";
import { TaskApiError, taskApi, waitForFileOperation } from "./taskApi";
import type {
  DirectoryUser, FileOperation, TaskBox, TaskDetail, TaskDraft, TaskFile, TaskInstance, TaskPayload,
  TaskRecipient, TaskSummary, TaskUser,
} from "./taskApi";
import "./taskWorkspace.css";

const labels: Record<string, string> = {
  draft: "草稿", published: "已发布", archived: "已撤回", not_entered: "待打开",
  in_progress: "办理中", completed: "已完成", approved: "已提交", expired: "已截止", revoked: "已撤销",
};

function errorMessage(error: unknown) {
  return error instanceof Error ? error.message : "请求失败，请稍后重试";
}

function userChoice(value: string | null): AuthRole | undefined {
  return value === "student" || value === "teacher" ? value : undefined;
}

async function openWorkspace(entry: AuthRole | undefined, availability: { enabled: boolean }) {
  if (!availability.enabled) {
    throw new TaskApiError(503, "PRIVATE_TASKS_UNAVAILABLE", "收发任务暂未开放");
  }
  if (entry) return taskApi.selectUser(entry);
  try {
    return await taskApi.currentUser();
  } catch (error) {
    if (!(error instanceof TaskApiError) || error.status !== 401) throw error;
    return taskApi.selectUser();
  }
}

function useTaskAction() {
  const pending = useRef(false);
  const lastRequest = useRef<{ signature: string; key: string } | null>(null);
  const fileRequest = useRef<{ signature: string; key: string; file?: File } | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  async function run(action: () => Promise<void>) {
    if (pending.current) return false;
    pending.current = true;
    setBusy(true);
    setError("");
    try {
      await action();
      return true;
    } catch (failure) {
      setError(errorMessage(failure));
      return false;
    } finally {
      pending.current = false;
      setBusy(false);
    }
  }

  async function write<T>(method: string, path: string, input?: object): Promise<T> {
    const body = input === undefined ? undefined : JSON.stringify(input);
    const signature = JSON.stringify([method, path, body]);
    if (lastRequest.current?.signature !== signature) {
      lastRequest.current = { signature, key: randomUuid() };
    }
    const result = await taskApi.write<T>(method, path, body, lastRequest.current.key);
    lastRequest.current = null;
    return result;
  }

  async function writeFile(method: string, path: string, input: object, options?: { file?: File; wait?: boolean }) {
    const signature = JSON.stringify([method, path, input]);
    if (fileRequest.current?.signature !== signature || fileRequest.current.file !== options?.file) {
      fileRequest.current = { signature, key: randomUuid(), file: options?.file };
    }
    let body: string | FormData = JSON.stringify(input);
    if (options?.file) {
      body = new FormData();
      body.set("file", options.file);
      for (const [name, value] of Object.entries(input)) body.set(name, String(value));
    }
    try {
      const operation = await taskApi.write<FileOperation>(method, path, body, fileRequest.current.key);
      if (options?.wait !== false || operation.status === "failed") await waitForFileOperation(operation);
    } catch (failure) {
      if (failure instanceof TaskApiError && failure.status === 409) fileRequest.current = null;
      throw failure;
    }
    fileRequest.current = null;
  }

  return { busy, error, run, write, writeFile };
}

function Panel({ children, title }: { children: ReactNode; title: string }) {
  return <section className="task-panel"><h2>{title}</h2>{children}</section>;
}

function ErrorNotice({ message }: { message: string }) {
  return message ? <p className="task-error" role="alert">{message}</p> : null;
}

export default function TaskWorkspace() {
  const [entry] = useState(() => userChoice(new URLSearchParams(window.location.search).get("from")));
  const [section, setSection] = useState(() => new URLSearchParams(window.location.search).get("view") === "drive" ? "drive" : "tasks");
  const initial = useRef<Promise<{ user: TaskUser; drive: boolean }> | null>(null);
  const [driveEnabled, setDriveEnabled] = useState(false);
  const [user, setUser] = useState<TaskUser | null>(null);
  const [problem, setProblem] = useState<TaskApiError | Error | null>(null);
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    let active = true;
    initial.current ??= taskApi.availability().then(async availability => ({
      user: await openWorkspace(entry, availability), drive: Boolean(availability.driveEnabled),
    }));
    void initial.current.then(value => {
      if (active) {
        taskApi.pinUser(value.user);
        setUser(value.user);
        setDriveEnabled(value.drive);
      }
    }).catch(error => {
      if (active) setProblem(error);
    }).finally(() => {
      if (active) setLoading(false);
    });
    return () => { active = false; };
  }, [entry]);

  async function choose(choice?: AuthRole) {
    setLoading(true);
    setProblem(null);
    taskApi.pinUser(null);
    setUser(null);
    try {
      const availability = await taskApi.availability();
      const selected = await taskApi.selectUser(choice);
      taskApi.pinUser(selected);
      setUser(selected);
      setDriveEnabled(Boolean(availability.driveEnabled));
    } catch (error) {
      setProblem(error instanceof Error ? error : new Error(errorMessage(error)));
    } finally {
      setLoading(false);
    }
  }

  const back = entry === "teacher" ? "/academic-flow" : entry === "student" ? "/student" : "/login";
  const candidates = problem instanceof TaskApiError ? problem.candidates : [];
  const showDrive = section === "drive" && driveEnabled;
  return <div className="task-workspace">
    <header className="task-topbar">
      <a href={back} className="task-brand"><DriveNavIcon kind="tasks" />墨印</a>
      {user && driveEnabled && <nav className="task-actions" aria-label="工作台导航">
        <button type="button" aria-pressed={section === "tasks"} onClick={() => setSection("tasks")}>收发任务</button>
        <button type="button" aria-pressed={section === "drive"} onClick={() => setSection("drive")}>个人云盘</button>
      </nav>}
      <span className="task-topbar-account">{user?.displayName}</span>
      {user && <button type="button" onClick={() => void choose()}>切换账号</button>}
      <a href={back}>返回工作台</a>
    </header>
    {user && !user.restrictedActions.length ? <>
      <div hidden={showDrive}><TaskBoard key={user.userGeneration} driveEnabled={driveEnabled} /></div>
      {showDrive && <DrivePanel key={user.userGeneration} />}
    </>
      : <main className="task-auth">
          <Panel title="收发任务">
            {loading ? <p role="status">正在读取账号…</p> : user ? <p>请在原工作台完成账号设置后再进入任务。</p>
              : candidates.length ? <>
                <p>请选择当前使用的账号。</p>
                <div className="task-actions">
                  {candidates.map(candidate => <button key={candidate.choice} type="button"
                    onClick={() => void choose(candidate.choice)}>
                    {candidate.displayName} · {candidate.choice === "student" ? "学生登录" : "教师登录"}
                  </button>)}
                </div>
              </> : <>
                <ErrorNotice message={problem?.message ?? "请先登录"} />
                <div className="task-actions"><a href="/login">学生登录</a><a href="/login?role=teacher">教师登录</a></div>
              </>}
          </Panel>
        </main>}
  </div>;
}

function TaskBoard({ driveEnabled }: { driveEnabled: boolean }) {
  const [box, setBox] = useState<TaskBox>("received");
  const [queryDraft, setQueryDraft] = useState("");
  const [query, setQuery] = useState("");
  const [items, setItems] = useState<TaskSummary[]>([]);
  const [cursor, setCursor] = useState<string | null>(null);
  const [selected, setSelected] = useState<string | null>(null);
  const [creating, setCreating] = useState(false);
  const [refresh, setRefresh] = useState(0);
  const [loading, setLoading] = useState(true);
  const [listError, setListError] = useState("");
  const listRequest = useRef(0);
  const create = useTaskAction();

  async function loadList(next?: string) {
    const token = ++listRequest.current;
    setLoading(true);
    setListError("");
    try {
      const result = await taskApi.list(box, query, next);
      if (token !== listRequest.current) return;
      setItems(previous => next ? [...previous, ...result.items] : result.items);
      setCursor(result.nextCursor);
    } catch (error) {
      if (token === listRequest.current) setListError(errorMessage(error));
    } finally {
      if (token === listRequest.current) setLoading(false);
    }
  }

  useEffect(() => {
    setItems([]);
    setCursor(null);
    void loadList();
    return () => { listRequest.current++; };
  }, [box, query, refresh]);

  function switchBox(next: TaskBox) {
    setSelected(null);
    setCreating(false);
    setBox(next);
  }

  return <main className="task-board">
    <div className="task-heading">
      <h1>收发任务</h1>
      <button className="task-primary" type="button" onClick={() => { setCreating(true); setSelected(null); }}>新建任务</button>
    </div>
    <div className="task-columns">
      <section className="task-panel task-inbox" aria-label="任务列表">
        <nav className="task-tabs" aria-label="任务分类">
          <button type="button" aria-pressed={box === "received"} onClick={() => switchBox("received")}>我收到的</button>
          <button type="button" aria-pressed={box === "published"} onClick={() => switchBox("published")}>我发出的</button>
        </nav>
        <form className="task-inline" onSubmit={event => { event.preventDefault(); setQuery(queryDraft.trim()); }}>
          <input aria-label="搜索任务标题" placeholder="搜索任务标题" value={queryDraft} maxLength={120}
            onChange={event => setQueryDraft(event.target.value)} />
          <button type="submit">搜索</button>
        </form>
        <ErrorNotice message={listError} />
        <ul className="task-list">
          {items.map(task => <li key={task.taskId}>
            <button type="button" aria-current={selected === task.taskId ? "true" : undefined}
              onClick={() => { setSelected(task.taskId); setCreating(false); }}>
              <span>{task.name}</span>
              <small>{labels[task.executionStatus ?? task.status]}</small>
            </button>
          </li>)}
        </ul>
        {loading && <p role="status">正在读取任务…</p>}
        {!loading && !items.length && !listError && <p className="task-muted">{query ? "没有匹配的任务" : "当前列表没有任务"}</p>}
        {cursor && <button type="button" disabled={loading} onClick={() => void loadList(cursor)}>加载更多</button>}
      </section>
      {creating ? <Panel title="新建私有任务">
        <DraftForm key="create" busy={create.busy} onSave={draft => void create.run(async () => {
          const result = await create.write<{ taskId: string }>("POST", "/tasks", draft);
          setCreating(false);
          setBox("published");
          setSelected(result.taskId);
          setRefresh(value => value + 1);
        })} />
        <ErrorNotice message={create.error} />
      </Panel> : selected ? <TaskView key={selected} id={selected} driveEnabled={driveEnabled}
        changed={() => setRefresh(value => value + 1)} />
        : <Panel title="任务详情"><p className="task-muted">从列表选择任务，或新建任务。</p></Panel>}
    </div>
  </main>;
}

function localDeadline(iso?: string) {
  if (!iso) return "";
  const date = new Date(iso);
  return new Date(date.getTime() - date.getTimezoneOffset() * 60_000).toISOString().slice(0, 16);
}

function DraftForm({ task, busy, onSave }: { task?: TaskDetail; busy: boolean; onSave: (draft: TaskDraft) => void }) {
  const [name, setName] = useState(task?.name ?? "");
  const [description, setDescription] = useState(task?.description ?? "");
  const [kind, setKind] = useState<TaskDraft["stepKind"]>(task?.node.kind ?? "form");
  const [visibility, setVisibility] = useState<TaskDraft["resultVisibility"]>(task?.node.resultVisibility ?? "publisher_and_receiver");
  const [deadline, setDeadline] = useState(localDeadline(task?.node.deadlineAt));

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    onSave({ name, description, stepKind: kind, resultVisibility: visibility, deadlineAt: deadline ? new Date(deadline).toISOString() : null });
  }

  return <form className="task-fields" onSubmit={submit}>
    <label>任务标题<input required value={name} onChange={event => setName(event.target.value)} maxLength={120} /></label>
    <label>任务说明<textarea required value={description} onChange={event => setDescription(event.target.value)} maxLength={8000} rows={4} /></label>
    <div className="task-field-row">
      <label>办理方式<select value={kind} onChange={event => setKind(event.target.value === "confirmation" ? "confirmation" : "form")}>
        <option value="form">文本回复</option><option value="confirmation">确认完成</option>
      </select></label>
      <label>截止时间<input type="datetime-local" value={deadline} onChange={event => setDeadline(event.target.value)} /></label>
    </div>
    <label>提交结果权限<select value={visibility} onChange={event => setVisibility(event.target.value === "receiver_only" ? "receiver_only" : "publisher_and_receiver")}>
      <option value="publisher_and_receiver">发布者和提交人可见</option><option value="receiver_only">仅提交人可见</option>
    </select></label>
    <div className="task-actions"><button type="submit" className="task-primary" disabled={busy}>保存草稿</button></div>
  </form>;
}

function TaskView({ id, changed, driveEnabled }: { id: string; changed: () => void; driveEnabled: boolean }) {
  const [task, setTask] = useState<TaskDetail | null>(null);
  const [loadError, setLoadError] = useState("");
  const [loading, setLoading] = useState(true);
  const [editing, setEditing] = useState(false);
  const [instance, setInstance] = useState<TaskInstance | null>(null);
  const [recipients, setRecipients] = useState<TaskRecipient[]>([]);
  const [nextRecipient, setNextRecipient] = useState<number | null>(null);
  const [confirmWithdraw, setConfirmWithdraw] = useState(false);
  const action = useTaskAction();
  const path = "/tasks/" + id;

  useEffect(() => {
    let active = true;
    void (async () => {
      try {
        const detail = await taskApi.detail(id);
        const manage = detail.relation !== "receiver" ? await taskApi.recipients(id) : null;
        if (!active) return;
        setTask(detail);
        setRecipients(manage?.items ?? []);
        setNextRecipient(manage?.nextAfterId ?? null);
      } catch (error) {
        if (active) setLoadError(errorMessage(error));
      } finally {
        if (active) setLoading(false);
      }
    })();
    return () => { active = false; };
  }, [id]);

  async function reload() {
    const detail = await taskApi.detail(id);
    setTask(detail);
    if (detail.relation !== "receiver") {
      const manage = await taskApi.recipients(id);
      setRecipients(manage.items);
      setNextRecipient(manage.nextAfterId);
    }
    changed();
  }

  if (!task) return <Panel title="任务详情">{loading ? <p role="status">正在读取任务…</p> : <ErrorNotice message={loadError} />}</Panel>;
  const current = task;
  const can = (permission: string) => current.allowedActions.includes(permission);

  function updateRecipients(userIds: string[]) {
    return action.run(async () => {
      await action.write("PUT", path + "/recipients", {
        userIds, expectedRecipientRevision: current.recipientRevision, expectedAclRevision: current.aclRevision,
      });
      await reload();
    });
  }

  function saveFile(file: TaskFile) {
    return action.run(() => action.writeFile("POST", "/me/drive/import-task-file", {
      taskFileId: file.fileId, expectedSourceRevision: file.revision,
    }));
  }

  function copyAsset(file: TaskFile) {
    return action.run(async () => {
      await action.writeFile("POST", path + "/assets/from-drive", {
        fileId: file.fileId, expectedFileRevision: file.revision, expectedDraftRevision: current.draftRevision,
      });
      await reload();
    });
  }

  function removeAsset(file: TaskFile) {
    return action.run(async () => {
      await action.writeFile("DELETE", path + "/assets/" + file.fileId,
        { expectedDraftRevision: current.draftRevision }, { wait: false });
      await reload();
    });
  }

  function editSubmissionFiles(kind: "copy" | "upload" | "remove", file: TaskFile | File) {
    if (!instance) return Promise.resolve(false);
    const nodePath = "/task-nodes/" + instance.nodeInstanceId;
    const fence = { expectedDraftRevision: instance.draftRevision, expectedAssignmentRevision: instance.assignmentRevision };
    return action.run(async () => {
      if (kind === "upload" && file instanceof File) {
        await action.writeFile("POST", nodePath + "/files", fence, { file });
      } else if (kind === "copy" && "fileId" in file) {
        await action.writeFile("POST", nodePath + "/copy-from-drive", {
          ...fence, fileId: file.fileId, expectedFileRevision: file.revision,
        });
      } else if (kind === "remove" && "fileId" in file) {
        await action.writeFile("DELETE", nodePath + "/files/" + file.fileId, fence, { wait: false });
      }
      setInstance(await taskApi.instance(instance.instanceId));
    });
  }

  return <Panel title={current.name}>
    <p className="task-description">{current.description}</p>
    <dl className="task-meta">
      <div><dt>状态</dt><dd>{labels[current.status]}</dd></div>
      <div><dt>可见范围</dt><dd>私有</dd></div>
      {current.publisherName && <div><dt>发布者</dt><dd>{current.publisherName}</dd></div>}
      <div><dt>办理方式</dt><dd>{current.node.kind === "form" ? "文本回复" : "确认完成"}</dd></div>
      {current.node.deadlineAt && <div><dt>截止时间</dt><dd>{new Date(current.node.deadlineAt).toLocaleString("zh-CN")}</dd></div>}
    </dl>
    <ErrorNotice message={action.error} />
    {can("task.edit") && <div className="task-actions">
      <button type="button" disabled={action.busy} onClick={() => setEditing(value => !value)}>{editing ? "收起编辑" : "编辑任务"}</button>
      <button type="button" className="task-primary" disabled={action.busy || editing} onClick={() => void action.run(async () => {
        await action.write("POST", path + "/publish", {
          expectedDraftRevision: current.draftRevision, expectedDraftConfigHash: current.draftConfigHash,
          expectedRecipientRevision: current.recipientRevision, expectedAclRevision: current.aclRevision,
        });
        await reload();
      })}>发布任务</button>
    </div>}
    {editing && can("task.edit") && <DraftForm key={current.draftRevision} task={current} busy={action.busy}
      onSave={draft => void action.run(async () => {
        await action.write("PUT", path + "/draft", { ...draft, expectedDraftRevision: current.draftRevision });
        setEditing(false);
        await reload();
      })} />}
    {((current.attachments?.length ?? 0) > 0 || driveEnabled && can("task.edit") && !editing) &&
      <section className="task-section">
        <h3>任务附件</h3>
        {(current.attachments?.length ?? 0) > 0 && <TaskFileList files={current.attachments ?? []} busy={action.busy}
          onSave={driveEnabled ? saveFile : undefined}
          onRemove={driveEnabled && can("task.edit") && !editing ? removeAsset : undefined} />}
        {driveEnabled && can("task.edit") && !editing && <DrivePicker busy={action.busy} onPick={copyAsset} />}
      </section>}
    {current.relation !== "receiver" && <section className="task-section">
      <h3>接收人</h3>
      {can("task.assign") && <RecipientPicker busy={action.busy} onAdd={updateRecipients} />}
      {!recipients.length ? <p className="task-muted">还没有添加接收人</p> : <ul className="task-people">
        {recipients.map(person => <li key={person.id}>
          <div><strong>{person.displayName}</strong>
            <small>{labels[person.status === "revoked" ? "revoked" : person.executionStatus] ?? person.executionStatus}</small>
            {person.submission && <p className="task-description">{person.submission.response ?? "已确认"}</p>}
            {!!person.submissionFiles?.length && <TaskFileList files={person.submissionFiles} busy={action.busy}
              onSave={driveEnabled ? saveFile : undefined} />}
          </div>
          {can("task.assign") && (person.status === "revoked"
            ? <button type="button" disabled={action.busy} onClick={() => void updateRecipients([person.userId])}>恢复分配</button>
            : <button type="button" disabled={action.busy} onClick={() => void action.run(async () => {
              await action.write("DELETE", path + "/recipients/" + person.id, {
                expectedRecipientRevision: current.recipientRevision, expectedAssignmentRevision: person.revision,
              });
              await reload();
            })}>撤销分配</button>)}
        </li>)}
      </ul>}
      {nextRecipient !== null && <button type="button" disabled={action.busy} onClick={() => void action.run(async () => {
        const page = await taskApi.recipients(id, nextRecipient);
        setRecipients(previous => [...previous, ...page.items]);
        setNextRecipient(page.nextAfterId);
      })}>更多接收人</button>}
    </section>}
    {can("task.execute") && <section className="task-section">
      <h3>我的办理</h3>
      {instance ? <>
        {((instance.files?.length ?? 0) > 0 || driveEnabled && instance.allowedActions.includes("submission.write")) &&
          <div className="task-submission-files">
            <h4>提交附件</h4>
            {!!instance.files?.length && <TaskFileList files={instance.files} busy={action.busy}
              onSave={driveEnabled ? saveFile : undefined}
              onRemove={driveEnabled && instance.allowedActions.includes("submission.write")
                ? file => void editSubmissionFiles("remove", file) : undefined} />}
            {driveEnabled && instance.allowedActions.includes("submission.write") && <>
              <DrivePicker busy={action.busy} onPick={file => void editSubmissionFiles("copy", file)} />
              <SubmissionUpload busy={action.busy} onUpload={file => editSubmissionFiles("upload", file)} />
            </>}
          </div>}
        <TaskResponse key={instance.instanceId + ":" + instance.nodeStatus}
        instance={instance} busy={action.busy} onSave={(payload, final) => void action.run(async () => {
          await action.write(final ? "POST" : "PUT", "/task-nodes/" + instance.nodeInstanceId + (final ? "/submit" : "/draft"), {
            payload, expectedDraftRevision: instance.draftRevision, expectedAssignmentRevision: instance.assignmentRevision,
          });
          setInstance(await taskApi.instance(instance.instanceId));
          await reload();
        })} /></>
        : <button type="button" className="task-primary" disabled={action.busy} onClick={() => void action.run(async () => {
          const instanceId = current.assignment?.instanceId ?? (await action.write<{ instanceId: string }>("POST", path + "/enter")).instanceId;
          setInstance(await taskApi.instance(instanceId));
          await reload();
        })}>{current.assignment?.instanceId ? "查看办理记录" : "打开任务"}</button>}
    </section>}
    {can("task.withdraw") && <section className="task-section">
      {confirmWithdraw ? <div className="task-actions">
        <span>撤回后，接收人将无法继续访问和办理。</span>
        <button className="task-danger" type="button" disabled={action.busy} onClick={() => void action.run(async () => {
          await action.write("POST", path + "/withdraw", { expectedAclRevision: current.aclRevision });
          setConfirmWithdraw(false);
          setInstance(null);
          await reload();
        })}>确认撤回</button>
        <button type="button" onClick={() => setConfirmWithdraw(false)}>取消</button>
      </div> : <button type="button" onClick={() => setConfirmWithdraw(true)}>撤回任务</button>}
    </section>}
    <button type="button" className="task-refresh" disabled={action.busy} onClick={() => void action.run(async () => {
      setInstance(null);
      await reload();
    })}>刷新详情</button>
  </Panel>;
}

function RecipientPicker({ busy, onAdd }: { busy: boolean; onAdd: (userIds: string[]) => Promise<boolean> }) {
  const [query, setQuery] = useState("");
  const [results, setResults] = useState<DirectoryUser[]>([]);
  const [checked, setChecked] = useState<string[]>([]);
  const [searched, setSearched] = useState(false);
  const [truncated, setTruncated] = useState(false);
  const search = useTaskAction();

  return <div>
    <form className="task-inline" onSubmit={event => {
      event.preventDefault();
      if (!query.trim()) return;
      void search.run(async () => {
        setChecked([]);
        setResults([]);
        setSearched(false);
        const people = await taskApi.people(query.trim());
        setResults(people.items);
        setTruncated(people.truncated);
        setSearched(true);
      });
    }}>
      <input aria-label="按全名或完整账号查找接收人" placeholder="输入全名或完整账号" value={query}
        maxLength={64} required onChange={event => setQuery(event.target.value)} />
      <button type="submit" disabled={search.busy || busy}>查找</button>
    </form>
    <ErrorNotice message={search.error} />
    {searched && !results.length && <p className="task-muted">没有找到可分配的用户</p>}
    {searched && truncated && <p className="task-muted">同名结果较多，可用完整账号缩小范围。</p>}
    {results.length > 0 && <fieldset className="task-picker">
      <legend>选择接收人</legend>
      {results.map(person => <label key={person.userId}>
        <input type="checkbox" disabled={busy || search.busy} checked={checked.includes(person.userId)} onChange={event => {
          const selected = event.target.checked;
          setChecked(previous => selected ? [...previous, person.userId] : previous.filter(id => id !== person.userId));
        }} />
        {person.displayName}<small>{person.accountHint}</small>
      </label>)}
      <button type="button" disabled={!checked.length || busy || search.busy} onClick={() => void onAdd(checked)}>添加选中用户</button>
    </fieldset>}
  </div>;
}

function TaskResponse({ instance, busy, onSave }: {
  instance: TaskInstance;
  busy: boolean;
  onSave: (payload: TaskPayload, final: boolean) => void;
}) {
  const [text, setText] = useState(instance.draft?.response ?? "");
  const [confirmed, setConfirmed] = useState(instance.draft?.confirmed ?? false);
  if (instance.submission) {
    return <><p className="task-status">已提交</p><p className="task-description">{instance.submission.response ?? "已确认"}</p></>;
  }
  if (!instance.allowedActions.includes("submission.write")) return <p className="task-muted">{labels[instance.nodeStatus] ?? "当前不可办理"}</p>;
  const form = instance.node.kind === "form";
  const payload = form ? { response: text } : { confirmed };
  return <form className="task-fields" onSubmit={event => { event.preventDefault(); onSave(payload, true); }}>
    <p className="task-muted">{instance.node.resultVisibility === "receiver_only"
      ? "提交内容仅本人可见。" : "发布者可以查看本次提交。"}</p>
    {form ? <label>回复内容<textarea required rows={5} maxLength={4000} value={text} onChange={event => setText(event.target.value)} /></label>
      : <label className="task-checkbox"><input type="checkbox" required checked={confirmed}
          onChange={event => setConfirmed(event.target.checked)} />我确认已完成任务要求</label>}
    <div className="task-actions">
      <button type="button" disabled={busy} onClick={() => onSave(payload, false)}>暂存</button>
      <button className="task-primary" type="submit" disabled={busy}>确认提交</button>
    </div>
  </form>;
}
