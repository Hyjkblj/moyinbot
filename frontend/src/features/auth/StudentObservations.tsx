import { useEffect, useRef, useState } from "react";
import "./studentObservations.css";

type Cursor = [string, number, string];
export type StudentObservationSection = "tasks" | "emotion" | "learning" | "timeline";
type Timeline = { items: { id: string; at: string; title: string; flowName: string | null; nodeName: string | null }[]; nextCursor: Cursor | null };
type Observations = {
  taskPerformance: { asOf: string; flows: { flowId: string; name: string; requiredNodes: number; completedNodes: number;
    submittedNodes: number; submissionCoverage: number | null; approvedAttempts: number; decidedAttempts: number;
    attemptPassRate: number | null; submissionCount: number; overdueNodes: number; medianSubmitHours: number | null;
    grades: { nodeName: string; score: number | null; maxScore: number | null }[] }[] };
  assessmentPreference: { enabled: boolean; emotionEnabled: boolean; trainingAllowed: boolean; version: number };
  emotionObservation: { status: string; message: string; enabled: boolean; available: boolean;
    observations?: { label: string; summary: string }[]; windowStart?: string; windowEnd?: string };
  learningAnalysis: { status: string; message: string; categories?: { category: string; categoryId: string; label: string;
    rubricGeneration: number; taskCount: number; questionCount: number; correctQuestions: number;
    awardedPoints: number; maxPoints: number; scoreRate: number | null }[]; mastery?: null;
    masteryMessage?: string; practice?: { taskNodes?: number; submissionCount?: number; repeatedNodes?: number;
      rejectionThenApprovedNodes?: number };
    subsequentAttempts?: { comparedNodes?: number; improvedNodes?: number; unchangedNodes?: number; decreasedNodes?: number };
    notes?: string[]; partial?: boolean };
  personalTimeline: Timeline;
};

const percent = (value: number | null) => value === null ? "暂无数据" : `${Math.round(value * 100)}%`;
async function load<T>(path: string): Promise<T> {
  const response = await fetch(path, { credentials: "include", cache: "no-store" });
  if (!response.ok) throw new Error("个人学习信息暂时无法读取，请稍后重试。");
  return response.json() as Promise<T>;
}

