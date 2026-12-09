import { useEffect, useRef, useState } from "react";
import type { AssistantLayoutMode } from "./useAssistantLayout";

const choices: { mode: AssistantLayoutMode; label: string; path: string }[] = [
  { mode: "left", label: "停靠在左侧", path: "M3 4h18v16H3zM9 4v16" },
  { mode: "right", label: "停靠在右侧", path: "M3 4h18v16H3zM15 4v16" },
  { mode: "floating", label: "浮动面板", path: "M8 8h13v13H8zM4 16H3V3h13v1" },
  { mode: "fullscreen", label: "全屏", path: "M8 3H3v5m13-5h5v5M3 16v5h5m13-5v5h-5" },
];

export function AssistantLayoutControls({ mode, onMode, onRestore, onClose }: {
  mode: AssistantLayoutMode;
  onMode: (mode: AssistantLayoutMode) => void;
  onRestore: () => void;
  onClose: () => void;
}) {
  const [open, setOpen] = useState(false);
  const root = useRef<HTMLDivElement>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    if (!open) return;
    const dismiss = (event: PointerEvent) => { if (!root.current?.contains(event.target as Node)) setOpen(false); };
    document.addEventListener("pointerdown", dismiss);
    return () => document.removeEventListener("pointerdown", dismiss);
  }, [open]);
  return <div className="assistant-layout-controls" ref={root} onKeyDown={event => {
    if (event.key === "Escape" && open) { event.preventDefault(); event.stopPropagation(); setOpen(false); trigger.current?.focus(); }
  }}>
    <button ref={trigger} type="button" aria-label="工作助手布局" aria-expanded={open} title="布局选项" onClick={() => setOpen(value => !value)}>
      <svg viewBox="0 0 24 24" width="18" height="18" fill="currentColor" aria-hidden="true"><circle cx="12" cy="5" r="1.7" /><circle cx="12" cy="12" r="1.7" /><circle cx="12" cy="19" r="1.7" /></svg>
    </button>
    {mode === "fullscreen" ? <button type="button" title="退出全屏" aria-label="退出工作助手全屏" onClick={onRestore}>
      <svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" strokeWidth="1.7" aria-hidden="true"><path d="M3 8h5V3m13 5h-5V3M3 16h5v5m13-5h-5v5" /></svg>
    </button> : null}
    <button type="button" aria-label="收起工作助手" title="收起工作助手" onClick={onClose}>
      <svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" strokeWidth="1.7" aria-hidden="true"><path d="m6 6 12 12M18 6 6 18" /></svg>
    </button>
    {open ? <div className="assistant-layout-menu" aria-label="选择工作助手布局">
      {choices.map(choice => <button type="button" key={choice.mode} aria-pressed={choice.mode === mode}
        onClick={() => { onMode(choice.mode); setOpen(false); trigger.current?.focus(); }}>
        <svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" strokeWidth="1.6" aria-hidden="true"><path d={choice.path} /></svg>
        {choice.label}
      </button>)}
    </div> : null}
  </div>;
}
