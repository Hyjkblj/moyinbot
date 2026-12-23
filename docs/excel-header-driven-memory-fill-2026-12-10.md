# Excel 表头驱动的记忆填写设计（2026-12-10）

## 背景

现在 Excel 记忆填写依赖教师在节点上手工登记 `memoryFill.cells`。文件节点没有登记时，`workbook_fill_fields` 返回空列表，`fields_for_template` 也随之返回空，副本任务直接降级为 `empty`。

线上学生节点 `37ee5228-d34f-40f3-a4ba-5a88cd2b1d95`（`file-1796792060475-sk1z`）正是这种情况：模板校验缺陷修复后任务不再失败，但因为没有登记而停在 `empty`。

目标：教师上传 Excel 后无需任何配置，系统自动拆分表头、与全局变量集合做语义匹配、回填副本，学生同时拿到原模板与记忆填写副本。

## 范围

- 只影响文件节点（`kind == "file"`）的 Excel 记忆填写。
- 不改变身份、权限、来源核验、私有副本暂存与最终写入链路。
- 前端零改动。

## 字段来源优先级

在 `_potential_fields` 中：

1. 节点有 `memoryFill.cells`：走现有手工登记逻辑，行为完全不变。
2. 没有登记：先尝试 LLM 识别，再降级到规则识别。

两者都取不到字段时返回空，副本任务保持 `empty`，不抛异常、不报错。

## 新增组件

### 1. TypeScript 动作 `identify_workbook_fields`

位置：`backend/runtime/memory-agent/content-template-runner.mts`。

输入：

```json
{"action":"identify_workbook_fields","model":{"timeoutSeconds":30,"baseUrl":"...","apiKey":"...","model":"..."},
 "sheets":[{"name":"Sheet1","cells":[{"ref":"A1","value":"姓名","kind":"s"}]}]}
```

输出：

```json
{"ok":true,"headers":[{"sheetName":"Sheet1","row":1,
  "columns":[{"headerCell":"A1","label":"姓名","targetCell":"A2","dataType":"text"}]}]}
```

约束：单元格坐标统一为大写 A1 记法；`label` 不得超过 60 字；单表最多返回 20 列。

### 2. Python 侧解析与复核

位置：`backend/app/services/excel_memory_layout.py`。

`_llm_workbook_fields(data, node)`：

- 用 `_layout(data)` 得到单元格网格，序列化为上述 `sheets` 结构，单元格数沿用 `_MAX_CELLS` 上限。
- 用 `model_config()` 取模型配置；取不到就直接抛 `ValueError` 交由上层降级，不额外记错误。
- 调用 `run_engine({"action": "identify_workbook_fields", ...})`。
- 复核每列：`headerCell` 必须存在且文本等于 `label`（按 `label_key` 比较）；`targetCell` 必须存在、为空、且与 `headerCell` 同列或相邻列；`dataType` 必须是四种之一；同表内 `targetCell` 不重复。
- 任一列复核失败，整次 LLM 结果作废，交由上层降级。

`_rule_workbook_fields(layout)`：

- 逐表扫描：同一行内至少 2 个文本单元格的，视为表头候选行。
- 每个表头列向下找到第一个空单元格作为写入格；遇到非空单元格则放弃该列（不覆盖已有数据）。
- `dataType` 依次判断：日期样式 → `date`，数值样式 → `number`，否则 `text`。
- 单表最多 20 列；全部表合计最多 20 列。

### 3. 降级规则

模型未配置、调用超时、返回非 JSON、返回结构非法、复核失败：一律记一条 warning 日志，改用 `_rule_workbook_fields`。

## 语义匹配

完全复用现有 `run_engine({"action": "resolve_workbook", ...})` 与宿主侧的 `_select` 复核。

`fields` 中的 `fieldId`、`fieldLabel`、`predicate`、`dataType` 来自识别结果，`predicate` 直接取表头原文。

## 未匹配处理

`_select` 跳过的字段留空，不报错、不伪造值。副本仍会生成，学生能看到只有部分字段被填。

## 安全边界

- 写入仍走 `apply_xlsx_cell_values`，目标格必须为空，已有内容一律不覆盖。
- `_verify_values` 在写入后复核每个单元格的类型和值。
- 模型输出只决定“写哪里、写什么标签”，不决定读哪个来源；来源过滤仍由 `read_global_variable_collection(purpose="workbook_prefill")` 控制。
- 记录到 JSON owner 的任务指纹包含模板指纹，模板变化会重新排队。

## 验收

1. 教师上传只有表头的 `1.xlsx`，学生节点未登记 `memoryFill`。
2. 学生侧副本任务从 `queued` 走到 `ready`，能同时下载原模板与副本。
3. 副本中与全局变量语义一致的字段已填，其余为空。
4. 模型不可用时降级到规则识别，仍能产出副本。

## 已知取舍

- 每次生成多一次模型调用（2–5 秒）。
- 合并单元格、双列表单等复杂版式，规则法可能识别不全；依赖 LLM 路径覆盖。
- 表头行下方无空行时放弃该列，宁可少填也不覆盖示例数据。