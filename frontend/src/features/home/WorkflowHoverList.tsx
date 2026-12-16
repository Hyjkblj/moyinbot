// Adapted from beUI shared-layout-bg. Keep existing row and group semantics intact.
import { AnimatePresence, motion, useReducedMotion } from "motion/react";
import { useRef, useState, type ReactNode } from "react";

type Highlight = { x: number; y: number; width: number; height: number };

export function WorkflowHoverList({ children }: { children: ReactNode }) {
  const reduce = useReducedMotion();
  const [highlight, setHighlight] = useState<Highlight | null>(null);
  const hovered = useRef<HTMLElement | null>(null);
  const focused = useRef<HTMLElement | null>(null);
  const locate = (target: EventTarget | null, container: HTMLElement) => {
    const row = target instanceof Element
      ? target.closest<HTMLElement>(".academic-flow-item.compact, .workflow-group-header") : null;
    return row && container.contains(row) ? row : null;
  };
  const show = (row: HTMLElement | null, container: HTMLElement) => {
    if (!row) { setHighlight(null); return; }
    const bounds = container.getBoundingClientRect();
    const rect = row.getBoundingClientRect();
    setHighlight({ x: rect.left - bounds.left, y: rect.top - bounds.top,
      width: rect.width, height: rect.height });
  };
  return <div className="academic-flow-groups has-shared-hover" aria-label="采集流程与分组"
    onMouseOver={(event) => {
      const row = locate(event.target, event.currentTarget);
      if (row === hovered.current) return;
      hovered.current = row;
      show(row ?? focused.current, event.currentTarget);
    }}
    onMouseLeave={(event) => { hovered.current = null; show(focused.current, event.currentTarget); }}
    onFocus={(event) => {
      focused.current = locate(event.target, event.currentTarget);
      show(focused.current, event.currentTarget);
    }}
    onBlur={(event) => {
      focused.current = locate(event.relatedTarget, event.currentTarget);
      show(hovered.current ?? focused.current, event.currentTarget);
    }}
    onDragStart={() => { hovered.current = null; focused.current = null; setHighlight(null); }}
  >
    <AnimatePresence>
      {highlight && <motion.div className="workflow-shared-hover" aria-hidden="true"
        initial={{ opacity: 0, filter: reduce ? "blur(0px)" : "blur(6px)", ...highlight }}
        animate={{ opacity: 1, filter: "blur(0px)", ...highlight }}
        exit={{ opacity: 0, filter: reduce ? "blur(0px)" : "blur(6px)" }}
        transition={reduce ? { duration: 0 } : { type: "spring", stiffness: 360, damping: 32, mass: 0.6 }}
      />}
    </AnimatePresence>
    {children}
  </div>;
}
