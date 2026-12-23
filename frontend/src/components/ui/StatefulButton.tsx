/**
 * 来源：beUI — button-stateful
 * https://beui.dev/components/motion/button/stateful
 * HY-MODIFIED：适配项目原生按钮和中文状态文本。
 */
import { Check, Loader2, X } from "lucide-react";
import { AnimatePresence, motion, useReducedMotion } from "motion/react";
import { useLayoutEffect, useRef, useState, type ComponentPropsWithRef } from "react";
import "./statefulButton.css";

export type ButtonState = "idle" | "loading" | "success" | "error";

const icons = { loading: Loader2, success: Check, error: X };
const spring = { type: "spring", stiffness: 360, damping: 28 } as const;

type Props = Omit<ComponentPropsWithRef<"button">, "children"> & {
  children: string;
  state: ButtonState;
  labels: Record<Exclude<ButtonState, "idle">, string>;
};

export function StatefulButton({ className, children, state, labels, disabled, ...props }: Props) {
  const reduce = useReducedMotion();
  const label = state === "idle" ? children : labels[state];
  const Icon = state === "idle" ? null : icons[state];
  const measureRef = useRef<HTMLSpanElement>(null);
  const [width, setWidth] = useState<number>();
  useLayoutEffect(() => {
    const element = measureRef.current;
    if (!element) return;
    const measure = () => setWidth(element.getBoundingClientRect().width);
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(element);
    return () => observer.disconnect();
  }, [label]);

  return (
    <button
      type="button"
      {...props}
      className={["runtime-stateful-button", className].filter(Boolean).join(" ")}
      disabled={disabled || state === "loading"}
      aria-busy={state === "loading"}
      aria-label={label}
      data-state={state}
    >
      <span aria-hidden="true" className="runtime-stateful-content">
        <AnimatePresence initial={false}>
          {Icon && (
            <motion.span
              key={state}
              className="runtime-stateful-icon"
              initial={reduce ? { opacity: 0, width: 24 } : { opacity: 0, width: 0, scale: 0.7, filter: "blur(6px)" }}
              animate={{ opacity: 1, width: 24, scale: 1, filter: "blur(0px)" }}
              exit={reduce ? { opacity: 0, width: 24 } : { opacity: 0, width: 0, scale: 0.7, filter: "blur(6px)" }}
              transition={reduce ? { duration: 0 } : spring}
            >
              <Icon size={16} className={state === "loading" && !reduce ? "runtime-stateful-spinner" : undefined} />
            </motion.span>
          )}
        </AnimatePresence>
        <motion.span className="runtime-stateful-text" initial={false} animate={{ width }} transition={reduce ? { duration: 0 } : spring}>
          <span className="runtime-stateful-measure" ref={measureRef}>
            {Array.from(label).map((letter, index) => <span key={index} className="inline-block whitespace-pre">{letter}</span>)}
          </span>
          <AnimatePresence initial={false}>
            <motion.span key={`${state}-${label}`} className="runtime-stateful-label" initial="initial" animate="animate" exit="exit">
              {Array.from(label).map((letter, index) => (
                <motion.span
                  key={index}
                  className="inline-block whitespace-pre"
                  variants={{
                    initial: reduce ? { opacity: 0 } : { opacity: 0, y: "105%", filter: "blur(6px)" },
                    animate: { opacity: 1, y: 0, filter: "blur(0px)" },
                    exit: reduce ? { opacity: 0 } : { opacity: 0, y: "-105%", filter: "blur(6px)" },
                  }}
                  transition={reduce ? { duration: 0 } : { ...spring, delay: index * 0.025 }}
                >
                  {letter}
                </motion.span>
              ))}
            </motion.span>
          </AnimatePresence>
        </motion.span>
      </span>
      <span className="sr-only" role="status" aria-live="polite">{label}</span>
    </button>
  );
}
