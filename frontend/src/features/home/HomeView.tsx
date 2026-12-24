import { lazy, Suspense, useEffect, useMemo, useRef, useState, type ReactNode } from "react";

import type { AcademicProcess } from "../../types";
import { workflowApi, type ServerFlow, type WorkflowGroup } from "../academic-flow/api";
import { createFlowCloneName, getFlowCloneNameError } from "../academic-flow/flowClone";
import type { AccountSession } from "../auth/authApi";
import { CompactWorkflowRow } from "./CompactWorkflowRow";
import { getAcademicFlowStatus } from "../academic-flow/academicFlowStatus";
import { FlowCloneDialog, type FlowCloneResult } from "./FlowCloneDialog";
import { CreateMethodDialog, FlowDeleteDialog, NameDialog } from "./HomeDialogs";
import { WorkspaceSidebarTrigger } from "./WorkspaceSidebar";
import { WorkflowGroupDialog } from "./WorkflowGroupDialog";
import { WorkflowIcon } from "./WorkflowIcon";
import { PublishWorkflowDialog } from "./PublishWorkflowDialog";
import {
  WorkflowGroupSection,
  type WorkflowGroupView,
} from "./WorkflowGroupSection";

const DocumentFlowImport = lazy(() => import("../academic-flow/DocumentFlowImport"));

