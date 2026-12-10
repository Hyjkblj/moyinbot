# Excel 一致性审核与答题卡条件出题设计（2026-12-10）

## 一、需求 1：系统默认的一致性审核

### 1.1 场景

老师下发 Excel 模板 → 学生按个人信息填写并提交 → 系统**自动**用该学生的全局变量集合校验 → 冲突则打回二次确认。

**无需老师配置规则**。一致性审核是系统默认行为，后台异步执行。

### 1.2 与现状的关键差异

#### 现状

```python
def private_submission(node):
    return node.get("kind") in {"form", "file"} and node.get("consistencyReview") is not None
```

必须老师显式配置 consistencyReview（ruleText + cells）才生效，未配置的节点完全不做审核。

#### 目标

| 项 | 现状 | 目标 |
|---|---|---|
| 触发 | 老师显式配置 | 系统默认 |
| 规则 | 老师写 ruleText | 系统内置通用规则 |
| 校验范围 | 老师登记的 cells（上限 20） | 自动从表头推导 |
| 节点类型 | form, file | form, file, answer_sheet |
| 执行 | 后台异步 | 保持不变 |

#### 保留项

**视觉审核节点（confirmation）不受影响。**

confirmation 节点走 scan_set 上传 + 视觉核验（inspect_scan_material），
一致性审核不接管它，两者互斥关系保持不变。

### 1.3 内置通用规则

系统默认 ruleText：

```
比对本次提交的每个字段值与学生的已有记录，判断是否为同一事实且值一致。
仅在同主体、同属性、同时间段内值明确不兼容时判定冲突。
信息缺失或无法确定时标记为未决，不判定冲突。
```

### 1.4 校验范围自动推导

Excel 文件节点不再要求老师登记 cells：

```
identify_workbook_fields（已有能力）识别表头
  → 每个表头列 = 一个校验单元
  → {sheet, cell(数据行), label(表头名)}
```

上限从 20 提高到 **50**（体积已验证：约 40 KB < 65,536 字节）。

表单节点仍用已发布的字段定义（kind=form 的现有逻辑不变）。

答题卡节点用题干 + 答案作为校验单元。

### 1.5 候选集合扩展

MAX_CANDIDATES 从 48 提高到 **96**。

#### 超限时的处理（关键修复）

当前缺陷：`len(eligible) == MAX_CANDIDATES` 时只设 `complete = False` 后 `break`，
但判定照常进行。学生以为已校验，实际只校验了前 48 条，
且截断顺序是 UUID 字母序，随机丢弃。

修改：`complete = False` 时，判定结果降级：

- 所有 `consistent` 改为 `unresolved`
- 节点不因 `unresolved` 被打回（避免误伤）
- 在 `issues` 中记录 `coverage_partial`，供老师侧展示

代价：记忆量大的学生会频繁落入 `unresolved`。这是有意的——宁可标记未完整校验，也不假装通过。

### 1.6 改动清单

| # | 文件 | 改动 |
|---|---|---|
| 1 | `domain/memory_consistency.py` | `private_submission` 去掉 `consistencyReview is not None` 要求，加入 `answer_sheet` |
| 2 | `domain/memory_consistency.py` | `compile_consistency` 支持无配置时使用内置规则 |
| 3 | `domain/memory_consistency.py` | cells 上限 20 → 50 |
| 4 | `repositories/memory_consistency_sources.py` | MAX_CANDIDATES 48 → 96 |
| 5 | `repositories/memory_consistency_sources.py` | `complete=False` 时标记 coverage_partial |
| 6 | `repositories/memory_consistency.py` | 超限降级逻辑 |
| 7 | `repositories/flow_instances.py` | 校验范围自动推导（Excel 表头） |

### 1.7 风险

| 风险 | 说明 |
|---|---|
| 所有提交都触发审核 | 审核队列压力增大；需评估 worker 吞吐 |
| 默认规则过于宽泛 | 可能产生误判；`unresolved` 不阻断可缓解 |
| 表头自动推导失败 | Excel 结构不规范时无校验单元；需降级到跳过 |
| 候选扩展到 96 | 模型上下文变长，判定精度可能下降 |

---

## 二、需求 2：答题卡条件出题

### 2.1 场景

老师用「条件表达式 + 自然语言」混合方式给答题卡题目设置条件，不同学生看到不同题目。

例：如果学生平时分数低于90分，出难度A的题

