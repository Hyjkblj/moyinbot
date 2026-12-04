export const EVIDENCE_REF_PATTERN = /^[a-f0-9]{64}$/u;
/** Pair the index with visible events so index metadata alone cannot confer access. */
export function documentAttachments(snapshot) {
    const events = new Map(snapshot.events.map(event => [event.eventId, event]));
    return snapshot.attachments.filter(attachment => {
        const event = events.get(attachment.eventId);
        return EVIDENCE_REF_PATTERN.test(attachment.eventId) && event?.eventType === 'attachment.registered'
            && event.sessionType === snapshot.meta.sessionType && event.sessionId === snapshot.meta.sessionId
            && event.sessionSeq === attachment.sessionSeq && event.sessionSeq >= 1
            && event.sessionSeq <= snapshot.asOfSessionSeq && event.allowedUses.includes('memory_extraction');
    });
}
//# sourceMappingURL=attachments.js.map