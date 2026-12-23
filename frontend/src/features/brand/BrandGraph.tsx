/**
 * BrandGraph —— 登录页品牌图谱与学生记忆图谱共用的球体画布
 *
 * 复用 features/brand/graph 的布局 / 连接 / 渲染三层，叠层结构对齐参考实现
 * （.openmotion/replica/app）：光晕 / 节点标签 / 悬停提示 / 选中条。
 *
 * 数据说明：节点内容是**演示数据**，由 MOCK_* 表组合生成，不来自任何真实
 * 学生或流程。图谱每 5 秒长出一批节点；选中节点时在右下角显示演示字段。
 */
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";

import "./graph/brandGraph.css";
import { GraphCanvas } from "./graph/components/GraphCanvas";
import { useGraph, type UseGraphOptions } from "./graph/hooks/useGraph";
import { clusteredLayout, pointLayout } from "./graph/modules/layouts";
import { neighborLinker } from "./graph/modules/linkers";
import { bridgePlan } from "./graph/modules/mergers";
import type { Category, LinkSpec, NodeSpec, Vec3 } from "./graph/core/types";

export interface BrandGraphDataset {
  categories: Category[];
  nodes: Array<{
    id: string;
    categoryKey: string;
    title: string;
    summary?: string;
    identityStatus?: "confirmed" | "candidate";
    /** Optional visual size for domain roots such as Session nodes. */
    radius?: number;
    /** Keep domain roots prominent and their labels visible on either hemisphere. */
    isRoot?: boolean;
  }>;
  links: Array<{
    fromId: string;
    toId: string;
    status?: "confirmed" | "candidate";
    /** Relative relationship strength in the 0..1 range. */
    strength?: number;
  }>;
}

export interface BrandGraphArrivalApi {
  /** Current viewport coordinates, shared with the node renderer. */
  getNodePosition: (id: string) => { x: number; y: number; z: number; color: string } | null;
  setArriving: (ids: readonly string[], arriving: boolean) => void;
  land: (id: string) => void;
}

function clustersForCategories(categories: Category[]): Record<string, Vec3> {
  return Object.fromEntries(categories.map((category) => {
    const y = (nodeSeed(category.key) / 0xffffffff) * 1.8 - 0.9;
    const radius = Math.sqrt(Math.max(0, 1 - y * y));
    const angle = (nodeSeed(`${category.key}:cluster`) / 0xffffffff) * Math.PI * 2;
    return [category.key, [Math.cos(angle) * radius, y, Math.sin(angle) * radius] as Vec3];
  }));
}

function nodeSeed(value: string) {
  return value.split("").reduce((hash, character) => Math.imul(hash ^ character.charCodeAt(0), 16777619) >>> 0, 2166136261);
}

function entitySphereNode(
  item: BrandGraphDataset["nodes"][number],
  category: Category,
  cluster: Vec3,
  sparsePosition?: Vec3,
  /** 真实数据（学生记忆页）在白底卡片上，需要更大的点；登录页是深蓝底 */
  denseOnLightBackground = false,
): NodeSpec {
  let seed = nodeSeed(item.id);
  const random = () => {
    seed = (Math.imul(seed, 1664525) + 1013904223) >>> 0;
    return seed / 4294967296;
  };
  const x = (random() - 0.5) * 1.1;
  const y = (random() - 0.5) * 1.1;
  const z = (random() - 0.5) * 1.1;
  const mixed: Vec3 = [cluster[0] * 0.72 + x, cluster[1] * 0.72 + y, cluster[2] * 0.72 + z];
  const magnitude = Math.hypot(...mixed) || 1;
  return {
    id: item.id,
    cat: category,
    base: sparsePosition ?? [mixed[0] / magnitude, mixed[1] / magnitude, mixed[2] / magnitude],
    shell: sparsePosition ? 1 : 0.88 + random() * 0.12,
    // 白底上 1.5~3px 的点几乎不可见，真实数据用更大的半径；登录页深蓝底保持原样。
    r: item.radius ?? (sparsePosition
      ? 4 + random() * 1.5
      : denseOnLightBackground
        ? 2.6 + random() * 1.6
        : 1.55 + random() * 1.65),
    side: 0,
    title: item.title,
    summary: item.summary,
    tags: item.identityStatus === "candidate" ? ["待核验"] : [],
    backlinks: 0,
    phase: random() * Math.PI * 2,
    identityStatus: item.identityStatus,
    isRoot: item.isRoot,
  };
}

