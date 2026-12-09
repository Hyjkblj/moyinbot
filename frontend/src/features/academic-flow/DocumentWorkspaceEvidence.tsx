import { DocumentWorkspaceButton } from "./DocumentWorkspaceButton";
import { useId, useRef, useState } from "react";
import { DocumentFormatIcon } from "./DocumentFormatIcon";
import { getDocumentReviewDetails } from "./documentFlowEvidence";
import { flowImportsApi, type FlowImport } from "./flowImportsApi";

const names: Record<string, string> = { form: "填写表单", file: "提交文件", announcement: "阅读通知", confirmation: "材料确认", branch: "选择分支", or_gate: "分支汇合" };
type CandidateNode = NonNullable<NonNullable<FlowImport["candidate"]>["config"]>["nodes"][number];

function routeNodes(nodes: CandidateNode[], edges: Array<{ source: string; target: string }>) {
  const order = new Map(nodes.map((node, index) => [node.id, index]));
  const incoming = new Map(nodes.map(node => [node.id, 0]));
  const outgoing = new Map(nodes.map(node => [node.id, [] as string[]]));
  for (const edge of edges) {
    if (!incoming.has(edge.source) || !incoming.has(edge.target)) continue;
    incoming.set(edge.target, (incoming.get(edge.target) ?? 0) + 1);
    outgoing.get(edge.source)?.push(edge.target);
  }
  const pending = nodes.filter(node => incoming.get(node.id) === 0);
  const result: CandidateNode[] = [];
  while (pending.length) {
    pending.sort((left, right) => (order.get(left.id) ?? 0) - (order.get(right.id) ?? 0));
    const node = pending.shift()!;
    result.push(node);
    for (const next of outgoing.get(node.id) ?? []) {
      const remaining = (incoming.get(next) ?? 0) - 1;
      incoming.set(next, remaining);
      if (remaining === 0) {
        const match = nodes.find(candidate => candidate.id === next);
        if (match) pending.push(match);
      }
    }
  }
  return result.length === nodes.length ? result : nodes;
}

