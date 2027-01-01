import type { FormFieldConfig } from "../../types";
import { memoryAuditLabels, type MemoryAuditField } from "./runtimeTypes";
import {
  formatFormAnswer,
  normalizeFormFields,
} from "./formFields";

type MemoryFillField = { fieldId: string; status: "active" | "proposed"; sourceDescription: string };

function MemoryFieldLabels({ memory, audit }: {
  memory?: MemoryFillField;
  audit?: MemoryAuditField["status"];
}) {
  return <>
    {memory ? <span className={`runtime-memory-fill-tag ${memory.status}`}>记忆填写</span> : null}
    {audit === "conflict" ? <span className="runtime-memory-fill-tag memory-audit-tag conflict">与历史记忆冲突</span> : null}
  </>;
}

export function RuntimeFormFields({
  disabled = false,
  errors,
  fields,
  onBlur,
  onUpdate,
  payload,
  memoryFill = [],
  memoryAudit = [],
}: {
  disabled?: boolean;
  errors: Record<string, string>;
  fields: FormFieldConfig[];
  onBlur: (fieldId: string) => void;
  onUpdate: (answerKey: string, value: unknown, fieldId: string) => void;
  payload: Record<string, unknown>;
  memoryAudit?: MemoryAuditField[];
  memoryFill?: MemoryFillField[];
}) {
  const auditByField = new Map(memoryAudit.map((item) => [item.locator.fieldId, item.status]));
  const memoryFillByField = new Map(memoryFill.map((item) => [item.fieldId, item]));
  return (
    <div className="runtime-form-fields">
      {normalizeFormFields(fields).map((field) => {
        const error = errors[field.id];
        const memory = memoryFillByField.get(field.id);
        const audit = auditByField.get(field.id);
        const errorId = `runtime-field-error-${field.id}`;
        const rawValue = payload[field.answerKey];
        const answer = asRecord(rawValue);
        const selectedRadio = typeof answer?.selectedOptionId === "string"
          ? answer.selectedOptionId
          : null;
        const selectedOptionIds = answer?.selectedOptionIds;
        const selectedCheckboxes = new Set(
          Array.isArray(selectedOptionIds)
            ? selectedOptionIds.filter((item): item is string => typeof item === "string")
            : [],
        );
        return (
          <div
            className={`runtime-form-field${error ? " is-invalid" : ""}`}
            data-form-field-id={field.id}
            key={field.id}
            tabIndex={-1}
          >
            <div className="runtime-form-field-label">
              <strong>{field.label}</strong>
              <MemoryFieldLabels memory={memory} audit={audit} />
            </div>
            {memory ? (
              <small className="runtime-memory-fill-source">
                {memory.status === "proposed" ? "待核实 · " : ""}{memory.sourceDescription}
              </small>
            ) : null}

            {field.type === "text" ? (
              <input
                disabled={disabled}
                aria-label={field.label}
                aria-describedby={error ? errorId : undefined}
                value={typeof rawValue === "string" ? rawValue : ""}
                onBlur={() => onBlur(field.id)}
                onChange={(event) => onUpdate(field.answerKey, event.target.value, field.id)}
              />
            ) : null}

            {field.type === "textarea" ? (
              <>
                <textarea
                  disabled={disabled}
                  aria-label={field.label}
                  aria-describedby={error ? errorId : undefined}
                  value={typeof rawValue === "string" ? rawValue : ""}
                  onBlur={() => onBlur(field.id)}
                  onChange={(event) => onUpdate(field.answerKey, event.target.value, field.id)}
                />
                <small className="runtime-form-field-count">
                  {Array.from(typeof rawValue === "string" ? rawValue.trim() : "").length}
                  {field.maxLength !== undefined ? ` / ${field.maxLength}` : " 个字符"}
                  {field.minLength !== undefined ? `，至少 ${field.minLength}` : ""}
                </small>
              </>
            ) : null}

            {field.type === "radio" ? (
              <div className="runtime-form-field-select">
                <select
                  disabled={disabled}
                  aria-describedby={error ? errorId : undefined}
                  aria-label={field.label}
                  value={selectedRadio ?? ""}
                  onBlur={() => onBlur(field.id)}
                  onChange={(event) => onUpdate(field.answerKey, {
                    otherText: null,
                    selectedOptionId: event.target.value,
                  }, field.id)}
                >
                  <option disabled value="">请选择</option>
                  {(field.options ?? []).map((option) => (
                    <option key={option.id} value={option.id}>{option.label}</option>
                  ))}
                </select>
              </div>
            ) : null}

            {field.type === "checkbox" ? (
              <div
                className="runtime-form-field-options is-checkbox"
                onBlur={() => onBlur(field.id)}
              >
                {(field.options ?? []).map((option) => (
                  <label key={option.id}>
                    <input
                      disabled={disabled}
                      checked={selectedCheckboxes.has(option.id)}
                      type="checkbox"
                      onChange={(event) => onUpdate(field.answerKey, checkboxAnswer(
                        field.options?.map((item) => item.id) ?? [],
                        selectedCheckboxes,
                        option.id,
                        event.target.checked,
                      ), field.id)}
                    />
                    <span>{option.label}</span>
                  </label>
                ))}
                <small>
                  {selectionHint(field.minSelections, field.maxSelections, selectedCheckboxes.size)}
                </small>
              </div>
            ) : null}

            {error ? <p className="runtime-form-field-error" id={errorId}>{error}</p> : null}
          </div>
        );
      })}
    </div>
  );
}

export function ReadonlyFormFields({
  fields,
  payload,
  memoryFill = [],
  memoryAudit = [],
}: {
  fields: FormFieldConfig[];
  payload: Record<string, unknown>;
  memoryFill?: MemoryFillField[];
  memoryAudit?: MemoryAuditField[];
}) {
  const auditByField = new Map(memoryAudit.map((item) => [item.locator.fieldId, item.status]));
  const memoryFillByField = new Map(memoryFill.map((item) => [item.fieldId, item]));
  return (
    <section className="runtime-readonly-submission">
      {normalizeFormFields(fields).map((field) => (
        <div className={`runtime-readonly-field${field.type === "textarea" || formatFormAnswer(field, payload[field.answerKey]).length > 60 ? " is-long" : ""}`} key={field.id}>
          <div className="runtime-form-field-label">
            <small>{field.label}</small>
            <MemoryFieldLabels memory={memoryFillByField.get(field.id)} audit={auditByField.get(field.id)} />
          </div>
          <strong>{formatFormAnswer(field, payload[field.answerKey])}</strong>
        </div>
      ))}
    </section>
  );
}

function checkboxAnswer(
  optionIds: string[],
  current: Set<string>,
  changedId: string,
  checked: boolean,
) {
  const next = new Set(current);
  if (checked) next.add(changedId);
  else next.delete(changedId);
  const selectedOptionIds = optionIds.filter((optionId) => next.has(optionId));
  return {
    otherText: null,
    selectedOptionIds,
  };
}

function selectionHint(minimum: number | undefined, maximum: number | undefined, count: number) {
  const limit = minimum !== undefined && maximum !== undefined
    ? `请选择 ${minimum} 至 ${maximum} 项`
    : minimum !== undefined
      ? `请至少选择 ${minimum} 项`
      : maximum !== undefined
        ? `最多选择 ${maximum} 项`
        : "可选择多项";
  return `${limit}，当前已选 ${count} 项`;
}

function asRecord(value: unknown): Record<string, unknown> | null {
  return value && typeof value === "object" && !Array.isArray(value)
    ? value as Record<string, unknown>
    : null;
}
