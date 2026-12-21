import { useEffect, useState } from "react";
import { randomUuid } from "../../utils/randomUuid";
import { taskApi } from "./taskApi";
import type {
  ClassImportPreview, DirectoryUser, MemberPage, Organization, OrganizationDirectory, OrganizationMember, OrganizationType,
} from "./taskApi";
import { errorMessage, useTaskAction } from "./useTaskAction";

const types: Record<OrganizationType, string> = {
  organization: "组织", campus: "校区", college: "学院", program: "专业", class: "班级", department: "部门",
};

export function OrganizationChoices({ selected, onChange, descendants, onDescendants, disabled }: {
  selected: string[]; onChange: (ids: string[]) => void;
  descendants: boolean; onDescendants: (value: boolean) => void; disabled: boolean;
}) {
  const [records, setRecords] = useState<Organization[] | null>(null);
  const [error, setError] = useState("");

  useEffect(() => {
    let active = true;
    void taskApi.organizations().then(data => {
      if (active) setRecords(data.items.filter(org => org.status === "active"));
    }).catch(failure => { if (active) setError(errorMessage(failure)); });
    return () => { active = false; };
  }, []);

  const unavailable = selected.filter(id => records && !records.some(org => org.orgId === id));
  return <fieldset className="task-picker" disabled={disabled}>
    <legend>选择组织</legend>
    {error ? <p className="task-error" role="alert">{error}</p> : records === null ?
      <p role="status">正在读取组织…</p> : !records.length && <p className="task-muted">当前没有可选择的组织</p>}
    {records?.map(org => <label key={org.orgId}>
      <input type="checkbox" checked={selected.includes(org.orgId)} onChange={event =>
        onChange(event.target.checked ? [...selected, org.orgId] : selected.filter(id => id !== org.orgId))} />
      {org.name}<small>{types[org.type]}</small>
    </label>)}
    {unavailable.map(id => <label key={id}>
      <input type="checkbox" checked onChange={() => onChange(selected.filter(value => value !== id))} />
      原范围中的组织已不可选
    </label>)}
    <label><input type="checkbox" checked={descendants} onChange={event => onDescendants(event.target.checked)} />包含下级组织</label>
  </fieldset>;
}

type EditorValue = Pick<Organization, "name" | "type" | "parentId" | "status">;

