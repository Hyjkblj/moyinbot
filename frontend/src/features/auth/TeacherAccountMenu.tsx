import type { AuthIdentity } from "./authApi";

/**
 * 教师端侧栏底部的账户入口。
 *
 * 外观与学生端 StudentAccountMenu 的触发器一致（头像 + 姓名 + 编号 + 箭头，
 * 68px），但行为不变：点击仍然直接跳转个人中心（onProfile），不弹出菜单。
 */
export function TeacherAccountMenu({ identity, onProfile }: {
  identity: AuthIdentity;
  onProfile: () => void;
}) {
  const name = identity.name.trim() || "教师";
  const initial = Array.from(name)[0] ?? "教";
  const employeeNo = identity.employeeNo?.trim() ?? "";
  return <div className="student-sidebar-account">
    <button type="button" className="student-account-trigger" aria-label={`${name}，个人中心`}
      title={`${name}${employeeNo ? ` · ${employeeNo}` : ""}`} onClick={onProfile}>
      <span className="student-account-avatar" aria-hidden="true">{initial}</span>
      <span className="workspace-sidebar-label student-account-summary">
        <strong>{name}</strong>
        {employeeNo ? <small>{employeeNo}</small> : null}
      </span>
      <svg className="student-account-chevron" viewBox="0 0 20 20" fill="none" aria-hidden="true">
        <path d="m7.5 4.5 5.5 5.5-5.5 5.5" />
      </svg>
    </button>
  </div>;
}
