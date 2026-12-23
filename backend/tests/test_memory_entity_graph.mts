import assert from 'node:assert/strict';
import test from 'node:test';
import { ToolRegistry } from '../runtime/memory-agent/core/core/tools/registry.js';
import { registerMemoryTools } from '../runtime/memory-agent/core/plugins/memory/tools.js';

const taxonomyHash = `sha256:${'a'.repeat(64)}`;
const taxonomy = {
    taxonomyVersion: 'entity-taxonomy-v1',
    taxonomyHash,
    entityTypes: [
        { entityKind: 'person', entityType: 'student', stableIdentifierKeys: ['subjectKey', 'accountGeneration'],
            identifierScopeKeys: [], requiredIdentityQualifiers: [] },
        { entityKind: 'group', entityType: 'class_group', stableIdentifierKeys: ['officialClassId'],
            identifierScopeKeys: ['institutionId'], requiredIdentityQualifiers: ['institutionId'] },
        { entityKind: 'academic_object', entityType: 'academic_program', stableIdentifierKeys: ['programId'],
            identifierScopeKeys: ['institutionId'], requiredIdentityQualifiers: ['institutionId'] },
    ],
    relations: [{
        predicate: 'belongs_to_program',
        endpoints: [['class_group', 'academic_program']],
        directed: true,
        identityQualifierKeys: [],
    }],
};

const scope = {
    taskId: 'graph-task',
    operationId: 'graph-operation',
    taskKind: 'extract',
    purpose: 'memory_extraction',
    subject: { userId: 'student-ref', accountGeneration: 'account-generation' },
    authorizedSessionRefs: ['session-ref'],
    sourceWatermarks: { 'session-ref': 5 },
    taxonomyVersion: taxonomy.taxonomyVersion,
    taxonomyHash,
    callBudget: { maxCalls: 8, maxReferences: 32, maxResultBytes: 64_000 },
};

const ok = data => ({ status: 'ok', coverage: 'complete', data });

function patch() {
    const source = { sourceEvidenceRef: 'span-source-1', span: [0, 8], unit: 'unicode_codepoint' };
    const evidence = { evidenceRefs: ['event-ref'], sourceSessionRefs: ['session-ref'] };
    return {
        baseRevisions: {},
        memories: [
            { localRef: 'class-local', memoryType: 'fact', ...evidence,
                content: { category: 'entity', entityKind: 'group', entityType: 'class_group', name: '24软件工程3班' },
                evidenceSpans: [source] },
            { localRef: 'program-local', memoryType: 'fact', ...evidence,
                content: { category: 'entity', entityKind: 'academic_object', entityType: 'academic_program', name: '软件工程' },
                evidenceSpans: [{ ...source, span: [2, 6] }] },
        ],
        relations: [{ localRef: 'relation-local', leftMemoryRef: 'class-local', rightMemoryRef: 'program-local',
            predicate: 'belongs_to_program', evidenceRefs: ['event-ref'], evidenceSpans: [source],
            rationale: '仅提交有来源依据的候选关系。' }],
        continuations: [],
    };
}

function fixture(preparePatch) {
    const calls = { validate: 0, searched: 0, detailRefs: [] };
    const gateway = {
        async getEntityTaxonomy() { return ok(taxonomy); },
        async getSessionEvents() {
            return { ...ok({ sessionRef: 'session-ref', events: [], sourceEvidence: [{ sourceEvidenceRef: 'span-source-1' }] }),
                evidenceRefs: ['event-ref'] };
        },
        async searchSessions() { return ok({ sessions: [] }); },
        async searchMemories() { return ok({ memories: [] }); },
        async searchEntities(input) {
            calls.searched += 1;
            return ok({ entities: [{ memoryRef: 'existing-class', revision: 2,
                entityType: input.entityType, name: input.name, identityStatus: 'candidate',
                matchKind: 'exact_name_candidate' }] });
        },
        async getMemoryDetails(input) {
            calls.detailRefs.push(...input.memoryRefs);
            return ok({ memories: [] });
        },
        async validateMemoryPatch() {
            calls.validate += 1;
            return ok({ validatedPatchRef: 'validation-ref', validationHash: 'b'.repeat(64), outcomes: [] });
        },
        async commitMemoryPatch() { return ok({}); },
    };
    const registry = new ToolRegistry();
    registerMemoryTools(registry, gateway, scope, preparePatch);
    const signal = new AbortController().signal;
    const execute = async (name, input) => JSON.parse(await registry.execute(
        { name, arguments: JSON.stringify(input) }, { signal }));
    return { calls, execute, registry };
}

