import { compileTemplate } from './core/plugins/content-template/compiler.ts';
import { renderTemplate } from './core/plugins/content-template/render.ts';
import { resolveTemplateVariables } from './core/plugins/content-template/resolve.ts';
import { DeepSeekProvider } from './core/core/llm/deepseek-provider.js';
import { createPartLookup } from './core/plugins/memory/semantic-parts.js';

const chunks = [];
let size = 0;
try {
  for await (const part of process.stdin) {
    size += part.length;
    if (size > 192 * 1024) throw new Error('Template request limit');
    chunks.push(part);
  }
  const request = JSON.parse(Buffer.concat(chunks).toString('utf8'));
  const template = ['compile', 'preview', 'resolve'].includes(request.action) ? compileTemplate(request.source) : null;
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
    const reply = await provider.complete({ model, tools: [], messages: [{ role: 'user', content: prompt }] },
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
      const lookup = createPartLookup((prompt, signal) =>
        provider.complete({ model, tools: [], messages: [{ role: 'user', content: prompt }] }, { signal }),
        allowed, Number(process.env.MOYIN_TEMPLATE_TIMEOUT_MS ?? 30000));
      result = { parts: await lookup(original, request.context) ?? [] };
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