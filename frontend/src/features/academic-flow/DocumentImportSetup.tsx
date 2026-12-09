import { DocumentWorkspaceButton, DocumentWorkspaceIcon } from "./DocumentWorkspaceButton";
import { useId, useRef, useState } from "react";
import { DocumentFormatIcon } from "./DocumentFormatIcon";
import type { ModelCard } from "../admin/modelCardsApi";

export function DocumentImportSetup({ files, onFiles, cards, cardId, onCard, disabled, reason, onRefresh, loading }: {
  files: File[]; onFiles: (files: File[]) => void; cards: ModelCard[]; cardId: string;
  onCard: (id: string) => void; disabled: boolean; reason: string; onRefresh: () => void; loading: boolean;
}) {
  const input = useRef<HTMLInputElement>(null);
  const id = useId();
  const [dragging, setDragging] = useState(false);
  const [error, setError] = useState("");
  const choose = (added: File[]) => {
    if (disabled) return;
    const next = [...files];
    for (const file of added) {
      if (!next.some(item => item.name === file.name && item.size === file.size && item.lastModified === file.lastModified)) next.push(file);
    }
    if (next.length > 3) return setError("每次最多选择 3 份文档，请移除后重选。");
    if (next.some(file => !/\.(docx|pdf)$/i.test(file.name) || file.size === 0)) return setError("请选择非空的 DOCX 或 PDF 文件。");
    if (next.reduce((sum, file) => sum + file.size, 0) > 50 * 1024 * 1024) return setError("文档合计不能超过 50 MiB。");
    onFiles(next); setError("");
  };
  return <div className="dw-setup">
    <section aria-labelledby={`${id}-files`}>
      <h2 id={`${id}-files`}>上传文档</h2>
      <div className={`dw-dropzone${dragging ? " is-dragging" : ""}`}
        onDragOver={event => { event.preventDefault(); if (!disabled) setDragging(true); }}
        onDragLeave={event => { if (!event.currentTarget.contains(event.relatedTarget as Node | null)) setDragging(false); }}
        onDrop={event => { event.preventDefault(); setDragging(false); choose(Array.from(event.dataTransfer.files)); }}>
        <svg viewBox="0 0 32 32" width="36" height="36" fill="none" stroke="currentColor" strokeWidth="1.5" aria-hidden="true"><path d="M9 3h10l6 6v20H7V3h2Zm10 0v7h6M11 17h10m-10 5h7" /></svg>
        <strong>将通知或业务文档拖到这里</strong>
        <DocumentWorkspaceButton icon="upload" className="primary-action" type="button" disabled={disabled} onClick={() => input.current?.click()}>选择文件</DocumentWorkspaceButton>
        <span>DOCX / PDF（含扫描件） · 1–3 份 · 合计不超过 50 MiB</span>
        <input ref={input} className="dw-file-input" type="file" multiple accept=".docx,.pdf" aria-label="选择生成流程的原始文档" disabled={disabled}
          onChange={event => { choose(Array.from(event.target.files ?? [])); event.target.value = ""; }} />
      </div>
      {error ? <p className="dw-error" role="alert">{error}</p> : null}
      {files.length ? <ul className="dw-files">{files.map((file, i) => <li key={`${file.name}-${i}`}>
        <div><strong className="dw-file-name" title={file.name}><DocumentFormatIcon name={file.name} />{file.name}</strong><span>{(file.size / 1024 / 1024).toFixed(2)} MiB</span></div>
        <DocumentWorkspaceButton icon="close" className="dw-quiet dw-remove-file" type="button" disabled={disabled} aria-label={`移除 ${file.name}`} onClick={() => { onFiles(files.filter((_, index) => index !== i)); setError(""); }}>移除</DocumentWorkspaceButton>
      </li>)}</ul> : null}
    </section>
    <section className="dw-model" aria-labelledby={`${id}-model`}>
      <div className="dw-section-heading"><h2 id={`${id}-model`}>生成模型</h2><div><a href="/admin/models" target="_blank" rel="noreferrer" className="dw-model-link"><DocumentWorkspaceIcon name="code" />管理模型卡</a><DocumentWorkspaceButton icon="refresh" pending={loading} type="button" disabled={disabled || loading} onClick={onRefresh}>刷新</DocumentWorkspaceButton></div></div>
      <label className="dw-sr-only" htmlFor={`${id}-select`}>选择你的模型卡</label>
      <select id={`${id}-select`} value={cardId} disabled={disabled || loading} onChange={event => onCard(event.target.value)}>
        <option value="">{loading ? "正在读取模型…" : "请选择可用模型"}</option>
        {cards.map(card => <option key={card.id} value={card.id} disabled={!card.hasApiKey || !card.model}>{card.name} · {card.model || "未配置模型"}{!card.hasApiKey ? "（未配置密钥）" : ""}</option>)}
      </select>
      {!loading && !cards.some(card => card.hasApiKey && card.model) ? <p className="dw-warning">暂无可用模型卡，请先在模型管理中完善配置，再刷新。</p> : null}
    </section>
    <div className="dw-notice-preview"><strong>源文件随通知提供下载</strong><p>保存草稿时，全部原文将附在第一节点「阅读通知与下载原文」。发布后，流程内的学生可下载。</p></div>
    {reason ? <p className="dw-sr-only" id="dw-start-reason">{reason}</p> : null}
  </div>;
}
