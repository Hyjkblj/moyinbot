import assert from 'node:assert/strict';
import test from 'node:test';
import { validateComparisonPage } from '../runtime/memory-agent/consistency-protocol.mts';

const pair = { pairRef: 'p1', targetRef: 'g1', observationRef: 'o1', candidateRef: 'm1' };
const input = { protocolVersion: 3, phase: 'compare', snapshotRef: 's1', batchRef: 'b1', pairs: [pair] };
function response() {
  return { protocolVersion: 3, phase: 'compare', snapshotRef: 's1', batchRef: 'b1',
    alignments: [], decisions: [{ ...pair, status: 'match' }], coveredPairs: ['p1'], remainingPairs: [] };
}

test('recognizes an explicit comparison with the issued candidate', () => {
  assert.deepEqual(validateComparisonPage(input, response()), response());
});

test('rejects a forged reference even when the decision count is correct', () => {
  const output = response();
  output.decisions[0].candidateRef = 'm2';
  assert.throws(() => validateComparisonPage(input, output));
});
test('requires explicit coverage of all issued pair obligations', () => {
  const output = response();
  output.decisions = [];
  output.coveredPairs = [];
  assert.throws(() => validateComparisonPage(input, output));
  output.remainingPairs = ['p1'];
  assert.deepEqual(validateComparisonPage(input, output).remainingPairs, ['p1']);
});
test('ignores a harmless extra key the model adds to the page', () => {
  const output = { ...response(), result: [] };
  assert.deepEqual(validateComparisonPage(input, output), output);
});

test('ignores a harmless extra key on a decision row', () => {
  const output = response();
  output.decisions[0] = { ...output.decisions[0], explanation: 'model commentary' };
  assert.deepEqual(validateComparisonPage(input, output), output);
});

test('still rejects a response that omits a required key', () => {
  const output = response();
  delete output.coveredPairs;
  assert.throws(() => validateComparisonPage(input, output));
});
