import { pathToFileURL } from 'node:url';
import {
  DeepSeekProvider,
  ProviderError,
  WorkflowAuthoringStepLimitError,
  WorkflowRequirementPlanError,
  runWorkflowAuthoringJob,
  type LlmProvider,
  type LlmRequestOptions,
  type WorkflowAuthoringDocument,
  type WorkflowDocumentGateway,
} from './core/index.js';
import type { DocumentLocator, DocumentResult } from './core/plugins/documents/types.js';

type Block = {
  blockId: string;
  documentRef: string;
  type: string;
  text: string;
  page: number | null;
  locator: string | null;
  order: number;
  extractionMethod?: 'text' | 'ocr' | 'unavailable';
  confidence?: number;
};

type Request = {
  input: string;
  documents: WorkflowAuthoringDocument[];
  allowedEvidenceRefs: string[];
  blocks: Block[];
  parserVersion: string;
};

const MAX_INPUT_BYTES = 2 * 1024 * 1024;
const MAX_OUTPUT_BYTES = 512 * 1024;
const MAX_DOCUMENT_BLOCKS = 2_000;
const INSPECT_PAGE_SIZE = 100;
const READ_BYTES = 24 * 1024;
const THINKING_KEYS = new Set(['thinking', 'reasoning_effort', 'enable_thinking', 'thinking_budget']);
const REQUEST_BODY_KEYS = new Set([...THINKING_KEYS, 'max_tokens']);
const TRACE_ID_PATTERN = /^[a-f0-9]{16}$/u;
let currentPhase: 'request' | 'model' | 'agent' = 'request';
const diagnosticStats: DiagnosticStats = {
  modelCalls: 0,
  documentInspections: 0,
  evidenceReads: 0,
  planValidations: 0,
};

type DiagnosticCode =
  | 'invalid_request'
  | 'model_configuration_invalid'
  | 'provider_http_error'
  | 'provider_response_invalid'
  | 'provider_transport_error'
  | 'provider_timeout'
  | 'agent_timeout'
  | 'agent_steps_exhausted'
  | 'requirement_plan_not_validated'
  | 'requirement_plan_invalid'
  | 'agent_error';

type DiagnosticReasonCode =
  | 'plan_output_limit'
  | 'plan_invalid_json'
  | 'invalid_plan_shape'
  | 'invalid_plan_requirements'
  | 'invalid_plan_questions'
  | 'invalid_requirement_plan'
  | 'invalid_requirement_shape'
  | 'invalid_requirement_identity'
  | 'invalid_requirement_values'
  | 'invalid_requirement_references'
  | 'invalid_dependency_ids'
  | 'invalid_target_requirement_ids'
  | 'invalid_evidence_references'
  | 'invalid_submission_group_id'
  | 'invalid_requirement_fields'
  | 'invalid_requirement_materials'
  | 'invalid_requirement_branches'
  | 'invalid_requirement_action_shape'
  | 'invalid_requirement_form_action'
  | 'invalid_requirement_file_action'
  | 'invalid_requirement_review_action'
  | 'invalid_requirement_choice_action'
  | 'invalid_requirement_unsupported_action'
  | 'invalid_requirement_instruction_action'
  | 'duplicate_requirement_id'
  | 'action_without_evidence'
  | 'unknown_requirement_reference'
  | 'self_dependency'
  | 'review_target_not_upload'
  | 'branch_target_not_submission'
  | 'duplicate_branch_target'
  | 'dependency_cycle'
  | 'operation_group_deadline_conflict'
  | 'submission_group_order_conflict'
  | 'form_field_conflict'
  | 'material_format_conflict'
  | 'validation_budget_exhausted';

type DiagnosticStats = {
  modelCalls: number;
  documentInspections: number;
  evidenceReads: number;
  planValidations: number;
};

class WorkflowAuthoringDiagnosticError extends Error {
  readonly code: DiagnosticCode;
  readonly status?: number;
  readonly reasons?: readonly DiagnosticReasonCode[];
  readonly stats?: DiagnosticStats;

