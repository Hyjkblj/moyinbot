import assert from 'node:assert/strict';
import test from 'node:test';
import { reviewConsistencyBatch } from '../runtime/memory-agent/audit-job-runner.mts';

const modelConfig = { baseUrl: 'https://model.invalid', apiKey: 'test-key', model: 'deepseek-flash', timeoutMs: 1000 };
const privateText = 'private model response value';
const pair = { pairRef: 'p1', targetRef: 'g1', observationRef: 'o1', candidateRef: 'm1' };
const batch = { protocolVersion: 3 as const, phase: 'compare' as const, snapshotRef: 's1', batchRef: 'b1', pairs: [pair] };

test('disables DeepSeek thinking and allocates output budget for the batch result', async () => {
  let requestBody: Record<string, unknown> | undefined;
  const request = async (_url: string | URL, init?: RequestInit) => {
    requestBody = JSON.parse(String(init?.body)) as Record<string, unknown>;
    return Response.json({
      choices: [{ finish_reason: 'stop', message: { content: JSON.stringify({
        protocolVersion: 3,
        phase: 'compare',
        snapshotRef: 's1',
        batchRef: 'b1',
        alignments: [],
        decisions: [{ ...pair, status: 'match' }],
        coveredPairs: ['p1'],
        remainingPairs: [],
      }) } }],
    });
  };
  await reviewConsistencyBatch(batch, modelConfig, request);
  assert.deepEqual(requestBody?.thinking, { type: 'disabled' });
  assert.equal(requestBody?.max_tokens, 4096);
});

test('binds alignment reference echoes and coverage to the issued pair', async () => {
  const alignBatch = { ...batch, phase: 'align' as const };
  const rawPage = {
    protocolVersion: 3,
    phase: 'align',
    snapshotRef: 's1',
    batchRef: 'b1',
    alignments: [{
      pairRef: 'p1', targetRefs: ['unissued'], observationRef: 'wrong', identity: 'same_fact', explanation: 'ignored',
    }],
    decisions: [],
    coveredPairs: ['p1', 'p1'],
    remainingPairs: ['unissued'],
  };
  const request = async () => Response.json({
    choices: [{ finish_reason: 'stop', message: { content: JSON.stringify(rawPage) } }],
  });

  assert.deepEqual(await reviewConsistencyBatch(alignBatch, modelConfig, request), {
    ...rawPage,
    alignments: [{ pairRef: 'p1', targetRefs: ['g1'], observationRef: 'o1', identity: 'same_fact' }],
    coveredPairs: ['p1'],
    remainingPairs: [],
  });
});

test('binds comparison references and coverage to the issued pair without changing its verdict', async () => {
  const rawPage = {
    protocolVersion: 3,
    phase: 'compare',
    snapshotRef: 's1',
    batchRef: 'b1',
    alignments: [],
    decisions: [{
      pairRef: 'p1', targetRef: 'unissued', observationRef: 'wrong', candidateRef: 'unissued',
      status: 'match', explanation: 'ignored',
    }],
    coveredPairs: ['unissued'],
    remainingPairs: ['p1', 'p1'],
  };
  const request = async () => Response.json({
    choices: [{ finish_reason: 'stop', message: { content: JSON.stringify(rawPage) } }],
  });

  assert.deepEqual(await reviewConsistencyBatch(batch, modelConfig, request), {
    ...rawPage,
    decisions: [{ pairRef: 'p1', targetRef: 'g1', observationRef: 'o1', candidateRef: 'm1', status: 'match' }],
    coveredPairs: ['p1'],
    remainingPairs: [],
  });
});

test('keeps an issued pair unfinished when the model returns no decision row', async () => {
  const alignBatch = { ...batch, phase: 'align' as const };
  const request = async () => Response.json({
    choices: [{ finish_reason: 'stop', message: { content: JSON.stringify({
      protocolVersion: 3,
      phase: 'align',
      snapshotRef: 's1',
      batchRef: 'b1',
      alignments: [],
      decisions: [],
      coveredPairs: ['p1'],
      remainingPairs: [],
    }) } }],
  });

  const page = await reviewConsistencyBatch(alignBatch, modelConfig, request);
  assert.deepEqual(page.coveredPairs, []);
  assert.deepEqual(page.remainingPairs, ['p1']);
});

