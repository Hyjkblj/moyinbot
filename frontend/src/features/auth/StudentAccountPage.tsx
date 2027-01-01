import { useEffect, useRef, useState } from "react";
import { Reorder } from "motion/react";
import { Skeleton } from "../../components/ui/Skeleton";
import { WorkflowIcon } from "../home/WorkflowIcon";
import { WorkspaceSidebarTrigger } from "../home/WorkspaceSidebar";

import type { AuthIdentity, StudentFlowSummary } from "./authApi";
import { authApi } from "./authApi";
import { StudentFlowRow } from "./StudentFlowRow";
import { StudentMemory } from "./StudentMemory";
import { StudentObservations } from "./StudentObservations";
import type { StudentObservationSection } from "./StudentObservations";
import "./studentAccount.css";

type StudentAccountPageProps = {
  identity: AuthIdentity;
  section: "flows" | "memory";
  onOpenFlow: (flowId: string) => Promise<void>;
};

type StatusFilter = "all" | "unfinished" | "completed";
type SortMode = "manual" | "newest" | "oldest" | "name";

const STATUS_OPTIONS: { value: StatusFilter; label: string }[] = [
  { value: "all", label: "全部流程" },
  { value: "unfinished", label: "未完成" },
  { value: "completed", label: "已完成" },
];

const SORT_OPTIONS: { value: SortMode; label: string }[] = [
  { value: "manual", label: "手动排序" },
  { value: "newest", label: "最新发布" },
  { value: "oldest", label: "最早发布" },
  { value: "name", label: "名称" },
];

export function StudentAccountPage(props: StudentAccountPageProps) {
  return <StudentAccountContent key={`${props.identity.userId ?? props.identity.id}:${props.identity.userGeneration ?? "legacy"}`} {...props} />;
}

