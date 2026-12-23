import { useEffect, useState } from "react";

import { AuditScriptManagementPanel } from "../academic-flow/AuditScriptManagementPanel";
import { authApi, AuthApiError, type AccountSession, type AuthIdentity } from "../auth/authApi";
import { DatabaseAdminPage } from "./DatabaseAdminPage";
import { TeacherInvitationsAdminPage } from "./TeacherInvitationsAdminPage";
import { UserAdminPage } from "./UserAdminPage";

const sections = {
  users: { title: "用户管理", path: "/admin/users", capability: "account.manage" },
  database: { title: "数据库管理", path: "/admin/database", capability: "database.manage" },
  invitations: { title: "教师邀请", path: "/admin/teacher-invitations", capability: "account.manage" },
  scripts: { title: "审核脚本", path: "/admin/audit-scripts", capability: "account.manage" },
} as const;

export type AdminSection = keyof typeof sections;

export function SystemAdminCenter({ identity, section, onBack, onLogout }: {
  identity: AuthIdentity;
  section: AdminSection;
  onBack: () => void;
  onLogout: () => Promise<void>;
}) {
  const [session, setSession] = useState<AccountSession | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const [leaving, setLeaving] = useState(false);
  const [logoutError, setLogoutError] = useState("");

  useEffect(() => {
    const controller = new AbortController();
    void authApi.currentAccount(controller.signal).then(account => {
      if (!controller.signal.aborted) setSession(account);
    }).catch(reason => {
      if (controller.signal.aborted) return;
      setProblem(reason instanceof AuthApiError && [401, 409].includes(reason.status)
        ? "请重新登录以确认当前账号"
        : "暂时无法核验管理权限");
    });
    return () => controller.abort();
  }, []);

  const activeSection = sections[section];
  const verified = session?.accountType === "teacher" && session?.id === identity.id
    && session.systemRole === "system_admin" && session.capabilities.includes(activeSection.capability);
  const reauthenticate = "/login?next=" + encodeURIComponent(activeSection.path);
  if (!verified) {
    return <main className="database-admin-denied">
      <h1>系统管理中心</h1>
      {session || problem ? <>
        <p>{problem ?? "请使用系统管理员账号和密码登录"}</p>
        <a href={reauthenticate}>重新登录</a>
        <button onClick={onBack} type="button">返回工作台</button>
      </> : <p role="status">正在核验管理权限…</p>}
    </main>;
  }

  async function logout() {
    setLeaving(true);
    setLogoutError("");
    try {
      await onLogout();
    } catch (reason) {
      setLogoutError(reason instanceof Error ? reason.message : "退出失败，请重试");
      setLeaving(false);
    }
  }

  return <div className="profile-page">
    <aside className="profile-sidebar">
      <button className="profile-brand" onClick={onBack} type="button">
        <span><strong>墨印</strong><small>系统管理中心</small></span>
      </button>
      <nav aria-label="系统管理导航">
        {Object.entries(sections).map(([key, entry]) => (
          <button aria-current={key === section ? "page" : undefined}
            key={key} onClick={() => window.location.assign(entry.path)} type="button">{entry.title}</button>
        ))}
        <button onClick={onBack} type="button">返回工作台</button>
      </nav>
      <div className="profile-sidebar-bottom">
        <button className="profile-logout" disabled={leaving} onClick={() => void logout()} type="button">退出登录</button>
        {logoutError && <p role="alert">{logoutError}</p>}
      </div>
    </aside>
    <section className="profile-content" aria-label={activeSection.title}>
      {section !== "database" && <header className="profile-banner">
        <div><h1>{activeSection.title}</h1></div>
        <span className="profile-banner-badge">系统管理员</span>
      </header>}
      <div className="profile-embedded">
        {section === "users" && <UserAdminPage />}
        {section === "database" && <DatabaseAdminPage identity={identity} onBack={onBack} />}
        {section === "invitations" && <TeacherInvitationsAdminPage identity={identity} onBack={onBack} />}
        {section === "scripts" && <AuditScriptManagementPanel />}
      </div>
    </section>
  </div>;
}
