import { useEffect, useId, useRef, useState } from "react";
import type { ReactNode } from "react";
import type { BehaviorMetric, ScorePoint, Tone } from "./observationTypes";
import { formatNumber, ratio } from "./observationTypes";

export function Badge({ tone = "neutral", children }: { tone?: Tone; children: ReactNode }) {
  return <span className={`insight-badge is-${tone}`}><svg width="12" height="12" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.6" aria-hidden="true">
    <circle cx="8" cy="8" r="6" />{tone === "good" ? <path d="m5 8 2 2 4-4" /> : tone === "bad" ? <path d="M8 4.5v4M8 10.5v1" /> : <path d="M5 8h6" />}
  </svg>{children}</span>;
}
export function Empty({ title, children }: { title: string; children?: ReactNode }) {
  return <div className="insight-empty"><svg viewBox="0 0 48 48" width="40" height="40" fill="none" stroke="currentColor" strokeWidth="1.5" aria-hidden="true"><path d="M10 35V13a3 3 0 0 1 3-3h22M17 35h21M17 27h14M17 19h7" /><circle cx="10" cy="37" r="3" /></svg><strong>{title}</strong>{children}</div>;
}
export function Ring({ value, label, count, color = "blue" }: { value: number | null; label: string; count: string; color?: "blue" | "teal" }) {
  const id = useId();
  return <figure className={`insight-ring is-${color}`}><svg viewBox="0 0 144 144" role="img" aria-labelledby={id}>
    <title id={id}>{label}：{value === null ? "暂无数据" : `${Math.round(value * 100)}%`}，{count}</title>
    <circle className="ring-track" cx="72" cy="72" r="59" />
    {value !== null ? <circle className="ring-value" cx="72" cy="72" r="59" pathLength="100" strokeDasharray={`${value * 100} 100`} transform="rotate(-90 72 72)" /> : null}
    <text x="72" y="80" textAnchor="middle" className="ring-number">{value === null ? "—" : Math.round(value * 100)}{value !== null ? <tspan className="ring-unit">%</tspan> : null}</text>
  </svg><figcaption><strong>{label}</strong><span>{count}</span></figcaption></figure>;
}
export function Meter({ value, label, text, color = "blue" }: { value: number | null; label: string; text: string; color?: "blue" | "teal" }) {
  return <div className={`insight-meter is-${color}`}><span>{label}</span>{value === null ? <span className="meter-no-data">暂无数据</span> : <div className="meter-track" role="meter" aria-label={label} aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.round(value * 100)} aria-valuetext={text}><i style={{ width: `${value * 100}%` }} /></div>}<b>{text}</b></div>;
}
export function Info({ title = "统计口径", children }: { title?: string; children: ReactNode }) {
  return <details className="insight-info"><summary>{title}<svg width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.5" aria-hidden="true"><path d="m4 6 4 4 4-4" /></svg></summary><div>{children}</div></details>;
}
export function ScoreLine({ points, selected, onSelect }: { points: ScorePoint[]; selected: string; onSelect: (id: string) => void }) {
  const chartId = useId();
  const container = useRef<HTMLDivElement>(null);
  const [width, setWidth] = useState(640);
  useEffect(() => {
    const element = container.current;
    if (!element) return;
    const observer = new ResizeObserver(entries => {
      const size = entries[0]?.contentRect.width;
      if (size > 0) setWidth(Math.max(240, Math.min(640, size)));
    });
    observer.observe(element);
    return () => observer.disconnect();
  }, []);
  if (!points.length) return <Empty title="还没有已开放的成绩" />;
  const maximum = Math.max(...points.map(point => point.maxScore), 1);
  const x = (i: number) => points.length === 1 ? width / 2 : 40 + i / (points.length - 1) * (width - 58);
  const y = (score: number) => 206 - score / maximum * 168;
  const active = Math.max(0, points.findIndex(point => point.id === selected));
  return <div className="insight-score-chart" ref={container}><svg viewBox={`0 0 ${width} 250`} role="group" aria-labelledby={chartId}>
    <title id={chartId}>同任务成绩趋势，可选择各次作答查看详情</title>
    {[0, .25, .5, .75, 1].map(tick => <g key={tick}><path className="chart-grid" d={`M40 ${y(tick * maximum)}H${width - 18}`} /><text className="chart-label" x="30" y={y(tick * maximum) + 4} textAnchor="end">{formatNumber(tick * maximum)}</text></g>)}
    <line className="chart-cursor" x1={x(active)} x2={x(active)} y1="30" y2="206" />
    {points.length > 1 ? <polyline className="score-line" pathLength="1" points={points.map((point, i) => `${x(i)},${y(point.score)}`).join(" ")} /> : null}
    {points.map((point, i) => <g key={point.id} className={`chart-point${selected === point.id ? " is-selected" : ""}`} role="button" tabIndex={0} aria-pressed={selected === point.id}
      aria-label={`第${point.attemptNo}次作答，${formatNumber(point.score)}/${formatNumber(point.maxScore)}分`}
      onClick={() => onSelect(point.id)} onKeyDown={event => { if (event.key === "Enter" || event.key === " ") { event.preventDefault(); onSelect(point.id); } }}>
      <title>第{point.attemptNo}次 · {formatNumber(point.score)} 分</title>
      <circle cx={x(i)} cy={y(point.score)} r="19" fill="transparent" /><circle className="point-dot" cx={x(i)} cy={y(point.score)} r={selected === point.id ? 6 : 4} />
      {(points.length <= (width < 450 ? 4 : 9) || i === 0 || i === points.length - 1 || i === active) ? <text className="chart-label" x={x(i)} y="232" textAnchor={i === points.length - 1 ? "end" : "middle"}>第{point.attemptNo}次</text> : null}
    </g>)}
  </svg></div>;
}
export function BehaviorRadar({ metrics }: { metrics: BehaviorMetric[] }) {
  const valid = metrics.filter(metric => metric.denominator > 0).slice(0, 5);
  if (valid.length < 3) return <div className="insight-radar-fallback">{valid.length ? valid.map(metric => <Meter key={metric.id} label={metric.label} value={ratio(metric.numerator, metric.denominator)} text={`${metric.numerator}/${metric.denominator}`} />) : <Empty title="记录不足，暂不生成概览" />}</div>;
  const at = (i: number, radius: number) => { const angle = i / valid.length * Math.PI * 2 - Math.PI / 2; return [180 + Math.cos(angle) * radius, 145 + Math.sin(angle) * radius]; };
  const polygon = (scale: number) => valid.map((_, i) => at(i, 86 * scale).join(",")).join(" ");
  return <div className="insight-radar"><svg viewBox="0 0 360 292" role="img" aria-label={valid.map(metric => `${metric.label}${metric.numerator}/${metric.denominator}`).join("，")}>
    {[.25, .5, .75, 1].map(scale => <polygon key={scale} className="radar-grid" points={polygon(scale)} />)}
    {valid.map((metric, i) => { const [x, y] = at(i, 114); const [endX, endY] = at(i, 86); const long = metric.label.length > 6; return <g key={metric.id}><line className="chart-grid" x1="180" y1="145" x2={endX} y2={endY} /><text className="radar-label" x={x} y={y} textAnchor={x < 160 ? "end" : x > 200 ? "start" : "middle"}>{long ? metric.label.slice(0, 5) : metric.label}{long ? <tspan x={x} dy="16">{metric.label.slice(5)}</tspan> : null}<tspan x={x} dy="18" className="radar-count">{Math.round(metric.numerator / metric.denominator * 100)}%</tspan></text></g>; })}
    <polygon className="radar-area" points={valid.map((metric, i) => at(i, 86 * Math.min(1, metric.numerator / metric.denominator)).join(",")).join(" ")} />
    {valid.map((metric, i) => { const [cx, cy] = at(i, 86 * Math.min(1, metric.numerator / metric.denominator)); return <circle key={metric.id} cx={cx} cy={cy} r="4" className="radar-dot" />; })}
  </svg><dl className="radar-mobile-values">{valid.map(metric => <div key={metric.id}><dt>{metric.label}</dt><dd>{metric.numerator}/{metric.denominator}</dd></div>)}</dl></div>;
}
