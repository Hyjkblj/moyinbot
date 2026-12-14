/**
 * useLoginIntro —— 登录页开场相位
 *
 * 图谱始终在屏幕正中，不移动：它先炸开、落定。落定那一刻 MOYIN 从中间浮现，
 * 同时登录卡片从下方滑入。整页只有这三件事在动，球体本身不参与位移。
 */
import { useCallback, useEffect, useRef, useState } from "react";

/** 与 useGraph 里呼吸的关键帧保持同步 */
const BREATHE_SECONDS = 3.9;
const COLLAPSE_PORTION = 0.59;
const EXPAND_SPLIT = 0.55;
const EXPAND_MS = BREATHE_SECONDS * 1000 * (1 - COLLAPSE_PORTION);
/** 冲到最大后开始回落；给它时间站住，再放字和卡片 */
const SETTLE_MS = EXPAND_MS * EXPAND_SPLIT + 60;

export type IntroPhase = "burst" | "settle" | "enter" | "ready";

/** 球心固定在屏幕正中，全程不变。 */
const CENTER_X = 0.5;

export function useLoginIntro(enabled: boolean) {
  const centerXRef = useRef(CENTER_X);
  const [phase, setPhase] = useState<IntroPhase>(enabled ? "burst" : "ready");
  const startedRef = useRef(false);
  const tokensRef = useRef<number[]>([]);

  const cleanup = useCallback(() => {
    tokensRef.current.forEach((id) => window.clearTimeout(id));
    tokensRef.current = [];
  }, []);

  const skipToReady = useCallback(() => {
    cleanup();
    setPhase("ready");
  }, [cleanup]);

  /** 图谱写好时调用：从扩散相位起播，落定后进入 enter。 */
  const start = useCallback((api: { triggerBreathe: (fromPhase?: number) => void }) => {
    if (!enabled || startedRef.current) return;
    startedRef.current = true;
    api.triggerBreathe(COLLAPSE_PORTION);
    tokensRef.current.push(
      window.setTimeout(() => setPhase("settle"), SETTLE_MS),
      // 落定即入场：字浮现与卡片上滑同时开始
      window.setTimeout(() => setPhase("enter"), SETTLE_MS + 260),
      window.setTimeout(() => setPhase("ready"), SETTLE_MS + 260 + 720),
    );
  }, [enabled]);

  useEffect(() => {
    if (!enabled) return;
    if (window.matchMedia("(prefers-reduced-motion: reduce)").matches) {
      skipToReady();
      return;
    }
    const skip = () => skipToReady();
    window.addEventListener("keydown", skip, { once: true });
    return () => {
      window.removeEventListener("keydown", skip);
      cleanup();
    };
  }, [enabled, skipToReady, cleanup]);

  return { centerXRef, phase, start, skipToReady };
}