function OrganizationEditor({ organization, choices, busy, save }: {
  organization?: Organization; choices: Organization[]; busy: boolean; save: (value: EditorValue) => void;
}) {
  const [name, setName] = useState(organization?.name ?? "");
  const [type, setType] = useState<OrganizationType>(organization?.type ?? "organization");
  const [parent, setParent] = useState(organization?.parentId ?? "");
  const [status, setStatus] = useState(organization?.status ?? "active");

  return <form className="task-fields" onSubmit={event => {
    event.preventDefault();
    save({ name: name.trim(), type, parentId: parent || null, status });
  }}>
    <label>名称<input value={name} onChange={event => setName(event.target.value)} required maxLength={128} /></label>
    <div className="task-field-row">
      <label>类型<select value={type} onChange={event => setType(event.target.value as OrganizationType)}>
        {Object.entries(types).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
      </select></label>
      <label>上级组织<select value={parent} onChange={event => setParent(event.target.value)}>
        <option value="">无</option>
        {choices.filter(org => org.orgId !== organization?.orgId && org.status === "active")
          .map(org => <option key={org.orgId} value={org.orgId}>{org.name}</option>)}
      </select></label>
      {organization && <label>状态<select value={status} onChange={event => setStatus(event.target.value as Organization["status"])}>
        <option value="active">启用</option>
        <option value="archived">归档</option>
      </select></label>}
    </div>
    <button type="submit" disabled={busy || !name.trim()}>保存组织</button>
  </form>;
}

export function OrganizationPanel() {
  const action = useTaskAction();
  const [directory, setDirectory] = useState<OrganizationDirectory | null>(null);
  const [selected, setSelected] = useState<string | null>(null);
  const [draftId, setDraftId] = useState(randomUuid);
  const [preview, setPreview] = useState<ClassImportPreview | null>(null);
  const [status, setStatus] = useState("");

  function reload() {
    return taskApi.organizations().then(setDirectory);
  }

  useEffect(() => { void action.run(reload); }, []);

  const organization = directory?.items.find(org => org.orgId === selected);
  return <main className="task-board">
    <div className="task-heading">
      <h1>组织管理</h1>
      <button type="button" onClick={() => void action.run(reload)} disabled={action.busy}>刷新组织</button>
    </div>
    {action.error && <p className="task-error" role="alert">{action.error}</p>}
    {status && <p className="task-status" role="status">{status}</p>}
    {directory?.canManage && <div className="task-columns">
      <section className="task-panel">
        <h2>组织</h2>
        <button type="button" disabled={action.busy} onClick={() => { setSelected(null); setDraftId(randomUuid()); }}>新建组织</button>
        <ul className="task-list">
          {directory.items.map(org => <li key={org.orgId}>
            <button type="button" disabled={action.busy} aria-current={selected === org.orgId ? "true" : undefined}
              onClick={() => setSelected(org.orgId)}>
              <span>{org.name}</span><small>{org.status === "archived" ? "已归档" : types[org.type]}</small>
            </button>
          </li>)}
        </ul>
        <button type="button" disabled={action.busy} onClick={() => void action.run(async () => {
          setStatus("");
          setPreview(null);
          setPreview(await taskApi.classImportPreview());
        })}>预览白名单班级</button>
        {preview && <div className="task-section">
          {preview.items.length ? <ul>
            {preview.items.map(item => <li key={item.name}>{item.name} · {item.matchedCount} 人已匹配，{item.unmatchedCount} 人待对账</li>)}
          </ul> : <p className="task-muted">白名单中没有可导入的班级</p>}
          {!!preview.conflicts.length && <p className="task-error">名称冲突：{preview.conflicts.join("、")}</p>}
          <button type="button" disabled={action.busy || !preview.items.length || !!preview.conflicts.length}
            onClick={() => void action.run(async () => {
              const result = await action.write<{ createdOrganizations: number; addedMembers: number }>("POST", "/organizations/import", {
                digest: preview.digest, expectedOrganizationRevision: preview.organizationRevision,
              });
              setPreview(null);
              setStatus(`已创建 ${result.createdOrganizations} 个班级，新增 ${result.addedMembers} 位学生成员。`);
              await reload();
            })}>导入已匹配班级成员</button>
        </div>}
      </section>
      <section className="task-panel">
        <h2>{organization?.name ?? "新建组织"}</h2>
        <OrganizationEditor key={organization ? organization.orgId + ":" + organization.revision : draftId}
          organization={organization} choices={directory.items} busy={action.busy} save={value => void action.run(async () => {
            const id = organization?.orgId ?? draftId;
            await action.write("PUT", "/organizations/" + id, { ...value, expectedRevision: organization?.revision ?? 0 });
            await reload();
            setSelected(id);
          })} />
        {organization?.status === "active" && <OrganizationMembers key={organization.orgId + ":" + directory.organizationRevision}
          organization={organization} changed={reload} />}
      </section>
    </div>}
  </main>;
}

function OrganizationMembers({ organization, changed }: { organization: Organization; changed: () => Promise<void> }) {
  const action = useTaskAction();
  const [page, setPage] = useState<MemberPage | null>(null);
  const [query, setQuery] = useState("");
  const [people, setPeople] = useState<DirectoryUser[]>([]);
  const [searched, setSearched] = useState(false);

  async function load() {
    setPage(await taskApi.organizationMembers(organization.orgId));
  }

  useEffect(() => { void action.run(load); }, [organization.orgId]);

  function changeMember(person: OrganizationMember | DirectoryUser, active: boolean) {
    if (!person.userGeneration || !page) return;
    void action.run(async () => {
      await action.write("PUT", "/organizations/" + organization.orgId + "/members/" + person.userId, {
        userGeneration: person.userGeneration, active, expectedOrganizationRevision: page.organizationRevision,
      });
      await changed();
    });
  }

  return <div className="task-section">
    <h3>成员</h3>
    <form className="task-inline" onSubmit={event => {
      event.preventDefault();
      if (!query.trim()) return;
      void action.run(async () => {
        setPeople((await taskApi.people(query.trim())).items);
        setSearched(true);
      });
    }}>
      <input aria-label="按全名或完整账号查找成员" placeholder="输入全名或完整账号" value={query}
        onChange={event => setQuery(event.target.value)} maxLength={64} required />
      <button type="submit" disabled={action.busy}>查找成员</button>
    </form>
    {searched && !people.length && <p className="task-muted">没有找到匹配的用户</p>}
    {!!people.length && <ul className="task-people">
      {people.map(person => <li key={person.userId}>
        <span>{person.displayName}<small>{person.accountHint}</small></span>
        <button type="button" disabled={action.busy || !page || page.items.some(item => item.userId === person.userId)}
          onClick={() => changeMember(person, true)}>添加到组织</button>
      </li>)}
    </ul>}
    {action.error && <p className="task-error" role="alert">{action.error} <button type="button" disabled={action.busy}
      onClick={() => void action.run(load)}>刷新成员</button></p>}
    {!!page?.items.length && <ul className="task-people">
      {page.items.map(person => <li key={person.userId}>
        <span>{person.displayName}</span>
        <button type="button" disabled={action.busy} onClick={() => changeMember(person, false)}>移出组织</button>
      </li>)}
    </ul>}
    {page && !page.items.length && <p className="task-muted">暂无成员</p>}
    {page?.nextAfterUserId && <button type="button" disabled={action.busy} onClick={() => void action.run(async () => {
      const next = await taskApi.organizationMembers(organization.orgId, page.nextAfterUserId!, page.organizationRevision);
      setPage({ ...next, items: [...page.items, ...next.items] });
    })}>加载更多成员</button>}
  </div>;
}
