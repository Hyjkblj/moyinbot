import { useEffect, useId, useRef, useState } from "react";
import { AssistantIcon } from "./AssistantIcon";

export type AssistantTabId = "notifications" | "chat" | "companions" | "stubuddy";
const defaults = (audience: string): AssistantTabId[] => audience === "student"
  ? ["notifications", "stubuddy"] : ["notifications", "chat", "companions"];
const labels = { notifications: "通知", chat: "Chat", companions: "伙伴", stubuddy: "StuBuddy" };
const icons = { notifications: "bell", chat: "chat", companions: "companions", stubuddy: "companions" } as const;

function readOrder(audience: string): AssistantTabId[] {
  try {
    const saved: unknown = JSON.parse(localStorage.getItem(`moyin-assistant-tabs:${audience}`) ?? "null");
    const available = defaults(audience);
    if (Array.isArray(saved)) {
      const normalized = audience === "student"
        ? saved.map((id) => id === "chat" || id === "companions" ? "stubuddy" : id) : saved;
      return [...new Set([...normalized.filter((id): id is AssistantTabId => available.includes(id)), ...available])];
    }
  } catch { /* Use the default order when storage is unavailable. */ }
  return defaults(audience);
}

export function AssistantTabs({ audience, active, unread, onChange }: {
  audience: "student" | "teacher";
  active: AssistantTabId;
  unread: number;
  onChange: (tab: AssistantTabId) => void;
}) {
  const [order, setOrder] = useState(() => readOrder(audience));
  const [dragging, setDragging] = useState<AssistantTabId | null>(null);
  const [announcement, setAnnouncement] = useState("");
  const instructionId = useId();
  const container = useRef<HTMLElement>(null);
  const drag = useRef<{
    id: AssistantTabId; pointerId: number; x: number; y: number; moved: boolean;
    centers: number[]; original: AssistantTabId[];
  } | null>(null);

  useEffect(() => {
    if (dragging) return;
    try { localStorage.setItem(`moyin-assistant-tabs:${audience}`, JSON.stringify(order)); }
    catch { /* Keep the current order in memory. */ }
  }, [audience, order, dragging]);

  const moveTab = (id: AssistantTabId, index: number) => {
    setOrder(current => {
      const from = current.indexOf(id);
      if (from === index) return current;
      const next = [...current];
      next.splice(from, 1);
      next.splice(index, 0, id);
      return next;
    });
    setAnnouncement(`${labels[id]}已移到第 ${index + 1} 位`);
    requestAnimationFrame(() => container.current?.querySelector<HTMLButtonElement>(`[data-tab-id="${id}"]`)?.focus({ preventScroll: true }));
  };
  return <nav ref={container} className="assistant-tabs assistant-sortable-tabs" aria-label="助手栏目" data-sorting={dragging !== null}
    onPointerMove={event => {
      const origin = drag.current;
      if (!origin || origin.pointerId !== event.pointerId) return;
      if (!origin.moved && Math.hypot(event.clientX - origin.x, event.clientY - origin.y) < 6) return;
      origin.moved = true;
      setDragging(origin.id);
      const bounds = event.currentTarget.getBoundingClientRect();
      if (event.clientY < bounds.top - 24 || event.clientY > bounds.bottom + 24) return;
      const target = origin.centers.reduce((closest, center, index, centers) =>
        Math.abs(center - event.clientX) < Math.abs(centers[closest] - event.clientX) ? index : closest, 0);
      moveTab(origin.id, target);
    }}
    onPointerUp={event => {
      const origin = drag.current;
      if (!origin || origin.pointerId !== event.pointerId) return;
      drag.current = null;
      setDragging(null);
      if (!origin.moved) onChange(origin.id);
      event.currentTarget.releasePointerCapture(event.pointerId);
    }}
    onPointerCancel={() => {
      if (drag.current) setOrder(drag.current.original);
      drag.current = null;
      setDragging(null);
    }}
    onLostPointerCapture={() => { drag.current = null; setDragging(null); }}>
    {order.map((id, index) => <button type="button" key={id} data-tab-id={id} aria-pressed={active === id}
      className={dragging === id ? "is-tab-dragging" : undefined} aria-describedby={instructionId}
      title={`${labels[id]} · 拖动排序，Alt + 左右方向键调整位置`}
      onPointerDown={event => {
        if (event.button !== 0 || !event.isPrimary || !container.current || drag.current) return;
        event.preventDefault();
        event.currentTarget.focus({ preventScroll: true });
        drag.current = {
          id, pointerId: event.pointerId, x: event.clientX, y: event.clientY, moved: false, original: order,
          centers: Array.from(container.current.querySelectorAll<HTMLButtonElement>("button")).map(button => {
            const rect = button.getBoundingClientRect();
            return rect.left + rect.width / 2;
          }),
        };
        container.current.setPointerCapture(event.pointerId);
      }}
      onClick={event => { if (event.detail === 0) onChange(id); }}
      onKeyDown={event => {
        if (!event.altKey || !["ArrowLeft", "ArrowRight"].includes(event.key)) return;
        event.preventDefault();
        const next = Math.max(0, Math.min(order.length - 1, index + (event.key === "ArrowRight" ? 1 : -1)));
        moveTab(id, next);
      }}>
      <AssistantIcon name={icons[id]} size={16} />{labels[id]}{id === "notifications" && unread > 0 ? ` · ${unread}` : ""}
    </button>)}
    <span className="assistant-sr-only" id={instructionId}>拖动调整栏目顺序，或按住 Alt 加左右方向键移动栏目。</span>
    <span className="assistant-sr-only" role="status">{announcement}</span>
  </nav>;
}
