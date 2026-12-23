import { useEffect, useState } from "react";
import type { AcademicFlowConfig, AnswerSheetAuthoring, AnswerSheetConfig, AnswerSheetPrivateKey } from "../../types";
import { request } from "./api";
import { modelCardsApi, type ModelCard } from "../admin/modelCardsApi";
import type { AnswerSheetFormConditionSource } from "./answerSheetConditions";
import { AnswerSheetRuleEditor } from "./AnswerSheetRuleEditor";
import { projectAnswerSheetAnswers } from "./answerSheetAnswerProjection";
import { normalizeFormFields } from "./formFields";
import { validateDisplayRules } from "./answerSheetRules";
import { RuntimeAnswerSheet } from "./RuntimeAnswerSheet";

type Compiled = {
  config: AnswerSheetConfig; gradingKey: AnswerSheetPrivateKey; authoring: AnswerSheetAuthoring;
  impact: { questionCount: number; conditionalCount: number };
};
type GradeRow = { studentNo: string; name: string; score: number | null; maxScore: number | null; status: string | null; unavailableReason?: string | null };
type MigrationReport = {
  fingerprint: string; strategy: "copy" | "draft"; blockers: string[];
  alreadyMigrated: boolean; canApply: boolean; questionIds: string[]; conditionalIds: string[];
  canRollback: boolean;
  publishedScan?: { questionIds: string[]; conditionalIds: string[]; blockers: string[] } | null;
  receipt?: { confirmedAt: string; confirmedBy: number; sourceFlowId: string; sourceVersionId?: string | null; rolledBackAt?: string };
};

