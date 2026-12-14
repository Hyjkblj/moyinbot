import { useCallback, useEffect, useRef, useState } from "react";

export type IntroPhase = "burst" | "enter" | "ready";
type GraphIntroApi = {
  triggerBreathe: (fromPhase?: number, onSettled?: () => void) => void;
};

// Begin at maximum expansion, then converge to the default sphere size.
const WIDEST_PHASE = 0.59 + (1 - 0.59) * 0.55;

export function useLoginIntro(enabled: boolean) {
  const [phase, setPhase] = useState<IntroPhase>(enabled ? "burst" : "ready");
  const centerXRef = useRef(0.5);
  const activeRef = useRef(false);
  const timerRef = useRef<number | undefined>(undefined);
  const startedRef = useRef(false);

  useEffect(() => {
    activeRef.current = true;
    return () => {
      activeRef.current = false;
      window.clearTimeout(timerRef.current);
    };
  }, []);

  const start = useCallback((api: GraphIntroApi) => {
    if (!enabled || startedRef.current) return;
    startedRef.current = true;
    if (window.matchMedia("(prefers-reduced-motion: reduce)").matches) {
      setPhase("ready");
      return;
    }
    api.triggerBreathe(WIDEST_PHASE, () => {
      if (!activeRef.current) return;
      setPhase("enter");
      timerRef.current = window.setTimeout(() => {
        if (activeRef.current) setPhase("ready");
      }, 900);
    });
  }, [enabled]);

  return { centerXRef, phase, start };
}
