import { useEffect, useState, type ReactNode } from "react";
import { ApiError } from "./api";
import { getTeacherAssistantSummary } from "./assistantApi";
import type { AssistantAction, TeacherAssistantSummary } from "./assistantProtocol";
import type { TeacherFlowSession } from "./WorkAssistantContext";
import { TeacherAssistantFlowList } from "./TeacherAssistantFlowList";
import { AssistantIcon } from "./AssistantIcon";

export function TeacherAssistantContent({ session, revision, onAsk, onAction, onOpenFlow, children }: {
  session: TeacherFlowSession | null;
  revision: number;
  onAsk: (question: string) => void;
  onAction: (action: AssistantAction) => void;
  onOpenFlow?: (flowId: string) => void;
  children: ReactNode;
}) {
  const [summary, setSummary] = useState<TeacherAssistantSummary | null>(null);
  const [error, setError] = useState("");
  const [loadedKey, setLoadedKey] = useState("");
  const [refresh, setRefresh] = useState(0);
  const versionId = session?.scope === "published_version" ? session.versionId : undefined;
  const flowId = session?.flowId;
  const queryKey = `${flowId ?? ""}:${versionId ?? ""}`;
  useEffect(() => {
    setSummary(null); setError("");
    if (!versionId || !flowId) return;
    const abort = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    let pending = false;
    const load = async () => {
      if (document.visibilityState === "hidden" || abort.signal.aborted || pending) return;
      pending = true;
      try {
        const data = await getTeacherAssistantSummary(versionId, AbortSignal.any([abort.signal, AbortSignal.timeout(8_000)]));
        if (abort.signal.aborted) return;
        if (data.versionId !== versionId || data.flowId !== flowId) throw new Error("流程版本已变化，请重新打开流程。");
        setSummary(data); setLoadedKey(`${flowId}:${versionId}`); setError("");
      } catch (reason) {
        if (abort.signal.aborted) return;
        setSummary(null);
        setError(reason instanceof ApiError && [401, 403, 404].includes(reason.status)
          ? "当前流程已无法访问，请返回流程或重新登录。" : "当前摘要暂不可用，可进入原进度页面查看。");
      } finally { pending = false; if (!abort.signal.aborted) timer = setTimeout(() => void load(), 30_000); }
    };
    const resume = () => { clearTimeout(timer); void load(); };
    void load();
    document.addEventListener("visibilitychange", resume);
    return () => { abort.abort(); clearTimeout(timer); document.removeEventListener("visibilitychange", resume); };
  }, [versionId, flowId, refresh, revision]);

  return <div className="assistant-teacher-content">
    {session ? <section className="assistant-teacher-summary" aria-label="当前流程摘要">
      <div className="assistant-section-heading"><h3>{session.flowName}</h3>{versionId && <button type="button" onClick={() => setRefresh((value) => value + 1)}><AssistantIcon name="refresh" size={14} />刷新</button>}</div>
      {session.publishedVersionId && <div className="assistant-scope-options" aria-label="助手解释的配置范围">
        <button type="button" aria-pressed={session.scope === "published_version"} onClick={() => session.changeScope("published_version")}>已发布版本</button>
        <button type="button" aria-pressed={session.scope === "saved_draft"} onClick={() => session.changeScope("saved_draft")}>已保存草稿</button>
      </div>}
      {session.scope === "saved_draft" ? <p className="assistant-muted">{session.publishedVersionId ? "已保存草稿 · 切到已发布版本查看进度" : "尚未发布 · 暂无运行进度"}</p>
        : error ? <p role="status" className="assistant-request-error">{error}</p>
          : !summary || loadedKey !== queryKey ? <p className="assistant-muted" role="status">正在读取当前流程摘要…</p>
            : <>
              <dl className="assistant-summary-counts">
                <div><dt>有效参与</dt><dd>{summary.participantCount ?? "—"}</dd></div>
                <div><dt>已完成</dt><dd>{summary.completedCount ?? "—"}</dd></div>
                <div><dt>已进入未完成</dt><dd>{summary.inProgressCount ?? "—"}</dd></div>
                <div><dt>未进入</dt><dd>{summary.notEnteredCount ?? "—"}</dd></div>
              </dl>
              <p className="assistant-summary-review">人工待审核：<strong>{summary.manualReviewItemCount ?? "暂不可统计"}</strong>{summary.manualReviewItemCount !== null ? " 项" : ""} · {summary.manualReviewStudentCount ?? "—"} 人</p>
              {!summary.complete && <p className="assistant-muted">{summary.unavailableReason || "部分摘要不可用，请进入原业务页面查看。"}</p>}
              <details className="assistant-summary-basis"><summary>统计口径</summary><p>本版本在当前有效名单下的运行状态；仅匹配有效注册学生。未进入不等于逾期。人工审核项数与去重人数分别统计。</p></details>
              <small className="assistant-query-time">查询于 {new Date(summary.asOf).toLocaleTimeString("zh-CN")}</small>
              <div className="assistant-reference-actions">{summary.actions.map((action) => <button type="button" key={action.id} onClick={() => onAction(action)}>{action.label}</button>)}</div>
            </>}
      <div className="assistant-reference-actions"><button type="button" onClick={() => onAsk(session.scope === "saved_draft" ? "请解释当前已保存流程的主要步骤和要求。" : "请解释当前流程进度和人工待审核数量的统计口径。")}><AssistantIcon name="chat" size={15} />问助手</button>
        {versionId && <button type="button" className="assistant-primary" onClick={session.openProgress}>查看完整进度</button>}
      </div>
    </section> : null}
    <TeacherAssistantFlowList revision={revision} onOpenFlow={onOpenFlow} />
    <section className="assistant-export-content" aria-label="我的导出任务">{children}</section>
  </div>;
}
