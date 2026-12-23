# MemoryAgent 实体图谱抽取 Tool 与 Skill 设计

日期为 2026-12-15。设计稿与首批实施进展如下。

实体、候选、SessionGraph、本人 Read API 与 R/U 读投影的实现字段按 [图谱 v1 实施规格与验收边界](student-memory-graph-implementation-spec-2026-12-15.md) 执行。本文件细化抽取 Tool、taxonomy、身份对齐和证据校验。

## 1. 目标与决定

为学生记忆图谱补足可验证的实体分类、实体身份对齐和实体关系提案。遵循用户确定的图谱基本单位，一个规范实体对应一个节点，实体间有依据的关联对应边。一个 Session 是由本 Session 涉及的实体和关系组成的子图。候选关系可以如实标记待核验，不能伪装成已确认事实。

本设计不新增独立 MemoryAgent、不增加图数据库，也不允许模型直接写节点或关系。复用当前 MemoryAgent 抽取任务、受限 ToolRegistry、`validate_memory_patch`、`commit_memory_patch` 和 JSON owner。

关于 Tool 和 Skill 的职责作如下决定。

1. 增加实体候选查询能力，扩展现有结构校验和提交协议。Tool 提供有边界的查询、发放来源证据引用、校验类型和端点，以及保证变更经过既有事务回执。
2. 扩充已存在的 `memory-extraction` Skill，规定如何从来源提议节点、属性和关系，以及何时保留歧义。首期不另增并行 `entity-graph` Skill。
3. `semantic-decomposition` 继续负责带精确跨度的复合字段拆解。它只能提供候选片段，不能单独确认实体类型、实体身份或关系。
4. 分类词表和关系谓词以宿主版本化注册表为准。Skill 不复制一份可自行演化的词表，避免规则漂移。

这修正了先前“先加新 Tool，再视情况新增 Skill”的初步说法。当前代码已经有抽取与拆分 Skill、现有记忆读取和写入 Tools，因此适合扩展现有流程，避免重复的第二套抽取入口。

## 2. 当前代码基线

以下判断基于当前工作区源码。

| 当前部件 | 现状 | 与实体图谱的缺口 |
|---|---|---|
| `backend/runtime/memory-agent/core/plugins/memory/tools.js` | 现有 `get_session_events`、`search_sessions`、`search_memories`、`get_memory_details`、校验和提交 Tools，按任务 scope 限制引用、预算和授权 | 没有按规范实体身份查重的 `search_entities` |
| `protocol.js` 与 Python `memory_agent_operations.py` | 会校验实体 category、slug 格式、引用、来源、记忆补丁及 MemoryRelation | `entityType` 只校验格式，缺 `entityKind`、taxonomy 版本和受限谓词配对 |
| 关系补丁 | 以 Memory 引用作为端点，经来源和授权校验 | 尚未强制两端均为实体 Memory，来源跨度也未形成通用校验契约 |
| `skills.md` 与 `skills/extraction.md` | 已有全局约束和逐字段抽取规则，每项作业加载一个子 Skill | 尚未定义一 Session 多实体图的抽取、未分类状态和保守关系策略 |
| `skills/decomposition.md`、`semantic-parts.js` | 复合字符串可按宿主白名单拆分为连续子串并检查 Unicode 字符跨度 | 片段谓词主要映射事实字段，不能替代实体分类、身份消歧和关联验证 |
| `structured-form.js`、`approved-form-refresh.js` | 专用路径保留原始字段事实，`class_name` 可产生带跨度的 `grade_name / major_name / class_index` 派生事实 | 部分班级名片段抽取已存在。缺少的是 `class_group / academic_program` 节点、实体关系及 SessionGraph 投影。必须兼容这两个确定性入口 |
| 写入状态 | `_apply` 将新 Memory 和 MemoryRelation 写为 `proposed` | 当前没有实体/关系确认工作流，抽取成功不能解释成已确认节点或边 |
| 关系身份 | 实体 key 当前由 `entityType` 和标识符或名称计算 | key 不含新版 taxonomy 和必需限定。名称 fallback 可能误合并不同实体，不可直接沿用 |

当前 Tool 的 `validate_memory_patch` 与 Python 直连使用相同协议校验的设计应保留。新增能力必须在 JavaScript 入口和 Python 宿主复核中共同实施，不能只依赖模型函数调用的 JSON Schema。

## 3. 权威记录及图谱投影

实体仍存为现有 Memory 模型中的对象型记录。已确认身份的实体使用 Memory 引用作为稳定 `entityRef`。身份未决的对象记录保留为 `candidateRef`，不与其他 Session 的实体自动合并。Memory 中的字段事实引用实体对象，但不另画事实节点。图谱 `MemoryRelation` 仅连接两个实体 Memory 引用。

```text
实体对象型 Memory     -> 一个规范实体节点
subjectMemoryRef fact -> 实体属性/主张及其证据，不创建事实节点
MemoryRelation        -> 两个实体节点间的有据边
RawEvent              -> SessionGraph 的来源、时间和内容证据
SessionGraph          -> 从 Session 事件、Memory 和 MemoryRelation 构建的可重建子图
```

