import { createContext, useCallback, useContext, useEffect, useId, useRef, useState } from "react";
import type { ButtonHTMLAttributes, CSSProperties, ReactNode } from "react";
import { TeacherAccountMenu } from "../auth/TeacherAccountMenu";
import { TaskWorkspaceLink } from "../tasks/TaskWorkspaceLink";
import type { AuthIdentity } from "../auth/authApi";
import { DriveNavIcon } from "./DriveNavIcon";
import { PersonalDriveUploadButton } from "./PersonalDriveUploadButton";
import { SidebarActionIcon } from "./SidebarActionIcon";
import { resolveSidebarItemState } from "./workspaceSidebarLogic";

type SidebarScope = "student" | "teacher";
type SidebarContextValue = {
  collapsed: boolean;
  mobileOpen: boolean;
  isMobile: boolean;
  panelId: string;
  width: number;
  resizing: boolean;
  setWidth: (width: number) => void;
  setResizing: (resizing: boolean) => void;
  closeMobile: (restoreFocus?: boolean) => void;
  openMobile: () => void;
  toggleCollapsed: () => void;
  registerPanel: (element: HTMLElement | null) => void;
  registerTrigger: (element: HTMLButtonElement | null) => void;
};

const SidebarContext = createContext<SidebarContextValue | null>(null);
/**
 * Both rails open at this width, so teacher and student match by default.
 *
 * 220 is the clamp floor, not a value picked for looks: the student rail had
 * been dragged all the way left, and this pins that as the shared default.
 */
const DEFAULT_SIDEBAR_WIDTH = 220;

const clampWidth = (width: number) => Math.max(220, Math.min(420, width));

function readWidth(scope: SidebarScope) {
  try {
    const saved = Number(window.localStorage.getItem(`moyin-sidebar-width:${scope}`));
    return saved > 0 && Number.isFinite(saved) ? clampWidth(saved) : DEFAULT_SIDEBAR_WIDTH;
  } catch { return DEFAULT_SIDEBAR_WIDTH; }
}

function readCollapsed(scope: SidebarScope) {
  if (typeof window === "undefined") return false;
  try { return window.localStorage.getItem(`moyin-sidebar-collapsed:${scope}`) === "true"; }
  catch { return false; }
}