export function AcademicFlowView({
  initiallyCreate = false,
  onCloneProcess,
  onCreateGroup,
  onCreateProcess,
  onImportedProcess,
  onDeleteGroup,
  onDeleteProcess,
  onMoveProcess,
  onOpenProcess,
  onRenameGroup,
  onRenameProcess,
  processes,
  account,
  workflowGroups,
  canManageGroups = true,
  flowTabs,
}: {
  initiallyCreate?: boolean;
  onCloneProcess: (source: AcademicProcess, name: string) => Promise<AcademicProcess>;
  onCreateGroup: (name: string) => Promise<WorkflowGroup>;
  onCreateProcess: (name: string, groupId: string | null) => Promise<AcademicProcess> | AcademicProcess;
  onImportedProcess: (flow: ServerFlow) => void;
  onDeleteGroup: (groupId: string) => Promise<void>;
  onDeleteProcess: (process: AcademicProcess) => Promise<void>;
  onMoveProcess: (processId: string, groupId: string | null) => Promise<void>;
  onOpenProcess: (processId: string) => void;
  onRenameGroup: (groupId: string, name: string) => Promise<void>;
  onRenameProcess: (process: AcademicProcess, name: string) => Promise<AcademicProcess>;
  processes: AcademicProcess[];
  account: AccountSession;
  workflowGroups: WorkflowGroup[];
  canManageGroups?: boolean;
  flowTabs?: ReactNode;
}) {
  const accountKey = account.userId ?? `${account.accountType}:${account.id}`;
  const storageKey = `academic-flow-collapsed-groups:${accountKey}`;
  const orderStorageKey = `academic-flow-order:${accountKey}`;
  const [collapsedGroupKeys, setCollapsedGroupKeys] = useState<Set<string>>(() => {
    try {
      const saved = JSON.parse(localStorage.getItem(storageKey) ?? "[]");
      return new Set(Array.isArray(saved) ? saved.filter((item) => typeof item === "string") : []);
    } catch {
      return new Set();
    }
  });
  const [searchValue, setSearchValue] = useState("");
  const [statusFilter, setStatusFilter] = useState<"all" | "draft" | "published" | "changed">("all");
  const [sortMode, setSortMode] = useState<"manual" | "newest" | "oldest" | "name">("newest");
  const [openListMenu, setOpenListMenu] = useState<"status" | "sort" | null>(null);
  const [processOrderByGroup, setProcessOrderByGroup] = useState<Record<string, string[]>>(() => {
    try {
      const saved = JSON.parse(localStorage.getItem(orderStorageKey) ?? "{}");
      return saved && typeof saved === "object" && !Array.isArray(saved) ? saved : {};
    } catch {
      return {};
    }
  });
  const [processDialogOpen, setProcessDialogOpen] = useState(initiallyCreate);
  const [importDialogOpen, setImportDialogOpen] = useState(false);
  const [createMethodOpen, setCreateMethodOpen] = useState(false);
  const [createTargetGroupId, setCreateTargetGroupId] = useState<string | null>(null);
  const [processNameValue, setProcessNameValue] = useState("");
  const [processCreateError, setProcessCreateError] = useState("");
  const [processCreating, setProcessCreating] = useState(false);
  const [deleteProcess, setDeleteProcess] = useState<AcademicProcess | null>(null);
  const [deleting, setDeleting] = useState(false);
  const [deleteError, setDeleteError] = useState("");
  const [cloneSource, setCloneSource] = useState<AcademicProcess | null>(null);
  const [cloneName, setCloneName] = useState("");
  const [cloneError, setCloneError] = useState("");
  const [cloneSubmitting, setCloneSubmitting] = useState(false);
  const [cloneResult, setCloneResult] = useState<FlowCloneResult>(null);
  const [renameProcess, setRenameProcess] = useState<AcademicProcess | null>(null);
  const [renameName, setRenameName] = useState("");
  const [renameError, setRenameError] = useState("");
  const [renameSubmitting, setRenameSubmitting] = useState(false);
  const [highlightedProcessId, setHighlightedProcessId] = useState<string | null>(null);
  const [groupDialog, setGroupDialog] = useState<{ mode: "create" | "rename"; groupId: string | null } | null>(null);
  const [groupNameValue, setGroupNameValue] = useState("");
  const [groupError, setGroupError] = useState("");
  const [groupSubmitting, setGroupSubmitting] = useState(false);
  const [deleteGroup, setDeleteGroup] = useState<WorkflowGroupView | null>(null);
  const [deleteGroupError, setDeleteGroupError] = useState("");
  const [deleteGroupSubmitting, setDeleteGroupSubmitting] = useState(false);
  const [draggingProcessId, setDraggingProcessId] = useState<string | null>(null);
  const [hoveredProcessId, setHoveredProcessId] = useState<string | null>(null);
  const [hoveredGroupId, setHoveredGroupId] = useState<string | null>(null);
  const [rootDropActive, setRootDropActive] = useState(false);
  const [movingProcessIds, setMovingProcessIds] = useState<Set<string>>(new Set());
  const [pageError, setPageError] = useState("");
  const [publishSource, setPublishSource] = useState<AcademicProcess | null>(null);
  const [publishNotice, setPublishNotice] = useState("");
  const cloneTriggerRef = useRef<HTMLButtonElement | null>(null);
  const movingProcessIdsRef = useRef<Set<string>>(new Set());
  const lastDragOverProcessRef = useRef<string | null>(null);

  const groupViews = useMemo<WorkflowGroupView[]>(() =>
    [...workflowGroups]
      .sort((left, right) => left.createdAt.localeCompare(right.createdAt) || left.id.localeCompare(right.id))
      .map((group) => ({ id: group.id, name: group.name })), [workflowGroups]);
  const groupOptions = groupViews.map(({ id, name }) => ({ id, name }));
  const listMenuOptions = [
    { key: "status" as const, label: "状态", value: statusFilter, options: [{ value: "all", label: "全部流程" }, { value: "draft", label: "草稿" }, { value: "published", label: "已发布" }, { value: "changed", label: "有更新" }] },
    { key: "sort" as const, label: "排序", value: sortMode, options: [{ value: "newest", label: "最新创建" }, { value: "oldest", label: "最早创建" }, { value: "name", label: "名称" }, { value: "manual", label: "手动排序" }] },
  ];
  const visibleProcesses = useMemo(() => {
    const query = searchValue.trim().toLocaleLowerCase();
    return processes.filter((process) => {
      const matchesQuery = !query || process.name.toLocaleLowerCase().includes(query);
      const matchesStatus = statusFilter === "all" || getAcademicFlowStatus(process).tone === statusFilter;
      return matchesQuery && matchesStatus;
    });
  }, [processes, searchValue, statusFilter]);
  const rootProcesses = visibleProcesses.filter((process) => process.groupId === null);
  const draggingGroupedProcess = processes.some((process) =>
    process.id === draggingProcessId && process.groupId !== null);

  useEffect(() => {
    localStorage.setItem(storageKey, JSON.stringify([...collapsedGroupKeys]));
  }, [collapsedGroupKeys, storageKey]);

  useEffect(() => {
    localStorage.setItem(orderStorageKey, JSON.stringify(processOrderByGroup));
  }, [orderStorageKey, processOrderByGroup]);

  useEffect(() => {
    const existing = new Set(workflowGroups.map((group) => group.id));
    setCollapsedGroupKeys((current) => {
      const next = new Set([...current].filter((key) => existing.has(key)));
      return next.size === current.size ? current : next;
    });
  }, [workflowGroups]);

  useEffect(() => {
    if (!highlightedProcessId) return;
    const timer = window.setTimeout(() => setHighlightedProcessId(null), 2000);
    return () => window.clearTimeout(timer);
  }, [highlightedProcessId]);

  useEffect(() => {
    if (initiallyCreate) window.history.replaceState(window.history.state, "", "/academic-flow");
  }, [initiallyCreate]);

  const setGroupCollapsed = (groupId: string, collapsed: boolean) => {
    setCollapsedGroupKeys((current) => {
      const next = new Set(current);
      if (collapsed) next.add(groupId);
      else next.delete(groupId);
      return next;
    });
  };

  const startCreateProcess = (groupId: string | null = null) => {
    setCreateTargetGroupId(groupId);
    setProcessNameValue("");
    setProcessCreateError("");
    setProcessDialogOpen(true);
  };

  const confirmCreateProcess = async () => {
    const nextName = processNameValue.trim();
    if (!nextName) return;
    if (processes.some((process) => process.name.trim() === nextName)) {
      setProcessCreateError("已存在同名流程");
      return;
    }
    setProcessCreating(true);
    setProcessCreateError("");
    try {
      const created = await onCreateProcess(nextName, createTargetGroupId);
      if (createTargetGroupId) setGroupCollapsed(createTargetGroupId, false);
      setProcessDialogOpen(false);
      setProcessNameValue("");
      onOpenProcess(created.id);
    } catch (error) {
      setProcessCreateError(error instanceof Error ? error.message : "创建失败，请稍后重试");
    } finally {
      setProcessCreating(false);
    }
  };

  const moveProcess = async (processId: string, targetGroupId: string | null) => {
    const process = processes.find((item) => item.id === processId);
    if (!process || process.groupId === targetGroupId || movingProcessIdsRef.current.has(processId)) return;
    movingProcessIdsRef.current.add(processId);
    setMovingProcessIds((current) => new Set(current).add(processId));
    setPageError("");
    try {
      await onMoveProcess(processId, targetGroupId);
      if (targetGroupId) setGroupCollapsed(targetGroupId, false);
    } catch (error) {
      setPageError(error instanceof Error ? error.message : "移动流程失败，请稍后重试");
    } finally {
      movingProcessIdsRef.current.delete(processId);
      setMovingProcessIds((current) => {
        const next = new Set(current);
        next.delete(processId);
        return next;
      });
      setDraggingProcessId(null);
      setRootDropActive(false);
    }
  };

  const reorderProcesses = (sourceId: string, targetId: string, allowGroupMove = true) => {
    if (sourceId === targetId) return;
    const source = processes.find((process) => process.id === sourceId);
    const target = processes.find((process) => process.id === targetId);
    if (!source || !target) return;

    if (source.groupId !== target.groupId) {
      if (!allowGroupMove) return;
      void moveProcess(sourceId, target.groupId);
      return;
    }

    const groupKey = source.groupId ?? "root";
    const siblings = processes
      .filter((process) => process.groupId === source.groupId)
      .sort((left, right) => left.createdAt.localeCompare(right.createdAt) || left.id.localeCompare(right.id));
    const savedOrder = processOrderByGroup[groupKey] ?? [];
    const byId = new Map(siblings.map((process) => [process.id, process]));
    const ordered = [
      ...savedOrder.map((id) => byId.get(id)).filter((process): process is AcademicProcess => Boolean(process)),
      ...siblings.filter((process) => !savedOrder.includes(process.id)),
    ];
    const sourceIndex = ordered.findIndex((process) => process.id === sourceId);
    const targetIndex = ordered.findIndex((process) => process.id === targetId);
    if (sourceIndex < 0 || targetIndex < 0) return;
    const [moved] = ordered.splice(sourceIndex, 1);
    const adjustedTargetIndex = ordered.findIndex((process) => process.id === targetId);
    const insertionIndex = sourceIndex < targetIndex ? adjustedTargetIndex + 1 : adjustedTargetIndex;
    ordered.splice(insertionIndex, 0, moved);
    setProcessOrderByGroup((current) => ({ ...current, [groupKey]: ordered.map((process) => process.id) }));
  };

  const orderProcesses = (items: AcademicProcess[]) => {
    if (items.length < 2) return items;
    if (sortMode === "newest" || sortMode === "oldest" || sortMode === "name") {
      return [...items].sort((left, right) => {
        if (sortMode === "name") return left.name.localeCompare(right.name, "zh-CN") || left.id.localeCompare(right.id);
        const result = left.createdAt.localeCompare(right.createdAt) || left.id.localeCompare(right.id);
        return sortMode === "newest" ? -result : result;
      });
    }
    const groupKey = items[0].groupId ?? "root";
    const savedOrder = processOrderByGroup[groupKey] ?? [];
    const indexById = new Map(savedOrder.map((id, index) => [id, index]));
    return [...items].sort((left, right) => {
      const leftIndex = indexById.get(left.id);
      const rightIndex = indexById.get(right.id);
      if (leftIndex !== undefined && rightIndex !== undefined) return leftIndex - rightIndex;
      if (leftIndex !== undefined) return -1;
      if (rightIndex !== undefined) return 1;
      return right.createdAt.localeCompare(left.createdAt) || right.id.localeCompare(left.id);
    });
  };

  const updatePointerDropTarget = (x: number, y: number) => {
    if (!draggingProcessId) return;
    const element = document.elementFromPoint(x, y);
    const targetRow = element?.closest<HTMLElement>("[data-workflow-process-id]");
    const targetProcessId = targetRow?.dataset.workflowProcessId;
    if (targetProcessId) {
      setHoveredProcessId(targetProcessId);
      setHoveredGroupId(null);
      setRootDropActive(false);
      if (lastDragOverProcessRef.current !== targetProcessId) {
        lastDragOverProcessRef.current = targetProcessId;
        const source = processes.find((process) => process.id === draggingProcessId);
        const target = processes.find((process) => process.id === targetProcessId);
        if (source && target && source.groupId === target.groupId) {
          reorderProcesses(draggingProcessId, targetProcessId, false);
        }
      }
      return;
    }

    setHoveredProcessId(null);
    if (element?.closest(".workflow-root-dropzone")) {
      setHoveredGroupId(null);
      setRootDropActive(true);
      return;
    }

    const groupId = element?.closest<HTMLElement>("[data-workflow-group-key]")?.dataset.workflowGroupKey;
    setHoveredGroupId(groupId ?? null);
    setRootDropActive(false);
  };

  const finishPointerDrag = (processId: string, x: number, y: number, cancelled = false) => {
    const element = document.elementFromPoint(x, y);
    if (!cancelled) {
      const source = processes.find((process) => process.id === processId);
      const targetProcessId = element?.closest<HTMLElement>("[data-workflow-process-id]")?.dataset.workflowProcessId;
      const target = targetProcessId ? processes.find((process) => process.id === targetProcessId) : null;
      if (source && target && source.groupId !== target.groupId) {
        void moveProcess(processId, target.groupId);
      } else if (source && !target && element?.closest(".workflow-root-dropzone")) {
        void moveProcess(processId, null);
      } else if (source && !target) {
        const groupId = element?.closest<HTMLElement>("[data-workflow-group-key]")?.dataset.workflowGroupKey;
        if (groupId !== undefined && groupId !== source.groupId) void moveProcess(processId, groupId ?? null);
      }
    }
    setDraggingProcessId(null);
    setHoveredProcessId(null);
    setHoveredGroupId(null);
    setRootDropActive(false);
    lastDragOverProcessRef.current = null;
  };

  const confirmDeleteProcess = async () => {
    if (!deleteProcess) return;
    setDeleting(true);
    setDeleteError("");
    try {
      await onDeleteProcess(deleteProcess);
      setDeleteProcess(null);
    } catch (error) {
      setDeleteError(error instanceof Error ? error.message : "删除失败，请稍后重试");
    } finally {
      setDeleting(false);
    }
  };

  const confirmGroup = async () => {
    if (!groupDialog) return;
    const name = groupNameValue.trim();
    if (!name || name.length > 60) {
      setGroupError("分组名称不能为空且不能超过 60 个字符");
      return;
    }
    setGroupSubmitting(true);
    setGroupError("");
    try {
      if (groupDialog.mode === "create") {
        const group = await onCreateGroup(name);
        setGroupCollapsed(group.id, false);
        window.setTimeout(() => {
          document.querySelector<HTMLElement>(
            `[data-workflow-group-key="${CSS.escape(group.id)}"] .workflow-group-collapse`,
          )?.focus();
        }, 0);
      } else if (groupDialog.groupId) {
        await onRenameGroup(groupDialog.groupId, name);
      }
      setGroupDialog(null);
    } catch (error) {
      setGroupError(error instanceof Error ? error.message : "保存分组失败，请稍后重试");
    } finally {
      setGroupSubmitting(false);
    }
  };

  const confirmDeleteGroup = async () => {
    if (!deleteGroup?.id) return;
    setDeleteGroupSubmitting(true);
    setDeleteGroupError("");
    try {
      await onDeleteGroup(deleteGroup.id);
      setDeleteGroup(null);
    } catch (error) {
      setDeleteGroupError(error instanceof Error ? error.message : "删除分组失败，请稍后重试");
    } finally {
      setDeleteGroupSubmitting(false);
    }
  };

  const closeCloneDialog = (restoreFocus = true) => {
    setCloneSource(null);
    setCloneResult(null);
    setCloneError("");
    if (restoreFocus) window.setTimeout(() => cloneTriggerRef.current?.focus(), 0);
  };

  const confirmCloneProcess = async () => {
    if (!cloneSource) return;
    const error = getFlowCloneNameError(cloneName, cloneSource.name, processes.map((process) => process.name));
    if (error) {
      setCloneError(error);
      return;
    }
    setCloneSubmitting(true);
    setCloneError("");
    try {
      const cloned = await onCloneProcess(cloneSource, cloneName.trim());
      setCloneResult({ id: cloned.id, name: cloned.name });
      if (cloned.groupId) setGroupCollapsed(cloned.groupId, false);
    } catch (error) {
      setCloneError(error instanceof Error ? error.message : "复制失败，请稍后重试");
    } finally {
      setCloneSubmitting(false);
    }
  };

  const confirmRenameProcess = async () => {
    if (!renameProcess) return;
    const nextName = renameName.trim();
    if (!nextName || nextName.length > 120) {
      setRenameError("流程名称不能为空且不能超过 120 个字符");
      return;
    }
    if (nextName === renameProcess.name.trim()) {
      setRenameError("新名称不能与当前流程名称相同");
      return;
    }
    if (processes.some((process) => process.id !== renameProcess.id && process.name.trim() === nextName)) {
      setRenameError("已存在同名流程");
      return;
    }
    setRenameSubmitting(true);
    setRenameError("");
    try {
      await onRenameProcess(renameProcess, nextName);
      setRenameProcess(null);
    } catch (error) {
      setRenameError(error instanceof Error ? error.message : "重命名失败，请稍后重试");
    } finally {
      setRenameSubmitting(false);
    }
  };

  const renderProcessRow = (process: AcademicProcess, sortIndex: number) => (
    <CompactWorkflowRow
      groups={groupOptions}
      dragging={draggingProcessId === process.id}
      dropTarget={hoveredProcessId === process.id && draggingProcessId !== process.id}
      highlighted={highlightedProcessId === process.id}
      key={process.id}
      moving={movingProcessIds.has(process.id)}
      onClone={(trigger) => { cloneTriggerRef.current = trigger; setCloneSource(process); setCloneName(createFlowCloneName(process.name)); setCloneError(""); setCloneResult(null); }}
      onDelete={() => { setDeleteError(""); setDeleteProcess(process); }}
      onPointerEnd={finishPointerDrag}
      onPointerMove={updatePointerDropTarget}
      onPointerStart={(processId) => {
        lastDragOverProcessRef.current = null;
        setHoveredProcessId(null);
        setHoveredGroupId(null);
        setRootDropActive(false);
        setDraggingProcessId(processId);
      }}
      onMove={(groupId) => moveProcess(process.id, groupId)}
      onOpen={() => onOpenProcess(process.id)}
      onPublishTemplate={() => { setPublishNotice(""); setPublishSource(process); }}
      onRename={() => { setRenameProcess(process); setRenameName(process.name); setRenameError(""); }}
      process={process}
      sortIndex={sortIndex}
      canPublishTemplate={account.capabilities.includes("account.manage")}
    />
  );

  return (
    <>

      <section className="drive-main">
        <header className="drive-topbar">
          <WorkspaceSidebarTrigger />
          <label className="drive-search"><WorkflowIcon name="search" /><input aria-label="搜索教务流程" disabled={importDialogOpen} onChange={(event) => setSearchValue(event.target.value)} placeholder="搜索教务流程" value={searchValue} /></label>
        </header>
        {flowTabs ? <div className="workspace-flow-tabs-row">{flowTabs}</div> : null}
        {importDialogOpen ? <Suspense fallback={<p role="status">正在打开文档创建工作区…</p>}><DocumentFlowImport onClose={() => setImportDialogOpen(false)} onCreated={(flow) => { setImportDialogOpen(false); onImportedProcess(flow); }} /></Suspense> : <section className="drive-panel academic-flow-panel" aria-label="教务流程">
          <div className="drive-breadcrumb"><strong>教务流程</strong></div>
          <div className="drive-tools workflow-page-tools">
            <div className="workflow-list-controls" aria-label="流程筛选和排序">
              {listMenuOptions.map(({ key, label, value, options }) => <div className="workflow-control-field" key={key}>
                <span>{label}</span>
                <div className={`workflow-menu${openListMenu === key ? " is-open" : ""}`}>
                  <button aria-expanded={openListMenu === key} aria-haspopup="listbox" className="workflow-menu-trigger" type="button" onClick={() => setOpenListMenu((current) => current === key ? null : key)}>{options.find((option) => option.value === value)?.label}<span aria-hidden="true">⌄</span></button>
                  {openListMenu === key ? <div className="workflow-menu-popover" role="listbox" aria-label={label}>
                    {options.map((option) => <button className={option.value === value ? "is-selected" : ""} key={option.value} role="option" aria-selected={option.value === value} type="button" onClick={() => { if (key === "status") setStatusFilter(option.value as typeof statusFilter); else setSortMode(option.value as typeof sortMode); setOpenListMenu(null); }}>{option.label}<span aria-hidden="true">{option.value === value ? "✓" : ""}</span></button>)}
                  </div> : null}
                </div>
              </div>)}
              {(statusFilter !== "all" || sortMode !== "newest" || searchValue) ? <button className="workflow-clear-filters" type="button" onClick={() => { setSearchValue(""); setStatusFilter("all"); setSortMode("newest"); }}>重置</button> : null}
            </div>
            {canManageGroups && <button className="workflow-new-group" onClick={() => { setGroupDialog({ mode: "create", groupId: null }); setGroupNameValue(""); setGroupError(""); }} type="button"><WorkflowIcon name="folderPlus" />新建组</button>}
            <button className="ai-create" onClick={() => setCreateMethodOpen(true)} type="button">创建流程</button>
          </div>
          {pageError ? <p className="workflow-page-error" role="alert">{pageError}</p> : null}
          {publishNotice ? <p className="workflow-publish-notice" role="status">{publishNotice}</p> : null}
          <div className="academic-flow-groups" aria-label="采集流程与分组">
            {groupViews.map((group) => {
              const allGroupProcesses = processes.filter((process) => process.groupId === group.id);
              const groupProcesses = visibleProcesses.filter((process) => process.groupId === group.id);
              return (
                <WorkflowGroupSection
                  collapsed={collapsedGroupKeys.has(group.id)}
                  count={allGroupProcesses.length}
                  dropTarget={hoveredGroupId === group.id}
                  group={group}
                  key={group.id}
                  onCollapsedChange={(collapsed) => setGroupCollapsed(group.id, collapsed)}
                  onCreateProcess={() => startCreateProcess(group.id)}
                  onDelete={() => { setDeleteGroup(group); setDeleteGroupError(""); }}
                  onRename={() => { setGroupDialog({ mode: "rename", groupId: group.id }); setGroupNameValue(group.name); setGroupError(""); }}
                  visibleCount={groupProcesses.length}
                >
                  {orderProcesses(groupProcesses).map(renderProcessRow)}
                </WorkflowGroupSection>
              );
            })}
            {draggingGroupedProcess ? (
              <div
                className={`workflow-root-dropzone${rootDropActive ? " is-drop-target" : ""}`}
              >松开后移到顶层</div>
            ) : null}
            {orderProcesses(rootProcesses).map(renderProcessRow)}
          </div>
        </section>}
      </section>

      {createMethodOpen ? <CreateMethodDialog
        onCancel={() => setCreateMethodOpen(false)}
        onDirect={() => { setCreateMethodOpen(false); startCreateProcess(null); }}
        onFromDocument={() => { setCreateMethodOpen(false); setImportDialogOpen(true); }}
      /> : null}
      {processDialogOpen ? <NameDialog error={processCreateError} title="创建流程" value={processNameValue} placeholder="请输入采集流程名称" onCancel={() => setProcessDialogOpen(false)} onConfirm={() => void confirmCreateProcess()} onValueChange={(value) => { setProcessNameValue(value); setProcessCreateError(""); }} submitting={processCreating} /> : null}
      {groupDialog ? <WorkflowGroupDialog error={groupError} mode={groupDialog.mode} onCancel={() => setGroupDialog(null)} onConfirm={() => void confirmGroup()} onValueChange={(value) => { setGroupNameValue(value); setGroupError(""); }} submitting={groupSubmitting} value={groupNameValue} /> : null}
      {publishSource ? <PublishWorkflowDialog process={publishSource} onClose={() => setPublishSource(null)} onPublished={(name) => {
        setPublishSource(null);
        setPublishNotice(`模板“${name}”已发布，可从左侧“流程模板”查看。`);
      }} /> : null}
      {deleteGroup ? (
        <div className="modal-backdrop" onClick={() => { if (!deleteGroupSubmitting) setDeleteGroup(null); }}>
          <section aria-labelledby="workflow-group-delete-title" className="rename-dialog workflow-group-delete-dialog" onClick={(event) => event.stopPropagation()} role="alertdialog">
            <h2 id="workflow-group-delete-title">删除空分组</h2>
            <p>确认删除“{deleteGroup.name}”？流程不会被删除；只有空分组能够执行此操作。</p>
            {deleteGroupError ? <p className="dialog-error" role="alert">{deleteGroupError}</p> : null}
            <div className="dialog-actions"><button disabled={deleteGroupSubmitting} onClick={() => setDeleteGroup(null)}>取消</button><button className="danger-action" disabled={deleteGroupSubmitting} onClick={() => void confirmDeleteGroup()}>{deleteGroupSubmitting ? "正在删除" : "删除分组"}</button></div>
          </section>
        </div>
      ) : null}
      {deleteProcess ? <FlowDeleteDialog error={deleteError} name={deleteProcess.name} onCancel={() => setDeleteProcess(null)} onConfirm={() => void confirmDeleteProcess()} submitting={deleting} /> : null}
      {renameProcess ? <NameDialog error={renameError} onCancel={() => { setRenameProcess(null); setRenameError(""); }} onConfirm={() => void confirmRenameProcess()} onValueChange={(value) => { setRenameName(value); setRenameError(""); }} placeholder="请输入新的流程名称" selectOnFocus submitting={renameSubmitting} submittingLabel="保存中" title="重命名流程" value={renameName} /> : null}
      {cloneSource ? <FlowCloneDialog error={cloneError} name={cloneName} onCancel={() => closeCloneDialog()} onConfirm={() => void confirmCloneProcess()} onEdit={() => { if (!cloneResult) return; const processId = cloneResult.id; closeCloneDialog(false); onOpenProcess(processId); }} onNameChange={(value) => { setCloneName(value); setCloneError(""); }} onStay={() => { if (cloneResult) setHighlightedProcessId(cloneResult.id); closeCloneDialog(); }} result={cloneResult} source={cloneSource} submitting={cloneSubmitting} /> : null}
    </>
  );
}
