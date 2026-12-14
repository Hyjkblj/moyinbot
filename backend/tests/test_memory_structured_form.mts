import assert from 'node:assert/strict';
import test from 'node:test';
import { parseMemoryJobRequest, runMemoryJobRequest } from '../runtime/memory-agent/core/plugins/memory/job-runner.js';

const request = {
    input: 'Extract from the authorized source.', sourceSessionRef: 'session-1',
    scope: { taskId: 'job-1', operationId: 'op', taskKind: 'extract', purpose: 'memory_extraction',
        subject: { userId: 'subject-id', accountGeneration: 'generation' },
        authorizedSessionRefs: ['session-1', 'session-2'], sourceWatermarks: { 'session-1': 3, 'session-2': 8 },
        callBudget: { maxCalls: 32, maxReferences: 64, maxResultBytes: 196608 } },
};
const validationHash = 'a'.repeat(64);
const ok = data => ({ status: 'ok', coverage: 'complete', data });
const parse = value => parseMemoryJobRequest(JSON.stringify(value));

function fixture() {
    const decisions = { fields: [
        { ref: 'f1', personal: true, parts: [
            { predicate: 'grade_name', value: '24' }, { predicate: 'major_name', value: '软件工程' },
            { predicate: 'class_index', value: '3班' },
        ] },
        { ref: 'f2', personal: true, parts: [] },
    ] };
    const event = { eventType: 'flow.node_submitted', eventId: 'event', sessionType: 'moyin_flow_task', actor: 'student',
        sourceRef: { submissionId: 'submission-id' }, payload: { payloadSnapshot: { 'field-1': '24软件工程3班', 'field-2': '南校区' } } };
    const page = { ...ok({ events: [event, { eventType: 'flow.completed' }], sessionRef: 'session-1', asOfSessionSeq: 3,
        structuredForm: { eventId: 'event', title: '学籍信息', fields: [
            { key: 'field-1', label: '班级名', predicate: 'class_name' },
            { key: 'field-2', label: '校区', predicate: 'campus_name' },
        ] } }), evidenceRefs: ['event'] };
    const calls = { requests: [], patches: [], commits: [], reads: [] };
    const gateway = {
        async getSessionEvents(input) { calls.reads.push(input); return page; },
        async validateMemoryPatch(input) {
            calls.patches.push(input);
            return ok({ validatedPatchRef: 'handle', validationHash });
        },
        async commitMemoryPatch(input) {
            calls.commits.push(input);
            return ok({ operationStatus: 'committed', operationId: 'op', validationHash });
        },
    };
    const provider = { async complete(input) {
        calls.requests.push(input);
        return { role: 'assistant', content: input.tools.length ? 'No change.' : JSON.stringify(decisions) };
    } };
    return { page, event, decisions, calls, gateway, provider };
}

test('one inference keeps exact multi-field values, verified spans and the primary evidence', async () => {
    const f = fixture();
    const result = await runMemoryJobRequest(parse(request), f);
    assert.equal(result.status, 'committed');
    assert.deepEqual(f.calls.reads, [{ sessionRef: 'session-1', throughSeq: 3 }]);
    assert.deepEqual(f.calls.commits, [{ validatedPatchRef: 'handle', validationHash, operationId: 'op' }]);
    assert.equal(f.calls.requests.length, 1);
    const prompt = f.calls.requests[0].messages[1].content;
    assert.doesNotMatch(prompt, /subject-id|session-1|field-1|submission-id/);
    assert.deepEqual(JSON.parse(prompt).fields, [{ ref: 'f1', label: '班级名', value: '24软件工程3班' },
        { ref: 'f2', label: '校区', value: '南校区' }]);
    const memories = f.calls.patches[0].memories;
    assert.equal(memories.length, 6);
    assert.ok(memories.every(m => m.evidenceRefs.join() === 'event' && m.sourceSessionRefs.join() === 'session-1'));
    assert.deepEqual(memories.slice(1).map(m => [m.content.predicate, m.content.value]), [
        ['field-1', '24软件工程3班'], ['field-2', '南校区'], ['grade_name', '24'], ['major_name', '软件工程'], ['class_index', '3班'],
    ]);
    assert.deepEqual(memories[4].content.qualifiers, {
        label: '专业名称', span: [2, 6], derivedFrom: 'f1', sourcePredicate: 'field-1', ruleId: 'D-01',
    });
    assert.equal(result.metrics.mode, 'structured_form');
    for (const stage of ['model', 'read', 'validate', 'commit']) {
        assert.equal(result.metrics[stage + 'Calls'], 1);
        assert.ok(result.metrics[stage + 'Ms'] >= 0);
    }
    assert.doesNotMatch(JSON.stringify(result), /软件工程|南校区|subject-id/);
});