export function AnswerSheetWorkbench({ mode, flowId, nodeId, flowConfig, config, gradingKey, authoring,
  formSources, disabled, onApply }: {
  mode: "text" | "structured"; flowId: string; nodeId: string; flowConfig: AcademicFlowConfig;
  config: AnswerSheetConfig; gradingKey: AnswerSheetPrivateKey; authoring?: AnswerSheetAuthoring;
  formSources: AnswerSheetFormConditionSource[]; disabled: boolean;
  onApply: (config: AnswerSheetConfig, key: AnswerSheetPrivateKey, authoring?: AnswerSheetAuthoring) => void;
}) {
  const [text, setText] = useState(authoring?.manuscript ?? "");
  const [candidate, setCandidate] = useState<Compiled | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [description, setDescription] = useState("");
  const [cards, setCards] = useState<ModelCard[]>([]);
  const [cardId, setCardId] = useState("");
  const [aiText, setAiText] = useState("");
  const [report, setReport] = useState<MigrationReport | null>(null);
  const [copyName, setCopyName] = useState("");
  const [migrationResult, setMigrationResult] = useState("");
  const [grades, setGrades] = useState<GradeRow[] | null>(null);
  const [answers, setAnswers] = useState<Record<string, unknown>>({});
  const [forms, setForms] = useState<Record<string, Record<string, unknown>>>({});
  const [states, setStates] = useState<Record<string, string>>({});
  const endpoint = "/api/workflows/" + encodeURIComponent(flowId) + "/nodes/" + encodeURIComponent(nodeId) + "/answer-sheet";
  const currentConfig = { ...flowConfig, nodes: flowConfig.nodes.map(n => n.id === nodeId ? { ...n, answerSheet: config } : n) };
  // Keep storage keys in requests, but use teacher-facing names in messages.
  const displayMessage = (message: string) => {
    const labels: [string, string][] = config.questions.flatMap((question, index) => [
      [question.id, `第 ${index + 1} 题`] as [string, string],
      ...(question.type === "fill_blank" ? [] : question.options.map((option, i) =>
        [option.id, `选项 ${i + 1}`] as [string, string])),
    ]);
    labels.push(...formSources.flatMap(field => [
      [field.nodeId, field.nodeTitle || "表单"] as [string, string],
      [field.fieldId, field.fieldLabel || "表单字段"] as [string, string],
    ]));
    return labels.sort((a, b) => b[0].length - a[0].length)
      .reduce((text, [id, label]) => text.split(id).join(label), message)
      .replace(/(?:[a-z]+-)?[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/gi, "关联项目");
  };
  const send = <T,>(operation: string, extra: object = {}) => request<T>(endpoint + "/authoring", {
    method: "POST", body: JSON.stringify({ config: currentConfig, operation, ...extra }),
  });
  const perform = async (action: () => Promise<void>) => {
    setBusy(true); setError(""); setNotice("");
    try { await action(); } catch (cause) { setError(cause instanceof Error ? cause.message : "操作失败，请重试"); }
    finally { setBusy(false); }
  };
  useEffect(() => { setCandidate(null); setStates({}); setReport(null); }, [config, gradingKey]);
  useEffect(() => {
    try {
      const next = projectAnswerSheetAnswers(config, answers, forms);
      if (JSON.stringify(next) !== JSON.stringify(answers)) setAnswers(next);
      setStates({});
    } catch { setStates({}); }
  }, [config, forms]);
  let ruleError = "";
  if (config.displayRules) {
    try { validateDisplayRules(config.displayRules, config.questions, (config.displaySources ?? []).map(form => ({ ...form, infoFields: normalizeFormFields(form.infoFields) }))); }
    catch (cause) { ruleError = cause instanceof Error ? cause.message : "显示规则无效"; }
  }
  const updateText = (next: string) => { setText(next); setCandidate(null); };
  const compile = () => perform(async () => {
    const result = await send<Compiled>("compile", { manuscript: text });
    setCandidate(result);
  });
  const refreshText = () => perform(async () => {
    const result = await send<{ manuscript: string }>("export", { gradingKey });
    updateText(result.manuscript);
  });
  return <section className="answer-sheet-workbench">
    {mode === "text" ? <>
      {authoring?.stale ? <p role="status">结构化内容已更新，保存的原稿需要重新核对。可从当前结构生成题稿。</p> : null}
      <button type="button" disabled={busy} onClick={() => void refreshText()}>从当前结构生成题稿</button>
      <label>教师题稿
        <textarea className="answer-sheet-manuscript" value={text} disabled={disabled || busy}
          placeholder={"答题卡：数据结构测验\n计分：百分均分\nquestion q1 single_choice:\n题干：栈是否后进先出？\nA：是\nB：否\n答案：A"}
          onChange={e => updateText(e.target.value)} spellCheck={false} />
      </label>
      <details><summary>编写格式</summary>
        <p>题目可写“题目 q1：”与“类型：单选题”，也可写“question q1 single_choice:”。支持单选、多选、精确填空。多行题干或答案用“|”，后续行缩进两格。</p>
        <pre>{"显示规则：\nshow q2 when q1 == A\n当 q1 选择“是”时，显示 q2\nshow q3 when (q1 == A and q2 contains B)"}</pre>
        <p>字段及选项从当前流程绑定。题稿中的标准答案仅供教师编辑。</p>
        {formSources.map(field => <p key={field.nodeId + field.fieldId}>
          {field.nodeTitle} · {field.fieldLabel}
        </p>)}
      </details>
      <button type="button" disabled={disabled || busy || !text.trim()} onClick={() => void compile()}>解析题稿</button>
      {candidate ? <section role="status">
        <p>解析得到 {candidate.impact.questionCount} 题，其中 {candidate.impact.conditionalCount} 题按条件显示。采用后将替换当前题目、规则和标准答案。</p>
        <button type="button" disabled={disabled || busy} onClick={() => {
          onApply(candidate.config, candidate.gradingKey, candidate.authoring);
          setCandidate(null); setNotice("已采用解析结果，请保存流程草稿后发布。");
        }}>确认采用解析结果</button>
      </section> : null}
      <details><summary>AI 辅助编写</summary>
        <button type="button" disabled={disabled || busy} onClick={() => void perform(async () => {
          const result = await modelCardsApi.list(); setCards(result.cards.filter(card => card.hasApiKey));
          if (!result.cards.some(card => card.hasApiKey)) setNotice("请先在模型管理中配置自己的模型卡。");
        })}>加载我的模型卡</button>
        <select aria-label="生成模型" disabled={disabled || busy} value={cardId} onChange={e => setCardId(e.target.value)}>
          <option value="">选择模型卡</option>{cards.map(card => <option key={card.id} value={card.id}>{card.name}</option>)}
        </select>
        <label>出题描述<textarea value={description} disabled={disabled || busy} onChange={e => setDescription(e.target.value)} /></label>
        <button type="button" disabled={disabled || busy || !cardId || !description.trim()} onClick={() => void perform(async () => {
          const result = await send<{ manuscript: string }>("generate", { modelCardId: cardId, description });
          setAiText(result.manuscript);
        })}>生成候选题稿</button>
        {aiText ? <><pre className="answer-sheet-ai-candidate">{aiText}</pre>
          <button type="button" disabled={disabled || busy} onClick={() => {
            updateText(aiText); setAiText(""); setNotice("候选已放入编辑区，核对后解析并确认采用。");
          }}>放入编辑区核对</button></> : null}
      </details>
    </> : <details className="answer-sheet-tool-panel"><summary>显示条件<span>按作答情况决定题目是否显示</span></summary><AnswerSheetRuleEditor config={config} formSources={formSources} disabled={disabled || busy}
      onChange={next => {
        // Refresh the authorized definition snapshot when the teacher changes a rule.
        const nodeIds = new Set(formSources.map(field => field.nodeId));
        const displaySources = flowConfig.nodes.filter(n => nodeIds.has(n.id) && n.kind === "form")
          .map(n => ({ id: n.id, kind: "form" as const, title: n.title, infoFields: n.infoFields ?? [] }));
        onApply({ ...next, displaySources }, gradingKey, authoring ? { ...authoring, stale: true } : undefined);
      }} /></details>}
    <details className="answer-sheet-tool-panel"><summary>模拟作答预览<span>发布前检查题目与条件</span></summary>
      <p>选择模拟表单值并作答，核对各题显示状态。</p>
      {formSources.map(field => {
        const value = forms[field.nodeId]?.[field.fieldId];
        const set = (next: unknown) => setForms(current => ({
          ...current, [field.nodeId]: { ...current[field.nodeId], [field.fieldId]: next },
        }));
        return <label key={field.nodeId + field.fieldId}>{field.nodeTitle} · {field.fieldLabel}
          {field.options.length ? <select aria-label={field.fieldLabel} multiple={field.fieldType === "checkbox"}
            value={field.fieldType === "checkbox"
              ? (value as { selectedOptionIds?: string[] })?.selectedOptionIds ?? []
              : (value as { selectedOptionId?: string })?.selectedOptionId ?? ""}
            onChange={e => set(field.fieldType === "checkbox"
              ? { selectedOptionIds: Array.from(e.target.selectedOptions, o => o.value) }
              : e.target.value ? { selectedOptionId: e.target.value } : undefined)}>
            <option value="">未通过／未知</option>
            {field.options.map(o => <option key={o.id} value={o.id}>{o.label}</option>)}
          </select> : <input value={typeof value === "string" ? value : ""} placeholder="未通过／未知"
            onChange={e => set(e.target.value || undefined)} />}
          <span>{value === undefined ? "来源未知" : "已通过的模拟字段"}</span>
          <button type="button" onClick={() => set(field.fieldType === "checkbox" ? { selectedOptionIds: [] }
            : field.fieldType === "radio" ? { selectedOptionId: "" } : "")}>设为空值</button>
          <button type="button" onClick={() => set(undefined)}>设为未知</button>
        </label>;
      })}
      {ruleError ? null : <RuntimeAnswerSheet instanceId={"teacher-simulation-" + nodeId}
        node={{ ...flowConfig.nodes.find(n => n.id === nodeId)!, answerSheet: config }}
        errors={{}} payload={{ answers }} formValues={forms} readonly={false} onChange={next => {
          setAnswers(next); setStates({});
        }} />}
      <button type="button" disabled={busy || !config.displayRules || Boolean(ruleError)} onClick={() => void perform(async () => {
        const result = await send<{ states: Record<string, string>; answers: Record<string, unknown> }>("preview", { answers, forms });
        setStates(result.states); setAnswers(result.answers);
      })}>校验模拟结果</button>
      {Object.entries(states).map(([id, state]) => {
        const index = config.questions.findIndex(question => question.id === id);
        return <p key={id}>{index >= 0 ? `第 ${index + 1} 题` : "已移除的题目"} · {state === "true" ? "显示" : state === "false" ? "隐藏" : "来源未知，暂不显示"}</p>;
      })}
    </details>
    <details className="answer-sheet-tool-panel"><summary>成绩管理<span>查看与导出已发布题卡的成绩</span></summary>
      <button type="button" disabled={busy} onClick={() => void perform(async () => {
        const result = await request<{ rows: GradeRow[] }>(endpoint + "/grades");
        setGrades(result.rows);
      })}>加载已发布题卡成绩</button>
      {grades ? <><a href={endpoint + "/grades?format=csv"} download>导出成绩 CSV</a>
        <div className="answer-sheet-grade-table"><table><thead><tr><th>学号</th><th>姓名</th><th>成绩</th></tr></thead>
          <tbody>{grades.map(row => <tr key={row.studentNo}><td>{row.studentNo}</td><td>{row.name}</td>
            <td>{row.unavailableReason ? displayMessage(row.unavailableReason) : (row.score === null ? "尚无成绩" : row.score + " / " + row.maxScore)}</td></tr>)}</tbody>
        </table></div></> : null}
    </details>
    <details className="answer-sheet-tool-panel answer-sheet-maintenance"><summary>高级维护<span>旧版题卡转换与条件来源更新</span></summary>
      <p className="answer-sheet-tool-hint">仅在使用旧版题卡或上游表单发生变化时操作。</p>
      <button type="button" disabled={busy} onClick={() => void perform(async () => {
        setReport(await request<MigrationReport>(endpoint + "/migration"));
      })}>生成已保存草稿的迁移报告</button>
      {report ? <>
        <p>检查 {report.questionIds.length} 题，{report.conditionalIds.length} 题带旧版条件。
          {report.alreadyMigrated ? "已采用新版规则。" : report.strategy === "copy" ? "确认后创建独立流程副本。" : "确认后转换已保存草稿。"}</p>
        {report.blockers.map(message => <p role="alert" key={message}>{displayMessage(message)}</p>)}
        {report.publishedScan ? <section>
          <p>最近发布版本检查 {report.publishedScan.questionIds.length} 题，{report.publishedScan.conditionalIds.length} 题带旧版条件。</p>
          {report.publishedScan.blockers.map(message => <p role="status" key={message}>发布版本需人工确认 · {displayMessage(message)}</p>)}
        </section> : null}
        {report.receipt ? <section>
          <p>教师已于 {new Date(report.receipt.confirmedAt).toLocaleString("zh-CN")} 确认。
            {report.receipt.rolledBackAt ? "已于 " + report.receipt.rolledBackAt + " 回退。" : ""}</p>
          {report.receipt.sourceVersionId ? <p>迁移已保留原流程和原发布版本。
            可从流程列表继续使用原流程，并通过既有归档入口停用迁移副本。</p> : null}
        </section> : null}
        {report.canRollback ? <button type="button" disabled={busy || Boolean(migrationResult)} onClick={() => void perform(async () => {
          await request(endpoint + "/migration/rollback", {
            method: "POST", body: JSON.stringify({ fingerprint: report.fingerprint }),
          });
          setMigrationResult("草稿已回退，请返回流程列表重新打开并核对。");
          setReport(null);
        })}>确认回退至迁移前草稿</button> : null}
        {report.canApply ? <>
          {report.strategy === "copy" ? <label>副本名称<input value={copyName} maxLength={120} onChange={e => setCopyName(e.target.value)} /></label> : null}
          <p>请先保存页面中的编辑。此操作转换已保存的草稿，并保留题目与选项的关联。</p>
          <button type="button" disabled={busy || Boolean(migrationResult)} onClick={() => void perform(async () => {
            const result = await request<{ id: string; name: string }>(endpoint + "/migration", {
              method: "POST", body: JSON.stringify({ fingerprint: report.fingerprint, name: copyName }),
            });
            setMigrationResult("迁移已完成，请返回流程列表重新打开“" + result.name + "”，核对后通过发布入口发布。");
          })}>确认执行迁移</button>
        </> : null}
      </> : null}
      {migrationResult ? <p role="status">{migrationResult}</p> : null}
    {mode === "structured" && config.displayRules ? <button type="button" disabled={disabled || busy}
      onClick={() => {
        const nodeIds = new Set(formSources.map(f => f.nodeId));
        onApply({ ...config, displaySources: flowConfig.nodes.filter(n => nodeIds.has(n.id) && n.kind === "form")
          .map(n => ({ id: n.id, kind: "form" as const, title: n.title, infoFields: n.infoFields ?? [] })) }, gradingKey,
          authoring ? { ...authoring, stale: true } : undefined);
        setNotice("已更新来源定义，请核对显示规则后保存。");
      }}>更新条件来源</button> : null}
    </details>
    {busy ? <p role="status">处理中…</p> : null}
    {ruleError ? <p className="answer-sheet-editor-error" role="alert">{displayMessage(ruleError)}</p> : null}
    {error ? <p className="answer-sheet-editor-error" role="alert">{displayMessage(error)}</p> : null}
    {notice ? <p role="status">{notice}</p> : null}
  </section>;
}
