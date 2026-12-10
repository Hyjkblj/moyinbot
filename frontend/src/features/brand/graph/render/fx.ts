/**
 * render/fx.ts —— 新节点飞入的粒子与落地闪光
 *
 * 纯渲染：不碰 React，不持有状态。调用方把粒子和闪光数组传进来，拿走更新后的
 * 数组和本帧落地的粒子。
 *
 * 形态取自参考实现：粒子沿二阶贝塞尔弧线从面板边缘飞向所属类别的质心，带一段
 * 越靠头越粗越实的拖尾，落地时炸开一圈辉光。
 */
import { rgba } from './color'

export interface Particle {
  catKey: string
  color: string
  /** 起点：面板边缘 */
  sx: number
  sy: number
  /** 中继点：把路径拉成一道弧 */
  gx: number
  gy: number
  /** 起飞前的延迟（秒） */
  delay: number
  /** 飞行时长（秒） */
  dur: number
  /** 落点微偏，越接近终点越收拢 */
  jx: number
  jy: number
  size: number
  /** 已飞行时间（秒） */
  t: number
  /** 只有第一颗负责真正插入节点 */
  isLead: boolean
}

export interface Flash {
  x: number
  y: number
  color: string
  r: number
  life: number
}

/** 二阶贝塞尔：中继点把路径拉成弧线 */
function bez(p0: number, p1: number, p2: number, u: number): number {
  const v = 1 - u
  return v * v * p0 + 2 * v * u * p1 + u * u * p2
}

/** 缓入缓出 */
function ease(u: number): number {
  return u < 0.5 ? 2 * u * u : 1 - Math.pow(-2 * u + 2, 2) / 2
}

export interface FxResult {
  particles: Particle[]
  flashes: Flash[]
  /** 本帧落地、且负责插入节点的粒子 */
  landed: Particle[]
}

/**
 * 推进一帧并绘制。
 *
 * @param dtFrames 距上一帧的帧数（60fps 基准），高刷屏上不会跑快
 * @param centroidOf 类别 → 当前屏幕质心，球体在转所以每帧重取
 */
export function stepAndDrawFx(
  ctx: CanvasRenderingContext2D,
  w: number,
  h: number,
  particles: Particle[],
  flashes: Flash[],
  dtFrames: number,
  centroidOf: (catKey: string) => { x: number; y: number } | null
): FxResult {
  // 不在这里清画布：粒子和节点共用一张画布时，clearRect 会把调用方刚画好的
  // 节点和连线一起擦掉。清场是调用方的事。
  const landed: Particle[] = []

  // 落地辉光：先画，压在粒子下面
  const nextFlashes: Flash[] = []
  for (const fl of flashes) {
    fl.life -= dtFrames / 28
    if (fl.life <= 0) continue
    ctx.beginPath()
    ctx.arc(fl.x, fl.y, fl.r * (1 + (1 - fl.life) * 2.4), 0, Math.PI * 2)
    ctx.fillStyle = rgba(fl.color, 0.34 * fl.life)
    ctx.fill()
    nextFlashes.push(fl)
  }

  const alive: Particle[] = []
  for (const p of particles) {
    p.t += dtFrames / 60
    const u = (p.t - p.delay) / p.dur
    if (u < 0) { alive.push(p); continue }

    if (u >= 1) {
      const c = centroidOf(p.catKey)
      if (c) {
        if (p.isLead) landed.push(p)
        nextFlashes.push({ x: c.x + p.jx, y: c.y + p.jy, color: p.color, r: p.size * 2.4, life: 1 })
      }
      continue
    }

    const c = centroidOf(p.catKey)
    if (!c) continue

    const e = ease(u)
    const spread = 0.35 + 0.65 * e
    const x = bez(p.sx, p.gx, c.x, e) + p.jx * spread
    const y = bez(p.sy, p.gy, c.y, e) + p.jy * spread
    const fade = u < 0.1 ? u / 0.1 : u > 0.88 ? (1 - u) / 0.12 : 1

    // 实心渐细的流线：从尾部到当前点，越靠头越粗越实
    const SEGS = 5
    const TAIL = 0.16
    for (let s = 0; s < SEGS; s++) {
      const f0 = s / SEGS
      const f1 = (s + 1) / SEGS
      const u0 = Math.max(0, e - TAIL * (1 - f0))
      const u1 = Math.max(0, e - TAIL * (1 - f1))
      const sp0 = 0.35 + 0.65 * u0
      const sp1 = 0.35 + 0.65 * u1
      ctx.beginPath()
      ctx.moveTo(bez(p.sx, p.gx, c.x, u0) + p.jx * sp0, bez(p.sy, p.gy, c.y, u0) + p.jy * sp0)
      ctx.lineTo(bez(p.sx, p.gx, c.x, u1) + p.jx * sp1, bez(p.sy, p.gy, c.y, u1) + p.jy * sp1)
      ctx.lineCap = 'round'
      ctx.lineWidth = p.size * (0.25 + f1 * 0.85)
      ctx.strokeStyle = rgba(p.color, fade * f1 * f1 * 0.38)
      ctx.stroke()
    }

    // 头部亮点
    ctx.beginPath()
    ctx.arc(x, y, p.size * 1.1, 0, Math.PI * 2)
    ctx.fillStyle = rgba(p.color, 0.85 * fade)
    ctx.fill()

    alive.push(p)
  }

  return { particles: alive, flashes: nextFlashes, landed }
}
