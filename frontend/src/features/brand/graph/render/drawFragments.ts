/**
 * render/drawFragments.ts —— 漂在画面上的小片段
 *
 * 和图谱无关的一层：几个小东西在整个画布上无规则地游走，形状随机——一小段图、
 * 一条线段、一个点、一个小球。它们只做氛围，不参与任何交互。
 *
 * 位置在生成时就定好：拒绝采样，直到这个片段整个漂移范围都落在画布内、且在球体
 * 之外。之后每一帧只是时间的纯函数，不存状态，丢帧也不会漂移。
 */
import { rgba } from './color'

const TAU = Math.PI * 2
/** 离画布边缘至少这么远 */
const EDGE = 16
/** 漂移幅度的上限倍数（慢层 + 快层） */
const DRIFT_MAX = 1.25

export type FragmentKind = 'graph' | 'segment' | 'dot' | 'orb'

export interface Fragment {
  kind: FragmentKind
  color: string
  /** 位置基准（画布宽高的比例） */
  bx: number
  by: number
  /** 漂移幅度（像素） */
  ax: number
  ay: number
  /** 漂移频率（弧度/秒）与相位 */
  fx: number
  fy: number
  px: number
  py: number
  /** 慢速自转 */
  spin: number
  phase: number
  size: number
  /** 小图用的 3~5 个顶点（相对坐标） */
  verts: [number, number][]
  /** 小图内部连线（顶点索引对） */
  edges: [number, number][]
}

export interface FragmentGeometry {
  w: number
  h: number
  cx: number
  cy: number
  /** 球心到球面外沿的半径，含呼吸扩散的余量 */
  exclusion: number
}

export interface DrawFragmentsInput {
  ctx: CanvasRenderingContext2D
  w: number
  h: number
  time: number
  fragments: Fragment[]
}

const KINDS: FragmentKind[] = ['graph', 'segment', 'dot', 'orb']

/** 稳定的伪随机，保证每次挂载形状一致 */
function seeded(seed: number) {
  let s = seed >>> 0
  return () => {
    s = (s * 1664525 + 1013904223) >>> 0
    return s / 4294967296
  }
}

export function makeFragments(
  colors: string[],
  count = 18,
  seed = 7,
  geom?: FragmentGeometry
): Fragment[] {
  const rnd = seeded(seed)
  const out: Fragment[] = []

  for (let i = 0; i < count; i++) {
    const kind = KINDS[i % KINDS.length]
    const verts: [number, number][] = []
    const edges: [number, number][] = []
    if (kind === 'graph') {
      const n = 3 + Math.floor(rnd() * 3)
      for (let k = 0; k < n; k++) {
        const a = (k / n) * TAU + rnd() * 0.6
        const r = 0.5 + rnd() * 0.5
        verts.push([Math.cos(a) * r, Math.sin(a) * r])
        if (k > 0) edges.push([k - 1, k])
      }
      edges.push([n - 1, 0])
    }

    const baseSize = 16 + rnd() * 20

    // 沿球外的可用区域取点，而不是在整张画布上取点再拒绝：球占掉中央，
    // 均匀撒点大部分都会落在球里。角度按序号均分并抖动，片段不会全堆到同一侧。
    let placed: { bx: number; by: number; ax: number; ay: number; size: number } | null = null
    for (let attempt = 0; attempt < 160 && !placed; attempt++) {
      // 漂移和形状一起收小：球占掉大半画布时，角落里只容得下小而慢的片段
      const shrink = 1 - (attempt / 160) * 0.9
      const ax = (30 + rnd() * 70) * shrink
      const ay = (24 + rnd() * 56) * shrink
      const size = baseSize * (0.45 + 0.55 * shrink)
      if (!geom) { placed = { bx: rnd(), by: rnd(), ax, ay, size }; break }

      const reach = size + EDGE
      const ang = ((i + rnd()) / count) * TAU
      const dirX = Math.cos(ang)
      const dirY = Math.sin(ang)
      // 从球心沿这个方向走到画布边缘有多远
      const tMax = Math.min(
        dirX > 1e-6 ? (geom.w - reach - geom.cx) / dirX : dirX < -1e-6 ? (reach - geom.cx) / dirX : Infinity,
        dirY > 1e-6 ? (geom.h - reach - geom.cy) / dirY : dirY < -1e-6 ? (reach - geom.cy) / dirY : Infinity
      )
      const tMin = geom.exclusion + reach
      if (!(tMax > tMin)) continue

      const t = tMin + rnd() * (tMax - tMin)
      const px = geom.cx + dirX * t
      const py = geom.cy + dirY * t

      // 漂移盒也要整个在画布内、且离球心足够远
      const x0 = px - ax * DRIFT_MAX - reach
      const x1 = px + ax * DRIFT_MAX + reach
      const y0 = py - ay * DRIFT_MAX - reach
      const y1 = py + ay * DRIFT_MAX + reach
      if (x0 < 0 || x1 > geom.w || y0 < 0 || y1 > geom.h) continue
      const nx = Math.max(x0, Math.min(x1, geom.cx))
      const ny = Math.max(y0, Math.min(y1, geom.cy))
      if (Math.hypot(nx - geom.cx, ny - geom.cy) < geom.exclusion) continue

      placed = { bx: px / geom.w, by: py / geom.h, ax, ay, size }
    }
    // 试完都放不下就不画这个片段：宁可少一个，也不要压在球上
    if (!placed) continue

    out.push({
      kind,
      color: colors[i % colors.length],
      ...placed,
      fx: 0.05 + rnd() * 0.09,
      fy: 0.04 + rnd() * 0.08,
      px: rnd() * TAU,
      py: rnd() * TAU,
      spin: (rnd() - 0.5) * 0.25,
      phase: rnd() * TAU,
      verts,
      edges,
    })
  }
  return out
}

