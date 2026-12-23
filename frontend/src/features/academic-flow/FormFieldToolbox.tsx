import { useState } from "react";
import type { FormFieldConfig, FormFieldType } from "../../types";
import { normalizeFormFields } from "./formFields";

const fieldTypes: FormFieldType[] = ["text", "textarea", "radio", "checkbox"];
const labels: Record<FormFieldType, string> = {
  text: "单行文本",
  textarea: "多行文本",
  radio: "单项选择",
  checkbox: "多项选择",
};

export function FormFieldToolbox({
  disabled,
  fields,
  onAdd,
}: {
  disabled: boolean;
  fields: FormFieldConfig[];
  onAdd: (type: FormFieldType) => void;
}) {
  const [tab, setTab] = useState<"add" | "outline">("add");
  const normalized = normalizeFormFields(fields);

  return (
    <section className="node-form-tools-sidepage" aria-label="表单题目工具">
      <header><h2>题目工具</h2></header>
      <div className="node-form-tools-body">
        <div className="form-field-sidebar-tabs" role="tablist" aria-label="题目工具">
          <button aria-controls="node-form-tool-content" aria-selected={tab === "add"} className={tab === "add" ? "is-active" : ""} id="node-form-tool-add-tab" onClick={() => setTab("add")} role="tab" type="button">添加问题</button>
          <button aria-controls="node-form-tool-content" aria-selected={tab === "outline"} className={tab === "outline" ? "is-active" : ""} id="node-form-tool-outline-tab" onClick={() => setTab("outline")} role="tab" type="button">大纲</button>
        </div>
        <div aria-labelledby={tab === "add" ? "node-form-tool-add-tab" : "node-form-tool-outline-tab"} id="node-form-tool-content" role="tabpanel">
        {tab === "add" ? <>
          <p className="form-field-sidebar-heading">可用题型</p>
          <div className="form-field-palette">
            {fieldTypes.map((type) => <button disabled={disabled} key={type} onClick={() => onAdd(type)} type="button">
              <span className={`form-field-type-glyph is-${type}`} aria-hidden="true">{type === "radio" ? "◉" : type === "checkbox" ? "☑" : type === "textarea" ? "▤" : "Ｔ"}</span>
              <span>{labels[type]}</span>
            </button>)}
          </div>
          <p className="form-field-sidebar-hint">点击题型，将问题添加到中间的表单内容中。</p>
        </> : <nav className="form-field-outline" aria-label="题目大纲">
          {normalized.length ? normalized.map((field, index) => <button key={field.id} type="button" onClick={() => {
            document.getElementById(`form-field-card-${field.id}`)?.scrollIntoView({ behavior: "smooth", block: "center" });
          }}><span>{String(index + 1).padStart(2, "0")}</span><span>{field.label.trim() || "新增字段"}</span><small>{labels[field.type]}</small></button>) : <p>添加问题后会显示在这里。</p>}
        </nav>}
        </div>
      </div>
    </section>
  );
}
