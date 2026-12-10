/**
 * hooks/useGraph.ts — 组件状态与动画循环
 *
 * 这是唯一一处知道状态存在的地方。渲染层、布局层、连接层都不依赖 React。
 */
import { useRef, useEffect, useCallback, useState } from 'react'
import type { NodeSpec, LinkSpec, Category, Camera, Interaction, ScreenNode, Vec3 } from '../core/types'
import { project } from '../render/projection'
import { drawFrame } from '../render/draw'
import { stepAndDrawFx, type Particle, type Flash } from '../render/fx'

/** 俯仰上限，防止球体翻面 */
const X_LIMIT = 1.25

/** 用户停手多久后才出现空闲动效 */
const IDLE_AFTER_S = 15
/** 呼吸一轮的时长，以及收紧到多深（1 = 收到球心） */
const BREATHE_SECONDS = 4.2
const BREATHE_DEPTH = 0.34
/** 转动一下的时长与幅度（弧度） */
const NUDGE_SECONDS = 2.6
const NUDGE_ANGLE = 0.5

export interface UseGraphOptions {
  categories: Category[]
  layouts: {
    /** 未融合时用哪个布局 */
    base: (count: number, cats: Category[]) => NodeSpec[]
    /** 融合时左右两侧分别用哪个布局 */
    left: (cats: Category[]) => NodeSpec[]
    right: (cats: Category[]) => NodeSpec[]
  }
  linkers: {
    intra: (nodes: NodeSpec[]) => LinkSpec[]
    bridges: (left: NodeSpec[], right: NodeSpec[], t: number) => LinkSpec[]
  }
  counts: { base: number; left: number; right: number }
  mergeSep: number
  formScale: number
  // 新节点的文本内容；不给就沿用锚点的
  noteFor?: (index: number, cat: Category) => string
}

export interface GraphApi {
  nodes: NodeSpec[]
  selectNode: (i: number) => void
  setCategory: (key: string | null) => void
  setMerge: (on: boolean, t?: number) => void
  tweenMerge: (to: number, durationMs?: number) => void
  selected: number
  activeCategory: string | null
  mergeOn: boolean
  mergeT: number
  adjacency: number[][]
  /** Append nodes and their links; link indices are absolute. */
  grow: (make: (existing: NodeSpec[]) => { nodes: NodeSpec[]; links: LinkSpec[] }) => void
  // 发射一束飞向该类别质心的粒子；第一颗落地时插入节点
  emit: (catKey: string, count?: number) => void
}

