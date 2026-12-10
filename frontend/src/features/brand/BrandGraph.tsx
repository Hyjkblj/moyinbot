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

/**
 * 演示文案：主观的情绪、时刻、人物、念头，不是流程条目。
 * 全部是虚构示例，不来自任何真实记录。
 */
const MOCK_TITLES: Record<string, string[]> = {
  people: ["林岚", "老周", "阿臻", "小满", "陈老师", "值日生"],
  projects: ["放映计划", "毕业展", "社团招新", "校庆筹备", "春游", "读书会"],
  decisions: ["再等等", "就这样吧", "换个方向", "先放一放", "定了", "回头再说"],
  ideas: ["突然想到", "半夜的念头", "记下来", "也许可以", "想试试", "留着"],
  sources: ["周三的雨", "傍晚的天台", "食堂门口", "图书馆三楼", "操场看台", "放学路上"],
  daily: ["有点累", "今天还行", "挺开心的", "有点想睡", "在想事情", "发会儿呆"],
};

const MOCK_NOTES = [
  "那一刻的心情，现在想起来还是有点模糊。",
  "本来只是随口一说，后来却记了很久。",
  "具体说了什么记不清了，只记得当时的光线。",
  "不是什么大事，但就是想留着。",
  "后来再也没提过，也没真的放下。",
  "那天风很大，我们沿着操场走了很久。",
  "当时觉得很难，现在看好像也没什么。",
  "只留下一个很短的瞬间，和一句话。",
];

const MOCK_TAGS = ["心情", "时刻", "人物", "念头", "天气", "约定"];

const NODE_COUNT = 420;
const GROW_EVERY_MS = 5000;
const GROW_LIMIT = 1200;

/** 常驻标签：只标少数几个节点，避免 400+ 节点全标 */
const LABEL_FRACTION: { key: string; frac: number }[] = [
  { key: "projects", frac: 0.4 },
  { key: "decisions", frac: 0.25 },
  { key: "ideas", frac: 0.3 },
  { key: "sources", frac: 0.62 },
];

const baseLayout = clusteredLayout(CLUSTERS);

function pickTitle(cat: Category, seed: number): string {
  const titles = MOCK_TITLES[cat.key] ?? [cat.zh];
  return titles[seed % titles.length];
}

export function BrandGraph({ className = "" }: { className?: string }) {
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const [selected, setSelected] = useState<{ node: NodeSpec; deg: number } | null>(null);
  const [hover, setHover] = useState<{ node: NodeSpec; x: number; y: number } | null>(null);
  const [labels, setLabels] = useState<{ node: NodeSpec; x: number; y: number }[]>([]);

  const opts: UseGraphOptions = useMemo(() => ({
    categories: CATEGORIES,
    layouts: {
      // 初始节点也走同一套文案：clusteredLayout 自己生成的标题是「类别 #序号」，
      // 那是索引不是内容。
      base: (count: number, cats: Category[]) =>
        baseLayout(count, cats, { sizeScale: 1.1 }).map((n, i) => ({
          ...n,
          title: pickTitle(n.cat, i),
          summary: MOCK_NOTES[(i * 5 + 3) % MOCK_NOTES.length],
          tags: [MOCK_TAGS[i % MOCK_TAGS.length], MOCK_TAGS[(i + 3) % MOCK_TAGS.length]],
        })),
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
    noteFor: (index: number, cat: Category) =>
      `${pickTitle(cat, index)}：${MOCK_NOTES[(index * 5 + 3) % MOCK_NOTES.length]}`,
  }), []);

  const graph = useGraph(
    canvasRef,
    opts,
    (node, deg) => setSelected(node ? { node, deg } : null),
    (node, x, y) => setHover(node ? { node, x, y } : null),
  );
  const emit = graph.emit;

  // 常驻标签：节点数固定后挑一次，之后跟随屏幕坐标
  const labelNodes = useMemo(() => {
    const nodes = opts.layouts.base(NODE_COUNT, CATEGORIES);
    return LABEL_FRACTION.map(({ key, frac }) => {
      const list = nodes.filter((n) => n.cat.key === key);
      return list[Math.floor(list.length * frac) % list.length];
    }).filter((n): n is NodeSpec => Boolean(n));
  }, []);

  // 每 5 秒发射一束粒子，落地时才真正长出节点——节点是飞进来的，不是在球面上
  // 凭空冒出来的。依赖 emit（useCallback 稳定）而不是 graph——后者每次渲染都是
  // 新对象，依赖它会让选中节点时的重渲染重置定时器。
  const emitRef = useRef(emit);
  emitRef.current = emit;
  useEffect(() => {
    let cursor = 0;
    const timer = window.setInterval(() => {
      const cat = CATEGORIES[cursor % CATEGORIES.length];
      cursor += 1;
      emitRef.current(cat.key);
    }, GROW_EVERY_MS);
    return () => window.clearInterval(timer);
  }, []);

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
          <div className="t-title">{hover.node.title}</div>
          {hover.node.summary ? <div className="t-sum">{hover.node.summary}</div> : null}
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
              {selected.node.cat.zh} · <b>{selected.deg}</b> 条关联
            </div>
            {selected.node.summary ? (
              <div className="brand-graph-selbar-note">{selected.node.summary}</div>
            ) : null}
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
