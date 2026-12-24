import { useEffect, useRef, useState, type ReactNode } from "react";
import { Reorder } from "motion/react";
import { Skeleton } from "../../components/ui/Skeleton";
import { WorkflowIcon } from "../home/WorkflowIcon";
import { WorkspaceSidebarTrigger } from "../home/WorkspaceSidebar";

import type { AuthIdentity, StudentFlowSummary } from "./authApi";
import { authApi } from "./authApi";
import { StudentFlowRow } from "./StudentFlowRow";
import { StudentMemory } from "./StudentMemory";
import "./studentAccount.css";

type StudentAccountPageProps = {
  identity: AuthIdentity;
  section: "flows" | "memory";
  onOpenFlow: (flowId: string) => Promise<void>;
  flowTabs?: ReactNode;
};

export function StudentAccountPage(props: StudentAccountPageProps) {
  return <StudentAccountContent key={props.identity.id} {...props} />;
}

function StudentAccountContent({ identity, section: activeSection, onOpenFlow, flowTabs }: StudentAccountPageProps) {
  const [flows, setFlows] = useState<StudentFlowSummary[]>([]);
  const [notice, setNotice] = useState("");
  const [openingFlowId, setOpeningFlowId] = useState<string | null>(null);
  const [flowsLoading, setFlowsLoading] = useState(true);
  const [flowQuery, setFlowQuery] = useState("");
  const [flowFilter, setFlowFilter] = useState<"all" | "unfinished" | "completed">("all");
  const orderKey = `student-flow-order:${identity.id}`;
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
  const completedFlows = flows.filter(flow => flow.status === "completed").length;
  const visibleFlows = orderedIds.map(id => byId.get(id)!).filter(flow => flow.name.toLocaleLowerCase().includes(flowQuery.trim().toLocaleLowerCase())
    && (flowFilter === "all" || (flowFilter === "completed" ? flow.status === "completed" : flow.status !== "completed")));
  const reorderVisible = (next: string[]) => {
    if (openingFlowId !== null || flowsLoading) return;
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

  return (
      <div className={`student-account-workspace${activeSection === "flows" ? " drive-main student-flows-workspace" : ""}`}>
        <section className="student-account-main">
          {activeSection === "flows" ? <header className="drive-topbar">
            <WorkspaceSidebarTrigger />
            <label className="drive-search">
              <WorkflowIcon name="search" />
              <input type="search" aria-label="搜索我的流程" placeholder="搜索我的流程" value={flowQuery} onChange={event => setFlowQuery(event.target.value)} />
            </label>
          </header> : <div className="student-account-heading">
            <WorkspaceSidebarTrigger />
            <h1>我的记忆</h1>
          </div>}
          {activeSection === "flows" && flowTabs ? <div className="workspace-flow-tabs-row">{flowTabs}</div> : null}
          {notice ? <p className="role-auth-error" role="alert">{notice}</p> : null}
          <div className="student-account-content student-account-panels">
            <section className="student-flows-panel drive-panel academic-flow-panel" id="student-panel-flows"
              aria-label="我的流程" tabIndex={0} hidden={activeSection !== "flows"}>
              <div className="drive-breadcrumb"><strong>我的流程</strong></div>
              <div className="drive-tools workflow-page-tools student-flows-toolbar">
                <div className="student-flows-filters" role="group" aria-label="筛选流程状态">
                  {([
                    { id: "all", label: "全部", count: flows.length },
                    { id: "unfinished", label: "未完成", count: flows.length - completedFlows },
                    { id: "completed", label: "已完成", count: completedFlows },
                  ] as const).map(filter => <button type="button" key={filter.id} aria-pressed={flowFilter === filter.id}
                    onClick={() => setFlowFilter(filter.id)}>{filter.label}<span>{flowsLoading ? "—" : filter.count}</span></button>)}
                </div>
              </div>
              <span className="sr-only" role="status" aria-live="polite">{sortAnnouncement}</span>
              <Reorder.Group as="div" axis="y" ref={listRef} role="list"
                className="student-account-list academic-flow-groups"
                aria-label="我的流程列表" aria-busy={flowsLoading}
                values={visibleFlows.map(flow => flow.flowId)} onReorder={reorderVisible}>
                {visibleFlows.map((flow, index) => (
                  <StudentFlowRow key={flow.flowId} flow={flow} bounds={listRef}
                    opening={openingFlowId === flow.flowId} disabled={openingFlowId !== null}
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
                    {flows.length > 0 ? <button type="button" onClick={() => { setFlowQuery(""); setFlowFilter("all"); }}>清除筛选</button> : null}
                  </div> : null}
              </Reorder.Group>
            </section>
            {activeSection === "memory" && <StudentMemory hidden={false} />}
          </div>
        </section>
      </div>
  );
}