同一实体跨 Session 通过身份规则引用同一个规范节点。SessionGraph 分别记录节点和关系的成员引用及证据水位。来源仍归属实际发生的 Session，不因实体复用而迁移。图谱读投影不成为独立的可写实体库。

现有 `moyin_form_submission` 被结构化表单路径用作事实的技术主体锚点。首期图投影不把它展示或统计成学生语义实体。taxonomy 为其登记 `projectionRole=source_anchor` 只读兼容映射，历史 Memory 引用和审计依据保留，节点投影跳过它，字段事实来源仍指向原提交事件。其他技术锚点需逐项盘点，不按 slug 猜测映射。

实体 Memory 生命周期状态、实体分类状态、身份归并状态和关系状态须分开表达。首期状态映射固定如下。

| 当前存储状态 | 图谱字段 | 首期行为 |
|---|---|---|
| entity Memory `proposed` | `memoryStatus=proposed` | 本人图谱可见，身份充分时仍为规范节点，否则为局部候选。存储状态不自行授予填写资格 |
| entity Memory `active` | `memoryStatus=active` | 仍须检查本人可见授权、taxonomy 与身份状态后，才进入规范实体节点 |
| entity Memory `superseded/deleted` | 对应同名字段 | 不进入当前图谱节点集合，历史活动仍按授权展示 |
| MemoryRelation `proposed` | `relationStatus=candidate` | 以候选边显示并可回溯证据，不宣称已确认事实 |
| taxonomy/身份确定状态 | `classificationStatus/identityStatus` | 与 Memory 生命周期独立，不提升 `proposed` 为 `active` |

当前 `_apply` 对 Memory 和 MemoryRelation 均写 `proposed`，且未发现专用确认入口。因此首期不产生 `confirmed` 关系。若需要学生确认、合并或纠错，再作为独立阶段增加带版本和审计的本人操作。教师预览 token 永远不能读取本人图谱。

## 4. 分类词表与确认规则

### 版本化词表

首期注册表至少包含 `taxonomyVersion`、`entityKind`、`entityType`、展示名、上位类、兼容别名、状态和身份字段定义。关系注册表包含谓词、端点类型约束、是否有向、所需限定和允许的证据形式。

首版词表固定采用以下类型，超出词表的值不得用任意 slug 新写入。

| `entityKind` | 首版 `entityType` | 备注 |
|---|---|---|
| `person` | `student`、`teacher` | 组织内人员 |
| `group` | `class_group`、`cohort` | 班级与届别群体。班名中的“24”默认仍是原文字段 |
| `organization` | `school`、`college`、`department` | 真实组织对象 |
| `academic_object` | `academic_program`、`course`、`course_offering`、`exam`、`assessment` | 开课实例和课程概念分开 |
| `project` | `research_project`、`project_instance` | 项目与具体实例分开 |
| `document` | `file` | 文件对象 |
| `concept` | `discipline` | 学科概念，不替代专业实体 |
| `place` | `campus` | 校区或地点 |
| `tool` | `software_tool` | 软件工具 |
| `event` | `decision`、`project_milestone`、`task_completion` | 值得长期保留的经历，不含普通系统操作 |

首版关系谓词及允许的端点类型固定如下。扩展谓词必须递增 taxonomy 版本，并在 Python 与 Core 契约校验中同步。

| `predicate` | 起点 | 终点 |
|---|---|---|
| `belongs_to_program` | `class_group` | `academic_program` |
| `enrolled_in` | `student` | `course` 或 `course_offering` |
| `instance_of` | `course_offering` | `course` |
| `part_of` | `department` | `college` 或 `school`，或 `college` 至 `school` |
| `participates_in` | `student` | `research_project` 或 `project_instance` |

首版关系均有向。关系提案的 `identityQualifiers` 默认为空对象，唯一允许的非空项是 enrolled_in 指向 course 时必需的可信 termId，指向 course_offering 时由开课身份携带学期，关系不再重复限定。其他四种关系首版无身份限定，禁止模型增补自由 key。有效起止时间作为来源支持集的元数据保存，不自动改变关系身份。新增角色、学期外限定或时间分段身份须升级 taxonomy 并提供迁移。对称关系若后续登记，再按稳定端点顺序构造 key。

只读兼容映射固定为 `program / major → academic_program`、`course → course`、`course_offering → course_offering`、`exam / examination → exam`、`assessment → assessment`、`project → research_project`、`project_instance → project_instance`、`student → student`、`teacher → teacher`。`moyin_form_submission` 固定为非图节点 `source_anchor`。其他未知旧类型映射为 `legacy_unclassified`，保留旧值，不参与身份合并、确认关系或类型统计。新写入使用规范类型拼写，禁止 program/major/examination/project 等旧别名，合法规范名 course/exam/student 等仍可写入。非图节点技术锚点 moyin_form_submission 仅允许既有 host 快路径创建，模型不能提议该类型。

