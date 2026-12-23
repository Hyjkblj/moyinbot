import { memoryAuditLabels, type ExcelMemoryState, type MemoryAuditField } from "./runtimeTypes";

const userAuditLabels: Record<string, string> = {
  ...memoryAuditLabels,
  no_comparable: "暂无历史记录可核对",
  unaligned: "暂未识别对应内容",
};

type FillHeaders = NonNullable<NonNullable<ExcelMemoryState["copy"]>["memoryHeaders"]>;

export function MemoryWorkbookHeaders({ fill, audit, downloadHref }: {
  fill: FillHeaders;
  audit: MemoryAuditField[];
  downloadHref: string;
}) {
  const groups = new Map<string, MemoryAuditField[]>();
  for (const item of audit) {
    if (item.status !== "conflict") continue;
    const { sheet, headerCell, cell } = item.locator;
    if (!sheet || !cell) continue;
    const key = JSON.stringify([sheet, headerCell ?? cell]);
    const group = groups.get(key);
    if (group) group.push(item);
    else groups.set(key, [item]);
  }
  if (!groups.size) return null;
  const total = groups.size;
  return (
    <section aria-label="填写内容核对" className="runtime-memory-file-sources">
      <div className="runtime-memory-file-sources-heading">
        <div>
          <h3>填写内容核对</h3>
          <p>发现 {total} 项需要处理</p>
        </div>
        <span className="runtime-memory-file-sources-badge">提交已保存</span>
      </div>
      {groups.size ? <ul>
        {[...groups].map(([key, fields]) => {
          const first = fields[0];
          const conflicts = new Set(fields.filter((item) => item.status === "conflict").map((item) => item.locator.cell)).size;
          const statuses = new Set(fields.map((item) => item.status));
          const label = conflicts ? `待确认 ${conflicts} 项`
            : statuses.size === 1 ? memoryAuditLabels[first.status] : "查看各单元格结果";
          return <li key={key}>
            <details>
              <summary>
                <strong>{first.label || first.locator.headerCell || first.locator.cell}</strong>
                <span className="runtime-memory-file-source-context">填写内容核对</span>{" "}
            <span className={`runtime-memory-fill-tag memory-audit-tag ${conflicts ? "conflict" : first.status}`}>{userAuditLabels[conflicts ? "conflict" : first.status] ?? label}</span>
              </summary>
              <ul>{fields.map((item) => <li key={JSON.stringify(item.locator)}>
                {item.locator.part === undefined ? "该项" : `第 ${item.locator.part + 1} 段`}
                {" "}{userAuditLabels[item.status]}
              </li>)}</ul>
            </details>
          </li>;
        })}
      </ul> : null}
      {downloadHref ? <a className="runtime-attachment-download runtime-memory-audit-download" href={downloadHref}>下载审核标注副本</a> : null}
    </section>
  );
}
