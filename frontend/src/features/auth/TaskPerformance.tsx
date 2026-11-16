import { useState } from "react";
import { Badge, Empty, Info, Meter, Ring } from "./ObservationCharts";
import { dateText, ratio, stateLabel } from "./observationTypes";
import type { TaskFlow, TaskNode } from "./observationTypes";

const writable = (node: TaskNode) => ["open", "available", "in_progress", "rejected", "draft"].includes(node.state);
function flowBadge(flow: TaskFlow) {
  if (flow.overdueNodes) return <Badge tone="bad">{flow.overdueNodes} 项逾期</Badge>;
  if (flow.requiredNodes > 0 && flow.completedNodes === flow.requiredNodes) return <Badge tone="good">全部完成</Badge>;
  if (flow.pendingReviewNodes) return <Badge>{flow.pendingReviewNodes} 项待审核</Badge>;
  return <Badge>进行中</Badge>;
}
export function TaskPerformance({ flows, asOf, onOpenFlow, opening }: {
  flows: TaskFlow[]; asOf: string; onOpenFlow: (flowId: string) => void; opening: boolean;
}) {
  const [filter, setFilter] = useState("all");
  const [selectedId, setSelectedId] = useState("");
  const total = flows.reduce((sum, flow) => sum + flow.requiredNodes, 0);
  const complete = flows.reduce((sum, flow) => sum + flow.completedNodes, 0);
  const submitTotal = flows.reduce((sum, flow) => sum + (flow.submissionRequiredNodes ?? 0), 0);
  const submitted = flows.reduce((sum, flow) => sum + flow.submittedNodes, 0);
  const overdue = flows.reduce((sum, flow) => sum + flow.overdueNodes, 0);
  const pending = flows.reduce((sum, flow) => sum + (flow.pendingReviewNodes ?? 0), 0);
  const available = flows.reduce((sum, flow) => sum + (flow.availableNodes ?? 0), 0);
  const finished = flows.filter(flow => flow.requiredNodes > 0 && flow.completedNodes === flow.requiredNodes).length;
  const filtered = flows.filter(flow => filter === "all" || (filter === "overdue" ? flow.overdueNodes > 0 : filter === "complete" ? flow.requiredNodes > 0 && flow.completedNodes === flow.requiredNodes : flow.completedNodes < flow.requiredNodes));
  const selected = filtered.find(flow => flow.flowId === selectedId) ?? filtered[0];
  const priorityFlow = flows.find(flow => flow.nodes?.some(node => node.overdue)) ?? flows.find(flow => flow.nodes?.some(writable));
  const priority = priorityFlow?.nodes?.find(node => node.overdue) ?? priorityFlow?.nodes?.find(writable);
  if (!flows.length) return <section className="insight-card"><Empty title="暂无任务记录"><p>收到填写流程后，进度会显示在这里。</p></Empty></section>;
  return <>
    <div className="insight-summary">
      <div><span>已完成流程</span><strong>{finished}<small> / {flows.length}</small></strong></div>
      <div><span>已完成节点</span><strong>{complete}<small> / {total}</small></strong></div>
      <div><span>剩余节点</span><strong>{Math.max(0, total - complete)}<small> 个</small></strong></div>
      <div className="summary-meta"><span>更新于 {dateText(asOf, true)}</span><Badge>仅本人可见</Badge></div>
    </div>
    <div className="insight-grid">
      <section className="insight-card"><div className="insight-card-heading"><h2>完成与提交</h2><Info><p>完成按必需节点计算；提交覆盖排除自动完成节点。两个指标分别计算。</p></Info></div>
        <div className="task-overview"><Ring label="节点完成率" value={ratio(complete, total)} count={`${complete} / ${total} 个节点`} />
          <Ring label="提交覆盖率" value={ratio(submitted, submitTotal)} count={`${submitted} / ${submitTotal} 个应提交节点`} color="teal" />
          <div className="task-state-counts">
            <button type="button" onClick={() => setFilter(filter === "overdue" ? "all" : "overdue")} aria-pressed={filter === "overdue"}><span>逾期未完成</span><b className={overdue ? "text-bad" : ""}>{overdue}</b></button>
            <div><span>待审核</span><b>{pending}</b></div><div><span>可填写</span><b>{available}</b></div>
          </div>
        </div>
      </section>
      <section className="insight-card task-priority"><div className="insight-card-heading"><h2>现在处理</h2>{overdue ? <Badge tone="bad">需处理</Badge> : <Badge tone="good">正常</Badge>}</div>
        {priority && priorityFlow ? <><h3>{priorityFlow.name}</h3><p className="priority-node">{priority.name}</p>
          {priority.dueAt ? <p className={priority.overdue ? "text-bad" : "insight-secondary"}>截止 {dateText(priority.dueAt, true)}{priority.overdue ? " · 已逾期" : ""}</p> : null}
          <div className="task-priority-action"><Badge tone={priority.overdue ? "bad" : "neutral"}>{stateLabel(priority.state)}</Badge><button className="insight-button primary" disabled={opening} onClick={() => onOpenFlow(priorityFlow.flowId)}>{writable(priority) ? "继续处理" : "查看流程"} <span aria-hidden="true">→</span></button></div>
        </> : <Empty title={pending ? "已提交，等待审核" : "当前没有可填写的节点"} />}
      </section>
      <section className="insight-card task-flow-comparison"><div className="insight-card-heading"><h2>流程进度</h2><label className="insight-select"><span className="sr-only">筛选流程</span><select value={filter} onChange={event => setFilter(event.target.value)}><option value="all">全部 {flows.length}</option><option value="unfinished">未完成 {flows.length - finished}</option><option value="complete">已完成 {finished}</option><option value="overdue">有逾期</option></select></label></div>
        <div className="flow-comparison-labels"><span>流程</span><span>完成 / 提交覆盖</span><span>状态</span></div>
        <div className="flow-comparison-list">{filtered.map(flow => <button type="button" key={flow.flowId} className={`flow-comparison-row${selected?.flowId === flow.flowId ? " is-selected" : ""}`} aria-pressed={selected?.flowId === flow.flowId} onClick={() => setSelectedId(flow.flowId)}>
          <span className="flow-comparison-name"><strong>{flow.name}</strong><span>{flow.currentSubmissionCount ?? "—"} 次有效提交</span></span>
          <span className="flow-comparison-meters"><Meter label="完成" value={ratio(flow.completedNodes, flow.requiredNodes)} text={`${flow.completedNodes}/${flow.requiredNodes}`} /><Meter label="覆盖" color="teal" value={ratio(flow.submittedNodes, flow.submissionRequiredNodes ?? 0)} text={flow.submissionRequiredNodes === undefined ? "—" : `${flow.submittedNodes}/${flow.submissionRequiredNodes}`} /></span>
          <span className="flow-comparison-status">{flowBadge(flow)}</span>
        </button>)}</div>
        {!filtered.length ? <Empty title="没有符合条件的流程" /> : null}
      </section>
      <section className="insight-card task-node-detail" aria-live="polite"><div className="insight-card-heading"><h2>{selected?.name ?? "流程详情"}</h2>{selected ? <span className="insight-count">{selected.completedNodes} / {selected.requiredNodes}</span> : null}</div>
        {selected ? <><ol className="task-node-list">{selected.nodes?.map(node => <li key={node.nodeKey} className={node.overdue ? "is-overdue" : node.state === "approved" ? "is-complete" : ""}>
          <span className="task-node-dot" aria-hidden="true">{node.state === "approved" ? <svg viewBox="0 0 12 12" width="12" height="12" fill="none" stroke="currentColor" strokeWidth="1.5"><path d="m2 6 3 3 5-6" /></svg> : null}</span>
          <div><strong>{node.name}</strong><span>{node.overdue ? "已逾期 · " : ""}{stateLabel(node.state)}{node.dueAt ? ` · ${dateText(node.dueAt, true)}` : ""}</span></div>
        </li>)}</ol>
          {!selected.nodes?.length ? <Empty title="进入流程后查看节点" /> : null}
          <button className="insight-button primary task-open-flow" disabled={opening} onClick={() => onOpenFlow(selected.flowId)}>查看流程 <span aria-hidden="true">→</span></button>
        </> : <Empty title="选择一个流程查看详情" />}
      </section>
    </div>
  </>;
}