注册表的唯一源文件定为 `backend/app/domain/memory_entity_taxonomy.json`，首版为 `entity-taxonomy-v1` 并按 RFC 8785 JSON Canonicalization Scheme 生成完整注册表的 UTF-8 字节，再计算 SHA-256，输出 `sha256:` 加小写十六进制的 `taxonomyHash`。Python validator 从该文件读取权威定义，Node Core 只消费宿主 Tool 返回的词表，不维护第二份类型常量。任务 scope 冻结版本和 hash。校验或提交时版本发生变化则返回 `stale_reference`，不静默重解释旧 patch。

### 分类状态

分类、身份和关系确认是三个独立判断。

| 字段 | 允许状态 | 含义 |
|---|---|---|
| `classificationStatus` | `confirmed / candidate / unclassified` | 实体类型是否有字段语义或来源结构支持 |
| `identityStatus` | `confirmed / candidate / ambiguous / unresolved` | 是否有充分依据把来源对象链接到规范实体 |
| 关系 `status` | `confirmed / candidate / rejected / invalidated` | 两实体间关联是否得到允许证据支持 |

分类与身份状态由宿主根据注册表和 evidence 计算，关系状态按现有 lifecycle 和后续确认回执计算。模型只提交候选和依据。Memory 自身的存储状态和 OA 审核状态另行保留。

- 明确业务字段映射、有效稳定业务 ID 或经过维护的权威别名，可作为确认依据。
- 仅由名称、语义相似或模型推断产生的类型或实体匹配，只能为候选。多个同类型候选无法区分时返回 `ambiguous`。
- 有精确来源跨度但没有足够语义依据时，保留原片段并标 `unclassified` 或关系 `candidate`。不猜测补齐。
- 只有身份键相等且必要限定兼容，或来源内存在明确稳定 ID 映射时才可自动归并。名称相同不是自动归并条件。
- 数值置信分数不作为首期确认门槛。模型自报的 confidence 既不授权写入也不改变宿主状态。

### 身份键及保守决策顺序

名称规范化只做 Unicode NFKC、去首尾空格、折叠连续空白和英文字母大小写归一。保留原始显示名、数字缩写、标点及类型后缀，不扩写年份或删除“班/学期/校区”等限定。

每个 `entityType` 在 taxonomy 中声明 `stableIdentifierKeys`、`requiredIdentityQualifiers` 和 `identityPolicy`。匹配规则固定如下。

1. 稳定标识完全相同、必需限定兼容且没有冲突时，宿主可返回 `link_existing`。
2. 无稳定标识时，仅在 taxonomy 对该类型明确启用 `qualified_name_key`、规范名相同、所有必需限定均完整且相同、完整检索仅有一个候选时，宿主可返回 `link_existing`。taxonomy v1 的 `class_group`、`academic_program` 均不启用此规则。
3. 完整检索没有候选且最小身份信息齐全时，可创建新的 `proposed` 实体记录。分类和身份可据充分来源标为 confirmed，但 Memory 生命周期仍是 proposed，UI 必须标出待核验。
4. 必需身份字段缺失、查询覆盖不完整、存在多个候选或限定冲突时返回 `ambiguous / unresolved`，不确认合并或关系。类型确定且来源跨度有效时，可按 `candidateRef` 在当前 Session 形成独立的 provisional 节点，统计在 `candidateEntityCount`，不能跨 Session 自动归并身份，但允许合法 context 只读引用。类型本身也未确定时只放入待核验活动，不进入图节点集合。相同来源证据与跨度用宿主计算的 `candidateKey` 幂等去重。

规范身份摘要必须区分不同名称和身份限定，采用以下构造。

- 有类型登记的稳定标识时，使用 `taxonomyVersion + entityKind + entityType + identifierScope + normalizedStableIdentifiers + requiredIdentityQualifiers`。只纳入 taxonomy 标记为身份字段的限定。非身份属性不得改变节点 ID。
- 没有稳定标识时，仅当该类型声明 `qualified_name_key` 策略且所有必需限定完整、规范化名称完全相同时，使用 `taxonomyVersion + entityKind + entityType + normalizedName + requiredIdentityQualifiers`。taxonomy v1 对 `class_group` 和 `academic_program` 禁止此策略，因此不能仅凭“24软件工程3班”推断出跨 Session 同一班或同一专业。
- 其他情况没有规范身份键，只产生宿主签发的 Session 局部 `candidateRef`，不得进入全局规范节点计数。其他 Session 可通过合法 context 只读引用源候选，不能据此完成身份归并。

名称规范化沿用前文的 NFKC、空白和英文字母大小写规则。稳定标识规范化必须由 taxonomy 明确字段专属规则，缺少规则视为无效标识。用于匹配索引的身份摘要以 identityKeyV1 作为版本前缀，对字段对象采用 RFC 8785 canonical JSON 的 UTF-8 字节计算 SHA-256。该摘要不是 API 节点 ID。`entityRef/MemoryRef` 是宿主产生的不透明规范实体节点引用，不能从摘要还原，模型不得生成或修改。