### 2.2 设计原则：条件必须确定性

同一学生每次进入必须看到同样的题。因此：

- 条件在编辑期规范化为表达式并固化
- 运行期只做纯函数求值，不调模型

### 2.3 可复用能力

| 能力 | 位置 | 用途 |
|---|---|---|
| 表达式解析器 | content-template/expression.ts | 解析 {{变量}} < 90 |
| 全局变量匹配 | resolveTemplateVariables | 把 {{平时分数}} 匹配到具体值 |

### 2.4 数据结构

答题卡题目新增 condition 字段：

```json
{
  "id": "q3",
  "condition": {
    "expression": "{{平时分数}} < 90",
    "variables": [{ "ref": "v1", "expression": "平时分数" }],
    "source": "如果学生平时分数低于90分，出难度A的题",
    "optimizedAt": "2026-12-10T18:00:00Z",
    "confirmed": true
  },
  "content": { "...": "题目内容" }
}
```

- expression：规范化后可执行表达式
- variables：表达式中引用的变量（走全局变量语义匹配）
- source：老师原始输入（保留可追溯）
- confirmed：老师已确认，未确认的不参与渲染

### 2.5 编辑期流程（二次优化）

```
老师输入自然语言 + 表达式
  ↓
模型优化 → 生成规范化 expression
  ↓
老师看到改写结果，可修改或确认
  ↓
保存为 condition（confirmed=true）
```

关键：优化结果必须回显给老师确认，不能直接生效。

### 2.6 运行期求值

学生进入答题卡时：

```
1. 收集所有题目的 condition.variables
2. 一次调用 resolveTemplateVariables 解析全部变量
3. 逐题对 expression 求值（纯函数，复用 expression.ts）
4. 条件为 true 的题目进入渲染列表
```

变量解析失败（missing/ambiguous）时：该题不渲染，记入 unresolved，不阻断答题卡。

### 2.7 求值规则

| 情况 | 处理 |
|---|---|
| expression 为空 | 无条件，总是渲染 |
| 求值为 true | 渲染 |
| 求值为 false | 不渲染 |
| 变量无法解析 | 不渲染，标记 unresolved |
| 表达式语法错误 | 发布期拒绝，不允许保存 |

### 2.8 与现有答题卡的关系

- 无条件题目保持现状不变
- 有条件题目按上述流程
- 答题卡整体提交校验不变

---

## 三、验收场景

### 需求 1

1. Excel 非空配置：登记 3 个单元格 + ruleText → 提交 → 生成审核任务
2. 冲突打回：单元格值与记忆冲突 → 节点 rejected，学生可见冲突详情
3. 一致通过：值一致 → 节点 approved
4. 记忆缺失：记忆中无对应事实 → unresolved，不阻断提交
5. 50 单元格：登记满 50 个可保存；51 个被拒
6. 超限降级：候选超过 96 条 → 标记 coverage_partial，结果降级

### 需求 2

1. 优化确认：老师输入自然语言 → 模型改写 → 老师确认后保存
2. 确定性：同一学生两次进入，看到相同题目
3. 条件分支：分数 < 90 与 >= 90 的学生看到不同题目
4. 变量缺失：学生无分数记忆 → 该题不渲染，其余正常
5. 无条件题：不受影响，始终渲染
6. 语法错误：保存时被拒绝

---

## 四、实施顺序

| 阶段 | 内容 | 依赖 |
|---|---|---|
| P1 | Excel 单元格 20→50，候选 48→96 | 无 |
| P2 | 超限降级为 unresolved | P1 |
| P3 | 答题卡 condition 数据结构 + 求值 | 无 |
| P4 | 编辑期优化 + 确认界面 | P3 |

P1/P2 是后端改动，P3/P4 涉及前端。

## 五、风险与取舍

| 风险 | 说明 |
|---|---|
| 候选增加到 96 | 模型上下文变长，判定精度可能下降；需实测 |
| 超限降级 | 记忆多的学生频繁 unresolved，体验下降 |
| 优化依赖模型 | 改写质量不稳定；通过老师确认兜底 |
| 变量匹配失败 | 学生无对应记忆时该题不显示，可能困惑 |

## 六、待确认

1. MAX_REQUEST_BYTES 的实际定义位置与值（实施时验证）
2. 冲突详情对学生展示的格式（需求 1）
3. 优化界面是弹窗还是内联（需求 2，前端决定）
