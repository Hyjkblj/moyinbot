/**
 * BrandGraph —— 登录页左侧的品牌图谱背景
 *
 * 复用 features/brand/graph 的布局 / 连接 / 渲染三层。图谱本身不含业务数据：
 * 渲染层没有 fillText，画布上只有点和线，所以这里不需要真实节点内容。
 *
 * 相对原组件的取舍：
 *  · 去掉控制面板（形态 / 阶段 / 融合），登录页只要一幅背景
 *  · 不开融合：画面停在稳定旋转的球群，而不是在「分开」和「合一」之间反复跳
 *  · 拖拽旋转保留：跟手转动比静止更有生气
 */
import { useMemo, useRef } from "react";

import { GraphCanvas } from "./graph/components/GraphCanvas";
import { useGraph, type UseGraphOptions } from "./graph/hooks/useGraph";
import { clusteredLayout, pointLayout } from "./graph/modules/layouts";
import { chainLinker, neighborLinker } from "./graph/modules/linkers";
import { bridgePlan } from "./graph/modules/mergers";
import type { Category, NodeSpec, Vec3 } from "./graph/core/types";

/**
 * 分类只决定颜色和聚团方向，名字不会出现在画面上。
 * 沿用「记忆宇宙」的概念分组，让配色有出处而不是随手挑的。
 */
const CATEGORIES: Category[] = [
  { key: "people", zh: "人物", en: "People", color: "#5B9DF9", count: 0 },
  { key: "projects", zh: "项目", en: "Projects", color: "#4CC3A5", count: 0 },
  { key: "decisions", zh: "决策", en: "Decisions", color: "#F0866B", count: 0 },
  { key: "ideas", zh: "想法", en: "Ideas", color: "#9C7BEA", count: 0 },
  { key: "sources", zh: "来源", en: "Sources", color: "#5CC2E8", count: 0 },
  { key: "daily", zh: "日志", en: "Daily", color: "#E5B94A", count: 0 },
];

/** 每个类别在球面上偏向哪一侧，聚团用 */
const CLUSTERS: Record<string, Vec3> = {
  sources: [0.3, -0.86, -0.42],
  projects: [-0.62, -0.44, -0.65],
  people: [0.42, 0.78, -0.46],
  ideas: [0.18, 0.08, 0.98],
  decisions: [-0.8, 0.34, 0.49],
  daily: [0.86, 0.3, 0.42],
};

const NODE_COUNT = 150;

const baseLayout = clusteredLayout(CLUSTERS);

export function BrandGraph({ className = "" }: { className?: string }) {
  const canvasRef = useRef<HTMLCanvasElement>(null);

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

  useGraph(canvasRef, opts);

  return <GraphCanvas canvasRef={canvasRef} className={className} />;
}
