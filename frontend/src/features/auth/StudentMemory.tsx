import { useCallback, useEffect, useMemo, useState } from "react";

import { BrandGraph, type BrandGraphDataset } from "../brand/BrandGraph";
import { useMemoryGraphArrivals } from "./useMemoryGraphArrivals";
import "./studentMemory.css";

type Coverage = { status: "complete" | "partial" | "unavailable"; sources?: string[] };
type GraphNode = {
  kind: "entity" | "candidateEntity";
  entityRef?: string;
  candidateRef?: string;
  entityKind?: string;
  entityType?: string;
  label?: string;
  memoryRef?: string;
  classificationStatus?: string;
  identityStatus?: string;
  memoryStatus?: string;
  sourceSessionRefs?: string[];
  contextSessionRefs?: string[];
  evidenceRefs?: string[];
};
type GraphRelation = {
  kind: "relation";
  relationRef?: string;
  relationStatus?: string;
  predicate?: string;
  sourceSessionRefs?: string[];
  evidenceRefs?: string[];
  fromEntityRef?: string;
  fromCandidateRef?: string;
  toEntityRef?: string;
  toCandidateRef?: string;
};
type SessionSummary = {
  sessionRef: string;
  sessionType: string;
  displayName: string;
  status: string;
  sessionWatermark: number;
  coverage: Coverage;
  entityCount: number;
  candidateEntityCount: number;
  relationCount: number;
  candidateRelationCount: number;
  contextReferenceCount: number;
  graphNodeCount?: number;
  lastEventAt?: string | null;
};
type SessionRelation = {
  relationRef: string;
  fromSessionRef: string;
  toSessionRef: string;
  contentRelatedness: { status: string; score: number | null };
  acceptedUseCount: number;
  useStrength: number | null;
  coverage: Coverage;
  layoutState: string;
  directionalUseCount: { sourceToTarget: number; targetToSource: number };
};
type Activity = {
  eventRef: string;
  eventType: string;
  sessionRef: string;
  recordedAt?: string;
  memoryRefs: string[];
  countsAsAcceptedUse: boolean;
  status: string;
  evidenceRefs: string[];
};
type Attribute = { attributeRef: string; memoryRef: string; predicate: string; value: unknown; status: string; evidenceRefs?: string[] };
type NodeDetailResponse = Envelope<{ node: GraphNode; attributes: Attribute[]; evidenceRefs: string[];
  neighborSummary: { confirmedNeighborCount: number; candidateNeighborCount: number; candidateEdgeCount: number } }>;
type RelationPage = Envelope<{ items: GraphRelation[] }>;
type Envelope<T> = {
  schemaVersion?: number;
  snapshotId: string;
  coverage: Coverage;
  stats: { sessionCount: number; entityCount: number; candidateEntityCount: number; relationCount: number; candidateRelationCount: number; contextReferenceCount: number };
  data: T;
  nextCursor?: string | null;
};
type Overview = Envelope<{ sessions: SessionSummary[]; sessionRelations: SessionRelation[] }>;
type GraphBootstrap = {
  schemaVersion: number;
  status: "ready" | "stale";
  snapshotId: string;
  asOf: string;
  builtFromRevision: string;
  sourceRevision: { ownerSourceRevision: number; sqlSourceRevision: number; privacyFenceRevision: string };
  privacyFenceRevision: string;
  taxonomyHash: string;
  policyVersion: string;
  coverage: Coverage;
  stats: Overview["stats"];
  data: { sessions: SessionSummary[]; sessionRelations: SessionRelation[]; nodes: GraphNode[];
    relations: GraphRelation[]; activity: Activity[] };
};

const COLORS = ["#5B9DF9", "#55B9A2", "#E49E54", "#8C78D8", "#D77678", "#6A9EBB", "#5CC2E8", "#A3C46C"];
const EMPTY_SESSIONS: SessionSummary[] = [];
const EMPTY_SESSION_RELATIONS: SessionRelation[] = [];

function stableCategoryIndex(value: string) {
  return value.split("").reduce((hash, character) => Math.imul(hash ^ character.charCodeAt(0), 16777619) >>> 0, 2166136261);
}

