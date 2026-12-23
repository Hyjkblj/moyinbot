import { MEMORY_BYTES_PER_REQUEST, MEMORY_MAX_CALLS, MEMORY_MAX_JOB_BYTES, MEMORY_MAX_REFERENCES, } from './types.js';
export const REF = /^[A-Za-z0-9][A-Za-z0-9_.:-]{0,255}$/u;
const CURSOR = /^[A-Za-z0-9_.:-]{1,2048}$/u;
const TYPES = ['preference', 'fact', 'learning_event', 'goal', 'support_signal'];
const STATUSES = new Set(['ok', 'partial', 'forbidden', 'unavailable', 'stale_reference', 'invalid_request',
    'ambiguous', 'conflict', 'insufficient_evidence', 'retryable', 'limit_exceeded']);
const RESERVED = new Set(['proto', 'constructor', 'prototype', 'userid', 'studentid', 'accountgeneration',
    'bindingid', 'bindinggeneration', 'owner', 'ownerid', 'subjectkey', 'memoryid', 'entityid', 'status', 'approved', 'confirmed',
    'path', 'url', 'storagekey', 'alloweduses', 'consentscope']);
export const ACTIONS = {
    get_entity_taxonomy: 'getEntityTaxonomy',
    get_session_events: 'getSessionEvents', search_sessions: 'searchSessions', search_memories: 'searchMemories',
    search_entities: 'searchEntities',
    get_memory_details: 'getMemoryDetails', validate_memory_patch: 'validateMemoryPatch', commit_memory_patch: 'commitMemoryPatch',
};
export function object(value, allowed) {
    if (typeof value !== 'object' || value === null || Array.isArray(value)
        || (Object.getPrototypeOf(value) !== Object.prototype && Object.getPrototypeOf(value) !== null)
        || Object.keys(value).some(key => key === '__proto__' || key === 'constructor' || key === 'prototype'
            || (allowed !== undefined && !allowed.includes(key))))
        throw new TypeError('Invalid Memory object');
    return value;
}
export function ref(value) {
    if (typeof value !== 'string' || !REF.test(value))
        throw new TypeError('Expected opaque Memory reference');
    return value;
}
function text(value, maximum) {
    if (typeof value !== 'string' || !value.trim() || value.length > maximum || /[\u0000-\u001f]/u.test(value)) {
        throw new TypeError('Invalid Memory text');
    }
    return value;
}
function integer(value, minimum = 1, maximum = Number.MAX_SAFE_INTEGER) {
    if (typeof value !== 'number' || !Number.isSafeInteger(value) || value < minimum || value > maximum) {
        throw new TypeError('Invalid Memory sequence or revision');
    }
    return value;
}
function enumeration(value, values) {
    if (typeof value !== 'string' || !values.includes(value))
        throw new TypeError('Unknown Memory option');
    return value;
}
function timestamp(value) {
    if (typeof value !== 'string' || !/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?(?:Z|[+-]\d{2}:\d{2})$/u.test(value)
        || !Number.isFinite(Date.parse(value)))
        throw new TypeError('Expected ISO date time');
    const [year, month, day] = value.slice(0, 10).split('-').map(Number);
    if (!year || !month || !day || month > 12 || day > new Date(Date.UTC(year, month, 0)).getUTCDate()) {
        throw new TypeError('Invalid date');
    }
    return value;
}
function array(value, maximum, minimum = 0) {
    if (!Array.isArray(value) || value.length < minimum || value.length > maximum)
        throw new TypeError('Invalid Memory array');
    return value;
}
function refs(value, minimum = 1) {
    const values = array(value, MEMORY_MAX_REFERENCES, minimum).map(ref);
    if (new Set(values).size !== values.length)
        throw new TypeError('Duplicate Memory references');
    return values;
}
function revisions(value) {
    const entries = Object.entries(object(value));
    if (entries.length > MEMORY_MAX_REFERENCES)
        throw new TypeError('Too many Memory revisions');
    return Object.fromEntries(entries.map(([key, revision]) => [ref(key), integer(revision)]));
}
function ordered(from, through) {
    if (typeof from === 'number' && typeof through === 'number' && from > through)
        throw new TypeError('Reversed Memory range');
}
function proposalContent(value, depth = 0) {
    if (depth > 12)
        throw new TypeError('Memory content too deeply nested');
    if (value === null || typeof value === 'boolean' || typeof value === 'string')
        return value;
    if (typeof value === 'number' && Number.isFinite(value))
        return value;
    if (Array.isArray(value))
        return array(value, 100).map(entry => proposalContent(entry, depth + 1));
    const entries = Object.entries(object(value));
    if (entries.length > 128 || entries.some(([key]) => RESERVED.has(key.toLowerCase().replaceAll('_', ''))))
        throw new TypeError('Reserved Memory content field');
    return Object.fromEntries(entries.map(([key, child]) => [key, proposalContent(child, depth + 1)]));
}
function typedContent(value) {
    const content = proposalContent(value);
    if (Buffer.byteLength(JSON.stringify(content)) > 32_768)
        throw new TypeError('Memory content exceeds storage limit');
    if (content === null)
        throw new TypeError('Memory content cannot be null');
    if (Array.isArray(content) || typeof content !== 'object' || !Object.hasOwn(content, 'category'))
        return content;
    const typed = content;
    if (typed.category === 'object')
        typed.category = 'entity';
    const entity = typed.category === 'entity';
    if (!entity && typed.category !== 'fact')
        throw new TypeError('Unsupported typed Memory category');
    object(typed, entity ? ['category', 'entityKind', 'entityType', 'name', 'aliases', 'identifiers', 'qualifiers']
        : ['category', 'subjectMemoryRef', 'subjectLocalRef', 'predicate', 'value', 'qualifiers', 'aliases']);
    if (typed.aliases !== undefined)
        array(typed.aliases, 32).forEach(value => text(value, 256));
    if (typed.qualifiers !== undefined && Object.keys(object(typed.qualifiers)).length > 32) {
        throw new TypeError('Too many typed Memory qualifiers');
    }
    if (entity) {
        if (typed.entityKind !== undefined && (typeof typed.entityKind !== 'string'
            || !/^[a-z][a-z0-9_]{0,63}$/u.test(typed.entityKind)))
            throw new TypeError('Invalid Memory entity kind');
        if (typeof typed.entityType !== 'string' || !/^[a-z][a-z0-9_]{0,63}$/u.test(typed.entityType))
            throw new TypeError('Invalid Memory entity type');
        text(typed.name, 512);
        if (typed.identifiers !== undefined) {
            const identifiers = object(typed.identifiers);
            if (Object.keys(identifiers).length > 32)
                throw new TypeError('Too many typed Memory identifiers');
            for (const value of Object.values(identifiers))
                text(value, 512);
        }
    }
    else {
        if ((typed.subjectMemoryRef === undefined) === (typed.subjectLocalRef === undefined))
            throw new TypeError('A fact requires exactly one subject reference');
        ref(typed.subjectMemoryRef ?? typed.subjectLocalRef);
        text(typed.predicate, 128);
        if (!Object.hasOwn(typed, 'value'))
            throw new TypeError('A fact requires a value');
    }
    return typed;
}
function evidenceSpans(value) {
    const spans = array(value, 16, 1).map(entry => {
        const item = object(entry, ['sourceEvidenceRef', 'span', 'unit']);
        if (item.unit !== 'unicode_codepoint')
            throw new TypeError('Expected Unicode code point spans');
        const span = array(item.span, 2, 2).map(offset => integer(offset, 0));
        if (span[0] >= span[1])
            throw new TypeError('Empty or reversed evidence span');
        return { sourceEvidenceRef: ref(item.sourceEvidenceRef), span, unit: 'unicode_codepoint' };
    });
    if (new Set(spans.map(span => JSON.stringify(span))).size !== spans.length)
        throw new TypeError('Duplicate evidence spans');
    return spans;
}
/** Both the tools and direct Python bridge validate the exact same model payload. */
export function parseMemoryInput(action, raw) {
    if (Buffer.byteLength(raw) > MEMORY_BYTES_PER_REQUEST * 3 / 4)
        throw new TypeError('Memory arguments exceed input limit');
    const value = JSON.parse(raw);
    let parsed;
    if (action === 'get_entity_taxonomy') {
        parsed = object(value, []);
    }
    else if (action === 'get_session_events') {
        const input = object(value, ['sessionRef', 'fromSeq', 'throughSeq', 'cursor']);
        parsed = { sessionRef: ref(input.sessionRef) };
        for (const key of ['fromSeq', 'throughSeq'])
            if (input[key] !== undefined)
                parsed[key] = integer(input[key]);
        ordered(parsed.fromSeq, parsed.throughSeq);
    }
    else if (action === 'search_sessions') {
        const input = object(value, ['query', 'sessionType', 'occurredFrom', 'occurredTo', 'flowRef', 'cursor']);
        parsed = {};
        if (input.query !== undefined)
            parsed.query = text(input.query, 2000);
        if (input.sessionType !== undefined)
            parsed.sessionType = enumeration(input.sessionType, ['moyin_flow_task', 'astrbot_chat', 'stubuddy_chat', 'moyin_unified_task']);
        if (input.flowRef !== undefined)
            parsed.flowRef = ref(input.flowRef);
        for (const key of ['occurredFrom', 'occurredTo'])
            if (input[key] !== undefined)
                parsed[key] = timestamp(input[key]);
        if (parsed.occurredFrom !== undefined && parsed.occurredTo !== undefined
            && Date.parse(String(parsed.occurredFrom)) > Date.parse(String(parsed.occurredTo)))
            throw new TypeError('Reversed time range');
    }
    else if (action === 'search_memories') {
        const input = object(value, ['query', 'memoryType', 'statuses', 'validAt', 'sourceSessionRef', 'cursor']);
        parsed = {};
        if (input.query !== undefined)
            parsed.query = text(input.query, 2000);
        if (input.memoryType !== undefined)
            parsed.memoryType = enumeration(input.memoryType, TYPES);
        if (input.statuses !== undefined) {
            const statuses = array(input.statuses, 3, 1).map(status => enumeration(status, ['active', 'proposed', 'superseded']));
            if (new Set(statuses).size !== statuses.length)
                throw new TypeError('Duplicate statuses');
            parsed.statuses = statuses;
        }
        if (input.validAt !== undefined)
            parsed.validAt = timestamp(input.validAt);
        if (input.sourceSessionRef !== undefined)
            parsed.sourceSessionRef = ref(input.sourceSessionRef);
    }
    else if (action === 'search_entities') {
        const input = object(value, ['entityType', 'name', 'identifiers', 'qualifiers', 'cursor']);
        parsed = { entityType: text(input.entityType, 64) };
        if (input.name !== undefined)
            parsed.name = text(input.name, 512);
        for (const key of ['identifiers', 'qualifiers']) {
            if (input[key] === undefined)
                continue;
            const entries = Object.entries(object(input[key]));
            if (entries.length > 16)
                throw new TypeError('Too many entity identity fields');
            parsed[key] = Object.fromEntries(entries.map(([name, child]) => [name, text(child, 512)]));
        }
        if (!parsed.name && !Object.keys(parsed.identifiers ?? {}).length)
            throw new TypeError('Entity search needs a name or identifier');
    }
    else if (action === 'get_memory_details') {
        parsed = { memoryRefs: array(object(value, ['memoryRefs']).memoryRefs, 20, 1).map(ref) };
        if (new Set(parsed.memoryRefs).size !== parsed.memoryRefs.length)
            throw new TypeError('Duplicate Memory references');
    }
    else if (action === 'commit_memory_patch') {
        const input = object(value, ['validatedPatchRef', 'validationHash', 'operationId']);
        if (typeof input.validationHash !== 'string' || !/^[a-f0-9]{64}$/u.test(input.validationHash))
            throw new TypeError('Invalid validation hash');
        parsed = { validatedPatchRef: ref(input.validatedPatchRef), validationHash: input.validationHash, operationId: ref(input.operationId) };
    }
    else {
        const input = object(value, ['baseRevisions', 'memories', 'relations', 'continuations']);
        const memories = array(input.memories, 20).map(value => {
            const item = object(value, ['localRef', 'memoryType', 'content', 'evidenceRefs', 'sourceSessionRefs',
                'expectedMemoryRef', 'expectedRevision', 'validFrom', 'validUntil', 'evidenceSpans']);
            const candidate = {
                localRef: ref(item.localRef), memoryType: enumeration(item.memoryType, TYPES), content: typedContent(item.content),
                evidenceRefs: refs(item.evidenceRefs), sourceSessionRefs: refs(item.sourceSessionRefs),
            };
            if (item.evidenceSpans !== undefined)
                candidate.evidenceSpans = evidenceSpans(item.evidenceSpans);
            if ((item.expectedMemoryRef === undefined) !== (item.expectedRevision === undefined))
                throw new TypeError('Update needs a reference and revision');
            if (item.expectedMemoryRef !== undefined) {
                candidate.expectedMemoryRef = ref(item.expectedMemoryRef);
                candidate.expectedRevision = integer(item.expectedRevision);
            }
            if (item.validFrom !== undefined)
                candidate.validFrom = timestamp(item.validFrom);
            if (item.validUntil !== undefined)
                candidate.validUntil = item.validUntil === null ? null : timestamp(item.validUntil);
            if (typeof candidate.validFrom === 'string' && typeof candidate.validUntil === 'string'
                && Date.parse(candidate.validFrom) >= Date.parse(candidate.validUntil))
                throw new TypeError('Reversed validity range');
            return candidate;
        });
        const relations = array(input.relations, 20).map(value => {
            const item = object(value, ['localRef', 'leftMemoryRef', 'rightMemoryRef', 'predicate', 'evidenceRefs',
                'evidenceSpans', 'identityQualifiers', 'rationale']);
            if (typeof item.predicate !== 'string' || !/^[a-z][a-z0-9_]{0,63}$/u.test(item.predicate))
                throw new TypeError('Invalid relation predicate');
            const relation = { localRef: ref(item.localRef), predicate: item.predicate, evidenceRefs: refs(item.evidenceRefs) };
            if (item.leftMemoryRef !== undefined)
                relation.leftMemoryRef = ref(item.leftMemoryRef);
            if (item.rightMemoryRef !== undefined)
                relation.rightMemoryRef = ref(item.rightMemoryRef);
            if (relation.leftMemoryRef === undefined || relation.rightMemoryRef === undefined)
                throw new TypeError('Relation needs both endpoints');
            if (relation.leftMemoryRef === relation.rightMemoryRef)
                throw new TypeError('Relation endpoints must differ');
            if (item.evidenceSpans !== undefined)
                relation.evidenceSpans = evidenceSpans(item.evidenceSpans);
            if (item.identityQualifiers !== undefined) {
                const qualifiers = object(item.identityQualifiers);
                if (Object.keys(qualifiers).length > 16)
                    throw new TypeError('Too many relation qualifiers');
                for (const [key, value] of Object.entries(qualifiers)) {
                    text(key, 128);
                    text(value, 512);
                }
                relation.identityQualifiers = qualifiers;
            }
            if (item.rationale !== undefined)
                relation.rationale = text(item.rationale, 1000);
            return relation;
        });
        const localRefs = [...memories, ...relations].map(item => item.localRef);
        if (new Set(localRefs).size !== localRefs.length)
            throw new TypeError('Duplicate local references');
        const continuations = array(input.continuations, 10).map(value => {
            const item = object(value, ['fromSessionRef', 'toSessionRef', 'relation', 'eventRange', 'evidenceRefs']);
            const continuation = {
                fromSessionRef: ref(item.fromSessionRef), toSessionRef: ref(item.toSessionRef),
                relation: enumeration(item.relation, ['continue_same_thread', 'related_only']), evidenceRefs: refs(item.evidenceRefs),
            };
            if (item.fromSessionRef === item.toSessionRef)
                throw new TypeError('A Session cannot continue itself');
            if (item.eventRange !== undefined) {
                const range = object(item.eventRange, ['fromSeq', 'throughSeq']);
                continuation.eventRange = { fromSeq: integer(range.fromSeq), throughSeq: integer(range.throughSeq) };
                ordered(range.fromSeq, range.throughSeq);
            }
            return continuation;
        });
        if (!memories.length && !relations.length && !continuations.length)
            throw new TypeError('Memory patch cannot be empty');
        parsed = { baseRevisions: revisions(input.baseRevisions), memories, relations, continuations };
    }
    const input = value;
    if (input.cursor !== undefined) {
        if (typeof input.cursor !== 'string' || !CURSOR.test(input.cursor))
            throw new TypeError('Invalid continuation cursor');
        parsed.cursor = input.cursor;
    }
    return parsed;
}
function freeze(value) {
    if (value && typeof value === 'object') {
        for (const child of Object.values(value))
            freeze(child);
        Object.freeze(value);
    }
    return value;
}
/** Copy before validating so later caller mutations cannot widen an in-flight job. */
export function freezeMemoryTaskScope(value) {
    const scope = object(structuredClone(value), ['taskId', 'operationId', 'taskKind', 'purpose', 'subject', 'bindingRef',
        'authorizedSessionRefs', 'sourceWatermarks', 'expectedRevisions', 'callBudget', 'taxonomyVersion', 'taxonomyHash']);
    ref(scope.taskId);
    ref(scope.operationId);
    if (scope.taskKind !== 'extract' || scope.purpose !== 'memory_extraction')
        throw new TypeError('Unsupported Memory task');
    const subject = object(scope.subject, ['userId', 'accountGeneration']);
    ref(subject.userId);
    ref(subject.accountGeneration);
    if (scope.bindingRef !== undefined) {
        const binding = object(scope.bindingRef, ['bindingId', 'bindingGeneration']);
        ref(binding.bindingId);
        ref(binding.bindingGeneration);
    }
    const sessions = refs(scope.authorizedSessionRefs, 0);
    const watermarks = object(scope.sourceWatermarks);
    if (Object.keys(watermarks).length !== sessions.length || sessions.some(session => !Object.hasOwn(watermarks, session))) {
        throw new TypeError('Memory task requires an exact watermark for every authorized Session');
    }
    for (const seq of Object.values(watermarks))
        integer(seq, 0);
    if (scope.expectedRevisions !== undefined)
        revisions(scope.expectedRevisions);
    if (scope.taxonomyVersion !== undefined || scope.taxonomyHash !== undefined) {
        text(scope.taxonomyVersion, 128);
        if (typeof scope.taxonomyHash !== 'string' || !/^sha256:[a-f0-9]{64}$/u.test(scope.taxonomyHash)) {
            throw new TypeError('Expected a frozen entity taxonomy hash');
        }
    }
    const budget = object(scope.callBudget, ['maxCalls', 'maxReferences', 'maxResultBytes']);
    integer(budget.maxCalls, 1, MEMORY_MAX_CALLS);
    integer(budget.maxReferences, 1, MEMORY_MAX_REFERENCES);
    integer(budget.maxResultBytes, 1, MEMORY_MAX_JOB_BYTES);
    return freeze(scope);
}
export function failure(status, code, retryable = false) {
    return { status, coverage: 'partial', evidenceRefs: [], sourceVersions: [], retryable,
        ...(code === undefined ? {} : { issues: [{ code }] }) };
}
export function normalizeMemoryResult(value) {
    const result = object(value, ['status', 'coverage', 'data', 'evidenceRefs', 'sourceVersions', 'nextCursor', 'retryable', 'issues']);
    if (typeof result.status !== 'string' || !STATUSES.has(result.status)
        || !['complete', 'partial'].includes(String(result.coverage)))
        throw new TypeError('Invalid Memory result');
    const evidenceRefs = result.evidenceRefs === undefined ? [] : refs(result.evidenceRefs, 0);
    const sourceVersions = result.sourceVersions === undefined ? [] : array(result.sourceVersions, 128).map(value => text(value, 512));
    if (result.retryable !== undefined && typeof result.retryable !== 'boolean')
        throw new TypeError('Invalid retryability');
    if (result.nextCursor !== undefined && (typeof result.nextCursor !== 'string' || !CURSOR.test(result.nextCursor)))
        throw new TypeError('Invalid returned cursor');
    if (result.issues !== undefined)
        for (const issue of array(result.issues, 128))
            text(object(issue, ['code', 'locator']).code, 128);
    return { ...result, evidenceRefs, sourceVersions, retryable: result.retryable ?? false };
}
/** Deterministic identity for the parameters covered by a host-signed cursor. */
export function cursorIdentity(action, input) {
    const value = object(input);
    return JSON.stringify([action, Object.entries(value).filter(([key]) => key !== 'cursor').sort(([left], [right]) => left.localeCompare(right))]);
}
//# sourceMappingURL=protocol.js.map
