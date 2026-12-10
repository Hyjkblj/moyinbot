/**
 * BrandGraph —— 登录页左侧的品牌图谱背景
 *
 * 复用 features/brand/graph 的布局 / 连接 / 渲染三层。
 *
 * 数据说明：节点内容是**演示数据**，由下面的 MOCK_* 表组合生成，不来自任何
 * 真实学生或流程。图谱每 5 秒长出一批节点，用来表现「记忆在累积」；选中节点
 * 时在右下角显示该节点的演示字段。
 */
import { useEffect, useMemo, useRef, useState } from "react";

import { GraphCanvas } from "./graph/components/GraphCanvas";
import { useGraph, type UseGraphOptions } from "./graph/hooks/useGraph";
import { clusteredLayout, pointLayout } from "./graph/modules/layouts";
import { chainLinker, neighborLinker } from "./graph/modules/linkers";
import { bridgePlan } from "./graph/modules/mergers";
import type { Category, LinkSpec, NodeSpec, Vec3 } from "./graph/core/types";

/** 分类只决定颜色和聚团方向 */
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

/** 演示用标题素材，按类别区分 */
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

const baseLayout = clusteredLayout(CLUSTERS);

/** 给一批新节点取演示内容 */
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

  const graph = useGraph(canvasRef, opts, (node, deg) => {
    setSelected(node ? { node, deg } : null);
  });
  const grow = graph.grow;

  // 每 5 秒长出一批节点：新节点带 heat，渲染层会放大并提亮，随后在动画循环里退去。
  // 依赖 grow 而不是 graph：hook 每次渲染都返回新对象，而 grow 是 useCallback 稳定的，
  // 依赖 graph 会让选中节点时的重渲染重置这个定时器，增长就永远等不到。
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
          const node = mockNode(index, cat, parent?.base ?? [0, 0, 1], index);
          nodes.push(node);
          if (parent) links.push({ a: existing.indexOf(parent), b: index, kind: "same" as const });
        }
        return { nodes, links };
      });
    }, GROW_EVERY_MS);
    return () => window.clearInterval(timer);
  }, [grow]);

  return (
    <>
      <GraphCanvas canvasRef={canvasRef} className={className} />
      {selected ? (
        <aside className="brand-graph-detail" aria-live="polite">
          <strong>{selected.node.title}</strong>
          <span>{selected.node.cat.zh} · {selected.deg} 条关联</span>
          {selected.node.summary ? <p>{selected.node.summary}</p> : null}
          {selected.node.tags?.length ? (
            <ul>{selected.node.tags.map((tag) => <li key={tag}>{tag}</li>)}</ul>
          ) : null}
          <small>演示数据</small>
        </aside>
      ) : null}
    </>
  );
}
