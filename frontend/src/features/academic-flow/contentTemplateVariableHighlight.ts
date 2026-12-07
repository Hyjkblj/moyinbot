import type { AcademicFlowNode } from "../../types";

export type ContentTemplateVariableStatus = "matched" | "ambiguous" | "unavailable";

/**
 * Teacher-visible field metadata only. Values are deliberately absent: the
 * editor can explain what a variable means without revealing a student's
 * private memory or testing whether a particular student has that value.
 */
export type MemoryFieldDescriptor = {
  key: string;
  label: string;
  semanticKeys?: string[];
};

export type ContentTemplateVariableHighlight = {
  name: string;
  start: number;
  end: number;
  status: ContentTemplateVariableStatus;
  matchedField?: MemoryFieldDescriptor;
  candidates: MemoryFieldDescriptor[];
};

export type MarkdownSourceHighlightSegment = {
  text: string;
  highlight?: ContentTemplateVariableHighlight;
};

export function contentTemplateFieldsFromNodes(nodes: readonly AcademicFlowNode[]): MemoryFieldDescriptor[] {
  const fields = new Map<string, MemoryFieldDescriptor>();
  fields.set("identity:name", { key: "identity:name", label: "学生姓名", semanticKeys: ["姓名", "本人姓名"] });
  fields.set("identity:studentNo", { key: "identity:studentNo", label: "学生学号", semanticKeys: ["学号", "学籍号"] });
  for (const node of nodes) {
    if (node.kind !== "form") continue;
    node.infoFields.forEach((field, index) => {
      const label = (typeof field === "string" ? field : field.label).trim();
      if (!label) return;
      const normalized = normalizeSemanticText(label);
      if (!fields.has(normalized)) {
        fields.set(normalized, {
          key: `${node.id}:${typeof field === "string" ? index : field.id}`,
          label,
          semanticKeys: node.title.trim() ? [`${node.title} ${label}`] : [],
        });
      }
    });
  }
  return [...fields.values()];
}

const PREFIXES = /^(?:学生|本人|所学|所属|当前|登记|填写|项目)/u;
const SUFFIXES = /(?:名称|姓名|名字|信息|字段|内容|名)$/u;
const PUNCTUATION = /[\s\p{P}\p{S}_]+/gu;
const SEMANTIC_ALIASES = [
  ["导师", "指导教师", "指导老师", "导师姓名", "指导教师姓名"],
  ["专业", "所学专业", "专业名称"],
  ["姓名", "学生姓名", "本人姓名"],
  ["学号", "学生学号", "学籍号"],
  ["班级", "学生班级", "所在班级"],
  ["电话", "联系电话", "手机号码", "手机号"],
];

function normalizeSemanticText(value: string): string {
  return value.normalize("NFKC").replace(PUNCTUATION, "").toLowerCase();
}

function semanticForms(value: string): string[] {
  const normalized = normalizeSemanticText(value);
  const forms = new Set([normalized]);
  let current = normalized;
  for (let count = 0; count < 2; count += 1) {
    const next = current.replace(PREFIXES, "").replace(SUFFIXES, "");
    if (!next || next === current) break;
    forms.add(next);
    current = next;
  }
  const values = [...forms].filter(Boolean);
  for (const aliases of SEMANTIC_ALIASES) {
    const normalizedAliases = aliases.map(normalizeSemanticText);
    if (values.some((form) => normalizedAliases.includes(form))) values.push(...normalizedAliases);
  }
  return [...new Set(values)];
}

function candidateForms(field: MemoryFieldDescriptor): string[] {
  return [field.label, ...(field.semanticKeys ?? [])].flatMap(semanticForms);
}

function scoreVariable(name: string, field: MemoryFieldDescriptor): number {
  const variableForms = semanticForms(name);
  const fieldForms = candidateForms(field);
  let score = 0;
  for (const variable of variableForms) {
    for (const candidate of fieldForms) {
      if (variable === candidate) score = Math.max(score, 100);
      else if (variable.length >= 2 && candidate.length >= 2
        && (variable.includes(candidate) || candidate.includes(variable))) {
        score = Math.max(score, 70);
      }
    }
  }
  return score;
}

function variableName(raw: string): string {
  return raw.split("|")[0]?.trim() ?? "";
}

function isInsideFencedCode(source: string, offset: number): boolean {
  let fenced = false;
  let cursor = 0;
  for (const line of source.split(/(?<=\n)/u)) {
    const end = cursor + line.length;
    if (offset >= cursor && offset < end) return fenced;
    if (/^\s{0,3}(`{3,}|~{3,})/u.test(line)) fenced = !fenced;
    cursor = end;
  }
  return fenced;
}

function isInsideInlineCode(source: string, offset: number): boolean {
  const lineStart = source.lastIndexOf("\n", offset - 1) + 1;
  const line = source.slice(lineStart, offset);
  let ticks = 0;
  for (let index = 0; index < line.length; index += 1) {
    if (line[index] !== "`") continue;
    let run = 1;
    while (line[index + run] === "`") run += 1;
    ticks = ticks === run ? 0 : ticks === 0 ? run : ticks;
    index += run - 1;
  }
  return ticks > 0;
}

/**
 * Finds only real template variables and assigns a semantic status to each.
 * The best score must be unique; otherwise the editor marks the token as
 * ambiguous and leaves the choice to the teacher.
 */
export function findContentTemplateVariableHighlights(
  source: string,
  fields: readonly MemoryFieldDescriptor[],
): ContentTemplateVariableHighlight[] {
  const result: ContentTemplateVariableHighlight[] = [];
  const pattern = /\{\{([\s\S]*?)\}\}/gu;
  for (const match of source.matchAll(pattern)) {
    const start = match.index ?? 0;
    if (isInsideFencedCode(source, start) || isInsideInlineCode(source, start)) continue;
    const name = variableName(match[1] ?? "");
    if (!name) continue;
    const ranked = fields
      .map((field) => ({ field, score: scoreVariable(name, field) }))
      .filter((item) => item.score > 0)
      .sort((left, right) => right.score - left.score);
    const bestScore = ranked[0]?.score ?? 0;
    const best = ranked.filter((item) => item.score === bestScore).map((item) => item.field);
    result.push({
      name,
      start,
      end: start + match[0].length,
      status: best.length === 0 ? "unavailable" : best.length === 1 ? "matched" : "ambiguous",
      ...(best.length === 1 ? { matchedField: best[0] } : {}),
      candidates: best,
    });
  }
  return result;
}

/** Splits source into exact, lossless text ranges for editor-only highlighting. */
export function markdownSourceHighlightSegments(
  source: string,
  fields: readonly MemoryFieldDescriptor[],
): MarkdownSourceHighlightSegment[] {
  const highlights = findContentTemplateVariableHighlights(source, fields);
  if (highlights.length === 0) return [{ text: source }];

  const segments: MarkdownSourceHighlightSegment[] = [];
  let cursor = 0;
  for (const highlight of highlights) {
    if (highlight.start > cursor) {
      segments.push({ text: source.slice(cursor, highlight.start) });
    }
    segments.push({
      text: source.slice(highlight.start, highlight.end),
      highlight,
    });
    cursor = highlight.end;
  }
  if (cursor < source.length) segments.push({ text: source.slice(cursor) });
  return segments;
}
