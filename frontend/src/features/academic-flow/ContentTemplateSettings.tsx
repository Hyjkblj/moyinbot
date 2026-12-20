import { useEffect, useState } from "react";
import type { AcademicFlowNode } from "../../types";
import { request } from "./api";
import "./contentTemplateSettings.css";

export function ContentTemplateSettings({ node, disabled, onChange }: { node: AcademicFlowNode; disabled: boolean; onChange: (patch: Partial<AcademicFlowNode>) => void }) {
  const [check, setCheck] = useState<{ source: string; message: string }>();
  const enabled = node.contentTemplates?.requirement?.format === "memory-markdown-v1";
  useEffect(() => { setCheck(undefined); }, [node.id, node.requirement, enabled]);
  return <section className="content-template-settings" aria-label="个性化正文设置">
    <label><input type="checkbox" checked={enabled} disabled={disabled} onChange={(event) => onChange({ contentTemplates: event.target.checked ? { requirement: { format: "memory-markdown-v1" } } : undefined })} />按学生本人记忆渲染正文</label>
    {enabled ? <>
      <small>使用 {"{{学生姓名}}"}、{"{{专业}}"} 等变量；缺值可写 {"{{专业 | default(\"未提供\")}}"}。修改后需重新发布。</small>
      <button type="button" disabled={disabled} onClick={async () => {
        const source = node.requirement;
        try {
          const result = await request<{ valid: boolean; variables?: { name: string }[]; issues?: { message: string }[] }>("/api/workflow-admin/content-templates/preview", { method: "POST", body: JSON.stringify({ source }) });
          setCheck({ source, message: result.valid ? `语法正确，识别到 ${result.variables?.length ?? 0} 个变量` : result.issues?.map((item) => item.message).join("；") || "模板无效" });
        } catch { setCheck({ source, message: "暂时无法检查，请重试" }); }
      }}>检查变量语法</button>
      {check?.source === node.requirement ? <p role="status">{check.message}</p> : null}
    </> : null}
  </section>;
}
