import type { ReactNode } from "react";
import { WorkflowIcon } from "./WorkflowIcon";

export type WorkflowGroupView = {
  id: string;
  name: string;
};

export function WorkflowGroupSection({
  children,
  collapsed,
  count,
  dropTarget,
  group,
  onCollapsedChange,
  onCreateProcess,
  onDelete,
  onRename,
  visibleCount,
}: {
  children: ReactNode;
  collapsed: boolean;
  count: number;
  dropTarget: boolean;
  group: WorkflowGroupView;
  onCollapsedChange: (collapsed: boolean) => void;
  onCreateProcess: () => void;
  onDelete: () => void;
  onRename: () => void;
  visibleCount: number;
}) {
  return (
    <section
      className={`workflow-group${dropTarget ? " is-drop-target" : ""}`}
      data-workflow-group-key={group.id}
    >
      <header className="workflow-group-header">
        <button
          aria-expanded={!collapsed}
          aria-label={`${collapsed ? "展开" : "折叠"}${group.name}`}
          className="workflow-group-collapse"
          onClick={() => onCollapsedChange(!collapsed)}
          title={collapsed ? "展开分组" : "折叠分组"}
          type="button"
        >
          <WorkflowIcon name="chevron" />
        </button>
        <span aria-hidden="true" className="workflow-group-folder"><WorkflowIcon name="folder" /></span>
        <strong>{group.name}</strong>
        <span className="workflow-group-count">{count}</span>
        <div className="workflow-group-actions">
          <button aria-label={`在 ${group.name} 中创建流程`} onClick={onCreateProcess} title="在组内创建流程" type="button"><WorkflowIcon name="plus" /></button>
          <button aria-label={`重命名 ${group.name}`} onClick={onRename} title="重命名分组" type="button"><WorkflowIcon name="edit" /></button>
          <button
            aria-label={`删除 ${group.name}`}
            disabled={count > 0}
            onClick={onDelete}
            title={count > 0 ? "组内有流程，不能删除" : "删除分组"}
            type="button"
          ><WorkflowIcon name="trash" /></button>
        </div>
      </header>
      {!collapsed ? (
        <div className="workflow-group-content" role="list">
          {visibleCount ? children : (
            <div className="workflow-group-empty">
              {count ? "当前分组没有匹配的流程" : "拖动流程到这里，或点击右上角＋创建"}
            </div>
          )}
        </div>
      ) : null}
    </section>
  );
}