/**
 * 十个类别。原先六个是流程化的名字（项目 / 决策 / 来源 / 日志），读起来像
 * 工单；这里换成生活里的切面，节点内容也跟着变成主观的记录。
 */
const CATEGORIES: Category[] = [
  { key: "people", zh: "人物", en: "People", color: "#5B9DF9", count: 0 },
  { key: "moments", zh: "时刻", en: "Moments", color: "#5CC2E8", count: 0 },
  { key: "moods", zh: "情绪", en: "Moods", color: "#F0866B", count: 0 },
  { key: "thoughts", zh: "念头", en: "Thoughts", color: "#9C7BEA", count: 0 },
  { key: "choices", zh: "决定", en: "Choices", color: "#E5B94A", count: 0 },
  { key: "promises", zh: "约定", en: "Promises", color: "#4CC3A5", count: 0 },
  { key: "weather", zh: "天气", en: "Weather", color: "#8FA6C9", count: 0 },
  { key: "things", zh: "物件", en: "Things", color: "#D98BA8", count: 0 },
  { key: "places", zh: "地方", en: "Places", color: "#A3C46C", count: 0 },
  { key: "sounds", zh: "声音", en: "Sounds", color: "#E8A15C", count: 0 },
];

/** 每个类别在球面上偏向哪一侧。十个方向大致均布，聚团才不会互相挤在一起 */
const CLUSTERS: Record<string, Vec3> = {
  people: [0.42, 0.78, -0.46],
  moments: [0.3, -0.86, -0.42],
  moods: [-0.62, -0.44, -0.65],
  thoughts: [0.18, 0.08, 0.98],
  choices: [-0.8, 0.34, 0.49],
  promises: [0.86, 0.3, 0.42],
  weather: [-0.25, 0.9, 0.36],
  things: [0.7, -0.5, 0.5],
  places: [-0.35, -0.6, 0.72],
  sounds: [-0.7, 0.6, -0.38],
};

/**
 * 演示文案：主观的情绪、时刻、人物、念头，不是流程条目。
 * 全部是虚构示例，不来自任何真实记录。
 */
const MOCK_TITLES: Record<string, string[]> = {
  people: ["林岚", "老周", "阿臻", "小满", "陈老师", "值日生", "室友阿宁", "班长", "门卫大爷", "乐队主唱", "隔壁班的那个"],
  moments: ["周三的雨", "傍晚的天台", "食堂门口", "图书馆三楼", "操场看台", "放学路上", "凌晨的便利店", "阳台的黄昏", "晚自习停电", "运动会那天"],
  moods: ["有点累", "今天还行", "挺开心的", "有点想睡", "在想事情", "发会儿呆", "说不出的闷", "突然很轻", "有点紧张", "莫名安心"],
  thoughts: ["突然想到", "半夜的念头", "记下来", "也许可以", "想试试", "留着", "算了", "以后再说", "原来如此", "差点忘了"],
  choices: ["再等等", "就这样吧", "换个方向", "先放一放", "定了", "回头再说", "不改了", "赌一把", "还是算了", "就这么办"],
  promises: ["周五见", "老地方", "到时候再说", "下次一定", "等我", "别忘了", "说好了", "拉钩", "明年再看", "毕业以后"],
  weather: ["晴转多云", "台风天", "梅雨季", "起雾的早晨", "雪后的操场", "闷热的午后", "晚风很凉", "太阳很好", "快下雨了", "入秋第一场"],
  things: ["那本笔记", "旧球鞋", "录音带", "半张票根", "褪色的照片", "钥匙串", "断了的橡皮", "传纸条", "那个水杯", "一张书签"],
  places: ["教学楼天台", "操场看台", "图书馆三楼", "食堂二楼", "宿舍阳台", "校门口", "篮球场边", "实验楼走廊", "楼梯转角", "小卖部"],
  sounds: ["晚自习的铃声", "下课的喧闹", "走廊的脚步", "雨打窗户", "广播里的歌", "远处的吉他", "操场上的喊声", "翻书的声音", "有人喊我名字", "很安静"],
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
  "记得那天的天气，不记得为什么难过。",
  "有人在旁边笑，我假装没听见。",
  "本来想说点什么，最后还是咽回去了。",
  "很久以后才明白那是什么意思。",
  "说的时候很认真，后来谁也没再提。",
  "那天走了很远的路，回家时天已经黑了。",
  "现在想起来，只觉得那时的自己很陌生。",
  "好像什么都没发生，又好像什么都变了。",
  "如果当时多说一句，大概会不一样。",
  "我记得那个位置，也记得那天的沉默。",
  "后来我们都去了不同的地方。",
  "只是一句话，我却记了整整一个学期。",
];

