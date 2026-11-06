# 分级下发 OA 设计方案

版本：v1.0  
日期：2026-11-06  
适用系统：Moyin（墨印）

## 1. 背景与目标

当前“文档生成流程”已经可以从 DOCX/PDF 提取业务要求、生成流程候选并交给教师审核，但模型直接输出完整 OA 会产生三个问题：

1. 流程节点、字段、规则和通知内容过多，人工审核成本高。
2. 同一套校级要求被重复展开为学院、年级、班级的多套流程，难以维护。
3. 校级规则、院级补充要求和班级差异没有明确的继承和覆盖关系。

目标是改成“定义一次、按层级下发”：

```text
文档
  ↓
AI 提取政策与流程模板
  ↓
人工确认模板和分发策略
  ↓
选择组织范围：学校 / 学院 / 年级 / 班级
  ↓
按继承、覆盖、过滤规则计算下发计划
  ↓
生成可审核的层级版本
  ↓
复用现有 Moyin 流程发布和学生实例运行
```

核心原则：**LLM 只生成“政策理解和候选模板”，不生成每个班级的完整 OA 实例。** 组织树、范围计算、继承合并、冲突检测和实例化全部由后端确定性完成。

## 2. 领域模型

### 2.1 四个对象

| 对象 | 作用 | 是否由 LLM 生成 |
|---|---|---|
| `policy_blueprint` 政策蓝图 | 文档提取后的目标、要求、材料、时间和例外 | 是，必须带证据 |
| `flow_template` 流程模板 | 可执行的节点和连线骨架 | 是，受限候选；人工确认后保存 |
| `distribution_plan` 分发计划 | 模板发给哪些组织层级、采用何种继承策略 | 否，教师选择并确认 |
| `deployment` 下发版本 | 某个组织范围最终使用的流程版本 | 否，系统计算并生成 |

现有 `flows` / `flow_versions` 继续作为实际运行流程。新增对象只负责模板和分发，不新增第二套学生运行时。

### 2.2 组织树

统一使用组织节点表示学校行政层级：

```text
学校
└── 学院
    └── 年级
        └── 班级
            └── 学生
```

建议新增：

```text
org_units(
  id, tenant_id, parent_id, level,
  code, name, path, status,
  created_at, updated_at
)

student_org_memberships(
  student_id, org_unit_id,
  valid_from, valid_to, status, source
)
```

`level` 固定为 `school | college | grade | class`。`path` 保存规范化祖先路径，例如 `/school-a/college-cs/2024/class-05`，用于查询和审计；不能让前端或模型直接拼 SQL。

兼容当前数据时，先把 `flow_roster_entries.class_name` 导入为 `class` 节点；学院和年级未知时保持 `unresolved`，由管理员补录，不根据班级名称猜测学院或年级。

## 3. LLM 输出从完整 OA 改为两阶段

### 3.1 第一阶段：政策蓝图

模型只回答“文档要求什么”：

- 政策标题和适用对象。
- 必须完成的业务动作。
- 材料和字段要求。
- 起止时间和相对时间规则。
- 校级统一规则。
- 允许下级补充或覆盖的部分。
- 例外、缺失信息和待人工确认问题。
- 每一项的证据块和置信度。

示例：

```json
{
  "schemaVersion": "policy-blueprint-1.0",
  "title": "2026 年综合测评材料收集",
  "scopeIntent": {
    "levels": ["school", "college", "grade", "class"],
    "defaultLevel": "school",
    "evidenceRefs": ["doc-1-b12"]
  },
  "requirements": [
    {
      "id": "submit-material",
      "action": "学生提交综合测评材料",
      "kind": "file",
      "required": true,
      "inheritance": "fixed",
      "evidenceRefs": ["doc-1-b18"]
    },
    {
      "id": "college-review",
      "action": "学院核对材料",
      "kind": "manual-review",
      "required": true,
      "inheritance": "fixed",
      "evidenceRefs": ["doc-1-b23"]
    }
  ],
  "questions": [
    "未识别到学院审核人的账号，需要人工选择负责人",
    "文档未明确各层级的截止日期"
  ]
}
```

### 3.2 第二阶段：流程模板候选

根据蓝图生成一个可复用模板，节点只保留业务差异，不展开组织范围：

```json
{
  "template": {
    "title": "综合测评材料收集",
    "nodes": [
      {"id": "submit", "kind": "file", "scope": "student"},
      {"id": "college-review", "kind": "file", "scope": "college", "manualReview": true}
    ],
    "edges": [{"source": "submit", "target": "college-review"}]
  },
  "parameters": {
    "deadline": {"type": "date-time", "required": true},
    "reviewer": {"type": "org-role", "required": true}
  },
  "questions": []
}
```

