# MemoryAgent 语义拆分通用化设计（2026-12-10）

## 背景

当前 Excel 记忆填写暴露出一个通用问题：**目标字段要求的粒度比已存事实更细**。

实例：模板字段「专业名称」需要 `软件工程`，而记忆里只有一条事实：

```
predicate = "field-1796314991673-duhmfml0"
value     = "24软件工程3班"
qualifiers.label = "班级" / "专业班级名"
```

匹配器拿到候选标签 `field-1796…`（内部 ID），既不含「专业」语义，值也是班级全名，因此必然匹配失败。

这不是个案。任何「复合值包含多个子语义」的场景都会遇到：班级名含专业与入学年份、地址含省市、证件号含出生日期等。

## 目标

让 MemoryAgent 在抽取期把复合值拆成带类型的子字段断言，使下游匹配不再依赖硬编码规则或手工配置。

## 范围

- 影响记忆抽取与全局变量集合的构造。
- 不改变身份、权限、来源核验与写入边界。
- 前端零改动。
- 不改变既有事实的存储格式，只新增派生断言。

## 设计

### 1. 三层标签解析（先修可用性）

候选的 `label` 取值顺序改为：

1. `qualifiers.label`（人类可读，如「班级」「专业班级名」）
2. `content.label`
3. `content.predicate`（当前实现，退回内部 ID）

这一层不依赖模型，纯确定性修复，能立即改善现有匹配命中率。

### 2. 抽取期子字段生成（核心）

在抽取作业产出事实后，对满足条件的字符串值生成子字段断言：

**触发条件**

- `category == "fact"`
- `value` 为长度 2–2000 的字符串
- 该值被判定为复合结构（由模型判定，规则不参与）

**模型输出契约**

模型必须在现有 `align_content_variables` 之外新增一次受限调用，只允许返回：

```json
{"parts": [{"predicate": "software_major", "label": "专业名称", "value": "软件工程",
            "span": [2, 6]}]}
```

约束：

- `parts` 最多 8 条
- `value` 必须是原值的**连续唯一子串**（复用 `Mapping.sources[].value` 的校验语义）
- 每条必须给出 `span`，宿主用 `original[start:end] == value` 复核
- 不允许返回原值本身作为子字段

### 2.5 最小单位模型（核心判定）

系统不再对所有值无条件拆分，而是维护一个**最小单位集合**，并以「能否由最小单位拼出」决定是否拆分。

**定义**：命中白名单谓词的子段即为最小单位，不再递归拆分（语义认定，非结构认定）。

`major_name=软件工程` 就是最小单位，不会继续拆成 `软件`、`工程`。

**每次学生提交时的判定流程**

```
提交值 v
  ├─ 命中拆分缓存（按 v 的哈希）→ 直接复用结果
  ├─ 检查 v 能否由已有最小单位严格拼接得到
  │    ├─ 能  → 不拆分，仅记录 v 本身
  │    └─ 不能 → 进入模型拆分
  │          ├─ 子段必须是 v 的连续唯一子串（span 复核）
  │          ├─ 谓词归一化后须命中白名单，否则丢弃该子段
  │          └─ 写入缓存
  └─ 写入派生断言
```

**严格拼接的定义**

各子段必须满足：

1. 顺序与原值中出现顺序一致
2. 首尾相连，无间隙
3. 完全覆盖原值，不遗漏任何字符

任一字符未被覆盖即判定为「不能拼凑」，必须重新拆分。

例：已有最小单位 `软件工程`、`3班`，则

- `软件工程3班` → 可拼凑，不拆分
- `24软件工程3班` → 缺 `24`，不可拼凑，需拆分出 `enrollment_year=2024`

**结果缓存**

同一值重复提交必须得到相同拆分结果，否则记忆会漂移。缓存键为 `sha256(value)`，
值为子段列表，存放于 JSON owner 的 `semanticParts/<hash>` 下，随会话清理。
### 3. 谓词白名单与归一化

模型生成的 `predicate` 不能直接入库。宿主执行：

1. 归一化：小写、去空格、下划线连接
2. 白名单匹配：命中已知教务谓词（见下表）则映射到标准谓词
3. 未命中则**丢弃该子字段**，不写日志、不报错