test('still rejects an invalid identity judgement after binding its issued references', async () => {
  const alignBatch = { ...batch, phase: 'align' as const };
  const request = async () => Response.json({
    choices: [{ finish_reason: 'stop', message: { content: JSON.stringify({
      protocolVersion: 3,
      phase: 'align',
      snapshotRef: 's1',
      batchRef: 'b1',
      alignments: [{ pairRef: 'p1', targetRefs: ['unissued'], observationRef: 'wrong', identity: 'guess' }],
      decisions: [],
      coveredPairs: ['p1'],
      remainingPairs: [],
    }) } }],
  });

  await assert.rejects(reviewConsistencyBatch(alignBatch, modelConfig, request), /Invalid consistency alignment/u);
});

test('context v1 binds a single judgment to the issued pair without model reference echoes', async () => {
  const alignBatch = { ...batch, phase: 'align' as const, alignmentContextVersion: 1 as const };
  const request = async (_url: string | URL, init?: RequestInit) => {
    const body = JSON.parse(String(init?.body));
    assert.match(body.messages[0].content, /\{"identity":"same_fact"\}/u);
    assert.deepEqual(JSON.parse(body.messages[1].content), { phase: 'align', pair });
    return Response.json({ choices: [{ finish_reason: 'stop', message: {
      content: JSON.stringify({ identity: 'same_fact', pairRef: 'unsolicited' }),
    } }] });
  };

  assert.deepEqual(await reviewConsistencyBatch(alignBatch, modelConfig, request), {
    protocolVersion: 3, phase: 'align', snapshotRef: 's1', batchRef: 'b1',
    alignments: [{ pairRef: 'p1', targetRefs: ['g1'], observationRef: 'o1', identity: 'same_fact' }],
    decisions: [], coveredPairs: ['p1'], remainingPairs: [],
  });
});

test('context v1 requires a valid judgment for the issued phase', async () => {
  const contextBatch = { ...batch, alignmentContextVersion: 1 as const };
  const reply = (value: object) => async () => Response.json({ choices: [{
    finish_reason: 'stop', message: { content: JSON.stringify(value) },
  }] });
  await assert.rejects(reviewConsistencyBatch(contextBatch, modelConfig, reply({ identity: 'same_fact' })),
    /Missing single comparison judgment/u);
  await assert.rejects(reviewConsistencyBatch(contextBatch, modelConfig, reply({ status: 'guess' })),
    /Invalid consistency candidate/u);
  const page = await reviewConsistencyBatch(contextBatch, modelConfig, reply({ status: 'value_unresolved' }));
  assert.equal(page.decisions[0].status, 'value_unresolved');
});

const modelFailures = [
  { name: 'truncated', reason: 'length', content: privateText, detail: 'finish_reason=length, contentLength=28, hasReasoning=true' },
  { name: 'reasoning only', reason: 'stop', content: null, detail: 'finish_reason=stop, contentLength=0, hasReasoning=true' },
  { name: 'blank content', reason: 'stop', content: '', detail: 'finish_reason=stop, contentLength=0, hasReasoning=true' },
  { name: 'unrecognized reason', reason: privateText, content: null, detail: 'finish_reason=other, contentLength=0, hasReasoning=true' },
];

for (const { name, reason, content, detail } of modelFailures) {
  test(`reports bounded model response metadata for ${name}`, async () => {
    const request = async () => Response.json({
      choices: [{ finish_reason: reason, message: { content, reasoning_content: privateText } }],
    });
    await assert.rejects(reviewConsistencyBatch(batch, modelConfig, request), (error: Error) => {
      assert.ok(error.message.includes(detail), error.message);
      assert.ok(!error.message.includes(privateText));
      return true;
    });
  });
}
