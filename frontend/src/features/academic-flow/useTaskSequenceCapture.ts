import { useEffect, useRef, useState } from "react";
import { randomUuid } from "../../utils/randomUuid";

type SequenceEvent = {
  eventId: string; eventType: string; occurredAt: string; timeBasis: string;
  context: { nodeInstanceId: string; flowInstanceId: string };
  payload: Record<string, unknown>; metadata: { streamId: string; localSeq: number };
};
type Pending = { nodeId: string; field: string; before: unknown; after: unknown; fieldId?: string; at: string };
type Queue = { version: 2; streamId: string; createdAt: number; nextSeq: number; events: SequenceEvent[] };
type Controller = {
  change: (nodeId: string, field: string, before: unknown, after: unknown, fieldId?: string) => void;
  validation: (nodeId: string, errors: Record<string, string>) => void;
  flush: () => void; composition: (active: boolean) => void;
};

/** Each page writes an independent stream; stable event IDs make retries safe. */
export function useTaskSequenceCapture(instanceId: string, preview: boolean) {
  const [captureNotice, setCaptureNotice] = useState("");
  const controller = useRef<Controller | null>(null);
  useEffect(() => {
    if (preview) return;
    let streamId: string;
    try { streamId = randomUuid(); }
    catch {
      setCaptureNotice("填写过程采集暂未就绪；正式暂存与提交仍可使用。");
      return;
    }
    let closed = false, composing = false, sending = false, sessionPending = false, sessionRejected = false;
    let subjectToken: string | null = null;
    let key: string | null = null;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const queue: Queue = { version: 2, streamId, createdAt: Date.now(), nextSeq: 1, events: [] };
    const pending = new Map<string, Pending>();
    const message = (value: string) => { if (!closed) setCaptureNotice(value); };
    const persist = () => {
      if (!key) return;
      try { localStorage.setItem(key, JSON.stringify(queue)); }
      catch { message("填写过程暂未保存到本机，请保持页面打开；正式暂存与提交仍可使用。"); }
    };
    const enqueue = (nodeId: string, eventType: string, payload: Record<string, unknown>, at = new Date().toISOString()) => {
      const localSeq = queue.nextSeq++;
      queue.events.push({ eventId: `${queue.streamId}:${localSeq}`, eventType, occurredAt: at,
        timeBasis: "client", context: { nodeInstanceId: nodeId, flowInstanceId: instanceId },
        payload, metadata: { streamId: queue.streamId, localSeq } });
    };
    const flush = (interrupted = false) => {
      if (timer) clearTimeout(timer);
      if (composing && !interrupted) return;
      for (const item of pending.values()) enqueue(item.nodeId, "task.field.changed", {
        field: item.field, fieldId: item.fieldId ?? null, before: item.before ?? null,
        after: item.after ?? null, compositionInterrupted: interrupted && composing,
      }, item.at);
      pending.clear(); persist();
    };
    const post = async (events: unknown[]) => {
      const response = await fetch("/api/workflow-runtime/sequence-events", { method: "POST", credentials: "include",
        headers: { "Content-Type": "application/json" }, body: JSON.stringify({ subjectToken, events }) });
      if (!response.ok) {
        // Never obtain a new identity for an old stream.
        if ([401, 403, 409].includes(response.status)) subjectToken = null;
        throw new Error("填写过程等待重传；正式暂存与提交仍可使用。");
      }
      return response.json() as Promise<{ accepted: string[]; duplicates: string[] }>;
    };
    const sendEvent = async (event: SequenceEvent) => {
      const serialized = JSON.stringify(event);
      if (new Blob([serialized]).size < 700_000) {
        const result = await post([event]);
        if (![...result.accepted, ...result.duplicates].includes(event.eventId)) throw new Error("填写过程尚未收到保存确认。");
        return;
      }
      if (!globalThis.crypto?.subtle) {
        throw new Error("大段填写过程暂未同步，完整同步需要 HTTPS；正式暂存与提交仍可使用。");
      }
      const hash = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(serialized));
      const contentHash = Array.from(new Uint8Array(hash), value => value.toString(16).padStart(2, "0")).join("");
      const pieces: string[] = [];
      for (let offset = 0; offset < serialized.length;) {
        let end = Math.min(offset + 60_000, serialized.length);
        const last = serialized.charCodeAt(end - 1);
        if (end < serialized.length && last >= 0xd800 && last <= 0xdbff) end--;
        pieces.push(serialized.slice(offset, end)); offset = end;
      }
      for (let index = 0; index < pieces.length; index++) {
        const eventId = `${event.eventId}:fragment:${index}`;
        const result = await post([{ eventId, eventType: "archive.fragment", occurredAt: event.occurredAt,
          context: event.context, payload: { fragmentId: event.eventId, index, total: pieces.length, contentHash, data: pieces[index] } }]);
        if (![...result.accepted, ...result.duplicates].includes(eventId)) throw new Error("填写过程分片尚未收到保存确认。");
      }
    };
    const deliver = async () => {
      if (closed || !subjectToken || !key || sending) return;
      sending = true;
      try {
        const prefix = `moyin-task-sequence-v2:${subjectToken}:${instanceId}:`;
        const keys = Array.from({ length: localStorage.length }, (_, i) => localStorage.key(i)).filter((item): item is string => Boolean(item?.startsWith(prefix)));
        for (const savedKey of keys) {
          if (closed || !subjectToken) break;
          const original = savedKey === key ? null : localStorage.getItem(savedKey);
          const saved: Queue = savedKey === key ? queue : JSON.parse(original || "null");
          if (!saved || saved.version !== 2 || !Array.isArray(saved.events)) continue;
          if (savedKey !== key && saved.createdAt && Date.now() - saved.createdAt > 7 * 86400_000) {
            if (localStorage.getItem(savedKey) === original) localStorage.removeItem(savedKey);
            continue;
          }
          const sent = savedKey === key ? saved.events.slice(0, 30) : saved.events;
          for (const event of sent) await sendEvent(event);
          const ids = new Set(sent.map(event => event.eventId));
          if (savedKey === key) {
            queue.events = queue.events.filter(event => !ids.has(event.eventId)); persist();
          } else if (localStorage.getItem(savedKey) === original && sent.length === saved.events.length) {
            localStorage.removeItem(savedKey);
          }
        }
        message("");
      } catch (error) { message(error instanceof Error ? error.message : "填写过程等待重传。"); }
      finally { sending = false; }
    };
    const active: Controller = {
      change(nodeId, field, before, after, fieldId) {
        const fieldKey = `${nodeId}:${field}`;
        const old = pending.get(fieldKey);
        pending.set(fieldKey, { nodeId, field, before: old ? old.before : structuredClone(before),
          after: structuredClone(after), fieldId, at: new Date().toISOString() });
        if (typeof after !== "string" && !composing) { flush(); void deliver(); }
        else { if (timer) clearTimeout(timer); timer = setTimeout(() => { flush(); void deliver(); }, 800); }
      },
      validation(nodeId, errors) { flush(); enqueue(nodeId, "task.validation.failed", { errors }); persist(); void deliver(); },
      flush() { flush(); void deliver(); },
      composition(value) { composing = value; if (!value) { flush(); void deliver(); } },
    };
    controller.current = active;
    const initialize = async () => {
      if (closed || subjectToken || key || sessionPending || sessionRejected) return;
      sessionPending = true;
      try {
        const response = await fetch(`/api/workflow-runtime/sequence-session?instance_id=${encodeURIComponent(instanceId)}`, { credentials: "include", cache: "no-store" });
        if (!response.ok) {
          if (response.status < 500) sessionRejected = true;
          throw new Error("填写过程采集暂未就绪；正式暂存与提交仍可使用。");
        }
        const session = await response.json() as { subjectToken: string };
        if (closed) return;
        subjectToken = session.subjectToken;
        key = `moyin-task-sequence-v2:${subjectToken}:${instanceId}:${queue.streamId}`;
        flush(); void deliver();
      } catch (error) { message(error instanceof Error ? error.message : "填写过程采集等待重试。"); }
      finally { sessionPending = false; }
    };
    void initialize();
    const interval = setInterval(() => { void initialize(); flush(); void deliver(); }, 5000);
    const hidden = () => { if (document.visibilityState === "hidden") { flush(true); void deliver(); } };
    const pagehide = () => flush(true);
    document.addEventListener("visibilitychange", hidden);
    window.addEventListener("online", active.flush);
    window.addEventListener("pagehide", pagehide);
    return () => {
      flush(true); closed = true;
      if (controller.current === active) controller.current = null;
      clearInterval(interval); if (timer) clearTimeout(timer);
      document.removeEventListener("visibilitychange", hidden);
      window.removeEventListener("online", active.flush);
      window.removeEventListener("pagehide", pagehide);
    };
  }, [instanceId, preview]);
  return { captureNotice,
    change: (nodeId: string, field: string, before: unknown, after: unknown, fieldId?: string) => controller.current?.change(nodeId, field, before, after, fieldId),
    validation: (nodeId: string, errors: Record<string, string>) => controller.current?.validation(nodeId, errors),
    flush: () => controller.current?.flush(),
    onCompositionStart: () => controller.current?.composition(true),
    onCompositionEnd: () => controller.current?.composition(false) };
}