async function getJson<T>(path: string, signal: AbortSignal): Promise<T> {
  const response = await fetch(path, { credentials: "include", cache: "no-store", signal });
  if (!response.ok) throw new Error(response.status === 409 ? "snapshot_refresh_required" : "memory_graph_unavailable");
  return response.json() as Promise<T>;
}

function refOf(node: GraphNode) { return node.entityRef ?? node.candidateRef ?? ""; }
function endpoint(relation: GraphRelation, side: "from" | "to") {
  return side === "from" ? relation.fromEntityRef ?? relation.fromCandidateRef : relation.toEntityRef ?? relation.toCandidateRef;
}
function labelForType(entityType?: string, entityKind?: string) {
  const labels: Record<string, string> = { class_group: "班级", academic_program: "专业", college: "学院", campus: "校区", course: "课程", file: "文件", project: "项目", discipline: "学科" };
  return labels[entityType ?? ""] ?? entityKind ?? "实体";
}
function formatTime(value?: string | null) {
  if (!value) return "未知时间";
  const date = new Date(value);
  return Number.isNaN(date.valueOf()) ? "未知时间" : date.toLocaleString("zh-CN", { hour: "2-digit", minute: "2-digit" });
}

function activityLabel(entry: Activity) {
  if (entry.eventType === "memory.reference_accepted") {
    if (entry.status === "pending") return "采用待同步";
    if (entry.countsAsAcceptedUse) return "正式采用";
    return "采用待核验";
  }
  if (entry.eventType === "memory.prefill_applied") return "预填";
  if (entry.eventType === "memory.prefill_replaced") return "预填已替换";
  if (entry.eventType === "memory.source_invalidated") return "来源失效";
  return "记忆更新";
}

function relationLabel(state: string) {
  const labels: Record<string, string> = {
    separated: "低相关", approaching: "开始关联", associated: "持续关联", colliding: "高频采用", unknown: "待同步",
  };
  return labels[state] ?? "未知";
}

function displayValue(value: unknown) {
  return typeof value === "string" ? value : JSON.stringify(value);
}

async function loadMemoryGraph(signal: AbortSignal) {
  const result = await getJson<GraphBootstrap>("/api/workspace/memory/graph/bootstrap", signal);
  const overview: Overview = {
    schemaVersion: result.schemaVersion,
    snapshotId: result.snapshotId,
    coverage: result.coverage,
    stats: result.stats,
    data: { sessions: result.data.sessions, sessionRelations: result.data.sessionRelations },
    nextCursor: null,
  };
  return { overview, nodes: result.data.nodes, relations: result.data.relations,
    activity: result.data.activity, status: result.status };
}

async function loadNodeDetails(node: GraphNode, snapshotId: string, signal: AbortSignal) {
  const ref = encodeURIComponent(refOf(node));
  const kind = node.kind === "candidateEntity" ? "candidates" : "entities";
  const query = `snapshotId=${encodeURIComponent(snapshotId)}&limit=200`;
  let page = await getJson<NodeDetailResponse>(`/api/workspace/memory/${kind}/${ref}?${query}`, signal);
  const attributes = [...page.data.attributes];
  while (page.nextCursor) {
    page = await getJson<NodeDetailResponse>(`/api/workspace/memory/${kind}/${ref}?${query}&cursor=${encodeURIComponent(page.nextCursor)}`, signal);
    attributes.push(...page.data.attributes);
  }

  let relationPage = await getJson<RelationPage>(`/api/workspace/memory/${kind}/${ref}/relations?${query}`, signal);
  const relations = [...relationPage.data.items];
  while (relationPage.nextCursor) {
    relationPage = await getJson<RelationPage>(
      `/api/workspace/memory/${kind}/${ref}/relations?${query}&cursor=${encodeURIComponent(relationPage.nextCursor)}`,
      signal,
    );
    relations.push(...relationPage.data.items);
  }

  return { node: page.data.node, attributes, relations,
    neighborSummary: page.data.neighborSummary };
}

