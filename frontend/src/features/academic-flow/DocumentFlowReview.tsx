import { DialogCloseButton } from "../../components/ui/DialogCloseButton";
import { useEffect, useRef, useState } from "react";
import { ImportEvidence } from "./ImportEvidence";
import { flowImportsApi, type FlowImport } from "./flowImportsApi";

export function DocumentFlowReview({ flowId, dirty, disabled, beforeReview }: {
  flowId: string; dirty: boolean; disabled: boolean; beforeReview: () => Promise<boolean>;
}) {
  const [task, setTask] = useState<FlowImport | null>(null);
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [comment, setComment] = useState("");
  const [checked, setChecked] = useState<boolean[]>([false, false, false]);
  const dialog = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    let cancelled = false;
    flowImportsApi.byFlow(flowId).then((next) => { if (!cancelled) setTask(next); })
      .catch((reason: unknown) => { if (!cancelled) setError(reason instanceof Error ? reason.message : "读取文档审核状态失败"); });
    return () => { cancelled = true; };
  }, [flowId, dirty]);
  useEffect(() => { if (open) dialog.current?.showModal(); }, [open]);
  const run = async (action: () => Promise<void>) => {
    setBusy(true); setError("");
    try { await action(); } catch (reason) { setError(reason instanceof Error ? reason.message : "审核失败"); }
    finally { setBusy(false); }
  };
  if (!task) return error ? <small role="alert">{error}</small> : null;
  const current = task.approvalCurrent && !dirty;
  return <>
    <button type="button" disabled={disabled || busy} onClick={() => void run(async () => {
      if (!await beforeReview()) return;
      const next = await flowImportsApi.byFlow(flowId);
      if (!next) throw new Error("导入关联已变化，请刷新流程");
      setTask(next); setChecked([false, false, false]); setComment(""); setOpen(true);
    })}>{busy ? "读取审核…" : current ? "文档审核已通过" : "文档审核"}</button>
    {error && !open ? <small role="alert">{error}</small> : null}
    {open ? <dialog ref={dialog} className="document-import-dialog" onCancel={(event) => { if (busy) event.preventDefault(); else setOpen(false); }}>
      <header><div><h2>核对文档生成流程</h2><p>请先在设计器完成微调。审核绑定当前已保存配置，修改后需重新确认。</p></div><DialogCloseButton type="button" aria-label="关闭文档审核" disabled={busy} onClick={() => setOpen(false)} /></header>
      <p className="document-import-hint">节点和截止时间来自当前草稿，原文标注来自导入时的候选。</p>
      <ImportEvidence task={task} />
      {task.reviewError && !task.requirementReviewIssues?.length ? <p className="dialog-error" role="alert">{task.reviewError}</p> : null}
      <fieldset className="document-import-checklist" disabled={busy}><legend>单人审核确认</legend>
        {["已核对原文与当前流程的字段、材料、节点和依赖", "已确认时间、审核方式、分支选项和所有待确认问题", "已确认学生名单和数据范围，准备人工发布"].map((label, index) => <label key={label}><input type="checkbox" checked={checked[index]} onChange={(event) => setChecked((values) => values.map((value, i) => i === index ? event.target.checked : value))} />{label}</label>)}
        <label>审核意见（驳回时必填）<textarea maxLength={4000} value={comment} onChange={(event) => setComment(event.target.value)} /></label>
      </fieldset>
      {error ? <p role="alert" className="dialog-error">{error}</p> : null}
      <footer><button type="button" disabled={busy} onClick={() => setOpen(false)}>继续微调</button>
        <button type="button" disabled={busy || !comment.trim() || !task.draftHash} onClick={() => void run(async () => { await flowImportsApi.review(task, "reject", comment); setTask(await flowImportsApi.byFlow(flowId)); setOpen(false); })}>驳回</button>
        <button type="button" className="primary-action" disabled={busy || !checked.every(Boolean) || !task.draftHash || Boolean(task.requirementReviewIssues?.length)} onClick={() => void run(async () => { await flowImportsApi.review(task, "approve", comment); setTask(await flowImportsApi.byFlow(flowId)); setOpen(false); })}>审核通过，返回发布</button>
      </footer>
    </dialog> : null}
  </>;
}
