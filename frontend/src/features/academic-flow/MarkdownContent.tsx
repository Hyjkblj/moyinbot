import type { Components, UrlTransform } from "react-markdown";
import Markdown, { defaultUrlTransform } from "react-markdown";
import rehypeHighlight from "rehype-highlight";
import rehypeKatex from "rehype-katex";
import remarkGfm from "remark-gfm";
import remarkMath from "remark-math";
import "katex/dist/katex.min.css";

import { normalizeStandardMathMarkdown } from "./answerSheetMarkdownUtils";
import { remarkBasicAnswerSheetMarkdown } from "./basicAnswerSheetMarkdown";
import {
  remarkContentTemplateVariableHighlights,
} from "./remarkContentTemplateVariableHighlights";
import type { MemoryFieldDescriptor } from "./contentTemplateVariableHighlight";
import "./contentTemplateVariableHighlights.css";

type MarkdownContentProps = {
  children: string;
  className?: string;
  components?: Components;
  policy?: "standard" | "answer-sheet";
  showTemplateVariables?: boolean;
  tableClassName?: string;
  urlTransform?: UrlTransform;
  variableFields?: readonly MemoryFieldDescriptor[];
};

/**
 * Shared Markdown renderer for teacher editors and student-facing content.
 * It handles GFM, math, code highlighting and optional teacher-only variable
 * annotations; callers can provide authorized asset renderers without
 * creating a second Markdown pipeline.
 */
export function MarkdownContent({
  children,
  className = "markdown-content",
  components,
  policy = "standard",
  showTemplateVariables = false,
  tableClassName = "markdown-table-scroll",
  urlTransform = defaultUrlTransform,
  variableFields,
}: MarkdownContentProps) {
  const remarkPlugins = [
    remarkMath,
    remarkGfm,
    ...(policy === "answer-sheet" ? [remarkBasicAnswerSheetMarkdown] : []),
    ...(variableFields?.length || showTemplateVariables
      ? [remarkContentTemplateVariableHighlights(variableFields ?? [])]
      : []),
  ];

  return (
    <div className={className}>
      <Markdown
        components={{
          table: ({ children: tableChildren }) => (
            <div className={tableClassName}>
              <table>{tableChildren}</table>
            </div>
          ),
          ...components,
        }}
        rehypePlugins={[
          [rehypeKatex, { throwOnError: false }],
          [rehypeHighlight, { detect: false, ignoreMissing: true }],
        ]}
        remarkPlugins={remarkPlugins}
        skipHtml
        urlTransform={urlTransform}
      >
        {normalizeStandardMathMarkdown(children)}
      </Markdown>
    </div>
  );
}
