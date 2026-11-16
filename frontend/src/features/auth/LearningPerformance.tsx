import { useState } from "react";
import { Badge, BehaviorRadar, Empty, Info, Meter, Ring, ScoreLine } from "./ObservationCharts";
import { dateText, formatNumber, ratio } from "./observationTypes";
import type { LearningAnalysis } from "./observationTypes";

export function LearningPerformance({ learning, enabled, preferenceBusy, onToggle, onOpenFlow, opening }: {
  learning: LearningAnalysis; enabled: boolean; preferenceBusy: boolean; onToggle: (enabled: boolean) => void;
  onOpenFlow: (flowId: string) => void; opening: boolean;
}) {
  const [seriesId, setSeriesId] = useState("");
  const [pointId, setPointId] = useState("");
  const [categoryId, setCategoryId] = useState("");
  const series = learning.scoreSeries?.find(item => item.id === seriesId) ?? learning.scoreSeries?.[0];
  const point = series?.points.find(item => item.id === pointId) ?? series?.points[series.points.length - 1];
  const index = series?.points.findIndex(item => item.id === point?.id) ?? -1;
  const previous = index > 0 ? series?.points[index - 1] : null;
  const difference = point && previous && previous.maxScore === point.maxScore ? point.score - previous.score : null;
  const categories = point?.categories ?? [];
  const category = categories.find(item => item.category === categoryId);
  const practice = learning.practice;
  return <>
    <div className="learning-toolbar"><span>{enabled ? "近 30 天" : "个人学习评估"}</span><label className="insight-switch"><span>{enabled ? "评估已开启" : "开启个人评估"}</span><input type="checkbox" checked={enabled} disabled={preferenceBusy} onChange={event => onToggle(event.target.checked)} /><span className="switch-track" aria-hidden="true" /></label></div>
    {!enabled ? <section className="insight-card"><Empty title="开启后，查看自己的学习变化"><p>仅使用本人可见任务记录，可随时关闭。</p><button className="insight-button primary" disabled={preferenceBusy} onClick={() => onToggle(true)}>{preferenceBusy ? "正在开启…" : "开启个人评估"}</button></Empty></section> : <>
      <div className="insight-summary"><div><span>有效任务节点</span><strong>{practice?.taskNodes ?? "—"}<small> 个</small></strong></div><div><span>有效提交</span><strong>{practice?.submissionCount ?? "—"}<small> 次</small></strong></div><div><span>再次作答节点</span><strong>{practice?.repeatedNodes ?? "—"}<small> 个</small></strong></div><div className="summary-meta"><Badge>仅本人可见</Badge>{learning.partial ? <Badge>部分记录</Badge> : null}</div></div>
      <div className="insight-grid learning-grid">
        <section className="insight-card learning-trend"><div className="insight-card-heading"><h2>同项成绩趋势</h2>{series ? <label className="insight-select"><span className="sr-only">选择答题任务</span><select value={series.id} onChange={event => { setSeriesId(event.target.value); setPointId(""); setCategoryId(""); }}>{learning.scoreSeries?.map(item => <option key={item.id} value={item.id}>{item.flowName} · {item.nodeName}</option>)}</select></label> : null}</div>
          {series && point ? <><div className="score-trend-head"><div><strong>{series.nodeName}</strong><span>{dateText(point.submittedAt, true)}</span></div><b>{formatNumber(point.score)}<small> / {formatNumber(point.maxScore)} 分</small></b></div><ScoreLine points={series.points} selected={point.id} onSelect={setPointId} />
            <label className="insight-select score-attempt-picker"><span className="sr-only">选择作答记录</span><select value={point.id} onChange={event => setPointId(event.target.value)}>{series.points.map(item => <option value={item.id} key={item.id}>第 {item.attemptNo} 次 · {formatNumber(item.score)} 分 · {dateText(item.submittedAt)}</option>)}</select></label>
            <div className="score-trend-footer"><span>{difference === null ? "暂无可比上次记录" : `相比上次 ${difference > 0 ? "+" : ""}${formatNumber(difference)} 分`}</span><button className="insight-link" disabled={opening} onClick={() => onOpenFlow(series.flowId)}>查看任务 <span aria-hidden="true">→</span></button></div>
          </> : <Empty title="暂无可展示的成绩"><p>完成答题且成绩开放后显示。</p></Empty>}
          <Info title="成绩口径"><p>仅连接同一任务、同一重置周期的有效作答；历史分数按当前评分标准计算。</p></Info>
        </section>
        <section className="insight-card learning-score"><div className="insight-card-heading"><h2>所选作答</h2>{point && series?.passingScore != null ? <Badge tone={point.score >= series.passingScore ? "good" : "bad"}>{point.score >= series.passingScore ? "已达标" : "未达标"}</Badge> : <Badge>未设分档</Badge>}</div>
          <Ring label="本次得分率" value={point ? ratio(point.score, point.maxScore) : null} count={point ? `${formatNumber(point.score)} / ${formatNumber(point.maxScore)} 分` : "暂无成绩"} />
          {point ? <dl className="insight-detail-stats"><div><dt>作答次数</dt><dd>第 {point.attemptNo} 次</dd></div><div><dt>提交日期</dt><dd>{dateText(point.submittedAt)}</dd></div><div><dt>与上次相比</dt><dd>{difference === null ? "—" : `${difference > 0 ? "+" : ""}${formatNumber(difference)} 分`}</dd></div></dl> : null}
        </section>
        <section className="insight-card"><div className="insight-card-heading"><h2>当前任务行为</h2><Info><p>当前可见任务的实际比例，不生成综合能力分。</p><dl>{learning.behaviorMetrics?.map(metric => <div key={metric.id}><dt>{metric.label}</dt><dd>{metric.numerator} / {metric.denominator}</dd></div>)}</dl></Info></div><BehaviorRadar metrics={learning.behaviorMetrics ?? []} /></section>
        <section className="insight-card"><div className="insight-card-heading"><h2>本次题型表现</h2>{point ? <span className="insight-secondary">第 {point.attemptNo} 次作答</span> : null}</div>
          {categories.length ? <><div className="category-bars">{categories.map(item => <button type="button" key={item.category} aria-pressed={categoryId === item.category} className={categoryId === item.category ? "is-selected" : ""} onClick={() => setCategoryId(categoryId === item.category ? "" : item.category)}><Meter label={item.label} value={ratio(item.awardedPoints, item.maxPoints)} text={`${formatNumber(item.awardedPoints)}/${formatNumber(item.maxPoints)}`} /></button>)}</div>
            {category ? <div className="category-detail" aria-live="polite"><strong>{category.label}</strong><span>得分 {formatNumber(category.awardedPoints)} / {formatNumber(category.maxPoints)} 分</span></div> : null}
          </> : <Empty title={point ? "该任务仅开放总分" : "暂无题型记录"} />}
        </section>
      </div>
      <section className="insight-card learning-milestones"><div className="insight-card-heading"><h2>近期变化</h2><span className="insight-secondary">同任务 · 同评分标准</span></div><div className="milestone-counts">
        <div><span>得分提高</span><strong>{learning.subsequentAttempts?.improvedNodes ?? 0}<small> 个节点</small></strong></div>
        <div><span>得分持平</span><strong>{learning.subsequentAttempts?.unchangedNodes ?? 0}<small> 个节点</small></strong></div>
        <div><span>得分下降</span><strong>{learning.subsequentAttempts?.decreasedNodes ?? 0}<small> 个节点</small></strong></div>
        <div><span>退回后通过</span><strong>{practice?.rejectionThenApprovedNodes ?? 0}<small> 个节点</small></strong></div>
      </div><Info title="记录范围"><p>近 30 天当前可见的有效正式提交；变化比较观察窗内首次和最近一次作答。</p>{learning.partial ? <p>当前仅汇总部分记录。</p> : null}</Info></section>
    </>}
  </>;
}
