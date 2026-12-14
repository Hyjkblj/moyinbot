/** Teacher draft preview contract. Accept only a V1 tree already bound and checked by the host. */
export type RuleSource =
  | { kind: "question"; questionId: string }
  | { kind: "form_field"; nodeId: string; fieldId: string };

export type ConditionAtom = { source: RuleSource } & (
  | { operator: "equals" | "not_equals" | "contains" | "not_contains"; value: string }
  | { operator: "in"; value: [string, ...string[]] }
  | { operator: "is_answered" | "is_empty"; value?: never }
);

export type DisplayCondition =
  | ConditionAtom
  | { all: [DisplayCondition, ...DisplayCondition[]]; any?: never }
  | { any: [DisplayCondition, ...DisplayCondition[]]; all?: never };

export type DisplayRulesV1 = {
  conditionVersion: 1;
  visibleWhen: Record<string, DisplayCondition>;
};

export type Truth = "true" | "false" | "unknown";
type SourceDefinition = {
  id: string;
  type: "single_choice" | "multiple_choice" | "fill_blank" | "radio" | "checkbox" | "text" | "textarea";
  options?: ReadonlyArray<{ id: string }>;
  allowOther?: boolean;
  blanks?: ReadonlyArray<{ id: string }>;
};
type Form = { id: string; infoFields: readonly SourceDefinition[] };
type Answers = Record<string, unknown>;

function hasOwn(value: object, key: string): boolean {
  return Object.prototype.hasOwnProperty.call(value, key);
}

function normalize(text: string) {
  return text.replace(/\r\n?/g, "\n").normalize("NFC").trim();
}

function read(source: SourceDefinition, input: unknown): string | string[] | undefined {
  if (source.type === "text" || source.type === "textarea") {
    return typeof input === "string" ? normalize(input) : undefined;
  }
  if (typeof input !== "object" || input === null || Array.isArray(input)) return undefined;
  const answer = input as Answers;
  if (["single_choice", "multiple_choice", "fill_blank"].includes(source.type)
      && Object.keys(answer).length !== 1) return undefined;
  if (source.type === "fill_blank") {
    if (source.blanks?.length) {
      const values = answer.blankValues;
      if (!values || typeof values !== "object" || Array.isArray(values)) return undefined;
      const record = values as Answers;
      const ids = new Set(source.blanks.map(blank => blank.id));
      if (Object.entries(record).some(([id, value]) => !ids.has(id) || typeof value !== "string")) return undefined;
      return source.blanks.every(blank => normalize((record[blank.id] as string | undefined) ?? "")) ? "answered" : "";
    }
    return typeof answer.answerMarkdown === "string" ? normalize(answer.answerMarkdown) : undefined;
  }
  const options = new Set(source.options?.map(item => item.id));
  if (source.allowOther) options.add("other");
  const valid = (id: unknown): id is string => typeof id === "string" && options.has(id);
  if (source.type === "radio" || source.type === "single_choice") {
    const id = answer.selectedOptionId;
    if (id === null || id === "") return "";
    return valid(id) ? id : undefined;
  }
  if (source.type !== "checkbox" && source.type !== "multiple_choice") return undefined;
  const ids = answer.selectedOptionIds;
  return Array.isArray(ids) && ids.every(valid) && new Set(ids).size === ids.length ? ids : undefined;
}

function compare(atom: ConditionAtom, value: ReturnType<typeof read>): Truth {
  if (value === undefined) return "unknown";
  if (atom.operator === "is_empty") return value.length ? "false" : "true";
  if (atom.operator === "is_answered") return value.length ? "true" : "false";
  if (!value.length) return "unknown";
  switch (atom.operator) {
    case "equals": return value === atom.value ? "true" : "false";
    case "not_equals": return value !== atom.value ? "true" : "false";
    case "in": return typeof value === "string" && atom.value.includes(value) ? "true" : "false";
    case "contains": return value.includes(atom.value) ? "true" : "false";
    case "not_contains": return value.includes(atom.value) ? "false" : "true";
    default: throw new Error("无法识别条件比较方式");
  }
}

