import { FILL_MAX_CALLS, FILL_MAX_JOB_BYTES, FILL_MAX_REFERENCES, } from './types.js';
export const FILL_REF = /^[A-Za-z0-9][A-Za-z0-9_.:-]{0,255}$/u;
const STATUSES = new Set(['ok', 'partial', 'forbidden', 'unavailable', 'stale_reference',
    'invalid_request', 'ambiguous', 'conflict', 'insufficient_evidence', 'retryable', 'limit_exceeded']);
const VALUE_TYPES = ['text', 'number', 'date', 'boolean', 'identifier'];
export const FILL_ACTIONS = {
    get_fill_target: 'getFillTarget',
    inspect_workbook: 'inspectWorkbook',
    resolve_memory_variables: 'resolveMemoryVariables',
    preview_fill_patch: 'previewFillPatch',
};
export const FILL_SCHEMAS = {
    get_fill_target: {
        type: 'object', additionalProperties: false, properties: {},
    },
    inspect_workbook: {
        type: 'object', additionalProperties: false, properties: {},
    },
    resolve_memory_variables: {
        type: 'object', additionalProperties: false, required: ['variables'],
        properties: {
            variables: { type: 'array', minItems: 1, maxItems: 20, items: {
                    type: 'object', additionalProperties: false, required: ['targetItemRef', 'memoryRefs', 'query'],
                    properties: {
                        targetItemRef: { type: 'string', pattern: FILL_REF.source, maxLength: 256 },
                        memoryRefs: { type: 'array', maxItems: 20, uniqueItems: true, items: { type: 'string', pattern: FILL_REF.source, maxLength: 256 } },
                        query: { type: 'string', minLength: 1, maxLength: 2000 },
                        valueType: { type: 'string', enum: VALUE_TYPES },
                    },
                } },
        },
    },
    preview_fill_patch: {
        type: 'object', additionalProperties: false, required: ['assignments'],
        properties: {
            assignments: { type: 'array', minItems: 1, maxItems: 20, items: {
                    oneOf: [
                        { type: 'object', additionalProperties: false, required: ['fieldRef', 'resolutionRef'], properties: {
                                fieldRef: { type: 'string', pattern: FILL_REF.source, maxLength: 256 },
                                resolutionRef: { type: 'string', pattern: FILL_REF.source, maxLength: 256 },
                            } },
                        { type: 'object', additionalProperties: false, required: ['cellRef', 'resolutionRef'], properties: {
                                cellRef: { type: 'string', pattern: FILL_REF.source, maxLength: 256 },
                                resolutionRef: { type: 'string', pattern: FILL_REF.source, maxLength: 256 },
                            } },
                    ],
                } },
        },
    },
};
const ALLOWED = {
    get_fill_target: [],
    inspect_workbook: [],
    resolve_memory_variables: ['variables'],
    preview_fill_patch: ['assignments'],
};
function object(value, allowed) {
    if (typeof value !== 'object' || value === null || Array.isArray(value)
        || (Object.getPrototypeOf(value) !== Object.prototype && Object.getPrototypeOf(value) !== null)
        || Object.keys(value).some(key => !allowed.includes(key) || ['__proto__', 'constructor', 'prototype'].includes(key))) {
        throw new TypeError('Invalid Fill object');
    }
    return value;
}
function ref(value) {
    if (typeof value !== 'string' || !FILL_REF.test(value))
        throw new TypeError('Expected opaque Fill reference');
    return value;
}
function query(value) {
    if (typeof value !== 'string' || !value.trim() || value.length > 2000 || /[\u0000-\u001f]/u.test(value)) {
        throw new TypeError('Invalid Fill query');
    }
    return value;
}
function records(value, allowed, required) {
    if (!Array.isArray(value) || value.length < 1 || value.length > 20)
        throw new TypeError('Invalid Fill array');
    return value.map(item => {
        const parsed = object(item, allowed);
        if (required.some(key => !Object.hasOwn(parsed, key)))
            throw new TypeError('Missing Fill parameter');
        return parsed;
    });
}
function unique(values) {
    if (new Set(values).size !== values.length)
        throw new TypeError('Duplicate Fill reference');
}
export function parseFillInput(action, raw) {
    if (Buffer.byteLength(raw) > 16_384)
        throw new TypeError('Fill arguments exceed the input limit');
    const input = object(JSON.parse(raw), ALLOWED[action]);
    if (action === 'get_fill_target' || action === 'inspect_workbook')
        return {};
    if (action === 'resolve_memory_variables') {
        const variables = records(input.variables, ['targetItemRef', 'memoryRefs', 'query', 'valueType'], ['targetItemRef', 'memoryRefs', 'query']).map(item => {
            const valueType = item.valueType;
            if (valueType !== undefined && !VALUE_TYPES.includes(valueType)) {
                throw new TypeError('Invalid Fill value type');
            }
            if (!Array.isArray(item.memoryRefs) || item.memoryRefs.length > 20)
                throw new TypeError('Invalid Fill memory references');
            const memoryRefs = item.memoryRefs.map(ref);
            unique(memoryRefs);
            return { targetItemRef: ref(item.targetItemRef), memoryRefs, query: query(item.query),
                ...(valueType === undefined ? {} : { valueType: valueType }) };
        });
        unique(variables.map(item => item.targetItemRef));
        if (variables.reduce((total, variable) => total + variable.memoryRefs.length, 0) > FILL_MAX_REFERENCES) {
            throw new TypeError('Too many Fill memory references');
        }
        return { variables };
    }
    if (!Array.isArray(input.assignments) || input.assignments.length < 1 || input.assignments.length > 20) {
        throw new TypeError('Invalid Fill assignments');
    }
    const assignments = input.assignments.map(value => {
        const item = object(value, ['fieldRef', 'cellRef', 'resolutionRef']);
        const targetKeys = ['fieldRef', 'cellRef'].filter(key => Object.hasOwn(item, key));
        if (targetKeys.length !== 1 || !Object.hasOwn(item, 'resolutionRef'))
            throw new TypeError('Invalid Fill assignment');
        const targetKey = targetKeys[0];
        return { [targetKey]: ref(item[targetKey]), resolutionRef: ref(item.resolutionRef) };
    });
    unique(assignments.map(item => 'fieldRef' in item ? item.fieldRef : item.cellRef));
    return { assignments };
}
function freeze(value) {
    if (value && typeof value === 'object') {
        for (const child of Object.values(value))
            freeze(child);
        Object.freeze(value);
    }
    return value;
}
function integer(value, minimum, maximum) {
    if (typeof value !== 'number' || !Number.isSafeInteger(value) || value < minimum || value > maximum) {
        throw new TypeError('Invalid Fill scope budget');
    }
    return value;
}
export function freezeFillTaskScope(value) {
    const scope = object(structuredClone(value), ['taskId', 'operationId', 'taskKind', 'purpose',
        'targetRef', 'nodeInstanceId', 'flowVersionId', 'attemptNo', 'draftRevision', 'callBudget']);
    ref(scope.targetRef);
    ref(scope.taskId);
    ref(scope.operationId);
    if (scope.taskKind !== 'fill' || scope.purpose !== 'student_fill')
        throw new TypeError('Unsupported Fill task');
    ref(scope.nodeInstanceId);
    ref(scope.flowVersionId);
    integer(scope.attemptNo, 0, Number.MAX_SAFE_INTEGER);
    integer(scope.draftRevision, 0, Number.MAX_SAFE_INTEGER);
    const budget = object(scope.callBudget, ['maxCalls', 'maxReferences', 'maxResultBytes']);
    integer(budget.maxCalls, 1, FILL_MAX_CALLS);
    integer(budget.maxReferences, 1, FILL_MAX_REFERENCES);
    integer(budget.maxResultBytes, 1, FILL_MAX_JOB_BYTES);
    return freeze(scope);
}
export function failure(status, code, retryable = false) {
    return { status, coverage: 'partial', evidenceRefs: [], sourceVersions: [], retryable,
        ...(code === undefined ? {} : { issues: [{ code }] }) };
}
export function normalizeFillResult(value) {
    const result = object(value, ['status', 'coverage', 'data', 'evidenceRefs', 'sourceVersions', 'retryable', 'issues']);
    if (typeof result.status !== 'string' || !STATUSES.has(result.status)
        || !['complete', 'partial'].includes(String(result.coverage)))
        throw new TypeError('Invalid Fill result');
    const evidenceRefs = result.evidenceRefs === undefined ? [] : result.evidenceRefs;
    if (!Array.isArray(evidenceRefs) || evidenceRefs.length > FILL_MAX_REFERENCES)
        throw new TypeError('Invalid Fill evidence references');
    evidenceRefs.forEach(ref);
    const sourceVersions = result.sourceVersions === undefined ? [] : result.sourceVersions;
    if (!Array.isArray(sourceVersions) || sourceVersions.length > FILL_MAX_REFERENCES
        || sourceVersions.some(version => typeof version !== 'string' || version.length > 512)) {
        throw new TypeError('Invalid Fill source versions');
    }
    if (result.retryable !== undefined && typeof result.retryable !== 'boolean')
        throw new TypeError('Invalid Fill retryability');
    if (result.issues !== undefined) {
        if (!Array.isArray(result.issues) || result.issues.length > FILL_MAX_REFERENCES)
            throw new TypeError('Invalid Fill issues');
        result.issues.forEach(issue => {
            const parsed = object(issue, ['code', 'locator']);
            if (typeof parsed.code !== 'string' || !parsed.code || parsed.code.length > 128)
                throw new TypeError('Invalid Fill issue');
        });
    }
    return { ...result, evidenceRefs, sourceVersions, retryable: result.retryable ?? false };
}
//# sourceMappingURL=protocol.js.map