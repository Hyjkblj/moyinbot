/**
 * BrandGraph —— 登录页左侧的品牌图谱背景
 *
 * 复用 features/brand/graph 的布局 / 连接 / 渲染三层，叠层结构对齐参考实现
 * （.openmotion/replica/app）：光晕 / 节点标签 / 悬停提示 / 选中条。
 *
 * 数据说明：节点内容是**演示数据**，由 MOCK_* 表组合生成，不来自任何真实
 * 学生或流程。图谱每 5 秒长出一批节点；选中节点时在右下角显示演示字段。
 */
import { useEffect, useMemo, useRef, useState } from "react";

import { GraphCanvas } from "./graph/components/GraphCanvas";
import { useGraph, type UseGraphOptions } from "./graph/hooks/useGraph";
import { clusteredLayout, pointLayout } from "./graph/modules/layouts";
import { neighborLinker } from "./graph/modules/linkers";
import { bridgePlan } from "./graph/modules/mergers";
import type { Category, LinkSpec, NodeSpec, Vec3 } from "./graph/core/types";

const CATEGORIES: Category[] = [
  { key: "people", zh: "人物", en: "People", color: "#5B9DF9", count: 0 },
  { key: "projects", zh: "项目", en: "Projects", color: "#4CC3A5", count: 0 },
  { key: "decisions", zh: "决策", en: "Decisions", color: "#F0866B", count: 0 },
  { key: "ideas", zh: "想法", en: "Ideas", color: "#9C7BEA", count: 0 },
  { key: "sources", zh: "来源", en: "Sources", color: "#5CC2E8", count: 0 },
  { key: "daily", zh: "日志", en: "Daily", color: "#E5B94A", count: 0 },
];

const CLUSTERS: Record<string, Vec3> = {
  sources: [0.3, -0.86, -0.42],
  projects: [-0.62, -0.44, -0.65],
  people: [0.42, 0.78, -0.46],
  ideas: [0.18, 0.08, 0.98],
  decisions: [-0.8, 0.34, 0.49],
  daily: [0.86, 0.3, 0.42],
};

const MOCK_TITLES: Record<string, string[]> = {
  people: ["助教", "答辩秘书", "班级联络人", "指导教师", "审核人", "值班同学"],
  projects: ["开题报告", "中期检查", "结题材料", "年鉴填写", "体测登记", "奖学金申报"],
  decisions: ["通过", "退回补充", "延期申请", "免修认定", "缓考批准", "名单确认"],
  ideas: ["抽样方案", "评分口径", "材料清单", "模板调整", "提醒时机", "归档规则"],
  sources: ["通知正文", "附件表格", "会议纪要", "课程大纲", "班级群消息", "历史提交"],
  daily: ["提交一次", "修改草稿", "查看进度", "补充附件", "确认通知", "导出记录"],
};

const MOCK_SUMMARIES = [
  "演示条目，用于展示图谱节点的信息结构。",
  "占位内容，不代表任何真实记录。",
  "示例摘要，说明该节点在图谱中的含义。",
  "虚构数据，仅用于界面演示。",
];

const MOCK_TAGS = ["演示", "示例", "占位", "样例", "示意"];

const NODE_COUNT = 420;
const GROW_EVERY_MS = 5000;
const GROW_BATCH = 14;
const GROW_LIMIT = 1200;

/** 常驻标签：只标少数几个节点，避免 400+ 节点全标 */
const LABEL_FRACTION: { key: string; frac: number }[] = [
  { key: "projects", frac: 0.4 },
  { key: "decisions", frac: 0.25 },
  { key: "ideas", frac: 0.3 },
  { key: "sources", frac: 0.62 },
];

const baseLayout = clusteredLayout(CLUSTERS);

function mockNode(index: number, cat: Category, base: Vec3, seed: number): NodeSpec {
  const titles = MOCK_TITLES[cat.key] ?? [cat.zh];
  const pick = (list: string[], offset: number) => list[(seed + offset) % list.length];
  return {
    id: `${cat.key}-${index}`,
    cat,
    base,
    shell: 0.86 + ((seed * 37) % 100) / 700,
    r: 1.4 + ((seed * 53) % 100) / 55,
    side: 0 as const,
    title: `${pick(titles, 0)} #${index}`,
    summary: pick(MOCK_SUMMARIES, 1),
    tags: [pick(MOCK_TAGS, 2), pick(MOCK_TAGS, 3)],
    backlinks: 2 + ((seed * 7) % 18),
    phase: ((seed * 91) % 628) / 100,
    heat: 1,
  };
}

