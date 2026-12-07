import type { MemoryFieldDescriptor } from "./contentTemplateVariableHighlight";
import { MarkdownContent } from "./MarkdownContent";

export function AnswerSheetMarkdown({
  children,
  variableFields,
}: {
  children: string;
  flowId?: string;
  instanceId?: string;
  variableFields?: readonly MemoryFieldDescriptor[];
}) {
  return (
    <MarkdownContent
      className="answer-sheet-markdown"
      policy="answer-sheet"
      tableClassName="answer-sheet-table-scroll"
      variableFields={variableFields}
    >
      {children}
    </MarkdownContent>
  );
}
