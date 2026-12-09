import type { ReactNode } from "react";

import {
  findContentTemplateVariableHighlights,
  type MemoryFieldDescriptor,
} from "./contentTemplateVariableHighlight";

type Props = {
  source: string;
  fields: readonly MemoryFieldDescriptor[];
  renderText?: (text: string) => ReactNode;
};

/** Plain-text token renderer for non-Markdown previews. Markdown uses the remark plugin. */
export function ContentTemplateVariableHighlights({ source, fields, renderText }: Props) {
  const highlights = findContentTemplateVariableHighlights(source, fields);
  const byStart = new Map(highlights.map((item) => [item.start, item]));
  const nodes: ReactNode[] = [];
  let cursor = 0;
  for (const item of highlights) {
    if (item.start > cursor) nodes.push(renderText ? renderText(source.slice(cursor, item.start)) : source.slice(cursor, item.start));
    nodes.push(
      <mark
        className={`content-template-variable content-template-variable-${item.status}`}
        data-variable-status={item.status}
        data-variable-name={item.name}
        key={`${item.start}-${item.end}`}
        title={item.status === "matched"
          ? `匹配：${item.matchedField?.label ?? ""}`
          : item.status === "ambiguous" ? "存在多个可能的记忆属性，请补充语义限定"
            : "暂未找到可匹配的记忆属性"}
      >
        {source.slice(item.start, item.end)}
      </mark>,
    );
    cursor = item.end;
  }
  if (cursor < source.length) nodes.push(renderText ? renderText(source.slice(cursor)) : source.slice(cursor));
  if (byStart.size === 0) return <>{renderText ? renderText(source) : source}</>;
  return <>{nodes}</>;
}
