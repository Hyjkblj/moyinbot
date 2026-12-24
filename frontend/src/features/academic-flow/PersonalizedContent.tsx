import { useEffect, useState } from "react";
import { request } from "./api";
import { AnnouncementMarkdown } from "./AnnouncementMarkdown";

type ContentResponse = {
  status: string;
  personalization?: string;
  content: { nodes: { kind: "markdown" | "text"; text: string }[] };
};

// Encode variable values as literal text, never executable Markdown or HTML.
function literal(value: string) {
  return Array.from(value, (char) => `&#${char.codePointAt(0)};`).join("");
}

export function PersonalizedContent({ instanceId, target = "_flow" }: { instanceId: string; target?: string }) {
  const identity = `${instanceId}:${target}`;
  const [result, setResult] = useState<{ identity: string; data?: ContentResponse; failed?: boolean }>();
  const [retry, setRetry] = useState(0);
  useEffect(() => {
    let active = true;
    let timer: ReturnType<typeof setTimeout>;
    const controller = new AbortController();
    let failures = 0;
    let requestRetry = retry > 0;
    async function load() {
      if (document.hidden) { timer = setTimeout(() => void load(), 5000); return; }
      try {
        const data = await request<ContentResponse>(`/api/workflow-runtime/flow-instances/${encodeURIComponent(instanceId)}/content?target=${encodeURIComponent(target)}&retry=${requestRetry}`, { cache: "no-store", signal: controller.signal });
        requestRetry = false;
        if (!active) return;
        failures = 0;
        setResult({ identity, data });
        // Keep ready results fresh after memory corrections or source revocation.
        if (data.status !== "failed" && data.status !== "fallback") timer = setTimeout(() => void load(), ["ready", "partial"].includes(data.status) ? 30000 : 3000);
      } catch {
        if (!active) return;
        setResult({ identity, failed: true });
        if (++failures < 3) timer = setTimeout(() => void load(), 5000);
      }
    }
    void load();
    return () => { active = false; controller.abort(); clearTimeout(timer); };
  }, [identity, instanceId, target, retry]);
  const current = result?.identity === identity ? result : undefined;
  if (current?.failed || current?.data?.status === "failed") return <div role="status">个性化内容暂不可用。<button type="button" onClick={() => { setResult(undefined); setRetry((value) => value + 1); }}>重试</button></div>;
  if (!current?.data || !["ready", "partial", "fallback"].includes(current.data.status)) return <p role="status">正在准备个性化内容…</p>;
  const source = current.data.content.nodes.map((node) => node.kind === "text" ? literal(node.text) : node.text).join("");
  return <>
    {current.data.status === "fallback"
      ? <p role="status">当前账号没有学生记忆，以下为模板默认内容。</p>
      : null}
    <AnnouncementMarkdown instanceId={instanceId} nodeId={target}>{source}</AnnouncementMarkdown>
  </>;
}
