import { DocumentWorkspaceButton } from "./DocumentWorkspaceButton";
import { useState } from "react";
import teacherArtwork from "./teacherWorkArtwork.svg?raw";
import { DocumentFormatIcon } from "./DocumentFormatIcon";

const stages = ["读取正文", "分析要求", "生成节点", "校验流程"];

export function DocumentGenerationProgress({ stage, running, elapsed, documents }: {
  stage: number; running: boolean; elapsed: number; documents: Array<{ documentId: string; fileName: string }>;
}) {
  const [paused, setPaused] = useState(false);
  const minutes = Math.floor(elapsed / 60).toString().padStart(2, "0");
  const seconds = (elapsed % 60).toString().padStart(2, "0");
  return <section className="dw-generation" aria-label="生成进度">
    <div className="dw-generation-heading"><h2>生成草稿</h2><span className="dw-generation-time">本次已用 {minutes}:{seconds}</span></div>
    <ol className="dw-generation-stages" aria-label="处理阶段">{stages.map((name, index) => <li key={name}
      className={index === stage ? "is-current" : index < stage ? "is-complete" : ""} aria-current={index === stage ? "step" : undefined}>
      <span>{index + 1}</span><strong>{name}</strong><span className="dw-sr-only">{index < stage ? "已完成" : index === stage ? running ? "处理中" : "已暂停" : "未开始"}</span>
    </li>)}</ol>
    {/* Build-time trusted artwork only. Uploaded documents never enter this markup. */}
    <div className="dw-teacher-art" data-stage={stage + 1} data-paused={paused || !running}
      aria-hidden="true" dangerouslySetInnerHTML={{ __html: teacherArtwork }} />
    <h3 role="status">{running ? `正在${stages[stage]}` : "分析已暂停"}</h3>
    <ul className="dw-generation-files">{documents.map(doc => <li key={doc.documentId}><DocumentFormatIcon name={doc.fileName} /><span>{doc.fileName}</span></li>)}</ul>
    <div className="dw-generation-controls"><DocumentWorkspaceButton icon={paused ? "play" : "pause"} className="dw-quiet" type="button" aria-pressed={paused} onClick={() => setPaused(value => !value)}>{paused ? "恢复动画" : "暂停动画"}</DocumentWorkspaceButton></div>
  </section>;
}
