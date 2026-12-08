import { compileTemplate } from './core/plugins/content-template/compiler.ts';
import { renderTemplate } from './core/plugins/content-template/render.ts';
import { resolveTemplateVariables } from './core/plugins/content-template/resolve.ts';
import { DeepSeekProvider } from './core/core/llm/deepseek-provider.js';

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
  } else throw new Error('Unknown template action');
  process.stdout.write(JSON.stringify({ ok: true, ...result }));
} catch (error) {
  process.stdout.write(JSON.stringify({ ok: false, error: {
    code: error?.name === 'TemplateError' ? 'template_invalid' : 'template_runtime_unavailable',
    message: error?.name === 'TemplateError' ? error.message : '模板处理暂不可用',
    line: error?.line ?? 1, column: error?.column ?? 1,
  } }));
}
