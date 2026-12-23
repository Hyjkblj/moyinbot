import { useLayoutEffect, useRef, useState, type ReactNode } from "react";
import { animate } from "motion/react";

import type { AcademicProcess } from "../../types";
import { getAcademicFlowStatus } from "../academic-flow/academicFlowStatus";
import { MoveWorkflowMenu, type WorkflowGroupOption } from "./MoveWorkflowMenu";
import { WorkflowIcon } from "./WorkflowIcon";
import { Chip } from "../../components/ui/Chip";

export function CompactWorkflowRow({
  groups,
  dragging,
  dropTarget,
  highlighted,
  moving,
  onClone,
  onDelete,
  onPointerEnd,
  onPointerMove,
  onPointerStart,
  onMove,
  onOpen,
  onPublishTemplate,
  onRename,
  process,
  sortIndex,
    canPublishTemplate,
}: {
  groups: WorkflowGroupOption[];
  dragging: boolean;
  dropTarget: boolean;
  highlighted: boolean;
  moving: boolean;
  onClone: (trigger: HTMLButtonElement) => void;
  onDelete: () => void;
  onPointerEnd: (processId: string, x: number, y: number, cancelled?: boolean) => void;
  onPointerMove: (x: number, y: number) => void;
  onPointerStart: (processId: string) => void;
  onMove: (groupId: string | null) => Promise<void> | void;
  onOpen: () => void;
  onPublishTemplate: () => void;
  onRename: () => void;
  process: AcademicProcess;
  sortIndex: number;
    canPublishTemplate: boolean;
}) {
  const [moveMenuOpen, setMoveMenuOpen] = useState(false);
  const dragHandleRef = useRef<HTMLButtonElement | null>(null);
  const rowRef = useRef<HTMLDivElement | null>(null);
  const previousTopRef = useRef<number | null>(null);
  const status = getAcademicFlowStatus(process);

  useLayoutEffect(() => {
    const row = rowRef.current;
    if (!row) return;
    const nextTop = row.getBoundingClientRect().top;
    const previousTop = previousTopRef.current;
    previousTopRef.current = nextTop;
    if (previousTop === null || Math.abs(previousTop - nextTop) < 1) return;
    if (window.matchMedia("(prefers-reduced-motion: reduce)").matches) return;
    const delta = previousTop - nextTop;
    const animation = animate(
      row,
      { y: [delta, 0] },
      { type: "spring", stiffness: 520, damping: 42, mass: 0.72 },
    );
    return () => animation.stop();
  }, [sortIndex]);

  const iconButton = (label: string, children: ReactNode, onClick: () => void) => (
    <button
      aria-label={`${label} ${process.name}`}
      className="workflow-row-action"
      disabled={moving}
      onClick={onClick}
      title={label}
      type="button"
    >
      {children}
    </button>
  );

  return (
    <div
      aria-busy={moving}
      className={`academic-flow-item compact status-${status.tone}${
        highlighted ? " cloned-highlight" : ""
      }${moving ? " is-moving" : ""}${dragging ? " is-dragging" : ""}${dropTarget ? " is-drop-target" : ""}`}
      data-workflow-process-id={process.id}
      onPointerMove={(event) => {
        if (dragging) onPointerMove(event.clientX, event.clientY);
      }}
      ref={rowRef}
      role="listitem"
    >
      <button
        aria-label={`移动流程 ${process.name}`}
        className="workflow-drag-handle"
        disabled={moving}
        onPointerDown={(event) => {
          if (event.button !== 0) return;
          event.preventDefault();
          event.currentTarget.setPointerCapture(event.pointerId);
          onPointerStart(process.id);
        }}
        onPointerUp={(event) => {
          if (event.currentTarget.hasPointerCapture(event.pointerId)) {
            event.currentTarget.releasePointerCapture(event.pointerId);
          }
          onPointerEnd(process.id, event.clientX, event.clientY);
        }}
        onPointerCancel={(event) => {
          onPointerEnd(process.id, event.clientX, event.clientY, true);
        }}
        onKeyDown={(event) => {
          if (event.key === "Enter" || event.key === " ") {
            event.preventDefault();
            setMoveMenuOpen(true);
          }
        }}
        ref={dragHandleRef}
        title="拖动流程；按 Enter 可选择目标位置"
        type="button"
      >
        <WorkflowIcon name="grip" />
      </button>
      <button className="academic-flow-open compact" disabled={moving} onClick={onOpen} type="button">
        <span className="academic-flow-icon"><WorkflowIcon name="flow" /></span>
        <span className="academic-flow-copy">
          <span className="academic-flow-title">
            <strong>{process.name}</strong>
            {process.publishedVersionNo ? <span className="workflow-version">v{process.publishedVersionNo}</span> : null}
            <Chip
              className={`academic-flow-status ${status.tone}`}
              color={status.tone === "published" ? "lime" : status.tone === "changed" ? "yellow" : "neutral"}
              variant="caption"
            >
              {status.label}
            </Chip>
          </span>
          <small>创建时间：{process.createdAt}</small>
        </span>
      </button>
      <div className="academic-flow-actions">
        {iconButton("进入流程", <WorkflowIcon name="open" />, onOpen)}
          {canPublishTemplate
          ? iconButton("发布为模板", <WorkflowIcon name="template" />, onPublishTemplate)
          : null}
        {iconButton("复制流程", <WorkflowIcon name="copy" />, () => {
          const trigger = document.activeElement;
          if (trigger instanceof HTMLButtonElement) onClone(trigger);
        })}
        {iconButton("重命名流程", <WorkflowIcon name="edit" />, onRename)}
        {iconButton("删除流程", <WorkflowIcon name="trash" />, onDelete)}
      </div>
      {moveMenuOpen ? (
        <MoveWorkflowMenu
          currentGroupId={process.groupId}
          groups={groups}
          onClose={() => {
            setMoveMenuOpen(false);
            window.setTimeout(() => dragHandleRef.current?.focus(), 0);
          }}
          onMove={(groupId) => {
            setMoveMenuOpen(false);
            void onMove(groupId);
            window.setTimeout(() => dragHandleRef.current?.focus(), 0);
          }}
        />
      ) : null}
    </div>
  );
}
