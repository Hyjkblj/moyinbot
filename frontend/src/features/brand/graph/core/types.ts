/**
 * core/types.ts — 整个知识图谱的类型契约
 *
 * 设计原则：任何模块都可以被替换。
 *  • NodeSpec 描述一个节点「长什么样」，不关心怎么画
 *  • LinkSpec 描述一条连线，不关心怎么连
 *  • LayoutFn 决定节点落在哪里
 *  • LinkerFn 决定哪些节点相连
 *  • Merger 决定两团东西怎么合成一团
 */

export type Vec3 = [number, number, number]

export interface Category {
  key: string
  zh: string
  en: string
  color: string
  count: number
}

/** 一个节点携带的全部信息 */
export interface NodeSpec {
  id: string
  cat: Category
  /** 单位球面上的基础方向 */
  base: Vec3
  /** 壳层厚度（1 = 贴球面，更小 = 靠内） */
  shell: number
  /** 绘制半径 */
  r: number
  /** 所属侧：-1 左，+1 右，0 表示未分组 */
  side: -1 | 0 | 1
  /** 笔记内容 */
  title: string
  summary?: string
  tags?: string[]
  backlinks: number
  /** 瞬态：高亮、新建等 */
  heat?: number
  fresh?: number
  /** A real entity is revealed when its incoming particle lands. */
  arriving?: boolean
  phase?: number
  isRoot?: boolean
  /** Entity identity quality is supplied by the host. Candidate nodes keep the shared sphere style with a dashed ring. */
  identityStatus?: 'confirmed' | 'candidate'
}

export interface LinkSpec {
  a: number
  b: number
  kind: 'same' | 'cross' | 'bridge'
  w?: number
  /** Candidate relations use a dashed stroke in the shared renderer. */
  status?: 'candidate' | 'confirmed'
}

/** 投影后的屏幕坐标 */
export interface ScreenNode {
  x: number
  y: number
  z: number
}

/**
 * 布局函数：给一组节点，算出它们的三维位置。
 * 换掉它就能换一种「排布方式」——球面、线、环、任意形状。
 */
export type LayoutFn = (count: number, cats: Category[], opts: LayoutOptions) => NodeSpec[]

export interface LayoutOptions {
  seed?: number
  /** 阶段缩放：早期阶段节点更大 */
  sizeScale?: number
  /** 聚团强度 0-1 */
  cluster?: number
}

/**
 * 连接函数：给一组节点，算出它们之间该有哪些连线。
 * 换掉它就能换一种「关系定义」——近邻、链式、全连接、任意规则。
 */
export type LinkerFn = (nodes: NodeSpec[], opts?: { maxLinks?: number }) => LinkSpec[]

/**
 * 融合函数：两团节点 + 一个进度 t，返回合并后的节点与新增的桥接边。
 * 换掉它就能换一种「融合方式」——碰撞、吸附、渐变…
 */
export type MergerFn = (
  left: NodeSpec[],
  right: NodeSpec[],
  t: number
) => { nodes: NodeSpec[]; bridges: LinkSpec[] }

/** 渲染器的输入 */
export interface RenderFrame {
  nodes: NodeSpec[]
  links: LinkSpec[]
  bridges: LinkSpec[]
  screen: ScreenNode[]
  /** 节点可见性（背面剔除） */
  visible: boolean[]
}

/** 摄像机 */
export interface Camera {
  rotX: number
  rotY: number
  /** 视差偏移 */
  parX: number
  parY: number
  scale: number
  cx: number
  cy: number
}

/** 交互状态 */
export interface Interaction {
  hovered: number
  selected: number
  activeCategory: string | null
  focus: number
  selFade: number
}
