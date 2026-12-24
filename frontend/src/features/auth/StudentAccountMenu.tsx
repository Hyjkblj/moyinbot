import { useEffect, useId, useLayoutEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { useWorkspaceSidebar } from "../home/WorkspaceSidebar";
import type { AuthIdentity } from "./authApi";
import { PasswordChangeButton, PhoneBindingButton } from "./SmsPasswordRecovery";
import "./studentAccountMenu.css";

export function StudentAccountMenu({ identity, onLogout, onPasswordChanged, onProfile }: {
  identity: AuthIdentity;
  onLogout: () => void;
  onPasswordChanged: () => void;
  onProfile?: () => void;
}) {
  const { collapsed, resizing, isMobile, mobileOpen, closeMobile, panelId } = useWorkspaceSidebar();
  const [open, setOpen] = useState(false);
  const [position, setPosition] = useState({ left: 0, top: 0 });
  const trigger = useRef<HTMLButtonElement>(null);
  const menu = useRef<HTMLDivElement>(null);
  const menuId = useId();
  const name = identity.name.trim() || "学生";
  const initial = Array.from(name)[0];
  const restoreFocus = () => {
    if (isMobile && !mobileOpen) closeMobile();
    else requestAnimationFrame(() => trigger.current?.focus());
  };

  useEffect(() => { setOpen(false); }, [collapsed, mobileOpen, resizing]);
  useLayoutEffect(() => {
    if (!open) return;
    const update = () => {
      const anchor = trigger.current?.getBoundingClientRect();
      const popup = menu.current;
      if (!anchor || !popup) return;
      const fitsRight = anchor.right + 12 + popup.offsetWidth <= window.innerWidth - 12;
      setPosition({
        left: fitsRight ? anchor.right + 12 : Math.max(12, Math.min(anchor.left, window.innerWidth - popup.offsetWidth - 12)),
        top: Math.max(12, Math.min(fitsRight ? anchor.bottom - popup.offsetHeight : anchor.top - popup.offsetHeight - 8, window.innerHeight - popup.offsetHeight - 12)),
      });
    };
    update();
    const focus = requestAnimationFrame(() => menu.current?.querySelector<HTMLButtonElement>('[role="menuitem"]')?.focus());
    const dismiss = (event: PointerEvent) => {
      const target = event.target as Node;
      if (!menu.current?.contains(target) && !trigger.current?.contains(target)) setOpen(false);
    };
    document.addEventListener("pointerdown", dismiss);
    window.addEventListener("resize", update);
    window.addEventListener("scroll", update, true);
    return () => {
      cancelAnimationFrame(focus);
      document.removeEventListener("pointerdown", dismiss);
      window.removeEventListener("resize", update);
      window.removeEventListener("scroll", update, true);
    };
  }, [open]);

  const select = (action: () => void) => {
    setOpen(false);
    if (isMobile) closeMobile(false);
    action();
  };
  return <div className="student-sidebar-account">
    <button ref={trigger} type="button" className="student-account-trigger" aria-label={`${name}，账户菜单`}
      aria-haspopup="menu" aria-expanded={open} aria-controls={menuId} title={`${name}${identity.studentNo ? ` · ${identity.studentNo}` : ""}`}
      onClick={() => setOpen(value => !value)} onKeyDown={event => {
        if (event.key === "ArrowUp" || event.key === "ArrowDown") { event.preventDefault(); setOpen(true); }
      }}>
      <span className="student-account-avatar" aria-hidden="true">{initial}</span>
      <span className="workspace-sidebar-label student-account-summary"><strong>{name}</strong><small>{identity.studentNo}</small></span>
      <AccountMenuIcon kind="chevron" className="student-account-chevron" />
    </button>
    {createPortal(<div ref={menu} id={menuId} className="student-account-popover" hidden={!open}
      role="menu" aria-label="学生账户" data-sidebar-owner={panelId} style={position}
      onBlur={event => {
        if (event.relatedTarget && !event.currentTarget.contains(event.relatedTarget as Node) && !trigger.current?.contains(event.relatedTarget as Node)) setOpen(false);
      }}
      onKeyDown={event => {
        if (!event.currentTarget.contains(event.target as Node)) return;
        if (event.key === "Escape") { event.preventDefault(); event.stopPropagation(); setOpen(false); restoreFocus(); return; }
        const items = Array.from(event.currentTarget.querySelectorAll<HTMLButtonElement>('[role="menuitem"]'));
        const index = items.indexOf(document.activeElement as HTMLButtonElement);
        const next = event.key === "ArrowDown" ? (index + 1) % items.length : event.key === "ArrowUp" ? (index - 1 + items.length) % items.length
          : event.key === "Home" ? 0 : event.key === "End" ? items.length - 1 : -1;
        if (next >= 0) { event.preventDefault(); items[next]?.focus(); }
      }}>
      <div className="student-account-popover-identity" role="presentation">
        <span className="student-account-avatar" aria-hidden="true">{initial}</span>
        <div><strong>{name}</strong><small>{identity.studentNo}</small></div>
      </div>
      <div className="student-account-menu-group" role="group" aria-label="账户">
        {onProfile && <button type="button" role="menuitem" onClick={() => select(onProfile)}>
          <AccountMenuIcon kind="user" /><span>个人资料</span>
        </button>}
        <PhoneBindingButton role="student" onClose={restoreFocus} renderTrigger={show => <button type="button" role="menuitem" onClick={() => select(show)}>
          <AccountMenuIcon kind="phone" /><span>安全手机号</span>
        </button>} />
        <PasswordChangeButton role="student" onChanged={onPasswordChanged} onClose={restoreFocus} renderTrigger={show => <button type="button" role="menuitem" onClick={() => select(show)}>
          <AccountMenuIcon kind="lock" /><span>修改密码</span>
        </button>} />
      </div>
      <div className="student-account-menu-group" role="group" aria-label="登录管理">
        <button type="button" role="menuitem" className="student-account-logout" onClick={() => select(onLogout)}>
          <AccountMenuIcon kind="logout" /><span>退出登录</span>
        </button>
      </div>
    </div>, document.body)}
  </div>;
}

function AccountMenuIcon({ kind, className }: { kind: "phone" | "lock" | "logout" | "user" | "chevron"; className?: string }) {
  const paths = {
    phone: "M7 3h10v18H7zM10 17h4",
    lock: "M6 10h12v11H6zM8 10V7a4 4 0 0 1 8 0v3M12 14v3",
    logout: "M10 4H4v16h6M9 12h12m-4-4 4 4-4 4",
    user: "M16 7a4 4 0 1 1-8 0 4 4 0 0 1 8 0ZM4 21v-2a8 8 0 0 1 16 0v2",
    chevron: "m9 6 6 6-6 6",
  };
  return <svg className={className} width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d={paths[kind]} /></svg>;
}
