/**
 * render/draw.ts —— 只负责「按顺序调用」
 *
 * 本身不含任何绘制逻辑。想调整图层顺序，改这里的调用次序即可。
 * 想加新图层（粒子、证据标记），写一个新的 draw* 函数然后插进 drawFrame。
 */
import type { NodeSpec, LinkSpec, ScreenNode, Interaction } from '../core/types'
import { drawBackdrop, drawHover } from './drawEffects'
import { drawLinks, drawBridges } from './drawLinks'
import { drawNodes } from './drawNodes'
import { drawCloud } from './drawCloud'
import { drawFragments, type Fragment } from './drawFragments'

export interface DrawInput {
  ctx: CanvasRenderingContext2D
  w: number
  h: number
  cx: number
  cy: number
  scale: number
  showBackdrop?: boolean
  nodes: NodeSpec[]
  links: LinkSpec[]
  bridges: LinkSpec[]
  screen: ScreenNode[]
  visible: boolean[]
  inter: Interaction
  time: number
  mergeMode: boolean
  mergeT: number
  adjacency: number[][]
  /** 0 = 看不见尘，1 = 节点散成点云 */
  cloud: number
  /** 0 = 节点各自独立不连线，1 = 正常连线 */
  linkAmount: number
  /** 漂在画面上的小片段 */
  fragments: Fragment[]
}

export function drawFrame(inp: DrawInput): void {
  const { ctx, w, h, cx, cy, scale, nodes, links, bridges, screen, visible, inter, time, mergeMode, mergeT, adjacency, cloud, linkAmount, fragments } = inp

  // 清屏
  ctx.clearRect(0, 0, w, h)

  // 选中的节点集合（自己 + 一跳邻居）
  const selection: Set<number> | null =
    inter.selFade > 0.01 && inter.selected >= 0
      ? new Set([inter.selected, ...(adjacency[inter.selected] ?? [])])
      : null

  // 图层顺序：背景 → 漂动片段 → 边 → 桥 → 点云 → 节点 → 交互反馈
  if (inp.showBackdrop !== false) drawBackdrop({ ctx, cx, cy, scale, mergeMode })
  drawFragments({ ctx, w, h, time, fragments })
  drawLinks({ ctx, nodes, links, screen, visible, inter, selection, linkAmount })
  if (mergeMode) {
    drawBridges({ ctx, nodes, bridges, screen, mergeT })
  }
  // 点云压在节点下面：收紧时节点缩成一点，尘点留在原地堆成星云
  drawCloud({ ctx, nodes, screen, cloud, time })
  drawNodes({ ctx, w, h, nodes, screen, visible, inter, selection, time })
  drawHover({ ctx, nodes, screen, hovered: inter.hovered })
}
