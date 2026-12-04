import { readdir } from 'node:fs/promises';
import { basename, join, resolve } from 'node:path';
import { appendEvent, attachmentPayload, isChatRemoval, loadLedger, opaqueId, readSnapshot, requireIds, serial, sourceTime, } from './ledger.js';
const DEFAULT_IDLE_TIMEOUT_MS = 30 * 60 * 1_000;
const sessionIdPattern = /^[0-9a-f]{64}$/u;
export class AstrBotChatSessions {
    directory;
    idleTimeoutMs;
    constructor(directory, { idleTimeoutMs = DEFAULT_IDLE_TIMEOUT_MS } = {}) {
        if (!Number.isSafeInteger(idleTimeoutMs) || idleTimeoutMs < 1)
            throw new TypeError('Invalid chat idle timeout');
        this.directory = resolve(directory, 'chat');
        this.idleTimeoutMs = idleTimeoutMs;
    }
    async recordStudentMessage(scope, input) {
        if (typeof input.text !== 'string')
            throw new TypeError('Expected student message text');
        const directory = join(this.directory, chatIdentity(scope));
        const event = chatEvent(scope, input, 'chat.user_message', 'student', { text: input.text });
        return serial(directory, async () => {
            const episodes = await loadEpisodes(directory, scope);
            const retry = episodes.find(episode => findEvent(episode, event.idempotencyKey));
            if (retry)
                return appendToEpisode(directory, retry, event);
            const active = episodes.at(-1);
            const at = event.occurredAt === null ? undefined : Date.parse(event.occurredAt);
            const lastStudentAt = active ? latestStudentTime(active) : undefined;
            const resets = active !== undefined && input.resetBeforeMessage === true;
            const timeoutAt = lastStudentAt === undefined ? undefined : lastStudentAt + this.idleTimeoutMs;
            const idle = at !== undefined && timeoutAt !== undefined && at >= timeoutAt;
            if (active && !resets && !idle) {
                let target = active;
                if (at !== undefined) {
                    target = episodes[0] ?? active;
                    for (let index = episodes.length - 1; index > 0; index -= 1) {
                        const candidate = episodes[index];
                        if (candidate.meta.chat.boundary === 'reset' && candidate.meta.chat.boundaryAt == null) {
                            // Do not guess which side of an undated reset a late message belongs to.
                            target = active;
                            break;
                        }
                        const boundaryAt = candidate.meta.chat.boundaryAt;
                        if (boundaryAt != null && Date.parse(boundaryAt) <= at) {
                            target = candidate;
                            break;
                        }
                    }
                }
                return appendToEpisode(directory, target, event);
            }
            const id = opaqueId('astrbot_chat', basename(directory), input.messageId);
            const { bindingId, bindingGeneration, platformId, messageType, peerKey } = scope;
            const activeBoundary = active?.meta.chat.boundaryAt;
            const resetHasReliableTime = at !== undefined && (lastStudentAt === undefined || at >= lastStudentAt)
                && (activeBoundary == null || at >= Date.parse(activeBoundary));
            const meta = {
                recordType: 'session_meta', schemaVersion: 1, sessionType: 'astrbot_chat', sessionId: id,
                subject: { userId: scope.subject.userId, accountGeneration: scope.subject.accountGeneration },
                purpose: 'student_assistant', createdAt: new Date().toISOString(), status: 'active',
                chat: {
                    bindingId, bindingGeneration, platformId, messageType, peerKey,
                    conversationEpisodeId: id, boundary: resets ? 'reset' : idle ? 'idle' : 'initial',
                    startedAt: event.occurredAt,
                    boundaryAt: resets ? (resetHasReliableTime ? event.occurredAt : null) : idle ? new Date(timeoutAt).toISOString() : null,
                    ...(active ? { previousEpisodeId: active.meta.sessionId } : {}),
                },
            };
            return appendEvent(join(directory, id + '.jsonl'), meta, event);
        });
    }
    async recordAssistantReply(scope, input) {
        if (typeof input.text !== 'string')
            throw new TypeError('Expected assistant reply text');
        const event = chatEvent(scope, input, 'chat.assistant_reply', 'assistant', { text: input.text, deliveryStatus: 'not_confirmed' });
        return this.appendRelated(scope, input.replyToMessageId, event);
    }
    async recordMessageChange(scope, input) {
        const eventType = 'chat.message_' + input.action;
        if (input.action === 'edited') {
            if (typeof input.text !== 'string')
                throw new TypeError('Expected edited message text');
            return this.appendRelated(scope, input.targetMessageId, chatEvent(scope, input, eventType, 'student', { text: input.text }));
        }
        if (!isChatRemoval(eventType))
            throw new TypeError('Invalid chat message change');
        return this.appendRelated(scope, input.targetMessageId, chatEvent(scope, input, eventType, 'system', {}));
    }
    async registerAttachment(scope, input) {
        if (input.attachment.resourceType !== 'chat_attachment' || input.attachment.role !== 'message') {
            throw new TypeError('Expected an AstrBot message attachment');
        }
        const event = chatEvent(scope, input, 'attachment.registered', 'system', attachmentPayload(input.attachment, 'astrbot'));
        return this.appendRelated(scope, input.targetMessageId, event);
    }
    async read(scope, sessionId, options) {
        const directory = join(this.directory, chatIdentity(scope));
        if (!sessionIdPattern.test(sessionId))
            throw new TypeError('Invalid chat Session ID');
        return serial(directory, async () => {
            const episodes = await loadEpisodes(directory, scope);
            const episode = episodes.find(({ meta }) => meta.sessionId === sessionId);
            return episode && readSnapshot(episode, options, episode === episodes.at(-1) ? 'active' : 'closed');
        });
    }
    async appendRelated(scope, targetMessageId, event) {
        const directory = join(this.directory, chatIdentity(scope));
        requireIds(targetMessageId);
        return serial(directory, async () => {
            const episodes = await loadEpisodes(directory, scope);
            const targetKey = opaqueId('chat.message', targetMessageId);
            const target = episodes.find(episode => findEvent(episode, targetKey));
            const original = target && findEvent(target, targetKey);
            if (!target || !original)
                throw new Error('Original chat message is unavailable in this scope');
            if (episodes.some(episode => episode !== target && findEvent(episode, event.idempotencyKey))) {
                throw new Error('Chat idempotency key points to another Session');
            }
            if (event.allowedUses.some(purpose => !original.allowedUses.includes(purpose))) {
                throw new Error('A related chat event cannot expand the original message allowed uses');
            }
            const isReply = event.eventType === 'chat.assistant_reply';
            if (isReply && original.eventType !== 'chat.user_message')
                throw new TypeError('Assistant reply must reference a student message');
            return appendToEpisode(directory, target, {
                ...event,
                actor: event.eventType === 'chat.message_edited' ? original.actor : event.actor,
                payload: { ...event.payload, [isReply ? 'replyToEventId' : 'targetEventId']: original.eventId },
            });
        });
    }
}
function chatIdentity({ subject, bindingId, bindingGeneration, platformId, messageType, peerKey }) {
    if (messageType !== 'FriendMessage')
        throw new TypeError('Personal chat Sessions require a private message source');
    requireIds(subject.userId, subject.accountGeneration, bindingId, bindingGeneration, platformId, peerKey);
    return opaqueId(subject.userId, subject.accountGeneration, bindingId, bindingGeneration, platformId, messageType, peerKey);
}
function chatEvent(scope, input, eventType, actor, payload) {
    const { messageId, conversationId } = input;
    const { bindingId, bindingGeneration, platformId, messageType, peerKey } = scope;
    requireIds(messageId);
    if (conversationId !== undefined)
        requireIds(conversationId);
    const occurredAt = sourceTime(input.occurredAt);
    const keyType = eventType === 'chat.user_message' || eventType === 'chat.assistant_reply' ? 'chat.message' : eventType;
    return {
        eventType, actor, payload, occurredAt, idempotencyKey: opaqueId(keyType, messageId),
        sourceRef: {
            system: 'astrbot', bindingId, bindingGeneration, platformId, messageType, peerKey, messageId,
            ...(conversationId === undefined ? {} : { conversationId }),
        },
        allowedUses: [...new Set(input.allowedUses)].sort(),
        quality: { sourceConfirmed: true, time: occurredAt ? 'source' : 'unknown' },
    };
}
function findEvent(episode, key) {
    return episode.events.find(event => event.idempotencyKey === key);
}
function appendToEpisode(directory, episode, event) {
    return appendEvent(join(directory, episode.meta.sessionId + '.jsonl'), episode.meta, event, episode);
}
async function loadEpisodes(directory, scope) {
    let filenames;
    try {
        filenames = await readdir(directory);
    }
    catch (error) {
        if (error.code === 'ENOENT')
            return [];
        throw error;
    }
    const byPreviousId = new Map();
    for (const filename of filenames) {
        const id = basename(filename, '.jsonl');
        if (!filename.endsWith('.jsonl') || !sessionIdPattern.test(id))
            continue;
        const episode = await loadLedger(join(directory, filename), 'astrbot_chat', id);
        if (!episode)
            throw new Error('Chat Session disappeared while reading');
        const { chat, subject } = episode.meta;
        if (subject.userId !== scope.subject.userId || subject.accountGeneration !== scope.subject.accountGeneration
            || chat.bindingId !== scope.bindingId || chat.bindingGeneration !== scope.bindingGeneration
            || chat.platformId !== scope.platformId || chat.messageType !== scope.messageType || chat.peerKey !== scope.peerKey) {
            throw new Error('AstrBot chat Session scope mismatch');
        }
        if (byPreviousId.has(chat.previousEpisodeId))
            throw new Error('Ambiguous AstrBot chat Session history');
        byPreviousId.set(chat.previousEpisodeId, episode);
    }
    const ordered = [];
    let id;
    for (let episode = byPreviousId.get(id); episode; episode = byPreviousId.get(id)) {
        ordered.push(episode);
        byPreviousId.delete(id);
        id = episode.meta.sessionId;
    }
    if (byPreviousId.size > 0)
        throw new Error('Incomplete AstrBot chat Session history');
    return ordered;
}
function latestStudentTime(episode) {
    let latestKnown = -Infinity;
    let usable = false;
    let skipResetMessage = episode.meta.chat.boundary === 'reset' && episode.meta.chat.boundaryAt == null;
    for (const event of episode.events) {
        if (event.eventType !== 'chat.user_message')
            continue;
        if (skipResetMessage) {
            skipResetMessage = false;
            continue;
        }
        if (event.occurredAt === null) {
            usable = false;
            continue;
        }
        const at = Date.parse(event.occurredAt);
        if (at >= latestKnown) {
            latestKnown = at;
            usable = true;
        }
    }
    return usable ? latestKnown : undefined;
}
//# sourceMappingURL=astrbot-chat-sessions.js.map