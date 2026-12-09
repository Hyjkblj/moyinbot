/**
 * modules/layouts.ts — 可替换的布局实现
 * 每个导出都是一个 LayoutFn，签名一致，可以自由替换。
 */
import type { LayoutFn, NodeSpec, Category, Vec3 } from '../core/types'

const GOLDEN = Math.PI * (3 - Math.sqrt(5))

function seeded(seed: number) {
  let s = seed >>> 0
  return () => {
    s = (s * 1664525 + 1013904223) >>> 0
    return s / 4294967296
  }
}

function norm(v: Vec3): Vec3 {
  const m = Math.hypot(v[0], v[1], v[2]) || 1
  return [v[0] / m, v[1] / m, v[2] / m]
}

/** 黄金角球面撒点 —— 最经典的均匀分布 */
export const sphereLayout: LayoutFn = (count, cats, opts = {}) => {
  const rnd = seeded(opts.seed ?? 20261206)
  const out: NodeSpec[] = []
  const sizeScale = opts.sizeScale ?? 1

  for (let k = 0; k < count; k++) {
    const y = 1 - (k / Math.max(1, count - 1)) * 2
    const r = Math.sqrt(Math.max(0, 1 - y * y))
    const th = GOLDEN * k
    const cat = cats[k % cats.length]
    out.push({
      id: `${cat.key}-${k}`,
      cat,
      base: norm([Math.cos(th) * r, y, Math.sin(th) * r]),
      shell: 0.86 + rnd() * 0.14,
      r: (1.25 + rnd() * 1.95) * sizeScale,
      side: 0 as const,
      title: cat.zh + ' #' + k,
      backlinks: 2 + ((k * 7) % 18),
      phase: rnd() * Math.PI * 2
    })
  }
  return out
}

/** 单点 —— 最小单位 */
export const pointLayout: LayoutFn = (count, cats) => [{
  id: 'root',
  cat: cats[0],
  base: [0, 0, 0] as Vec3,
  shell: 1,
  r: 34,
  side: 0 as const,
  title: cats[0].zh + ' · 起点',
  backlinks: 0,
  isRoot: true
}]

/** 直线 —— 沿一个方向排开 */
export const lineLayout: LayoutFn = (count, cats) => {
  const out: NodeSpec[] = []
  for (let i = 0; i < count; i++) {
    const u = count > 1 ? (i / (count - 1)) * 2 - 1 : 0
    const cat = cats[i % cats.length]
    out.push({
      id: `line-${i}`,
      cat,
      base: [u * 0.1, u, 0] as Vec3,
      shell: 1,
      r: 3.2,
      side: 0 as const,
      title: cat.zh + ' #' + i,
      backlinks: 1 + (i % 5)
    })
  }
  return out
}

/** 圆环 */
export const ringLayout: LayoutFn = (count, cats, opts = {}) => {
  const tilt = opts.cluster ?? 0
  const out: NodeSpec[] = []
  for (let i = 0; i < count; i++) {
    const th = (i / count) * Math.PI * 2
    const c = Math.cos(th), s = Math.sin(th)
    const cat = cats[i % cats.length]
    out.push({
      id: `ring-${i}`,
      cat,
      base: [c, s * Math.cos(tilt), s * Math.sin(tilt)] as Vec3,
      shell: 1,
      r: 2.6,
      side: 0 as const,
      title: cat.zh + ' #' + i,
      backlinks: 1 + (i % 7)
    })
  }
  return out
}

/** 聚团球面 —— 往每个类别中心拉 */
export const clusteredLayout = (
  clusters: Record<string, Vec3>
): LayoutFn => (count, cats, opts = {}) => {
  const rnd = seeded(opts.seed ?? 20261206)
  const pull = opts.cluster ?? 0.5
  const out: NodeSpec[] = []
  for (let k = 0; k < count; k++) {
    const y = 1 - (k / Math.max(1, count - 1)) * 2
    const r = Math.sqrt(Math.max(0, 1 - y * y))
    const th = GOLDEN * k
    const ux = Math.cos(th) * r
    const uz = Math.sin(th) * r
    const cat = cats[k % cats.length]
    const c = clusters[cat.key] ?? [0, 0, 1]
    const v = norm([
      ux * (1 - pull) + c[0] * pull + (rnd() - 0.5) * 0.3,
      y  * (1 - pull) + c[1] * pull + (rnd() - 0.5) * 0.3,
      uz * (1 - pull) + c[2] * pull + (rnd() - 0.5) * 0.3
    ])
    out.push({
      id: `${cat.key}-${k}`,
      cat,
      base: v,
      shell: 0.86 + rnd() * 0.14,
      r: (1.25 + rnd() * 1.95) * (opts.sizeScale ?? 1),
      side: 0 as const,
      title: cat.zh + ' #' + k,
      backlinks: 2 + ((k * 7) % 18),
      phase: rnd() * Math.PI * 2
    })
  }
  return out
}
