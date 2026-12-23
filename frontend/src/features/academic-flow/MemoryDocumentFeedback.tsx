import { memoryAuditLabels, type MemoryAuditField } from "./runtimeTypes";

export function MemoryDocumentFeedback({ audit }: { audit: MemoryAuditField[] }) {
  const conflicts = audit.filter(item => item.status === "conflict" && item.locator.format !== "xlsx");
  if (!conflicts.length) return null;
  return <section aria-label="文档内容核对" className="runtime-memory-file-sources">
    <h3>文档内容核对</h3>
    <p>以下内容与已有记录存在差异，请修改后重新提交，或核实后确认本次内容。</p>
    <ul>{conflicts.map(item => {
      const loc = item.locator;
      const position = [
        loc.sheet && `工作表 ${loc.sheet}`, loc.cell,
        loc.page && `第 ${loc.page} 页`,
        loc.block && `第 ${loc.block} 段`,
        loc.line && `第 ${loc.line} 行`,
        loc.row && `表格第 ${loc.row} 行`,
        loc.column && `第 ${loc.column} 列`,
        loc.textStart !== undefined && `字符 ${loc.textStart + 1}–${loc.textEnd}`,
      ].filter(Boolean).join(" · ");
      return <li key={JSON.stringify(loc)}>
        <strong>{item.label || "文档片段"}</strong>{" "}
        <span className="runtime-memory-fill-tag memory-audit-tag conflict">{memoryAuditLabels[item.status]}</span>
        <small>{position}</small>
        {item.excerpt ? <blockquote style={{whiteSpace: "pre-wrap", overflowWrap: "anywhere"}}>{item.excerpt}</blockquote> : null}
      </li>;
    })}</ul>
  </section>;
}
