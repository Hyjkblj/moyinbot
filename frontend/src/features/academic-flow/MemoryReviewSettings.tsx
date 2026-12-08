import { useEffect, useId, useRef, useState } from "react";
import { createPortal } from "react-dom";
import type { AcademicFlowNode, AcademicFlowNodeKind } from "../../types";
import { MarkdownEditor } from "./MarkdownEditor";

type ConsistencyReview = AcademicFlowNode["consistencyReview"];
type Presentation = "inspector" | "review-card";

export function MemoryReviewSettings({ kind, templateName, review, published, disabled, onChange,
  presentation = "inspector",
  enabled: cardEnabled,
  canEnable: cardCanEnable,
  onToggle,
  onRemove,
}: {
  kind: AcademicFlowNodeKind;
  templateName?: string;
  review: ConsistencyReview;
  published: boolean;
  disabled: boolean;
  onChange: (review: ConsistencyReview) => void;
  presentation?: Presentation;
  enabled?: boolean;
  canEnable?: boolean;
  onToggle?: () => void;
  onRemove?: () => void;
}) {
  const descriptionId = useId();
  const ruleDialogTitleId = useId();
  const isFile = kind === "file";
  const supportedKind = kind === "form" || isFile;
  const canEnableFromNode = kind === "form" || (isFile && Boolean(templateName?.toLowerCase().endsWith(".xlsx")));
  const enabled = supportedKind && Boolean(review);
  const available = canEnableFromNode || enabled;
  const memoryEnabled = cardEnabled ?? enabled;
  const memoryCanEnable = cardCanEnable ?? canEnableFromNode;
  const [ruleDialogOpen, setRuleDialogOpen] = useState(false);
  const [ruleDraft, setRuleDraft] = useState("");
  const ruleButtonRef = useRef<HTMLButtonElement>(null);
  const cellText = (review?.cells ?? [])
    .map(({ sheet, cell, label }) => sheet + "!" + cell + " " + label)
    .join("\n");

  useEffect(() => {
    if (!ruleDialogOpen) return;
    const previousOverflow = document.body.style.overflow;
    const closeOnEscape = (event: KeyboardEvent) => {
      if (event.key !== "Escape") return;
      event.stopPropagation();
      setRuleDialogOpen(false);
      requestAnimationFrame(() => ruleButtonRef.current?.focus());
    };
    document.body.style.overflow = "hidden";
    window.addEventListener("keydown", closeOnEscape, true);
    return () => {
      document.body.style.overflow = previousOverflow;
      window.removeEventListener("keydown", closeOnEscape, true);
    };
  }, [ruleDialogOpen]);

  const openRuleEditor = () => {
    setRuleDraft(review?.ruleText ?? "");
    setRuleDialogOpen(true);
  };
  const closeRuleEditor = () => {
    setRuleDialogOpen(false);
    requestAnimationFrame(() => ruleButtonRef.current?.focus());
  };

  if (presentation === "review-card") {
    return (
      <>
        <div className="memory-review-settings-body">
          <header className="memory-review-settings-heading">
            <div className="file-review-step-title">
              <span className="file-review-type-icon" aria-hidden="true">
                <svg width="19" height="19" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7">
                  <path d="M4.5 5.5h6a2 2 0 0 1 2 2v11h-6a2 2 0 0 0-2 2z" />
                  <path d="M19.5 5.5h-5a2 2 0 0 0-2 2v11h5a2 2 0 0 1 2 2z" />
                  <path d="M7.5 9h2.5M7.5 12h2.5m4-3h2.5m-2.5 3h2.5" />
                </svg>
              </span>
              <div><strong>记忆审核</strong><small>对照学生本人已有记忆</small></div>
            </div>
            <button
              aria-checked={memoryEnabled}
              aria-label="使用记忆审核"
              className={`memory-review-toggle${memoryEnabled ? " is-enabled" : ""}`}
              disabled={disabled || published || (!memoryEnabled && !memoryCanEnable)}
              onClick={() => {
                if (onToggle) onToggle();
                else onChange(memoryEnabled ? undefined : { mode: "enforce", ruleText: "" });
              }}
              role="switch"
              title={memoryEnabled ? "关闭记忆审核" : "启用记忆审核"}
              type="button"
            >
              <span aria-hidden="true" />
              <span>{memoryEnabled ? "使用中" : "未启用"}</span>
            </button>
            {onRemove ? <button
              aria-label="移除记忆审核配置"
              className="memory-review-remove"
              disabled={disabled || published}
              onClick={onRemove}
              type="button"
            >×</button> : null}
          </header>

          <button
            ref={ruleButtonRef}
            className="memory-review-rule-button"
            disabled={disabled || published || !memoryCanEnable}
            onClick={openRuleEditor}
            type="button"
          >
            <span><strong>审核规则</strong><small>{review?.ruleText?.trim() ? "点击查看或编辑 Markdown 规则" : "尚未设置规则，点击编写"}</small></span>
            <span className="memory-review-rule-action">编辑</span>
          </button>

          {isFile ? (
            <label className="memory-review-cells">
              <span>审核单元格（选填，留空时按模板识别）</span>
              <small>每行填写「工作表!单元格 字段名」</small>
              <textarea
                disabled={disabled || published}
                placeholder="Sheet1!B2 实习单位"
                value={cellText}
                onChange={(event) => {
                  const cells = event.currentTarget.value.split("\n").filter((line) => line.trim()).map((line) => {
                    const parts = /^(.*)!([A-Za-z]+[0-9]+)\s+(\S.*)$/.exec(line.trim());
                    return parts ? { sheet: parts[1], cell: parts[2], label: parts[3] }
                      : { sheet: "", cell: "", label: line };
                  });
                  onChange({ ...(review ?? { mode: "enforce", ruleText: "" }), cells });
                }}
              />
            </label>
          ) : null}

          {memoryEnabled && !review?.ruleText?.trim() ? (
            <p className="memory-review-config-status" id={descriptionId} role="status">
              请先编写审核规则，再完成节点配置。
            </p>
          ) : null}
        </div>

        {ruleDialogOpen ? createPortal(
          <div className="memory-review-rule-backdrop" onPointerDown={(event) => {
            if (event.target === event.currentTarget) closeRuleEditor();
          }}>
            <section
              aria-labelledby={ruleDialogTitleId}
              aria-modal="true"
              className="memory-review-rule-dialog"
              onClick={(event) => event.stopPropagation()}
              role="dialog"
            >
              <header>
                <h2 id={ruleDialogTitleId}>审核规则</h2>
                <button aria-label="关闭规则编辑器" onClick={closeRuleEditor} type="button">×</button>
              </header>
              <div className="memory-review-rule-dialog-body">
                <MarkdownEditor
                  ariaLabel="审核规则 Markdown"
                  autoFocus
                  disabled={false}
                  highlightTemplateVariables
                  label="Markdown 规则"
                  maxLength={3000}
                  onChange={setRuleDraft}
                  placeholder="核对本次填写的论文导师是否与 {{指导教师}} 一致"
                  policy="standard"
                  previewClassName="answer-sheet-markdown"
                  previewOnBlur
                  rows={10}
                  value={ruleDraft}
                />
              </div>
              <footer>
                <span>支持 Markdown，变量使用 {"{{变量名}}"} 引用。</span>
                <div>
                  <button onClick={closeRuleEditor} type="button">取消</button>
                  <button
                    className="primary-action"
                    disabled={!ruleDraft.trim()}
                    onClick={() => {
                      onChange({ ...(review ?? { mode: "enforce", ruleText: "" }), ruleText: ruleDraft });
                      closeRuleEditor();
                    }}
                    type="button"
                  >保存规则</button>
                </div>
              </footer>
            </section>
          </div>,
          document.body,
        ) : null}
      </>
    );
  }

  let description: string | undefined;
  if (!supportedKind) {
    description = "目前支持表单字段和固定 XLSX 单元格。";
  } else if (published) {
    description = "已发布，审核设置只读。";
  } else if (!canEnableFromNode && enabled) {
    description = "请上传固定 XLSX 模板，或关闭现有审核规则。";
  } else if (!canEnableFromNode) {
    description = templateName
      ? "移除当前模板后，将文件类型设为 XLSX，再上传固定模板。"
      : "将文件类型设为 XLSX，再上传固定模板。";
  } else if (enabled) {
    description = "学生提交后自动核对。不一致时退回学生修改，核对记录仅用于处理本次提交。";
  }

  return (
    <section className="inspector-section">
      <label>
        <span>使用记忆审核</span>
        <select
          aria-describedby={description ? descriptionId : undefined}
          disabled={disabled || published || !available}
          value={!available ? "unavailable" : enabled ? "enforce" : ""}
          onChange={(event) => {
            if (event.currentTarget.value === "") onChange(undefined);
            else if (canEnableFromNode && event.currentTarget.value === "enforce")
              onChange({ ruleText: "", ...review, mode: "enforce" });
          }}
        >
          {!available ? <option value="unavailable">不可用</option> : null}
          <option value="">关闭</option>
          <option disabled={!canEnableFromNode} value="enforce">启用审核</option>
        </select>
      </label>
      {description ? <small id={descriptionId}>{description}</small> : null}
      {!published && canEnableFromNode && review ? <>
        <label>
          <span>审核规则</span>
          <textarea
            disabled={disabled}
            maxLength={3000}
            placeholder="核对本次填写的实习单位是否与 {{公司名}} 一致"
            value={review.ruleText}
            onChange={(event) => onChange({ ...review, ruleText: event.currentTarget.value })}
          />
        </label>
        {isFile ? (
          <label>
            <span>审核单元格（选填，每行一个，格式为「工作表!单元格 字段名」）</span>
            <textarea
              disabled={disabled}
              placeholder="Sheet1!B2 实习单位"
              value={cellText}
              onChange={(event) => {
                const cells = event.currentTarget.value.split("\n").filter((line) => line.trim()).map((line) => {
                  const parts = /^(.*)!([A-Za-z]+[0-9]+)\s+(\S.*)$/.exec(line.trim());
                  return parts ? { sheet: parts[1], cell: parts[2], label: parts[3] }
                    : { sheet: "", cell: "", label: line };
                });
                onChange({ ...review, cells });
              }}
            />
          </label>
        ) : null}
      </> : null}
    </section>
  );
}