export function StudentMemory({ hidden }: { hidden: boolean }) {
  const [overview, setOverview] = useState<Overview | null>(null);
  const [nodes, setNodes] = useState<GraphNode[]>([]);
  const [relations, setRelations] = useState<GraphRelation[]>([]);
  const [activity, setActivity] = useState<Activity[]>([]);
  const [selected, setSelected] = useState<string | null>(null);
  const [activeSessionRef, setActiveSessionRef] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [snapshotStatus, setSnapshotStatus] = useState<"ready" | "stale" | null>(null);
  const [detail, setDetail] = useState<Awaited<ReturnType<typeof loadNodeDetails>> | null>(null);
  const [detailLoading, setDetailLoading] = useState(false);
  const [reloadToken, setReloadToken] = useState(0);
  const [activeCategoryLabel, setActiveCategoryLabel] = useState<string | null>(null);
  const [detailError, setDetailError] = useState(false);

  useEffect(() => {
    const controller = new AbortController();
    setLoading(true);
    setError(null);
    void (async () => {
      try {
        const result = await loadMemoryGraph(controller.signal);
        if (controller.signal.aborted) return;
        setOverview(result.overview);
        setNodes(current => JSON.stringify(current) === JSON.stringify(result.nodes) ? current : result.nodes);
        setRelations(current => JSON.stringify(current) === JSON.stringify(result.relations) ? current : result.relations);
        setActivity(current => JSON.stringify(current) === JSON.stringify(result.activity) ? current : result.activity);
        setSnapshotStatus(result.status);
      } catch (cause) {
        if (!controller.signal.aborted) {
          setOverview(null);
          setNodes([]);
          setRelations([]);
          setActivity([]);
          setSnapshotStatus(null);
          setError("记忆图谱暂时不可用，请稍后重试");
        }
      } finally {
        if (!controller.signal.aborted) setLoading(false);
      }
    })();
    return () => controller.abort();
  }, [reloadToken]);

  useEffect(() => {
    if (hidden || !snapshotStatus) return;
    const timer = window.setTimeout(
      () => setReloadToken(value => value + 1), snapshotStatus === "stale" ? 1500 : 30000,
    );
    return () => window.clearTimeout(timer);
  }, [hidden, snapshotStatus, reloadToken]);

  useEffect(() => {
    const node = nodes.find(item => refOf(item) === selected);
    if (!node || !overview || hidden || snapshotStatus !== "ready") {
      setDetail(null);
      setDetailLoading(false);
      return;
    }

    const controller = new AbortController();
    setDetail(null);
    setDetailError(false);
    setDetailLoading(true);
    void loadNodeDetails(node, overview.snapshotId, controller.signal)
      .then(value => { if (!controller.signal.aborted) setDetail(value); })
      .catch(cause => {
        if (controller.signal.aborted) return;
        if (cause instanceof Error && cause.message === "snapshot_refresh_required") {
          setOverview(null);
          setNodes([]);
          setRelations([]);
          setActivity([]);
          setReloadToken(value => value + 1);
        } else {
          setDetailError(true);
        }
      })
      .finally(() => { if (!controller.signal.aborted) setDetailLoading(false); });
    return () => controller.abort();
  }, [selected, overview?.snapshotId, hidden, nodes, snapshotStatus]);

  const visibleSessions = overview?.data.sessions ?? EMPTY_SESSIONS;
  const visibleSessionRefs = useMemo(() => new Set(visibleSessions.map(session => session.sessionRef)), [visibleSessions]);
  const sessionLabels = useMemo(() => {
    const countByName = new Map<string, number>();
    for (const session of visibleSessions) {
      countByName.set(session.displayName, (countByName.get(session.displayName) ?? 0) + 1);
    }

    const occurrenceByLabel = new Map<string, number>();
    return new Map(visibleSessions.map(session => {
      if ((countByName.get(session.displayName) ?? 0) === 1) {
        return [session.sessionRef, session.displayName] as const;
      }

      const time = formatTime(session.lastEventAt);
      const label = time === "未知时间" ? session.displayName : `${session.displayName} · ${time}`;
      const occurrence = (occurrenceByLabel.get(label) ?? 0) + 1;
      occurrenceByLabel.set(label, occurrence);
      return [session.sessionRef, occurrence === 1 ? label : `${label} (${occurrence})`] as const;
    }));
  }, [visibleSessions]);
  const visibleNodes = useMemo(() => activeSessionRef
    ? nodes.filter(node => [...(node.sourceSessionRefs ?? []), ...(node.contextSessionRefs ?? [])].includes(activeSessionRef))
    : nodes, [nodes, activeSessionRef]);
  const visibleNodeRefs = useMemo(() => new Set(visibleNodes.map(refOf)), [visibleNodes]);
  const visibleRelations = useMemo(() => relations.filter(relation => {
    const endpointsVisible = visibleNodeRefs.has(endpoint(relation, "from") ?? "")
      && visibleNodeRefs.has(endpoint(relation, "to") ?? "");
    return activeSessionRef
      ? (relation.sourceSessionRefs ?? []).includes(activeSessionRef) || endpointsVisible
      : endpointsVisible;
  }), [relations, activeSessionRef, visibleNodeRefs]);
  const sessionRelations = overview?.data.sessionRelations ?? EMPTY_SESSION_RELATIONS;
  const visibleSessionRelations = useMemo(() => sessionRelations.filter(relation =>
    visibleSessionRefs.has(relation.fromSessionRef) && visibleSessionRefs.has(relation.toSessionRef)),
  [sessionRelations, visibleSessionRefs]);
  const activeSession = visibleSessions.find(session => session.sessionRef === activeSessionRef) ?? null;
  const activeSessionLabel = activeSession ? sessionLabels.get(activeSession.sessionRef) ?? activeSession.displayName : null;
  const selectedNode = nodes.find(node => refOf(node) === selected);
  const stats = overview?.stats ?? { sessionCount: 0, entityCount: 0, candidateEntityCount: 0, relationCount: 0, candidateRelationCount: 0, contextReferenceCount: 0 };
  const categoryCounts = [...visibleNodes.reduce((map, node) => {
    const label = labelForType(node.entityType, node.entityKind);
    return map.set(label, (map.get(label) ?? 0) + 1);
  }, new Map<string, number>())];
  const labelToCategoryKey = useMemo(() => {
    const map = new Map<string, string>();
    for (const node of visibleNodes) {
      const key = node.entityType || node.entityKind || "unclassified";
      map.set(labelForType(node.entityType, node.entityKind), key);
    }
    return map;
  }, [visibleNodes]);
  const activeCategoryKey = activeCategoryLabel ? labelToCategoryKey.get(activeCategoryLabel) ?? null : null;
  const graphData = useMemo<BrandGraphDataset>(() => {
    const categoryKeys = [...new Set(visibleNodes.map(node => node.entityType || node.entityKind || "unclassified"))].sort();
    const categories = (categoryKeys.length ? categoryKeys : ["memory"])
      .map((key) => ({
        key,
        zh: key === "memory" ? "记忆" : labelForType(key),
        en: key,
        color: COLORS[stableCategoryIndex(key) % COLORS.length]!,
        count: visibleNodes.filter(node => (node.entityType || node.entityKind || "unclassified") === key).length,
      }));
    const categoryByKey = new Map(categories.map(category => [category.key, category]));
    return {
      categories,
      nodes: visibleNodes.map(node => {
        const key = node.entityType || node.entityKind || "unclassified";
        const ref = refOf(node);
        const type = labelForType(node.entityType, node.entityKind);
        return {
          id: ref,
          categoryKey: categoryByKey.has(key) ? key : "memory",
          title: node.label || "未命名实体",
          summary: `${type} · ${node.identityStatus === "candidate" ? "身份待核验" : node.memoryStatus ?? "本人记忆实体"}`,
          identityStatus: node.identityStatus === "candidate" ? "candidate" : "confirmed",
        };
      }),
      links: visibleRelations.flatMap(relation => {
        const fromId = endpoint(relation, "from");
        const toId = endpoint(relation, "to");
        if (!fromId || !toId || !visibleNodeRefs.has(fromId) || !visibleNodeRefs.has(toId)) return [];
        return [{ fromId, toId, status: relation.relationStatus === "candidate" ? "candidate" as const : "confirmed" as const }];
      }),
    };
  }, [visibleNodes, visibleRelations]);
  const selectGraphNode = useCallback((node: { id: string } | null) => setSelected(node?.id ?? null), []);
  const flowActivity = useMemo(() => activity.slice(0, 6), [activity]);
  const arrivalNodes = useMemo(() => nodes.map(node => ({ id: refOf(node), memoryRef: node.memoryRef })), [nodes]);
  const arrivals = useMemoryGraphArrivals({
    nodes: arrivalNodes, activity: flowActivity, visibleNodeIds: visibleNodeRefs,
    scope: activeSessionRef, hidden, ready: Boolean(overview),
  });
  const selectSession = (sessionRef: string) => {
    setSelected(null);
    setActiveSessionRef(sessionRef);
  };
  const returnToAllMemories = () => {
    setSelected(null);
    setActiveSessionRef(null);
  };

  return (
    <section className="student-memory-panel" id="student-panel-memory" aria-label="我的记忆" tabIndex={0} hidden={hidden}>
      <canvas ref={arrivals.canvasRef} className="student-memory-arrivals" aria-hidden="true" />
      <header className="student-memory-lede"><div className="student-memory-brand"><h2>我的记忆</h2><p>{loading ? "正在读取本人记忆数据流" : snapshotStatus === "stale" ? "图谱同步中 · 当前展示最近快照" : overview ? `${overview.coverage.status === "complete" ? "实时数据" : "部分数据"} · 实体与 Session 关系投影` : "本人授权的实体记忆图谱"}</p></div><dl className="student-memory-stats"><div className="student-memory-stat"><dt>实体<em>ENTITIES</em></dt><dd>{stats.entityCount + stats.candidateEntityCount}</dd></div><div className="student-memory-stat"><dt>关系<em>RELATIONS</em></dt><dd>{stats.relationCount + stats.candidateRelationCount}</dd></div><div className="student-memory-stat"><dt>Session<em>SESSIONS</em></dt><dd>{stats.sessionCount}</dd></div><div className="student-memory-stat"><dt>采用<em>ACCEPTED</em></dt><dd>{stats.contextReferenceCount}</dd></div></dl></header>
      {error ? <div className="student-memory-state" role="status"><span>{error}</span><button type="button" onClick={() => setReloadToken(value => value + 1)}>重试</button></div> : null}
      <div className="student-memory-filter" aria-label="记忆数据筛选"><button className={!activeSessionRef ? "active" : ""} onClick={returnToAllMemories}>全部记忆</button>{visibleSessions.map(session => <button key={session.sessionRef} className={activeSessionRef === session.sessionRef ? "active" : ""} onClick={() => selectSession(session.sessionRef)}>{sessionLabels.get(session.sessionRef) ?? session.displayName}</button>)}</div>
      <div className="student-memory-stage brand-graph-surface">
        <BrandGraph className="student-memory-shared-graph" graphData={graphData} activeCategory={activeCategoryKey} onGraphNodeSelect={selectGraphNode} onGraphApiReady={arrivals.onGraphApiReady} selectionScope={activeSessionRef} />
        <button
          type="button"
          className="student-memory-arrival-demo"
          disabled={!arrivals.enabled || graphData.nodes.length === 0}
          onClick={event => arrivals.demo(event.currentTarget)}
        >
          演示新节点流入
        </button>
        <div className="student-memory-graph-caption">{loading && !nodes.length ? "正在读取本人授权数据" : activeSession ? `${activeSessionLabel} · ${visibleNodes.length} 个实体，${visibleRelations.length} 条关联` : visibleNodes.length ? `全部记忆 · ${visibleNodes.length} 个实体，${visibleRelations.length} 条关联${visibleNodes.length < 40 ? " · 球形轮廓参考从 40 个真实节点起" : ""}` : "暂无实体数据 · 数据到达后将在此呈现"}</div>
        {activeSession ? <button className="student-memory-graph-back" type="button" onClick={returnToAllMemories}>返回全部记忆</button> : null}
        {!loading && graphData.nodes.length === 0 ? <div className="student-memory-graph-empty" role="status">{activeSession ? "此 Session 当前没有可呈现的实体子图" : "当前没有可呈现的实体图谱"}</div> : null}
      </div>
      {selectedNode ? (
        <aside className="student-memory-node-detail" aria-live="polite">
          <strong>{selectedNode.label || "未命名实体"}</strong>
          <span>{labelForType(selectedNode.entityType, selectedNode.entityKind)} · {selectedNode.identityStatus === "candidate" ? "Session 局部候选" : "规范实体"}</span>
          <small>分类 {selectedNode.classificationStatus ?? "未分类"} · 记忆状态 {selectedNode.memoryStatus ?? "未知"}</small>
          {detailLoading ? <p>正在读取实体关系</p> : null}
          {detailError ? <small role="status">实体关系暂时不可用</small> : null}
          {detail ? <>
            {detail.attributes.length ? (
              <section>
                <b>属性</b>
                <ul>{detail.attributes.map(attribute => <li key={attribute.attributeRef}>{attribute.predicate} · {displayValue(attribute.value)}</li>)}</ul>
              </section>
            ) : null}
            {detail.relations.length ? (
              <section>
                <b>直接关联</b>
                <ul>{detail.relations.map(relation => (
                  <li key={relation.relationRef}>{relation.predicate ?? "关联"} · {relation.relationStatus === "candidate" ? "候选" : "已确认"}</li>
                ))}</ul>
              </section>
            ) : null}
          </> : null}
        </aside>
      ) : null}
      <footer className="student-memory-deck">
        <section className="student-memory-pane">
          <div className="student-memory-pane-head"><span>Memory → Session</span><span className="dim">真实流动</span></div>
          {activity.length ? (
            <ul className="student-memory-flow">
              {flowActivity.map(entry => (
                <li key={entry.eventRef}>
                  <button
                    ref={element => arrivals.registerSource(entry.eventRef, element)}
                    type="button"
                    className="student-memory-flow-replay"
                    aria-label={`重播${formatTime(entry.recordedAt)}的${activityLabel(entry)}飞入球体`}
                    title="重播此记录的实体飞入动效"
                    disabled={!arrivals.enabled || !visibleNodes.some(node => node.memoryRef && entry.memoryRefs.includes(node.memoryRef))}
                    onClick={() => arrivals.replay(entry.eventRef)}
                  >
                    <span className="who"><i style={{ background: entry.countsAsAcceptedUse ? "#4CC3A5" : "#8FA6C9" }} />{activityLabel(entry)}</span>
                    <span className="file">{entry.memoryRefs.length} 条记忆</span>
                    <span className="verb">{formatTime(entry.recordedAt)}</span>
                  </button>
                </li>
              ))}
            </ul>
          ) : <p className="student-memory-empty-copy">暂无记忆流动事件</p>}
          <div className="student-memory-qa">
            <p className="ask">来源状态</p>
            <div className="answer">
              <div className="who">
                <b>{overview?.coverage.status === "complete" ? "已对齐" : overview ? "部分对齐" : "等待读取"}</b>
                <span className="tally">候选不会伪装成确认</span>
              </div>
              <p className="line">{selectedNode ? "已选中一个实体，可继续查看它的关系。" : "点击节点查看实体分类与关联。"}</p>
            </div>
          </div>
        </section>
        <section className="student-memory-pane">
          <div className="student-memory-pane-head"><span>实体分类</span><span className="dim">按当前筛选</span></div>
          <div className="student-memory-cats">
            {categoryCounts.length ? categoryCounts.map(([label, count], index) => {
              const on = activeCategoryLabel === label;
              return (
                <button
                  type="button"
                  className={on ? "cat is-on" : "cat"}
                  key={label}
                  aria-pressed={on}
                  onClick={() => setActiveCategoryLabel(current => current === label ? null : label)}
                >
                  <i style={{ background: COLORS[index % COLORS.length] }} />
                  <span>{label}</span>
                  <em>{count}</em>
                </button>
              );
            }) : <p className="student-memory-empty-copy">暂无实体分类</p>}
          </div>
          <div className="student-memory-log">
            <div className="log-title">Session 关联程度</div>
            {visibleSessionRelations.length ? (
              <ul>
                {visibleSessionRelations.slice(0, 5).map(relation => (
                  <li key={relation.relationRef}>
                    <span className="t">{relationLabel(relation.layoutState)}</span>
                    <span className="v">R {relation.contentRelatedness.score == null ? "—" : relation.contentRelatedness.score.toFixed(2)}</span>
                    <span className="p">U {relation.useStrength == null ? "—" : relation.useStrength.toFixed(2)} · 采用 {relation.acceptedUseCount}{relation.coverage.status === "partial" ? " · 已知下界" : ""}</span>
                  </li>
                ))}
              </ul>
            ) : <p className="student-memory-empty-copy">当前没有可计算的 Session 对</p>}
          </div>
        </section>
      </footer>
    </section>
  );
}
