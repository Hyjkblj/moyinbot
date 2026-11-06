import { useRef, useState } from "react";
import { flowImportsApi, type FlowImport } from "./flowImportsApi";
import "./documentFlowImport.css";

export function ImportEvidence({ task, resolveDocument }: {
  task: FlowImport; resolveDocument?: (documentId: string) => Promise<{ url: string }>;
}) {
  const [selectedBlock, setSelectedBlock] = useState<string | null>(null);
  const blockRefs = useRef(new Map<string, HTMLElement>());
  const blocks = task.extraction?.blocks ?? [];
  const warnings = [...new Set([
    ...(task.validation?.warnings ?? []), ...(task.analysis?.questions ?? []), ...(task.candidate?.questions ?? []),
  ])];
  const focus = (id: string) => {
    setSelectedBlock(id);
    blockRefs.current.get(id)?.scrollIntoView({ block: "center", behavior: "smooth" });
  };
  return <div className="document-import-evidence">
    <section aria-label="原文证据" className="document-import-source">
      <h3>原文证据</h3>
      <div className="document-import-documents">{task.documents.map((document) => <button type="button" key={document.documentId} onClick={() => {
        const win = window.open("", "_blank");
        if (!win) return;
        win.opener = null;
        (resolveDocument ? resolveDocument(document.documentId) : flowImportsApi.document(task.id, document.documentId)).then(({ url }) => { win.location.href = url; }).catch(() => {
          win.document.body.textContent = "原文读取失败，请关闭此页后重试。";
        });
      }}>{document.fileName} ↗</button>)}</div>
      <p className="document-import-hint">PDF 按页定位；Word 按正文块定位，不推测页码。</p>
      {blocks.map((block) => <article key={block.blockId} ref={(element) => {
        if (element) blockRefs.current.set(block.blockId, element);
        else blockRefs.current.delete(block.blockId);
      }} className={selectedBlock === block.blockId ? "is-selected" : ""}>
        <small>{task.documents.find((document) => document.documentId === block.documentId)?.fileName} · {block.page ? `第 ${block.page} 页` : block.locator}</small>
        <p>{block.text}</p>
      </article>)}
      {!blocks.length ? <p>解析完成后显示原文内容。</p> : null}
    </section>
    <section aria-label="业务分析与标注" className="document-import-analysis">
      <h3>{task.candidate?.title ?? task.analysis?.title ?? "业务分析"}</h3>
      <p>{task.analysis?.summary}</p>
      {task.analysis?.requirements?.map((requirement) => <article key={requirement.id}>
        <strong>{requirement.action}</strong>{requirement.role ? <p>角色：{requirement.role}</p> : null}
        <div>{requirement.evidenceRefs.map((id) => <button type="button" key={id} onClick={() => focus(id)}>查看依据</button>)}</div>
      </article>)}
      <h3>流程节点与来源标注</h3>
      {task.candidate?.config?.nodes?.map((node) => <article key={node.id}>
        <strong>{node.title}</strong><small> {node.kind}</small>
        {task.candidate?.annotations?.filter((annotation) => annotation.nodeId === node.id).map((annotation, index) => <div key={index}>
          <p>{annotation.fieldId ? `字段 ${annotation.fieldId} · ` : ""}置信度 {Math.round(annotation.confidence * 100)}% · {annotation.note}</p>
          {annotation.evidenceRefs.length ? annotation.evidenceRefs.map((id) => <button type="button" key={id} onClick={() => focus(id)}>查看原文</button>) : <small>无直接证据，需人工核对</small>}
        </div>)}
      </article>)}
      {warnings.length > 0 ? <div role="status" className="document-import-warnings"><strong>待人工核对</strong><ul>{warnings.map((warning, i) => <li key={i}>{warning}</li>)}</ul></div> : null}
      {task.validation?.errors?.map((error, i) => <p className="dialog-error" key={i}>{error.path}：{error.message}</p>)}
    </section>
  </div>;
}
