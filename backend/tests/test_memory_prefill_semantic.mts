import assert from 'node:assert/strict';
import test from 'node:test';
import { matchFormFields } from '../runtime/memory-agent/audit-job-runner.mts';

const config = {
  baseUrl: 'https://model.invalid',
  apiKey: 'test-key',
  model: 'test-model',
  timeoutMs: 1_000,
};

function modelResponse(content: unknown, inspect?: (body: Record<string, unknown>) => void) {
  return async (_url: string | URL | Request, init?: RequestInit) => {
    inspect?.(JSON.parse(String(init?.body)) as Record<string, unknown>);
    return new Response(JSON.stringify({
      choices: [{ finish_reason: 'stop', message: { content: JSON.stringify(content) } }],
    }), { status: 200, headers: { 'content-type': 'application/json' } });
  };
}

test('extracts the major component from a combined major-and-class value', async () => {
  let sentValue = false;
  const result = await matchFormFields({
    flowTitle: '第二学年信息',
    nodeTitle: '专业信息确认',
    fields: [{ ref: 'f1', label: '专业名称' }],
    memories: [
      { ref: 'm1', label: '专业班级', value: '24软件工程3班', flowTitle: '第一学年信息', nodeTitle: '学生信息收集' },
    ],
  }, config, modelResponse({
    matches: { f1: { sources: [{ ref: 'm1', value: '软件工程' }] } },
  }, (body) => {
    const messages = body.messages as { content: string }[];
    sentValue = messages[1].content.includes('24软件工程3班');
  }));

  assert.equal(sentValue, true);
  assert.deepEqual(result.matches.f1, {
    sources: [{ ref: 'm1', value: '软件工程' }],
  });
});

test('extracts only the major from a historical class name', async () => {
  const input = {
    flowTitle: '学生登记', nodeTitle: '学籍信息',
    fields: [{ ref: 'f1', label: '专业名' }],
    memories: [{ ref: 'm1', label: '班级名', value: '24软件工程3班', flowTitle: '新生登记', nodeTitle: '基本信息' }],
  };
  for (const value of ['软件工程', '24软件工程3班', '网络工程']) {
    const matches = { f1: { sources: [{ ref: 'm1', value }] } };
    const result = await matchFormFields(input, config, modelResponse({ matches }));
    assert.deepEqual(result.matches, value === '软件工程' ? matches : {});
  }
});

test('rejects a whole compound major-and-class value for a major-only field', async () => {
  const result = await matchFormFields({
    flowTitle: '学生信息收集确认',
    nodeTitle: '学籍信息',
    fields: [{ ref: 'f1', label: '专业名称' }],
    memories: [
      { ref: 'm1', label: '专业班级', value: '24软件工程3班', flowTitle: '学生信息收集', nodeTitle: '基本信息' },
    ],
  }, config, modelResponse({
    matches: { f1: { sources: [{ ref: 'm1', value: '24软件工程3班' }] } },
  }));

  assert.deepEqual(result.matches, {});
});

test('uses a pinned source field directly when both labels have the same meaning', async () => {
  const result = await matchFormFields({
    flowTitle: '导师信息确认',
    nodeTitle: '导师信息',
    fields: [{ ref: 'f1', label: '导师姓名', sourceRef: 'm1' }],
    memories: [
      { ref: 'm1', label: '导师姓名', value: '李老师', flowTitle: '导师信息收集', nodeTitle: '基本信息' },
    ],
  }, { ...config, apiKey: '', model: '' }, async () => {
    throw new Error('An exact pinned field does not need a model call');
  });

  assert.deepEqual(result.matches.f1, {
    sources: [{ ref: 'm1', value: '李老师' }],
  });
});

test('keeps semantic extraction within the sourceForm-pinned memory', async () => {
  const result = await matchFormFields({
    flowTitle: '专业信息确认',
    nodeTitle: '专业信息',
    fields: [{ ref: 'f1', label: '专业名称', sourceRef: 'm1' }],
    memories: [
      { ref: 'm1', label: '专业班级', value: '24软件工程3班', flowTitle: '学生信息收集', nodeTitle: '学籍信息' },
      { ref: 'm2', label: '专业名称', value: '教育管理', flowTitle: '专业信息确认', nodeTitle: '补充信息' },
    ],
  }, config, modelResponse({
    matches: { f1: { sources: [{ ref: 'm2', value: '教育管理' }] } },
  }));

  assert.deepEqual(result.matches, {});
});

test('leaves ambiguous extracted source text blank', async () => {
  const result = await matchFormFields({
    flowTitle: '学籍确认',
    nodeTitle: '学籍补充',
    fields: [{ ref: 'f1', label: '专业' }],
    memories: [
      { ref: 'm1', label: '专业班级', value: '软件工程班，工程管理二班', flowTitle: '新生登记', nodeTitle: '新生信息' },
    ],
  }, config, modelResponse({
    matches: { f1: { sources: [{ ref: 'm1', value: '工程' }] } },
  }));

  assert.deepEqual(result.matches, {});
});

test('includes every value from a selected historical field group', async () => {
  const result = await matchFormFields({
    flowTitle: '培养信息确认',
    nodeTitle: '专业核对',
    fields: [{ ref: 'f1', label: '专业' }],
    memories: [
      { ref: 'm1', label: '专业班级', value: '软件工程专业，2024级1班', flowTitle: '第一阶段', nodeTitle: '学生信息收集' },
      { ref: 'm2', label: '专业班级', value: '软件工程专业，2024级2班', flowTitle: '第一阶段', nodeTitle: '学生信息收集' },
    ],
  }, config, modelResponse({
    matches: { f1: { sources: [{ ref: 'm1', value: '软件工程专业' }] } },
  }));

  assert.deepEqual(result.matches, {});
});
