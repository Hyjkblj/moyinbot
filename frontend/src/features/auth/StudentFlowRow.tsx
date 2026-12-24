import { useEffect, useState, type RefObject } from "react";
import { Reorder, useDragControls, useReducedMotion } from "motion/react";
import { WorkflowIcon } from "../home/WorkflowIcon";
import type { StudentFlowSummary } from "./authApi";
import { Chip } from "../../components/ui/Chip";

const statusLabels: Record<StudentFlowSummary["status"], string> = {
  completed: "已完成", in_progress: "进行中", not_started: "待开始", rejected: "未通过",
};

export function StudentFlowRow({ flow, opening, disabled, canDrag = true, bounds, onOpen, onMove, onDraggingChange }: {
  flow: StudentFlowSummary;
  opening: boolean;
  disabled: boolean;
  canDrag?: boolean;
  bounds: RefObject<HTMLDivElement | null>;
  onOpen: () => void;
  onMove: (direction: -1 | 1) => void;
  onDraggingChange: (dragging: boolean) => void;
}) {
  const controls = useDragControls();
  const reduceMotion = useReducedMotion();
  const [dragging, setDragging] = useState(false);
  useEffect(() => () => onDraggingChange(false), [onDraggingChange]);
  const finishDrag = () => {
    setDragging(false);
    onDraggingChange(false);
  };
  return (
    <Reorder.Item as="div" value={flow.flowId} role="listitem"
      className={`academic-flow-item compact student-flow-card is-${flow.status}${dragging ? " is-dragging" : ""}`}
      aria-busy={opening} dragListener={false} dragControls={controls}
      style={{ scale: 1 }}
      dragConstraints={bounds} dragElastic={0} dragMomentum={false}
      transition={{ type: "spring", stiffness: 520, damping: 42, mass: 0.72, ...(reduceMotion ? { duration: 0 } : {}) }}
      onDragStart={() => { setDragging(true); onDraggingChange(true); }}
      onDragEnd={finishDrag}
    >
      <button type="button" className="workflow-drag-handle" disabled={disabled || !canDrag}
        aria-label={`拖动排序 ${flow.name}`} title="拖动排序；Alt + 上下方向键移动"
        onPointerDown={event => {
          if (event.button !== 0 || disabled || !canDrag) return;
          event.preventDefault();
          controls.start(event);
        }}
        onPointerCancel={() => { controls.cancel(); finishDrag(); }}
        onKeyDown={event => {
          if (!canDrag) return;
          if (event.altKey && (event.key === "ArrowUp" || event.key === "ArrowDown")) {
            event.preventDefault();
            onMove(event.key === "ArrowUp" ? -1 : 1);
          }
        }}>
        <WorkflowIcon name="grip" />
      </button>
      <button type="button" className="academic-flow-open compact" disabled={disabled || dragging} onClick={onOpen}>
        <span className="academic-flow-icon"><WorkflowIcon name="flow" /></span>
        <span className="academic-flow-copy">
          <span className="academic-flow-title"><strong title={flow.name}>{flow.name}</strong></span>
          <time className="student-flow-date" dateTime={flow.publishedAt}>
            发布时间：{new Date(flow.publishedAt).toLocaleString("zh-CN", { timeZone: "Asia/Shanghai", year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", hour12: false })}
          </time>
        </span>
      </button>
      <div className="academic-flow-actions student-flow-actions">
        <Chip
          className={`academic-flow-status student-task-status ${flow.status}`}
          color={flow.status === "completed" ? "lime" : flow.status === "in_progress" ? "blue" : flow.status === "rejected" ? "rose" : "neutral"}
          variant="subtle"
        >
          {opening ? "进入中" : statusLabels[flow.status]}
        </Chip>
        <button type="button" className="workflow-row-action student-flow-enter" disabled={disabled || dragging}
          aria-label={`进入流程 ${flow.name}`} title="进入流程" onClick={onOpen}><WorkflowIcon name="open" /></button>
      </div>
    </Reorder.Item>
  );
}