export function DocumentWorkspaceEvidence({ task, resolveDocument }: {
  task: FlowImport; resolveDocument?: (id: string) => Promise<{ url: string }>;
}) {
  const id = useId();
  const [tab, setTab] = useState<"result" | "source">("result");
  const [documentId, setDocumentId] = useState("");
  const [query, setQuery] = useState("");
  const [selected, setSelected] = useState("");
  const [error, setError] = useState("");
  const refs = useRef(new Map<string, HTMLElement>());
  const blocks = task.extraction?.blocks ?? [];
  const { planById, blocking, warnings } = getDocumentReviewDetails(task);
  const errors = task.validation?.errors ?? [];
  const issueCount = errors.length + blocking.length;
  const focus = (key: string) => {
    const block = blocks.find(item => item.blockId === key);
    if (!block) return;
    setDocumentId(block.documentId); setQuery(""); setSelected(key); setTab("source");
    requestAnimationFrame(() => { refs.current.get(key)?.scrollIntoView({ block: "center" }); refs.current.get(key)?.focus({ preventScroll: true }); });
  };
  const open = async (key: string) => {
    const win = window.open("", "_blank");
    if (!win) { setError("浏览器阻止了打开原文，请允许弹出窗口后重试。"); return; }
    win.opener = null;
    try {
      const { url } = await (resolveDocument ? resolveDocument(key) : flowImportsApi.document(task.id, key));
      win.location.href = url;
    } catch { win.close(); setError("原文读取失败，请检查登录状态后重试。"); }
  };
  const nodes = task.candidate?.config?.nodes ?? [];
  const edges = task.candidate?.config?.edges ?? [];
  const nodeTitles = new Map(nodes.map(node => [node.id, node.title]));
  const targets = new Set(edges.map(edge => edge.target));
  const roots = nodes.filter(node => !targets.has(node.id));
  const rootNotice = roots.length === 1 && roots[0].kind === "announcement" ? roots[0] : undefined;
  const notice = task.sourceNotice;
  const route = routeNodes(nodes, edges);
  const routeBusinessNodes = route.filter(node => notice ? node.id !== notice.nodeId
    : task.flowId ? true : node !== rootNotice);
  const parents = new Map<string, string[]>();
  for (const edge of edges) {
    if (rootNotice && edge.source === rootNotice.id) continue;
    parents.set(edge.target, [...(parents.get(edge.target) ?? []), edge.source]);
  }
  return <section className="dw-review" aria-label="核对生成结果">
    {(issueCount > 0 || warnings.length > 0) ? <details className={`dw-issues${issueCount ? " has-errors" : ""}`} open={issueCount > 0 || undefined}>
      <summary>{[errors.length ? `${errors.length} 项草稿校验问题` : "",
        blocking.length ? `${blocking.length} 项发布阻断` : "",
        warnings.length ? `${warnings.length} 项待人工核对` : ""].filter(Boolean).join(" · ")}</summary>
      {errors.map((item, i) => <div className="dw-error" key={`e${i}`}><p>{item.message}</p><details><summary>技术位置</summary><code>{item.path}</code></details></div>)}
      {blocking.length > 0 ? <section aria-label="发布阻断">
        <h3>发布阻断</h3>
        <ul>{blocking.map((issue, index) => <li key={`${issue.code}-${index}`}>
          {issue.titles.length > 0 ? <strong>{issue.titles.join("、")}</strong> : null}
          <p>{issue.message}</p>
          {issue.details.map((detail, i) => <p key={i}>{detail}</p>)}
          {issue.evidenceRefs.map(key => <DocumentWorkspaceButton icon="search" type="button" key={key} onClick={() => focus(key)}>查看依据</DocumentWorkspaceButton>)}
        </li>)}</ul>
      </section> : null}
      {warnings.length > 0 ? <section aria-label="待人工核对"><h3>待人工核对</h3><ul>{warnings.map((item, i) => <li key={i}>{item}</li>)}</ul></section> : null}
    </details> : null}
    <div className="dw-evidence-tabs" role="group" aria-label="核对视图"><DocumentWorkspaceButton icon="flow" type="button" aria-pressed={tab === "result"} onClick={() => setTab("result")}>流程结果</DocumentWorkspaceButton><DocumentWorkspaceButton icon="file" type="button" aria-pressed={tab === "source"} onClick={() => setTab("source")}>原文依据</DocumentWorkspaceButton></div>
    <div className="dw-evidence-grid" data-tab={tab}>
      <section className="dw-source" aria-labelledby={`${id}-source`}>
        <h2 id={`${id}-source`}>原文依据</h2>
        <label htmlFor={`${id}-document`}>选择文档</label><select id={`${id}-document`} value={documentId} onChange={event => setDocumentId(event.target.value)}><option value="">全部文档</option>{task.documents.map(doc => <option value={doc.documentId} key={doc.documentId}>{doc.fileName}</option>)}</select>
        <label htmlFor={`${id}-search`}>搜索正文</label><input id={`${id}-search`} type="search" value={query} onChange={event => setQuery(event.target.value)} placeholder="输入原文关键词" />
        <div className="dw-originals">{task.documents.map(doc => <DocumentWorkspaceButton type="button" key={doc.documentId} onClick={() => void open(doc.documentId)}><DocumentFormatIcon name={doc.fileName} />{doc.fileName}</DocumentWorkspaceButton>)}</div>
        {error ? <p role="alert" className="dw-error">{error}</p> : null}
        <div className="dw-source-blocks">{blocks.filter(block => (!documentId || block.documentId === documentId) && (!query || block.text.toLocaleLowerCase().includes(query.toLocaleLowerCase()))).map(block => <article tabIndex={-1} key={block.blockId} className={selected === block.blockId ? "is-selected" : ""} ref={element => { if (element) refs.current.set(block.blockId, element); else refs.current.delete(block.blockId); }}>
          <span className="dw-muted dw-file-name"><DocumentFormatIcon name={task.documents.find(doc => doc.documentId === block.documentId)?.fileName ?? ""} />{task.documents.find(doc => doc.documentId === block.documentId)?.fileName} · {block.page ? `第 ${block.page} 页` : block.locator || "正文块"}{block.extractionMethod === "ocr" ? ` · OCR${block.confidence !== undefined && block.confidence < .85 ? " · 请重点核对" : ""}` : ""}</span><p>{block.text}</p>
        </article>)}{!blocks.filter(block => (!documentId || block.documentId === documentId) && (!query || block.text.toLocaleLowerCase().includes(query.toLocaleLowerCase()))).length ? <p className="dw-muted">没有匹配的正文。</p> : null}</div>
      </section>
      <section className="dw-results" aria-labelledby={`${id}-result`}>
        <h2 id={`${id}-result`}>{task.candidate?.title || task.analysis?.title || "流程概览"}</h2><p>{task.analysis?.summary}</p>
        {(notice || !task.flowId) ? <section className="dw-first-notice"><h3>第一节点 · 阅读通知与下载原文</h3>
          <p>{notice ? "以下原文已保存为首通知节点的附件。" : "保存草稿时将自动关联以下原文；其后接续业务节点。"}</p>
          <ul>{(notice?.files ?? task.documents.map(doc => ({ fileName: doc.fileName, sizeBytes: doc.sizeBytes }))).map((doc, i) => <li key={i}><span className="dw-file-name"><DocumentFormatIcon name={doc.fileName} />{doc.fileName}</span><span>{(doc.sizeBytes / 1024 / 1024).toFixed(2)} MiB</span></li>)}</ul>
        </section> : null}
        {rootNotice && !task.flowId ? <details className="dw-requirements"><summary>首通知的生成内容与依据</summary><p>{rootNotice.title}</p>{task.candidate?.annotations?.filter(item => item.nodeId === rootNotice.id).map((item, i) => <div key={i}><p>{item.note}</p>{item.evidenceRefs.map(key => <DocumentWorkspaceButton icon="search" type="button" key={key} onClick={() => focus(key)}>查看依据</DocumentWorkspaceButton>)}</div>)}</details> : null}
        <h3>学生实际操作</h3><ol className="dw-node-list">{routeBusinessNodes.map(node => <li key={node.id}><div className="dw-section-heading"><strong>{node.title}</strong><span className="dw-node-kind">{names[node.kind] ?? "业务节点"}</span></div>
          {node.requirement ? <p>{node.requirement}</p> : null}
          {parents.get(node.id)?.length ? <small>前置完成：{[...new Set(parents.get(node.id))].map(key => nodeTitles.get(key) ?? key).join("、")}</small>
            : <small>阅读首通知后开放</small>}
          {node.deadlineAt && node.kind !== "branch" && node.kind !== "or_gate" ? <p>截止时间 <time dateTime={node.deadlineAt}>{new Date(node.deadlineAt).toLocaleString("zh-CN")}</time></p> : null}
          {node.kind === "form" && node.infoFields?.length ? <ul>{node.infoFields.map(field =>
            <li key={field.id}>{field.label}{field.required ? "（必填）" : "（选填）"}</li>)}</ul> : null}
          {node.kind === "file" ? <small>文件格式：{node.fileExtensions?.replace(/,/g, "、").toUpperCase() || "待确认"} · {node.manualReview || node.fileReviewSteps?.some(step =>
            (typeof step === "string" ? step : step.kind) === "manual") ? "发布教师审核" : "按流程审核配置处理"}</small> : null}
          {node.kind === "branch" && node.branches?.length ? <ul>{node.branches.map(branch => {
            const destinations = edges.filter(edge => edge.source === node.id && edge.sourcePort === `branch:${branch.id}`);
            return <li key={branch.id}>{branch.label}{destinations.length ? ` → ${destinations.map(edge => nodeTitles.get(edge.target) ?? edge.target).join("、")}` : ""}</li>;
          })}</ul> : null}
          {task.candidate?.annotations?.filter(item => item.nodeId === node.id).map((item, index) => <div key={index}>
            {item.note ? <p>{item.note}</p> : null}{item.evidenceRefs.map(key => <DocumentWorkspaceButton icon="search" type="button" key={key} onClick={() => focus(key)}>查看依据{item.fieldId ? "（字段）" : ""}</DocumentWorkspaceButton>)}
            {!item.evidenceRefs.length ? <span className="dw-muted">需人工核对</span> : null}
          </div>)}
        </li>)}</ol>
        {task.analysis?.requirements?.length ? <details className="dw-requirements"><summary>查看业务要求</summary>{task.analysis.requirements.map(item => {
          const requirement = planById.get(item.id);
          return <article key={item.id}><p>{requirement?.title ?? item.action}{!requirement && item.role ? `（${item.role}）` : ""}</p>
            {requirement?.deadlineText ? <p>原文截止要求 {requirement.deadlineText}</p> : null}
            {item.evidenceRefs.map(key => <DocumentWorkspaceButton icon="search" type="button" key={key} onClick={() => focus(key)}>查看依据</DocumentWorkspaceButton>)}
          </article>;
        })}</details> : null}
      </section>
    </div>
  </section>;
}
