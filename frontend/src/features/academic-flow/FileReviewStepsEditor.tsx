import { createContext, useContext, useEffect, useRef, useState, type ComponentProps } from "react";
import { createPortal } from "react-dom";
import { AuditScriptSelector } from "./AuditScriptSelector";
import { toNodeAuditScriptSelection } from "./auditScripts";
import { rememberReviewSteps, restoreReviewScript, recoverRemovedReviewStep } from "./fileReviewConfigHistory";
import { NodeModelSelector } from "./NodeModelSelector";
import { AuditScriptTest } from "./AuditScriptTest";
import type { AcademicFlowNode, FileReviewStep } from "../../types";
import { MemoryReviewSettings } from "./MemoryReviewSettings";

type ReviewMenuKind = "ai" | "score" | "manual" | "memory";
type MemoryReview = AcademicFlowNode["consistencyReview"];
type FileReviewStepsEditorProps = ComponentProps<typeof AuditScriptSelector> & {
  flowId?: string;
  consistencyReview?: MemoryReview;
  memoryOnly?: boolean;
  memoryReviewAvailable?: boolean;
  memoryReviewPublished?: boolean;
  onConsistencyReviewChange?: (review: MemoryReview) => void;
};

export function fileReviewSteps(node: AcademicFlowNode): FileReviewStep[] {
  if (node.kind === "confirmation" && !node.fileReviewSteps) {
    if (!node.scanAuditEnabled) return [];
    const kind = node.scanAuditMode === "score" ? "score" : "ai";
    return [{ id: `legacy-image-${node.id}`, kind,
      auditScriptId: kind === "score" ? "image-visual-score-audit" : "image-visual-audit",
      auditScriptName: kind === "score" ? "图片视觉打分" : "图片视觉审核", auditScriptType: "py",
      auditScriptParams: kind === "score"
        ? { scoringPrompt: node.scanAuditPrompt ?? "", passThreshold: node.scanAuditThreshold ?? 60 }
        : { reviewPrompt: node.scanAuditPrompt ?? "" }, auditModelCardId: node.auditModelCardId }];
  }
  return (node.fileReviewSteps ?? (node.auditScriptId ? ["ai"] : [])).map((step, index) => typeof step === "string" ? {
    id: `legacy-${index}`, kind: step,
    ...(step === "ai" ? { auditScriptId: node.auditScriptId, auditScriptName: node.auditScriptName,
      auditScriptType: node.auditScriptType, auditScriptParams: node.auditScriptParams,
      auditScriptAcceptedExtensions: node.auditScriptAcceptedExtensions, auditModelCardId: node.auditModelCardId } : {}),
  } : step);
}

export function fileReviewAcceptedExtensions(node: AcademicFlowNode): string[] | null {
  // Only active rules constrain uploads. Legacy rules are resolved by fileReviewSteps;
  // stale node metadata and a removed/unselected rule must not lock the picker.
  const accepted = fileReviewSteps(node)
    .filter((step) => step.kind !== "manual" && step.auditScriptId && step.auditScriptAcceptedExtensions?.length)
    .map((step) => step.auditScriptAcceptedExtensions!.map((ext) => `.${ext.replace(/^\./, "").toLowerCase()}`));
  return accepted.length ? accepted[0].filter((ext) => accepted.every((list) => list.includes(ext))) : null;
}

export function hasSequentialManualReview(node: AcademicFlowNode | undefined): boolean {
  return Boolean(node && ["file", "confirmation"].includes(node.kind)
    && fileReviewSteps(node).some((step) => step.kind === "manual"));
}

function requiresReviewModel(step: FileReviewStep): boolean {
  return step.kind === "score" || ["docx-markdown-completion-audit", "docx-layout-visual-audit", "image-visual-audit"].includes(step.auditScriptId ?? "");
}

export function fileReviewError(node: AcademicFlowNode): string | null {
  for (const [index, step] of fileReviewSteps(node).entries()) {
    if (step.kind === "manual") continue;
    if (!step.auditScriptId) return `请为第 ${index + 1} 步选择审核规则`;
    if (requiresReviewModel(step) && !step.auditModelCardId)
      return `请为第 ${index + 1} 步选择审核模型`;
  }
  return null;
}

