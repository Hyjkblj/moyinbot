import { useEffect, useRef, useState } from "react";
import type { CSSProperties, PointerEvent as ReactPointerEvent } from "react";

export type AssistantLayoutMode = "left" | "right" | "floating" | "fullscreen";
const validModes: AssistantLayoutMode[] = ["left", "right", "floating", "fullscreen"];
const bounded = (value: number, min: number, max: number) => Math.max(min, Math.min(max, value));

function readMode(audience: string): AssistantLayoutMode {
  try {
    const value = localStorage.getItem(`moyin-assistant-layout:${audience}`) as AssistantLayoutMode;
    return validModes.includes(value) ? value : "right";
  } catch { return "right"; }
}

export function useAssistantLayout(audience: string, open: boolean, pageKey: string) {
  const [mode, setMode] = useState<AssistantLayoutMode>(() => readMode(audience));
  const [viewport, setViewport] = useState({ width: window.innerWidth, height: window.innerHeight });
  const [width, setWidth] = useState(() => {
    try { return bounded(Number(localStorage.getItem(`moyin-assistant-width:${audience}`)) || 400, 300, 640); }
    catch { return 400; }
  });
  const [height, setHeight] = useState(560);
  const [position, setPosition] = useState<{ x: number; y: number } | null>(null);
  const [sidebarWidth, setSidebarWidth] = useState(0);
  const [dragging, setDragging] = useState(false);
  const previousMode = useRef<AssistantLayoutMode>("right");
  const drag = useRef<{ pointerId: number; x: number; y: number; left: number; top: number; width: number; height: number; kind: "move" | "resize" } | null>(null);
  const small = viewport.width <= 760;
  const docked = !small && viewport.width - sidebarWidth >= 660 && open && (mode === "left" || mode === "right");
  const panelWidth = bounded(width, 300, Math.min(640, viewport.width - sidebarWidth - 360));
  const floatingWidth = Math.min(width, viewport.width - 24);
  const floatingHeight = Math.min(height, viewport.height - 24);
  const left = bounded(position?.x ?? viewport.width - floatingWidth - 20, 12, viewport.width - floatingWidth - 12);
  const top = bounded(position?.y ?? viewport.height - floatingHeight - 20, 12, viewport.height - floatingHeight - 12);

  useEffect(() => {
    const resize = () => setViewport({ width: window.innerWidth, height: window.innerHeight });
    window.addEventListener("resize", resize);
    return () => window.removeEventListener("resize", resize);
  }, []);
  useEffect(() => {
    const sidebar = document.querySelector<HTMLElement>(".workspace-sidebar-layout > .workspace-sidebar");
    const measure = () => setSidebarWidth(sidebar && window.innerWidth > 760
      && !(sidebar.closest('[data-sidebar-role="teacher"]') && window.innerWidth <= 900) ? sidebar.getBoundingClientRect().width : 0);
    measure();
    const observer = new ResizeObserver(measure);
    if (sidebar) observer.observe(sidebar);
    window.addEventListener("resize", measure);
    return () => { observer.disconnect(); window.removeEventListener("resize", measure); };
  }, [pageKey, open]);
  useEffect(() => {
    if (dragging) return;
    try {
      localStorage.setItem(`moyin-assistant-layout:${audience}`, mode === "fullscreen" ? previousMode.current : mode);
      localStorage.setItem(`moyin-assistant-width:${audience}`, String(width));
    } catch { /* Layout stays usable when browser storage is unavailable. */ }
  }, [audience, mode, width, dragging]);

  const changeMode = (next: AssistantLayoutMode) => {
    if (next === "fullscreen" && mode !== "fullscreen") previousMode.current = mode;
    setMode(next);
  };
  const restore = () => setMode(previousMode.current);
  const start = (event: ReactPointerEvent<HTMLElement>, kind: "move" | "resize") => {
    if (event.button !== 0 || small || mode === "fullscreen" || (kind === "move" && mode !== "floating")) return;
    if (kind === "move" && (event.target as HTMLElement).closest("button, details")) return;
    event.preventDefault();
    event.currentTarget.setPointerCapture(event.pointerId);
    drag.current = { pointerId: event.pointerId, kind, x: event.clientX, y: event.clientY, left, top, width: mode === "floating" ? floatingWidth : panelWidth, height: floatingHeight };
    setDragging(true);
  };
  const move = (event: ReactPointerEvent<HTMLElement>) => {
    const origin = drag.current;
    if (!origin || origin.pointerId !== event.pointerId) return;
    const dx = event.clientX - origin.x;
    const dy = event.clientY - origin.y;
    if (origin.kind === "move") setPosition({ x: bounded(origin.left + dx, 12, viewport.width - floatingWidth - 12), y: bounded(origin.top + dy, 12, viewport.height - floatingHeight - 12) });
    else {
      setWidth(bounded(origin.width + (mode === "right" ? -dx : dx), 300, 640));
      if (mode === "floating") setHeight(bounded(origin.height + dy, 300, viewport.height - 24));
    }
  };
  const end = () => { drag.current = null; setDragging(false); };
  const pointerHandlers = { onPointerMove: move, onPointerUp: end, onPointerCancel: end, onLostPointerCapture: end };
  const panelStyle: CSSProperties = small || mode === "fullscreen" ? { inset: small ? 8 : 0, width: "auto", height: "auto" }
    : mode === "floating" ? { left, top, width: floatingWidth, height: floatingHeight, right: "auto", bottom: "auto" }
    : { top: 8, bottom: 8, width: panelWidth, height: "auto", left: mode === "left" ? sidebarWidth + 8 : "auto", right: mode === "right" ? 8 : "auto" };

  return {
    mode, changeMode, restore, small, docked, dragging, panelStyle, pointerHandlers,
    startMove: (event: ReactPointerEvent<HTMLElement>) => start(event, "move"),
    startResize: (event: ReactPointerEvent<HTMLElement>) => start(event, "resize"),
    resizeBy: (delta: number) => setWidth(current => bounded(current + delta, 300, 640)),
    workspaceStyle: {
      "--assistant-dock-width": `${panelWidth + 16}px`,
      "--assistant-panel-width": `${panelWidth}px`,
      "--assistant-floating-width": `${floatingWidth}px`,
      "--assistant-floating-height": `${floatingHeight}px`,
    } as CSSProperties,
  };
}