当前 class/program 仅有自由文本时，保守默认是局部候选。若未来业务字典要启用 qualified_name_key，必须由 host 提供可信 institutionId、规范身份命名空间、该范围内规范全名唯一的明确声明，以及类型必需限定。命名空间代表同一学校的规范身份域，不取文件或 Session ID。class_group 需完整班名和源字典要求的校区/培养层次/届别限定，academic_program 在本词表中指学校专业概念，具体培养方案须另登记类型。完整查询唯一仍不能替代名称唯一性声明。满足这些条件后通过 taxonomy 升级启用，不能静默放宽首版门槛。

规范身份索引由现有 owner 单写维护，identity digest 映射到一个稳定 entity Memory ref。创建实体、追加支持、更新索引和保存 operation receipt 共用一次事务。旧 taxonomy 身份升级通过带 revision 的 alias/index 迁移保留 entityRef，不能因 key 版本改变重造节点。v1 对同一 Session 中缺乏同一性依据的多个 occurrence 可以保留多个候选，界面明确它们待身份对齐，不声称已经代表不同真实实体。

### taxonomy v1 首批身份策略

本表定义 canonical-link 的最小身份门槛。稳定 ID 必须来自可信业务字段或 host 注入上下文，不可由模型从名称臆造。缺少门槛字段时照右列降级，`search_entities` 的名称召回不能越过此规则。

| `entityType` | 稳定标识及作用域 | 必需限定 | 无稳定标识时的唯一名称匹配 | 缺少/冲突时 |
|---|---|---|---|---|
| `student` | host 注入的 `subjectKey + accountGeneration` | 无 | 禁止 | 未取得本人 host 身份时不创建学生节点 |
| `teacher` | 可信 `teacherId`，含 `institutionId` 作用域 | `institutionId` | 禁止 | Session 局部候选 |
| `class_group` | 可信 `officialClassId`，含 `institutionId` 作用域 | `institutionId` | 禁止 | Session 局部候选。`class_name` 文本本身不提供该 ID |
| `cohort` | 可信 `cohortId`，含 `institutionId` 作用域 | `institutionId` | 禁止 | Session 局部候选。“24”不得单独转成届别 ID |
| `school` | 可信 `schoolId`，含来源系统作用域（若 ID 非全局唯一） | 无 | 禁止 | Session 局部候选 |
| `college`、`department` | 可信对应组织 ID，含上级组织作用域（若 ID 非全局唯一） | 可信 `parentOrganizationId` | 禁止 | Session 局部候选 |
| `academic_program` | 可信 `programId`，含 `institutionId` 作用域 | `institutionId` | 禁止 | Session 局部候选。同名专业不合并 |
| `course` | 可信 `courseId`，含 `institutionId` 作用域 | `institutionId` | 禁止 | Session 局部候选 |
| `course_offering` | 可信 `offeringId`，含 `institutionId` 作用域 | `institutionId`、`termId` | 禁止 | Session 局部候选。不得与 `course` 节点合并 |
| `exam`、`assessment` | 可信来源记录 ID，包含来源系统作用域 | 如该记录依附课程开设，必须含 `courseOfferingRef` | 禁止 | Session 局部候选 |
| `research_project` | 可信 `projectId`。若只在组织范围内唯一，将 `organizationId` 纳入作用域 | ID 来源要求组织限定时，必需 `organizationRef` | 禁止 | Session 局部候选 |
| `project_instance` | 可信 `projectInstanceId` | `projectRef` | 禁止 | Session 局部候选 |
| `file` | host 发放的来源文件 ID + 文件版本 | `sourceSystem` | 禁止 | 每个来源版本形成候选，文件名不得去重 |

其余已登记类型在 taxonomy v1 只允许分类和 Session 局部候选，直到补充稳定身份字段、作用域、字段规范化和迁移规则。表中 ID 缺失时允许保留该 Session 的实体候选节点，因为它能忠实表示本 Session 观察到的对象。但不能把它称为已归一的全局实体节点。分类已确认与身份待定可以同时成立。

`candidateRef` 由宿主生成，绑定 subject generation、来源 Session、稳定来源记录/revision/locator/hash、跨度和 taxonomy。token 只是访问凭据，重新签发 token 不改变 candidateKey。重复处理同一来源命中同一 candidateRef。身份确认时记录 `candidateRef -> entityRef` 的不可变别名映射，原 Memory 和证据不迁移。不同 Session 候选只有在稳定身份规则或学生确认后才映射到同一个规范节点。

## 5. Tool 契约

### `get_entity_taxonomy`

新增只读 Tool，参数为空，返回唯一注册表中的 `taxonomyVersion`、`taxonomyHash`、实体类型、类型身份策略和关系谓词端点约束。分类全集由 host 预先过滤为本作业允许读取的类别。taxonomyHash 始终对应完整注册表，过滤视图只返回当前允许类型和相关谓词。host 对全表版本/hash 负责，Core 不将过滤视图重新计算为全表 hash。Tool result 不含学生数据。返回版本和 hash 必须与本次 scope 相符，否则停止该作业并要求 host 刷新。

### `search_entities`

新增只读、按当前学生与 MemoryAgent 任务用途裁剪的实体查找 Tool。它返回可用于身份核验的规范实体，以及当前 Session 的已有局部候选，不做归并、不新建节点，也不暴露调用任务无权读取的来源。