test('ambiguous fields, wrong references and invented text go to the general agent before validation', async () => {
    for (const change of [
        f => { f.decisions.fields[0].parts[0].value = '2024'; },
        f => { f.decisions.fields[0].parts[1].predicate = 'student_no'; },
        f => { f.decisions.fields[1].ref = 'f1'; },
        f => { f.decisions.fields[0].personal = false; },
        f => { f.decisions.fields[0].parts = []; },
        f => { f.decisions.review = true; },
        f => { f.page.data.structuredForm.fields[1].predicate = 'major_name'; },
    ]) {
        const f = fixture();
        change(f);
        const result = await runMemoryJobRequest(parse(request), f);
        assert.equal(result.metrics.mode, 'fallback');
        assert.equal(result.status, 'no_change');
        assert.equal(result.metrics.modelCalls, 2);
        assert.ok(f.calls.requests[1].tools.length > 0);
        assert.equal(f.calls.patches.length + f.calls.commits.length, 0);
    }
});

test('missing, omitted, partial, stale or unissued sources never reach the form model', async () => {
    for (const change of [
        f => { delete f.page.data.structuredForm; },
        f => { f.page.evidenceRefs = []; },
        f => { f.page.coverage = 'partial'; },
        f => { f.page.data.asOfSessionSeq = 2; },
        f => { f.event.actor = 'teacher'; },
        f => { f.event.contentOmitted = true; },
        f => { f.page.data.events.unshift({ eventType: 'attachment.registered' }); },
        f => { f.event.payload.memoryDerivedFields = ['field-1']; },
    ]) {
        const f = fixture();
        change(f);
        const result = await runMemoryJobRequest(parse(request), f);
        assert.equal(result.status, 'no_change');
        assert.equal(result.metrics.modelCalls, 1);
        assert.ok(f.calls.requests[0].tools.length > 0);
        assert.equal(f.calls.patches.length + f.calls.commits.length, 0);
    }
    assert.throws(() => parse({ ...request, sourceSessionRef: 'unauthorized' }));
});

test('a failed validation never issues a commit', async () => {
    const f = fixture();
    f.gateway.validateMemoryPatch = async () => ({ status: 'conflict', coverage: 'partial' });
    const result = await runMemoryJobRequest(parse(request), f);
    assert.equal(result.metrics.validateCalls, 1);
    assert.equal(result.metrics.commitCalls, 0);
    assert.equal(result.metrics.mode, 'fallback');
});

test('lost receipt only retries the same handle with no new extraction', async () => {
    const f = fixture();
    const commit = f.gateway.commitMemoryPatch;
    f.gateway.commitMemoryPatch = async () => { throw new Error('unavailable'); };
    const pending = await runMemoryJobRequest(parse(request), f);
    assert.equal(pending.status, 'retry');
    assert.equal(pending.metrics.commitCalls, 1);
    assert.equal(pending.metrics.modelCalls, 1);
    assert.throws(() => parse({ ...request, pendingCommit: pending.pendingCommit }));
    f.gateway.commitMemoryPatch = commit;
    const recovered = await runMemoryJobRequest(parse({ input: 'recover', scope: request.scope,
        pendingCommit: pending.pendingCommit }), f);
    assert.equal(recovered.status, 'committed');
    assert.equal(recovered.metrics.mode, 'recovery');
    assert.equal(recovered.metrics.modelCalls, 0);
    assert.deepEqual(f.calls.commits, [pending.pendingCommit.input]);
});
