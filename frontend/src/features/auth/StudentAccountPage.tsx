import { useEffect, useState } from "react";
import type { KeyboardEvent } from "react";
import { DriveNavIcon } from "../home/DriveNavIcon";
import { TaskWorkspaceLink } from "../tasks/TaskWorkspaceLink";
import type { DriveNavIconKind } from "../home/DriveNavIcon";
import { WorkflowIcon } from "../home/WorkflowIcon";
import { WorkspaceSidebar, WorkspaceSidebarProvider, WorkspaceSidebarTrigger } from "../home/WorkspaceSidebar";
import { getSidebarTabIndex } from "../home/workspaceSidebarLogic";

import type { AuthIdentity, StudentFlowSummary } from "./authApi";
import { authApi } from "./authApi";
import { StudentAccountMenu } from "./StudentAccountMenu";
import { StudentObservations } from "./StudentObservations";
import { StudentMemory } from "./StudentMemory";
import type { StudentObservationSection } from "./StudentObservations";
import "./studentAccount.css";

type StudentAccountPageProps = {
  identity: AuthIdentity;
  onLogout: () => void;
  onOpenFlow: (flowId: string) => Promise<void>;
  onPasswordChanged: () => void;
};

type StudentSection = "flows" | "memory" | StudentObservationSection;
const sections: { id: StudentSection; label: string; icon: DriveNavIconKind }[] = [
  { id: "flows", label: "我的流程", icon: "flow" },
  { id: "tasks", label: "任务表现", icon: "tasks" },
  { id: "learning", label: "学习表现分析", icon: "learning" },
  { id: "timeline", label: "个人时间线", icon: "timeline" },
  { id: "memory", label: "我的记忆", icon: "memory" },
];

export function StudentAccountPage(props: StudentAccountPageProps) {
  return <StudentAccountContent key={props.identity.id} {...props} />;
}

