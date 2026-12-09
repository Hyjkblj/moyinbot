/**
 * modules/linkers.ts — 可替换的连接实现
 * 每个导出都是一个 LinkerFn，签名一致。
 */
import type { LinkerFn, LinkSpec, NodeSpec } from '../core/types'

/** 链式：只把相邻节点串起来 */
export const chainLinker: LinkerFn = (nodes) => {
  const links: LinkSpec[] = []
  for (let i = 0; i < nodes.length - 1; i++) {
    links.push({
      a: i, b: i + 1,
      kind: nodes[i].cat.key === nodes[i + 1].cat.key ? 'same' : 'cross'
    })
  }
  return links
}

/** 环形闭合：链式 + 首尾相连 */
export const cycleLinker: LinkerFn = (nodes) => {
  const links = chainLinker(nodes, {}) as LinkSpec[]
  if (nodes.length > 1) links.push({ a: nodes.length - 1, b: 0, kind: 'same' })
  return links
}

/** 近邻：空间网格找最近的若干个 */
export const neighborLinker: LinkerFn = (nodes, opts = {}) => {
  const max = opts.maxLinks ?? 3200
  const CELL = 0.2
  const grid = new Map<string, number[]>()
  const key = (x: number, y: number, z: number) =>
    `${(x / CELL) | 0},${(y / CELL) | 0},${(z / CELL) | 0}`

  nodes.forEach((n, i) => {
    const k = key(n.base[0], n.base[1], n.base[2])
    if (!grid.has(k)) grid.set(k, [])
    grid.get(k)!.push(i)
  })

  const links: LinkSpec[] = []
  const seen = new Set<string>()

  for (let i = 0; i < nodes.length; i++) {
    if (links.length > max) break
    const n = nodes[i]
    const cx = (n.base[0] / CELL) | 0
    const cy = (n.base[1] / CELL) | 0
    const cz = (n.base[2] / CELL) | 0
    const cands: number[] = []
    for (let a = -1; a <= 1; a++) for (let b = -1; b <= 1; b++) for (let c = -1; c <= 1; c++) {
      const arr = grid.get(`${cx + a},${cy + b},${cz + c}`)
      if (arr) for (const q of arr) if (q > i) cands.push(q)
    }
    if (!cands.length) continue
    cands.sort((m, k2) => nodes[m].cat.key === n.cat.key ? -1 : 1)
    const take = Math.min(2, cands.length)
    for (let t = 0; t < take; t++) {
      const j = cands[t]
      const sk = `${i}:${j}`
      if (seen.has(sk)) continue
      seen.add(sk)
      links.push({
        a: i, b: j,
        kind: nodes[j].cat.key === n.cat.key ? 'same' : 'cross'
      })
    }
  }
  return links
}

/** 全连接：演示用，暴力连 */
export const completeLinker: LinkerFn = (nodes) => {
  const links: LinkSpec[] = []
  for (let i = 0; i < nodes.length; i++)
    for (let j = i + 1; j < nodes.length; j++)
      links.push({
        a: i, b: j,
        kind: nodes[i].cat.key === nodes[j].cat.key ? 'same' : 'cross'
      })
  return links
}