首版白名单（按教务高频字段预设，可扩展）：

**身份与组织**

| 标准谓词 | 中文标签 | 示例值 |
|---|---|---|
| `major_name` | 专业名称 | 软件工程 |
| `college_name` | 学院名称 | 计算机学院 |
| `class_name` | 班级 | 24软件工程3班 |
| `class_index` | 班级序号 | 3 |
| `enrollment_year` | 入学年份 | 2024 |
| `grade_name` | 年级 | 2024级 |
| `campus_name` | 校区 | 主校区 |

**学籍与注册**

| 标准谓词 | 中文标签 | 示例值 |
|---|---|---|
| `student_no` | 学号 | 202408764315 |
| `student_status` | 学籍状态 | 在读 |
| `enrollment_date` | 入学日期 | 2024-09-01 |
| `graduation_date` | 预计毕业日期 | 2028-06-30 |
| `study_length` | 学制 | 4 |
| `study_form` | 学习形式 | 全日制 |
| `education_level` | 学历层次 | 本科 |

**个人信息**

| 标准谓词 | 中文标签 | 示例值 |
|---|---|---|
| `birth_date` | 出生年月 | 2006-03 |
| `gender` | 性别 | 男 |
| `ethnicity` | 民族 | 汉族 |
| `native_place` | 籍贯 | 广东湛江 |
| `political_status` | 政治面貌 | 共青团员 |
| `phone_number` | 手机号 | 13800000000 |
| `id_card_number` | 身份证号 | 4408… |
| `mailing_address` | 通讯地址 | 广东省湛江市… |
| `dormitory` | 宿舍 | 6栋302 |

**学业与评价**

| 标准谓词 | 中文标签 | 示例值 |
|---|---|---|
| `gpa` | 平均绩点 | 3.52 |
| `total_credits` | 已修学分 | 12.5 |
| `assessment_score` | 体测成绩 | 85 |
| `assessment_count` | 体测次数 | 7 |
| `thesis_category` | 研究类别 | 教育学 |

**归一化与匹配规则**

1. 谓词归一化：小写化、去空白、非字母数字转下划线，截断至 64 字符。
2. 中文标签命中白名单任一「中文标签」列，或谓词命中「标准谓词」列，即视为合法。
3. 同义标签映射：如「所在专业」「专业」→ `major_name`；「入学时间」「入校年份」→ `enrollment_year`。
4. 未命中白名单一律丢弃，不写日志、不报错。
5. 白名单以常量形式维护在 `app/domain/memory_semantic_parts.py`，后续通过发布配置追加，不改代码。

白名单外的新词需求出现时，通过配置追加，不靠模型自由发明。

### 4. 存储形态

子字段作为**独立事实**写入，与原事实共享证据引用：

```json
{
  "category": "fact",
  "subjectMemoryRef": "同原事实",
  "predicate": "major_name",
  "value": "软件工程",
  "qualifiers": {
    "derivedFrom": "原事实 memoryRef",
    "label": "专业名称",
    "span": [2, 6]
  }
  "evidenceRefs": "同原事实"
}
```

要点：

- **共享证据**：子字段不是新来源，删除原事实时一并失效
- **`derivedFrom`**：可追溯拆分来源，回放时可重建
- **不进 KV 冲突判定**：派生值与原值语义不同，不参与「同键异值」冲突

### 5. 匹配期补充

保留 `resolve_workbook` 现有的唯一子串能力作为兜底：当子字段未生成但模型在匹配期识别出可用子串时，仍可匹配。

## 安全边界

- 子字段写入仍走 `commit_memory_patch`，字段白名单由 `protocol.js` 强制
- `value` 必须是原值子串，宿主复核 `span`，防止模型臆造
- 证据引用沿用原事实，不因拆分扩大读取范围
- 白名单外谓词直接丢弃，不进入存储

## 验收场景

1. **班级推导专业**：`24软件工程3班` → 派生 `major_name=软件工程`、`enrollment_year=2024`
2. **无复合结构不拆分**：`教育学` → 不产生任何子字段
3. **臆造拦截**：模型返回不在原值中的 `value` → 丢弃
4. **白名单拦截**：模型返回 `my_custom_field` → 丢弃
5. **来源联动**：原事实失效后，派生事实同时不可召回
6. **端到端**：模板「专业名称」字段在无手工配置下自动填入 `软件工程`

