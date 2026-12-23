import { MarkdownEditor } from "./MarkdownEditor";
import { resolveMarkdownValueOnEdit } from "./markdownBlurEditorState";

export function MarkdownBlurEditor({
  clearOnEditValues = [],
  compact = false,
  disabled,
  editRequest = 0,
  onChange,
  placeholder = "点击编辑 Markdown",
  value,
  useHeroTextArea = false,
}: {
  clearOnEditValues?: readonly string[];
  compact?: boolean;
  disabled: boolean;
  editRequest?: number;
  onChange: (value: string) => void;
  placeholder?: string;
  value: string;
  useHeroTextArea?: boolean;
}) {
  const editableValue = resolveMarkdownValueOnEdit(value, clearOnEditValues);
  return (
    <MarkdownEditor
      ariaLabel="点击编辑 Markdown"
      className={compact ? "is-compact" : ""}
      disabled={disabled}
      editRequest={editRequest}
      onChange={onChange}
      onEditStart={() => { if (editableValue !== value) onChange(editableValue); }}
      placeholder={placeholder}
      policy="answer-sheet"
      presentation="click"
      previewClassName="answer-sheet-markdown"
      rows={compact ? 1 : 3}
      value={editableValue}
      useHeroTextArea={useHeroTextArea}
    />
  );
}
