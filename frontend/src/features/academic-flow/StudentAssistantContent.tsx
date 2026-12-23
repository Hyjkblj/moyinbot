import { useEffect, useRef, useState } from "react";
import { request } from "./api";
import type { StudentFlowSummary } from "../auth/authApi";
import type { AssistantSession, FillingReference } from "./WorkAssistantContext";
import { useFillingPreview } from "./useFillingPreview";
import { AssistantIcon } from "./AssistantIcon";

export type FillingPreviewState = ReturnType<typeof useFillingPreview>;

export function StudentAssistantContent({ session, preview, onLocate, onOpenFlow, onAsk }: {
  session: AssistantSession | null;
  preview: FillingPreviewState;
  onLocate: (fieldId: string) => void;
  onOpenFlow?: (flowId: string) => Promise<void>;
  onAsk: (message: string, fieldIds?: string[]) => void;
}) {
  return <div className="assistant-student-content">
    {session ? <>
      <section className="assistant-current-task" aria-label="当前任务状态">
        <h3>{session.nodeTitle}</h3>
        <p>{session.flowName}</p>
        <span>{session.statusLabel}</span>
        {session.auditSummary && <p>{session.auditSummary}</p>}
        {session.deadline && <small>截止 {new Date(session.deadline).toLocaleString("zh-CN")}</small>}
        <div className="assistant-reference-actions"><button type="button" onClick={() => onAsk(session.auditSummary ? "请解释当前节点的退回或审核异常说明，以及下一步应该如何处理。" : "请解释当前节点的填写要求和注意事项。")}><AssistantIcon name="chat" size={15} />问助手</button></div>
      </section>
      <FillingReferences session={session} preview={preview} onLocate={onLocate} onAsk={onAsk} />
    </> : <StudentFlowStates onOpenFlow={onOpenFlow} />}
  </div>;
}

function FillingReferences({ session, preview, onLocate, onAsk }: {
  session: AssistantSession; preview: FillingPreviewState; onLocate: (fieldId: string) => void;
  onAsk: (message: string, fieldIds?: string[]) => void;
}) {
  const empty = new Set(session.emptyFieldIds);
  const items = preview.data?.items.filter((item) => empty.has(item.fieldId)) ?? [];
  const readyCount = items.filter((item) => item.status === "ready").length;
  return <section className="assistant-filling-references" aria-label="当前填写参考">
    <div className="assistant-section-heading"><h3>当前填写参考</h3>
      {preview.enabled && <button disabled={preview.loading} onClick={preview.refresh} type="button"><AssistantIcon name="refresh" size={14} />刷新</button>}
    </div>
    {!session.referenceEnabled ? <p className="assistant-muted">当前节点不提供待填字段参考。</p>
      : !session.textFieldIds.length ? <p className="assistant-muted">此表没有可提供历史参考的文本字段。</p>
        : !session.emptyFieldIds.length ? <p className="assistant-muted">当前字段已填写，请核对后提交。</p>
          : preview.loading ? <p role="status" className="assistant-muted">正在读取你的填写参考…</p>
            : preview.error ? <p role="status" className="assistant-request-error">{preview.error}</p>
              : preview.stale ? <p role="status" className="assistant-muted">参考已过期，请刷新后查看。</p>
                : preview.data?.status === "unavailable" ? <p className="assistant-muted">历史参考暂不可用，请按实际情况填写。</p>
                  : preview.data ? <>
                    <p className="assistant-muted">{readyCount ? `${readyCount} 项可参考 · 请核对本次实际情况` : "暂无可靠建议，请按实际情况填写。"}</p>
                    {items.map((item) => <ReferenceRow key={`${preview.data!.asOf}:${item.fieldId}`} item={item} onLocate={onLocate} onAsk={onAsk} expiresAt={preview.expiresAt} />)}
                    {!items.length && <p className="assistant-muted">本组字段已填写，可查看其他组。</p>}
                    <small className="assistant-query-time">查询于 {new Date(preview.data.asOf).toLocaleTimeString("zh-CN", { hour: "2-digit", minute: "2-digit", second: "2-digit" })}</small>
                  </> : null}
    {preview.enabled && preview.pageCount > 1 && <nav className="assistant-reference-pages" aria-label="参考字段分组">
      <button disabled={preview.page === 0 || preview.loading} onClick={() => preview.setPage(preview.page - 1)} type="button">上一组</button>
      <span>{preview.page + 1} / {preview.pageCount} 组</span>
      <button disabled={preview.page + 1 >= preview.pageCount || preview.loading} onClick={() => preview.setPage(preview.page + 1)} type="button">下一组</button>
    </nav>}
  </section>;
}

