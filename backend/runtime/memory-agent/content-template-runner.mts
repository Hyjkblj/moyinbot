import { compileTemplate } from './core/plugins/content-template/compiler.ts';
import { renderTemplate } from './core/plugins/content-template/render.ts';
import { resolveTemplateVariables } from './core/plugins/content-template/resolve.ts';
import { DeepSeekProvider } from './core/core/llm/deepseek-provider.js';
import { buildDecompositionPrompt } from './core/plugins/memory/semantic-parts.js';
const PREDICATE_PATTERN = /^[a-z][a-z0-9_]{0,63}$/u

function verifyParts(original: string, payload: unknown, allowed: string[]) {
  const rows = (payload as { parts?: unknown })?.parts
  if (!Array.isArray(rows) || rows.length > 8 || rows.length < 2) return []
  const accepted: { predicate: string; label: string; value: string; span: [number, number] }[] = []
  for (const row of rows) {
    if (!row || typeof row !== "object") return []
    const { predicate, label, value, span } = row as Record<string, unknown>
    if (typeof predicate !== "string" || !PREDICATE_PATTERN.test(predicate) || !allowed.includes(predicate)) return []
    if (typeof label !== "string" || !label.trim() || label.length > 64) return []
    if (typeof value !== "string" || !value.trim() || value.trim() !== value || value.length > 512) return []
    if (!Array.isArray(span) || span.length !== 2 || span.some(n => typeof n !== "number" || !Number.isInteger(n))) return []
    const [start, end] = span as [number, number]
    if (start < 0 || end > original.length || start >= end) return []
    if (original.slice(start, end) !== value) return []
    if (original.indexOf(value) !== original.lastIndexOf(value)) return []
    if (value === original) return []
    accepted.push({ predicate, label, value, span: [start, end] })
  }
  accepted.sort((a, b) => a.span[0] - b.span[0])
  let cursor = 0
  for (const part of accepted) {
    if (part.span[0] !== cursor) return []
    cursor = part.span[1]
  }
  return cursor === original.length ? accepted : []
}

