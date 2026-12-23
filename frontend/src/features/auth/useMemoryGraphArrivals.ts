import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";

import type { BrandGraphArrivalApi } from "../brand/BrandGraph";
import { stepAndDrawFx, type Flash, type Particle } from "../brand/graph/render/fx";

type ArrivalNode = { id: string; memoryRef?: string };
type ArrivalActivity = { eventRef: string; memoryRefs: string[] };
type ArrivalSource = string | HTMLButtonElement;
type Arrival = { nodeId: string; source: ArrivalSource; queuedAt: number };

interface ArrivalOptions {
  nodes: ArrivalNode[];
  activity: ArrivalActivity[];
  visibleNodeIds: Set<string>;
  scope: string | null;
  hidden: boolean;
  ready: boolean;
}

const MAX_IN_FLIGHT = 6;
const LAUNCH_INTERVAL_MS = 110;

export function useMemoryGraphArrivals(options: ArrivalOptions) {
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const rowsRef = useRef(new Map<string, HTMLButtonElement>());
  const [graphApi, setGraphApi] = useState<BrandGraphArrivalApi | null>(null);
  const [pageVisible, setPageVisible] = useState(() => document.visibilityState !== "hidden");
  const [reducedMotion, setReducedMotion] = useState(() => window.matchMedia("(prefers-reduced-motion: reduce)").matches);
  const previousIdsRef = useRef<Set<string> | null>(null);
  const queueRef = useRef<Arrival[]>([]);
  const particlesRef = useRef<Particle[]>([]);
  const flashesRef = useRef<Flash[]>([]);
  const activeRef = useRef(new Map<string, Arrival>());
  const rafRef = useRef(0);
  const startRef = useRef(() => {});
  const currentRef = useRef({ ...options, graphApi });
  currentRef.current = { ...options, graphApi };
  const enabled = !options.hidden && options.ready && pageVisible && !reducedMotion;

  const cancel = useCallback(() => {
    cancelAnimationFrame(rafRef.current);
    rafRef.current = 0;
    currentRef.current.graphApi?.setArriving([...activeRef.current.keys()], false);
    queueRef.current = [];
    particlesRef.current = [];
    flashesRef.current = [];
    activeRef.current.clear();
    const canvas = canvasRef.current;
    canvas?.getContext("2d")?.clearRect(0, 0, canvas.width, canvas.height);
  }, []);

  useEffect(() => {
    const media = window.matchMedia("(prefers-reduced-motion: reduce)");
    const visibilityChanged = () => setPageVisible(document.visibilityState !== "hidden");
    const motionChanged = () => setReducedMotion(media.matches);
    document.addEventListener("visibilitychange", visibilityChanged);
    media.addEventListener("change", motionChanged);
    return () => {
      document.removeEventListener("visibilitychange", visibilityChanged);
      media.removeEventListener("change", motionChanged);
    };
  }, []);

  // Changes of browsing context establish a fresh baseline before paint.
  useLayoutEffect(() => {
    cancel();
    const current = currentRef.current;
    previousIdsRef.current = current.ready ? new Set(current.nodes.map(node => node.id)) : null;
  }, [enabled, graphApi, options.scope, cancel]);

  const enqueue = useCallback((source: ArrivalSource, nodeIds: string[], hideUntilLanding: boolean) => {
    const api = currentRef.current.graphApi;
    if (!api || (typeof source === "string" && !rowsRef.current.has(source))) return;
    const arrivals = nodeIds.filter(id => !activeRef.current.has(id)).map(nodeId => ({
      nodeId, source, queuedAt: performance.now(),
    }));
    for (const arrival of arrivals) activeRef.current.set(arrival.nodeId, arrival);
    if (hideUntilLanding) api.setArriving(arrivals.map(arrival => arrival.nodeId), true);
    queueRef.current.push(...arrivals);
    startRef.current();
  }, []);

  useLayoutEffect(() => {
    if (!options.ready) return;
    const previous = previousIdsRef.current;
    previousIdsRef.current = new Set(options.nodes.map(node => node.id));
    if (!previous || !enabled || !graphApi) return;

    const unmatched = options.nodes.filter(node => !previous.has(node.id) && options.visibleNodeIds.has(node.id));
    const scheduled = new Set<string>();
    for (const event of options.activity) {
      const memoryRefs = new Set(event.memoryRefs);
      const additions = unmatched.filter(node => node.memoryRef && memoryRefs.has(node.memoryRef) && !scheduled.has(node.id));
      enqueue(event.eventRef, additions.map(node => node.id), true);
      for (const node of additions) scheduled.add(node.id);
    }
  }, [options.nodes, options.activity, options.visibleNodeIds, options.ready, enabled, graphApi, enqueue]);

  useEffect(() => {
    if (!enabled || !graphApi) return;
    const canvas = canvasRef.current;
    const ctx = canvas?.getContext("2d");
    if (!canvas || !ctx) {
      cancel();
      return;
    }
    let lastFrame = 0;
    let nextLaunchAt = 0;

    const release = (id: string) => {
      graphApi.setArriving([id], false);
      activeRef.current.delete(id);
    };

    const frame = (now: number) => {
      rafRef.current = 0;
      const rect = canvas.getBoundingClientRect();
      if (document.visibilityState === "hidden" || rect.width < 1 || rect.height < 1) {
        cancel();
        return;
      }
      const dpr = Math.min(window.devicePixelRatio || 1, 2);
      const width = Math.round(rect.width * dpr);
      const height = Math.round(rect.height * dpr);
      if (canvas.width !== width || canvas.height !== height) {
        canvas.width = width;
        canvas.height = height;
      }
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      ctx.clearRect(0, 0, rect.width, rect.height);
      const dtFrames = lastFrame ? Math.min(3, (now - lastFrame) / (1000 / 60)) : 1;
      lastFrame = now;

      const targetOf = (id: string) => {
        if (!currentRef.current.visibleNodeIds.has(id)) return null;
        const position = graphApi.getNodePosition(id);
        return position ? { ...position, x: position.x - rect.left, y: position.y - rect.top } : null;
      };
      const sourceOf = (origin: ArrivalSource) => {
        const element = typeof origin === "string"
          ? rowsRef.current.get(origin)?.querySelector(".who i")
          : origin;
        const source = element?.getBoundingClientRect();
        if (!source || source.width < 1 || source.height < 1) return null;
        return { x: source.left + source.width / 2 - rect.left, y: source.top + source.height / 2 - rect.top };
      };

      const queued = queueRef.current[0];
      if (queued && particlesRef.current.length < MAX_IN_FLIGHT && now >= nextLaunchAt) {
        const source = sourceOf(queued.source);
        const target = targetOf(queued.nodeId);
        if (!source || (!target && now - queued.queuedAt > 2000)) {
          queueRef.current.shift();
          release(queued.nodeId);
        } else if (target) {
          queueRef.current.shift();
          particlesRef.current.push({
            catKey: queued.nodeId, color: target.color,
            sx: source.x, sy: source.y, gx: source.x, gy: target.y,
            delay: 0, dur: 1.05, jx: 0, jy: 0, size: 3.2, t: 0, isLead: true,
          });
          nextLaunchAt = now + LAUNCH_INTERVAL_MS;
        }
      }

      const particles: Particle[] = [];
      for (const particle of particlesRef.current) {
        const arrival = activeRef.current.get(particle.catKey);
        const source = arrival && sourceOf(arrival.source);
        const target = targetOf(particle.catKey);
        if (!source || !target) {
          release(particle.catKey);
          continue;
        }
        // Re-measure both ends so scrolling, layout and rotation share one coordinate system.
        particle.sx = source.x;
        particle.sy = source.y;
        particle.gx = Math.max(8, source.x + (target.x - source.x) * 0.15 - 48);
        particle.gy = source.y + (target.y - source.y) * 0.82;
        particles.push(particle);
      }
      const result = stepAndDrawFx(ctx, rect.width, rect.height, particles, flashesRef.current, dtFrames, targetOf);
      particlesRef.current = result.particles;
      flashesRef.current = result.flashes;
      for (const particle of result.landed) {
        graphApi.land(particle.catKey);
        activeRef.current.delete(particle.catKey);
      }
      if (queueRef.current.length || result.particles.length || result.flashes.length) {
        rafRef.current = requestAnimationFrame(frame);
      } else {
        ctx.clearRect(0, 0, rect.width, rect.height);
      }
    };

    startRef.current = () => {
      if (!rafRef.current && activeRef.current.size) {
        lastFrame = 0;
        rafRef.current = requestAnimationFrame(frame);
      }
    };
    startRef.current();
    return () => {
      startRef.current = () => {};
      cancel();
    };
  }, [enabled, graphApi, options.scope, cancel]);

  const registerSource = useCallback((eventRef: string, element: HTMLButtonElement | null) => {
    if (element) rowsRef.current.set(eventRef, element);
    else rowsRef.current.delete(eventRef);
  }, []);

  const replay = useCallback((eventRef: string) => {
    if (!enabled) return;
    const current = currentRef.current;
    const event = current.activity.find(item => item.eventRef === eventRef);
    if (!event) return;
    const memoryRefs = new Set(event.memoryRefs);
    const ids = current.nodes
      .filter(node => node.memoryRef && memoryRefs.has(node.memoryRef) && current.visibleNodeIds.has(node.id))
      .map(node => node.id);
    enqueue(eventRef, ids, false);
  }, [enabled, enqueue]);

  const demo = useCallback((button: HTMLButtonElement) => {
    if (!enabled || !graphApi || [...activeRef.current.values()].some(arrival => arrival.source === button)) return;
    const targets = [...currentRef.current.visibleNodeIds].flatMap(id => {
      if (activeRef.current.has(id)) return [];
      const position = graphApi.getNodePosition(id);
      return position ? [{ id, depth: position.z }] : [];
    });
    // Prefer nodes facing the viewer so the landing highlight stays easy to see.
    targets.sort((a, b) => b.depth - a.depth);
    enqueue(button, targets.slice(0, 3).map(target => target.id), true);
  }, [enabled, graphApi, enqueue]);

  return { canvasRef, onGraphApiReady: setGraphApi, registerSource, replay, demo, enabled };
}