function StudentAccountContent({ identity, onLogout, onOpenFlow, onPasswordChanged }: StudentAccountPageProps) {
  const [activeSection, setActiveSection] = useState<StudentSection>("flows");
  const [flows, setFlows] = useState<StudentFlowSummary[]>([]);
  const [notice, setNotice] = useState("");
  const [openingFlowId, setOpeningFlowId] = useState<string | null>(null);
  const [flowsLoading, setFlowsLoading] = useState(true);
  const [flowQuery, setFlowQuery] = useState("");
  const [flowFilter, setFlowFilter] = useState<"all" | "unfinished" | "completed">("all");
  const completedFlows = flows.filter(flow => flow.status === "completed").length;
  const visibleFlows = flows.filter(flow => flow.name.toLocaleLowerCase().includes(flowQuery.trim().toLocaleLowerCase())
    && (flowFilter === "all" || (flowFilter === "completed" ? flow.status === "completed" : flow.status !== "completed")));

  useEffect(() => {
    let cancelled = false;
    authApi.studentFlows().then(value => { if (!cancelled) setFlows(value); })
      .catch((reason: Error) => { if (!cancelled) setNotice(reason.message); })
      .finally(() => { if (!cancelled) setFlowsLoading(false); });
    return () => { cancelled = true; };
  }, []);

  const navigateTabs = (event: KeyboardEvent<HTMLButtonElement>, index: number) => {
    let next: number;
    switch (event.key) {
      case "ArrowDown": next = (index + 1) % sections.length; break;
      case "ArrowUp": next = (index - 1 + sections.length) % sections.length; break;
      case "Home": next = 0; break;
      case "End": next = sections.length - 1; break;
      default: return;
    }
    event.preventDefault();
    setActiveSection(sections[next].id);
    event.currentTarget.parentElement?.querySelector<HTMLButtonElement>(`#student-tab-${sections[next].id}`)?.focus();
  };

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
    <WorkspaceSidebarProvider scope="student" className="student-account-page student-workspace">
      <WorkspaceSidebar brandLabel="墨印" ariaLabel="学生中心导航" className="student-account-sidebar">
        <div className="drive-nav student-account-tabs" role="tablist" aria-label="学生中心导航" aria-orientation="vertical">
          {sections.map((section, index) => (
            <button key={section.id} type="button" role="tab" id={`student-tab-${section.id}`}
              aria-label={section.label} title={section.label}
              className={activeSection === section.id ? "selected" : undefined}
              aria-selected={activeSection === section.id} aria-controls={`student-panel-${section.id}`}
              tabIndex={getSidebarTabIndex(activeSection, section.id)}
              onKeyDown={event => navigateTabs(event, index)} onClick={() => setActiveSection(section.id)}>
              <DriveNavIcon kind={section.icon} /><span className="workspace-sidebar-label">{section.label}</span>
            </button>
          ))}
        </div>
        <TaskWorkspaceLink account="student" />
        <StudentAccountMenu identity={identity} onLogout={onLogout} onPasswordChanged={onPasswordChanged} />
      </WorkspaceSidebar>
      <div className="student-account-workspace">
        <section className="student-account-main">
          <div className="student-account-heading">
            <WorkspaceSidebarTrigger />
            <h1>{sections.find(section => section.id === activeSection)?.label}</h1>
          </div>
          {notice ? <p className="role-auth-error" role="alert">{notice}</p> : null}
          <div className="student-account-content student-account-panels">
            <section className="student-flows-panel" id="student-panel-flows" role="tabpanel"
              aria-labelledby="student-tab-flows" tabIndex={0} hidden={activeSection !== "flows"}>
              <div className="student-flows-toolbar">
                <div className="student-flows-filters" role="group" aria-label="筛选流程状态">
                  {([
                    { id: "all", label: "全部", count: flows.length },
                    { id: "unfinished", label: "未完成", count: flows.length - completedFlows },
                    { id: "completed", label: "已完成", count: completedFlows },
                  ] as const).map(filter => <button type="button" key={filter.id} aria-pressed={flowFilter === filter.id}
                    onClick={() => setFlowFilter(filter.id)}>{filter.label}<span>{flowsLoading ? "—" : filter.count}</span></button>)}
                </div>
                <label className="student-flows-search">
                  <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" aria-hidden="true"><circle cx="10.5" cy="10.5" r="6.5" /><path d="m16 16 4 4" /></svg>
                  <input type="search" aria-label="搜索流程" placeholder="搜索流程" value={flowQuery} onChange={event => setFlowQuery(event.target.value)} />
                </label>
              </div>
              <div className="student-account-list" aria-busy={flowsLoading}>
                {visibleFlows.map((flow) => (
                  <button
                    type="button"
                    disabled={openingFlowId !== null}
                    key={flow.flowId}
                    onClick={() => void openFlow(flow.flowId)}
                  >
                    <span className="student-flow-icon"><WorkflowIcon name="flow" /></span>
                    <span className="student-flow-info">
                      <strong className="student-flow-title">{flow.name}</strong>
                      <time className="student-flow-date" dateTime={flow.publishedAt} aria-label={`发布时间 ${new Date(flow.publishedAt).toLocaleString("zh-CN", { timeZone: "Asia/Shanghai" })}`}>
                        {new Date(flow.publishedAt).toLocaleString("zh-CN", { timeZone: "Asia/Shanghai", year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", hour12: false })}
                      </time>
                    </span>
                    <em className={`student-flow-status is-${flow.status}`}>
                      {openingFlowId === flow.flowId
                        ? "正在进入"
                        : flow.status === "completed"
                          ? "已完成"
                          : flow.status === "not_started"
                            ? "待开始"
                            : "进行中"}
                    </em>
                    <span className="student-flow-chevron"><WorkflowIcon name="chevron" /></span>
                  </button>
                ))}
                {flowsLoading ? <div className="student-account-empty" role="status">正在读取流程…</div>
                  : !visibleFlows.length && !notice ? <div className="student-account-empty">
                    {flows.length ? "没有匹配的流程" : "暂无流程"}
                    {flows.length > 0 ? <button type="button" onClick={() => { setFlowQuery(""); setFlowFilter("all"); }}>清除筛选</button> : null}
                  </div> : null}
              </div>
            </section>
            <StudentMemory hidden={activeSection !== "memory"} />
            <StudentObservations accountId={identity.id} activeSection={activeSection === "flows" || activeSection === "memory" ? null : activeSection} onOpenFlow={flowId => void openFlow(flowId)} opening={openingFlowId !== null} />
          </div>
        </section>
      </div>
    </WorkspaceSidebarProvider>
  );
}
