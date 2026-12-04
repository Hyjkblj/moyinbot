import { join, resolve } from 'node:path';
import { appendEvent, attachmentPayload, loadLedger, opaqueId, readSnapshot, requireIds, serial, sourceTime } from './ledger.js';
export class MoyinFlowSessions {
    directory;
    constructor(directory) {
        this.directory = resolve(directory, 'flow');
    }
    async append(scope, input) {
        if (!input.eventType.startsWith('flow.'))
            throw new TypeError('Expected a Moyin flow event');
        return this.record(scope, input, input.eventType, input.payload);
    }
    async registerAttachment(scope, input) {
        if (input.attachment.resourceType === 'chat_attachment' || input.attachment.role === 'message') {
            throw new TypeError('Expected a Moyin attachment');
        }
        return this.record(scope, input, 'attachment.registered', attachmentPayload(input.attachment, 'moyin'));
    }
    async read(scope, options) {
        const id = flowSessionId(scope);
        const path = join(this.directory, id + '.jsonl');
        return serial(path, async () => {
            const ledger = await loadLedger(path, 'moyin_flow_task', id);
            if (!ledger)
                return undefined;
            assertScope(ledger.meta, scope);
            return readSnapshot(ledger, options);
        });
    }
    async record(scope, input, eventType, payload) {
        const id = flowSessionId(scope);
        const path = join(this.directory, id + '.jsonl');
        const { userId, accountGeneration } = scope.subject;
        const { flowId, flowVersionId, flowInstanceId } = scope;
        const { entityType, nodeKey, nodeInstanceId, submissionId, attemptNo, sourceRevision, jsonPointer, contentHash } = input.source;
        const sourceRef = {
            system: 'moyin', entityType, flowId, flowVersionId, flowInstanceId,
            ...(nodeKey === undefined ? {} : { nodeKey }),
            ...(nodeInstanceId === undefined ? {} : { nodeInstanceId }),
            ...(submissionId === undefined ? {} : { submissionId }),
            ...(attemptNo === undefined ? {} : { attemptNo }),
            ...(sourceRevision === undefined ? {} : { sourceRevision }),
            ...(jsonPointer === undefined ? {} : { jsonPointer }),
            ...(contentHash === undefined ? {} : { contentHash }),
        };
        const occurredAt = sourceTime(input.occurredAt);
        return serial(path, async () => {
            const ledger = await loadLedger(path, 'moyin_flow_task', id);
            if (ledger)
                assertScope(ledger.meta, scope);
            const meta = ledger?.meta ?? {
                recordType: 'session_meta', schemaVersion: 1, sessionType: 'moyin_flow_task', sessionId: id,
                subject: { userId, accountGeneration }, flow: { flowId, flowVersionId, flowInstanceId },
                purpose: 'student_assistant', createdAt: new Date().toISOString(), status: 'active',
            };
            return appendEvent(path, meta, {
                eventType, idempotencyKey: input.idempotencyKey, occurredAt, actor: input.actor, sourceRef, payload,
                allowedUses: [...new Set(input.allowedUses)].sort(),
                quality: { sourceConfirmed: input.sourceConfirmed ?? true, time: occurredAt ? 'source' : 'unknown' },
            }, ledger);
        });
    }
}
function flowSessionId({ subject, flowId, flowVersionId, flowInstanceId }) {
    requireIds(subject.userId, subject.accountGeneration, flowId, flowVersionId, flowInstanceId);
    return opaqueId('moyin_flow_task', subject.userId, subject.accountGeneration, flowInstanceId);
}
function assertScope(meta, { subject, flowId, flowVersionId, flowInstanceId }) {
    if (meta.subject.userId !== subject.userId || meta.subject.accountGeneration !== subject.accountGeneration
        || meta.flow.flowId !== flowId || meta.flow.flowVersionId !== flowVersionId
        || meta.flow.flowInstanceId !== flowInstanceId)
        throw new Error('Moyin flow Session scope mismatch');
}
//# sourceMappingURL=moyin-flow-sessions.js.map