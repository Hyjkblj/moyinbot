import { failure, FILL_ACTIONS, FILL_REF, FILL_SCHEMAS, freezeFillTaskScope, normalizeFillResult, parseFillInput, } from './protocol.js';
import { FILL_BYTES_PER_RESULT, FILL_TIMEOUT_MS, } from './types.js';
const DESCRIPTIONS = {
    get_fill_target: 'Read an authorized form or workbook target and its writable field definitions.',
    inspect_workbook: 'Inspect an authorized workbook and return host-issued opaque cell references with surrounding context.',
    resolve_memory_variables: 'Resolve target field meanings against authorized memory and return source-backed opaque resolution references.',
    preview_fill_patch: 'Preview changes using host-issued target-item and resolution references. This tool does not write a draft or file.',
};
function record(value) {
    return value !== null && typeof value === 'object' && !Array.isArray(value) ? value : undefined;
}
function validRef(value) {
    return typeof value === 'string' && FILL_REF.test(value);
}
function validRows(value, key, kind, issued) {
    if (!Array.isArray(value) || value.length > 20)
        return false;
    const refs = new Set();
    for (const row of value) {
        const itemRef = record(row)?.[key];
        const existing = typeof itemRef === 'string' ? issued.targetItems.get(itemRef) : undefined;
        if (!validRef(itemRef) || refs.has(itemRef) || (existing !== undefined && existing.kind !== kind))
            return false;
        refs.add(itemRef);
    }
    return true;
}
function safeText(value, maximum = 512) {
    return typeof value === 'string' && value.length <= maximum ? value : undefined;
}
function safeBoolean(value) {
    return typeof value === 'boolean' ? value : undefined;
}
function safeTargetItem(value, kind) {
    const row = record(value);
    if (!row)
        return undefined;
    const referenceKey = kind === 'field' ? 'fieldRef' : 'cellRef';
    const reference = safeText(row[referenceKey], 256);
    if (!reference)
        return undefined;
    const label = safeText(row.label ?? row[`${kind}Label`], 256);
    const type = safeText(row.type ?? row[`${kind}Type`] ?? row.valueType, 128);
    const empty = safeBoolean(row.empty ?? row.isEmpty);
    const writable = safeBoolean(row.writable);
    const mappedMemoryRefs = kind === 'field' && Array.isArray(row.mappedMemoryRefs)
        ? row.mappedMemoryRefs.filter(validRef) : undefined;
    return {
        [referenceKey]: reference,
        ...(label === undefined ? {} : { label }),
        ...(type === undefined ? {} : { type }),
        ...(empty === undefined ? {} : { empty }),
        ...(writable === undefined ? {} : { writable }),
        ...(mappedMemoryRefs === undefined ? {} : { mappedMemoryRefs }),
        ...(kind === 'cell' && safeText(row.context, 2000) !== undefined ? { context: safeText(row.context, 2000) } : {}),
    };
}
function safeMemoryCandidate(value) {
    const row = record(value);
    if (!row)
        return undefined;
    const memoryRef = safeText(row.memoryRef, 256);
    if (!memoryRef)
        return undefined;
    const memoryType = safeText(row.memoryType, 128);
    const predicate = safeText(row.predicate, 128);
    const sourceDescription = safeText(row.sourceDescription, 512);
    const status = safeText(row.status, 64);
    return { memoryRef, ...(memoryType === undefined ? {} : { memoryType }), ...(predicate === undefined ? {} : { predicate }),
        ...(sourceDescription === undefined ? {} : { sourceDescription }), ...(status === undefined ? {} : { status }) };
}
function presentFillResult(action, result) {
    const base = {
        status: result.status, coverage: result.coverage, retryable: result.retryable ?? false,
        ...(result.issues === undefined ? {} : { issues: result.issues.map(issue => ({ code: issue.code })) }),
    };
    const data = record(result.data);
    if (result.status !== 'ok' || result.coverage !== 'complete' || !data)
        return base;
    if (action === 'get_fill_target')
        return { ...base, data: {
                targetRef: data.targetRef,
                ...(data.kind === 'form' || data.kind === 'workbook' ? { kind: data.kind } : {}),
                fields: Array.isArray(data.fields) ? data.fields.map(row => safeTargetItem(row, 'field')).filter(record) : [],
                cells: Array.isArray(data.cells) ? data.cells.map(row => safeTargetItem(row, 'cell')).filter(record) : [],
                memoryRefs: Array.isArray(data.memoryRefs) ? data.memoryRefs.filter((ref) => typeof ref === 'string') : [],
                memoryCandidates: Array.isArray(data.memoryCandidates) ? data.memoryCandidates.map(safeMemoryCandidate).filter(record) : [],
            } };
    if (action === 'inspect_workbook')
        return { ...base, data: {
                targetRef: data.targetRef,
                cells: Array.isArray(data.cells) ? data.cells.map(row => safeTargetItem(row, 'cell')).filter(record) : [],
            } };
    if (action === 'resolve_memory_variables')
        return { ...base, data: {
                targetRef: data.targetRef,
                resolutions: Array.isArray(data.resolutions) ? data.resolutions.filter(record).map(row => {
                    const status = safeText(row.status, 64);
                    const memoryType = safeText(row.memoryType, 128);
                    const predicate = safeText(row.predicate, 128);
                    const sourceDescription = safeText(row.sourceDescription, 512);
                    return { targetItemRef: row.targetItemRef, ...(typeof row.resolutionRef === 'string' ? { resolutionRef: row.resolutionRef } : {}),
                        ...(status === undefined ? {} : { status }), ...(memoryType === undefined ? {} : { memoryType }),
                        ...(predicate === undefined ? {} : { predicate }), ...(sourceDescription === undefined ? {} : { sourceDescription }) };
                }) : [],
            } };
    return { ...base, data: { fillPlanRef: data.fillPlanRef, itemCount: Array.isArray(data.items) ? data.items.length : 0 } };
}
function validHostReferences(action, input, result, scope, issued) {
    if (result.status !== 'ok' && result.status !== 'partial')
        return true;
    const data = record(result.data);
    if (!data || data.targetRef !== scope.targetRef)
        return false;
    if (action === 'get_fill_target') {
        if (!Array.isArray(data.memoryRefs) || data.memoryRefs.length > 20 || !data.memoryRefs.every(validRef)
            || new Set(data.memoryRefs).size !== data.memoryRefs.length
            || (!Array.isArray(data.fields) && !Array.isArray(data.cells)))
            return false;
        if (data.fields !== undefined && !validRows(data.fields, 'fieldRef', 'field', issued))
            return false;
        if (data.cells !== undefined && !validRows(data.cells, 'cellRef', 'cell', issued))
            return false;
        const memoryRefs = new Set(data.memoryRefs);
        if (Array.isArray(data.fields) && data.fields.some(field => {
            const refs = record(field)?.mappedMemoryRefs;
            return refs !== undefined && (!Array.isArray(refs) || refs.length > memoryRefs.size
                || refs.some(ref => !validRef(ref) || !memoryRefs.has(ref)) || new Set(refs).size !== refs.length);
        }))
            return false;
        if (data.memoryCandidates !== undefined) {
            if (!Array.isArray(data.memoryCandidates) || data.memoryCandidates.length > 20)
                return false;
            const candidateRefs = data.memoryCandidates.map(candidate => record(candidate)?.memoryRef);
            if (candidateRefs.some(reference => typeof reference !== 'string' || !memoryRefs.has(reference))
                || new Set(candidateRefs).size !== candidateRefs.length)
                return false;
        }
        return true;
    }
    if (action === 'inspect_workbook')
        return validRows(data.cells, 'cellRef', 'cell', issued);
    if (action === 'resolve_memory_variables') {
        if (!Array.isArray(data.resolutions) || data.resolutions.length > 20)
            return false;
        const requestedItems = new Set(input.variables.map(variable => variable.targetItemRef));
        const refs = new Set();
        for (const row of data.resolutions) {
            const resolution = record(row);
            const targetItemRef = resolution?.targetItemRef;
            const resolutionRef = resolution?.resolutionRef;
            if (!validRef(targetItemRef) || !requestedItems.has(targetItemRef) || !issued.targetItems.has(targetItemRef))
                return false;
            if (resolutionRef === undefined && ['missing', 'ambiguous', 'conflicted', 'forbidden', 'unavailable'].includes(String(resolution?.status)))
                continue;
            if (!validRef(resolutionRef) || refs.has(resolutionRef))
                return false;
            const existing = issued.resolutions.get(resolutionRef);
            if (existing && existing.targetItemRef !== targetItemRef)
                return false;
            refs.add(resolutionRef);
        }
        return true;
    }
    return Array.isArray(data.items) && data.items.length <= 20
        && (data.items.length === 0 ? data.fillPlanRef === undefined : validRef(data.fillPlanRef));
}
function issueTargetItems(action, scope, result, issued) {
    const references = new Set();
    if (result.status !== 'ok' && result.status !== 'partial')
        return references;
    const data = record(result.data);
    if (!data || data.targetRef !== scope.targetRef)
        return references;
    const groups = action === 'get_fill_target'
        ? [[data.fields, 'field', 'fieldRef'], [data.cells, 'cell', 'cellRef']]
        : action === 'inspect_workbook' ? [[data.cells, 'cell', 'cellRef']] : [];
    for (const [rows, kind, key] of groups) {
        for (const row of Array.isArray(rows) ? rows : []) {
            const itemRef = record(row)?.[key];
            if (typeof itemRef !== 'string' || !FILL_REF.test(itemRef))
                continue;
            const existing = issued.targetItems.get(itemRef);
            if (existing && (existing.targetRef !== scope.targetRef || existing.kind !== kind))
                continue;
            issued.targetItems.set(itemRef, { targetRef: scope.targetRef, kind });
            references.add(itemRef);
        }
    }
    if (action === 'get_fill_target' && Array.isArray(data.memoryRefs)) {
        for (const memoryRef of data.memoryRefs) {
            if (typeof memoryRef === 'string' && FILL_REF.test(memoryRef)) {
                issued.memoryRefs.add(memoryRef);
                references.add(memoryRef);
            }
        }
    }
    return references;
}
function issueResolutions(input, result, scope, issued) {
    const references = new Set();
    if (result.status !== 'ok' && result.status !== 'partial')
        return references;
    const data = record(result.data);
    if (!data || !Array.isArray(data.resolutions))
        return references;
    const request = input;
    for (const row of data.resolutions) {
        const resolution = record(row);
        const targetItemRef = resolution?.targetItemRef;
        const resolutionRef = resolution?.resolutionRef;
        const targetItem = typeof targetItemRef === 'string' ? issued.targetItems.get(targetItemRef) : undefined;
        if (typeof targetItemRef !== 'string' || !targetItem || targetItem.targetRef !== scope.targetRef
            || typeof resolutionRef !== 'string' || !FILL_REF.test(resolutionRef))
            continue;
        const existing = issued.resolutions.get(resolutionRef);
        if (existing && existing.targetItemRef !== targetItemRef)
            continue;
        issued.resolutions.set(resolutionRef, { targetItemRef });
        references.add(resolutionRef);
    }
    return references;
}
function resultReferences(action, input, result, scope, issued) {
    const allowedResult = result.status === 'ok' || result.status === 'partial';
    if (!allowedResult)
        return new Set();
    const references = new Set(result.evidenceRefs ?? []);
    for (const itemRef of issueTargetItems(action, scope, result, issued))
        references.add(itemRef);
    for (const resolutionRef of action === 'resolve_memory_variables' ? issueResolutions(input, result, scope, issued) : []) {
        references.add(resolutionRef);
    }
    if (action === 'preview_fill_patch' && (result.status === 'ok' || result.status === 'partial')) {
        const planRef = record(result.data)?.fillPlanRef;
        if (typeof planRef === 'string' && FILL_REF.test(planRef))
            references.add(planRef);
    }
    return references;
}
async function withDeadline(signal, operation) {
    signal.throwIfAborted();
    const deadline = new AbortController();
    const timer = setTimeout(() => deadline.abort(new Error('Fill gateway timeout')), FILL_TIMEOUT_MS);
    const combined = AbortSignal.any([signal, deadline.signal]);
    let abort;
    const interrupted = new Promise((_, reject) => {
        abort = () => reject(combined.reason);
        combined.addEventListener('abort', abort, { once: true });
    });
    try {
        const result = await Promise.race([operation(combined), interrupted]);
        combined.throwIfAborted();
        return normalizeFillResult(result);
    }
    catch {
        signal.throwIfAborted();
        return deadline.signal.aborted ? failure('retryable', 'timeout', true) : failure('unavailable', 'gateway_failure', true);
    }
    finally {
        clearTimeout(timer);
        if (abort !== undefined)
            combined.removeEventListener('abort', abort);
    }
}
/** Register a read-only fill tool set for one host-authorized task. */
export function registerFillTools(registry, gateway, hostScope, onResult) {
    const scope = freezeFillTaskScope(hostScope);
    const references = new Set([scope.targetRef]);
    const issued = { targetItems: new Map(), memoryRefs: new Set(), resolutions: new Map() };
    let calls = 0;
    let consumedBytes = 0;
    let exhausted = false;
    let queue = Promise.resolve();
    async function execute(action, input, signal) {
        signal.throwIfAborted();
        calls += 1;
        if (exhausted || calls > scope.callBudget.maxCalls || consumedBytes >= scope.callBudget.maxResultBytes) {
            return failure('limit_exceeded', 'job_budget');
        }
        if (action === 'resolve_memory_variables') {
            const variables = input.variables;
            if (variables.some(variable => issued.targetItems.get(variable.targetItemRef)?.targetRef !== scope.targetRef
                || variable.memoryRefs.some(memoryRef => !issued.memoryRefs.has(memoryRef)))) {
                return failure('forbidden', 'unissued_fill_reference');
            }
        }
        if (action === 'preview_fill_patch') {
            const assignments = input.assignments;
            if (assignments.some(assignment => {
                const targetItemRef = 'fieldRef' in assignment ? assignment.fieldRef : assignment.cellRef;
                const item = issued.targetItems.get(targetItemRef);
                return item?.targetRef !== scope.targetRef || item.kind !== ('fieldRef' in assignment ? 'field' : 'cell')
                    || issued.resolutions.get(assignment.resolutionRef)?.targetItemRef !== targetItemRef;
            })) {
                return failure('forbidden', 'unissued_fill_reference');
            }
        }
        const result = await withDeadline(signal, scopedSignal => {
            if (action === 'get_fill_target')
                return gateway.getFillTarget(scope, scopedSignal);
            if (action === 'inspect_workbook')
                return gateway.inspectWorkbook(scope, scopedSignal);
            if (action === 'resolve_memory_variables')
                return gateway.resolveMemoryVariables(input, scope, scopedSignal);
            return gateway.previewFillPatch(input, scope, scopedSignal);
        });
        if (!validHostReferences(action, input, result, scope, issued)) {
            return failure('stale_reference', 'target_scope_mismatch');
        }
        let serialized;
        try {
            serialized = JSON.stringify(result);
        }
        catch {
            return failure('unavailable', 'invalid_gateway_result');
        }
        if (serialized === undefined)
            return failure('unavailable', 'invalid_gateway_result');
        const bytes = Buffer.byteLength(serialized);
        const candidateIssued = {
            targetItems: new Map(issued.targetItems), memoryRefs: new Set(issued.memoryRefs), resolutions: new Map(issued.resolutions),
        };
        const returnedReferences = resultReferences(action, input, result, scope, candidateIssued);
        const totalReferences = new Set(references);
        for (const reference of returnedReferences)
            totalReferences.add(reference);
        if (bytes > FILL_BYTES_PER_RESULT || consumedBytes + bytes > scope.callBudget.maxResultBytes
            || totalReferences.size > scope.callBudget.maxReferences) {
            exhausted = true;
            return failure('limit_exceeded', 'result_budget');
        }
        consumedBytes += bytes;
        for (const reference of returnedReferences)
            references.add(reference);
        issued.targetItems = candidateIssued.targetItems;
        issued.memoryRefs = candidateIssued.memoryRefs;
        issued.resolutions = candidateIssued.resolutions;
        return result;
    }
    function enqueue(action, input, signal) {
        const current = queue.then(() => execute(action, input, signal));
        queue = current.then(() => undefined, () => undefined);
        return current;
    }
    for (const action of Object.keys(FILL_ACTIONS)) {
        registry.register({
            name: action,
            description: DESCRIPTIONS[action],
            parameters: FILL_SCHEMAS[action],
            parseArguments: raw => parseFillInput(action, raw),
            execute: async (input, context) => {
                const result = await enqueue(action, input, context.signal);
                onResult?.(action, result);
                return presentFillResult(action, result);
            },
        });
    }
}
//# sourceMappingURL=tools.js.map