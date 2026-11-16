import { useEffect, useState } from "react";
import { ApiError } from "./api";
import { getTeacherAssistantFlows } from "./assistantApi";
import type { TeacherAssistantFlows } from "./assistantProtocol";

export function TeacherAssistantFlowList({ revision, onOpenFlow }: {
  revision: number;
  onOpenFlow?: (flowId: string) => void;
}) {
  const [offset, setOffset] = useState(0);
  const [refresh, setRefresh] = useState(0);
  const [data, setData] = useState<TeacherAssistantFlows | null>(null);
  const [loadedOffset, setLoadedOffset] = useState(-1);
  const [error, setError] = useState("");

  useEffect(() => {
    const abort = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    let pending = false;
    setData(null); setError("");
    const load = async () => {
      if (abort.signal.aborted || pending || document.visibilityState === "hidden") return;
      pending = true;
      try {
        const next = await getTeacherAssistantFlows(offset, AbortSignal.any([abort.signal, AbortSignal.timeout(8_000)]));
        if (abort.signal.aborted) return;
        setData(next); setLoadedOffset(offset); setError("");
      } catch (reason) {
        if (abort.signal.aborted) return;
        setData(null);
        const unauthorized = reason instanceof ApiError && [401, 403].includes(reason.status);
        setError(unauthorized ? "登录已失效或无权查看，请重新登录。" : "流程状态暂不可用，请刷新重试。");
        if (unauthorized) abort.abort();
      } finally {
        pending = false;
        if (!abort.signal.aborted) timer = setTimeout(() => void load(), 30_000);
      }
    };
    const resume = () => { clearTimeout(timer); void load(); };
    void load();
    document.addEventListener("visibilitychange", resume);
    return () => { abort.abort(); clearTimeout(timer); document.removeEventListener("visibilitychange", resume); };
  }, [offset, refresh, revision]);

  const current = loadedOffset === offset ? data : null;
  return <section className="assistant-flow-states assistant-teacher-flows" aria-label="我的流程">
    <div className="assistant-section-heading"><h3>我的流程</h3><button type="button" onClick={() => setRefresh((value) => value + 1)}>刷新</button></div>
    {error ? <p role="status" className="assistant-request-error">{error}</p>
      : !current ? <p role="status" className="assistant-muted">正在读取流程状态…</p>
        : !current.items.length ? <p className="assistant-muted">{offset ? "本页暂无流程。" : "暂无已发布流程。"}</p>
          : current.items.map((flow) => <article key={flow.versionId}>
            <div><strong>{flow.flowName}</strong>
              <p className="assistant-flow-progress">版本 {flow.versionNo} · 已完成 {flow.completedCount}/{flow.participantCount}
                {flow.participantCount > 0 && flow.completedCount === flow.participantCount && <span className="assistant-flow-completed">全部完成</span>}
              </p>
            </div>
            {onOpenFlow && <button type="button" onClick={() => onOpenFlow(flow.flowId)}>查看</button>}
          </article>)}
    {(offset > 0 || current?.hasMore) && <nav className="assistant-reference-pages" aria-label="流程分页">
      <button type="button" disabled={offset === 0} onClick={() => setOffset((value) => Math.max(0, value - 20))}>上一页</button>
      <span>第 {offset / 20 + 1} 页</span>
      <button type="button" disabled={!current?.hasMore || offset >= 10_000} onClick={() => setOffset((value) => value + 20)}>下一页</button>
    </nav>}
  </section>;
}