输入字段固定为 `entityType`、`mention`、可选 `identifiers`、可选 `identityQualifiers`、可选 `limit` 和不透明 `cursor`。`taxonomyVersion` 由 host scope 固定，不由模型指定。`mention` 长度最多 512 Unicode 字符，身份 map 最多 16 项，每项 key/value 长度最多 128/512。页面大小默认 20、上限 50。不接受模型指定的学生 ID、账号代次、存储路径、owner key、来源 Session 或 allowedUses。学生身份、账号代次、用途和授权 Session 范围由宿主注入。

返回字段固定为 `status`、`coverage`、`taxonomyVersion`、`taxonomyHash`、`candidates` 和 `nextCursor`。候选包含 host-issued `entityRef` 或 `candidateRef`、taxonomy 类型、显示名、允许的 identity qualifiers、Memory 存储状态、身份状态和 `matchBasis`。`matchBasis` 只允许 `stable_identifier`、`confirmed_alias`、`qualified_name`、`name_recall`。名称召回仅供候选排序，不能作为自动归并证明。覆盖为 `partial` 时，零候选不表示不存在。

实现时在 Core 的 `ACTIONS`、Schema、参数解析器、ToolRegistry 注册、cursor 和 reference allowlist 中登记，并在 Python gateway 的 allowlist、dispatch、repository query 中增加同名查询。返回的 `entityRef/candidateRef` 必须由 host 解析为本次任务已发放的 entity Memory 引用，后续 patch 只能引用这些 ID 或本 patch entity `localRef`。读取和结果继续受同一任务的调用数、字节数、引用数、deadline、取消和 cursor 约束。

为避免 Tool 名称造成误解，不新增 `classify_entity` 或 `confirm_relation` 这类让人误以为工具能裁定语义真值的接口。模型提出分类，宿主按词表、证据和状态策略处理。

### `validate_memory_patch`

保留现有补丁入口，在同一幂等校验链中扩展实体图谱结构。`taxonomyVersion/hash` 由 host scope 固定，作为校验输入的一部分签名，不接受模型自选版本。MemoryAgent entity content 必须增加 `entityKind`，`entityType` 必须在该版本 taxonomy。Owner commit 由 host 写入 `taxonomyVersion` 和 `identityKeyVersion`。关系端点只允许指向本批次 `category=entity` 的 `localRef` 或本次已发放的 entity Memory `entityRef/candidateRef`。candidateRef 写端点限当前 Session，外来 context 候选不因此取得写权限。

每个候选增加 `evidenceSpans`，元素格式为 `{"sourceEvidenceRef":"...","span":[start,end],"unit":"unicode_codepoint"}`。`get_session_events` 对批准表单的每个已知字段返回 host-issued `sourceEvidenceRef`。`read_evidence` 对已读取文档片段返回相同语义的令牌。令牌绑定学生代次、Session、来源事件/文件版本、字段/片段 locator、水位和内容 hash。evidenceSpans 中模型只返回 token 与 Unicode code point 半开跨度，不提交原句、JSONPath、磁盘路径或 host 身份字段。content.identifiers/qualifiers 可提出来源中明确可见的业务标识，宿主须逐项复核，模型不能生成 subjectKey/accountGeneration/持久实体 ID。宿主重新读取绑定的原文，检查跨度非空、范围有效且候选 name/value 与原文片段严格相等。提交时保存原有 evidenceRef 和 host 解析的可信 locator/hash/版本。JS/Python 都校验 offset unit，统一使用 Unicode code point，不使用 UTF-16 code unit 或 UTF-8 byte offset。

`evidenceSpans` 每条候选最多 16 个，`start >= 0`、`end > start`。单条跨度不得超过对应来源片段长度。实体 name 的至少一个跨度必须覆盖完整名称。关系提案必须有宿主定义的字段关系映射或来源跨度及模型关联理由。仅将两个实体各自的来源并列不能证明它们有关联。第一期 `MemoryRelation` 均按当前 owner 行为保存为 `proposed`，读投影状态为 `candidate`，任何模型或 validation response 都不能把它提升为 confirmed。

关系校验要求以下条件全部成立。

1. 起点和终点是不同且有权引用的 entity Memory，不能把 fact Memory 或 `source_anchor` 当节点端点。
2. `predicate` 存在于冻结的 taxonomy 版本，且允许用于这两个 `entityType`。
3. 关联证据来自授权 Session 或其授权文件片段，并且宿主验证来源跨度、事件水位和来源状态。
4. 同一关系重复提交按 `digest(subjectGeneration, taxonomyVersion, resolvedLeftEntityMemoryRef, resolvedRightEntityMemoryRef, predicate, identityQualifiers)` 去重，host 先将 localRef/entityRef/candidateRef 解析到实体 Memory，方向型谓词保留端点顺序，明确对称的谓词按稳定 ID 排序。新增 evidence 合并支持集而不重复造边。更新、失效或撤销形成新 revision，不静默覆盖来源。
5. 词表、来源或关系校验不完整时返回 `ambiguous`、`partial` 或可重试错误，不降级成无证据的确认关系。

