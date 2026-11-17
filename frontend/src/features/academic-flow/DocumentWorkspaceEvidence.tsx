import { DocumentWorkspaceButton } from "./DocumentWorkspaceButton";
import { useId, useRef, useState } from "react";
import { DocumentFormatIcon } from "./DocumentFormatIcon";
import { flowImportsApi, type FlowImport } from "./flowImportsApi";

const names: Record<string, string> = { form: "填写表单", file: "提交文件", announcement: "阅读通知", confirmation: "材料确认", branch: "选择分支", or_gate: "分支汇合" };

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
  const warnings = [...new Set([...(blocks.some(block => block.extractionMethod === "ocr") ? ["部分正文由本地 OCR 识别，请对照原文核对数字、日期和表格；识别结果不代替原文件。"] : []), ...(task.validation?.warnings ?? []), ...(task.analysis?.questions ?? []), ...(task.candidate?.questions ?? [])])];
  const errors = task.validation?.errors ?? [];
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
  const targets = new Set((task.candidate?.config?.edges ?? []).map(edge => (edge as { target?: string }).target));
  const roots = nodes.filter(node => !targets.has(node.id));
  const rootNotice = roots.length === 1 && roots[0].kind === "announcement" ? roots[0] : undefined;
  const notice = task.sourceNotice;
  return <section className="dw-review" aria-label="核对生成结果">
    <details className={`dw-issues${errors.length ? " has-errors" : ""}`} open={errors.length ? true : undefined}>
      <summary>{errors.length ? `${errors.length} 项校验问题` : "校验无阻塞"}{warnings.length ? ` · ${warnings.length} 项待人工核对` : ""}</summary>
      {errors.map((item, i) => <div className="dw-error" key={`e${i}`}><p>{item.message}</p><details><summary>技术位置</summary><code>{item.path}</code></details></div>)}
      {warnings.length ? <ul>{warnings.map((item, i) => <li key={i}>{item}</li>)}</ul> : <p>请继续对照原文核对业务要求。</p>}
    </details>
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
        <h3>业务节点</h3><ol className="dw-node-list">{nodes.filter(node => notice ? node.id !== notice.nodeId : task.flowId ? true : node !== rootNotice).map(node => <li key={node.id}><div className="dw-section-heading"><strong>{node.title}</strong><span className="dw-node-kind">{names[node.kind] ?? "业务节点"}</span></div>
          {task.candidate?.annotations?.filter(item => item.nodeId === node.id).map((item, index) => <div key={index}>
            {item.note ? <p>{item.note}</p> : null}{item.evidenceRefs.map(key => <DocumentWorkspaceButton icon="search" type="button" key={key} onClick={() => focus(key)}>查看依据{item.fieldId ? "（字段）" : ""}</DocumentWorkspaceButton>)}
            {!item.evidenceRefs.length ? <span className="dw-muted">需人工核对</span> : null}
          </div>)}
        </li>)}</ol>
        {task.analysis?.requirements?.length ? <details className="dw-requirements"><summary>查看业务要求</summary>{task.analysis.requirements.map(item => <article key={item.id}><p>{item.action}{item.role ? `（${item.role}）` : ""}</p>{item.evidenceRefs.map(key => <DocumentWorkspaceButton icon="search" type="button" key={key} onClick={() => focus(key)}>查看依据</DocumentWorkspaceButton>)}</article>)}</details> : null}
      </section>
    </div>
  </section>;
}