/** Sample values only. Forms have already been normalized to field IDs by the caller. */
export function previewAnswerSheetRules(
  rules: DisplayRulesV1,
  questions: readonly SourceDefinition[],
  forms: readonly Form[],
  answers: Answers,
  approvedForms: Record<string, Answers>,
) {
  if (rules.conditionVersion !== 1) throw new Error("无法识别条件协议版本");
  const sources = new Map(questions.map(q => [q.id, q]));
  const targets = Object.keys(rules.visibleWhen);
  if (sources.size !== questions.length || targets.some(id => !sources.has(id))) {
    throw new Error("题目标识重复或显示目标题目不存在");
  }
  if (targets.length === questions.length) throw new Error("至少需要一道始终显示的题目");
  const fields = new Map(forms.map(form => [
    form.id, new Map(form.infoFields.map(field => [field.id, field])),
  ]));
  const outcomes = new Map<string, Truth>();
  const visibleIds: string[] = [];
  const entries: Array<[string, unknown]> = [];

  function evaluate(tree: DisplayCondition): Truth {
    if ("source" in tree) {
      const ref = tree.source;
      if (ref.kind === "question") {
        if (!outcomes.has(ref.questionId)) throw new Error("只能引用前序题目");
        if (outcomes.get(ref.questionId) !== "true") return "unknown";
        const def = sources.get(ref.questionId);
        if (!def) throw new Error("前序题目不存在");
        return compare(tree, hasOwn(answers, def.id) ? read(def, answers[def.id]) : "");
      }
      if (ref.kind !== "form_field") throw new Error("条件来源无效");
      const field = fields.get(ref.nodeId)?.get(ref.fieldId);
      if (!field) throw new Error("上游字段不存在");
      const row = hasOwn(approvedForms, ref.nodeId) ? approvedForms[ref.nodeId] : undefined;
      const raw = row && hasOwn(row, ref.fieldId) ? row[ref.fieldId] : undefined;
      return compare(tree, read(field, raw));
    }
    const children = tree.all ?? tree.any;
    if (!children?.length || (tree.all && tree.any)) throw new Error("逻辑组无效");
    const values = children.map(evaluate);
    if (tree.all && values.includes("false")) return "false";
    if (tree.any && values.includes("true")) return "true";
    if (values.includes("unknown")) return "unknown";
    return tree.all ? "true" : "false";
  }

  for (const { id } of questions) {
    const state = hasOwn(rules.visibleWhen, id) ? evaluate(rules.visibleWhen[id]) : "true";
    outcomes.set(id, state);
    if (state !== "true") continue;
    visibleIds.push(id);
    if (hasOwn(answers, id)) entries.push([id, answers[id]]);
  }
  return { states: Object.fromEntries(outcomes), visibleIds, answers: Object.fromEntries(entries) };
}

/** Structural diagnostics for the editor. The server repeats all checks on save/publish. */
export function validateDisplayRules(
  rules: DisplayRulesV1, questions: readonly SourceDefinition[], forms: readonly Form[],
): void {
  if (rules.conditionVersion !== 1) throw new Error("显示规则版本无效");
  const ids = new Set(questions.map(q => q.id));
  if (Object.keys(rules.visibleWhen).length >= questions.length) throw new Error("至少需要一道始终显示的题目");
  for (const [target, condition] of Object.entries(rules.visibleWhen)) {
    if (!ids.has(target)) throw new Error("显示规则引用了已删除的题目 " + target);
    let atoms = 0;
    const visit = (tree: DisplayCondition, depth: number) => {
      const children = "all" in tree && tree.all ? tree.all : "any" in tree && tree.any ? tree.any : null;
      if (children) {
        if (depth >= 4 || !children.length || children.length > 32) throw new Error("条件组超过层数或数量限制");
        children.forEach(child => visit(child, depth + 1));
        return;
      }
      if (++atoms > 32) throw new Error("每道题最多允许 32 个条件");
      const atom = tree as ConditionAtom;
      const source = atom.source.kind === "question"
        ? questions.find((q, i) => atom.source.kind === "question" && q.id === atom.source.questionId
          && i < questions.findIndex(item => item.id === target))
        : forms.find(f => atom.source.kind === "form_field" && f.id === atom.source.nodeId)?.infoFields
          .find(f => atom.source.kind === "form_field" && f.id === atom.source.fieldId);
      if (!source) throw new Error(target + " 的条件来源失效或引用了后序题目");
      const presence = ["is_empty", "is_answered"];
      const allowed = source.type === "fill_blank" ? presence
        : ["multiple_choice", "checkbox"].includes(source.type) ? [...presence, "contains", "not_contains"]
        : ["single_choice", "radio"].includes(source.type) ? [...presence, "equals", "not_equals", "in"]
        : [...presence, "equals", "not_equals", "in", "contains", "not_contains"];
      if (!allowed.includes(atom.operator)) throw new Error(target + " 的比较方式与来源题型不匹配");
      if (presence.includes(atom.operator)) return;
      const values = Array.isArray(atom.value) ? atom.value : [atom.value];
      if (!values.length || values.length > 32 || values.some(v => typeof v !== "string"
        || !normalize(v) || normalize(v) !== v || v.length > 500)) throw new Error(target + " 的比较值无效");
      if (new Set(values).size !== values.length) throw new Error(target + " 的候选值重复");
      const options = new Set(source.options?.map(o => o.id));
      if (source.allowOther) options.add("other");
      if (options.size && values.some(v => !options.has(v!))) throw new Error(target + " 的比较选项已失效");
    };
    visit(condition, 0);
  }
}