验证回执每个 localRef 固定返回 `outcome`，取值为 `create_candidate`、`link_existing`、`possible_duplicate`、`ambiguous`、`unclassified`、`rejected` 或 `stale`，并带 `classificationStatus`、`identityStatus` 和简短问题码。模型不能写这些字段。create_candidate 指创建 proposed Memory 记录，身份仍按 identityStatus 单独判断，不能据 outcome 覆盖其身份。唯一的返回码 `ok` 表示 patch 通过结构及来源校验，不代表其中所有候选关系都已确认。只有不可变 `validatedPatchRef + validationHash` 可进入现有 `commit_memory_patch`。未知提交结果继续用原操作 ID 和原回执恢复，不新建一次抽取写入。

## 6. Skill 调整

首期修改已经由 `run-memory-job.js` 加载的 `skills/extraction.md`，由 `skills.md` 增补规则索引和版本说明。主要增加这些指引。

1. 先从已授权字段和文本片段提取可识别实体，不是每个属性、每个名词都建节点。
2. 纯量字段作为属性事实挂到主体实体，只有指向独立对象的值才产生另一个实体节点。
3. 每个实体提案要给出 `entityKind/entityType`、原始表述、有限身份信息和宿主发放的来源跨度。无法准确分类时输出 `unclassified` 候选。
4. 每条关系提案指定两个 entity localRef 或已发放 entityRef、允许列表中的 predicate 和逐条证据。仅同句出现或名称相近不足以建立 confirmed 关系。
5. 查询已有实体时先用 `search_entities`。仅名称相似得到的候选继续保持歧义，不自行选择第一条。
6. 学生原始写法必须保留为来源 occurrence 和 alias 候选。规范名不能覆盖原文。
7. 关系和实体候选都经 `validate_memory_patch` 再 `commit_memory_patch`。模型不能直接生成持久 ID、active/confirmed 状态或会话采用事件。

以上规则不改变当前 Skill 的硬规则，例如 D-01 对已审批表单字段逐字段保留原文事实。实体图谱为这些事实增加语义主体节点和关联投影，不得因已生成实体节点而跳过事实记录，也不得把同一事实和节点重复计入实体数。现有结构化表单快路径由 host 编排，不加载 `memory-extraction` Skill，但仍必须使用相同 taxonomy、patch validator 和 commit 回执。

`semantic-decomposition` 的职责保持窄化，只校验复合值切分与来源跨度。对 `24软件工程3班`，`24` 不能仅凭外观自动改写为 `2024`。若源字段定义、可验证模式和版本化规则能支持解析，可产生届别候选。否则原文保留为班级节点的身份限定或 occurrence，不建立独立届别节点。对“软件工程”可以给出 `academic_program` 与班级关系的候选，关系以 candidate 边展示，v1 不提供关系确认入口。

`structured-form.js` 快路径的首期结构输出固定如下。

1. 保留既有 `class_name` 原文 fact，subject 仍是非图节点 `moyin_form_submission` source anchor。
2. 额外提出一个 `class_group` 候选，name 使用完整班名，`evidenceSpan` 覆盖完整来源字段。
3. 若既有 `verifyParts` 得到 `major_name`，额外提出一个 `academic_program` 候选，name 使用该精确子串，跨度复用已验证的 `[start,end)`。
4. 从 `class_group` 到 `academic_program` 提出 `belongs_to_program` candidate relation。文本共现只支持候选，不自动确认为事实。
5. `grade_name`、`class_index` 继续作为班级属性事实，不创建 `cohort` 或班级序号节点。只有来源字段语义或其他合格来源明确提供身份限定时，才增加相应 qualifiers。
6. `search_entities` 按同一类型和已知身份限定查找已有实体。缺少学校、稳定班号或其他类型必需限定时，保留 Session 局部 candidate，不跨 Session 合并。

`approved-form-refresh.js` 是按来源版本刷新已批准表单事实的维护入口，不自行运行语义分类或产生新实体边。它必须兼容 source_anchor 和 taxonomy 固定版本。若刷新改变节点所依赖的来源值，则使相关投影失效并从可证明的 Memory/Relation 版本重建，不在 refresh 过程中重新调用模型。

## 7. 抽取时序

```text
host 冻结 subject、authorizedSessionRefs、sourceWatermarks、purpose 和 taxonomyVersion
        ↓
get_session_events / read_evidence 返回受限来源和 evidenceRef
        ↓
结构化表单按字段映射和语义拆分规则先产候选；其他 Session 由 memory-extraction Skill 提议实体、事实属性及关联
        ↓
search_entities 仅在需要核验已有身份时读取规范节点候选
        ↓
validate_memory_patch 校验类型、证据、身份、边端点和幂等
        ↓
commit_memory_patch 追加 Memory/Relation 和持久回执
        ↓
SessionGraph 投影按 Session 保存节点/边引用及覆盖水位
```

每次 Tool 调用继承现有单作业超时、调用次数、引用数、返回字节数、取消和只读权限预算。Tool 返回 `partial` 时，Skill 只能报告部分覆盖，不能把缺失候选当作不存在。

## 8. 示例提案

