type ExportItem = { studentNo: string; name: string; code: string; command: string };

function csvCell(value: string): string {
  // CSV quoting alone does not prevent formulas when opened in Excel.
  const safe = /^[\t\r\n]|^\s*[=+\-@]/.test(value) ? "'" + value : value;
  return '"' + safe.replace(/"/g, '""') + '"';
}

export function buildClassBindCodesCsv(className: string, items: readonly ExportItem[]): string {
  const rows = [
    ['班级', '学号', '姓名', '绑定码', '私聊命令', '有效期'],
    ...items.map(item => [className, item.studentNo, item.name, item.code, item.command, '未使用前长期有效，使用一次后失效']),
  ];
  return '\uFEFF' + rows.map(row => row.map(csvCell).join(',')).join('\r\n');
}