async function issueReferences(env) {
    await env.execute('get_entity_taxonomy', {});
    await env.execute('get_session_events', { sessionRef: 'session-ref', throughSeq: 5 });
}

test('taxonomy and source-span references are required before graph validation reaches the host', async () => {
    const env = fixture();
    assert.ok(env.registry.listDefinitions().some(tool => tool.function.name === 'get_entity_taxonomy'));
    await issueReferences(env);

    const accepted = await env.execute('validate_memory_patch', patch());
    assert.equal(accepted.status, 'ok');
    assert.equal(env.calls.validate, 1);

    const invalid = patch();
    invalid.relations[0].predicate = 'unregistered_relation';
    const rejected = await env.execute('validate_memory_patch', invalid);
    assert.equal(rejected.status, 'invalid_request');
    assert.equal(env.calls.validate, 1);
});

test('search_entities is taxonomy fenced and only issues exact-match candidate references', async () => {
    const env = fixture();
    await env.execute('get_entity_taxonomy', {});

    const result = await env.execute('search_entities', {
        entityType: 'class_group', name: '24软件工程3班',
    });
    assert.equal(result.status, 'ok');
    assert.equal(env.calls.searched, 1);
    assert.equal((await env.execute('get_memory_details', { memoryRefs: ['existing-class'] })).status, 'ok');
    assert.deepEqual(env.calls.detailRefs, ['existing-class']);

    const rejected = await env.execute('search_entities', {
        entityType: 'class_group', identifiers: { inventedId: 'model-value' },
    });
    assert.equal(rejected.status, 'invalid_request');
    assert.equal(env.calls.searched, 1);
});

test('host patch preparation is re-authorized before the Python gateway call', async () => {
    const env = fixture(input => ({
        ...input,
        memories: input.memories.map((memory, index) => index === 0
            ? { ...memory, evidenceRefs: ['unissued-event'] }
            : memory),
    }));
    await issueReferences(env);

    const rejected = await env.execute('validate_memory_patch', patch());
    assert.equal(rejected.status, 'forbidden');
    assert.equal(env.calls.validate, 0);
});

test('free identity fields and relation endpoints cannot pass the Node graph contract', async () => {
    const env = fixture();
    await issueReferences(env);

    const unregisteredIdentifier = patch();
    unregisteredIdentifier.memories[0].content.identifiers = { inventedId: 'model-value' };
    assert.equal((await env.execute('validate_memory_patch', unregisteredIdentifier)).status, 'invalid_request');

    const factEndpoint = patch();
    factEndpoint.memories[1].content = {
        category: 'fact', subjectLocalRef: 'class-local', predicate: 'major_name', value: '软件工程',
    };
    factEndpoint.relations[0].rightMemoryRef = 'program-local';
    assert.equal((await env.execute('validate_memory_patch', factEndpoint)).status, 'invalid_request');
    assert.equal(env.calls.validate, 0);

    const modelCreatedStudent = patch();
    modelCreatedStudent.memories[0].content = { category: 'entity', entityKind: 'person',
        entityType: 'student', name: '本人' };
    assert.equal((await env.execute('validate_memory_patch', modelCreatedStudent)).status, 'invalid_request');
    assert.equal(env.calls.validate, 0);
});
