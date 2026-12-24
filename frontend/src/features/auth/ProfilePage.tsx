import { useState } from "react";
import type { AuthIdentity, AuthRole, SystemRole } from "./authApi";
import { PasswordChangeButton, PhoneSecurityPanel } from "./SmsPasswordRecovery";
import { ModelCardsAdminPage } from "../admin/ModelCardsAdminPage";

type Section = "personal" | "security" | "models";
type IconName = Section | "users" | "back" | "logout";

function ProfileIcon({ name }: { name: IconName }) {
  const paths: Record<IconName, string> = {
    users: "M16 7a4 4 0 1 1-8 0 4 4 0 0 1 8 0ZM4 21v-2a8 8 0 0 1 16 0v2M20 4a4 4 0 0 1 0 8",
    personal: "M16 7a4 4 0 1 1-8 0 4 4 0 0 1 8 0ZM4 21v-2a8 8 0 0 1 16 0v2Z",
    security: "M7 2h10v20H7ZM10 18h4",
    models: "M6 6h12v12H6ZM9 9h6v6H9ZM9 2v4m6-4v4M9 18v4m6-4v4M2 9h4m-4 6h4m12-6h4m-4 6h4",
    back: "M20 12H4m6-6-6 6 6 6",
    logout: "M10 3H3v18h7m5-14 5 5-5 5M8 12h12",
  };
  return <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d={paths[name]} /></svg>;
}

export function ProfilePage({ identity, accountType, systemRole = "user", onBack, onLogout, onPasswordChanged }: {
  identity: AuthIdentity;
  accountType: AuthRole;
  systemRole?: SystemRole;
  onBack: () => void;
  onLogout: () => Promise<void>;
  onPasswordChanged: () => void;
}) {
  const [section, setSection] = useState<Section>("personal");
  const [leaving, setLeaving] = useState(false);
  const [error, setError] = useState("");
  const isTeacher = accountType === "teacher";
  const admin = systemRole === "system_admin" || identity.role === "super_admin";
  const roleName = admin ? "系统管理员" : isTeacher ? "教师" : "学生";
  const accountLabel = isTeacher ? "工号" : "学号";
  const accountValue = isTeacher ? identity.employeeNo ?? "—" : identity.studentNo ?? "—";
  const initial = Array.from(identity.name.trim())[0] ?? "用";
  const items: { id: Section; label: string; description: string; icon: IconName }[] = [
    { id: "personal", label: "账户概览", description: "查看账号身份与基础信息。", icon: "personal" },
    { id: "security", label: "账户安全", description: "管理安全手机号与登录密码。", icon: "security" },
    ...(isTeacher ? [{ id: "models" as const, label: "大模型配置", description: "配置本人使用的模型连接与密钥。", icon: "models" as const }] : []),
  ];
  const selected = items.find(item => item.id === section) ?? items[0];
  const logout = async () => {
    setLeaving(true); setError("");
    try { await onLogout(); }
    catch (reason) { setError(reason instanceof Error ? reason.message : "退出失败，请重试"); setLeaving(false); }
  };
  return <div className="profile-page">
    <aside className="profile-sidebar">
      <button className="profile-brand" type="button" onClick={onBack} aria-label="墨印，返回工作台" title="返回工作台">
        <span className="profile-brand-logo"><img className="logo-mark" src="/moyin-logo-mark.png" alt="" /></span>
        <span><strong>墨印</strong><small>账户中心</small></span>
      </button>
      <div className="profile-sidebar-account">
        <span className="profile-avatar profile-avatar-sm" aria-hidden="true">{initial}</span>
        <div className="profile-sidebar-account-text">
          <strong>{identity.name}</strong>
          <span>{roleName} · {accountLabel} {accountValue}</span>
        </div>
      </div>
      <nav aria-label="账户中心导航">
        {items.map(item => <button type="button" key={item.id} aria-current={section === item.id ? "page" : undefined} onClick={() => setSection(item.id)}><ProfileIcon name={item.icon} /><span>{item.label}</span></button>)}
        {admin && <button type="button" onClick={() => window.location.assign("/admin/users")}><ProfileIcon name="users" /><span>系统管理中心</span></button>}
      </nav>
      <div className="profile-sidebar-bottom">
        <button className="profile-back-button" type="button" onClick={onBack}><ProfileIcon name="back" /><span>返回工作台</span></button>
        <button className="profile-logout" type="button" disabled={leaving} onClick={() => void logout()}><ProfileIcon name="logout" /><span>{leaving ? "正在退出…" : "退出登录"}</span></button>
        {error && <p role="alert">{error}</p>}
      </div>
    </aside>
    <section className="profile-content" aria-labelledby="profile-title">
      <header className="profile-banner">
        <div className="profile-banner-copy">
          <h1 id="profile-title">{selected.label}</h1>
          <p>{selected.description}</p>
        </div>
        <div className="profile-banner-meta">
          <span className="profile-banner-badge">{roleName}</span>
          <span className="profile-banner-account">{accountLabel} {accountValue}</span>
        </div>
      </header>
      {section === "personal" && <div className="profile-overview">
        <article className="profile-card profile-identity-card">
          <div className="profile-identity">
            <span className="profile-avatar" aria-hidden="true">{initial}</span>
            <div><strong>{identity.name}</strong><span className="profile-role">{roleName}</span></div>
          </div>
          <dl className="profile-facts">
            <div><dt>姓名</dt><dd>{identity.name}</dd></div>
            <div><dt>{accountLabel}</dt><dd>{accountValue}</dd></div>
            <div><dt>账号类型</dt><dd>{isTeacher ? "教师账号" : "学生账号"}</dd></div>
            <div><dt>登录状态</dt><dd><span className="profile-status"><span className="profile-status-dot" aria-hidden="true" />已登录</span></dd></div>
          </dl>
        </article>
        <article className="profile-card profile-security-summary">
          <span className="profile-security-icon"><ProfileIcon name="security" /></span>
          <h2>账户安全</h2>
          <p>绑定安全手机号后可通过短信找回密码；修改密码会使其它登录设备退出。</p>
          <button className="primary-action" type="button" onClick={() => setSection("security")}>查看安全设置</button>
        </article>
      </div>}
      {section === "security" && <article className="profile-card profile-security-panel">
        <div className="profile-section-heading"><h2>账户安全</h2><p>安全手机号用于短信验证与密码找回；更换密码后需要重新登录。</p></div>
        <section className="profile-security-setting">
          <div><h3>安全手机号</h3><p>绑定后可通过短信验证找回密码，也可用于敏感操作验证。</p></div>
          <PhoneSecurityPanel role={accountType} />
        </section>
        <section className="profile-security-setting">
          <div><h3>登录密码</h3><p>通过安全手机号验证后修改密码；修改成功后所有登录设备都会退出。</p></div>
          <PasswordChangeButton role={accountType} onChanged={onPasswordChanged} />
        </section>
      </article>}
      {section === "models" && isTeacher && <div className="profile-embedded">
        <ModelCardsAdminPage identity={identity} onBack={() => setSection("personal")} embedded />
      </div>}
    </section>
  </div>;
}
