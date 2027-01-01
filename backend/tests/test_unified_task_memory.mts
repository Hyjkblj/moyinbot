import assert from 'node:assert/strict';
import test from 'node:test';
import { parseMemoryJobRequest, runMemoryJobRequest } from '../runtime/memory-agent/core/plugins/memory/job-runner.js';

const hash = 'a'.repeat(64);
const taxonomy = { taxonomyVersion: 'entity-taxonomy-v1', taxonomyHash: `sha256:${hash}`,
    entityTypes: [{ entityKind: 'group', entityType: 'class_group', stableIdentifierKeys: [], identifierScopeKeys: [], requiredIdentityQualifiers: [] },
        { entityKind: 'academic_object', entityType: 'academic_program', stableIdentifierKeys: [], identifierScopeKeys: [], requiredIdentityQualifiers: [] }], relations: [],
    sourceAnchors: [{ entityType: 'moyin_form_submission' }] };

async function run(reply: unknown, answer = '27软件工程3班') {
    const patches: any[] = [];
    const request = parseMemoryJobRequest(JSON.stringify({
        input: 'Extract authorized task response.', sourceSessionRef: 'unified-task-event',
        scope: { taskId: 'job', operationId: 'op', taskKind: 'extract', purpose: 'memory_extraction',
            subject: { userId: 'u_test', accountGeneration: 'gen' },
            authorizedSessionRefs: ['unified-task-event'], sourceWatermarks: { 'unified-task-event': 1 },
            taxonomyVersion: taxonomy.taxonomyVersion, taxonomyHash: taxonomy.taxonomyHash,
            callBudget: { maxCalls: 16, maxReferences: 32, maxResultBytes: 196608 } },
    }));
    const ok = (data: unknown) => ({ status: 'ok', coverage: 'complete', data });
    const result = await runMemoryJobRequest(request, {
        provider: { async complete() {
            if (reply instanceof Error) throw reply;
            return { role: 'assistant', content: JSON.stringify(reply) };
        } },
        gateway: {
            async getSessionEvents() { return { ...ok({ sessionRef: 'unified-task-event', events: [{
                sessionType: 'moyin_unified_task', eventType: 'flow.node_submitted', eventId: 'event',
                sourceRef: { submissionId: 'submission' }, payload: { payloadSnapshot: { response: answer } },
            }], sourceEvidence: [{ evidenceRef: 'event', sourceEvidenceRef: 'span-source', codePointLength: [...answer].length }] }), evidenceRefs: ['event'] }; },
            async getEntityTaxonomy() { return ok(taxonomy); },
            async validateMemoryPatch(patch: unknown) { patches.push(patch); return ok({ validatedPatchRef: 'handle', validationHash: hash }); },
            async commitMemoryPatch() { return ok({ operationStatus: 'committed', operationId: 'op', validationHash: hash }); },
        },
    });
    return { result, patch: patches[0] };
}

test('unified free-text task extracts literal taxonomy candidates before its single commit', async () => {
    const { result, patch } = await run({ entities: [
        { entityType: 'class_group', name: '27软件工程3班' },
        { entityType: 'academic_program', name: '软件工程' },
    ] });
    assert.equal(result.status, 'committed');
    assert.equal(result.metrics.modelCalls, 1);
    assert.equal(result.metrics.commitCalls, 1);
    const entities = patch.memories.filter((m: any) => m.content.entityKind);
    assert.equal(entities.length, 2);
    assert.deepEqual(entities[1].evidenceSpans[0].span, [2, 6]);
    assert.deepEqual(entities[1].content.identifiers, {});
    assert.equal(patch.memories[1].content.value, '27软件工程3班');
});

for (const reply of [new Error('provider unavailable'), { entities: [{ entityType: 'class_group', name: '编造班级' }] },
    { entities: [{ entityType: 'invented', name: '软件工程' }] }]) {
    test(`invalid or unavailable enrichment preserves the exact evidence-backed response: ${JSON.stringify(reply)}`, async () => {
        const { result, patch } = await run(reply);
        assert.equal(result.status, 'committed');
        assert.equal(patch.memories.length, 2);
        assert.equal(patch.memories[1].content.value, '27软件工程3班');
        assert.equal(result.metrics.commitCalls, 1);
    });
}

test('candidate spans use unicode code points and reject ambiguous repeated names', async () => {
    const { patch } = await run({ entities: [{ entityType: 'academic_program', name: '软件工程' }] }, '😀软件工程');
    assert.deepEqual(patch.memories[2].evidenceSpans[0].span, [1, 5]);
    const repeated = await run({ entities: [{ entityType: 'academic_program', name: '软件工程' }] }, '软件工程与软件工程');
    assert.equal(repeated.patch.memories.length, 2);
});