function StudentAccountContent({ identity, section: activeSection, onOpenFlow }: StudentAccountPageProps) {
  const [flows, setFlows] = useState<StudentFlowSummary[]>([]);
  const [notice, setNotice] = useState("");
  const [openingFlowId, setOpeningFlowId] = useState<string | null>(null);
  const [flowsLoading, setFlowsLoading] = useState(true);
  const [flowQuery, setFlowQuery] = useState("");
  const [flowFilter, setFlowFilter] = useState<StatusFilter>("all");
  const [flowSort, setFlowSort] = useState<SortMode>("manual");
  const [openListMenu, setOpenListMenu] = useState<"status" | "sort" | null>(null);
  const subjectKey = `${identity.userId ?? identity.id}:${identity.userGeneration ?? "legacy"}`;
  const [memoryTab, setMemoryTab] = useState<"memory" | StudentObservationSection>("memory");
  const orderKey = `user-flow-order:${subjectKey}`;
  const [flowOrder, setFlowOrder] = useState<string[]>(() => {
    try {
      const saved: unknown = JSON.parse(localStorage.getItem(orderKey) ?? "[]");
      return Array.isArray(saved) ? [...new Set(saved.filter((id): id is string => typeof id === "string"))] : [];
    } catch { return []; }
  });
  const listRef = useRef<HTMLDivElement>(null);
  const [sorting, setSorting] = useState(false);
  const [sortAnnouncement, setSortAnnouncement] = useState("");
  const byId = new Map(flows.map(flow => [flow.flowId, flow]));
  const orderedIds = [...flowOrder.filter(id => byId.has(id)), ...flows.filter(flow => !flowOrder.includes(flow.flowId)).map(flow => flow.flowId)];
  const sortedFlows = orderedIds.map(id => byId.get(id)!).sort((left, right) => {
    if (flowSort === "newest") return right.publishedAt.localeCompare(left.publishedAt);
    if (flowSort === "oldest") return left.publishedAt.localeCompare(right.publishedAt);
    if (flowSort === "name") return left.name.localeCompare(right.name, "zh-CN");
    return 0;
  });
  const visibleFlows = sortedFlows.filter(flow => flow.name.toLocaleLowerCase().includes(flowQuery.trim().toLocaleLowerCase())
    && (flowFilter === "all" || (flowFilter === "completed" ? flow.status === "completed" : flow.status !== "completed")));
  const reorderVisible = (next: string[]) => {
    if (flowSort !== "manual" || openingFlowId !== null || flowsLoading) return;
    const visibleIds = new Set(visibleFlows.map(flow => flow.flowId));
    if (next.length !== visibleIds.size || new Set(next).size !== next.length || next.some(id => !visibleIds.has(id))) return;
    let index = 0;
    setFlowOrder(orderedIds.map(id => visibleIds.has(id) ? next[index++] : id));
  };
  useEffect(() => {
    if (sorting) return;
    try { localStorage.setItem(orderKey, JSON.stringify(flowOrder)); } catch { /* Ordering still works without storage. */ }
  }, [flowOrder, orderKey, sorting]);

  useEffect(() => {
    if (activeSection !== "flows") return;
    let cancelled = false;
    setFlowsLoading(true);
    setNotice("");
    authApi.workspaceFlows().then(value => { if (!cancelled) setFlows(value); })
      .catch((reason: Error) => { if (!cancelled) setNotice(reason.message); })
      .finally(() => { if (!cancelled) setFlowsLoading(false); });
    return () => { cancelled = true; };
  }, [activeSection]);

  const openFlow = async (flowId: string) => {
    setNotice("");
    setOpeningFlowId(flowId);
    try {
      await onOpenFlow(flowId);
    } catch (reason) {
      setNotice(reason instanceof Error ? reason.message : "进入流程失败");
    } finally {
      setOpeningFlowId(null);
    }
  };

  const resetFilters = () => { setFlowQuery(""); setFlowFilter("all"); setFlowSort("manual"); };

  if (activeSection === "flows") {
    return <section className="drive-main">
      <header className="drive-topbar">
        <WorkspaceSidebarTrigger />
        <label className="drive-search">
          <WorkflowIcon name="search" />
          <input type="search" aria-label="搜索我办理的流程" placeholder="搜索我办理的流程" value={flowQuery} onChange={event => setFlowQuery(event.target.value)} />
        </label>
      </header>
      <section className="drive-panel academic-flow-panel" aria-label="我办理的流程">
        <div className="drive-breadcrumb"><strong>我办理的</strong></div>
        <div className="drive-tools workflow-page-tools">
          <div className="workflow-list-controls" aria-label="流程筛选和排序">
            <div className="workflow-control-field">
              <span>状态</span>
              <div className={`workflow-menu${openListMenu === "status" ? " is-open" : ""}`}>
                <button aria-expanded={openListMenu === "status"} aria-haspopup="listbox" className="workflow-menu-trigger" type="button" onClick={() => setOpenListMenu(current => current === "status" ? null : "status")}>
                  {STATUS_OPTIONS.find(option => option.value === flowFilter)?.label}<WorkflowIcon name="chevron" />
                </button>
                {openListMenu === "status" ? <div className="workflow-menu-popover" role="listbox" aria-label="状态">
                  {STATUS_OPTIONS.map(option => <button className={option.value === flowFilter ? "is-selected" : ""} key={option.value} role="option" aria-selected={option.value === flowFilter} type="button" onClick={() => { setFlowFilter(option.value); setOpenListMenu(null); }}>{option.label}{option.value === flowFilter ? <WorkflowIcon name="check" /> : null}</button>)}
                </div> : null}
              </div>
            </div>
            <div className="workflow-control-field">
              <span>排序</span>
              <div className={`workflow-menu${openListMenu === "sort" ? " is-open" : ""}`}>
                <button aria-expanded={openListMenu === "sort"} aria-haspopup="listbox" className="workflow-menu-trigger" type="button" onClick={() => setOpenListMenu(current => current === "sort" ? null : "sort")}>
                  {SORT_OPTIONS.find(option => option.value === flowSort)?.label}<WorkflowIcon name="chevron" />
                </button>
                {openListMenu === "sort" ? <div className="workflow-menu-popover" role="listbox" aria-label="排序">
                  {SORT_OPTIONS.map(option => <button className={option.value === flowSort ? "is-selected" : ""} key={option.value} role="option" aria-selected={option.value === flowSort} type="button" onClick={() => { setFlowSort(option.value); setOpenListMenu(null); }}>{option.label}{option.value === flowSort ? <WorkflowIcon name="check" /> : null}</button>)}
                </div> : null}
              </div>
            </div>
            {(flowFilter !== "all" || flowSort !== "manual" || flowQuery) ? <button className="workflow-clear-filters" type="button" onClick={resetFilters}>重置</button> : null}
          </div>
        </div>
        {notice ? <p className="workflow-page-error" role="alert">{notice}</p> : null}
        <span className="sr-only" role="status" aria-live="polite">{sortAnnouncement}</span>
        <Reorder.Group as="div" axis="y" ref={listRef} role="list"
          className="academic-flow-groups"
          aria-label="我办理的流程列表" aria-busy={flowsLoading}
          values={visibleFlows.map(flow => flow.flowId)} onReorder={reorderVisible}>
          {visibleFlows.map((flow, index) => (
            <StudentFlowRow key={flow.flowId} flow={flow} bounds={listRef}
              opening={openingFlowId === flow.flowId} disabled={openingFlowId !== null} canDrag={flowSort === "manual"}
              onDraggingChange={setSorting} onOpen={() => void openFlow(flow.flowId)}
              onMove={direction => {
                const target = index + direction;
                if (target < 0 || target >= visibleFlows.length) return;
                const next = visibleFlows.map(item => item.flowId);
                [next[index], next[target]] = [next[target], next[index]];
                reorderVisible(next);
                setSortAnnouncement(`${flow.name}已移至第 ${target + 1} 项`);
              }} />
          ))}
          {flowsLoading ? <>
            <span className="sr-only" role="status">正在读取流程…</span>
            {[0, 1, 2].map(index => (
              <div className="student-flow-skeleton-row" key={index} aria-hidden="true">
                <Skeleton className="student-flow-skeleton-grip" />
                <Skeleton className="student-flow-skeleton-icon" />
                <div className="student-flow-info">
                  <Skeleton className={`student-flow-skeleton-title${index === 1 ? " is-long" : ""}`} />
                  <Skeleton className="student-flow-skeleton-date" />
                </div>
                <Skeleton className="student-flow-skeleton-status" />
                <Skeleton className="student-flow-chevron student-flow-skeleton-arrow" />
              </div>
            ))}
          </>
            : !visibleFlows.length && !notice ? <div className="student-account-empty">
              {flows.length ? "没有匹配的流程" : "暂无流程"}
              {flows.length > 0 ? <button type="button" onClick={resetFilters}>清除筛选</button> : null}
            </div> : null}
        </Reorder.Group>
      </section>
    </section>;
  }

  return <div className="student-account-workspace">
    <section className="student-account-main">
      <div className="student-account-heading">
        <WorkspaceSidebarTrigger />
        <h1>我的记忆</h1>
      </div>
      {notice ? <p className="role-auth-error" role="alert">{notice}</p> : null}
      <div className="personal-observation-tabs" role="tablist" aria-label="个人记录">
        {([['memory', '记忆图谱'], ['tasks', '任务表现'], ['learning', '学习表现'], ['timeline', '个人时间线']] as const).map(([key, label]) =>
          <button key={key} type="button" role="tab" id={`student-tab-${key}`} aria-selected={memoryTab === key}
            aria-controls={`student-panel-${key}`} onClick={() => setMemoryTab(key)}>{label}</button>)}
      </div>
      <div className="student-account-content student-account-panels">
        <div id="student-panel-memory" role="tabpanel" aria-labelledby="student-tab-memory" hidden={memoryTab !== "memory"}>
          <StudentMemory hidden={memoryTab !== "memory"} />
        </div>
        {memoryTab !== "memory" && <StudentObservations accountId={subjectKey} activeSection={memoryTab}
          onOpenFlow={flowId => { void openFlow(flowId); }} opening={Boolean(openingFlowId)} />}
      </div>
    </section>
  </div>;
}