  constructor(
    code: DiagnosticCode,
    status?: number,
    reasons?: readonly DiagnosticReasonCode[],
    stats?: DiagnosticStats,
  ) {
    super(code);
    this.code = code;
    this.status = status;
    this.reasons = reasons;
    this.stats = stats;
    this.name = 'WorkflowAuthoringDiagnosticError';
  }
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function parseRequest(value: unknown): Request {
  if (!isRecord(value) || Object.keys(value).length !== 5
    || !Object.hasOwn(value, 'input') || !Object.hasOwn(value, 'documents')
    || !Object.hasOwn(value, 'allowedEvidenceRefs') || !Object.hasOwn(value, 'blocks')
    || !Object.hasOwn(value, 'parserVersion')
    || typeof value.input !== 'string' || value.input.length < 1 || value.input.length > 8_000
    || typeof value.parserVersion !== 'string' || value.parserVersion.length < 1 || value.parserVersion.length > 128
    || !Array.isArray(value.documents) || value.documents.length < 1 || value.documents.length > 3
    || !Array.isArray(value.allowedEvidenceRefs) || value.allowedEvidenceRefs.length < 1
    || value.allowedEvidenceRefs.length > MAX_DOCUMENT_BLOCKS
    || !value.allowedEvidenceRefs.every(ref => typeof ref === 'string' && /^[A-Za-z0-9_-]{1,128}$/u.test(ref))
    || !Array.isArray(value.blocks) || value.blocks.length < 1 || value.blocks.length > MAX_DOCUMENT_BLOCKS) {
    throw new TypeError('Invalid workflow authoring request');
  }
  const documents = value.documents as WorkflowAuthoringDocument[];
  const documentRefs = new Set<string>();
  for (const document of documents) {
    if (!isRecord(document) || Object.keys(document).length !== 5
      || typeof document.evidenceRef !== 'string' || !/^[a-f0-9]{64}$/u.test(document.evidenceRef)
      || typeof document.fileName !== 'string' || !document.fileName.trim() || document.fileName.length > 255
      || (document.format !== 'docx' && document.format !== 'pdf') || documentRefs.has(document.evidenceRef)
      || typeof document.sha256 !== 'string' || !/^[a-f0-9]{64}$/u.test(document.sha256)
      || document.parserVersion !== value.parserVersion) {
      throw new TypeError('Invalid workflow document catalog');
    }
    documentRefs.add(document.evidenceRef);
  }
  const allowedRefs = new Set(value.allowedEvidenceRefs as string[]);
  if (allowedRefs.size !== value.allowedEvidenceRefs.length) throw new TypeError('Duplicate source block references');
  const seenBlocks = new Set<string>();
  for (const block of value.blocks) {
    if (!isRecord(block) || Object.keys(block).some(key => ![
      'blockId', 'documentRef', 'type', 'text', 'page', 'locator', 'order', 'extractionMethod', 'confidence',
    ].includes(key))
      || typeof block.blockId !== 'string' || !allowedRefs.has(block.blockId) || seenBlocks.has(block.blockId)
      || typeof block.documentRef !== 'string' || !documentRefs.has(block.documentRef)
      || typeof block.type !== 'string' || block.type.length > 32
      || typeof block.text !== 'string' || !block.text.trim()
      || (block.page !== null && (!Number.isSafeInteger(block.page) || Number(block.page) < 1))
      || (block.locator !== null && (typeof block.locator !== 'string' || block.locator.length > 256))
      || !Number.isSafeInteger(block.order) || Number(block.order) < 0
      || (block.extractionMethod !== undefined
        && !['text', 'ocr', 'unavailable'].includes(String(block.extractionMethod)))
      || (block.confidence !== undefined && (typeof block.confidence !== 'number'
        || !Number.isFinite(block.confidence) || block.confidence < 0 || block.confidence > 1))) {
      throw new TypeError('Invalid workflow document evidence block');
    }
    seenBlocks.add(block.blockId);
  }
  if ([...allowedRefs].some(ref => !seenBlocks.has(ref))) throw new TypeError('Workflow evidence index mismatch');
  return value as Request;
}

function cursorOffset(cursor: string | undefined, prefix: string): number {
  if (cursor === undefined) return 0;
  const match = new RegExp(`^${prefix}([0-9a-z]{1,8})$`, 'u').exec(cursor);
  if (!match) return -1;
  const value = Number.parseInt(match[1]!, 36);
  return Number.isSafeInteger(value) && value >= 0 ? value : -1;
}

function byteLimitedRead(blocks: Block[], input: { cursor?: string; locator?: DocumentLocator }): DocumentResult {
  let selected = blocks;
  if (input.locator?.format === 'pdf') {
    const from = input.locator.fromPage ?? 1;
    const to = input.locator.toPage ?? Number.MAX_SAFE_INTEGER;
    selected = selected.filter(block => block.page !== null && block.page >= from && block.page <= to);
  } else if (input.locator?.format === 'docx') {
    const from = input.locator.fromBlock ?? 1;
    const to = input.locator.toBlock ?? Number.MAX_SAFE_INTEGER;
    selected = selected.filter(block => block.order + 1 >= from && block.order + 1 <= to);
  }
  const position = input.cursor?.match(/^i([0-9a-z]{1,8})o([0-9a-z]{1,8})$/u);
  let index = position ? Number.parseInt(position[1]!, 36) : 0;
  let charOffset = position ? Number.parseInt(position[2]!, 36) : 0;
  if (!Number.isSafeInteger(index) || !Number.isSafeInteger(charOffset) || index < 0 || charOffset < 0
    || index > selected.length) return { status: 'invalid_cursor', coverage: 'partial' };

  const fragments: Record<string, unknown>[] = [];
  let bytes = 0;
  while (index < selected.length) {
    const block = selected[index]!;
    const characters = Array.from(block.text);
    if (charOffset > characters.length) return { status: 'invalid_cursor', coverage: 'partial' };
    const remaining = characters.slice(charOffset);
    let size = 0;
    let take = 0;
    for (const character of remaining) {
      const characterBytes = Buffer.byteLength(character);
      if (bytes + size + characterBytes > READ_BYTES) break;
      size += characterBytes;
      take += 1;
    }
    if (take === 0 && remaining.length > 0) {
      if (fragments.length === 0) return { status: 'limit_exceeded', coverage: 'partial' };
      break;
    }
    if (take > 0) {
      fragments.push({
        blockId: block.blockId, page: block.page, locator: block.locator,
        type: block.type, text: remaining.slice(0, take).join(''),
        fromChar: charOffset, toChar: charOffset + take, blockLength: characters.length,
        ...(block.extractionMethod ? { extractionMethod: block.extractionMethod } : {}),
        ...(block.confidence === undefined ? {} : { confidence: block.confidence }),
      });
      bytes += size;
      charOffset += take;
    }
    if (charOffset < characters.length) break;
    index += 1;
    charOffset = 0;
    if (bytes >= READ_BYTES) break;
  }
  const nextCursor = index < selected.length ? `i${index.toString(36)}o${charOffset.toString(36)}` : undefined;
  return {
    status: 'ok',
    coverage: nextCursor || selected.some(block => block.type === 'image') ? 'partial' : 'complete',
    fragments,
    ...(selected.some(block => block.type === 'image') ? {
      issues: [{
        code: 'image_content_unavailable',
        blockIds: selected.filter(block => block.type === 'image').slice(0, 20).map(block => block.blockId),
      }],
    } : {}),
    ...(nextCursor ? { nextCursor } : {}),
  };
}

function workspaceGateway(request: Request): WorkflowDocumentGateway {
  const byDocument = new Map<string, Block[]>();
  for (const block of request.blocks) {
    const blocks = byDocument.get(block.documentRef) ?? [];
    blocks.push(block);
    byDocument.set(block.documentRef, blocks);
  }
  for (const blocks of byDocument.values()) blocks.sort((left, right) => left.order - right.order);
  const catalog = new Map(request.documents.map(document => [document.evidenceRef, document]));
  return {
    inspect: async input => {
      const document = catalog.get(input.evidenceRef);
      const blocks = byDocument.get(input.evidenceRef);
      if (!document || !blocks) return { status: 'forbidden', coverage: 'partial' };
      const offset = cursorOffset(input.cursor, 'i');
      if (offset < 0 || offset > blocks.length) return { status: 'invalid_cursor', coverage: 'partial' };
      const page = blocks.slice(offset, offset + INSPECT_PAGE_SIZE);
      const next = offset + page.length;
      const sectionCursor = next < blocks.length ? `i${next.toString(36)}` : undefined;
      return {
        status: 'ok', evidenceRef: document.evidenceRef, format: document.format,
        coverage: sectionCursor || blocks.some(block => block.type === 'image') ? 'partial' : 'complete',
        sections: page.map(block => ({
          blockId: block.blockId, type: block.type, order: block.order,
          page: block.page, locator: block.locator,
          extractionMethod: block.extractionMethod ?? (block.type === 'image' ? 'unavailable' : 'text'),
          ...(block.confidence === undefined ? {} : { confidence: block.confidence }),
        })),
        ...(blocks.some(block => block.type === 'image') ? {
          issues: [{
            code: 'image_content_unavailable',
            blockIds: blocks.filter(block => block.type === 'image').slice(0, 20).map(block => block.blockId),
          }],
        } : {}),
        ...(sectionCursor ? { nextCursor: sectionCursor } : {}),
      };
    },
    read: async input => {
      const document = catalog.get(input.evidenceRef);
      const blocks = byDocument.get(input.evidenceRef);
      if (!document || !blocks) return { status: 'forbidden', coverage: 'partial' };
      return { evidenceRef: document.evidenceRef, format: document.format, ...byteLimitedRead(blocks, input) };
    },
  };
}

async function main(): Promise<void> {
  currentPhase = 'request';
  const chunks: Buffer[] = [];
  let size = 0;
  for await (const part of process.stdin) {
    const chunk = Buffer.from(part);
    size += chunk.byteLength;
    if (size > MAX_INPUT_BYTES) throw new Error('Request exceeds limit');
    chunks.push(chunk);
  }
  const request = parseRequest(JSON.parse(new TextDecoder('utf-8', { fatal: true }).decode(Buffer.concat(chunks))));
  currentPhase = 'model';
  const baseUrl = process.env.DEEPSEEK_BASE_URL ?? '';
  const apiKey = process.env.DEEPSEEK_API_KEY ?? '';
  const model = process.env.DSH_MODEL ?? '';
  const url = new URL(baseUrl);
  if ((url.protocol !== 'https:' && url.protocol !== 'http:') || url.username || url.password || url.search || url.hash || !apiKey || !model) {
    throw new Error('Model configuration unavailable');
  }
  const requestBodyOptions = parseRequestBodyOptions(process.env.MOYIN_REQUEST_BODY_OPTIONS ?? '{}');
  const providerTimeoutMs = Number(process.env.MOYIN_PROVIDER_TIMEOUT_MS ?? 60_000);
  const jobTimeoutMs = Number(process.env.MOYIN_JOB_TIMEOUT_MS ?? 550_000);
  if (!Number.isSafeInteger(providerTimeoutMs) || providerTimeoutMs < 1_000 || providerTimeoutMs > 180_000
    || !Number.isSafeInteger(jobTimeoutMs) || jobTimeoutMs < 10_000 || jobTimeoutMs > 550_000) {
    throw new Error('Provider timeout is invalid');
  }
  const rawProvider = new DeepSeekProvider({ apiKey, baseUrl, requestBodyOptions });
  const provider: LlmProvider = {
    async complete(request, options: LlmRequestOptions = {}) {
      const providerTimeout = AbortSignal.timeout(providerTimeoutMs);
      const signal = options.signal ? AbortSignal.any([options.signal, providerTimeout]) : providerTimeout;
      try {
        const message = await rawProvider.complete(request, { ...options, signal });
        diagnosticStats.modelCalls += 1;
        for (const call of message.toolCalls ?? []) {
          if (call.name === 'inspect_document') diagnosticStats.documentInspections += 1;
          else if (call.name === 'read_evidence') diagnosticStats.evidenceReads += 1;
          else if (call.name === 'validate_requirement_plan') diagnosticStats.planValidations += 1;
        }
        return message;
      } catch (error) {
        if (signal.aborted) {
          throw new WorkflowAuthoringDiagnosticError(
            providerTimeout.aborted ? 'provider_timeout' : 'agent_timeout',
          );
        }
        if (error instanceof ProviderError) {
          const status = error.status;
          if (typeof status === 'number' && status >= 400 && status <= 599) {
            throw new WorkflowAuthoringDiagnosticError('provider_http_error', status);
          }
          if (typeof status === 'number') {
            throw new WorkflowAuthoringDiagnosticError('provider_response_invalid', status);
          }
        }
        throw new WorkflowAuthoringDiagnosticError('provider_transport_error');
      }
    },
  };
  const signal = AbortSignal.timeout(jobTimeoutMs);
  currentPhase = 'agent';
  let result: Awaited<ReturnType<typeof runWorkflowAuthoringJob>>;
  try {
    result = await runWorkflowAuthoringJob({
      input: request.input,
      documents: request.documents,
      allowedEvidenceRefs: request.allowedEvidenceRefs,
      gateway: workspaceGateway(request),
      provider,
      model,
      signal,
      maxSteps: 20,
    });
  } catch (error) {
    if (error instanceof WorkflowAuthoringDiagnosticError) throw error;
    if (error instanceof WorkflowAuthoringStepLimitError) {
      throw new WorkflowAuthoringDiagnosticError(
        'agent_steps_exhausted',
        undefined,
        error.reasonCodes.filter((code): code is DiagnosticReasonCode => isDiagnosticReasonCode(code)).slice(0, 10),
        { ...diagnosticStats },
      );
    }
    if (error instanceof WorkflowRequirementPlanError) {
      throw new WorkflowAuthoringDiagnosticError(
        'requirement_plan_invalid',
        undefined,
        error.reasonCodes.filter((code): code is DiagnosticReasonCode => isDiagnosticReasonCode(code)).slice(0, 10),
        { ...diagnosticStats },
      );
    }
    if (signal.aborted) throw new WorkflowAuthoringDiagnosticError('agent_timeout');
    const message = error instanceof Error ? error.message : '';
    if (message === 'Workflow authoring agent exhausted its bounded steps') {
      throw new WorkflowAuthoringDiagnosticError(
        'agent_steps_exhausted', undefined, undefined, { ...diagnosticStats },
      );
    }
    if (message === 'Workflow authoring agent did not validate its requirement plan') {
      throw new WorkflowAuthoringDiagnosticError('requirement_plan_not_validated');
    }
    if (message === 'Workflow authoring agent returned an invalid requirement plan') {
      throw new WorkflowAuthoringDiagnosticError('requirement_plan_invalid');
    }
    throw new WorkflowAuthoringDiagnosticError('agent_error');
  }
  const response = JSON.stringify({
    status: 'completed', plan: result.plan, steps: result.steps, evidenceCoverage: result.evidenceCoverage,
  });
  if (Buffer.byteLength(response, 'utf8') > MAX_OUTPUT_BYTES) throw new Error('Output exceeds limit');
  process.stdout.write(response);
}

function parseRequestBodyOptions(raw: string): Record<string, unknown> {
  if (Buffer.byteLength(raw, 'utf8') > 8_192) throw new Error('Model request options exceed limit');
  const value: unknown = JSON.parse(raw);
  if (!isRecord(value) || Object.keys(value).some(key => !REQUEST_BODY_KEYS.has(key))) {
    throw new Error('Unsupported model request options');
  }
  if (value.max_tokens !== undefined
    && (!Number.isSafeInteger(value.max_tokens) || Number(value.max_tokens) < 256 || Number(value.max_tokens) > 16_384)) {
    throw new Error('Invalid model output token limit');
  }
  if (value.thinking !== undefined && (!isRecord(value.thinking)
    || Object.keys(value.thinking).some(key => key !== 'type')
    || !['enabled', 'disabled', 'adaptive'].includes(String(value.thinking.type)))) {
    throw new Error('Invalid model reasoning options');
  }
  if (value.reasoning_effort !== undefined
    && !['none', 'low', 'medium', 'high', 'max', 'minimal', 'xhigh'].includes(String(value.reasoning_effort))) {
    throw new Error('Invalid model reasoning effort');
  }
  if (value.enable_thinking !== undefined && typeof value.enable_thinking !== 'boolean') {
    throw new Error('Invalid model reasoning toggle');
  }
  if (value.thinking_budget !== undefined && (!Number.isSafeInteger(value.thinking_budget)
    || Number(value.thinking_budget) < 1 || Number(value.thinking_budget) > 32_768)) {
    throw new Error('Invalid model reasoning budget');
  }
  return value;
}

function isDiagnosticReasonCode(value: string): value is DiagnosticReasonCode {
  return [
    'plan_output_limit', 'plan_invalid_json', 'invalid_requirement_plan', 'duplicate_requirement_id',
    'invalid_plan_shape', 'invalid_plan_requirements', 'invalid_plan_questions', 'invalid_requirement_shape',
    'invalid_requirement_identity', 'invalid_requirement_values', 'invalid_requirement_references',
    'invalid_dependency_ids', 'invalid_target_requirement_ids', 'invalid_evidence_references',
    'invalid_submission_group_id',
    'invalid_requirement_fields', 'invalid_requirement_materials', 'invalid_requirement_branches',
    'invalid_requirement_action_shape',
    'invalid_requirement_form_action', 'invalid_requirement_file_action', 'invalid_requirement_review_action',
    'invalid_requirement_choice_action', 'invalid_requirement_unsupported_action',
    'invalid_requirement_instruction_action',
    'action_without_evidence', 'unknown_requirement_reference', 'self_dependency', 'review_target_not_upload',
    'branch_target_not_submission', 'duplicate_branch_target', 'dependency_cycle',
    'operation_group_deadline_conflict', 'submission_group_order_conflict', 'form_field_conflict',
    'material_format_conflict',
    'validation_budget_exhausted',
  ].includes(value);
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  void main().catch(error => {
    const diagnostic = error instanceof WorkflowAuthoringDiagnosticError
      ? error
      : new WorkflowAuthoringDiagnosticError(
        currentPhase === 'request' ? 'invalid_request'
          : currentPhase === 'model' ? 'model_configuration_invalid'
            : 'agent_error',
      );
    const traceId = process.env.MOYIN_COREAGENT_TRACE_ID ?? '';
    const payload = {
      code: diagnostic.code,
      ...(diagnostic.status === undefined ? {} : { status: diagnostic.status }),
      ...(diagnostic.reasons === undefined || diagnostic.reasons.length === 0
        ? {} : { reasons: diagnostic.reasons }),
      ...(diagnostic.stats === undefined ? {} : { stats: diagnostic.stats }),
      ...(TRACE_ID_PATTERN.test(traceId) ? { traceId } : {}),
    };
    process.stderr.write(`COREAGENT_DIAGNOSTIC ${JSON.stringify(payload)}\n`);
    process.exitCode = 1;
  });
}