const chunks = [];
let size = 0;
try {
  for await (const part of process.stdin) {
    size += part.length;
    if (size > 192 * 1024) throw new Error('Template request limit');
    chunks.push(part);
  }
  const request = JSON.parse(Buffer.concat(chunks).toString('utf8'));
  const template = request.action === 'resolve_workbook' ? null : compileTemplate(request.source);
  let result;
  if (request.action === 'compile') result = { template, fallback: renderTemplate(template, {}) };
  else if (request.action === 'preview') result = { rendered: renderTemplate(template, request.values ?? {}) };
  else if (request.action === 'resolve' || request.action === 'resolve_workbook') {
    const baseUrl = process.env.DEEPSEEK_BASE_URL;
    const apiKey = process.env.DEEPSEEK_API_KEY;
    const model = process.env.DSH_MODEL;
    let provider;
    if (baseUrl && apiKey && model) {
      const url = new URL(baseUrl);
      if (url.protocol !== 'https:' || url.username || url.password || url.search || url.hash) throw new Error('Invalid model URL');
      provider = new DeepSeekProvider({ baseUrl, apiKey });
    }
    const workbook = request.action === 'resolve_workbook';
    const variables = workbook ? request.fields.map(field => ({
      name: field.fieldId, query: field.predicate || field.fieldLabel, type: field.dataType,
      qualifiers: {}, field: field.fieldLabel, worksheet: field.sheetName, task: request.context,
    })) : template.variables.filter(v => !Object.hasOwn(request.identityValues ?? {}, v.name));
    const resolved = await resolveTemplateVariables({ variables,
      candidates: request.candidates ?? [], allowed: request.allowed ?? {} }, provider, model,
      AbortSignal.timeout(Number(process.env.MOYIN_TEMPLATE_TIMEOUT_MS ?? 30000)));
    const values = { ...resolved.values, ...(request.identityValues ?? {}) };
    result = workbook ? { values, dependencies: resolved.dependencies }
      : { rendered: renderTemplate(template, values), values, dependencies: resolved.dependencies };
  }
  else if (request.action === 'identify_workbook_fields') {
    const baseUrl = process.env.DEEPSEEK_BASE_URL;
    const apiKey = process.env.DEEPSEEK_API_KEY;
    const model = process.env.DSH_MODEL;
    if (!baseUrl || !apiKey || !model) throw new Error('Model is not configured');
    const url = new URL(baseUrl);
    if (url.protocol !== 'https:' || url.username || url.password || url.search || url.hash) throw new Error('Invalid model URL');
    const provider = new DeepSeekProvider({ baseUrl, apiKey });
    const requested = Array.isArray(request.sheets) ? request.sheets.slice(0, 8) : [];
    const lines = [];
    for (const sheet of requested) {
      const name = typeof sheet?.name === 'string' ? sheet.name.slice(0, 31) : '';
      const cells = Array.isArray(sheet?.cells) ? sheet.cells.slice(0, 400) : [];
      for (const cell of cells) {
        if (typeof cell?.ref !== 'string' || typeof cell?.value !== 'string') continue;
        lines.push(name + '!' + cell.ref + '=' + cell.value.slice(0, 60));
      }
    }
    const prompt = [
      'You read a spreadsheet grid and identify header rows.',
      'A header row is a row of column labels whose cells below are meant to be filled in.',
      'Return JSON only: {"headers":[{"sheetName":"...","row":1,"columns":[{"headerCell":"A1","label":"...","targetCell":"A2","dataType":"text"}]}]}',
      'Use uppercase A1 addresses. dataType is one of text, number, boolean, date.',
      'Skip any column whose cell below the header already holds a value. At most 20 columns in total.',
      'Context: ' + String(request.context ?? '').slice(0, 120),
      'Grid:',
      ...lines,
    ].join('\n');
    const reply = await provider.complete({ messages: [{ role: 'user', content: prompt }] },
      { signal: AbortSignal.timeout(Number(process.env.MOYIN_TEMPLATE_TIMEOUT_MS ?? 30000)) });
    const text = typeof reply === 'string' ? reply : String(reply?.content ?? '');
    const match = text.match(/\{[\s\S]*\}/);
    if (!match) throw new Error('Model returned no JSON');
    result = JSON.parse(match[0]);
  }
  else if (request.action === 'decompose_semantic_value') {
    const original = typeof request.value === 'string' ? request.value : '';
    const allowed = Array.isArray(request.predicates) ? request.predicates.filter(p => typeof p === 'string').slice(0, 64) : [];
    if (original.length < 2 || original.length > 2000 || allowed.length === 0) { result = { parts: [] }; }
    else {
      const baseUrl = process.env.DEEPSEEK_BASE_URL;
      const apiKey = process.env.DEEPSEEK_API_KEY;
      const model = process.env.DSH_MODEL;
      if (!baseUrl || !apiKey || !model) throw new Error('Model is not configured');
      const url = new URL(baseUrl);
      if (url.protocol !== 'https:' || url.username || url.password || url.search || url.hash) throw new Error('Invalid model URL');
      const provider = new DeepSeekProvider({ baseUrl, apiKey });
      const prompt = buildDecompositionPrompt(original, allowed);
      const reply = await provider.complete({ messages: [{ role: 'user', content: prompt }] },
        { signal: AbortSignal.timeout(Number(process.env.MOYIN_TEMPLATE_TIMEOUT_MS ?? 30000)) });
      const text = typeof reply === 'string' ? reply : String(reply?.content ?? '');
      const match = text.match(/\{[\s\S]*\}/);
      result = { parts: match ? verifyParts(original, JSON.parse(match[0]), allowed) : [] };
    }
  }
  else throw new Error('Unknown template action');
  process.stdout.write(JSON.stringify({ ok: true, ...result }));
} catch (error) {
  process.stdout.write(JSON.stringify({ ok: false, error: {
    code: error?.name === 'TemplateError' ? 'template_invalid' : 'template_runtime_unavailable',
    message: error?.name === 'TemplateError' ? error.message : '模板处理暂不可用',
    line: error?.line ?? 1, column: error?.column ?? 1,
  } }));
}