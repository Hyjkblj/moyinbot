/**
 * components/GraphCanvas.tsx — 只管画布元素本身
 * 不持有状态，一切通过 props 传入。
 */
import type { RefObject } from 'react'

export interface GraphCanvasProps {
  canvasRef: RefObject<HTMLCanvasElement | null>
  className?: string
}

export function GraphCanvas({ canvasRef, className }: GraphCanvasProps) {
  return <canvas ref={canvasRef} className={className} />
}