## 迁移

- 既有事实不重算，等待自然重新抽取。
- 如需立即生效，通过现有的 `recheck stale terminal` 机制触发重算（v17 已实现）。

## 已知取舍

- 每次抽取多一次模型调用（2–5 秒）。
- 白名单会漏掉部分合法拆分，首版宁缺勿滥。
- 最小单位语义认定依赖白名单质量；白名单缺失会导致同一值被反复拆分，需靠缓存兜底。
- 子字段与原值并存，全局变量集合条目数会增加，需关注 `MAX_CANDIDATES` 上限。

## 分阶段

| 阶段 | 内容 | 可独立验收 |
|---|---|---|
| P1 | 三层标签解析 | 是 |
| P2 | 子字段生成与白名单 | 是 |
| P3 | 存储与证据联动 | 是 |
| P4 | 端到端验收与迁移 | 是 |
## TS 侧拆分动作设计

### 动作定义

新增动作 `decompose_semantic_value`，挂在 `content-template-runner.mts`，与现有 `identify_workbook_fields` 并列。

**请求**

```json
{
  "action": "decompose_semantic_value",
  "value": "24软件工程3班",
  "context": "表单填写 / 专业班级名",
  "predicates": ["major_name", "enrollment_year", "class_name", "class_index"]
}
```

- `value`：待拆分原值，长度 2–2000
- `context`：字段来源说明，帮助模型判断语义
- `predicates`：本次允许的谓词子集（由宿主按白名单裁剪后传入，最多 64 个）

**响应**

```json
{
  "parts": [
    {"predicate": "enrollment_year", "label": "入学年份", "value": "2024", "span": [0, 2]},
    {"predicate": "major_name", "label": "专业名称", "value": "软件工程", "span": [2, 6]},
    {"predicate": "class_index", "label": "班级序号", "value": "3", "span": [6, 7]}
  ]
}
```

### 模型调用方式

复用现有 `DeepSeekProvider` 直调模式（与 `identify_workbook_fields` 一致），不走 `Agent`/`ToolRegistry`，因为：

- 无需多步工具调用
- 结果结构简单，一次完成
- 可复用 `MOYIN_TEMPLATE_TIMEOUT_MS` 超时控制

### 提示词要点

```
You split a Chinese student record value into minimal semantic parts.
Only use predicates from the provided list. Never invent predicates.
Every part value MUST be a contiguous, unique substring of the original value.
Return JSON only: {"parts":[{"predicate":"...","label":"...","value":"...","span":[start,end]}]}
Parts must be ordered by position and must not overlap.
Never return the original value as a single part.
If the value cannot be split into at least two meaningful parts, return {"parts":[]}.
```

### 宿主侧复核（TS 内完成）

模型返回后立即在 runner 内校验，任一失败即整体丢弃：

1. `parts` 数组长度 ≤ 8
2. `predicate` 匹配 `^[a-z][a-z0-9_]{0,63}$` 且在请求的 `predicates` 内
3. `value` 非空、长度 ≤ 512、不含首尾空白
4. `value === original.slice(span[0], span[1])`（span 复核）
5. `original.indexOf(value) === original.lastIndexOf(value)`（唯一性）
6. 按 span 排序后首尾相连、无重叠、完全覆盖原值
7. 不存在与 `original` 完全相同的 part

不满足一律返回 `{"parts":[]}`，由宿主按“不可拆分”处理，不报错。

### 与现有动作的关系

| 动作 | 用途 | 调用时机 |
|---|---|---|
| `identify_workbook_fields` | 识别 Excel 表头 | 生成副本前 |
| `resolve_workbook` | 表头 ↔ 记忆语义匹配 | 生成副本时 |
| `decompose_semantic_value` | 复合值拆分为最小单位 | 学生提交抽取时 |

三者互不依赖，可独立失败降级。

### 失败降级

- 模型未配置 → 不调用，视为不可拆分
- 超时 / 非 JSON / 结构非法 → 视为不可拆分
- 复核失败 → 视为不可拆分

所有降级均不阻断抽取主流程，原值照常入库。