import { useCallback, useEffect, useState } from "react";

type GroupGrant = {
  channelId: string;
  adapterId: string;
  groupId: string;
  senderId: string;
  classNames: string[];
  enabled: boolean;
  revision: string;
  authorizationStatus?: "active" | "disabled" | "requires_reconfiguration";
  authorizationReason?: string;
};

type GrantDraft = Omit<GroupGrant, "revision" | "authorizationStatus" | "authorizationReason">;

const emptyDraft: GrantDraft = {
  channelId: "",
  adapterId: "",
  groupId: "",
  senderId: "",
  classNames: [],
  enabled: true,
};

async function request<T>(method: string, body?: GrantDraft): Promise<T> {
  const response = await fetch("/api/workflow-admin/group-flow-grants", {
    method,
    credentials: "include",
    headers: body ? { "Content-Type": "application/json" } : undefined,
    body: body ? JSON.stringify(body) : undefined,
    cache: "no-store",
  });
  const value = await response.json().catch(() => null) as { detail?: string } | null;
  if (!response.ok) throw new Error(value?.detail || "群任务授权请求失败");
  return value as T;
}

function grantKey(grant: Pick<GroupGrant, "channelId" | "adapterId" | "groupId" | "senderId">) {
  return [grant.channelId, grant.adapterId, grant.groupId, grant.senderId].join("\u0000");
}

export function GroupFlowGrantsAdminPage() {
  const [grants, setGrants] = useState<GroupGrant[]>([]);
  const [draft, setDraft] = useState<GrantDraft>(emptyDraft);
  const [classNames, setClassNames] = useState("");
  const [editing, setEditing] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");

  const load = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      const result = await request<{ grants: GroupGrant[] }>("GET");
      setGrants(Array.isArray(result.grants) ? result.grants : []);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "读取群任务授权失败");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => { void load(); }, [load]);

  function edit(grant: GroupGrant) {
    setEditing(grantKey(grant));
    setDraft({
      channelId: grant.channelId,
      adapterId: grant.adapterId,
      groupId: grant.groupId,
      senderId: grant.senderId,
      classNames: [...grant.classNames],
      enabled: grant.enabled,
    });
    setClassNames(grant.classNames.join("\n"));
    setError("");
    setNotice("");
  }

  function reset() {
    setDraft(emptyDraft);
    setClassNames("");
    setEditing(null);
    setError("");
    setNotice("");
  }

  async function save(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const names = [...new Set(classNames.split(/[\n,，]/).map(value => value.trim()).filter(Boolean))];
    if (!names.length) {
      setError("至少填写一个已注册用户所属班级");
      return;
    }
    setBusy(true);
    setError("");
    setNotice("");
    try {
      await request("PUT", { ...draft, classNames: names });
      reset();
      setNotice("群任务授权已保存。请在授权群中用管理员绑定的机器人身份核对创建入口。");
      await load();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "保存群任务授权失败");
    } finally {
      setBusy(false);
    }
  }

  async function disable(grant: GroupGrant) {
    if (!window.confirm(`停用群「${grant.groupId}」的任务创建授权？现有任务和草稿会保留，但不再允许查询、重试或发布。`)) return;
    setBusy(true);
    setError("");
    setNotice("");
    try {
      await request("PUT", {
        channelId: grant.channelId,
        adapterId: grant.adapterId,
        groupId: grant.groupId,
        senderId: grant.senderId,
        classNames: grant.classNames,
        enabled: false,
      });
      setNotice("群任务授权已停用，现有任务和草稿记录已保留。");
      await load();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "停用群任务授权失败");
    } finally {
      setBusy(false);
    }
  }

  return <article className="profile-card">
    <h2>企业微信群任务授权</h2>
    <p>授权精确绑定企微渠道、AstrBot 适配器、群和发送者，并只覆盖列出的班级。需填写后端实际校验的 ID；显示名称不能代替 ID。</p>
    {error && <p className="user-admin-error" role="alert">{error}</p>}
    {notice && <p role="status">{notice}</p>}
    <form className="group-flow-grant-form" onSubmit={event => void save(event)}>
      <label>企微渠道 ID<input required maxLength={256} value={draft.channelId} disabled={busy || Boolean(editing)} onChange={event => setDraft(value => ({ ...value, channelId: event.target.value }))} /></label>
      <label>AstrBot 适配器 ID<input required maxLength={256} value={draft.adapterId} disabled={busy || Boolean(editing)} onChange={event => setDraft(value => ({ ...value, adapterId: event.target.value }))} /></label>
      <label>群 ID<input required maxLength={256} value={draft.groupId} disabled={busy || Boolean(editing)} onChange={event => setDraft(value => ({ ...value, groupId: event.target.value }))} /></label>
      <label>管理员发送者 ID<input required maxLength={256} value={draft.senderId} disabled={busy || Boolean(editing)} onChange={event => setDraft(value => ({ ...value, senderId: event.target.value }))} /></label>
      <label className="group-flow-grant-classes">允许的班级（每行一个）<textarea required rows={4} maxLength={12900} value={classNames} disabled={busy} onChange={event => setClassNames(event.target.value)} /></label>
      {editing && <p className="group-flow-grant-classes">授权来源标识不可修改；如需调整渠道、适配器、群或发送者，请先停用旧授权再新增。</p>}
      <div className="group-flow-grant-actions">
        <button type="submit" disabled={busy}>{busy ? "保存中…" : editing ? "更新授权" : "新增授权"}</button>
        {editing && <button type="button" disabled={busy} onClick={reset}>取消编辑</button>}
      </div>
    </form>
    <div className="group-flow-grant-list">
      <h3>当前授权</h3>
      {loading ? <p role="status">正在读取授权…</p> : grants.length === 0 ? <p>暂无群任务授权</p> : grants.map(grant => {
        const key = grantKey(grant);
        const state = grant.authorizationStatus || (grant.enabled ? "requires_reconfiguration" : "disabled");
        return <section className="group-flow-grant-row" key={key}>
          <div>
            <strong>群 {grant.groupId}</strong>
            <p>渠道 {grant.channelId} · 适配器 {grant.adapterId} · 发送者 {grant.senderId}</p>
            <p>班级：{grant.classNames.join("、") || "无"}</p>
            <p>{state === "active" ? "授权有效" : state === "disabled" ? "已停用" : `需要重新配置：${grant.authorizationReason || "绑定或管理员授权已变化"}`}</p>
          </div>
          <div className="group-flow-grant-actions">
            <button type="button" disabled={busy} onClick={() => edit(grant)}>编辑</button>
            {grant.enabled && <button className="danger" type="button" disabled={busy} onClick={() => void disable(grant)}>停用</button>}
          </div>
        </section>;
      })}
    </div>
  </article>;
}
