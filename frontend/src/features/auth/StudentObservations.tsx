import { useEffect, useRef, useState } from "react";
import { LearningPerformance } from "./LearningPerformance";
import { PersonalTimeline } from "./PersonalTimeline";
import { TaskPerformance } from "./TaskPerformance";
import { loadObservation, observationHeaders } from "./observationTypes";
import type { Observations, StudentObservationSection } from "./observationTypes";
import "./studentObservations.css";

export type { StudentObservationSection } from "./observationTypes";

export function StudentObservations({ accountId, activeSection, onOpenFlow, opening }: {
  accountId: string; activeSection: StudentObservationSection | null;
  onOpenFlow: (flowId: string) => void; opening: boolean;
}) {
  const [data, setData] = useState<Observations | null>(null);
  const [error, setError] = useState("");
  const [refresh, setRefresh] = useState(0);
  const [preferenceBusy, setPreferenceBusy] = useState(false);
  const generation = useRef(0);
  useEffect(() => {
    const controller = new AbortController();
    generation.current++;
    setData(null); setError(""); setPreferenceBusy(false);
    loadObservation<Observations>("/api/workspace/observations", controller.signal, accountId).then(setData)
      .catch(reason => { if (!controller.signal.aborted) setError(reason.message); });
    return () => { controller.abort(); generation.current++; };
  }, [accountId, refresh]);
  useEffect(() => {
    const recheck = () => { setData(null); setRefresh(value => value + 1); };
    window.addEventListener("focus", recheck);
    window.addEventListener("storage", recheck);
    return () => { window.removeEventListener("focus", recheck); window.removeEventListener("storage", recheck); };
  }, [accountId]);
  const updatePreference = async (enabled: boolean) => {
    if (preferenceBusy) return;
    const expected = generation.current;
    setPreferenceBusy(true); setError("");
    try {
      const response = await fetch("/api/workspace/observations/preferences", { method: "PUT", credentials: "include", cache: "no-store",
        headers: { "Content-Type": "application/json", ...observationHeaders(accountId) }, body: JSON.stringify({ enabled }) });
      if (!response.ok) throw new Error("设置未能保存，请重试。");
      if (expected === generation.current) { setData(null); setRefresh(value => value + 1); }
    } catch (reason) { if (expected === generation.current) setError(reason instanceof Error ? reason.message : "设置未能保存。"); }
    finally { if (expected === generation.current) setPreferenceBusy(false); }
  };
  return <div className="student-observations" hidden={activeSection === null}>
    {error ? <div className="insight-error" role="alert">{error}<button onClick={() => setRefresh(value => value + 1)}>重试</button></div> : null}
    {(["tasks", "learning", "timeline"] as const).map(section => <section key={section} className={`student-observation-panel${section !== "timeline" ? " insight-motion-panel" : ""}`} role="tabpanel" id={`student-panel-${section}`}
      aria-labelledby={`student-tab-${section}`} tabIndex={0} hidden={activeSection !== section}>
      {section === "timeline" ? <PersonalTimeline active={activeSection === "timeline"} accountId={accountId} onOpenFlow={onOpenFlow} opening={opening} />
        : !data ? !error ? <div className="insight-skeleton" role="status" aria-label="正在读取个人记录"><i /><i /><i /></div> : null
        : section === "tasks" ? <TaskPerformance flows={data.taskPerformance.flows} asOf={data.taskPerformance.asOf} onOpenFlow={onOpenFlow} opening={opening} />
        : <LearningPerformance learning={data.learningAnalysis} enabled={data.assessmentPreference.enabled} preferenceBusy={preferenceBusy} onToggle={enabled => void updatePreference(enabled)} onOpenFlow={onOpenFlow} opening={opening} />}
    </section>)}
  </div>;
}
