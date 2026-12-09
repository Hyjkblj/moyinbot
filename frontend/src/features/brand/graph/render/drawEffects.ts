/**
 * render/drawEffects.ts —— 只负责「氛围与反馈」
 *
 * 球体体积晕、悬停高亮、空态提示。
 * 这些都不属于数据本身，是让画面「活」起来的部分。
 */
import type { NodeSpec, ScreenNode, Interaction } from '../core/types'
import { rgba } from './color'

const TAU = Math.PI * 2

export interface DrawBackdropInput {
  ctx: CanvasRenderingContext2D
  cx: number
  cy: number
  scale: number
  /** 融合模式下不画球晕（两团东西各有自己的体积） */
  mergeMode: boolean
}

/** 球体背后的深色体积晕 */
export function drawBackdrop(inp: DrawBackdropInput): void {
  const { ctx, cx, cy, scale, mergeMode } = inp
  if (mergeMode) return
  const haloR = scale * 1.18
  const vg = ctx.createRadialGradient(cx, cy, haloR * 0.52, cx, cy, haloR)
  vg.addColorStop(0, 'rgba(28,26,38,0.10)')
  vg.addColorStop(0.55, 'rgba(28,26,38,0.055)')
  vg.addColorStop(1, 'rgba(28,26,38,0)')
  ctx.fillStyle = vg
  ctx.beginPath()
  ctx.arc(cx, cy, haloR, 0, TAU)
  ctx.fill()
}

export interface DrawHoverInput {
  ctx: CanvasRenderingContext2D
  nodes: NodeSpec[]
  screen: ScreenNode[]
  hovered: number
}

/** 悬停节点：光圈 + 白描边 */
export function drawHover(inp: DrawHoverInput): void {
  const { ctx, nodes, screen, hovered } = inp
  if (hovered < 0) return
  const s = screen[hovered]
  const n = nodes[hovered]
  if (!s || !n) return

  ctx.fillStyle = rgba(n.cat.color, 0.16)
  ctx.beginPath()
  ctx.arc(s.x, s.y, 22, 0, TAU)
  ctx.fill()

  ctx.fillStyle = n.cat.color
  ctx.beginPath()
  ctx.arc(s.x, s.y, 6.5, 0, TAU)
  ctx.fill()

  ctx.strokeStyle = 'rgba(255,255,255,.9)'
  ctx.lineWidth = 1.6
  ctx.beginPath()
  ctx.arc(s.x, s.y, 6.5, 0, TAU)
  ctx.stroke()
}

export interface DrawGridInput {
  ctx: CanvasRenderingContext2D
  w: number
  h: number
  step?: number
  color?: string
}

/** 极淡的参考网格 —— 空态时给画面一点结构感 */
export function drawGrid(inp: DrawGridInput): void {
  const { ctx, w, h, step = 64, color = 'rgba(93,52,208,0.035)' } = inp
  ctx.strokeStyle = color
  ctx.lineWidth = 1
  ctx.beginPath()
  for (let x = step; x < w; x += step) {
    ctx.moveTo(x, 0)
    ctx.lineTo(x, h)
  }
  for (let y = step; y < h; y += step) {
    ctx.moveTo(0, y)
    ctx.lineTo(w, y)
  }
  ctx.stroke()
}