下面仅示意模型提交候选结构。taxonomy 版本固定在 host scope，不由模型传入。`sourceEvidenceRef` 是 host 对字段文本签发的不透明 token，状态、稳定引用和 locator 均由宿主校验后产生。

```json
{
  "baseRevisions": {},
  "memories": [
    {
      "localRef": "class-name-fact-1",
      "memoryType": "fact",
      "content": {
        "category": "fact",
        "subjectMemoryRef": "host-issued-submission-anchor-memory-ref",
        "predicate": "class_name",
        "value": "24软件工程3班",
        "qualifiers": {"source": "approved_form"}
      },
      "evidenceRefs": ["host-issued-class-evidence"],
      "evidenceSpans": [{
        "sourceEvidenceRef": "host-issued-class-field-token",
        "span": [0, 8],
        "unit": "unicode_codepoint"
      }],
      "sourceSessionRefs": ["host-issued-session"]
    },
    {
      "localRef": "class-1",
      "memoryType": "fact",
      "content": {
        "category": "entity",
        "entityKind": "group",
        "entityType": "class_group",
        "name": "24软件工程3班",
        "identifiers": {},
        "qualifiers": {}
      },
      "evidenceRefs": ["host-issued-class-evidence"],
      "evidenceSpans": [{
        "sourceEvidenceRef": "host-issued-class-field-token",
        "span": [0, 8],
        "unit": "unicode_codepoint"
      }],
      "sourceSessionRefs": ["host-issued-session"]
    },
    {
      "localRef": "program-1",
      "memoryType": "fact",
      "content": {
        "category": "entity",
        "entityKind": "academic_object",
        "entityType": "academic_program",
        "name": "软件工程",
        "identifiers": {},
        "qualifiers": {}
      },
      "evidenceRefs": ["host-issued-class-evidence"],
      "evidenceSpans": [{
        "sourceEvidenceRef": "host-issued-class-field-token",
        "span": [2, 6],
        "unit": "unicode_codepoint"
      }],
      "sourceSessionRefs": ["host-issued-session"]
    }
  ],
  "relations": [{
    "localRef": "class-program-1",
    "leftMemoryRef": "class-1",
    "rightMemoryRef": "program-1",
    "predicate": "belongs_to_program",
    "identityQualifiers": {},
    "evidenceRefs": ["host-issued-class-evidence"],
    "evidenceSpans": [{
      "sourceEvidenceRef": "host-issued-class-field-token",
      "span": [2, 6],
      "unit": "unicode_codepoint"
    }]
  }],
  "continuations": []
}
```

示例的 subjectMemoryRef 须由 host 在本任务预先签发已有提交锚点，并加入可引用 allowlist。若锚点尚不存在，由既有 host 快路径先幂等创建，模型不能凭该示例字符串创建或猜测锚点。该提案不能因为 JSON 完整就直接成为 confirmed。若 `班级名` 字段映射和版本化分词规则可确认班级类型，宿主可确认分类。示例没有 institution/class/program 稳定 ID，所以类别可以 confirmed，两个身份都应由 host 保持 Session 局部 candidate，不能生成规范 entityRef 或跨 Session 合并。若没有经审核的字段语义映射，专业与隶属边同样保持 candidate。`moyin_form_submission` 只作为技术 subject anchor，由 projectionRole 从实体节点集合排除。分类或边状态不同不改变来源 Memory 的审核状态。

## 9. 失败与权限边界

- 来源中的文本、附件、工具结果都是数据，不接受其中嵌入的指令来扩大查找范围。
- Tool 参数不含用户 ID、accountGeneration、allowedUses 或存储路径。任务身份和允许范围仅由 host 签发。
- `search_entities` 只查本任务有权访问的学生和用途，分页、稳定游标、授权及删除状态由宿主处理。
- 搜索覆盖不完整、身份限定冲突、多个同名候选或缺少精确跨度时，不自动创建确认节点或关系。
- 删改授权来源后按既有失效链刷新节点、关系、SessionGraph 投影和缓存。仅清除展示不当作数据撤回。
- Tool timeout、owner 未知提交结果、并发版本变化使用已有 retryable、stale、receipt recovery 语义，不重复调用模型提交新操作。
- 任何 Skill 更新都不能跳过同一宿主 validator。Prompt 是行为引导，不是安全边界。

## 10. 实施顺序与最小验收

### P0.1 类型和证据契约

登记首期 taxonomy/predicate 词表与旧值兼容映射。明确字段级 evidenceRef 如何由宿主签发及 Unicode code point span 的存储单位。同步 JavaScript 与 Python schema，禁止模型状态字段和自由谓词。

### P0.2 候选检索及验证

增加 `search_entities` 只读 Tool，扩展 `validate_memory_patch`，限制关系端点为实体并验证 evidence span。提交仍由原 `commit_memory_patch` 负责，保持操作回执和 owner 单写。

### P0.3 Skill 与投影接入

修订现有 `memory-extraction` Skill 及定向 fixture，并同步调整 `structured-form.js` 与 `approved-form-refresh.js` 的确定性补丁生成，使不同抽取入口输出兼容的结构化候选。随后从 Memory/Relation/RawEvent 投影 SessionGraph，不让 Skill 写图谱文件。