export function WorkspaceSidebarProvider({ children, className, scope }: {
  children: ReactNode;
  className: string;
  scope: SidebarScope;
}) {
  const panelId = useId();
  const [collapsed, setCollapsed] = useState(() => readCollapsed(scope));
  const [width, setWidth] = useState(() => readWidth(scope));
  const [resizing, setResizing] = useState(false);
  const [mobileOpen, setMobileOpen] = useState(false);
  const [isMobile, setIsMobile] = useState(() => typeof window !== "undefined" && window.matchMedia("(max-width: 760px)").matches);
  const panel = useRef<HTMLElement | null>(null);
  const trigger = useRef<HTMLButtonElement | null>(null);

  const registerPanel = useCallback((element: HTMLElement | null) => { panel.current = element; }, []);
  const registerTrigger = useCallback((element: HTMLButtonElement | null) => { trigger.current = element; }, []);
  const closeMobile = useCallback((restoreFocus = true) => {
    setMobileOpen(false);
    if (restoreFocus) requestAnimationFrame(() => trigger.current?.focus());
  }, []);
  const openMobile = useCallback(() => setMobileOpen(true), []);
  const toggleCollapsed = useCallback(() => {
    // Expanding returns to the default width instead of reusing whatever the
    // rail was dragged to. Collapsing keeps the current width untouched.
    if (collapsed) setWidth(DEFAULT_SIDEBAR_WIDTH);
    setCollapsed(!collapsed);
  }, [collapsed]);

  useEffect(() => {
    if (resizing) return;
    try { window.localStorage.setItem(`moyin-sidebar-width:${scope}`, String(width)); }
    catch { /* Resizing remains available without browser storage. */ }
  }, [resizing, scope, width]);

  useEffect(() => {
    const media = window.matchMedia("(max-width: 760px)");
    const onChange = (event: MediaQueryListEvent) => {
      setIsMobile(event.matches);
      if (!event.matches) {
        setMobileOpen(false);
        if (panel.current?.contains(document.activeElement)) requestAnimationFrame(() => {
          panel.current?.querySelector<HTMLElement>('[aria-current="page"], [aria-selected="true"]')?.focus();
        });
      }
    };
    media.addEventListener("change", onChange);
    return () => media.removeEventListener("change", onChange);
  }, []);

  useEffect(() => {
    try { window.localStorage.setItem(`moyin-sidebar-collapsed:${scope}`, String(collapsed)); }
    catch { /* Keep the in-memory preference when storage is unavailable. */ }
  }, [collapsed, scope]);

  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "b") {
        const target = event.target as HTMLElement | null;
        if (target?.isContentEditable || target?.closest("input, textarea, select, [contenteditable='true']")) return;
        event.preventDefault();
        if (isMobile) {
          if (mobileOpen) closeMobile();
          else openMobile();
        } else toggleCollapsed();
      }
    };
    document.addEventListener("keydown", onKeyDown);
    return () => document.removeEventListener("keydown", onKeyDown);
  }, [closeMobile, isMobile, mobileOpen, openMobile, toggleCollapsed]);

  useEffect(() => {
    if (!isMobile || !mobileOpen) return;
    const element = panel.current;
    const previousOverflow = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    const background = Array.from(element?.parentElement?.children ?? [])
      .filter((item): item is HTMLElement => item instanceof HTMLElement && item !== element && !item.classList.contains("workspace-sidebar-backdrop"))
      .map(item => ({ item, inert: item.inert }));
    background.forEach(({ item }) => { item.inert = true; });
    const portals = () => Array.from(document.querySelectorAll<HTMLElement>('[data-sidebar-owner]'))
      .filter(item => item.dataset.sidebarOwner === panelId);
    const focusable = () => [element, ...portals()].flatMap(host => Array.from(host?.querySelectorAll<HTMLElement>(
      'a[href],button:not(:disabled),input:not(:disabled),select:not(:disabled),textarea:not(:disabled),[tabindex]:not([tabindex="-1"])',
    ) ?? [])).filter(item => item.tabIndex >= 0 && item.getClientRects().length > 0);
    requestAnimationFrame(() => (focusable()[0] ?? element)?.focus());
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.defaultPrevented) return;
      const dialog = (event.target as HTMLElement | null)?.closest('[role="dialog"],dialog[open]');
      if (dialog && dialog !== element && !element?.contains(dialog)) return;
      if (event.key === "Escape") {
        event.preventDefault();
        closeMobile();
        return;
      }
      if (event.key !== "Tab") return;
      const items = focusable();
      if (!items.length) { event.preventDefault(); element?.focus(); return; }
      const first = items[0];
      const last = items[items.length - 1];
      if (!element?.contains(document.activeElement) && !portals().some(host => host.contains(document.activeElement))) {
        event.preventDefault();
        (event.shiftKey ? last : first).focus();
        return;
      }
      if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last.focus(); }
      else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first.focus(); }
    };
    document.addEventListener("keydown", onKeyDown);
    return () => {
      document.body.style.overflow = previousOverflow;
      background.forEach(({ item, inert }) => { item.inert = inert; });
      document.removeEventListener("keydown", onKeyDown);
    };
  }, [closeMobile, isMobile, mobileOpen, panelId]);

  const value = { collapsed, mobileOpen, isMobile, panelId, width, resizing, setWidth, setResizing, closeMobile, openMobile, toggleCollapsed, registerPanel, registerTrigger };
  return <SidebarContext.Provider value={value}>
    <main className={`workspace-sidebar-layout ${className}`} data-sidebar-role={scope}
      style={{ "--workspace-sidebar-width": `${width}px` } as CSSProperties} data-sidebar-resizing={resizing}
      data-sidebar-collapsed={collapsed} data-sidebar-mobile={isMobile} data-sidebar-mobile-open={mobileOpen}>
      {children}
    </main>
  </SidebarContext.Provider>;
}

export function useWorkspaceSidebar() {
  const context = useContext(SidebarContext);
  if (!context) throw new Error("WorkspaceSidebar must be used inside WorkspaceSidebarProvider");
  return context;
}

