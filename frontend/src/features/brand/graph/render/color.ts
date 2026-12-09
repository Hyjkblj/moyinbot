/**
 * render/color.ts — 颜色工具
 * 把类别色往中性灰里混，得到「分区浓度」
 */
export function rgba(hex: string, a: number): string {
  const r = parseInt(hex.slice(1, 3), 16)
  const g = parseInt(hex.slice(3, 5), 16)
  const b = parseInt(hex.slice(5, 7), 16)
  return `rgba(${r},${g},${b},${a})`
}

/** amount=0 全灰，1 全色 */
export function tint(hex: string, amount: number): string {
  const r = parseInt(hex.slice(1, 3), 16)
  const g = parseInt(hex.slice(3, 5), 16)
  const b = parseInt(hex.slice(5, 7), 16)
  const NR = 46, NG = 46, NB = 56
  return `rgb(${Math.round(NR + (r - NR) * amount)},${Math.round(NG + (g - NG) * amount)},${Math.round(NB + (b - NB) * amount)})`
}
