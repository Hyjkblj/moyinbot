/**
 * hooks/useGraph.ts — 组件状态与动画循环
 *
 * 这是唯一一处知道状态存在的地方。渲染层、布局层、连接层都不依赖 React。
 */
import { useRef, useEffect, useCallback, useState } from 'react'
import type { NodeSpec, LinkSpec, Category, Camera, Interaction, ScreenNode, Vec3 } from '../core/types'
import { project } from '../render/projection'
import { drawFrame } from '../render/draw'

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

      // 旋转：未融合时统一转，融合时两团反向转
      if (m.on) {
        rotLRef.current += 0.00028
        rotRRef.current += -0.00016
      }
      cam.rotY += dragRef.current.active ? 0 : 0.00022
      cam.parX += (0 - cam.parX) * 0.02
      cam.parY += (0 - cam.parY) * 0.0008

      // 新增节点的高亮随时间退去
      for (const n of nodesRef.current) {
        if (n.heat && n.heat > 0) n.heat = n.heat <= 0.012 ? 0 : n.heat - 0.012
      }

      const proj = project(nodesRef.current, cam, {
        mergeMode: m.on,
        mergeT: m.t,
        mergeSep: m.sep,
        formScale: opts.formScale,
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
      cam.rotY += dx * K
      cam.rotX = Math.max(-1.25, Math.min(1.25, cam.rotX + dy * K))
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
    return () => {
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