此处的 `scope` 表示业务责任范围，不代表已经选定某个学院或班级。具体组织节点在分发计划中选择。

## 4. 分发策略

### 4.1 三种继承方式

每个模板节点、字段和参数必须声明继承方式：

| 策略 | 含义 | 示例 |
|---|---|---|
| `fixed` 固定 | 下级不能修改 | 校级统一材料格式、隐私提示 |
| `inheritable` 可继承覆盖 | 下级可以覆盖，但必须留下原因和审计记录 | 学院截止时间、学院审核人 |
| `local` 层级专属 | 只在指定层级存在 | 某学院额外材料、某班级补充说明 |

默认策略应为 `fixed`。模型不能自行把校级规则标为可覆盖；只有人工审核员可以调整策略。

### 4.2 分发计划示例

```json
{
  "templateId": "tpl-2026-assessment",
  "rootScope": {"orgUnitId": "school-a", "level": "school"},
  "targets": [
    {"orgUnitId": "college-cs", "level": "college", "mode": "inherit"},
    {"orgUnitId": "college-math", "level": "college", "mode": "inherit"},
    {"orgUnitId": "class-2024-cs-05", "level": "class", "mode": "override",
     "overrides": {"deadline": "2026-12-20T23:59:59+08:00"}}
  ],
  "audience": "descendants",
  "conflictPolicy": "block",
  "reviewRequired": true
}
```

`audience=descendants` 表示覆盖目标组织节点下的学生；不把每个学生复制成一份流程配置。系统在运行时按学生的有效组织归属判断访问权限，并在发布时记录组织快照。

### 4.3 覆盖合并规则

从上到下执行：

```text
学校模板
  + 学院覆盖
  + 年级覆盖
  + 班级覆盖
  = 该组织节点的有效配置
```

合并规则：

1. `fixed` 字段出现下级修改时直接阻断发布。
2. `inheritable` 字段采用最近祖先覆盖，保存 `before/after/reason/actor`。
3. `local` 字段只加入声明它的组织节点。
4. 节点删除默认为禁止；需要删除时使用显式 `disableAtScope`，并要求人工确认影响学生数。
5. 多个来源同时覆盖同一字段时不自动取最后写入，进入冲突列表，由教师选择。
6. 时间范围必须满足：下级截止时间不能晚于上级硬截止时间；下级开放时间不能早于上级开放时间。
7. 分发范围发生变化时生成新的部署版本，不修改已运行学生实例。

## 5. 下发模式建议

建议 v1 只实现一种清晰模式：**一套模板，多级部署，按组织节点生成版本**。

```text
模板 T
├── 部署 D1：学校 A（校级默认）
├── 部署 D2：计算机学院（继承 T + 学院覆盖）
├── 部署 D3：数学学院（继承 T + 学院覆盖）
└── 部署 D4：2024 级计算机 5 班（继承 D2 + 班级覆盖）
```

每个 deployment 关联一个现有 `flow_id` 或一个不可变 `flow_version_id`。为了兼容当前单流程名单模型，落地时可以先为每个部署生成一个现有流程草稿；长期优化再将多个部署共享一个模板版本，避免完全复制配置。

不建议第一版把“学校、学院、年级、班级”做成流程节点。它们是**受众和责任范围**，不是学生流程步骤。流程节点只表达学生要填写什么、上传什么、谁处理什么。

## 6. 数据结构

建议新增表：

```text
flow_templates
  id, owner_id, title, blueprint_json, candidate_json,
  status, version, reviewed_at, created_at, updated_at

flow_template_policies
  id, template_id, path, inheritance,
  source_evidence_json, locked, updated_by

flow_distribution_plans
  id, template_id, root_org_unit_id,
  audience_mode, conflict_policy, status, version

flow_distribution_targets
  id, plan_id, org_unit_id, mode,
  overrides_json, effective_config_json, validation_json

flow_deployments
  id, plan_id, target_id, flow_id, flow_version_id,
  org_snapshot_json, config_hash, status, published_at

flow_distribution_events
  id, plan_id, target_id, action,
  before_json, after_json, actor_id, created_at
```

如果希望先小步实现，可将 `flow_templates` 和现有 `flow_imports` 合并：在 `flow_imports` 增加 `blueprint_json`、`template_json` 和 `distribution_plan_json`，但不建议把分发目标直接塞入 `candidate_json`，否则以后无法独立修改分发范围。

