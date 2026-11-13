import { useEffect, useState } from "react";
import type { KeyboardEvent } from "react";
import { DriveNavIcon } from "../home/DriveNavIcon";
import type { DriveNavIconKind } from "../home/DriveNavIcon";
import { WorkflowIcon } from "../home/WorkflowIcon";

import type { AuthIdentity, StudentFlowSummary } from "./authApi";
import { authApi } from "./authApi";
import { PasswordChangeButton, PhoneBindingButton } from "./SmsPasswordRecovery";
import { StudentObservations } from "./StudentObservations";
import type { StudentObservationSection } from "./StudentObservations";
import "./studentAccount.css";

type StudentAccountPageProps = {
  identity: AuthIdentity;
  onLogout: () => void;
  onOpenFlow: (flowId: string) => Promise<void>;
  onPasswordChanged: () => void;
};

type StudentSection = "flows" | StudentObservationSection;
const sections: { id: StudentSection; label: string; icon: DriveNavIconKind }[] = [
  { id: "flows", label: "我的流程", icon: "flow" },
  { id: "tasks", label: "任务表现", icon: "tasks" },
  { id: "learning", label: "学习表现分析", icon: "learning" },
  { id: "timeline", label: "个人时间线", icon: "timeline" },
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
    <main className="student-account-page student-workspace">
      <aside className="drive-sidebar student-account-sidebar">
        <div className="drive-logo"><span className="logo-mark">OA</span><strong>墨印学生中心</strong></div>
        <div className="drive-nav student-account-tabs" role="tablist" aria-label="学生中心导航" aria-orientation="vertical">
          {sections.map((section, index) => (
            <button key={section.id} type="button" role="tab" id={`student-tab-${section.id}`}
              className={activeSection === section.id ? "selected" : undefined}
              aria-selected={activeSection === section.id} aria-controls={`student-panel-${section.id}`}
              tabIndex={activeSection === section.id ? 0 : -1}
              onKeyDown={event => navigateTabs(event, index)} onClick={() => setActiveSection(section.id)}>
              <DriveNavIcon kind={section.icon} /><span>{section.label}</span>
            </button>
          ))}
        </div>
      </aside>
      <div className="student-account-workspace">
        <header className="student-account-header">
          <div className="student-account-tools">
            <div className="student-account-identity"><span>{identity.name}</span><small>{identity.studentNo}</small></div>
            <div className="student-account-actions"><PhoneBindingButton role="student" /><PasswordChangeButton role="student" onChanged={onPasswordChanged} /><button type="button" onClick={onLogout}>退出登录</button></div>
          </div>
        </header>
        <section className="student-account-main">
          <div className="student-account-heading">
            <p>个人账户</p>
            <h1>我的学生中心</h1>
            <span>处理填写流程，查看自己的学习记录。</span>
          </div>
          <div className="student-account-content student-account-panels">
            <section className="student-flows-panel" id="student-panel-flows" role="tabpanel"
              aria-labelledby="student-tab-flows" tabIndex={0} hidden={activeSection !== "flows"}>
              <div className="student-panel-heading">
                <h2>我的填写流程</h2>
                <p>这里展示所有包含你的已发布 OA 流程。</p>
              </div>
              {notice ? <p className="role-auth-error">{notice}</p> : null}
              <div className="student-flow-list-heading">
                <span>流程列表</span>
                <span>首次发布时间 · 从新到旧</span>
              </div>
              <div className="student-account-list">
                {flows.map((flow) => (
                  <button
                    type="button"
                    disabled={openingFlowId !== null}
                    key={flow.flowId}
                    onClick={() => void openFlow(flow.flowId)}
                  >
                    <span className="student-flow-icon"><WorkflowIcon name="flow" /></span>
                    <strong className="student-flow-name" title={flow.name}>{flow.name}</strong>
                    <span className="student-flow-time" title={`首次发布：${new Date(flow.publishedAt).toLocaleString("zh-CN")}`}>
                      <span>发布于</span>
                      <time dateTime={flow.publishedAt}>{new Date(flow.publishedAt).toLocaleString("zh-CN", { year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", hour12: false })}</time>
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
                  : flows.length === 0 && !notice ? <div className="student-account-empty">暂无可填写的 OA 流程</div> : null}
              </div>
            </section>
            <StudentObservations accountId={identity.id} activeSection={activeSection === "flows" ? null : activeSection} />
          </div>
        </section>
      </div>
    </main>
  );
}