export function drawFragments(inp: DrawFragmentsInput): void {
  const { ctx, w, h, time, fragments } = inp

  for (const f of fragments) {
    // 两层正弦叠加：慢的一层定大方向，快的一层加一点游移
    const x = f.bx * w + Math.sin(time * f.fx + f.px) * f.ax + Math.sin(time * f.fx * 2.7 + f.py) * f.ax * 0.25
    const y = f.by * h + Math.cos(time * f.fy + f.py) * f.ay + Math.sin(time * f.fy * 2.3 + f.px) * f.ay * 0.25
    // 呼吸式明暗，不规律
    const pulse = 0.55 + 0.45 * Math.sin(time * 0.6 + f.phase)
    const rot = time * f.spin + f.phase
    const a = 0.5 * pulse

    ctx.lineCap = 'round'

    if (f.kind === 'dot') {
      ctx.fillStyle = rgba(f.color, a * 0.9)
      ctx.beginPath()
      ctx.arc(x, y, 1.6 + pulse * 1.2, 0, TAU)
      ctx.fill()
      continue
    }

    if (f.kind === 'orb') {
      const r = f.size * (0.42 + pulse * 0.12)
      const g = ctx.createRadialGradient(x, y, 0, x, y, r)
      g.addColorStop(0, rgba(f.color, a * 0.55))
      g.addColorStop(0.6, rgba(f.color, a * 0.16))
      g.addColorStop(1, rgba(f.color, 0))
      ctx.fillStyle = g
      ctx.beginPath()
      ctx.arc(x, y, r, 0, TAU)
      ctx.fill()
      ctx.strokeStyle = rgba(f.color, a * 0.7)
      ctx.lineWidth = 0.8
      ctx.beginPath()
      ctx.arc(x, y, r * 0.55, 0, TAU)
      ctx.stroke()
      continue
    }

    if (f.kind === 'segment') {
      const dx = Math.cos(rot) * f.size
      const dy = Math.sin(rot) * f.size
      ctx.strokeStyle = rgba(f.color, a * 0.8)
      ctx.lineWidth = 1
      ctx.beginPath()
      ctx.moveTo(x - dx, y - dy)
      ctx.lineTo(x + dx, y + dy)
      ctx.stroke()
      ctx.fillStyle = rgba(f.color, a)
      ctx.beginPath()
      ctx.arc(x - dx, y - dy, 1.8, 0, TAU)
      ctx.arc(x + dx, y + dy, 1.8, 0, TAU)
      ctx.fill()
      continue
    }

    // 小图：几根连线加几个端点
    const cos = Math.cos(rot)
    const sin = Math.sin(rot)
    const at = (v: [number, number]) => [
      x + (v[0] * cos - v[1] * sin) * f.size,
      y + (v[0] * sin + v[1] * cos) * f.size,
    ]
    ctx.strokeStyle = rgba(f.color, a * 0.7)
    ctx.lineWidth = 0.8
    ctx.beginPath()
    for (const [i, j] of f.edges) {
      const p = at(f.verts[i])
      const q = at(f.verts[j])
      ctx.moveTo(p[0], p[1])
      ctx.lineTo(q[0], q[1])
    }
    ctx.stroke()
    ctx.fillStyle = rgba(f.color, a)
    ctx.beginPath()
    for (const v of f.verts) {
      const p = at(v)
      ctx.moveTo(p[0] + 1.7, p[1])
      ctx.arc(p[0], p[1], 1.7, 0, TAU)
    }
    ctx.fill()
  }
}