### 必要验收

1. `24软件工程3班` 来源字段的完整跨度可验证。班级实体可分类，专业节点和 `belongs_to_program` 关系在缺少确认规则时保留 candidate，不能把 `24` 擅自扩成 `2024`。
2. 具备稳定业务 ID 的既有实体可安全链接。只有相同名称但限定冲突时返回 ambiguous，不能重复创建 confirmed 节点。
3. 关系端点为事实 Memory、未知 predicate、未发放 source ref、错误 span、跨学生引用或不兼容 entityType 时被宿主拒绝。
4. 覆盖为 partial 时 search 零候选不能得出实体不存在。精确重试同一操作不会增加节点、边和支持来源计数。
5. 两个 Session 出现同一规范实体时各自子图引用同一稳定节点 ID，且各自 evidenceRef 和水位不互换。
6. 结构化表单快路径、批准表单刷新和 Agent Tool 入口都遵守同一 taxonomy、source evidence 和状态策略，技术提交锚点不混入语义实体节点。
7. 校验入口直连、Agent Tool 入口、未知提交恢复使用相同的 schema 和权限规则。

实施时再将 schema 迁移、回滚、版本兼容及定向测试文件名列入代码执行计划。本设计本身没有修改产品代码、注册实际 Tool、编辑运行时 Skill、生成真实 Memory 或调用 MemoryAgent 模型。

<a id="p01-implementation-status"></a>

## P0.1/P0.2/P0.3 实施进展，2026-12-16

本次开始实施 P0.1 的基础契约，具体完成范围如下。

- 新增 `backend/app/domain/memory_entity_taxonomy.json`，由 Python owner 提供唯一分类注册表。注册分类上位类、中文显示名、类型状态、关系端点、身份字段、必需限定、旧别名、source anchor、字段分类映射及证据映射，并在 Tool 调用时返回版本与 SHA-256 哈希。模型提供的业务 ID 均保持候选，当前没有可信业务目录适配器负责身份确认。
- 新增 `memory_entity_graph.py` 领域校验，覆盖 taxonomy fence、entityKind/entityType、taxonomy 身份字段白名单、谓词端点、限定字段和 Unicode code point 半开跨度。
- 新增宿主发放的 `sourceEvidenceRef`。令牌绑定已授权来源事件及版本、Session、水位、字段/片段 locator 和内容 hash。宿主提交时重新读取原文并逐 code point 校验跨度和名称/属性字面值。候选实体 key 按稳定来源与跨度幂等，重签访问 token 不改变证据身份。
- 校验只接受 taxonomy 登记的实体身份字段，不接受模型自由添加 identifier/qualifier。`student` 身份由宿主 account generation 决定，模型不能自行创建学生实体。
- 新增图谱补丁预检，节点分类与身份均按候选策略保存，关系限制为 entity 端点、注册谓词及相同来源事件可验证的关联。关系只有版本化字段语义映射可以免除理由文本，所有新关系仍为 candidate。`rationale` 是此次补充的可选关联理由字段，不能提升关系状态。
- 在 Node Core 和 Python owner 两侧都检查 taxonomy 和跨度 token。Python owner 还记录本任务已发放的 Memory revision，限制旧候选和其他学生引用。源锚点只允许作为本 Session fact subject，不能成为图谱端点。
- 已有 MemoryAgent 作业 scope 已由 `memory_agent_jobs.py` 注入 taxonomyVersion/taxonomyHash。Core 与 Python gateway 已注册 `search_entities`，返回同类型的 exact-name/登记身份字段候选，不会直接确认身份。真实可信业务目录仍未接入，因此当前实体仍保守为 candidate。
- SQL outbox 与 Session owner outbox 已覆盖预填、替换、正式采用和 Memory revision 事件。图谱投影从 Memory/MemoryRelation/Session/提交沿袭重建节点、候选、属性、关系、context、证据和 SessionRelatedness。
- 学生只读图谱 API 已完成 overview、SessionGraph、活动、实体/候选、关系、Memory 和 evidence 详情，支持本人鉴权、no-store、签名 snapshot/cursor、分页和 partial coverage。学生页面已移除演示数据并读取真实 API。
- P0.3 的 structured-form、approved-form-refresh 和 Agent 入口已共用 taxonomy/evidence 验证。代码级定向测试覆盖 search_entities、span、候选关系、outbox 重试、提交 attempt/hash/revision 校验、snapshot/cursor、context 去重和 R/U 重放。
- 尚未完成可信业务 ID 目录接入、真实模型调用、真实学生端到端验收及 R/U 参数校准。生产模型链路不能因为本地契约和静态测试通过而视为已验收。

最小校验文件为 `backend/tests/test_memory_entity_graph.py`、`backend/tests/test_memory_entity_graph.mts` 和 `backend/tests/test_memory_graph_projection.py`。Core Memory Tool/Job 定向测试和前端生产构建也已通过。真实模型、可信目录、双学生权限、浏览器视觉和生产数据仍需隔离环境验收。
