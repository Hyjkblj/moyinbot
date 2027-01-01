import { useEffect, useRef, useState } from "react";
import { Badge, Empty, Info } from "./ObservationCharts";
import { dateText, formatNumber, loadObservation, localDate } from "./observationTypes";
import type { Activity, TimelineEvent, TimelinePage } from "./observationTypes";

const eventLabel = (event: TimelineEvent) => event.kind === "review"
  ? event.status === "rejected" ? "已退回" : event.status === "approved" ? "已审核" : "审核中"
  : event.kind === "submission" ? "正式提交" : "操作记录";
const timeText = (value: string) => new Date(value).toLocaleTimeString("zh-CN", { timeZone: "Asia/Shanghai", hour: "2-digit", minute: "2-digit", hour12: false });
function moveMonth(month: string, change: number) {
  const [year, number] = month.split("-").map(Number);
  return new Date(Date.UTC(year, number - 1 + change, 1)).toISOString().slice(0, 7);
}

export function PersonalTimeline({ active, accountId, onOpenFlow, opening }: {
  active: boolean; accountId: string; onOpenFlow: (flowId: string) => void; opening: boolean;
}) {
  const currentMonth = localDate(new Date().toISOString()).slice(0, 7);
  const [month, setMonth] = useState(currentMonth);
  const [day, setDay] = useState<string | null>(null);
  const [kind, setKind] = useState("all");
  const [activity, setActivity] = useState<Activity | null>(null);
  const [page, setPage] = useState<TimelinePage | null>(null);
  const [selectedId, setSelectedId] = useState("");
  const [error, setError] = useState("");
  const [activityError, setActivityError] = useState("");
  const [retry, setRetry] = useState(0);
  const [busy, setBusy] = useState(false);
  const generation = useRef(0);
  const detail = useRef<HTMLElement>(null);
  const chooseEvent = (id: string) => {
    setSelectedId(id);
    requestAnimationFrame(() => {
      const element = detail.current;
      const width = element?.closest(".student-account-panels")?.clientWidth ?? window.innerWidth;
      if (!element || width > 1000) return;
      element.focus({ preventScroll: true });
      element.scrollIntoView({ block: "start", behavior: window.matchMedia("(prefers-reduced-motion: reduce)").matches ? "instant" : "smooth" });
    });
  };
  useEffect(() => {
    if (!active) return;
    const controller = new AbortController();
    setActivity(null); setActivityError("");
    loadObservation<Activity>(`/api/workspace/observations/activity?month=${month}`, controller.signal, accountId)
      .then(setActivity).catch(reason => { if (!controller.signal.aborted) setActivityError(reason.message); });
    return () => controller.abort();
  }, [active, accountId, month, retry]);
  useEffect(() => {
    if (!active) return;
    const controller = new AbortController();
    generation.current++;
    setPage(null); setError(""); setBusy(false); setSelectedId("");
    const query = new URLSearchParams({ month });
    if (day) query.set("date", day);
    if (kind !== "all") query.set("kind", kind);
    loadObservation<TimelinePage>(`/api/workspace/observations/insights-timeline?${query}`, controller.signal, accountId)
      .then(setPage).catch(reason => { if (!controller.signal.aborted) setError(reason.message); });
    return () => { controller.abort(); generation.current++; };
  }, [active, accountId, month, day, kind, retry]);
  useEffect(() => {
    if (!active) return;
    const recheck = () => { setActivity(null); setPage(null); setRetry(value => value + 1); };
    window.addEventListener("focus", recheck);
    window.addEventListener("storage", recheck);
    return () => { window.removeEventListener("focus", recheck); window.removeEventListener("storage", recheck); };
  }, [active, accountId]);
  const more = async () => {
    if (!page?.nextCursor || busy) return;
    const expected = generation.current;
    const query = new URLSearchParams({ month, cursor: JSON.stringify(page.nextCursor) });
    if (day) query.set("date", day);
    if (kind !== "all") query.set("kind", kind);
    setBusy(true); setError("");
    try {
      const next = await loadObservation<TimelinePage>(`/api/workspace/observations/insights-timeline?${query}`, undefined, accountId);
      if (expected !== generation.current) return;
      setPage(current => current ? { ...next, items: [...current.items, ...next.items.filter(item => !current.items.some(existing => existing.id === item.id))] } : next);
    } catch (reason) { if (expected === generation.current) setError(reason instanceof Error ? reason.message : "记录暂时无法读取。"); }
    finally { if (expected === generation.current) setBusy(false); }
  };
  const selected = page?.items.find(item => item.id === selectedId) ?? page?.items[0];
  const [year, monthNo] = month.split("-").map(Number);
  const startOffset = (new Date(Date.UTC(year, monthNo - 1, 1)).getUTCDay() + 6) % 7;
  const count = new Date(Date.UTC(year, monthNo, 0)).getUTCDate();
  const dayCounts = new Map(activity?.days.map(item => [item.date, item.submissionCount]));
  const maxCount = Math.max(1, ...Array.from(dayCounts.values()).filter((value): value is number => value !== null));
  const chooseMonth = (next: string) => { if (!/^\d{4}-\d{2}$/.test(next) || next < "2000-01" || next > currentMonth) return; setMonth(next); setDay(null); };
  const groups = new Map<string, TimelineEvent[]>();
  page?.items.forEach(item => { const key = localDate(item.at); groups.set(key, [...(groups.get(key) ?? []), item]); });
  return <>
    <div className="timeline-toolbar"><div className="month-picker"><button type="button" className="insight-icon-button" aria-label="上个月" onClick={() => chooseMonth(moveMonth(month, -1))}><span aria-hidden="true">‹</span></button><label><span className="sr-only">选择月份</span><input type="month" value={month} min="2000-01" max={currentMonth} onChange={event => chooseMonth(event.target.value)} /></label><button type="button" className="insight-icon-button" aria-label="下个月" disabled={month >= currentMonth} onClick={() => chooseMonth(moveMonth(month, 1))}><span aria-hidden="true">›</span></button></div><Badge>仅本人可见</Badge></div>
    <div className="insight-summary"><div><span>本月正式提交</span><strong>{activity?.submissionCount ?? "—"}<small> 次</small></strong></div><div><span>有提交的日期</span><strong>{activity?.activeDays ?? "—"}<small> 天</small></strong></div><div><span>当前日期</span><strong className="summary-date">{day ? `${Number(day.slice(5, 7))}.${day.slice(8)}` : "全部"}</strong></div><div className="summary-meta">{activity?.partial ? <Badge>部分记录</Badge> : null}{day ? <button className="insight-link" onClick={() => setDay(null)}>清除日期筛选</button> : null}</div></div>
    <div className="insight-grid timeline-grid">
      <section className="insight-card timeline-calendar-card"><div className="insight-card-heading"><h2>提交活动日历</h2><Info><p>按北京时间统计当前可见、保留且有效的正式提交；审核和状态同步不增加次数。</p><p>空白虚线表示未来或无法确认的日期。</p></Info></div>
        {activityError ? <div className="insight-error" role="alert">{activityError}<button onClick={() => setRetry(value => value + 1)}>重试</button></div> : null}
        <div className={`activity-calendar${!activity ? " is-loading" : ""}`} aria-busy={!activity && !activityError}>
          {["一", "二", "三", "四", "五", "六", "日"].map(label => <span className="calendar-weekday" key={label}>周{label}</span>)}
          {Array.from({ length: startOffset }, (_, index) => <span className="calendar-spacer" key={`pad-${index}`} />)}
          {Array.from({ length: count }, (_, index) => {
            const date = `${month}-${String(index + 1).padStart(2, "0")}`;
            const value = dayCounts.get(date) ?? null;
            const future = date > localDate(new Date().toISOString());
            const level = value === null ? "unknown" : value === 0 ? 0 : Math.max(1, Math.ceil(value / maxCount * 4));
            return <button type="button" key={date} className={`calendar-day level-${level}${day === date ? " is-selected" : ""}`} disabled={value === null} aria-pressed={day === date} aria-label={`${monthNo}月${index + 1}日，${value === null ? future ? "未到日期" : "暂无数据" : `${value}次正式提交`}`} onClick={() => setDay(day === date ? null : date)}><span>{index + 1}</span><strong>{value ?? "—"}</strong></button>;
          })}
        </div><div className="calendar-legend"><span>少</span>{[0, 1, 2, 3, 4].map(level => <i key={level} className={`level-${level}`} />)}<span>多</span><span className="calendar-total">{year} 年 {monthNo} 月</span></div>
      </section>
      <section ref={detail} id="timeline-detail-panel" tabIndex={-1} className="insight-card timeline-event-detail" aria-live="polite" aria-labelledby="timeline-detail-heading"><div className="insight-card-heading"><h2 id="timeline-detail-heading">记录详情</h2>{selected ? <Badge tone={selected.status === "rejected" ? "bad" : selected.status === "approved" && selected.kind === "review" ? "good" : "neutral"}>{eventLabel(selected)}</Badge> : null}</div>
        {selected ? <><h3>{selected.nodeName ?? selected.title}</h3><p className="insight-secondary">{selected.flowName}</p><div className="event-detail-meta"><time dateTime={selected.at}>{dateText(selected.at, true)}</time>{selected.attemptNo ? <span>第 {selected.attemptNo} 次提交</span> : null}</div>
          {selected.score != null && selected.maxScore != null ? <div className="event-detail-score">{formatNumber(selected.score)}<span> / {formatNumber(selected.maxScore)} 分</span></div> : null}
          <ol className="event-step-list">{(selected.steps?.length ? selected.steps : [{ title: selected.title, at: selected.at }]).map((step, index) => <li key={`${index}-${step.at}`}><span>{step.title}</span><time dateTime={step.at}>{dateText(step.at, true)}</time></li>)}</ol>
          {selected.hasMoreSteps ? <p className="insight-secondary event-steps-truncated">仅展示首次提交与最近 19 个步骤</p> : null}
          {selected.flowId ? <button className="insight-button primary" disabled={opening} onClick={() => onOpenFlow(selected.flowId!)}>查看关联流程 <span aria-hidden="true">→</span></button> : null}
        </> : <Empty title={page ? "选择一条记录查看详情" : "正在读取记录…"} />}
      </section>
      <section className="insight-card timeline-events"><div className="insight-card-heading"><h2>{day ? `${monthNo} 月 ${Number(day.slice(8))} 日` : "本月记录"}</h2><label className="insight-select"><span className="sr-only">筛选事件类型</span><select value={kind} onChange={event => setKind(event.target.value)}><option value="all">全部事件</option><option value="submission">正式提交</option><option value="review">审核结果</option><option value="operation">其他记录</option></select></label></div>
        {error ? <div className="insight-error" role="alert">{error}<button onClick={() => setRetry(value => value + 1)}>重试</button></div> : null}
        {!page && !error ? <div className="insight-skeleton" role="status" aria-label="正在读取时间线"><i /><i /><i /></div> : page?.items.length === 0 ? <Empty title={day ? "当天暂无这类记录" : "本月暂无这类记录"} /> : null}
        {Array.from(groups).map(([date, items]) => <div className="timeline-date-group" key={date}>{!day ? <h3>{Number(date.slice(5, 7))} 月 {Number(date.slice(8))} 日</h3> : null}<ol>{items.map(item => <li key={item.id}><button type="button" className={`timeline-event${selected?.id === item.id ? " is-selected" : ""}`} aria-pressed={selected?.id === item.id} aria-controls="timeline-detail-panel" onClick={() => chooseEvent(item.id)}><time dateTime={item.at}>{timeText(item.at)}</time><span className={`event-dot is-${item.kind}`} aria-hidden="true" /><span className="event-main"><strong>{item.title}</strong><span>{[item.flowName, item.nodeName].filter(Boolean).join(" · ")}</span>{item.attemptNo ? <span>第 {item.attemptNo} 次提交</span> : null}</span><Badge tone={item.status === "rejected" ? "bad" : item.kind === "review" && item.status === "approved" ? "good" : "neutral"}>{eventLabel(item)}</Badge></button></li>)}</ol></div>)}
        {page?.nextCursor ? <button className="insight-button timeline-more" disabled={busy} onClick={() => void more()}>{busy ? "正在读取…" : "加载更多"}</button> : null}
        {page?.partial ? <Badge>部分历史记录不可用</Badge> : null}
      </section>
    </div>
  </>;
}
