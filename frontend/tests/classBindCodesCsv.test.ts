import assert from 'node:assert/strict';
import test from 'node:test';

import { buildClassBindCodesCsv } from '../src/utils/classBindCodesCsv.ts';

const item = { studentNo: '202408764301', name: '何维安', code: 'ABCD2345EFGH6789', command: '/moyin bind ABCD2345EFGH6789' };

test('CSV supports Chinese Excel imports and preserves quoted names and line breaks', () => {
  const csv = buildClassBindCodesCsv('软件,"1班"', [{ ...item, name: '何\n"维安"' }]);
  assert.ok(csv.startsWith('\uFEFF"班级","学号","姓名","绑定码","私聊命令","有效期"\r\n'));
  assert.ok(csv.includes('"软件,""1班""","202408764301","何\n""维安"""'));
  assert.ok(csv.includes('"ABCD2345EFGH6789","/moyin bind ABCD2345EFGH6789"'));
});

test('untrusted roster values cannot be opened as spreadsheet formulas', () => {
  for (const value of ['=1+1', '+SUM(A1)', '-1+1', '@SUM(A1)', '  =1+1', '\t=1+1', '\r=1+1', '\n=1+1']) {
    const csv = buildClassBindCodesCsv(value, [{ ...item, name: value, studentNo: value }]);
    assert.ok(csv.includes(`"'${value}","'${value}","'${value}"`), JSON.stringify(value));
  }
});
