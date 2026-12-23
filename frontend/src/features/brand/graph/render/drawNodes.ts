/**
 * render/drawNodes.ts —— 只负责「节点」
 *
 * 节点有四种外观：普通 / 根节点 / 选中 / 邻居。
 * 全部收在这个文件里，draw.ts 只管按顺序调用。
 */
import type { NodeSpec, ScreenNode, Interaction } from '../core/types'
import { rgba, tint } from './color'
import { drawnRadius } from './projection'

const TAU = Math.PI * 2
const BASE_TINT = 0.62

export interface DrawNodesInput {
  ctx: CanvasRenderingContext2D
  w: number
  h: number
  nodes: NodeSpec[]
  screen: ScreenNode[]
  visible: boolean[]
  inter: Interaction
  selection: Set<number> | null
  time: number
}

export function drawNodes(inp: DrawNodesInput): void {
  const { ctx, w, h, nodes, screen, visible, inter, selection, time } = inp
  const { hovered, selected, activeCategory, focus, selFade } = inter

  // 远 → 近排序，保证前面的盖住后面的
  const order = nodes.map((_, i) => i).sort((m, n) => screen[m].z - screen[n].z)

  for (const idx of order) {
    const n = nodes[idx]
    const s = screen[idx]
    if (!s || n.arriving) continue
    if (s.x < -30 || s.x > w + 30 || s.y < -30 || s.y > h + 30) continue

    const depth = (s.z + 1) / 2
    const isMine = !activeCategory || n.cat.key === activeCategory
    const boost = isMine ? focus : 0
    const heat = n.heat ?? 0
    const isSel = selection !== null && idx === selected
    const inSel = selection !== null && selection.has(idx)

    const r = drawnRadius(n, s.z) * (1 + boost * 0.42) * (1 + heat * 0.9)
    let a = (0.42 + depth * 0.58) * (0.88 + 0.12 * Math.sin(time * 1.7 + (n.phase ?? 0)))

    if (hovered >= 0 && idx !== hovered && !selection) a *= 0.34
    if (activeCategory) a *= isMine ? (1 + focus * 0.18) : (1 - focus * 0.84)
    if (selection) {
      if (isSel) a *= 1 + selFade * 0.5
      else if (inSel) a *= 1 + selFade * 0.35
    }
    if (heat > 0) a = Math.max(a, (0.72 + depth * 0.28) * heat)

    let colorAmt = BASE_TINT
    if (activeCategory) colorAmt = isMine ? BASE_TINT + focus * 0.38 : BASE_TINT * (1 - focus * 0.82)
    if (heat > 0) colorAmt = Math.max(colorAmt, BASE_TINT + heat * 0.38)
    if (inSel) colorAmt = Math.max(colorAmt, BASE_TINT + selFade * 0.38)

    // 根节点走独立分支
    if (n.isRoot) {
      drawRoot(ctx, n, s, r, time)
      continue
    }
    // 选中的节点
    if (isSel && selFade > 0.02) {
      drawSelected(ctx, n, s, r, selFade)
      if (n.identityStatus === 'candidate') drawCandidateRing(ctx, n, s, r, a)
      continue
    }
    // 邻居
    if (inSel && selFade > 0.02) {
      drawNeighbor(ctx, n, s, r, selFade)
    }

    // 前景光晕
    if (depth > 0.55 || heat > 0) {
      ctx.fillStyle = rgba(n.cat.color, a * (0.10 + heat * 0.20))
      ctx.beginPath()
      ctx.arc(s.x, s.y, r * 2.8, 0, TAU)
      ctx.fill()
    }

    // 本体
    ctx.globalAlpha = Math.min(1, a)
    ctx.fillStyle = tint(n.cat.color, colorAmt)
    ctx.beginPath()
    ctx.arc(s.x, s.y, r, 0, TAU)
    ctx.fill()
    ctx.globalAlpha = 1

    // 高光
    if (depth > 0.8) {
      ctx.fillStyle = 'rgba(255,255,255,' + a * 0.5 + ')'
      ctx.beginPath()
      ctx.arc(s.x - r * 0.25, s.y - r * 0.25, r * 0.42, 0, TAU)
      ctx.fill()
    }

    if (n.identityStatus === 'candidate') drawCandidateRing(ctx, n, s, r, a)
  }
}

