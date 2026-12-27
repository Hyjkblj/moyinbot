import assert from 'node:assert/strict';
import test from 'node:test';
import { reviewSubmission } from '../runtime/memory-agent/audit-job-runner.mts';

const config = { baseUrl: 'https://model.invalid', apiKey: 'test-key', model: 'test', timeoutMs: 1000 };
const input = {
  ruleText: '核对 {{专业名称}}', context: '学生信息',
  variables: [{ ref: 'v1', expression: '专业名称' }],
  fields: [{ ref: 'f1', label: '所学专业', value: '软件工程' }],
  memories: [{ ref: 'm1', label: 'major_name', value: '软件工程' }],
};
function responseSequence(
  decisions: unknown[], inspect?: (init: RequestInit | undefined) => void,
): typeof fetch {
  let call = 0;
  return async (_input, init) => {
    inspect?.(init);
    const value = decisions[Math.min(call++, decisions.length - 1)];
    return new Response(JSON.stringify({ choices: [{
      finish_reason: 'stop', message: { content: JSON.stringify({ decisions: value }) },
    }] }), { status: 200 });
  };
}

function response(decisions: unknown) {
  return responseSequence([decisions]);
}

test('retains explicit unresolved decision for an unmatched variable', async () => {
  const decisions = [{ variableRef: 'v1', fieldRef: null, memoryRefs: [], status: 'unresolved' }];
  assert.deepEqual(await reviewSubmission(input, config, response(decisions)), { decisions });
});

test('does not silently accept missing decisions', async () => {
  await assert.rejects(reviewSubmission(input, config, response([])), /must cover the supplied variables/u);
});

test('retains reference validation for comparisons with different labels', async () => {
  const decisions = [{ variableRef: 'v1', fieldRef: 'f1', memoryRefs: ['m1'], status: 'consistent' }];
  assert.deepEqual(await reviewSubmission(input, config, response(decisions)), { decisions });
});

test('retries invalid references once with the exact allowed identifiers', async () => {
  const invalid = [{ variableRef: 'v1', fieldRef: 'f1', memoryRefs: ['invented'], status: 'conflict' }];
  const valid = [{ variableRef: 'v1', fieldRef: 'f1', memoryRefs: ['m1'], status: 'consistent' }];
  const prompts: string[] = [];
  const request = responseSequence([invalid, valid], (init) => {
    const body = JSON.parse(String(init?.body));
    prompts.push(body.messages[0].content);
  });

  assert.deepEqual(await reviewSubmission(input, config, request), { decisions: valid });
  assert.equal(prompts.length, 2);
  assert.match(prompts[0], /"variables":\["v1"\]/u);
  assert.match(prompts[1], /previous response failed strict reference validation/u);
  assert.match(prompts[1], /"variables":\["v1"\]/u);
  assert.match(prompts[1], /"fields":\["f1"\]/u);
  assert.match(prompts[1], /"memories":\["m1"\]/u);
});

test('rejects invented evidence references', async () => {
  await assert.rejects(reviewSubmission(input, config, response([
    { variableRef: 'v1', fieldRef: 'f1', memoryRefs: ['invented'], status: 'conflict' },
  ])), /Invalid comparison references/u);
});

test('rejects duplicate targets even when count matches', async () => {
  const expanded = { ...input, variables: [...input.variables, { ref: 'v2', expression: '班级' }] };
  const decision = { variableRef: 'v1', fieldRef: null, memoryRefs: [], status: 'unresolved' };
  await assert.rejects(reviewSubmission(expanded, config, response([decision, decision])), /Invalid comparison references/u);
});