const MOCK_TAGS = ["心情", "时刻", "人物", "念头", "天气", "约定", "季节", "物件", "地方", "声音", "夏天", "冬天", "很久以后", "那天"];

const NODE_COUNT = 1286;
const LINK_COUNT = 2308;
/** 实际画出来的连线数。比 LINK_COUNT 少，按度数从最密的地方删，不留孤立节点。 */
const DRAWN_LINKS = 1300;
const GROW_EVERY_MS = 5000;
const GROW_LIMIT = 1286;

/** 常驻标签：只标少数几个节点，避免 400+ 节点全标 */
/** 标签占位：宽按字数估算（11.5px 中文约等于一个字宽），高是药丸本身的高度 */
const LABEL_CHAR_W = 12;
const LABEL_PAD_X = 34;
const LABEL_H = 30;
const LABEL_GAP = 8;

const LABEL_FRACTION: { key: string; frac: number }[] = [
  { key: "people", frac: 0.4 },
  { key: "moods", frac: 0.25 },
  { key: "thoughts", frac: 0.3 },
  { key: "moments", frac: 0.62 },
  { key: "places", frac: 0.5 },
];

const baseLayout = clusteredLayout(CLUSTERS);

function pickTitle(cat: Category, seed: number): string {
  const titles = MOCK_TITLES[cat.key] ?? [cat.zh];
  return titles[seed % titles.length];
}

