# Skill: memory-fill

> 为表单字段或表格单元选择匹配的记忆值，生成填写预览。
> 父级：`skills.md`
> 版本：1 · 日期：2026-12-10

## 1. 输入

- 填写目标：表单字段列表，或工作簿单元格网格
- 可用记忆引用（host 已授权）

## 2. 流程

1. 调用 `get_fill_target` 读取字段
2. 工作簿场景先调用 `inspect_workbook` 获取单元格引用
3. 对每个空字段或空单元格，用 host 给出的记忆引用解析
4. 提交一次 `preview_fill_patch` 覆盖所有可用匹配项

## 3. 判定规则

### D-01 字段有 mappedMemoryRefs → 只用该列表

条件：字段带 `mappedMemoryRefs`。

动作：只从该列表选择，不再自行检索。host 已验证该映射。

### D-02 mappedMemoryRefs 为空数组 → 无可用匹配

动作：跳过该字段，`skip`，原因码 `no_mapped_memory`

### D-03 值为空 → 可填

条件：字段或单元格当前为空。

动作：可用匹配则填入

### D-04 已有值 → 不覆盖

条件：字段或单元格已有内容。

动作：`skip`，原因码 `existing_value`

### D-05 匹配状态为 missing / ambiguous / conflicted → 不填

动作：`skip`，原因码对应状态名

> 不猜测、不择优、不选最新。

### D-06 不得虚构

不得发明值、来源、坐标或引用。只能使用 host 返回的引用。

## 4. 输出契约

提交一次 `preview_fill_patch`：

```json
{"items":[{"fieldRef":"...","memoryRef":"...","value":"..."}]}
```

- 所有可用且明确匹配的空项一次提交
- 无任何可填项时提交空 `items`
- 提交后结束，不再继续调用工具

## 5. 常见错误

| 错误 | 正确做法 |
|---|---|
| 覆盖已有值 | D-04 跳过 |
| 在 missing/ambiguous 时猜一个值 | D-05 跳过 |
| 分批提交多次 | 一次提交全部 |
| 生成学生可见消息 | 不生成 |