export const ReviewSettingsPanelContext = createContext<HTMLElement | null>(null);

export function FileReviewStepsEditor(props: FileReviewStepsEditorProps) {
  const panel = useContext(ReviewSettingsPanelContext);
  return panel ? createPortal(<FileReviewStepsFields {...props} />, panel) : null;
}

function FileReviewStepsFields(props: FileReviewStepsEditorProps) {
  const {
    node, disabled = false, onChange, consistencyReview, memoryOnly = false,
    memoryReviewAvailable = false, memoryReviewPublished = false, onConsistencyReviewChange, flowId,
  } = props;
  const [adding, setAdding] = useState(false);
  const steps = memoryOnly ? [] : fileReviewSteps(node);
  const memoryReviewActive = Boolean(consistencyReview);
  const [memoryCardAdded, setMemoryCardAdded] = useState(false);
  const [previousMemoryReview, setPreviousMemoryReview] = useState<MemoryReview>();
  const showMemoryCard = memoryReviewActive || memoryCardAdded;
  const menuOptions: { kind: ReviewMenuKind; title: string; description: string; disabled?: boolean }[] = memoryOnly
    ? showMemoryCard ? [] : [{
      kind: "memory", title: "记忆审核", description: "对照学生本人已有记忆核对填写内容",
      disabled: !memoryReviewAvailable,
    }]
    : [
      { kind: "ai", title: "AI 通过/不通过", description: "按所选规则自动检查" },
      { kind: "score", title: "AI 评分 0–100", description: "评分达到阈值后通过" },
      { kind: "manual", title: "人工审核", description: "由流程发布者审核" },
      ...(onConsistencyReviewChange && !showMemoryCard ? [{
        kind: "memory" as const,
        title: "记忆审核",
        description: memoryReviewAvailable ? "对照学生本人已有记忆核对填写内容" : "请选择 Excel、DOCX、PDF、PPTX、TXT、Markdown、CSV 或 TSV",
        disabled: !memoryReviewAvailable,
      }] : []),
    ];
  const showFileSteps = !memoryOnly && !(node.kind === "file" && memoryReviewActive);
  const listRef = useRef<HTMLOListElement>(null);
  const memoryCardRef = useRef<HTMLDivElement>(null);
  const dragRef = useRef<{ id: string; targetId: string; after: boolean } | null>(null);
  const [drag, setDrag] = useState<typeof dragRef.current>(null);
  const cancelDrag = () => { dragRef.current = null; setDrag(null); };
  useEffect(cancelDrag, [node.id, disabled]);
  useEffect(() => {
    setMemoryCardAdded(false);
    setPreviousMemoryReview(undefined);
  }, [node.id]);
  const legacySteps = !node.fileReviewSteps || node.fileReviewSteps.some((step) => typeof step === "string");
  const history = rememberReviewSteps(node.fileReviewConfigHistory, steps);
  const save = (next: FileReviewStep[]) => {
    const extensions = fileReviewAcceptedExtensions({ ...node, fileReviewSteps: next });
    const selected = node.fileExtensions.split(",").map((ext) => `.${ext.trim().replace(/^\./, "").toLowerCase()}`).filter((ext) => ext !== ".");
    const selectedExtensions = selected.length && selected.every((ext) => extensions?.includes(ext)) ? selected : extensions;
    onChange({ ...toNodeAuditScriptSelection(null), auditModelCardId: undefined, fileReviewSteps: next,
      fileReviewConfigHistory: rememberReviewSteps(history, next),
      ...(node.kind === "confirmation" ? { scanAuditEnabled: false, scanAuditMode: undefined,
        scanAuditPrompt: "", scanAuditThreshold: undefined } : {}),
      ...(node.kind === "file" && extensions?.length ? { fileExtensions: node.templateAsset ? node.templateAsset.originalName.split(".").pop()!.toLowerCase() : selectedExtensions!.map((ext) => ext.replace(/^\./, "")).join(", ") } : {}),
    });
  };
  const update = (id: string, patch: Partial<Omit<FileReviewStep, "kind" | "id">>) => {
    if (disabled && legacySteps) {
      onChange(patch);
      return;
    }
    save(steps.map((step) => step.id === id ? restoreReviewScript(step, patch, history) : step));
  };
  const pickerRef = useRef<HTMLDivElement>(null);
  const menuRef = useRef<HTMLDivElement>(null);
  const [menuPosition, setMenuPosition] = useState({ top: 0, left: 0 });
  const toggleRef = useRef<HTMLButtonElement>(null);
  useEffect(() => { setAdding(false); }, [node.id, disabled, memoryReviewActive]);
  useEffect(() => {
    if (!adding) return;
    const outside = (event: PointerEvent) => {
      if (!pickerRef.current?.contains(event.target as Node) && !menuRef.current?.contains(event.target as Node)) setAdding(false);
    };
    const close = () => setAdding(false);
    document.addEventListener("pointerdown", outside);
    window.addEventListener("resize", close);
    document.addEventListener("scroll", close, true);
    return () => {
      document.removeEventListener("pointerdown", outside);
      window.removeEventListener("resize", close);
      document.removeEventListener("scroll", close, true);
    };
  }, [adding]);
  const move = (index: number, offset: number) => {
    if (disabled || index + offset < 0 || index + offset >= steps.length) return;
    const next = [...steps];
    [next[index], next[index + offset]] = [next[index + offset], next[index]];
    save(next);
  };
  return <section className="file-review-steps" aria-label="审核流程">
    <header>
      <div className="file-review-heading"><span className="file-review-heading-icon" aria-hidden="true">☑</span><strong>审核</strong>
        {steps.length > 0 && showFileSteps ? <small>{steps.length} 个步骤 · 按顺序执行</small> : <small className="file-review-optional">可选</small>}
      </div>
      {!disabled && !memoryReviewActive && menuOptions.length > 0 ? <div className="file-review-picker" ref={pickerRef} onBlur={(event) => {
        if (!event.currentTarget.contains(event.relatedTarget as Node | null) && !menuRef.current?.contains(event.relatedTarget as Node | null)) setAdding(false);
      }} onKeyDown={(event) => {
        if (event.key === "Escape" && adding) { event.stopPropagation(); setAdding(false); toggleRef.current?.focus(); }
      }}>
        <button ref={toggleRef} className="file-review-add" type="button" aria-expanded={adding} onClick={() => {
          const rect = toggleRef.current!.getBoundingClientRect();
          const height = menuOptions.length * 66 + 16;
          setMenuPosition({ left: Math.max(8, Math.min(rect.right - 222, window.innerWidth - 230)), top: rect.bottom + height + 8 < window.innerHeight ? rect.bottom + 6 : Math.max(8, rect.top - height - 6) });
          setAdding(!adding);
        }}>＋ 添加审核 <span aria-hidden="true">⌄</span></button>
        {adding ? createPortal(<div ref={menuRef} style={menuPosition} className="file-review-add-options" role="group" aria-label="选择审核类型">{menuOptions.map(({ kind: type, title, description, disabled: optionDisabled }) => <button key={type} disabled={optionDisabled} type="button" onClick={() => {
          if (type === "memory") {
            setMemoryCardAdded(true);
            setAdding(false);
            requestAnimationFrame(() => memoryCardRef.current?.querySelector<HTMLButtonElement>('[role="switch"]')?.focus());
            return;
          }
          const recovered = recoverRemovedReviewStep(history, steps, type);
          if (recovered) {
            save([...steps, recovered]); setAdding(false); toggleRef.current?.focus();
            return;
          }
          const id = globalThis.crypto?.randomUUID?.()
            ?? `review-${Date.now()}-${Math.random().toString(36).slice(2, 10)}`;
          const image = node.kind === "confirmation";
          const scriptId = image ? (type === "score" ? "image-visual-score-audit" : "image-visual-audit") : "document-score-audit";
          save([...steps, { id, kind: type, ...(type !== "manual" && (image || type === "score") ? {
            auditScriptId: scriptId, auditScriptName: image ? (type === "score" ? "图片视觉打分" : "图片视觉审核") : "DOCX 内容评分",
            auditScriptType: "py" as const, auditScriptAcceptedExtensions: image ? [".jpg", ".jpeg", ".png", ".pdf"] : [".docx", ".pdf"],
            auditScriptParams: image ? (type === "score" ? { passThreshold: 60, scoringPrompt: "请依据材料完整性和任务要求评分。" } : { reviewPrompt: "请检查扫描图片是否完整、清晰，并符合材料要求。" }) : { passThreshold: 60, scoringPrompt: "# 评分标准\n\n请从内容完整性、逻辑和表达规范三个方面评分，并说明扣分原因。" },
          } : {}) }]); setAdding(false); toggleRef.current?.focus();
        }}><span className="file-review-type-icon" aria-hidden="true">{type === "memory" ? <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7"><path d="M4.5 5.5h6a2 2 0 0 1 2 2v11h-6a2 2 0 0 0-2 2z" /><path d="M19.5 5.5h-5a2 2 0 0 0-2 2v11h5a2 2 0 0 1 2 2z" /></svg> : type !== "manual" ? "✦" : <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7"><circle cx="12" cy="8" r="3.5" /><path d="M5 21v-2a7 7 0 0 1 14 0v2Z" /></svg>}</span><span><strong>{title}</strong><small>{description}</small></span></button>)}</div>, document.body) : null}
      </div> : null}
    </header>
    {showMemoryCard && onConsistencyReviewChange ? <div className="file-review-step-body" ref={memoryCardRef}>
      <MemoryReviewSettings kind={node.kind} templateName={node.templateAsset?.originalName} flowId={flowId} nodeKey={node.id} review={consistencyReview ?? previousMemoryReview}
        presentation="review-card" enabled={memoryReviewActive} canEnable={memoryReviewAvailable}
        published={memoryReviewPublished} disabled={disabled || memoryReviewPublished}
        onToggle={() => {
          setMemoryCardAdded(true);
          if (consistencyReview) setPreviousMemoryReview(consistencyReview);
          onConsistencyReviewChange?.(consistencyReview ? undefined : previousMemoryReview ?? { mode: "enforce", ruleText: "" });
        }}
        onChange={(review) => {
          if (memoryReviewActive) onConsistencyReviewChange?.(review);
          else setPreviousMemoryReview(review);
        }}
        onRemove={() => {
          setMemoryCardAdded(false);
          setPreviousMemoryReview(undefined);
          if (memoryReviewActive) onConsistencyReviewChange(undefined);
        }} />
    </div> : null}
    <ol ref={listRef}>{showFileSteps ? steps.map((step, index) => <li key={step.id} data-review-step-id={step.id}
      className={`${drag?.id === step.id ? "is-dragging" : ""}${drag && drag.targetId === step.id && drag.id !== step.id ? (drag.after ? " drop-after" : " drop-before") : ""}`}>
      <span className="file-review-step-number">{index + 1}</span>
      <div className="file-review-step-body">
        {!disabled ? <button type="button" className="file-review-drag-handle" disabled={steps.length < 2}
          aria-label={`拖动调整第 ${index + 1} 个审核步骤顺序，也可使用上下方向键`} title="拖动排序"
          onKeyDown={event => {
            if (event.key === "ArrowUp" || event.key === "ArrowDown") {
              event.preventDefault(); event.stopPropagation(); move(index, event.key === "ArrowUp" ? -1 : 1);
            }
          }}
          onPointerDown={event => {
            if (event.button !== 0) return;
            event.preventDefault(); event.stopPropagation(); event.currentTarget.focus();
            event.currentTarget.setPointerCapture(event.pointerId);
            dragRef.current = { id: step.id, targetId: step.id, after: false };
            setDrag(dragRef.current);
          }}
          onPointerMove={event => {
            if (!dragRef.current) return;
            const row = document.elementFromPoint(event.clientX, event.clientY)?.closest<HTMLElement>("[data-review-step-id]");
            if (!row || !listRef.current?.contains(row)) return;
            const rect = row.getBoundingClientRect();
            dragRef.current = { ...dragRef.current, targetId: row.dataset.reviewStepId!, after: event.clientY > rect.top + rect.height / 2 };
            setDrag(dragRef.current);
          }}
          onPointerUp={event => {
            const pending = dragRef.current;
            cancelDrag();
            if (event.currentTarget.hasPointerCapture(event.pointerId)) event.currentTarget.releasePointerCapture(event.pointerId);
            if (!pending || pending.id === pending.targetId) return;
            if (!listRef.current?.contains(document.elementFromPoint(event.clientX, event.clientY))) return;
            const moved = steps.find(item => item.id === pending.id);
            const next = steps.filter(item => item.id !== pending.id);
            const target = next.findIndex(item => item.id === pending.targetId);
            if (!moved || target < 0) return;
            next.splice(target + (pending.after ? 1 : 0), 0, moved);
            save(next);
          }}
          onPointerCancel={cancelDrag} onLostPointerCapture={cancelDrag}>
          <svg aria-hidden="true" width="12" height="18" viewBox="0 0 12 18" fill="currentColor">{[4, 9, 14].map(y => <g key={y}><circle cx="3" cy={y} r="1.3" /><circle cx="9" cy={y} r="1.3" /></g>)}</svg>
        </button> : null}
        <header><div className="file-review-step-title"><span className="file-review-type-icon" aria-hidden="true">{step.kind !== "manual" ? "✦" : <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7"><circle cx="12" cy="8" r="3.5" /><path d="M5 21v-2a7 7 0 0 1 14 0v2Z" /></svg>}</span><div><strong>{step.kind === "ai" ? "AI 通过/不通过" : step.kind === "score" ? "AI 评分 0–100" : "人工审核"}</strong><small>{index === 0 ? "学生提交后开始" : "上一步通过后开始"}</small></div></div><div className="file-review-step-actions">
          <button type="button" disabled={disabled} aria-label="删除审核步骤" onClick={() => save(steps.filter((item) => item.id !== step.id))}>×</button>
        </div></header>
        {step.kind !== "manual" ? <>
          <AuditScriptSelector {...props} parameters={undefined} node={{ ...node, ...step, id: `${node.id}-${step.id}`, kind: node.kind, auditScriptName: step.auditScriptName ?? "", auditScriptType: step.auditScriptType ?? node.auditScriptType }}
            selectionRequired scoreOnly={node.kind === "file" && step.kind === "score"}
            allowedScriptIds={node.kind === "confirmation" ? [step.kind === "score" ? "image-visual-score-audit" : "image-visual-audit"] : undefined}
            onChange={(patch) => {
              const { fileExtensions: _extensions, kind: _kind, id: _id, ...selection } = patch;
              update(step.id, selection);
            }} />
          <div className="file-review-step-model">
            {requiresReviewModel(step) ? <NodeModelSelector value={step.auditModelCardId ?? null} disabled={props.parameterDisabled ?? disabled} onChange={(cardId) => update(step.id, { auditModelCardId: cardId ?? undefined })} /> : null}
            <AuditScriptTest key={`${node.id}-${step.id}-${step.auditScriptId}`} step={step}
              onParametersChange={params => update(step.id, { auditScriptParams: params })}
              disabled={(props.parameterDisabled ?? disabled) || (requiresReviewModel(step) && !step.auditModelCardId)} />
          </div>
        </> : null}
      </div>
    </li>) : null}</ol>
    {!memoryOnly || !showMemoryCard ? <p className={`file-review-status${steps.length && showFileSteps ? " has-steps" : ""}`}><span aria-hidden="true">ⓘ</span>
      {memoryReviewActive ? node.kind === "file" ? "记忆审核启用期间，本节点其他文件审核步骤暂停。" : "学生正式提交后按规则核对本人记忆，不一致时退回修改。"
        : steps.length ? "任一步退回后暂停后续审核；重新提交从第一步开始。"
          : memoryOnly ? "未添加记忆审核，节点按现有流程继续。" : "未添加审核，提交后自动通过。"}
    </p> : null}
  </section>;
}