export function BrandGraph({
  className = "",
  fragmentCount,
  centerXRef,
  onReady,
  graphData,
  onGraphNodeSelect,
  onGraphApiReady,
  selectionScope,
  activeCategory = null,
}: {
  className?: string;
  fragmentCount?: number;
  /** 受控的分类高亮：传 key 时该类别保持醒目，其余压暗 */
  activeCategory?: string | null;
  /** 外部动画驱动的球心水平位置（0~1）；不传就用 focusX */
  centerXRef?: { current: number };
  /** 图谱首次绘制后回调，拿到它就能触发呼吸（登录页开场用） */
  onReady?: (api: { triggerBreathe: (fromPhase?: number, onSettled?: () => void) => void }) => void;
  /** 可选的真实业务数据。传入后禁用登录页的演示节点增长。 */
  graphData?: BrandGraphDataset;
  onGraphNodeSelect?: (node: NodeSpec | null, degree: number) => void;
  onGraphApiReady?: (api: BrandGraphArrivalApi | null) => void;
  selectionScope?: string | null;
}) {
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const [selected, setSelected] = useState<{ node: NodeSpec; deg: number } | null>(null);
  const [hover, setHover] = useState<{ node: NodeSpec; x: number; y: number } | null>(null);
  const [labels, setLabels] = useState<{ node: NodeSpec; x: number; y: number }[]>([]);

  const opts: UseGraphOptions = useMemo(() => ({
    categories: graphData?.categories ?? CATEGORIES,
    layouts: {
      // 初始节点也走同一套文案：clusteredLayout 自己生成的标题是「类别 #序号」，
      // 那是索引不是内容。
      base: (count: number, cats: Category[]) => {
        if (graphData) {
          const categories = new Map(cats.map((category) => [category.key, category]));
          const categoryClusters = clustersForCategories(cats);
            // Sparse graphs need coverage across the sphere to remain legible.
            // Sort by stable ID so input order does not change the layout.
            const items = graphData.nodes.length <= 64
              ? [...graphData.nodes].sort((a, b) => a.id.localeCompare(b.id))
              : graphData.nodes;
            return items.flatMap((item, index) => {
            const cat = categories.get(item.categoryKey) ?? cats[0];
            const cluster = categoryClusters[item.categoryKey] ?? [0, 0, 1];
              const y = 1 - 2 * (index + 0.5) / items.length;
              const radius = Math.sqrt(Math.max(0, 1 - y * y));
              const angle = index * Math.PI * (3 - Math.sqrt(5));
              const position: Vec3 | undefined = items.length <= 64
            ? [Math.cos(angle) * radius, y, Math.sin(angle) * radius] : undefined;
              return cat ? [entitySphereNode(item, cat, cluster, position, true)] : [];
          });
        }
        return baseLayout(count, CATEGORIES, { sizeScale: 1.1 }).map((n, i) => ({
          ...n,
          title: pickTitle(n.cat, i),
          summary: MOCK_NOTES[(i * 5 + 3) % MOCK_NOTES.length],
          tags: [MOCK_TAGS[i % MOCK_TAGS.length], MOCK_TAGS[(i + 3) % MOCK_TAGS.length]],
        }));
      },
      left: (cats: Category[]) => pointLayout(1, [cats[3]], {}),
      right: (cats: Category[]) => pointLayout(1, [cats[0]], {}),
    },
    linkers: {
      // neighborLinker 给出的条数是个近似值（够了就停，落点取决于节点顺序）。
      // 先取前 LINK_COUNT 条，再把被裁掉的部分按「能连上还没连过的节点」补回来，
      // 否则尾部会留下几十个一条线都没有的孤立节点。
      intra: (nodes: NodeSpec[]) => {
        if (graphData) {
          const indexById = new Map(nodes.map((node, index) => [node.id, index]));
          return graphData.links.flatMap((link) => {
            const a = indexById.get(link.fromId);
            const b = indexById.get(link.toId);
            if (a === undefined || b === undefined) return [];
            return [{ a, b, kind: "same" as const, status: link.status ?? "confirmed", w: link.strength }];
          });
        }
        const all = neighborLinker(nodes)
        if (all.length <= LINK_COUNT) return all

        // 第一遍：每个节点至少连一条线。直接截断前 LINK_COUNT 条会留下几十个
        // 一条线都没有的孤立节点，因为被裁掉的是尾部的边。
        const linked = new Set<number>()
        const picked: LinkSpec[] = []
        const rest: LinkSpec[] = []
        for (const l of all) {
          const fresh = !linked.has(l.a) || !linked.has(l.b)
          if (fresh && picked.length < LINK_COUNT) {
            picked.push(l)
            linked.add(l.a)
            linked.add(l.b)
          } else {
            rest.push(l)
          }
        }
        // 第二遍：按原顺序补到 LINK_COUNT
        for (const l of rest) {
          if (picked.length >= LINK_COUNT) break
          picked.push(l)
        }

        // 第三遍：只画 DRAWN_LINKS 条。2308 条压在 1286 个节点上太密。
        // 从最密的地方开始删（两端度数之和最大的边），并且只在两端都还留着别的线时
        // 才删——隔一条删一条会留下上百个一条线都没有的节点。
        if (picked.length <= DRAWN_LINKS) return picked
        const deg = new Array<number>(nodes.length).fill(0)
        for (const l of picked) { deg[l.a]++; deg[l.b]++ }
        const byDensity = picked
          .map((l, i) => ({ l, i, sum: deg[l.a] + deg[l.b] }))
          .sort((p, q) => q.sum - p.sum || p.i - q.i)
        const dropped = new Set<number>()
        let toDrop = picked.length - DRAWN_LINKS
        for (const { l, i } of byDensity) {
          if (toDrop <= 0) break
          if (deg[l.a] < 2 || deg[l.b] < 2) continue
          dropped.add(i)
          deg[l.a]--
          deg[l.b]--
          toDrop--
        }
        return picked.filter((_, i) => !dropped.has(i))
      },
      bridges: (left: NodeSpec[], right: NodeSpec[], t: number) => bridgePlan(left, right, t, 0.42, 16),
    },
    // Match the login sphere's ambient network and keep the real relation graph visible by default.
    linkMode: "all",
    counts: { base: graphData?.nodes.length ?? NODE_COUNT, left: 1, right: 1 },
    mergeSep: 1.35,
    autoBreathe: false,
    showBackdrop: !graphData,
    preserveNodeState: Boolean(graphData),
    selectionScope,
    formScale: centerXRef ? 1.18 : 1,
    noteFor: (index: number, cat: Category) =>
      `${pickTitle(cat, index)}：${MOCK_NOTES[(index * 5 + 3) % MOCK_NOTES.length]}`,
    // 画布铺满整页，球留在左栏中心：右栏给卡片，左栏两侧给漂动片段
    focusX: graphData ? 0.5 : 0.29,
      fragmentCount: graphData ? 0 : fragmentCount,
    centerXRef,
  }), [graphData, centerXRef, fragmentCount, selectionScope]);

  const handleSelect = useCallback((node: NodeSpec | null, deg: number) => {
    setSelected(node ? { node, deg } : null);
    onGraphNodeSelect?.(node, deg);
  }, [onGraphNodeSelect]);

  const graph = useGraph(
    canvasRef,
    opts,
    handleSelect,
    (node, x, y) => setHover(node ? { node, x, y } : null),
  );
  const emit = graph.emit;

  // 受控的分类高亮：外部切换按钮时把它交给渲染层的 activeCategory，
  // 由 drawNodes 决定哪一类保持醒目、其余压暗。
  useEffect(() => {
    graph.setCategory(activeCategory);
  }, [activeCategory, graph.setCategory]);

  useEffect(() => {
    if (!graphData) return;
    setHover(null);
  }, [graphData]);

  // 图谱画布就绪后把触发入口交出去：登录页开场要在这里拉起一轮呼吸。
  const readySentRef = useRef(false);
  const onReadyRef = useRef(onReady);
  onReadyRef.current = onReady;
  useEffect(() => {
    if (readySentRef.current) return;
    const timer = window.requestAnimationFrame(() => {
      readySentRef.current = true;
      onReadyRef.current?.({ triggerBreathe: graph.triggerBreathe });
    });
    return () => window.cancelAnimationFrame(timer);
  }, [graph.triggerBreathe]);

  // 常驻标签：节点数固定后挑一次，之后跟随屏幕坐标
  const labelNodes = useMemo(() => {
    const count = graphData?.nodes.length ?? NODE_COUNT;
    const cats = graphData?.categories ?? CATEGORIES;
    const nodes = opts.layouts.base(count, cats);
    if (graphData) {
      const degree = new Map<string, number>();
      for (const edge of graphData.links) {
        degree.set(edge.fromId, (degree.get(edge.fromId) ?? 0) + 1);
        degree.set(edge.toId, (degree.get(edge.toId) ?? 0) + 1);
      }
      const limit = nodes.length <= 28 ? nodes.length : 18;
      return [...nodes]
        .sort((a, b) => (degree.get(b.id) ?? 0) - (degree.get(a.id) ?? 0) || a.id.localeCompare(b.id))
        .slice(0, limit);
    }
    return LABEL_FRACTION.map(({ key, frac }) => {
      const list = nodes.filter((n) => n.cat.key === key);
      return list[Math.floor(list.length * frac) % list.length];
    }).filter((n): n is NodeSpec => Boolean(n));
  }, [opts, graphData]);

  const { nodesRef, screenRef } = graph;
  const arrivalApi = useMemo<BrandGraphArrivalApi>(() => ({
    getNodePosition: (id) => {
      const canvas = canvasRef.current;
      const index = nodesRef.current.findIndex(node => node.id === id);
      const position = screenRef.current[index];
      if (!canvas || index < 0 || !position) return null;
      const rect = canvas.getBoundingClientRect();
      if (rect.width < 1 || rect.height < 1 || !Number.isFinite(position.x) || !Number.isFinite(position.y)) return null;
      return { x: rect.left + position.x, y: rect.top + position.y,
        z: position.z, color: nodesRef.current[index].cat.color };
    },
    setArriving: graph.setArriving,
    land: graph.land,
  }), [nodesRef, screenRef, graph.setArriving, graph.land]);

  useLayoutEffect(() => {
    onGraphApiReady?.(arrivalApi);
    return () => onGraphApiReady?.(null);
  }, [arrivalApi, onGraphApiReady]);

  // 每 5 秒发射一束粒子，落地时才真正长出节点——节点是飞进来的，不是在球面上
  // 凭空冒出来的。依赖 emit（useCallback 稳定）而不是 graph——后者每次渲染都是
  // 新对象，依赖它会让选中节点时的重渲染重置定时器。
  const emitRef = useRef(emit);
  emitRef.current = emit;
  useEffect(() => {
    if (graphData) return;
    let cursor = 0;
    const timer = window.setInterval(() => {
      // 到上限就不再发射。之前 GROW_LIMIT 定义了却没被用上，会一直涨下去。
      if (nodesRef.current.length >= GROW_LIMIT) return
      const cat = CATEGORIES[cursor % CATEGORIES.length];
      cursor += 1;
      emitRef.current(cat.key);
    }, GROW_EVERY_MS);
    return () => window.clearInterval(timer);
  }, [graphData]);

  // 标签跟随节点位置：画布每帧都在转，标签需要跟着走。这里读 hook 暴露的屏幕
  // 坐标而不是自己投影，避免和渲染层算出两套位置。
  useEffect(() => {
    const id = window.setInterval(() => {
      const nodes = nodesRef.current;
      const screen = screenRef.current;
      if (!nodes.length || !screen.length) return;
      // 先按深度排序：靠前的标签优先占位，被挡掉的是离镜头远的那个。
      const candidates = labelNodes
        .flatMap((node) => {
          // 按 id 匹配：labelNodes 是独立生成的节点对象，和 hook 内部的不是同一
          // 批引用，indexOf 永远返回 -1。
          const idx = nodes.findIndex((n) => n.id === node.id);
          const s = screen[idx];
          // 转到背面的节点不标，避免标签压在看不见的节点上
          if (idx < 0 || nodes[idx].arriving || !s || (s.z < 0 && !node.isRoot)) return [];
          return [{ node, x: s.x, y: s.y, z: s.z }];
        })
        .sort((a, b) => b.z - a.z);

      // 球体在转，两个标签迟早会转到同一处。宁可少标一个，也不要叠在一起。
      // 标签从节点向右展开，所以占位范围是 [x, x + 宽度]，不是以 x 为中心；
      // 按中心距判断会让两个右对齐的药丸边缘叠在一起。
      const placed: typeof candidates = [];
      for (const c of candidates) {
        const cw = c.node.title.length * LABEL_CHAR_W + LABEL_PAD_X;
        const hit = placed.some((p) => {
          const pw = p.node.title.length * LABEL_CHAR_W + LABEL_PAD_X;
          const overlapX = c.x < p.x + pw + LABEL_GAP && p.x < c.x + cw + LABEL_GAP;
          const overlapY = Math.abs(p.y - c.y) < LABEL_H;
          return overlapX && overlapY;
        });
        if (!hit) placed.push(c);
      }
      setLabels(placed.map(({ node, x, y }) => ({ node, x, y })));
    }, 120);
    return () => window.clearInterval(id);
  }, [nodesRef, screenRef, labelNodes]);

  return (
    <>
      {!graphData ? <div className="brand-graph-halo" aria-hidden="true" /> : null}
      {!graphData ? <div className="brand-graph-point-cloud" aria-hidden="true">
        {Array.from({ length: 120 }, (_, index) => {
          const angle = index * 2.399963;
          const radius = 34 + ((index * 17) % 100) / 100 * 26;
          return <i key={index} style={{
            left: `${50 + Math.cos(angle) * radius}%`,
            top: `${50 + Math.sin(angle) * radius}%`,
            width: `${1 + index % 3}px`,
            height: `${1 + index % 3}px`,
            background: ["#6bb9ff", "#9d8cf4", "#61ddd1", "#cbdcff"][index % 4],
            animationDelay: `-${index % 19}s`,
            animationDuration: `${12 + index % 9}s`,
          }} />;
        })}
      </div> : null}
      <GraphCanvas canvasRef={canvasRef} className={`brand-graph-canvas ${className}`} />
      <div className="brand-graph-labels" aria-hidden="true">
        {labels.filter(({ x, y }) => Number.isFinite(x) && Number.isFinite(y)).map(({ node, x, y }) => (
          <span
            key={node.id}
            className={`brand-graph-label${node.identityStatus === "candidate" ? " is-candidate" : ""}`}
            style={{ left: x, top: y, ["--dot" as string]: node.cat.color }}
          >
            <i />
            {node.title}
          </span>
        ))}
      </div>
      {hover && !selected && Number.isFinite(hover.x) && Number.isFinite(hover.y) ? (
        <div className="brand-graph-tooltip" style={{ left: hover.x, top: hover.y - 14 }} role="tooltip">
          <div className="t-title">{hover.node.title}</div>
          {hover.node.summary ? <div className="t-sum">{hover.node.summary}</div> : null}
        </div>
      ) : null}
    </>
  );
}