export function useGraph(
  canvasRef: React.RefObject<HTMLCanvasElement>,
  opts: UseGraphOptions,
  onSelect?: (node: NodeSpec | null, deg: number) => void,
  // node 为 null 表示移出；x/y 是节点在画布 CSS 像素中的位置
  onHover?: (node: NodeSpec | null, x: number, y: number) => void
): GraphApi & {
  nodesRef: React.MutableRefObject<NodeSpec[]>
  screenRef: React.MutableRefObject<ScreenNode[]>
} {
  const nodesRef = useRef<NodeSpec[]>([])
  const linksRef = useRef<LinkSpec[]>([])
  const bridgesRef = useRef<LinkSpec[]>([])
  const adjacencyRef = useRef<number[][]>([])
  const camRef = useRef<Camera>({ rotX: -0.16, rotY: 0.4, parX: 0, parY: 0, scale: 1, cx: 0, cy: 0 })
  const interRef = useRef<Interaction>({ hovered: -1, selected: -1, activeCategory: null, focus: 0, selFade: 0 })
  /** 当前帧的屏幕坐标，供叠层定位用 */
  const screenRef = useRef<ScreenNode[]>([])
  const mergeRef = useRef({ on: false, t: 0, sep: opts.mergeSep })
  const rotLRef = useRef(0.2)
  const rotRRef = useRef(-0.9)
  const rafRef = useRef<number>(0)
  const t0Ref = useRef(0)
  const lastRef = useRef(0)
  const dragRef = useRef({ active: false, x: 0, y: 0, moved: false })
  /** 松手后的角速度（弧度/帧，60fps 基准），指数衰减 */
  const inertiaRef = useRef({ x: 0, y: 0 })
  /** 视差目标：鼠标位置换算出的倾角 */
  const tiltRef = useRef({ x: 0, y: 0 })
  const lastMoveRef = useRef(0)
  /** 最近一次用户输入的时间；空闲动效据此触发 */
  const lastInputRef = useRef(performance.now())
  /** 呼吸：0 → 1 → 0 的一轮，0 表示没有在呼吸 */
  const breatheRef = useRef({ on: false, t: 0 })
  /** 转动：朝某个随机角度转过去再回来 */
  const nudgeRef = useRef({ on: false, t: 0, dx: 0, dy: 0 })
  const particlesRef = useRef<Particle[]>([])
  const flashesRef = useRef<Flash[]>([])
  /** 每束粒子对应一个待插入的节点：发射时定好位置，落地时按它插入 */
  const pendingRef = useRef<Record<string, NodeSpec>>({})
  const [uiState, setUiState] = useState({ selected: -1, mergeOn: false, mergeT: 0, activeCategory: null as string | null })

  // ---- 构建场景 ----
  const rebuildAdj = useCallback(() => {
    const n = nodesRef.current.length
    const adj: number[][] = Array.from({ length: n }, () => [])
    for (const e of linksRef.current) {
      if (adj[e.a] && adj[e.b]) {
        adj[e.a].push(e.b)
        adj[e.b].push(e.a)
      }
    }
    adjacencyRef.current = adj
  }, [])

  const grow = useCallback((
    make: (existing: NodeSpec[]) => { nodes: NodeSpec[]; links: LinkSpec[] }
  ) => {
    const { nodes, links } = make(nodesRef.current)
    if (!nodes.length) return
    nodesRef.current = [...nodesRef.current, ...nodes]
    linksRef.current = [...linksRef.current, ...links]
    rebuildAdj()
  }, [rebuildAdj])

  const buildBase = useCallback(() => {
    const nodes = opts.layouts.base(opts.counts.base, opts.categories)
    nodesRef.current = nodes
    linksRef.current = opts.linkers.intra(nodes)
    bridgesRef.current = []
    rebuildAdj()
  }, [opts, rebuildAdj])

  const buildMerge = useCallback(() => {
    const L = opts.layouts.left(opts.categories)
    const R = opts.layouts.right(opts.categories)
    const left: NodeSpec[] = L.map(n => ({ ...n, side: -1 as const }))
    const right: NodeSpec[] = R.map(n => ({ ...n, side: 1 as const }))
    const nodes = [...left, ...right]
    nodesRef.current = nodes
    const eL = opts.linkers.intra(left)
    const eR = opts.linkers.intra(right).map(e => ({ ...e, a: e.a + left.length, b: e.b + left.length }))
    linksRef.current = [...eL, ...eR]
    bridgesRef.current = opts.linkers.bridges(left, right, mergeRef.current.t)
    rebuildAdj()
  }, [opts, rebuildAdj])

  // ---- 动画循环 ----
  useEffect(() => {
    const canvas = canvasRef.current
    if (!canvas) return
    const ctx = canvas.getContext('2d')
    if (!ctx) return

    let running = true
    t0Ref.current = performance.now()
    lastRef.current = t0Ref.current

    const resize = () => {
      const rect = canvas.getBoundingClientRect()
      const dpr = Math.min(window.devicePixelRatio || 1, 2)
      canvas.width = Math.round(rect.width * dpr)
      canvas.height = Math.round(rect.height * dpr)
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0)
      const cam = camRef.current
      cam.cx = rect.width / 2
      cam.cy = rect.height / 2
      cam.scale = Math.min(rect.width, rect.height) * (rect.width < 560 ? 0.38 : 0.455)
    }
    resize()
    const ro = new ResizeObserver(resize)
    ro.observe(canvas)

    const loop = (now: number) => {
      if (!running) return
      const cam = camRef.current
      const inter = interRef.current
      const m = mergeRef.current
      const t = (now - t0Ref.current) / 1000

      // 过渡插值
      const focusTarget = inter.activeCategory ? 1 : 0
      inter.focus += (focusTarget - inter.focus) * 0.12
      if (Math.abs(focusTarget - inter.focus) < 0.002) inter.focus = focusTarget

      const selTarget = inter.selected >= 0 ? 1 : 0
      inter.selFade += (selTarget - inter.selFade) * 0.14
      if (Math.abs(selTarget - inter.selFade) < 0.003) inter.selFade = selTarget

      // 自转：拖拽时暂停；悬停时减速到几乎静止，方便看清节点
      const SPIN = 0.00022
      const speed = dragRef.current.active ? 0
        : inter.hovered >= 0 ? SPIN * 0.18
        : inter.activeCategory ? SPIN * 0.45
        : SPIN
      cam.rotY += speed

      // 惯性：松手后继续转，按实际帧间隔推进（60fps 基准），高刷屏上不会飞出去
      const dt = Math.min(0.05, Math.max(0.004, (now - lastRef.current) / 1000))
      lastRef.current = now
      const k = dt * 60
      const inertia = inertiaRef.current
      if (!dragRef.current.active && (Math.abs(inertia.x) > 0.00002 || Math.abs(inertia.y) > 0.00002)) {
        // 俯仰接近极限时提前衰减，避免撞上限后硬停
        const headroom = Math.max(0, 1 - Math.abs(cam.rotX) / X_LIMIT)
        cam.rotY += inertia.y * k
        cam.rotX = Math.max(-X_LIMIT, Math.min(X_LIMIT, cam.rotX + inertia.x * k * headroom))
        const damp = Math.pow(0.94, k)
        inertia.x *= damp
        inertia.y *= damp
      }

      // 视差只改偏移量，不把基础朝向拉回去（否则会抵消拖拽结果）
      cam.parX += (tiltRef.current.x - cam.parX) * 0.02
      cam.parY += (tiltRef.current.y - cam.parY) * 0.0008

      // ---- 空闲动效：用户停手 15 秒以上才出现 ----
      // 两个动效都不改动 cam 的基础朝向和位置，所以球的空间位置不变。
      const idleFor = (now - lastInputRef.current) / 1000
      const idle = idleFor >= IDLE_AFTER_S && !dragRef.current.active && !inter.hovered && inter.selected < 0

      // 呼吸：全部节点向球心收紧再散开
      const breathe = breatheRef.current
      if (idle && !breathe.on && !nudgeRef.current.on) {
        breathe.on = true
        breathe.t = 0
      }
      let breatheScale = 1
      if (breathe.on) {
        breathe.t += dt / BREATHE_SECONDS
        if (breathe.t >= 1) {
          breathe.on = false
          breathe.t = 0
        } else {
          // 0 → 1 → 0，用正弦保证两端速度为零，不会突然启停
          const s = Math.sin(breathe.t * Math.PI)
          breatheScale = 1 - BREATHE_DEPTH * s
        }
      }

      // 转动：朝随机角度转一下再转回来
      const nudge = nudgeRef.current
      if (idle && !nudge.on && !breathe.on) {
        nudge.on = true
        nudge.t = 0
        const ang = Math.random() * Math.PI * 2
        nudge.dx = Math.cos(ang) * NUDGE_ANGLE
        nudge.dy = Math.sin(ang) * NUDGE_ANGLE * 0.6
      }
      let nudgeX = 0
      let nudgeY = 0
      if (nudge.on) {
        nudge.t += dt / NUDGE_SECONDS
        if (nudge.t >= 1) {
          nudge.on = false
          nudge.t = 0
        } else {
          const s = Math.sin(nudge.t * Math.PI)
          nudgeX = nudge.dx * s
          nudgeY = nudge.dy * s
        }
      }

      // 新增节点的高亮随时间退去
      for (const n of nodesRef.current) {
        if (n.heat && n.heat > 0) n.heat = n.heat <= 0.012 ? 0 : n.heat - 0.012
      }

      // 转动走一份临时朝向，不写回 cam：球的基础位置和朝向都不变，转完就回到原处。
      // 不能用 rotL/rotR——projection 只把它们加在 side !== 0 的节点上，而这里的
      // 节点全是 side 0，加了等于没加。
      const camForFrame = nudgeX || nudgeY
        ? { ...cam, rotY: cam.rotY + nudgeX, rotX: cam.rotX + nudgeY }
        : cam

      const proj = project(nodesRef.current, camForFrame, {
        mergeMode: m.on,
        mergeT: m.t,
        mergeSep: m.sep,
        formScale: opts.formScale * breatheScale,
        rotL: rotLRef.current,
        rotR: rotRRef.current
      })

      screenRef.current = proj.screen

      drawFrame({
        ctx,
        w: canvas.width / (window.devicePixelRatio || 1),
        h: canvas.height / (window.devicePixelRatio || 1),
        cx: cam.cx,
        cy: cam.cy,
        scale: cam.scale,
        nodes: nodesRef.current,
        links: linksRef.current,
        bridges: bridgesRef.current,
        screen: proj.screen,
        visible: proj.visible,
        inter,
        time: t,
        mergeMode: m.on,
        mergeT: m.t,
        adjacency: adjacencyRef.current
      })

      // 粒子在节点之上、同一张画布上绘制：落地那一帧的闪光正好盖住新节点
      if (particlesRef.current.length || flashesRef.current.length) {
        const W = canvas.width / (window.devicePixelRatio || 1)
        const H = canvas.height / (window.devicePixelRatio || 1)
        const nodes = nodesRef.current
        const screen = proj.screen
        // 粒子飞向「它即将插入的那个节点」此刻的屏幕位置。球体在转，所以每帧重算，
        // 落地那一帧正好对上节点出现的位置。
        //
        // 不按深度筛掉背面的节点：粒子一旦拿不到落点就会半空消失，节点也就永远
        // 插不进去。背面的节点照常插入，渲染层按深度压暗，转过来就看得见。
        const centroidOf = (catKey: string) => {
          const pending = pendingRef.current[catKey]
          if (!pending) return null
          const p = project([pending], cam, {
            mergeMode: m.on, mergeT: m.t, mergeSep: m.sep, formScale: opts.formScale,
          }).screen[0]
          return { x: p.x, y: p.y }
        }
        const res = stepAndDrawFx(
          ctx, W, H, particlesRef.current, flashesRef.current, k, centroidOf
        )
        particlesRef.current = res.particles
        flashesRef.current = res.flashes
        for (const p of res.landed) addLanded(p.catKey)
      }

      rafRef.current = requestAnimationFrame(loop)
    }

    buildBase()
    rafRef.current = requestAnimationFrame(loop)

    return () => {
      running = false
      cancelAnimationFrame(rafRef.current)
      ro.disconnect()
    }
  }, [canvasRef, buildBase, opts])

  // ---- 新节点：粒子落地时插入 ----
  /**
   * 落地：把发射时定好的那个节点插进去，并与同类最近的 3 个节点连线。
   * 位置在 emit 里就定了，粒子飞向的正是这个位置，所以落地处就是节点出现处。
   */
  const addLanded = useCallback((catKey: string) => {
    const node = pendingRef.current[catKey]
    if (!node) return
    delete pendingRef.current[catKey]

    const nodes = nodesRef.current
    const index = nodes.length
    const v = node.base
    const same: number[] = []
    for (let i = 0; i < nodes.length; i++) if (nodes[i].cat.key === catKey) same.push(i)
    const near = same
      .map((k) => {
        const b = nodes[k].base
        return { k, d: (b[0] - v[0]) ** 2 + (b[1] - v[1]) ** 2 + (b[2] - v[2]) ** 2 }
      })
      .sort((a, b) => a.d - b.d)
      .slice(0, 3)
    nodesRef.current = [...nodes, { ...node, id: `${catKey}-${index}`, heat: 1 }]
    linksRef.current = [
      ...linksRef.current,
      ...near.map((o) => ({ a: index, b: o.k, kind: 'same' as const })),
    ]
    rebuildAdj()
  }, [rebuildAdj])

  /**
   * 发射一束粒子。全部粒子共享一个落点，第一颗落地时插入节点。
   * 起点在面板边缘，中继点往一侧甩出去，路径才是一道弧而不是一条直线。
   */
  const emit = useCallback((catKey: string, count = 1) => {
    const cat = opts.categories.find((c) => c.key === catKey)
    if (!cat) return
    const canvas = canvasRef.current
    if (!canvas) return
    const nodes = nodesRef.current
    const same: number[] = []
    for (let i = 0; i < nodes.length; i++) if (nodes[i].cat.key === catKey) same.push(i)
    if (!same.length) return

    // 先定好节点位置：从同类某个锚点出发，沿切向偏一点。
    // 粒子就飞向这个位置，落地处即是节点出现处。
    const anchor = nodes[same[(Math.random() * same.length) | 0]]
    const jx = (Math.random() - 0.5) * 0.16
    const jy = (Math.random() - 0.5) * 0.16
    const jz = (Math.random() - 0.5) * 0.16
    const m = Math.hypot(anchor.base[0] + jx, anchor.base[1] + jy, anchor.base[2] + jz) || 1
    const v: Vec3 = [(anchor.base[0] + jx) / m, (anchor.base[1] + jy) / m, (anchor.base[2] + jz) / m]
    pendingRef.current[catKey] = {
      id: `${catKey}-${nodes.length}`,
      cat: anchor.cat,
      base: v,
      shell: Math.min(1, anchor.shell + 0.02),
      r: 2.6,
      side: 0,
      title: `${anchor.cat.zh} #${nodes.length}`,
      summary: opts.noteFor?.(nodes.length, anchor.cat) ?? anchor.summary,
      tags: anchor.tags,
      backlinks: anchor.backlinks,
      phase: Math.random() * Math.PI * 2,
    }

    const rect = canvas.getBoundingClientRect()
    const sx = rect.width + 8
    const sy = rect.height * (0.25 + Math.random() * 0.2)
    const gx = rect.width * 0.62 + Math.random() * rect.width * 0.12
    const gy = rect.height * (0.62 + Math.random() * 0.22)
    const burst: Particle[] = []
    for (let i = 0; i < count; i++) {
      burst.push({
        catKey,
        color: cat.color,
        sx: sx + (Math.random() - 0.5) * 36,
        sy: sy + (Math.random() - 0.5) * 8,
        gx: gx + (Math.random() - 0.5) * 12,
        gy: gy + (Math.random() - 0.5) * 40,
        delay: i * 0.028 + Math.random() * 0.05,
        dur: 0.8 + Math.random() * 0.22,
        // 一束粒子时落点不散开，正好落在节点上
        jx: count === 1 ? 0 : (Math.random() - 0.5) * 30,
        jy: count === 1 ? 0 : (Math.random() - 0.5) * 30,
        size: 1.1 + Math.random() * 1.4,
        t: 0,
        isLead: i === 0,
      })
    }
    particlesRef.current = [...particlesRef.current, ...burst]
  }, [canvasRef, opts])

  // ---- 交互 ----
  const selectNode = useCallback((i: number) => {
    const inter = interRef.current
    inter.selected = i < 0 ? -1 : (i === inter.selected ? -1 : i)
    setUiState(s => ({ ...s, selected: inter.selected }))
    if (onSelect) {
      onSelect(
        inter.selected >= 0 ? (nodesRef.current[inter.selected] ?? null) : null,
        inter.selected >= 0 ? (adjacencyRef.current[inter.selected] ?? []).length : 0
      )
    }
  }, [onSelect])

  const setCategory = useCallback((key: string | null) => {
    interRef.current.activeCategory = key
    setUiState(s => ({ ...s, activeCategory: key }))
  }, [])

  const setMerge = useCallback((on: boolean, t = 0) => {
    const m = mergeRef.current
    m.on = on
    m.t = t
    if (on) buildMerge()
    else buildBase()
    setUiState(s => ({ ...s, mergeOn: on, mergeT: t }))
  }, [buildBase, buildMerge])

  const tweenMerge = useCallback((to: number, durationMs = 2600) => {
    const m = mergeRef.current
    const from = m.t
    const t0 = performance.now()
    const step = (now: number) => {
      const p = Math.min(1, (now - t0) / durationMs)
      const eased = p * p * (3 - 2 * p)
      m.t = from + (to - from) * eased
      bridgesRef.current = opts.linkers.bridges(
        nodesRef.current.filter(n => n.side < 0),
        nodesRef.current.filter(n => n.side > 0),
        m.t
      )
      setUiState(s => ({ ...s, mergeT: m.t }))
      if (p < 1) requestAnimationFrame(step)
    }
    requestAnimationFrame(step)
  }, [opts])

  // 命中测试 + 拖拽
  useEffect(() => {
    const canvas = canvasRef.current
    if (!canvas) return

    const hitTest = (clientX: number, clientY: number) => {
      const rect = canvas.getBoundingClientRect()
      const mx = clientX - rect.left
      const my = clientY - rect.top
      const cam = camRef.current
      const nodes = nodesRef.current
      const proj = project(nodes, cam, {
        mergeMode: mergeRef.current.on,
        mergeT: mergeRef.current.t,
        mergeSep: mergeRef.current.sep,
        formScale: opts.formScale,
        rotL: rotLRef.current,
        rotR: rotRRef.current
      })
      let best = -1
      let bestScore = Infinity
      for (let i = 0; i < nodes.length; i++) {
        if (!proj.visible[i]) continue
        const dx = proj.screen[i].x - mx
        const dy = proj.screen[i].y - my
        const d = Math.hypot(dx, dy)
        const rad = nodes[i].r * 0.95 + 8
        if (d > rad) continue
        const score = d / rad
        if (score < bestScore) { bestScore = score; best = i }
      }
      return best
    }

    const onMove = (e: MouseEvent) => {
      if (dragRef.current.active) return
      const idx = hitTest(e.clientX, e.clientY)
      interRef.current.hovered = idx
      if (onHover) {
        const s = screenRef.current[idx]
        onHover(idx >= 0 ? (nodesRef.current[idx] ?? null) : null, s?.x ?? 0, s?.y ?? 0)
      }
    }
    const onDown = (e: MouseEvent) => {
      dragRef.current = { active: true, x: e.clientX, y: e.clientY, moved: false }
      inertiaRef.current = { x: 0, y: 0 }
      lastMoveRef.current = performance.now()
      // MouseEvent carries no pointerId; a mousedown is always the primary pointer.
      canvas.setPointerCapture?.(1)
    }
    const onMoveDrag = (e: MouseEvent) => {
      const d = dragRef.current
      if (!d.active) return
      const dx = e.clientX - d.x
      const dy = e.clientY - d.y
      d.x = e.clientX
      d.y = e.clientY
      if (dx || dy) d.moved = true
      const cam = camRef.current
      const K = 1 / cam.scale
      // 跟手阶段：直接写朝向，不加缓动
      cam.rotY += dx * K
      cam.rotX = Math.max(-X_LIMIT, Math.min(X_LIMIT, cam.rotX + dy * K))

      // 记录释放速度（滑动平均，避免最后几帧抖动）
      const mvNow = performance.now()
      const mdt = Math.min(0.05, Math.max(0.004, (mvNow - lastMoveRef.current) / 1000))
      lastMoveRef.current = mvNow
      const perFrame = mdt * 60
      const inertia = inertiaRef.current
      inertia.y = inertia.y * 0.4 + (dx * K / perFrame) * 0.6
      inertia.x = inertia.x * 0.4 + (dy * K / perFrame) * 0.6
    }

    // 视差：鼠标位置轻微带动球体倾角（拖拽时不参与，避免和手势打架）
    const onParallax = (e: MouseEvent) => {
      if (dragRef.current.active) return
      const rect = canvas.getBoundingClientRect()
      const nx = (e.clientX - rect.left) / rect.width - 0.5
      const ny = (e.clientY - rect.top) / rect.height - 0.5
      tiltRef.current = { x: ny * 0.22, y: nx * 0.5 }
    }
    const onUp = (e: MouseEvent) => {
      const d = dragRef.current
      if (!d.active) return
      d.active = false
      if (!d.moved) {
        const idx = hitTest(e.clientX, e.clientY)
        selectNode(idx)
      }
    }
    const onLeave = () => {
      interRef.current.hovered = -1
      if (onHover) onHover(null, 0, 0)
    }

    canvas.addEventListener('mousemove', onMove)
    canvas.addEventListener('mousedown', onDown)
    window.addEventListener('mousemove', onMoveDrag)
    window.addEventListener('mouseup', onUp)
    canvas.addEventListener('mouseleave', onLeave)
    window.addEventListener('mousemove', onParallax)

    // 任何输入都算「用户还在」，并打断正在进行的空闲动效
    const onInput = () => {
      lastInputRef.current = performance.now()
      breatheRef.current.on = false
      breatheRef.current.t = 0
      nudgeRef.current.on = false
      nudgeRef.current.t = 0
    }
    window.addEventListener('mousemove', onInput)
    window.addEventListener('mousedown', onInput)
    window.addEventListener('keydown', onInput)
    window.addEventListener('touchstart', onInput)
    return () => {
      window.removeEventListener('mousemove', onInput)
      window.removeEventListener('mousedown', onInput)
      window.removeEventListener('keydown', onInput)
      window.removeEventListener('touchstart', onInput)
      window.removeEventListener('mousemove', onParallax)
      canvas.removeEventListener('mousemove', onMove)
      canvas.removeEventListener('mousedown', onDown)
      window.removeEventListener('mousemove', onMoveDrag)
      window.removeEventListener('mouseup', onUp)
      canvas.removeEventListener('mouseleave', onLeave)
    }
  }, [canvasRef, opts.formScale, selectNode])

  return {
    nodes: nodesRef.current,
    nodesRef,
    screenRef,
    selectNode,
    grow,
    emit,
    setCategory,
    setMerge,
    tweenMerge,
    selected: uiState.selected,
    activeCategory: uiState.activeCategory,
    mergeOn: uiState.mergeOn,
    mergeT: uiState.mergeT,
    adjacency: adjacencyRef.current
  }
}
