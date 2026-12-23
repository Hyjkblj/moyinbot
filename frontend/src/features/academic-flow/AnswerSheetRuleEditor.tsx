import type { AnswerSheetConfig, AnswerSheetQuestion } from "../../types";
import type { ConditionAtom, DisplayCondition, RuleSource } from "./answerSheetRules";
import type { AnswerSheetFormConditionSource } from "./answerSheetConditions";

type Choice = { id: string; label: string };
type Source = { key: string; label: string; ref: RuleSource; type: string; options: Choice[] };
const names: Record<string, string> = {
  equals: "等于", not_equals: "不等于", contains: "包含", not_contains: "不包含",
  in: "属于列表", is_empty: "为空", is_answered: "已填写",
};
function operators(source?: Source) {
  if (!source) return ["is_answered"];
  if (source.type === "fill_blank") return ["is_answered", "is_empty"];
  if (["multiple_choice", "checkbox"].includes(source.type)) return ["contains", "not_contains", "is_answered", "is_empty"];
  if (["single_choice", "radio"].includes(source.type)) return ["equals", "not_equals", "in", "is_answered", "is_empty"];
  return Object.keys(names);
}
function atom(source: Source): ConditionAtom {
  return { source: source.ref, operator: "is_answered" };
}
function RuleTree({ value, sources, onChange, depth = 0 }: {
  value: DisplayCondition; sources: Source[]; onChange: (next: DisplayCondition) => void; depth?: number;
}) {
  const group = "all" in value && value.all ? "all" : "any" in value && value.any ? "any" : null;
  if (group) {
    const children = (value as { all?: DisplayCondition[]; any?: DisplayCondition[] })[group]!;
    const set = (next: DisplayCondition[], kind = group) => {
      const children = next as [DisplayCondition, ...DisplayCondition[]];
      onChange(kind === "all" ? { all: children } : { any: children });
    };
    return <fieldset className="answer-sheet-rule-group">
      <legend>条件组</legend>
      <select aria-label="组合方式" value={group} onChange={e => set(children, e.target.value as "all" | "any")}>
        <option value="all">全部满足（且）</option><option value="any">任一满足（或）</option>
      </select>
      {children.map((child, index) => <div key={index}>
        <RuleTree value={child} sources={sources} depth={depth + 1}
          onChange={next => set(children.map((item, i) => i === index ? next : item))} />
        <button type="button" disabled={children.length === 1}
          onClick={() => set(children.filter((_, i) => i !== index))}>移除此条件</button>
      </div>)}
      <button type="button" disabled={!sources.length || children.length >= 32}
        onClick={() => set([...children, atom(sources[0])])}>添加条件</button>
      <button type="button" disabled={children.length !== 1} onClick={() => onChange(children[0])}>取消分组</button>
    </fieldset>;
  }
  const current = value as ConditionAtom;
  const source = sources.find(s => s.ref.kind === current.source.kind && (s.ref.kind === "question"
    ? current.source.kind === "question" && s.ref.questionId === current.source.questionId
    : current.source.kind === "form_field" && s.ref.nodeId === current.source.nodeId && s.ref.fieldId === current.source.fieldId));
  const op = current.operator;
  const presence = op === "is_empty" || op === "is_answered";
  const changeOp = (operator: string) => {
    const first = source?.options[0]?.id ?? "";
    onChange({ source: current.source, operator,
      ...(["is_empty", "is_answered"].includes(operator) ? {} : { value: operator === "in" ? [first] : first }),
    } as ConditionAtom);
  };
  const updateValue = (next: string | string[]) => onChange({ ...current, value: next } as ConditionAtom);
  return <div className="answer-sheet-rule-atom">
    <select aria-label="条件来源" value={source?.key ?? ""} onChange={e => {
      const next = sources.find(s => s.key === e.target.value);
      if (next) onChange(atom(next));
    }}>
      <option value="" disabled>请选择有效来源</option>
      {sources.map(s => <option key={s.key} value={s.key}>{s.label}</option>)}
    </select>
    <select aria-label="判断方式" value={op} onChange={e => changeOp(e.target.value)}>
      {operators(source).map(item => <option key={item} value={item}>{names[item]}</option>)}
    </select>
    {!presence && source?.options.length ? <select aria-label="比较选项" multiple={op === "in"}
      value={op === "in" ? current.value as string[] : current.value as string}
      onChange={e => updateValue(op === "in" ? Array.from(e.target.selectedOptions, o => o.value) : e.target.value)}>
      <option value="" disabled>请选择选项</option>
      {source.options.map(option => <option key={option.id} value={option.id}>{option.label}</option>)}
    </select> : !presence ? <textarea aria-label="比较文字" placeholder={op === "in" ? "每行一个候选值" : "比较文字"}
      value={Array.isArray(current.value) ? current.value.join("\n") : current.value ?? ""}
      onChange={e => updateValue(op === "in" ? e.target.value.split("\n") : e.target.value)} /> : null}
    <span>{source ? source.label + " " + names[op] : "来源已失效，请重新选择"}</span>
    <button type="button" disabled={depth >= 4} onClick={() => onChange({ all: [current] })}>添加分组</button>
  </div>;
}

export function AnswerSheetRuleEditor({ config, formSources, onChange, disabled }: {
  config: AnswerSheetConfig; formSources: AnswerSheetFormConditionSource[];
  onChange: (next: AnswerSheetConfig) => void; disabled: boolean;
}) {
  if (!config.displayRules) return <p>当前题卡使用旧版条件，请先查看迁移报告，或在题稿模式重新编写并确认。</p>;
  const rules = config.displayRules;
  const setRule = (id: string, value?: DisplayCondition) => {
    const next = { ...rules.visibleWhen };
    if (value) next[id] = value;
    else delete next[id];
    onChange({ ...config, displayRules: { conditionVersion: 1, visibleWhen: next } });
  };
  return <fieldset disabled={disabled} className="answer-sheet-rule-editor">
    <legend>显示规则</legend>
    {config.questions.map((question, index) => {
      const earlier: Source[] = config.questions.slice(0, index).map((q: AnswerSheetQuestion, i) => ({
        key: "q:" + q.id, label: "第 " + (i + 1) + " 题",
        ref: { kind: "question", questionId: q.id }, type: q.type,
        options: q.type === "fill_blank" ? [] : q.options.map((o, optionIndex) => ({ id: o.id, label: o.content.trim() || `选项 ${optionIndex + 1}` })),
      }));
      const sources: Source[] = [...earlier, ...formSources.map(f => ({
        key: "f:" + JSON.stringify([f.nodeId, f.fieldId]),
        label: f.nodeTitle + " · " + f.fieldLabel,
        ref: { kind: "form_field" as const, nodeId: f.nodeId, fieldId: f.fieldId },
        type: f.fieldType, options: f.options,
      }))];
      const value = rules.visibleWhen[question.id];
      return <section key={question.id}>
        <strong>第 {index + 1} 题</strong>
        {value ? <><RuleTree value={value} sources={sources} onChange={next => setRule(question.id, next)} />
          <button type="button" onClick={() => setRule(question.id)}>改为始终显示</button></> :
          <><span>始终显示</span><button type="button" disabled={!sources.length}
            onClick={() => setRule(question.id, atom(sources[0]))}>设置显示条件</button></>}
      </section>;
    })}
    {Object.keys(rules.visibleWhen).filter(id => !config.questions.some(q => q.id === id)).map(id =>
      <p role="alert" key={id}>有一条规则关联的题目已被删除。<button type="button" onClick={() => setRule(id)}>移除失效规则</button></p>)}
  </fieldset>;
}