export function BrandGraph({ className = "" }: { className?: string }) {
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const [selected, setSelected] = useState<{ node: NodeSpec; deg: number } | null>(null);
  const [hover, setHover] = useState<{ node: NodeSpec; x: number; y: number } | null>(null);
  const [labels, setLabels] = useState<{ node: NodeSpec; x: number; y: number }[]>([]);

  const opts: UseGraphOptions = useMemo(() => ({
    categories: CATEGORIES,
    layouts: {
      base: (count: number, cats: Category[]) => baseLayout(count, cats, { sizeScale: 1.1 }),
      left: (cats: Category[]) => pointLayout(1, [cats[3]], {}),
      right: (cats: Category[]) => pointLayout(1, [cats[0]], {}),
    },
    linkers: {
      intra: neighborLinker,
      bridges: (left: NodeSpec[], right: NodeSpec[], t: number) => bridgePlan(left, right, t, 0.42, 16),
    },
    counts: { base: NODE_COUNT, left: 1, right: 1 },
    mergeSep: 1.35,
    formScale: 1,
  }), []);

  const graph = useGraph(
    canvasRef,
    opts,
    (node, deg) => setSelected(node ? { node, deg } : null),
    (node, x, y) => setHover(node ? { node, x, y } : null),
  );
  const grow = graph.grow;

  // 常驻标签：节点数固定后挑一次，之后跟随屏幕坐标
  const labelNodes = useMemo(() => {
    const nodes = baseLayout(NODE_COUNT, CATEGORIES, { sizeScale: 1.1 });
    return LABEL_FRACTION.map(({ key, frac }) => {
      const list = nodes.filter((n) => n.cat.key === key);
      return list[Math.floor(list.length * frac) % list.length];
    }).filter((n): n is NodeSpec => Boolean(n));
  }, []);

  // 每 5 秒长出一批节点。依赖 grow（useCallback 稳定）而不是 graph——后者每次
  // 渲染都是新对象，依赖它会让选中节点时的重渲染重置定时器。
  useEffect(() => {
    const timer = window.setInterval(() => {
      grow((existing) => {
        if (existing.length >= GROW_LIMIT) return { nodes: [], links: [] };
        const nodes: NodeSpec[] = [];
        const links: LinkSpec[] = [];
        for (let k = 0; k < GROW_BATCH; k++) {
          const index = existing.length + nodes.length;
          const cat = CATEGORIES[index % CATEGORIES.length];
          const parent = existing[(index * 7) % existing.length];
          nodes.push(mockNode(index, cat, parent?.base ?? [0, 0, 1], index));
          if (parent) links.push({ a: existing.indexOf(parent), b: index, kind: "same" as const });
        }
        return { nodes, links };
      });
    }, GROW_EVERY_MS);
    return () => window.clearInterval(timer);
  }, [grow]);

  // 标签跟随节点位置：画布每帧都在转，标签需要跟着走。这里读 hook 暴露的屏幕
  // 坐标而不是自己投影，避免和渲染层算出两套位置。
  const { nodesRef, screenRef } = graph;
  useEffect(() => {
    const id = window.setInterval(() => {
      const nodes = nodesRef.current;
      const screen = screenRef.current;
      if (!nodes.length || !screen.length) return;
      setLabels(
        labelNodes.flatMap((node) => {
          // 按 id 匹配：labelNodes 是独立生成的节点对象，和 hook 内部的不是同一
          // 批引用，indexOf 永远返回 -1。
          const idx = nodes.findIndex((n) => n.id === node.id);
          const s = screen[idx];
          // 转到背面的节点不标，避免标签压在看不见的节点上
          if (idx < 0 || !s || s.z < 0) return [];
          return [{ node, x: s.x, y: s.y }];
        }),
      );
    }, 120);
    return () => window.clearInterval(id);
  }, [nodesRef, screenRef, labelNodes]);

  return (
    <>
      <div className="brand-graph-halo" aria-hidden="true" />
      <GraphCanvas canvasRef={canvasRef} className={className} />
      <div className="brand-graph-labels" aria-hidden="true">
        {labels.map(({ node, x, y }) => (
          <span
            key={node.id}
            className="brand-graph-label"
            style={{ left: x, top: y, ["--dot" as string]: node.cat.color }}
          >
            <i />
            {node.title}
          </span>
        ))}
      </div>
      {hover && !selected ? (
        <div className="brand-graph-tooltip" style={{ left: hover.x, top: hover.y - 14 }} role="tooltip">
          <div className="t-path">{hover.node.cat.en}/{hover.node.title}.md</div>
          {hover.node.summary ? <div className="t-sum">{hover.node.summary}</div> : null}
          <div className="t-tag">
            {hover.node.cat.zh} · {hover.node.backlinks} 条反链
            {hover.node.tags?.length ? ` · ${hover.node.tags.join(" · ")}` : ""}
          </div>
        </div>
      ) : null}
      {selected ? (
        <aside
          className="brand-graph-selbar"
          style={{ ["--sel" as string]: selected.node.cat.color }}
          aria-live="polite"
        >
          <span className="brand-graph-selbar-dot" />
          <div className="brand-graph-selbar-main">
            <div className="brand-graph-selbar-title">{selected.node.title}</div>
            <div className="brand-graph-selbar-meta">
              {selected.node.cat.zh} · <b>{selected.deg}</b> 条直连 · <b>{selected.node.backlinks}</b> 条反链
            </div>
            <div className="brand-graph-selbar-note">演示数据</div>
          </div>
          <button
            type="button"
            className="brand-graph-selbar-clear"
            aria-label="取消选中"
            onClick={() => graph.selectNode(-1)}
          >
            ×
          </button>
        </aside>
      ) : null}
    </>
  );
}
