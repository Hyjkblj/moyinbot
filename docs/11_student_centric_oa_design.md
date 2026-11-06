# 面向学生最小任务单元的 OA 设计

## 1. 核心转变

系统最终不应该围绕“生成一套完整 OA”设计，而应该回答一个更小、更明确的问题：

> 对于学生 S，在当前时间和组织归属下，他到底需要完成什么？

因此，组织层级、政策、流程模板和继承关系都属于上游输入，最终输出是学生任务集合：

```text
政策文档
  ↓
业务要求
  ↓
组织规则继承
  ↓
学生有效任务计划
  ↓
现有 Moyin 流程节点和学生实例
```

LLM 负责理解文档中的业务要求；后端负责把要求编译成学生任务。LLM 不直接为每个学生生成流程。

## 2. 最小领域对象

### 2.1 Student

代表一个真实学生，以及他当前的组织归属：

```json
{
  "studentId": "stu-001",
  "studentNo": "20240001",
  "name": "张三",
  "memberships": [
    {"level": "school", "orgUnitId": "school-a"},
    {"level": "college", "orgUnitId": "college-cs"},
    {"level": "grade", "orgUnitId": "grade-2024"},
    {"level": "class", "orgUnitId": "class-cs-05"}
  ]
}
```

### 2.2 Requirement

代表政策要求，不包含具体学生数据：

```json
{
  "id": "submit-id-photo",
  "title": "提交证件照",
  "kind": "upload",
  "required": true,
  "allowedTypes": ["jpg", "png"],
  "deadline": "2026-12-20T23:59:59+08:00",
  "evidenceRefs": ["doc-1-b8"]
}
```

### 2.3 AssignmentRule

代表要求如何作用于组织和学生：

```json
{
  "requirementId": "submit-id-photo",
  "scope": {"level": "college", "orgUnitId": "college-cs"},
  "mode": "inherit",
  "overrides": {"deadline": "2026-12-18T23:59:59+08:00"}
}
```

### 2.4 StudentTask

这是系统真正的最小执行对象，明确学生要做什么：

```json
{
  "taskId": "task-stu-001-submit-id-photo",
  "studentId": "stu-001",
  "requirementId": "submit-id-photo",
  "title": "提交证件照",
  "instruction": "上传近期免冠证件照",
  "kind": "upload",
  "required": true,
  "deadline": "2026-12-18T23:59:59+08:00",
  "review": {
    "required": true,
    "reviewerScope": "college",
    "reviewerOrgUnitId": "college-cs"
  },
  "source": {
    "policyVersion": "policy-v3",
    "resolvedFrom": ["school-a", "college-cs", "grade-2024", "class-cs-05"]
  },
  "status": "todo"
}
```

学生端只需要消费 `StudentTask`，不需要理解学校、学院、年级之间的继承逻辑。

## 3. 面向对象的职责划分

建议把系统拆成以下对象，而不是让一个巨大 JSON 同时承担所有职责：

```text
Document              文档和证据
PolicyBlueprint       LLM 提取的政策要求
Requirement           单项业务要求
OrganizationUnit      学校/学院/年级/班级
Student               学生和组织归属
AssignmentRule        组织范围与覆盖规则
RequirementResolver   计算某学生的有效要求
StudentTaskCompiler   把有效要求编译为学生任务
TaskPlan              某次下发的学生任务计划
WorkflowAdapter       将任务映射到 Moyin 流程节点
Deployment            计划发布和版本快照
```

关键方法可以抽象为：

```python
effective_requirements = resolver.resolve(student, blueprint, rules)
student_tasks = compiler.compile(student, effective_requirements)
workflow = adapter.to_moyin_flow(student_tasks)
```

其中 `resolve` 和 `compile` 必须是确定性代码，不调用 LLM。

## 4. 学生任务的生成过程

### 第一步：LLM 提取 Requirement

模型从文档提取最小要求，例如：

- 学生填写联系方式。
- 学生上传身份证明。
- 学院审核证明材料。
- 学生确认承诺书。

每一项都必须带证据、置信度、参数和待确认问题。

### 第二步：组织规则解析

系统读取学生的当前组织归属，并收集所有适用规则：

```text
学校规则
  + 学院规则
  + 年级规则
  + 班级规则
```

只对同一 `requirementId` 合并规则，不把整个 OA JSON 复制多份。

### 第三步：生成学生有效要求

采用最近作用域优先：

