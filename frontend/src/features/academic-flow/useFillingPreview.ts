import { useCallback, useEffect, useRef, useState } from "react";
import { ApiError, request } from "./api";
import type { AssistantSession, FillingPreview } from "./WorkAssistantContext";

const BATCH_SIZE = 20;
const FRESH_FOR_MS = 30_000;

export function useFillingPreview(session: AssistantSession | null, panelOpen: boolean) {
  const [pageState, setPageState] = useState({ key: "", page: 0 });
  const page = pageState.key === session?.key ? pageState.page : 0;
  const [revision, setRevision] = useState(0);
  const [snapshot, setSnapshot] = useState<{ key: string; data: FillingPreview; expiresAt: number } | null>(null);
  const [failure, setFailure] = useState<{ key: string; message: string } | null>(null);
  const [loadingKey, setLoadingKey] = useState("");
  const [expiredKey, setExpiredKey] = useState("");
  const sequence = useRef(0);
  const fieldIds = session?.textFieldIds.slice(page * BATCH_SIZE, (page + 1) * BATCH_SIZE) ?? [];
  const fieldsKey = JSON.stringify(fieldIds);
  const key = session ? `${session.key}:${page}:${revision}:${fieldsKey}` : "";
  const enabled = Boolean(session?.referenceEnabled && fieldIds.length && session.emptyFieldIds.length);
  const refresh = useCallback(() => { setSnapshot(null); setRevision((value) => value + 1); }, []);

  useEffect(() => {
    const current = ++sequence.current;
    setSnapshot(null);
    setFailure(null);
    setExpiredKey("");
    if (!enabled || !session || document.visibilityState === "hidden") { setLoadingKey(""); return; }
    const abort = new AbortController();
    setLoadingKey(key);
    const params = new URLSearchParams();
    for (const id of JSON.parse(fieldsKey) as string[]) params.append("fieldIds", id);
    const timeout = window.setTimeout(() => abort.abort(), 8_000);
    void request<FillingPreview>(`/api/workflow-runtime/node-instances/${encodeURIComponent(session.nodeInstanceId)}/filling-preview?${params}`, {
      signal: abort.signal, cache: "no-store",
    }).then((data) => {
      if (current !== sequence.current || abort.signal.aborted) return;
      if (data.instanceId !== session.instanceId || data.flowVersionId !== session.flowVersionId
        || data.nodeInstanceId !== session.nodeInstanceId || data.nodeKey !== session.nodeKey
        || data.attemptNo !== session.attemptNo) throw new Error("填写状态已变化，请刷新流程后重试");
      setSnapshot({ key, data, expiresAt: Date.now() + FRESH_FOR_MS });
    }).catch((reason: unknown) => {
      if (current !== sequence.current) return;
      setSnapshot(null);
      setFailure({ key, message: abort.signal.aborted ? "参考读取超时，请重试；仍可继续填写。"
        : reason instanceof ApiError && [401, 403, 404, 409].includes(reason.status)
          ? "当前参考无权访问或填写状态已变化，请刷新流程后重试。"
          : "参考暂时不可用，请重试；仍可继续填写。" });
    }).finally(() => {
      window.clearTimeout(timeout);
      if (current === sequence.current) setLoadingKey("");
    });
    return () => { ++sequence.current; abort.abort(); window.clearTimeout(timeout); };
    // Local input is intentionally absent: only context and bounded field IDs leave the form.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [enabled, key, fieldsKey]);

  useEffect(() => {
    if (!snapshot || snapshot.key !== key) return;
    const expire = () => { setExpiredKey(key); if (panelOpen && document.visibilityState !== "hidden") refresh(); };
    const timer = window.setTimeout(expire, Math.max(0, snapshot.expiresAt - Date.now()));
    return () => window.clearTimeout(timer);
  }, [snapshot, key, panelOpen, refresh]);

  useEffect(() => {
    if (!enabled) return;
    const revalidate = () => refresh();
    window.addEventListener("focus", revalidate);
    document.addEventListener("visibilitychange", revalidate);
    return () => { window.removeEventListener("focus", revalidate); document.removeEventListener("visibilitychange", revalidate); };
  }, [enabled, refresh]);

  useEffect(() => { if (panelOpen && expiredKey === key) refresh(); }, [panelOpen, expiredKey, key, refresh]);
  const stale = expiredKey === key || Boolean(snapshot?.key === key && snapshot.expiresAt <= Date.now());
  const data = snapshot?.key === key && !stale ? snapshot.data : null;
  return {
    data, stale, enabled, refresh, page, expiresAt: snapshot?.key === key ? snapshot.expiresAt : 0,
    loading: loadingKey === key && enabled,
    error: failure?.key === key ? failure.message : "",
    pageCount: Math.max(1, Math.ceil((session?.textFieldIds.length ?? 0) / BATCH_SIZE)),
    setPage: (value: number) => { if (session) setPageState({ key: session.key, page: value }); },
  };
}