function ReferenceRow({ item, onLocate, onAsk, expiresAt }: {
  item: FillingReference; onLocate: (fieldId: string) => void; expiresAt: number;
  onAsk: (message: string, fieldIds?: string[]) => void;
}) {
  const [copyState, setCopyState] = useState("");
  const alive = useRef(true);
  useEffect(() => { alive.current = true; return () => { alive.current = false; }; }, []);
  const ready = item.status === "ready" && item.suggestedValue !== null;
  const value = item.suggestedValue ?? "";
  const displayValue = item.unit && !value.endsWith(item.unit) ? `${value} ${item.unit}` : value;
  const summary = item.operation === "count_distinct_events" ? "有效登记已去重"
    : item.operation === "latest_value" ? "最近有效记录原值，未相加" : "";
  const copy = async () => {
    if (Date.now() >= expiresAt) { setCopyState("参考已过期，请刷新后复制。"); return; }
    try {
      if (!navigator.clipboard?.writeText) throw new Error("Clipboard unavailable");
      await navigator.clipboard.writeText(value);
      if (alive.current) setCopyState("已复制原值");
    } catch { if (alive.current) setCopyState("复制不可用，请选中参考值手动复制。"); }
  };
  return <article className="assistant-reference-row">
    <div className="assistant-reference-heading"><h4>{item.fieldLabel}</h4>{ready && <strong>{displayValue}</strong>}</div>
    <p>{ready ? summary : item.status === "conflict" ? "历史记录需要核对，暂不提供建议值。" : "暂无可靠历史，请按实际情况填写。"}</p>
    <div className="assistant-reference-actions">
      {ready && <button onClick={() => void copy()} type="button">复制原值</button>}
      <button onClick={() => onLocate(item.fieldId)} type="button">定位字段</button>
      <button onClick={() => onAsk(`请解释“${item.fieldLabel}”的历史参考和统计口径；没有可靠依据时请说明。`, [item.fieldId])} type="button">解释这个参考</button>
    </div>
    <details><summary>查看依据</summary><p>{item.basis}</p></details>
    {copyState && <small role="status">{copyState}</small>}
  </article>;
}

function StudentFlowStates({ onOpenFlow }: { onOpenFlow?: (flowId: string) => Promise<void> }) {
  const [flows, setFlows] = useState<StudentFlowSummary[] | null>(null);
  const [error, setError] = useState("");
  const [revision, setRevision] = useState(0);
  const [opening, setOpening] = useState<string | null>(null);
  const alive = useRef(true);
  useEffect(() => { alive.current = true; return () => { alive.current = false; }; }, []);
  useEffect(() => {
    const abort = new AbortController();
    setFlows(null); setError("");
    void request<StudentFlowSummary[]>("/api/workflow-runtime/flows", { signal: abort.signal, cache: "no-store" })
      .then((data) => { if (!abort.signal.aborted) setFlows(data); })
      .catch(() => { if (!abort.signal.aborted) setError("流程状态读取失败，请刷新重试。"); });
    return () => abort.abort();
  }, [revision]);
  const pending = flows?.filter((flow) => flow.status !== "completed") ?? [];
  const open = async (id: string) => {
    if (!onOpenFlow || opening) return;
    setOpening(id); setError("");
    try { await onOpenFlow(id); }
    catch { if (alive.current) setError("流程暂时无法打开，请刷新后重试。"); }
    finally { if (alive.current) setOpening(null); }
  };
  return <section className="assistant-flow-states" aria-label="本人的流程状态">
    <div className="assistant-section-heading"><h3><AssistantIcon name="flow" size={17} />我的流程</h3><button onClick={() => setRevision((value) => value + 1)} type="button"><AssistantIcon name="refresh" size={14} />刷新</button></div>
    {error ? <p role="status" className="assistant-request-error">{error}</p>
      : !flows ? <p role="status" className="assistant-muted">正在读取流程状态…</p>
        : !pending.length ? <p className="assistant-muted">当前没有未完成的流程。</p>
          : pending.slice(0, 12).map((flow) => <article key={flow.flowId}>
            <div><strong>{flow.name}</strong><small>{flow.status === "not_started" ? "尚未进入" : "进行中"}</small></div>
            {onOpenFlow && <button disabled={opening !== null} onClick={() => void open(flow.flowId)} type="button">{opening === flow.flowId ? "正在打开…" : "查看"}</button>}
          </article>)}
    {pending.length > 12 && <p className="assistant-muted">这里只展示前 12 个，请在“我的流程”查看全部。</p>}
  </section>;
}