```text
class > grade > college > school
```

但必须遵守字段策略：

- 固定字段不可覆盖。
- 可继承字段允许最近层级覆盖。
- 层级专属字段只对该层级学生生成。
- 冲突字段进入人工处理，不自动选择。

### 第四步：编译 StudentTask

每一个学生任务都应能用一句话回答：

```text
谁：张三
做什么：上传证件照
提交什么：JPG 或 PNG 文件
什么时候完成：2026-12-18 23:59
谁处理：计算机学院审核人
完成标准：文件格式正确且审核通过
```

## 5. 与现有 Moyin 流程的关系

不建议立即替换现有 `flows`、`flow_versions` 和学生实例。增加一个适配层即可：

```text
StudentTask
  ├── form        → form 节点
  ├── upload      → file 节点
  ├── confirm     → confirmation 节点
  ├── notice      → announcement 节点
  └── review      → fileReviewSteps(kind=manual)
```

有两种实现模式：

### 模式 A：共享流程模板，运行时按学生解析任务

适合长期方案。所有学生共享同一个流程版本，系统在创建学生实例时根据 `TaskPlan` 生成个人有效节点参数。

### 模式 B：编译后生成部署级流程

适合第一阶段。系统根据学生任务集合按组织范围生成一个流程草稿，再使用现有发布事务。学生仍通过原有名单授权进入流程。

建议先采用模式 B，因为它对当前数据库和前端改动较小；内部数据模型先按模式 A 设计，避免以后被部署级复制锁死。

## 6. 推荐的 JSON 合同

### 6.1 LLM 只输出要求

```json
{
  "schemaVersion": "student-requirements-1.0",
  "policyTitle": "综合测评材料收集",
  "requirements": [
    {
      "id": "submit-material",
      "title": "提交综合测评材料",
      "kind": "upload",
      "instruction": "上传 PDF 材料",
      "required": true,
      "parameters": {"extensions": ["pdf"], "maxSizeMb": 10},
      "defaultScope": "school",
      "evidenceRefs": ["doc-1-b12"],
      "questions": []
    }
  ]
}
```

### 6.2 后端输出学生任务

```json
{
  "schemaVersion": "student-task-plan-1.0",
  "studentId": "stu-001",
  "tasks": [
    {
      "id": "submit-material",
      "title": "提交综合测评材料",
      "kind": "upload",
      "required": true,
      "deadline": "2026-12-18T23:59:59+08:00",
      "reviewRequired": true,
      "reviewer": {"scope": "college", "orgUnitId": "college-cs"},
      "status": "todo"
    }
  ],
  "conflicts": [],
  "unresolvedQuestions": []
}
```

## 7. 发布和审核

审核也应分成两个对象：

1. **要求审核**：确认文档是否正确提取为 Requirement。
2. **任务计划审核**：确认某一批学生最终看到的任务是否正确。

发布前展示学生任务预览，而不是只展示 DAG：

```text
学生：张三（计算机学院 / 2024 级 / 5 班）

待完成：
□ 填写联系方式，截止 12 月 15 日
□ 上传证件照，截止 12 月 18 日
□ 确认承诺书，截止 12 月 18 日

学院审核：证件照、承诺书
未解决问题：无
```

审核哈希应包含：模板版本、学生组织归属快照、合并后的有效参数、任务列表和审核意见。组织归属变化后，已发布任务不回溯修改；下一次发布生成新计划。

## 8. 最小可行实现

第一阶段不要立即实现完整组织树和批量部署，可先完成：

1. 把当前 LLM `candidate` 改为 `requirements`，每个要求是一个最小任务。
2. 用当前 `className` 作为临时组织范围，先支持学校默认规则和班级覆盖。
3. 增加 `StudentTaskPlan` 确定性编译器。
4. 前端审核页增加“按学生查看任务”视图。
5. 将任务计划适配到现有 `form/file/confirmation/announcement` 节点。
6. 仍由现有流程发布和学生运行时执行。

第二阶段再把 `className` 替换为正式学校、学院、年级、班级组织树。

## 9. 方案判断

采用学生最小任务单元后，分级下发不再是“生成四套 OA”，而是：

```text
同一要求
  → 根据学生组织归属解析有效参数
  → 为每个学生编译任务
  → 由现有流程运行时承载任务
```

这能解决三类问题：模型输出变小、组织继承可解释、审核结果可以直接回答“每个学生要做什么”。
