/**
 * render/projection.ts — 纯函数：三维 → 屏幕
 * 不依赖 React，可以在任何地方调用、单元测试。
 */
import type { NodeSpec, ScreenNode, Camera } from '../core/types'

export interface ProjectOptions {
  mergeMode?: boolean
  mergeT?: number
  mergeSep?: number
  formScale?: number
  rotL?: number
  rotR?: number
  /** 节点少于这个数时放宽背面剔除 */
  sparseThreshold?: number
}

export interface ProjectResult {
  screen: ScreenNode[]
  visible: boolean[]
}

/** 把一批节点投影到屏幕坐标 */
export function project(
  nodes: NodeSpec[],
  cam: Camera,
  opts: ProjectOptions = {}
): ProjectResult {
  const {
    mergeMode = false,
    mergeT = 0,
    mergeSep = 2.05,
    formScale = 1,
    rotL = 0,
    rotR = 0,
    sparseThreshold = 24
  } = opts

  const screen: ScreenNode[] = new Array(nodes.length)
  const visible: boolean[] = new Array(nodes.length)
  const baseRy = cam.rotY + cam.parY
  const baseRx = cam.rotX + cam.parX
  const sep = mergeMode ? (1 - mergeT) * mergeSep : 0
  const scaleK = mergeMode ? 1 - mergeT * 0.06 : 1

  for (let i = 0; i < nodes.length; i++) {
    const n = nodes[i]
    let ry = baseRy + (n.side < 0 ? rotL : n.side > 0 ? rotR : 0)
    let rx = baseRx

    if (mergeMode && n.side !== 0) {
      rx += n.side < 0 ? 0.1 : -0.16
    }

    const cy = Math.cos(ry), sy = Math.sin(ry)
    const cx = Math.cos(rx), sx = Math.sin(rx)

    const px = n.base[0] * n.shell * scaleK
    const py = n.base[1] * n.shell * scaleK
    const pz = n.base[2] * n.shell * scaleK

    const x1 = px * cy + pz * sy
    const z1 = -px * sy + pz * cy
    const y1 = py * cx - z1 * sx
    const z2 = py * sx + z1 * cx

    const offsetX = mergeMode && n.side !== 0 ? n.side * sep * 0.5 : 0

    screen[i] = {
      x: cam.cx + (x1 + offsetX) * cam.scale * formScale,
      y: cam.cy + y1 * cam.scale * formScale,
      z: z2
    }
    visible[i] = z2 > (nodes.length <= sparseThreshold ? -1.2 : -0.15)
  }

  return { screen, visible }
}

/** 节点实际绘制半径（随深度缩放） */
export function drawnRadius(n: NodeSpec, z: number): number {
  const depth = (z + 1) / 2
  return n.r * (0.62 + depth * 0.9)
}