export function StudentObservations({ accountId, activeSection }: {
  accountId: number;
  activeSection: StudentObservationSection | null;
}) {
  const [data, setData] = useState<Observations | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [refresh, setRefresh] = useState(0);
  const [preferenceBusy, setPreferenceBusy] = useState(false);
  const requestGeneration = useRef(0);
  useEffect(() => {
    const generation = ++requestGeneration.current;
    let cancelled = false;
    setData(null); setError("");
    load<Observations>("/api/student/observations").then(value => { if (!cancelled) setData(value); })
      .catch(reason => { if (!cancelled) setError(reason.message); });
    return () => { cancelled = true; if (requestGeneration.current === generation) requestGeneration.current++; };
  }, [accountId, refresh]);
  const more = async () => {
    if (!data?.personalTimeline.nextCursor || busy) return;
    const generation = requestGeneration.current;
    setBusy(true); setError("");
    try {
      const next = await load<Timeline>(`/api/student/observations/timeline?cursor=${encodeURIComponent(JSON.stringify(data.personalTimeline.nextCursor))}`);
      if (generation !== requestGeneration.current) return;
      setData(current => current ? { ...current, personalTimeline: { items: [...current.personalTimeline.items, ...next.items], nextCursor: next.nextCursor } } : current);
    } catch (reason) { if (generation === requestGeneration.current) setError(reason instanceof Error ? reason.message : "时间线暂时无法读取。"); }
    finally { setBusy(false); }
  };
  const updatePreference = async (path: string, enabled: boolean) => {
    setPreferenceBusy(true); setError("");
    try {
      const response = await fetch(path, { method: "PUT", credentials: "include", cache: "no-store",
        headers: { "Content-Type": "application/json" }, body: JSON.stringify({ enabled }) });
      if (!response.ok) throw new Error(response.status === 409
        ? "情绪观察仍在独立验证，暂时无法开启。" : "设置未能保存，请稍后重试。");
      setRefresh(value => value + 1);
    } catch (reason) { setError(reason instanceof Error ? reason.message : "设置未能保存。"); }
    finally { setPreferenceBusy(false); }
  };
  return <div className="student-observations" aria-label="我的学习观察" hidden={activeSection === null}>
    {error ? <p role="status">{error} <button onClick={() => setRefresh(value => value + 1)}>重试</button></p> : null}
    <section className="student-observation-card" role="tabpanel" id="student-panel-tasks"
      aria-labelledby="student-tab-tasks" tabIndex={0} hidden={activeSection !== "tasks"}><h2>任务表现</h2>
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
    <section className="student-observation-card" role="tabpanel" id="student-panel-emotion"
      aria-labelledby="student-tab-emotion" tabIndex={0} hidden={activeSection !== "emotion"}><h2>情绪观察</h2>
      <p>{data?.emotionObservation.message ?? "正在读取情绪观察…"}</p>
      <p>只依据本人近期的纯文字表达，仅本人可见；聊天原文不会在此展示，也不会用于模型训练。</p>
      {data?.assessmentPreference.enabled && (data.emotionObservation.available || data.assessmentPreference.emotionEnabled) ? <label className="student-observation-toggle">
        <input type="checkbox" checked={data.assessmentPreference.emotionEnabled} disabled={preferenceBusy}
          onChange={event => void updatePreference("/api/student/observations/preferences/emotion", event.target.checked)} />
        <span>开启个人情绪观察</span>
      </label> : null}
      {data?.emotionObservation.observations?.map(item => <p key={item.label}>{item.label}：{item.summary}</p>)}
    </section>
    <section className="student-observation-card" role="tabpanel" id="student-panel-learning"
      aria-labelledby="student-tab-learning" tabIndex={0} hidden={activeSection !== "learning"}><h2>学习表现分析</h2>
      <p>{data?.learningAnalysis.message ?? "正在读取学习表现分析…"}</p>
      <p>开启后仅根据本人可见的任务记录计算学习表现，不向老师展示。</p>
      {data ? <label className="student-observation-toggle">
        <input type="checkbox" checked={data.assessmentPreference.enabled} disabled={preferenceBusy}
          onChange={event => void updatePreference("/api/student/observations/preferences", event.target.checked)} />
        <span>开启个人学习评估</span>
      </label> : null}
      {data?.learningAnalysis.categories?.map(item => <article key={item.categoryId}>
        <h3>{item.label}</h3><dl>
          <div><dt>任务数</dt><dd>{item.taskCount}</dd></div>
          <div><dt>累计得分</dt><dd>{item.awardedPoints} / {item.maxPoints}</dd></div>
          {item.questionCount > 0 ? <div><dt>单选和多选正确</dt><dd>{item.correctQuestions} / {item.questionCount}</dd></div> : null}
          <div><dt>得分率</dt><dd>{percent(item.scoreRate)}</dd></div>
        </dl>
      </article>)}
      {data?.learningAnalysis.practice && data.learningAnalysis.practice.taskNodes ? <dl>
        <div><dt>有效任务节点</dt><dd>{data.learningAnalysis.practice.taskNodes}</dd></div>
        <div><dt>提交次数</dt><dd>{data.learningAnalysis.practice.submissionCount ?? 0}</dd></div>
        <div><dt>有重复作答的节点</dt><dd>{data.learningAnalysis.practice.repeatedNodes ?? 0}</dd></div>
        <div><dt>审核退回后通过</dt><dd>{data.learningAnalysis.practice.rejectionThenApprovedNodes ?? 0}</dd></div>
      </dl> : null}
      {data?.learningAnalysis.subsequentAttempts?.comparedNodes ? <p>同一评分标准下的后续得分变化：提升 {data.learningAnalysis.subsequentAttempts.improvedNodes} 个节点，持平 {data.learningAnalysis.subsequentAttempts.unchangedNodes} 个，下降 {data.learningAnalysis.subsequentAttempts.decreasedNodes} 个。</p> : null}
      {data?.learningAnalysis.masteryMessage ? <p>{data.learningAnalysis.masteryMessage}</p> : null}
      {data?.learningAnalysis.notes?.map(note => <p key={note}>{note}</p>)}
      {data?.learningAnalysis.partial ? <p>本期记录较多，仅汇总最近一部分，结果可能不完整。</p> : null}
    </section>
    <section className="student-observation-card" role="tabpanel" id="student-panel-timeline"
      aria-labelledby="student-tab-timeline" tabIndex={0} hidden={activeSection !== "timeline"}><h2>个人时间线</h2>
      {data?.personalTimeline.items.length ? <ol>{data.personalTimeline.items.map(item => <li key={item.id}><time dateTime={item.at}>{new Date(item.at).toLocaleString("zh-CN")}</time><span>{item.title}{item.flowName ? ` · ${item.flowName}` : ""}{item.nodeName ? ` / ${item.nodeName}` : ""}</span></li>)}</ol> : <p>{data ? "暂无任务操作记录。" : "正在读取任务记录…"}</p>}
      {data?.personalTimeline.nextCursor ? <button onClick={() => void more()} disabled={busy}>{busy ? "正在读取…" : "查看更多"}</button> : null}
    </section>
  </div>;
}
