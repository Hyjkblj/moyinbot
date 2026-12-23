/**
 * render/drawCloud.ts —— 点云层
 *
 * 每个节点带一圈细尘。球体收紧时节点会缩到一点，但尘点不跟着缩，于是全部堆在
 * 球心，成了一团星云；扩散时尘点散开，节点重新凝出来。
 *
 * 按类别颜色和亮度分桶，每桶一条路径一次填充，避免 400+ 节点逐点 fill。
 */
import type { NodeSpec, ScreenNode } from '../core/types'
import { rgba } from './color'

const TAU = Math.PI * 2
/** 每个节点带几粒尘 */
const DUST_PER_NODE = 7

export interface DrawCloudInput {
  ctx: CanvasRenderingContext2D
  nodes: NodeSpec[]
  screen: ScreenNode[]
  /** 0 = 看不见尘，1 = 节点完全散成点云 */
  cloud: number
  time: number
}

/** 稳定的伪随机：同一个节点的尘点每帧位置一致，不会闪 */
function hash(n: number): number {
  const s = Math.sin(n * 127.1 + 311.7) * 43758.5453
  return s - Math.floor(s)
}

export function drawCloud(inp: DrawCloudInput): void {
  const { ctx, nodes, screen, cloud, time } = inp
  if (cloud <= 0.01) return

  // 按类别颜色分桶，每桶再分亮/暗两档（暗的更小更淡）
  const buckets = new Map<string, { x: number; y: number; r: number }[]>()

  for (let i = 0; i < nodes.length; i++) {
    const s = screen[i]
    const n = nodes[i]
    if (!s || n.arriving) continue
    // 背面的尘点淡一些，前面的实一些
    const depth = (s.z + 1) / 2
    const spread = (n.r * 2.2 + 8) * (0.4 + cloud * 1.4)

    for (let k = 0; k < DUST_PER_NODE; k++) {
      const seed = i * 31 + k * 17
      const ang = hash(seed) * TAU
      const dist = Math.sqrt(hash(seed + 1)) * spread
      // 轻微漂移，让尘有生命
      const drift = Math.sin(time * 0.9 + hash(seed + 2) * TAU) * 2.5 * cloud
      const x = s.x + Math.cos(ang) * dist + drift
      const y = s.y + Math.sin(ang) * dist + drift
      const bright = hash(seed + 3) > 0.45
      const key = n.cat.color + (bright ? '|b' : '|d')
      const bucket = buckets.get(key)
      const pt = { x, y, r: (bright ? 0.95 : 0.6) * (0.7 + depth * 0.5) }
      if (bucket) bucket.push(pt)
      else buckets.set(key, [pt])
    }
  }

  for (const [key, pts] of buckets) {
    const [color, tier] = key.split('|')
    const alpha = (tier === 'b' ? 0.62 : 0.3) * cloud
    ctx.fillStyle = rgba(color, alpha)
    ctx.beginPath()
    for (const p of pts) {
      ctx.moveTo(p.x + p.r, p.y)
      ctx.arc(p.x, p.y, p.r, 0, TAU)
    }
    ctx.fill()
  }
}