/** Candidate identity keeps the shared node renderer and adds a restrained dashed halo. */
function drawCandidateRing(
  ctx: CanvasRenderingContext2D,
  n: NodeSpec,
  s: ScreenNode,
  r: number,
  alpha: number
): void {
  ctx.save()
  ctx.globalAlpha = Math.min(1, alpha)
  ctx.strokeStyle = n.cat.color
  ctx.lineWidth = 1
  ctx.setLineDash([2, 2])
  ctx.beginPath()
  ctx.arc(s.x, s.y, r + 2.5, 0, TAU)
  ctx.stroke()
  ctx.setLineDash([])
  ctx.restore()
}

/** 根节点：带脉动光晕的大点，永远压在最前 */
function drawRoot(
  ctx: CanvasRenderingContext2D,
  n: NodeSpec,
  s: ScreenNode,
  r: number,
  time: number
): void {
  const pulse = 0.85 + 0.15 * Math.sin(time * 2.2)
  const rr = r * 5.5 * pulse
  const rg = ctx.createRadialGradient(s.x, s.y, 0, s.x, s.y, rr)
  rg.addColorStop(0, rgba(n.cat.color, 0.42))
  rg.addColorStop(0.45, rgba(n.cat.color, 0.16))
  rg.addColorStop(1, rgba(n.cat.color, 0))
  ctx.fillStyle = rg
  ctx.beginPath()
  ctx.arc(s.x, s.y, rr, 0, TAU)
  ctx.fill()

  ctx.fillStyle = rgba(n.cat.color, 0.9)
  ctx.beginPath()
  ctx.arc(s.x, s.y, r * 1.7, 0, TAU)
  ctx.fill()

  ctx.strokeStyle = 'rgba(255,255,255,.85)'
  ctx.lineWidth = 2
  ctx.beginPath()
  ctx.arc(s.x, s.y, r * 1.7, 0, TAU)
  ctx.stroke()
}

/** 选中的节点：白环 + 类别色细环 */
function drawSelected(
  ctx: CanvasRenderingContext2D,
  n: NodeSpec,
  s: ScreenNode,
  r: number,
  fade: number
): void {
  const sr = r * (1 + fade * 0.5)
  ctx.fillStyle = rgba(n.cat.color, 0.16 * fade)
  ctx.beginPath()
  ctx.arc(s.x, s.y, sr * 2.0, 0, TAU)
  ctx.fill()

  ctx.fillStyle = rgba(n.cat.color, 0.95)
  ctx.beginPath()
  ctx.arc(s.x, s.y, sr, 0, TAU)
  ctx.fill()

  ctx.strokeStyle = 'rgba(255,255,255,' + 0.96 * fade + ')'
  ctx.lineWidth = 2.2
  ctx.beginPath()
  ctx.arc(s.x, s.y, sr + 2.2, 0, TAU)
  ctx.stroke()

  ctx.strokeStyle = rgba(n.cat.color, 0.55 * fade)
  ctx.lineWidth = 1.2
  ctx.beginPath()
  ctx.arc(s.x, s.y, sr + 4.2, 0, TAU)
  ctx.stroke()
}

/** 邻居节点：淡光晕 + 类别色描边 */
function drawNeighbor(
  ctx: CanvasRenderingContext2D,
  n: NodeSpec,
  s: ScreenNode,
  r: number,
  fade: number
): void {
  ctx.fillStyle = rgba(n.cat.color, 0.14 * fade)
  ctx.beginPath()
  ctx.arc(s.x, s.y, r * 1.7, 0, TAU)
  ctx.fill()

  ctx.strokeStyle = rgba(n.cat.color, 0.9 * fade)
  ctx.lineWidth = 1.5
  ctx.beginPath()
  ctx.arc(s.x, s.y, r + 1.4, 0, TAU)
  ctx.stroke()
}
