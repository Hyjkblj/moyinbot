import { createHash, randomUUID } from 'node:crypto';
import { appendFile, link, mkdir, readFile, rm, truncate, writeFile } from 'node:fs/promises';
import { dirname } from 'node:path';
import { isDeepStrictEqual } from 'node:util';
const pending = new Map();
// Each ledger directory is owned by one host process.
export async function serial(key, operation) {
    const result = (pending.get(key) ?? Promise.resolve()).then(operation);
    const barrier = result.then(() => undefined, () => undefined);
    pending.set(key, barrier);
    try {
        return await result;
    }
    finally {
        if (pending.get(key) === barrier)
            pending.delete(key);
    }
}
export function opaqueId(...parts) {
    return createHash('sha256').update(JSON.stringify(parts)).digest('hex');
}
function isId(value) {
    return typeof value === 'string' && value.trim().length > 0 && value.length <= 512 && !value.includes('\0');
}
export function requireIds(...values) {
    if (!values.every(isId))
        throw new TypeError('Session identifiers must be nonempty strings of at most 512 characters');
}
export function sourceTime(value) {
    const isoTime = /^\d{4}-\d\d-\d\dT(?:[01]\d|2[0-3]):[0-5]\d:[0-5]\d(?:\.\d+)?(?:Z|[+-]\d\d:\d\d)$/u;
    if (typeof value !== 'string' || !isoTime.test(value) || !Number.isFinite(Date.parse(value)))
        return null;
    const date = value.slice(0, 10);
    const midnight = new Date(date + 'T00:00:00Z');
    return Number.isFinite(+midnight) && midnight.toISOString().startsWith(date) ? new Date(value).toISOString() : null;
}
const purposes = ['student_assistant', 'memory_extraction'];
const actors = ['student', 'assistant', 'teacher', 'system'];
function isObject(value) {
    return typeof value === 'object' && value !== null && !Array.isArray(value);
}
function canonicalTime(value) {
    return typeof value === 'string' && sourceTime(value) === value;
}
function isMeta(value, type, id) {
    if (!isObject(value) || value.recordType !== 'session_meta' || value.schemaVersion !== 1
        || value.sessionId !== id || value.sessionType !== type || value.status !== 'active'
        || value.purpose !== 'student_assistant' || !canonicalTime(value.createdAt)
        || !isObject(value.subject) || ![value.subject.userId, value.subject.accountGeneration].every(isId))
        return false;
    if (type === 'moyin_flow_task') {
        return isObject(value.flow) && [value.flow.flowId, value.flow.flowVersionId, value.flow.flowInstanceId].every(isId);
    }
    const chat = value.chat;
    return isObject(chat) && chat.conversationEpisodeId === id && chat.messageType === 'FriendMessage'
        && [chat.bindingId, chat.bindingGeneration, chat.platformId, chat.peerKey].every(isId)
        && ['initial', 'idle', 'reset'].some(boundary => chat.boundary === boundary)
        && (chat.startedAt === null || canonicalTime(chat.startedAt))
        && (chat.boundaryAt === undefined || chat.boundaryAt === null || canonicalTime(chat.boundaryAt))
        && (chat.boundary === 'initial' ? chat.previousEpisodeId === undefined : isId(chat.previousEpisodeId));
}
function isEvent(value, meta, seq) {
    if (!isObject(value) || value.recordType !== 'session_event' || value.schemaVersion !== 1
        || value.payloadVersion !== 1 || value.sessionId !== meta.sessionId || value.sessionType !== meta.sessionType
        || value.sessionSeq !== seq || !isId(value.idempotencyKey) || !isId(value.eventType)
        || value.eventId !== opaqueId(meta.sessionId, value.idempotencyKey) || !canonicalTime(value.recordedAt)
        || (value.occurredAt !== null && !canonicalTime(value.occurredAt))
        || !isObject(value.quality) || typeof value.quality.sourceConfirmed !== 'boolean'
        || value.quality.time !== (value.occurredAt === null ? 'unknown' : 'source')
        || !Array.isArray(value.allowedUses) || !value.allowedUses.every(use => purposes.includes(use))
        || typeof value.actor !== 'string' || !actors.includes(value.actor)
        || !isObject(value.sourceRef) || !isObject(value.payload))
        return false;
    if (value.eventType === 'attachment.registered' && !isAttachment(value.payload.attachment))
        return false;
    const source = value.sourceRef;
    if (meta.sessionType === 'moyin_flow_task') {
        const atNode = value.eventType.startsWith('flow.node_') || value.eventType === 'attachment.registered'
            || source.nodeKey !== undefined || source.nodeInstanceId !== undefined;
        const atSubmission = value.eventType === 'flow.node_submitted' || source.entityType === 'node_submission';
        return source.system === 'moyin' && isId(source.entityType)
            && (value.eventType.startsWith('flow.') || value.eventType === 'attachment.registered')
            && source.flowId === meta.flow.flowId && source.flowInstanceId === meta.flow.flowInstanceId
            && source.flowVersionId === meta.flow.flowVersionId
            && (!atNode || (isId(source.nodeKey) && isId(source.nodeInstanceId)))
            && (!atSubmission || (isId(source.nodeKey) && isId(source.nodeInstanceId) && isId(source.submissionId)
                && typeof source.attemptNo === 'number' && Number.isSafeInteger(source.attemptNo) && source.attemptNo > 0));
    }
    return source.system === 'astrbot' && isId(source.messageId)
        && (value.eventType.startsWith('chat.') || value.eventType === 'attachment.registered')
        && source.platformId === meta.chat.platformId && source.peerKey === meta.chat.peerKey
        && source.messageType === meta.chat.messageType && source.bindingId === meta.chat.bindingId
        && source.bindingGeneration === meta.chat.bindingGeneration;
}
export async function loadLedger(path, type, id) {
    let data;
    try {
        data = await readFile(path);
    }
    catch (error) {
        if (error.code === 'ENOENT')
            return undefined;
        throw error;
    }
    // A final newline commits the whole record, including multibyte text.
    const committedBytes = data.lastIndexOf(0x0a) + 1;
    const decoder = new TextDecoder('utf-8', { fatal: true });
    const records = [];
    for (let offset = 0; offset < committedBytes;) {
        const end = data.indexOf(0x0a, offset);
        try {
            records.push(JSON.parse(decoder.decode(data.subarray(offset, end))));
        }
        catch {
            throw new Error('Invalid session JSONL at ' + path + ':' + (records.length + 1));
        }
        offset = end + 1;
    }
    const [meta] = records;
    if (!isMeta(meta, type, id))
        throw new Error('Invalid session metadata at ' + path + ':1');
    const events = [];
    const keys = new Set();
    for (let seq = 1; seq < records.length; seq++) {
        const event = records[seq];
        if (!isEvent(event, meta, seq) || keys.has(event.idempotencyKey)) {
            throw new Error('Invalid session event at ' + path + ':' + (seq + 1));
        }
        keys.add(event.idempotencyKey);
        events.push(event);
    }
    return {
        meta: meta,
        events, ...(committedBytes < data.length ? { partialTailAt: committedBytes } : {}),
    };
}
export async function appendEvent(path, meta, input, ledger) {
    const sessionSeq = (ledger?.events.length ?? 0) + 1;
    const line = JSON.stringify({
        ...input, recordType: 'session_event', schemaVersion: 1, payloadVersion: 1, sessionSeq,
        sessionId: meta.sessionId, sessionType: meta.sessionType,
        eventId: opaqueId(meta.sessionId, input.idempotencyKey), recordedAt: new Date().toISOString(),
    });
    const event = JSON.parse(line);
    if (!isEvent(event, meta, sessionSeq))
        throw new TypeError('Invalid session event');
    const previous = ledger?.events.find(row => row.idempotencyKey === input.idempotencyKey);
    if (previous && !isDeepStrictEqual(previous, { ...event, sessionSeq: previous.sessionSeq, recordedAt: previous.recordedAt })) {
        throw new Error('Session idempotency key conflicts with a previously recorded event');
    }
    if (ledger?.partialTailAt !== undefined)
        await truncate(path, ledger.partialTailAt);
    if (previous)
        return previous;
    if (ledger) {
        await appendFile(path, line + '\n', { encoding: 'utf8', flush: true });
        return event;
    }
    await mkdir(dirname(path), { recursive: true, mode: 0o700 });
    const temporary = path + '.' + randomUUID() + '.tmp';
    try {
        await writeFile(temporary, JSON.stringify(meta) + '\n' + line + '\n', { flag: 'wx', mode: 0o600, flush: true });
        // Publish the complete metadata and first event without replacing an existing file.
        await link(temporary, path);
    }
    finally {
        await rm(temporary, { force: true });
    }
    return event;
}
function isAttachment(value) {
    return isObject(value) && ['student_upload', 'flow_asset', 'chat_attachment'].some(type => value.resourceType === type)
        && isId(value.resourceId) && ['submission', 'template', 'reference', 'message'].some(role => value.role === role)
        && [value.originalName, value.contentType, value.sha256].every(field => field === undefined || typeof field === 'string')
        && (value.sizeBytes === undefined || (typeof value.sizeBytes === 'number' && Number.isSafeInteger(value.sizeBytes) && value.sizeBytes >= 0))
        && (value.sourceVersion === undefined || isId(value.sourceVersion) || Number.isSafeInteger(value.sourceVersion));
}
export function attachmentPayload(attachment, system) {
    if (!isAttachment(attachment))
        throw new TypeError('Invalid attachment reference');
    const { resourceType, resourceId, role, originalName, contentType, sizeBytes, sha256, sourceVersion } = attachment;
    return {
        attachment: {
            resourceType, resourceId, role,
            ...(originalName === undefined ? {} : { originalName }),
            ...(contentType === undefined ? {} : { contentType }),
            ...(sizeBytes === undefined ? {} : { sizeBytes }),
            ...(sha256 === undefined ? {} : { sha256 }),
            ...(sourceVersion === undefined ? {} : { sourceVersion }),
        },
        downloadRef: { system, resourceId, authorization: 'resolve_at_read_time' },
    };
}
export function isChatRemoval(eventType) {
    return eventType === 'chat.message_retracted' || eventType === 'chat.message_deleted';
}
function chatSnapshotEvents(events, waterline) {
    const redactedIds = new Set();
    const latestEdits = new Map();
    const eventSequences = new Map(events.map(event => [event.eventId, event.sessionSeq]));
    // Retractions apply even to a read pinned to a previous watermark.
    for (const event of events) {
        const target = event.payload.targetEventId;
        if (typeof target !== 'string')
            continue;
        if (isChatRemoval(event.eventType))
            redactedIds.add(target);
        if (event.eventType === 'chat.message_edited' && event.sessionSeq <= waterline)
            latestEdits.set(target, event);
    }
    const visible = [];
    for (const event of events.slice(0, waterline)) {
        const target = event.payload.replyToEventId ?? event.payload.targetEventId;
        if (isChatRemoval(event.eventType)) {
            visible.push(event);
            continue;
        }
        if (typeof target === 'string' && redactedIds.has(target))
            redactedIds.add(event.eventId);
        if (redactedIds.has(event.eventId) || latestEdits.has(event.eventId))
            continue;
        if (event.eventType === 'chat.message_edited' && typeof target === 'string' && latestEdits.get(target) !== event)
            continue;
        if (event.eventType === 'chat.message_edited' && typeof target === 'string') {
            const targetSessionSeq = eventSequences.get(target);
            visible.push({
                ...event,
                payload: { ...event.payload, ...(targetSessionSeq === undefined ? {} : { targetSessionSeq }) },
            });
            continue;
        }
        visible.push(event);
    }
    return visible;
}
export function readSnapshot(ledger, options, status = 'active') {
    const { meta, events, partialTailAt } = ledger;
    const { purpose, afterSeq = 0, throughSeq = Math.max(afterSeq, events.length) } = options;
    if (!purposes.includes(purpose) || !Number.isSafeInteger(afterSeq) || afterSeq < 0
        || !Number.isSafeInteger(throughSeq) || throughSeq < afterSeq)
        throw new TypeError('Invalid session read range or purpose');
    const waterline = Math.min(throughSeq, events.length);
    const projected = meta.sessionType === 'astrbot_chat' ? chatSnapshotEvents(events, waterline) : events.slice(0, waterline);
    const visible = projected.filter(event => event.sessionSeq > afterSeq && event.allowedUses.includes(purpose));
    if (meta.sessionType === 'moyin_flow_task') {
        for (const { eventType } of projected) {
            if (eventType === 'flow.completed' || eventType === 'flow.closed' || eventType === 'task.completed')
                status = 'closed';
            if (eventType === 'flow.paused')
                status = 'paused';
            if (eventType === 'flow.resumed' || eventType === 'flow.entered' || eventType === 'task.entered' || eventType === 'task.received')
                status = 'active';
        }
    }
    const attachments = visible.flatMap(({ eventType, eventId, sessionSeq, payload, sourceRef }) => eventType === 'attachment.registered' && isAttachment(payload.attachment)
        ? [{ ...payload.attachment, eventId, sessionSeq, sourceRef }] : []);
    const unknownBoundary = meta.sessionType === 'astrbot_chat' && meta.chat.boundary !== 'initial' && meta.chat.boundaryAt == null;
    const partial = partialTailAt !== undefined || throughSeq > events.length || unknownBoundary
        || events.slice(afterSeq, waterline).some(event => event.allowedUses.includes(purpose)
            && (!event.quality.sourceConfirmed || event.quality.time === 'unknown'));
    return { meta, events: visible, attachments, asOfSessionSeq: waterline, coverage: partial ? 'partial' : 'complete', status };
}
//# sourceMappingURL=ledger.js.map
