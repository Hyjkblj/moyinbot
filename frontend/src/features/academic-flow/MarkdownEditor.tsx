import { useEffect, useLayoutEffect, useRef, useState, type ReactNode, type KeyboardEvent } from "react";

import { MarkdownContent } from "./MarkdownContent";
import "./markdownSourceHighlight.css";
import {
  markdownSourceHighlightSegments,
  type MemoryFieldDescriptor,
} from "./contentTemplateVariableHighlight";
import { resolveMarkdownEditorMode } from "./markdownBlurEditorState";
import { PromptTextarea } from "./PromptTextarea";
import { TextArea } from "@heroui/react";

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
  previewOnBlur = false,
  previewRenderer,
  highlightTemplateVariables = false,
  presentation = "toggle",
  rows = 8,
  value,
  variableFields,
  toolbarActions,
  useHeroTextArea = false,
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
  previewOnBlur?: boolean;
  previewRenderer?: (value: string) => ReactNode;
  highlightTemplateVariables?: boolean;
  presentation?: MarkdownPresentation;
  rows?: number;
  value: string;
  variableFields?: readonly MemoryFieldDescriptor[];
  toolbarActions?: ReactNode;
  useHeroTextArea?: boolean;
}) {
  const [preview, setPreview] = useState(presentation === "click" || disabled);
  const previousEditRequest = useRef(0);
  const sourceHighlightLayerRef = useRef<HTMLDivElement | null>(null);
  const sourceTextareaRef = useRef<HTMLTextAreaElement | null>(null);
  const sourceSegments = highlightTemplateVariables
    ? markdownSourceHighlightSegments(value, variableFields ?? [])
    : [];
  const hasSourceHighlights = sourceSegments.some((segment) => segment.highlight);
  const isPreview = presentation === "click"
    ? resolveMarkdownEditorMode({ disabled, focused: !preview }) === "preview"
    : disabled || preview;

  useLayoutEffect(() => {
    if (presentation === "click" && editRequest > 0 && editRequest !== previousEditRequest.current && !disabled) {
      setPreview(false);
    }
    previousEditRequest.current = editRequest;
  }, [disabled, editRequest, presentation]);

  useLayoutEffect(() => {
    if (!sourceTextareaRef.current || !sourceHighlightLayerRef.current) return;
    sourceHighlightLayerRef.current.scrollTop = sourceTextareaRef.current.scrollTop;
    sourceHighlightLayerRef.current.scrollLeft = sourceTextareaRef.current.scrollLeft;
  }, [hasSourceHighlights, value]);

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

  const sourceInput = (
    <PromptTextarea
      ariaLabel={ariaLabel ?? (presentation === "click" ? "Markdown 源码" : label ?? "Markdown 内容")}
      autoFocus={presentation === "click" || autoFocus}
      className={`markdown-editor-source${hasSourceHighlights ? " has-source-highlights" : ""}`}
      disabled={disabled}
      key="markdown-editor-source-input"
      maxLength={maxLength}
      minLength={minLength}
      onBlur={() => { if (presentation === "click" || previewOnBlur) setPreview(true); }}
      onChange={onChange}
      onKeyDown={(event) => {
        if (presentation === "click" && event.key === "Escape") event.currentTarget.blur();
      }}
      onScroll={(event) => {
        if (sourceHighlightLayerRef.current) {
          sourceHighlightLayerRef.current.scrollTop = event.currentTarget.scrollTop;
          sourceHighlightLayerRef.current.scrollLeft = event.currentTarget.scrollLeft;
        }
      }}
      placeholder={placeholder}
      rows={rows}
      value={value}
      inputRef={(element) => {
        sourceTextareaRef.current = element;
        inputRef?.(element);
      }}
    />
  );

  const renderSourceInput = () => highlightTemplateVariables ? (
    <div className={`markdown-editor-source-wrap${hasSourceHighlights ? " has-source-highlights" : ""}`}>
      <div aria-hidden="true" className="markdown-editor-source-highlight-layer" ref={sourceHighlightLayerRef}>
        {sourceSegments.map((segment, index) => {
          const highlight = segment.highlight;
          if (!highlight) return <span key={index}>{segment.text}</span>;
          const hasFieldMetadata = Boolean(variableFields?.length);
          return (
            <span
              className={`markdown-editor-source-variable${hasFieldMetadata ? ` markdown-editor-source-variable-${highlight.status}` : ""}`}
              key={index}
            >
              {segment.text}
            </span>
          );
        })}
      </div>
      {sourceInput}
    </div>
  ) : sourceInput;

  if (presentation === "click") {
    if (useHeroTextArea && (!isPreview || !value.trim())) {
      return (
        <TextArea
          aria-label={ariaLabel ?? "Markdown 源码"}
          autoFocus={!isPreview}
          className={`markdown-editor-source markdown-blur-source w-full rounded-xl border border-border bg-surface text-foreground placeholder:text-muted focus-visible:ring-2 focus-visible:ring-accent/20${className ? ` ${className}` : ""}`}
          disabled={disabled}
          fullWidth
          maxLength={maxLength}
          minLength={minLength}
          onBlur={() => setPreview(true)}
          onChange={(event) => onChange(event.target.value)}
          onFocus={beginEditing}
          onKeyDown={(event) => {
            if (event.key === "Escape" && !event.nativeEvent.isComposing) event.currentTarget.blur();
          }}
          placeholder={placeholder}
          rows={rows}
          value={value}
        />
      );
    }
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
        renderSourceInput()
      )}
      {footer}
    </section>
  );
}