export function WorkspaceSidebar({ brandLabel, ariaLabel, children, className = "" }: {
  brandLabel: string;
  ariaLabel: string;
  children: ReactNode;
  className?: string;
}) {
  const { closeMobile, collapsed, isMobile, mobileOpen, panelId, registerPanel } = useWorkspaceSidebar();
  const panelRef = useRef<HTMLElement | null>(null);
  useEffect(() => { registerPanel(panelRef.current); return () => registerPanel(null); }, [registerPanel]);
  useEffect(() => {
    if (panelRef.current) (panelRef.current as HTMLElement & { inert?: boolean }).inert = isMobile && !mobileOpen;
  }, [isMobile, mobileOpen]);
  const assignPanel = (element: HTMLElement | null) => { panelRef.current = element; registerPanel(element); };
  return <>
    <button className="workspace-sidebar-backdrop" type="button" tabIndex={-1} aria-label="关闭侧栏"
      aria-hidden={!mobileOpen} onClick={() => closeMobile()} />
    <aside id={panelId} ref={assignPanel} className={`drive-sidebar workspace-sidebar${collapsed ? " is-collapsed" : ""}${mobileOpen ? " is-mobile-open" : ""}${className ? ` ${className}` : ""}`}
      aria-label={ariaLabel} aria-hidden={isMobile && !mobileOpen} aria-modal={isMobile && mobileOpen ? true : undefined}
      role={isMobile && mobileOpen ? "dialog" : undefined} tabIndex={-1}
      onClickCapture={event => {
        if (!isMobile || !mobileOpen) return;
        const target = event.target as HTMLElement;
        if (target.closest(".drive-nav button, .drive-nav a")) closeMobile();
      }}>
      <div className="workspace-sidebar-header">
        <div className="drive-logo workspace-sidebar-brand">
          <img className="logo-mark" src="/moyin-logo-mark.png" alt="" />
          <strong className="workspace-sidebar-label">{brandLabel}</strong>
        </div>
        <WorkspaceSidebarCollapseButton />
        <button className="workspace-sidebar-close" type="button" data-sidebar-control aria-label="关闭侧栏" title="关闭侧栏" onClick={() => closeMobile()}>
          <SidebarActionIcon kind="close" />
        </button>
      </div>
      {children}
      <WorkspaceSidebarResizeHandle />
    </aside>
  </>;
}

function WorkspaceSidebarResizeHandle() {
  const { width, resizing, setWidth, setResizing } = useWorkspaceSidebar();
  const drag = useRef<{ pointerId: number; startX: number; startWidth: number } | null>(null);
  return <div className="workspace-sidebar-resize" role="separator" tabIndex={0}
    aria-label="调整侧栏宽度" aria-orientation="vertical" aria-valuemin={220} aria-valuemax={420} aria-valuenow={width}
    title="左右拖动调整宽度，双击恢复默认"
    onPointerDown={event => {
      if (event.button !== 0) return;
      event.preventDefault();
      drag.current = { pointerId: event.pointerId, startX: event.clientX, startWidth: width };
      event.currentTarget.setPointerCapture(event.pointerId);
      setResizing(true);
    }}
    onPointerMove={event => {
      const current = drag.current;
      if (current?.pointerId === event.pointerId) setWidth(clampWidth(current.startWidth + event.clientX - current.startX));
    }}
    onPointerUp={event => {
      if (drag.current?.pointerId !== event.pointerId) return;
      drag.current = null;
      setResizing(false);
      event.currentTarget.releasePointerCapture(event.pointerId);
    }}
    onLostPointerCapture={() => { drag.current = null; setResizing(false); }}
    onPointerCancel={() => { drag.current = null; setResizing(false); }}
    onDoubleClick={() => { if (!resizing) setWidth(DEFAULT_SIDEBAR_WIDTH); }}
    onKeyDown={event => {
      if (event.key === "ArrowLeft" || event.key === "ArrowRight") {
        event.preventDefault();
        setWidth(clampWidth(width + (event.key === "ArrowRight" ? 10 : -10)));
      } else if (event.key === "Home" || event.key === "End") {
        event.preventDefault();
        setWidth(event.key === "Home" ? 220 : 420);
      }
    }} />;
}

