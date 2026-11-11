import { useEffect, useState } from "react";
import "./studentObservations.css";

type Cursor = [string, number, string];
type Timeline = { items: { id: string; at: string; title: string; flowName: string | null; nodeName: string | null }[]; nextCursor: Cursor | null };
type Observations = {
  taskPerformance: { asOf: string; flows: { flowId: string; name: string; requiredNodes: number; completedNodes: number;
    submittedNodes: number; submissionCoverage: number | null; approvedAttempts: number; decidedAttempts: number;
    attemptPassRate: number | null; submissionCount: number; overdueNodes: number; medianSubmitHours: number | null;
    grades: { nodeName: string; score: number | null; maxScore: number | null }[] }[] };
  emotionObservation: { status: string; message: string };
  learningAnalysis: { status: string; message: string };
  personalTimeline: Timeline;
};

const percent = (value: number | null) => value === null ? "暂无数据" : `${Math.round(value * 100)}%`;
async function load<T>(path: string): Promise<T> {
  const response = await fetch(path, { credentials: "include", cache: "no-store" });
  if (!response.ok) throw new Error("个人学习信息暂时无法读取，请稍后重试。");
  return response.json() as Promise<T>;
}

export function StudentObservations({ accountId }: { accountId: number }) {
  const [data, setData] = useState<Observations | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [refresh, setRefresh] = useState(0);
  useEffect(() => {
    let cancelled = false;
    setData(null); setError("");
    load<Observations>("/api/student/observations").then(value => { if (!cancelled) setData(value); })
      .catch(reason => { if (!cancelled) setError(reason.message); });
    return () => { cancelled = true; };
  }, [accountId, refresh]);
  const more = async () => {
    if (!data?.personalTimeline.nextCursor || busy) return;
    setBusy(true); setError("");
    try {
      const next = await load<Timeline>(`/api/student/observations/timeline?cursor=${encodeURIComponent(JSON.stringify(data.personalTimeline.nextCursor))}`);
      setData(current => current ? { ...current, personalTimeline: { items: [...current.personalTimeline.items, ...next.items], nextCursor: next.nextCursor } } : current);
    } catch (reason) { setError(reason instanceof Error ? reason.message : "时间线暂时无法读取。"); }
    finally { setBusy(false); }
  };
  return <div className="student-observations" aria-label="我的学习观察">
    {error ? <p role="status">{error} <button onClick={() => setRefresh(value => value + 1)}>重试</button></p> : null}
    <section className="student-observation-card"><h2>任务表现</h2>
      {!data ? <p>{error ? "暂时无法读取" : "正在读取任务表现…"}</p> : data.taskPerformance.flows.length === 0 ? <p>暂无任务表现。</p> : data.taskPerformance.flows.map(flow => <article key={flow.flowId}>
        <h3>{flow.name}</h3><dl>
          <div><dt>节点进度</dt><dd>{flow.completedNodes} / {flow.requiredNodes}</dd></div>
          <div><dt>提交覆盖</dt><dd>{percent(flow.submissionCoverage)}（{flow.submittedNodes} / {flow.requiredNodes}）</dd></div>
          <div><dt>已判定提交通过率</dt><dd>{percent(flow.attemptPassRate)}（{flow.approvedAttempts} / {flow.decidedAttempts}）</dd></div>
          <div><dt>累计提交</dt><dd>{flow.submissionCount} 次</dd></div>
          <div><dt>逾期未完成节点</dt><dd>{flow.overdueNodes} 个</dd></div>
          <div><dt>开放至提交的中位耗时</dt><dd>{flow.medianSubmitHours === null ? "暂无数据" : `${flow.medianSubmitHours.toFixed(1)} 小时`}</dd></div>
        </dl>{flow.grades.map((grade, index) => <p key={index}>{grade.nodeName}：{grade.score ?? "未评分"} / {grade.maxScore ?? "—"}</p>)}
      </article>)}
    </section>
    <section className="student-observation-card"><h2>情绪观察</h2><p>{data?.emotionObservation.message ?? "尚未开放情绪观察，暂时无法判断。"}</p></section>
    <section className="student-observation-card"><h2>学习表现分析</h2><p>{data?.learningAnalysis.message ?? "尚未开放学习表现分析，暂时无法判断。"}</p></section>
    <section className="student-observation-card"><h2>个人时间线</h2>
      {data?.personalTimeline.items.length ? <ol>{data.personalTimeline.items.map(item => <li key={item.id}><time dateTime={item.at}>{new Date(item.at).toLocaleString("zh-CN")}</time><span>{item.title}{item.flowName ? ` · ${item.flowName}` : ""}{item.nodeName ? ` / ${item.nodeName}` : ""}</span></li>)}</ol> : <p>{data ? "暂无任务操作记录。" : "正在读取任务记录…"}</p>}
      {data?.personalTimeline.nextCursor ? <button onClick={() => void more()} disabled={busy}>{busy ? "正在读取…" : "查看更多"}</button> : null}
    </section>
  </div>;
}
