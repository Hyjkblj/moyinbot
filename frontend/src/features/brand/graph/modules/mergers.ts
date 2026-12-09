/**
 * modules/mergers.ts — 可替换的融合实现
 *
 * 融合拆成三个正交的能力，每个都可以单独替换：
 *   separation()  决定「两团东西此刻相距多远」
 *   bridgePlan()  决定「此刻该有哪些桥接边」
 *   mergeNodes()  决定「合并后的节点数组长什么样」
 */
import type { MergerFn, NodeSpec, LinkSpec } from '../core/types'

/** 距离曲线：t=0 最远，t=1 重合。ease 可选 */
export function separation(t: number, max: number, easing: 'linear' | 'inOut' = 'linear'): number {
  const e = easing === 'inOut' ? t * t * (3 - 2 * t) : t
  return (1 - e) * max
}

/** 桥接边计划：t 低于 onset 时没有桥，之后逐步出现 */
export function bridgePlan(
  left: NodeSpec[],
  right: NodeSpec[],
  t: number,
  onset = 0.42,
  maxBridges = 16
): LinkSpec[] {
  if (t < onset) return []
  const strength = Math.min(1, (t - onset) / (1 - onset))
  const count = Math.round(maxBridges * strength)
  const out: LinkSpec[] = []
  const start = left.length
  for (let i = 0; i < count && i < left.length; i++) {
    const li = Math.floor((i / count) * left.length)
    const ri = start + ((i * 5 + 3) % right.length)
    out.push({ a: li, b: ri, kind: 'bridge' })
  }
  return out
}

/** 标准融合：左右节点原样保留，仅由渲染层根据 side 做位移 */
export const defaultMerger: MergerFn = (left, right) => ({
  nodes: [...left, ...right],
  bridges: []
})

/** 收缩融合：合并时把左节点向右侧收敛，反之亦然，最终同点 */
export const collapsingMerger: MergerFn = (left, right, t) => {
  const merged: NodeSpec[] = []
  const n = Math.min(left.length, right.length)
  for (let i = 0; i < Math.max(left.length, right.length); i++) {
    const l = left[i % left.length]
    const r = right[i % right.length]
    const w = i < n ? t : 0
    merged.push({
      ...l,
      base: [
        l.base[0] * (1 - w * 0.5) + r.base[0] * w * 0.5,
        l.base[1] * (1 - w * 0.5) + r.base[1] * w * 0.5,
        l.base[2] * (1 - w * 0.5) + r.base[2] * w * 0.5
      ] as [number, number, number],
      side: 0
    })
  }
  return { nodes: merged, bridges: [] }
}

/** 融合器注册表 —— 名字到实现 */
export const MERGERS = {
  default: defaultMerger,
  collapsing: collapsingMerger
} as const

export type MergerName = keyof typeof MERGERS