export function WorkspaceSidebarTrigger({ label = "打开导航菜单", ...props }: ButtonHTMLAttributes<HTMLButtonElement> & { label?: string }) {
  const { collapsed, isMobile, mobileOpen, openMobile, panelId, registerTrigger, toggleCollapsed } = useWorkspaceSidebar();
  const ref = useRef<HTMLButtonElement | null>(null);
  useEffect(() => { registerTrigger(ref.current); return () => registerTrigger(null); }, [registerTrigger]);
  return <button {...props} ref={ref} className={`workspace-sidebar-trigger${props.className ? ` ${props.className}` : ""}`}
    type="button" aria-label={label} aria-controls={panelId} aria-expanded={isMobile ? mobileOpen : !collapsed} title={label}
    onClick={event => {
      props.onClick?.(event);
      if (event.defaultPrevented) return;
      if (isMobile) openMobile();
      else toggleCollapsed();
    }}>
    <SidebarActionIcon kind="panel" />
  </button>;
}
function WorkspaceSidebarCollapseButton() {
  const { collapsed, toggleCollapsed } = useWorkspaceSidebar();
  // On the collapsed rail this button sits where the brand mark was, so it
  // carries the mark as its resting face and swaps to the panel icon on hover
  // or keyboard focus. One element, one hit area, one tab stop.
  return <button className="workspace-sidebar-collapse" type="button" data-sidebar-control aria-label={collapsed ? "展开侧栏" : "收起侧栏"}
    aria-expanded={!collapsed} title={collapsed ? "展开侧栏" : "收起侧栏"} onClick={toggleCollapsed}>
    {collapsed ? <img className="logo-mark" src="/moyin-logo-mark.png" alt="" /> : null}
    <SidebarActionIcon kind="panel" />
    <span>{collapsed ? "展开" : "收起"}</span>
  </button>;
}

export function TeacherWorkspaceSidebar({ active, onAcademicFlow, onWorkflowTemplates, onOssCloud, onCreateFlow, onUploaded, showUpload = true, disabled = false, identity, onProfile }: {
  active: "flows" | "templates" | "cloud";
  onAcademicFlow: () => void;
  onWorkflowTemplates: () => void;
  onOssCloud: () => void;
  onCreateFlow: () => void;
  onUploaded?: () => void;
  showUpload?: boolean;
  disabled?: boolean;
  identity: AuthIdentity;
  onProfile: () => void;
}) {
  const { isMobile, closeMobile } = useWorkspaceSidebar();
  return <WorkspaceSidebar brandLabel="墨印" ariaLabel="教师主导航">
    <div className="workspace-sidebar-actions">
      <button className="drive-primary" disabled={disabled} onClick={() => { if (isMobile) closeMobile(false); onCreateFlow(); }} type="button" title="新建流程" aria-label="新建流程">
        <SidebarActionIcon kind="plus" /><span className="workspace-sidebar-label">新建</span>
      </button>
      {showUpload ? <PersonalDriveUploadButton onUploaded={() => { if (isMobile) closeMobile(); (onUploaded ?? onOssCloud)(); }} /> : null}
    </div>
    <nav className="drive-nav" aria-label="主导航">
      <TeacherNavButton activeKey={active} itemKey="flows" onClick={onAcademicFlow} icon="flow">教务流程</TeacherNavButton>
      <TeacherNavButton activeKey={active} itemKey="templates" disabled={disabled} onClick={onWorkflowTemplates} icon="template">流程模板</TeacherNavButton>
      <TeacherNavButton activeKey={active} itemKey="cloud" disabled={disabled} onClick={onOssCloud} icon="cloud">OSS 云盘</TeacherNavButton>
      <TaskWorkspaceLink account="teacher" />
    </nav>
    <TeacherAccountMenu identity={identity} onProfile={() => { if (isMobile) closeMobile(false); onProfile(); }} />
  </WorkspaceSidebar>;
}

function TeacherNavButton({ activeKey, itemKey, children, icon, onClick, disabled = false }: {
  activeKey: string;
  itemKey: string;
  children: ReactNode;
  icon: "flow" | "template" | "cloud";
  onClick: () => void;
  disabled?: boolean;
}) {
  const state = resolveSidebarItemState(activeKey, itemKey);
  return <button type="button" disabled={disabled} className={state.active ? "selected" : undefined} aria-current={state.ariaCurrent}
    aria-label={String(children)} title={String(children)} onClick={onClick}
    onContextMenu={itemKey === "cloud" ? event => { event.preventDefault(); if (!disabled) onClick(); } : undefined}>
    <DriveNavIcon kind={icon} /><span className="workspace-sidebar-label">{children}</span>
  </button>;
}