## 7. 发布状态

模板和部署分开管理状态：

```text
模板：DRAFT → TEMPLATE_REVIEW → TEMPLATE_APPROVED → ARCHIVED

分发计划：DRAFT → SCOPE_REVIEW → MERGING → DEPLOYMENT_REVIEW
        → APPROVED → PUBLISHING → PUBLISHED
        → CONFLICTED / FAILED
```

发布前必须同时满足：

- 模板已人工审核。
- 组织范围中的所有节点存在且状态有效。
- 每个下发目标的继承合并无冲突。
- 所有必填参数已绑定，例如截止时间、审核角色、材料限制。
- 目标学生集合可计算，组织成员没有过期或重复归属。
- 生成的有效配置通过现有 Moyin 流程校验。
- 下发者有目标组织的管理权限。

模板审核和分发审核可以仍由同一个流程 owner 完成，符合当前单人审核设定；但必须保留两个审核快照，避免“模板审核通过”被误认为“已确认下发范围”。

## 8. 现有系统复用与必须补充的能力

### 可以直接复用

- `flow_imports` 的文档解析、LLM 调用、证据块和失败重试。
- 现有受限节点候选、JSON Schema、DAG 校验。
- 现有 `flows.draft_config`、`flow_versions`、发布事务和审核哈希。
- 现有 `flow_roster_entries` 的名单授权和学生实例。
- 现有文件审核、通知、学生预览和审计日志。

### 必须新增

1. 组织树和学生多级归属，不能继续只依赖 `className` 字符串。
2. 模板与分发计划的独立数据模型。
3. 组织范围选择器和下级覆盖编辑器。
4. 继承合并、冲突检测和影响人数预览。
5. 目标组织权限：校级管理员、学院管理员、年级管理员、班级管理员。
6. 部署级审核哈希和发布记录。
7. 组织变更后的处理策略：默认不回溯修改已发布版本，新生效归属只影响后续访问。

## 9. API 草案

```text
POST /api/flow-imports/{id}/blueprint
GET  /api/flow-imports/{id}/blueprint
PUT  /api/flow-templates/{id}
POST /api/flow-templates/{id}/review

GET  /api/org-units/tree
POST /api/org-units
PUT  /api/org-units/{id}
POST /api/org-units/import

POST /api/flow-templates/{id}/distribution-plans
GET  /api/flow-distribution-plans/{id}
PUT  /api/flow-distribution-plans/{id}/targets
POST /api/flow-distribution-plans/{id}/resolve
POST /api/flow-distribution-plans/{id}/review
POST /api/flow-distribution-plans/{id}/publish
```

`resolve` 必须是幂等的纯计算接口：输入模板版本、组织树版本、分发计划版本，输出每个目标的有效配置、冲突、影响人数和配置哈希；只有审核通过后才创建或更新现有 `flows` 草稿。

## 10. 分阶段实施

### Phase 1：先把输出降级为模板

- 保留现有文档解析和 LLM 调用。
- LLM 输出 `policy_blueprint + flow_template`，禁止输出组织实例。
- 前端先展示“模板审核”，人工填写适用层级、责任人和时间参数。
- 暂时只支持选择一个组织范围，先验证模板化流程。

### Phase 2：引入组织树和分发计划

- 建立学校、学院、年级、班级四级组织树。
- 导入学生名单时同时绑定组织节点。
- 新增范围选择器、继承覆盖编辑器和冲突预览。
- 支持学校 → 学院 → 年级 → 班级的多目标下发。

### Phase 3：部署实例化和增量发布

- 为每个目标生成部署版本并复用现有发布事务。
- 支持只重算受影响的学院/年级/班级。
- 组织树或模板变更不修改已发布版本，只创建新部署版本。
- 增加批量通知、下发进度和失败重试。

## 11. 推荐的第一版产品流程

教师上传文档后，界面只展示四步：

1. **政策摘要**：要求、证据、待确认问题。
2. **流程模板**：节点骨架和字段，不显示数十个组织实例。
3. **分发范围**：选择校级、院级、年级、班级；配置继承和覆盖。
4. **预览并发布**：查看每个目标的有效配置、学生人数和冲突，确认后批量下发。

默认行为：先生成校级模板，再由教师选择是否向下级展开。没有明确组织范围时，系统只保存模板，不创建任何 OA 实例。

这样既能保留当前文档分析能力，也能把复杂度从“让模型一次生成完整 OA”转移到可解释、可审核的组织分发配置上。
