import { useId } from "react";
import type { AcademicFlowNode, AcademicFlowNodeKind } from "../../types";

type ConsistencyReview = AcademicFlowNode["consistencyReview"];

export function MemoryReviewSettings({ kind, templateName, review, published, disabled, onChange }: {
  kind: AcademicFlowNodeKind;
  templateName?: string;
  review: ConsistencyReview;
  published: boolean;
  disabled: boolean;
  onChange: (review: ConsistencyReview) => void;
}) {
  const descriptionId = useId();
  const isFile = kind === "file";
  const supportedKind = kind === "form" || isFile;
  const canEnable = kind === "form" || (isFile && Boolean(templateName?.toLowerCase().endsWith(".xlsx")));
  const mode = supportedKind ? review?.mode : undefined;
  const available = canEnable || Boolean(mode);

  let description: string | undefined;
  if (!supportedKind) {
    description = "目前支持表单字段和固定 XLSX 单元格。";
  } else if (published) {
    description = "已发布，审核设置只读。";
  } else if (!canEnable && mode) {
    description = "请上传固定 XLSX 模板，或关闭现有审核规则。";
  } else if (!canEnable) {
    description = templateName
      ? "移除当前模板后，将文件类型设为 XLSX，再上传固定模板。"
      : "将文件类型设为 XLSX，再上传固定模板。";
  } else if (mode === "observe") {
    description = "正式提交时记录核对结果，流程按原规则推进。";
  } else if (mode === "enforce") {
    description = "学生正式提交时自动核对，明确不一致时退回修改。";
  }

  return (
    <section className="inspector-section">
      <label>
        <span>使用记忆审核</span>
        <select
          aria-describedby={description ? descriptionId : undefined}
          disabled={disabled || published || !available}
          value={available ? mode ?? "" : "unavailable"}
          onChange={(event) => {
            const mode = event.currentTarget.value;
            if (mode === "") onChange(undefined);
            else if (canEnable && (mode === "observe" || mode === "enforce")) {
              onChange({ ruleText: "", ...review, mode });
            }
          }}
        >
          {!available ? <option value="unavailable">不可用</option> : null}
          <option value="">关闭</option>
          <option disabled={!canEnable} value="observe">观察</option>
          <option disabled={!canEnable} value="enforce">启用审核</option>
        </select>
      </label>
      {description ? <small id={descriptionId}>{description}</small> : null}
      {!published && canEnable && review ? <>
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
            <span>审核单元格（每行一个，格式为「工作表!单元格 字段名」）</span>
            <textarea
              disabled={disabled}
              placeholder="Sheet1!B2 实习单位"
              defaultValue={(review.cells ?? []).map(({ sheet, cell, label }) => `${sheet}!${cell} ${label}`).join("\n")}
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
