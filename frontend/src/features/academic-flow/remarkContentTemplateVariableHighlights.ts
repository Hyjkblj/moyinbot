import type { Plugin } from "unified";

import {
  findContentTemplateVariableHighlights,
  type MemoryFieldDescriptor,
} from "./contentTemplateVariableHighlight";

type MarkdownNode = {
  children?: MarkdownNode[];
  data?: { hName?: string; hProperties?: Record<string, unknown> };
  type: string;
  value?: string;
};

function highlightText(value: string, fields: readonly MemoryFieldDescriptor[]): MarkdownNode[] | null {
  const highlights = findContentTemplateVariableHighlights(value, fields);
  if (highlights.length === 0) return null;

  const result: MarkdownNode[] = [];
  const hasFieldMetadata = fields.length > 0;
  let cursor = 0;
  for (const item of highlights) {
    if (item.start > cursor) result.push({ type: "text", value: value.slice(cursor, item.start) });
    const title = !hasFieldMetadata ? `模板变量：${item.name}` : item.status === "matched"
      ? `匹配字段：${item.matchedField?.label ?? ""}`
      : item.status === "ambiguous" ? "存在多个可能的表单字段，请补充语义限定"
            : "未匹配到当前已知字段；历史记忆匹配情况未检查";
    result.push({
      type: "text",
      value: item.name,
      data: {
        hName: "mark",
        hProperties: {
          className: [
            "content-template-variable",
            ...(hasFieldMetadata ? [`content-template-variable-${item.status}`] : []),
          ],
          "data-variable-name": item.name,
          ...(hasFieldMetadata ? { "data-variable-status": item.status } : {}),
          title,
        },
      },
    });
    cursor = item.end;
  }
  if (cursor < value.length) result.push({ type: "text", value: value.slice(cursor) });
  return result;
}

/** Adds editor-only semantic highlights to Markdown text nodes, leaving code literal. */
export function remarkContentTemplateVariableHighlights(
  fields: readonly MemoryFieldDescriptor[],
): Plugin<[], MarkdownNode> {
  return () => (tree) => {
    const visit = (node: MarkdownNode) => {
      if (node.type === "inlineCode" || node.type === "code") return;
      if (!node.children) return;
      const output: MarkdownNode[] = [];
      for (const child of node.children) {
        if (child.type === "text" && typeof child.value === "string") {
          output.push(...(highlightText(child.value, fields) ?? [child]));
        } else {
          visit(child);
          output.push(child);
        }
      }
      node.children = output;
    };
    visit(tree);
  };
}
