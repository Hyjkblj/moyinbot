import { useEffect, useLayoutEffect, useRef, useState, type ReactNode, type KeyboardEvent } from "react";

import { MarkdownContent } from "./MarkdownContent";
import type { MemoryFieldDescriptor } from "./contentTemplateVariableHighlight";
import { resolveMarkdownEditorMode } from "./markdownBlurEditorState";
import { PromptTextarea } from "./PromptTextarea";

type MarkdownPolicy = "standard" | "answer-sheet";
type MarkdownPresentation = "toggle" | "click";

export function MarkdownEditor({
  ariaLabel,
  autoFocus = false,
  className = "",
  disabled,
  editRequest = 0,
  footer,
  inputRef,
  label,
  maxLength,
  minLength,
  onChange,
  onEditStart,
  placeholder = "输入 Markdown 内容",
  policy = "standard",
  previewClassName = "markdown-content",
  previewDisabled = false,
  previewRenderer,
  presentation = "toggle",
  rows = 8,
  value,
  variableFields,
  toolbarActions,
}: {
  ariaLabel?: string;
  autoFocus?: boolean;
  className?: string;
  disabled: boolean;
  editRequest?: number;
  footer?: ReactNode;
  inputRef?: (element: HTMLTextAreaElement | null) => void;
  label?: string;
  maxLength?: number;
  minLength?: number;
  onChange: (value: string) => void;
  onEditStart?: () => void;
  placeholder?: string;
  policy?: MarkdownPolicy;
  previewClassName?: string;
  previewDisabled?: boolean;
  previewRenderer?: (value: string) => ReactNode;
  presentation?: MarkdownPresentation;
  rows?: number;
  value: string;
  variableFields?: readonly MemoryFieldDescriptor[];
  toolbarActions?: ReactNode;
}) {
  const [preview, setPreview] = useState(presentation === "click" || disabled);
  const previousEditRequest = useRef(0);
  const isPreview = presentation === "click"
    ? resolveMarkdownEditorMode({ disabled, focused: !preview }) === "preview"
    : disabled || preview;

  useLayoutEffect(() => {
    if (presentation === "click" && editRequest > 0 && editRequest !== previousEditRequest.current && !disabled) {
      setPreview(false);
    }
    previousEditRequest.current = editRequest;
  }, [disabled, editRequest, presentation]);

  useEffect(() => {
    if (disabled) setPreview(true);
  }, [disabled]);

  const renderPreview = (source: string) => previewRenderer
    ? previewRenderer(source)
    : <MarkdownContent
        className={previewClassName}
        policy={policy}
        showTemplateVariables
        variableFields={variableFields}
      >
        {source}
      </MarkdownContent>;

  const beginEditing = () => {
    if (disabled) return;
    onEditStart?.();
    setPreview(false);
  };

  const handlePreviewKeyDown = (event: KeyboardEvent<HTMLDivElement>) => {
    if (disabled || (event.key !== "Enter" && event.key !== " ")) return;
    event.preventDefault();
    beginEditing();
  };

  if (presentation === "click") {
    return isPreview ? (
      <div
        aria-label={disabled ? undefined : ariaLabel ?? "点击编辑 Markdown"}
        className={`markdown-blur-preview${className ? ` ${className}` : ""}${disabled ? " is-disabled" : ""}`}
        onClick={beginEditing}
        onKeyDown={handlePreviewKeyDown}
        role={disabled ? undefined : "button"}
        tabIndex={disabled ? undefined : 0}
      >
        {value.trim() ? renderPreview(value) : <span className="markdown-blur-placeholder">{placeholder}</span>}
      </div>
    ) : (
      <PromptTextarea
        ariaLabel={ariaLabel ?? "Markdown 源码"}
        autoFocus
        className={`markdown-editor-source markdown-blur-source${className ? ` ${className}` : ""}`}
        disabled={disabled}
        onBlur={() => setPreview(true)}
        onChange={onChange}
        onKeyDown={(event) => { if (event.key === "Escape") event.currentTarget.blur(); }}
        placeholder={placeholder}
        rows={rows}
        value={value}
      />
    );
  }

  return (
    <section aria-label={ariaLabel ?? label} className={`markdown-editor${className ? ` ${className}` : ""}`}>
      <header className="markdown-editor-toolbar">
        {label ? <strong>{label}</strong> : <span aria-hidden="true" />}
        <div className="markdown-editor-actions">
          <button aria-pressed={!isPreview} disabled={disabled} onClick={() => setPreview(false)} type="button">编辑</button>
          <button aria-pressed={isPreview} disabled={previewDisabled} onClick={() => setPreview(true)} type="button">预览</button>
          {toolbarActions}
        </div>
      </header>
      {isPreview ? (
        <div className="markdown-editor-preview">
          {value.trim() ? renderPreview(value) : <span className="markdown-editor-placeholder">{placeholder}</span>}
        </div>
      ) : (
        <PromptTextarea
          ariaLabel={ariaLabel ?? label ?? "Markdown 内容"}
          autoFocus={autoFocus}
          className="markdown-editor-source"
          disabled={disabled}
          maxLength={maxLength}
          minLength={minLength}
          onChange={onChange}
          placeholder={placeholder}
          rows={rows}
          value={value}
        />
      )}
      {footer}
    </section>
  );
}
