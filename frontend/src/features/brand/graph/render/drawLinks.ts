/**
 * render/drawLinks.ts —— 只负责「边」
 *
 * 输入：连线数据 + 投影结果 + 交互状态
 * 输出：像素
 * 不认识节点绘制、不认识 React。
 */
import type { NodeSpec, LinkSpec, ScreenNode, Interaction } from '../core/types'
import { rgba } from './color'

export interface DrawLinksInput {
  ctx: CanvasRenderingContext2D
  nodes: NodeSpec[]
  links: LinkSpec[]
  screen: ScreenNode[]
  visible: boolean[]
  inter: Interaction
  /** 选中集合；null 表示没有选中 */
  selection: Set<number> | null
  /** 连线可见度：0 = 节点各自独立，不画连线 */
  linkAmount: number
}

/** 普通边 */
export function drawLinks(inp: DrawLinksInput): void {
  const { ctx, nodes, links, screen, visible, inter, selection, linkAmount } = inp
  const { hovered, selected, activeCategory, focus, selFade } = inter

  // 收紧和扩散期间节点各自独立，不画连线
  if (linkAmount <= 0.01) return

  ctx.lineWidth = 0.6
  for (const ed of links) {
    if (!visible[ed.a] && !visible[ed.b]) continue
    const a = screen[ed.a]
    const b = screen[ed.b]
    if (!a || !b) continue

    const depth = (a.z + b.z) * 0.5
    const fade = Math.max(0, (depth + 1) * 0.5)
    // 2308 条线压在 1286 个节点上，按原来的不透明度会糊成一张网。整体压淡，
    // 并让背面的线按平方衰减，只留前半球的结构。
    let alpha = (ed.kind === 'same' ? 0.26 : 0.06) * (0.06 + fade * fade * 0.94)

    if (hovered >= 0 && ed.a !== hovered && ed.b !== hovered) alpha *= 0.32

    if (activeCategory) {
      const inCat = nodes[ed.a].cat.key === activeCategory || nodes[ed.b].cat.key === activeCategory
      alpha *= inCat ? (1 + focus * 0.55) : (1 - focus * 0.86)
    }

    const edgeInSel = selection !== null && selection.has(ed.a) && selection.has(ed.b)
    if (selection) alpha *= edgeInSel ? (1 + selFade * 1.2) : (1 - selFade * 0.94)
    alpha *= linkAmount
    if (alpha < 0.012) continue

    if (ed.kind === 'same') {
      ctx.strokeStyle = rgba(nodes[ed.a].cat.color, Math.min(1, alpha * 0.85))
    } else {
      ctx.strokeStyle = 'rgba(120,116,132,' + alpha + ')'
    }

    if (edgeInSel && selFade > 0.01 && selected >= 0) {
      ctx.strokeStyle = rgba(nodes[selected].cat.color, Math.min(1, 0.6 + selFade * 0.4))
      ctx.lineWidth = 0.72 + selFade * 2.0
    } else {
      ctx.lineWidth = 0.6
    }

    ctx.beginPath()
    ctx.moveTo(a.x, a.y)
    ctx.lineTo(b.x, b.y)
    ctx.stroke()
  }
  ctx.lineWidth = 0.6
}

export interface DrawBridgesInput {
  ctx: CanvasRenderingContext2D
  nodes: NodeSpec[]
  bridges: LinkSpec[]
  screen: ScreenNode[]
  mergeT: number
  /** 桥接边开始出现的阈值 */
  onset?: number
}

/** 两团东西之间的桥接边 */
export function drawBridges(inp: DrawBridgesInput): void {
  const { ctx, nodes, bridges, screen, mergeT, onset = 0.42 } = inp
  if (mergeT <= onset || !bridges.length) return

  const strength = Math.min(1, (mergeT - onset) / 0.35)
  for (const be of bridges) {
    const a = screen[be.a]
    const b = screen[be.b]
    if (!a || !b) continue
    const grad = ctx.createLinearGradient(a.x, a.y, b.x, b.y)
    grad.addColorStop(0, rgba(nodes[be.a].cat.color, 0.55 * strength))
    grad.addColorStop(1, rgba(nodes[be.b].cat.color, 0.55 * strength))
    ctx.strokeStyle = grad
    ctx.lineWidth = 0.6 + strength * 1.1
    ctx.beginPath()
    ctx.moveTo(a.x, a.y)
    ctx.lineTo(b.x, b.y)
    ctx.stroke()
  }
}
