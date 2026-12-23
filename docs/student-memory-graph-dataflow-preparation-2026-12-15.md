# 我的记忆图谱接入准备与实施顺序

日期为 2026-12-16。当前状态为已完成 P0/P1 主要代码接入、P2 读投影初版，仍待真实模型和隔离样本验收。字段、计数、Session 成员和 R/U v1 规则统一遵循 [图谱 v1 实施规格与验收边界](student-memory-graph-implementation-spec-2026-12-15.md)。

## 1. 目标与范围

用户要求记忆图谱真实体现记忆作为数据流在系统中的流动。

页面应能回答以下问题。

- 这条记忆来自哪个流程、哪次提交或哪段已授权对话。
- 什么时候被抽取和保存，当前状态是什么。
- 哪个任务读取了它，是否实际填入草稿，正式提交时是否仍然保留。
- 核对产生差异后，学生是否确认，其他审核是否通过。
- 哪些任务因真实复用而发生联系，哪些仅有内容相关性。

本轮实现只读投影、持久事件补齐、本人接口和学生端真实数据适配，不调用模型，不修改既有业务数据，不触发历史补建。真实模型、真实学生和生产数据仍按验收清单单独验证，不以本地合成 fixture 代替。

本方案承接 `student-self-memory-galaxy-architecture-2026-11-20.md` 中的 RawEvent、Memory、MemoryRelation、WorkingContext 四模型，以及一个 Session 对应一个实体关系子图、按需显示一跳关系的规则。SessionGraph 是从四模型生成的读投影，不增加第五种权威存储。已有 MemoryAgent 一致性方案继续负责抽取和审核语义，本方案只补充流动证据及本人可视化读投影。实施所需统一字段由上述 v1 规格定义；发生冲突时按规格中明确的实现字段为准。

## 2. 当前实现与实际缺口

代码基线为 `6314bb18490f83ebcb1c4ee887d23940008d6aec`，另有既存未提交修改。以下结论以当前工作区代码为准。旧实施计划中的待办状态不能单独证明当前代码缺失或能力已经验收。

| 范围 | 已确认的实现 | 接入前需要处理的事项 |
| --- | --- | --- |
| 我的记忆页面 | `StudentMemory.tsx` 已通过 `/api/student/memory/*` 读取本人 snapshot、SessionGraph、活动和详情 | 已移除 `MOCK_*` 数据。空数据、partial、snapshot 失效和详情失败有明确状态 |
| 球体图谱 | 登录页与学生端共用 `BrandGraph`、`useGraph`、Canvas 3D 渲染、球面布局、节点光效及图谱基础样式 | 学生端提供本人真实实体、关系和分类数据；不维护第二套节点/连线渲染器。候选身份和关系只增加虚线状态提示 |
| 图谱底层 | Canvas 绘制、球面布局、相机和交互可复用，连线端点目前使用数组下标 | 在适配层维护 ID 到下标映射，增删后重建，支持替换和删除，避免分页改变关系 |
| 流程事件 | `memory_flow_sessions.py` 已写 Session JSONL，涵盖进入、上下文、保存草稿、提交、附件、审核和完成 | 聚合本人可见摘要，披露覆盖范围，补充记忆流动事件 |
| Session 图谱 | `memory_graph_projection.py` 从 Memory、MemoryRelation、Session JSONL、SQL outbox 和提交沿袭构建只读投影 | 已返回 entityRefs/candidateRefs/relationRefs/contextRefs、水位、coverage、projectionRevision 和分页 items |
| 班级名解析 | `semantic-parts.js` 和 `structured-form.js` 已支持对结构化 `class_name` 产生带跨度的 `grade_name / major_name / class_index` 事实片段 | 当前拆出 `major_name` 不等于已形成专业实体节点，也没有 `class_group → academic_program` 的关系边 |
| 抽取入库 | `memory_agent_operations.py` 有校验、事务提交回执、Memory 版本和关系引用；新 Memory/Relation 默认状态为 `proposed` | 区分对象节点、属性事实和实体关系；图谱如实呈现 proposed，不把抽取回执当作确认 |
| 支持来源 | `memory_candidate_supports.py` 保存独立支持集及来源位置 | 节点和关系按实际支持显示，不用同字段名或相同数值猜关系 |
| 自动与显式填写 | `memory_agent_fill.py` 保存 `memoryRef`、版本、来源、值哈希和操作编号，写入 `memory_fill_json` | 自动与显式入口已写入 SQL outbox，owner 延迟后再投递到 Session。替换事件会结束草稿引用 |
| 提交沿袭 | `flow_instances.py` 依据最终值/文件哈希、Memory revision 和提交快照匹配填写来源 | 已记录 `memory.reference_accepted`。旧 attempt、revision 不匹配、来源多义和文件哈希变化不计入 U |
| 防止循环自证 | `memory_flow_sessions.py` 已从抽取正文中剔除记忆填写值，保留 `memoryDerivedFields` 标记 | 新增引用事件须保留原记忆与来源，不能让回填值成为新的独立证据 |
| 使用统计 | 图谱投影从正式提交沿袭和 pending outbox 重建 directionalUseCount、acceptedUseCount 和 U | 已与 `session-relatedness-v1` 规则对齐。pending/partial 返回已知下界或 unknown，不宣称零次使用 |
| 一致性审核 | v3 候选分页、语义核对和本人确认回执已有代码 | 宿主输出最小状态，不把后台跨教师候选或审计 bundle 直接返回图谱 |
| 任务相关度 | `memory_graph_projection.py` 已实现版本化 R/U、30 日衰减、重放和状态摘要 | 参数尚未用真实样本校准。R/U 仅作为业务指标展示，不决定实体球体位置 |
| 学生读取 | 已注册 `/api/student/memory/graph`、Session、activity、entities/candidates、relations、memories、evidence 路由 | 本人鉴权、no-store、snapshot、签名 cursor、详情分页和 401/403/404/409 边界已接入 |

当前 Memory 的实际外层类型含 `fact/preference/learning_event/goal`，内部还区分 entity、fact 等内容。展示投影保留 `memoryType`、内容类别和来源，不直接把旧枚举改成设计中的 semantic/episodic/procedural。实体分类、关系谓词和 legacy alias 以 [MemoryAgent 实体图谱 Tool 与 Skill 设计](memory-agent-entity-graph-tool-skill-design-2026-12-15.md) 的首版词表为准，不再在本文件复制另一套分类表。无法映射的旧类型只读保留并归到未分类覆盖，不创建确认节点。

## 2.1 图谱基本单位与实体分类

用户明确的图谱基本盘是“一个实体对应一个节点，实体与实体之间有依据的关联对应连线”。这是学生记忆图谱的约束。图谱节点投影描述实体身份，不等于一条 Memory 记录；一条事实 Memory 可以为实体名称、属性或边提供证据，但不能因此额外生成一个“事实节点”。页面按规范身份显示全局节点，身份未决但类型与来源有效的对象显示为 Session 局部候选节点，两者分别计数。

实体分类与 Memory 分类、关系分类是三个不同维度，建议分别表达。

| 维度 | 建议字段 | 回答的问题 | 示例 |
|---|---|---|---|
| 记忆记录 | `memoryType`、`contentCategory` | 系统以什么形式保存了哪类记忆或主张 | 外层 `fact/preference/learning_event`，内容 `entity/fact` |
| 实体节点 | `entityKind`、`entityType` | 节点对应的对象属于哪一大类和具体类别 | `group` + `class_group`、`academic_object` + `academic_program` |
| 实体关联 | `predicate` | 两个实体之间是什么关系 | `belongs_to_program`、`enrolled_in`、`participates_in` |

建议使用版本化的两层类型词表。`entityKind` 保持少量、跨业务稳定的上位类别，首期词表建议为 `person`、`group`、`organization`、`academic_object`、`project`、`document`、`concept`、`place`、`tool`、`event`。`entityType` 使用全局稳定的 snake_case 细分类，如 `student`、`teacher`、`class_group`、`cohort`、`school`、`department`、`academic_program`、`course`、`exam`、`assessment`、`research_project`、`file`、`discipline`、`campus`、`software_tool`、`decision`、`project_milestone`。首期只需实现现有业务真实产生的类别，其他类别可后续登记；不可确定时保留原始名称并标成 `unclassified`，不让模型自由造一个类型或强行归类。

分类判断依据优先级建议为明确字段语义/权威类型映射、可验证的来源结构、上下文证据、模型候选。模型候选单独标记为待核验，不能仅凭名称相似就决定实体类型、身份合并或生成已确认关系。类型词表需要 `taxonomyVersion`、规范类型、上位类、展示名、别名和废弃映射。跨来源实体去重仍按稳定标识与限定条件判断，类型相同或名字相同本身不足以合并。

节点身份由规范化实体类型、稳定标识以及必要的身份限定共同决定；规范名称和别名用于检索、显示及有证据的消歧。纯量属性（例如年级、学期、专业编号）作为该实体的属性/事实证据，不单独画成节点。属性值本身指向另一个实体时，例如一个班级所属专业，才建立实体节点并使用有证据的实体关系连线。关系保存两端稳定 ID、predicate、来源位置、支持状态和有效时间；未确认的模型推断关系不能以确立事实的样式绘制。

例如 `24软件工程3班` 首先可作为 `group/class_group` 节点，原始班名留在来源证据中。若源字段或经过验证的提取跨度能确认“软件工程”指向专业，再将 `academic_object/academic_program` 作为另一个节点，并建立 `belongs_to_program` 候选关系。v1 未实现关系确认，不能返回已确认边。`24` 是否表示 2024 级需由字段定义或上下文佐证，证据不足时只保留原名，不擅自拆成学年实体。上述拆分结果是分类规则示例，不代表本地样本已抽取出这些实体。

### Session 是实体关系子图

每个 Session 不只是星系外壳或活动日志，而是一张由本 Session 涉及的实体节点和有来源的实体关联边组成的子图 `SessionGraph`。可记为 `G_s = (V_s, E_s)`，节点集合是规范 entityRef 或来源 Session 内 candidateRef 的引用，边集合是由该 Session 的事件或记忆证据支持的关系 ID。一个 Session 可以只有孤立实体和零条边，不能为画面饱满而补连线。

同一学生跨 Session 的实体身份经过验证后，全局只有一个规范节点 ID；多个 `SessionGraph` 可以引用同一个节点。实体的出现、属性取值和来源证据仍按各 Session 分开追溯，不能把某个 Session 的证据挪作其他 Session 的证据。Session 子图及其节点/边归属是由 RawEvent、Memory 和 MemoryRelation 重建的投影，不另建第五种可独立写入的权威模型。

固定 v1 成员口径为 `entityRefs` 收录本 Session 自身来源支持的规范实体，`candidateRefs` 收录本 Session 自身观察但身份未决的实体，`relationRefs` 只收录本 Session 自身证据支持的关系，`contextRefs` 记录预填/正式采用引用的外来记忆。使用事件只证明有过引用或采用，不构成目标 Session 对实体、属性或关系的独立证据，不增加节点支持数和 R 的实体/边特征。仅发生借用的 Session 可以没有本地实体观察，但通过 contextRefs 引用源节点和源边构成可视子图，全局不复制节点。context 不进入本地实体数量、独立支持或 R 特征，流动记录和 SessionRelatedness 表达使用联系。接口同时返回水位、coverage、taxonomy 及 snapshot，详见 [统一实施规格](student-memory-graph-implementation-spec-2026-12-15.md)。

Session 与 Session 的关联是子图之间的关系，不是节点关系的替代。R 可参考两张子图的实体/关系结构，再结合任务目标、阶段、输入输出和明确依赖；仅共享一个通用实体不等于高度相关。U 仍只由有证据的跨 Session 实际采用事件产生。单纯共享一个实体 ID 证明实体身份相同，不单独证明发生过采用。

### MemoryAgent 的 Tool 与 Skill 增强

不另建一个 MemoryAgent 或自由写图的工具。扩展现有抽取流程，增加只读 `search_entities` 查询规范节点候选，扩展 `validate_memory_patch` 对实体类型、证据跨度和关系端点的宿主校验，继续使用 `commit_memory_patch` 写入和恢复回执。模型只提出候选，分类、身份、关系状态由版本化词表、来源证据和宿主规则决定。

当前已有 `memory-extraction`、`semantic-decomposition` Skills，因此首期修订已有抽取 Skill，不新增平行 Skill。分类词表由宿主统一提供，Skill 指导模型如何提案，不能成为安全校验。详细契约、候选结构、失败处理及定向验收见 [MemoryAgent 实体图谱 Tool 与 Skill 设计](memory-agent-entity-graph-tool-skill-design-2026-12-15.md)。

这一建议与现有协议需要对齐：MemoryAgent 当前允许任意符合 slug 格式的 `entityType`，业务规范化已有 `course`、`exam`、`assessment`、`program`、`project` 等类型，而学生图谱没有统一的实体词表和节点投影。进入 P0.1 前应登记首期类型表及兼容映射，统一抽取、身份消歧、关系写入和前端读取使用的词表版本。

### 本地数据基线

只读检查了 `backend/storage/app.db` 及相邻 `extensions-json`。检查点和完整日志逐条校验 checksum，观察到 owner 序号 1234172，读取期间检查点指针稳定，未发现日志残缺尾行。SQL 使用只读连接和单个读事务。这是两类存储分别采样的本地基线，不能视为跨存储原子快照或线上统计。

| 观测项 | 数量 |
| --- | --- |
| 长期 Memory、持久关系、入库操作回执 | 各 0 |
| 抽取作业、支持集、采用统计记录 | 各 0 |
| 流程 Session 文件 | 2 |
| Session 中进入、上下文、提交、通过、附件、完成事件 | 2 / 12 / 8 / 8 / 1 / 1 |
| SQL 正式提交 | 11 |
| SQL 含记忆填写来源的正式提交 | 0 |
| SQL 草稿、填写操作、差异确认回执 | 各 0 |

这说明本地已有来源事件基础，但尚无可展示的真实长期记忆流转样本。SQL 与 Session 的提交数量也不一致，需要按来源 ID 对账确认覆盖，不能仅凭数量判定丢失。没有检查 AstrBot 实际聊天目录或服务器存储，不推断其有无记忆。

## 3. 真实流动的业务口径

### 来源与入库

流程进入和提交属于原始活动。正式通过且整流程完成后，现有抽取作业才可能生成 Memory。页面分别显示任务、活动、记忆，统计不混算。作业 `completed`、`no_change` 或附件覆盖 `partial` 均不能直接解释为新记忆入库完成。

入库事件引用持久提交回执及其 `memoryRefs/revisions/relationRefs`。为区分新增、更新和重复支持，需要在 `_apply` 的实际分支记录变化类别。旧回执缺少类别时显示“保存记忆结果”，不猜测“新增”。

### 使用阶段

以下名称为拟新增的宿主事件协议，不代表已经接入。

| 事件 | 持久成立条件 | 页面表现 | 是否增加跨任务采用强度 U |
| --- | --- | --- | --- |
| `memory.lookup_completed` | 宿主完成有明确操作编号的检索，并复核返回引用 | 可显示“检索到参考”，不持久保存查询全文 | 否 |
| `memory.prefill_applied` | 对应草稿或 Excel 副本实际写入成功 | 来源记忆到目标任务出现一次填写高亮 | 否 |
| `memory.reference_accepted` | 同一次正式提交保留了有效填写来源，最终值哈希或文件哈希匹配 | 显示“用于本次提交”，建立来源 Session 与目标 Session 的使用联系 | 是 |
| `memory.prefill_replaced` | 后续持久草稿或提交已改写、清空此前填入内容 | 显示“已修改引用内容”，结束草稿中的活动引用 | 否 |
| `memory.consistency_completed` | 宿主持久保存核对结论 | 显示“核对通过”或“存在差异”，遵循本人可见权限 | 否 |
| `memory.confirmation_recorded` | 本人确认 SQL 回执已提交 | 显示“已确认，等待后续审核” | 否 |
| `memory.revision_committed` | Memory 及回执在 owner 中持久提交 | 创建或更新节点，记录实际变化类别 | 否 |
| `memory.source_invalidated` | 宿主确认删除、撤回、重置或授权失效 | 移除不可见内容，更新可见历史状态 | 否 |

本次建议以“正式提交时保留”为首版有效采用边界，避免打开页面即自动预填造成虚假的采用频次。这是对旧设计中“实际用于填写”的进一步收窄，需在产品实施前明确保留这一决定。草稿填入仍完整展示，页面不会把两个阶段混为一类。

同一提交尝试只记一次采用。新提交尝试可成为新的采用事件，但撤回、更正和失效通过后续事件表达，不能擦除历史。仅在正式提交最终值仍保留有效填写沿袭时成立；草稿、被拒绝提交、撤回和来源失效不增加当前 U。U 的去重、事件权重、衰减半期、公式和状态进入/退出条件按 [Session 关联度 policy v1](student-memory-graph-implementation-spec-2026-12-15.md#session-relatedness-v1) 执行。旧式“被拒绝仍记有效使用”不再是 v1 口径。

助手搜索、模型读取、生成回答和用户实际采用分开处理。没有持久化的回答引用清单时，只展示已记录的检索，不宣称回答使用了某条记忆。首版 U 只覆盖正式提交流程，其他使用渠道后续接入各自可靠回执后扩展。

### 身份、幂等和时间

- 事件归属由服务端身份及账号代次确定，不接受前端指定学生 ID。
- 每条流动事件包含 `eventId`、`schemaVersion`、`eventType`、`subjectKey`、`sessionRef`、`operationId`、`occurredAt`、`recordedAt` 和 `evidenceRefs`。
- 引用包括 `memoryRef + memoryRevision`、来源 Session、水位和来源版本。目标包括流程实例、节点、草稿版本或提交及尝试号、字段或单元格位置、值哈希。
- 自动预填没有用户点击，`actor` 应为 system。正式提交的采用事件由成功提交动作建立，不能将后台执行者标成教师或拟造“协作助手”。
- 采用幂等键建议由账号代次、提交 ID、Memory 引用和版本、目标位置共同生成。同一来源的多个支持集保留来源集合，不多算一次业务采用。
- 持久幂等键不能依赖最近 200 次事件缓存，也不能只给 `refs[0]` 记数。现有 `record_usage` 的计数可以作为兼容缓存，图谱统计以事件账本为依据。
- 迟到事件保留业务发生时间和实际入账时间。未知发生时间返回空值与时间质量，不以当前时间补造历史。

## 4. 存储和一致性

继续使用现有 SQLite 业务记录、Session JSONL 和 single-writer JSON owner。不引入新的图数据库，也不把浏览器坐标或动画保存为业务事实。

Memory 与关系仍保留现有权威记录。流动历史采用 RawEvent 并进入实际操作所属 Session，跨 Session 只保存稳定引用。同一份使用事件不分别写成两条独立行为。owner 中增加按学生、Memory、Session 查询的可重建索引，具体命名在实现时登记到四模型契约。

### 双存储提交

1. owner 内存储 Memory、入库回执和待发布活动记录时共用同一次 owner 事务。Session JSONL 写入失败可从持久待办重试。
2. 草稿、Excel 填写、正式提交及本人确认的 SQL 事务须同时保留可恢复的流动待办或业务回执，随后由既有串行 owner 捕获链路追加事件。
3. 普通 SQL 写锁内不等待 owner IPC，不让可视化写入阻塞或重复执行提交、审核、模型调用。
4. 先检查现有 `memory_fill_operations`、提交来源字段和 `capture_task_operation` 能否完整恢复待办。不能覆盖的自动预填和确认入口需要事务性 outbox。若确需新增表或列，在编码前明确最小 migration 和回退步骤。
5. 事件投影出现延迟时，返回待同步状态。源 SQL 已提交而事件未入账时，不播放成功流动动画。
6. 历史补建按已有提交、填写回执和来源哈希恢复可证明的阶段。只有保存态元数据时，不能补造检索过程或用户确认。

界面首次加载不重放全部历史。只有新接收到且未处理过的事件触发短动画。用户主动回放历史时显示回放状态，采用服务端历史投影及当时可知水位。若历史版本或授权不足，只显示可证明的范围。

## 5. 本人只读接口契约 v1

以下接口为已注册的 v1 实现契约。仅允许学生本人正常会话。教师预览、管理后台 token 和前端传来的学生 ID 均不构成本人授权。

| 路径 | 用途 |
| --- | --- |
| `GET /api/student/memory/graph` | 返回 Session 子图摘要、会话间已有采用投影、准确统计及快照令牌 |
| `GET /api/student/memory/sessions/{sessionRef}/graph` | 分页读取此 Session 的实体节点与关系边 |
| `GET /api/student/memory/activity` | 按稳定游标读取本人记忆流动事件摘要 |
| `GET /api/student/memory/entities/{entityRef}` | 读取实体节点详情、属性事实、分类/身份及来源状态 |
| `GET /api/student/memory/entities/{entityRef}/relations` | 读取获准的一跳实体关系，分页 |
| `GET /api/student/memory/candidates/{candidateRef}` | 读取 Session 局部候选详情，context 授权不扩大来源范围 |
| `GET /api/student/memory/candidates/{candidateRef}/relations` | 读取授权的一跳候选关系，分页 |
| `GET /api/student/memory/relations/{relationRef}` | 读取实体关系详情 |
| `GET /api/student/memory/memories/{memoryRef}` | 解析 context 的记忆版本和资格摘要 |
| `GET /api/student/memory/evidence/{evidenceRef}` | 读取获授权的来源片段和位置 |
| `GET /api/student/memory/sessions/{sessionRef}` | 读取某 Session 的状态和授权活动摘要 |

统一响应 envelope 固定含 `schemaVersion=1`、`snapshotId`、`asOf`、`taxonomyVersion`、`coverage`、`stats`、`data`、`nextCursor`。错误 envelope 含 `schemaVersion`、`error.code`、`retryable`，不得回显内部路径或存储 key。响应均为 `Cache-Control: no-store`。节点、候选节点和边的字段与支持统计按 [统一 v1 规格](student-memory-graph-implementation-spec-2026-12-15.md#4-read-api-v1-固定-shape)；本节早期 JSON 形状中的泛称 `nodeRefs` 作为 `entityRefs + candidateRefs` 理解。

`GET /graph` 的 `data` 使用以下合成示例，完整字段和各详情路径按统一规格执行。

```json
{
  "sessions": [
    {
      "sessionRef": "example-source-session",
      "sessionType": "moyin_flow_task",
      "displayName": "班级信息来源",
      "status": "completed",
      "entityCount": 0,
      "candidateEntityCount": 2,
      "relationCount": 0,
      "candidateRelationCount": 1,
      "contextReferenceCount": 0,
      "coverage": "complete",
      "sessionWatermark": 8
    },
    {
      "sessionRef": "example-target-session",
      "sessionType": "moyin_flow_task",
      "displayName": "专业信息复用",
      "status": "completed",
      "entityCount": 0,
      "candidateEntityCount": 0,
      "relationCount": 0,
      "candidateRelationCount": 0,
      "contextReferenceCount": 1,
      "coverage": "complete",
      "sessionWatermark": 5
    }
  ],
  "sessionRelations": [
    {
      "relationRef": "example-session-relation",
      "fromSessionRef": "example-source-session",
      "toSessionRef": "example-target-session",
      "contentRelatedness": {
        "status": "estimated",
        "score": 0,
        "components": {
          "entityOverlap": 0,
          "relationOverlap": null,
          "declaredDependency": 0
        },
        "evidenceRefs": [],
        "coverage": "complete"
      },
      "directionalUseCount": {
        "sourceToTarget": 1,
        "targetToSource": 0
      },
      "acceptedUseCount": 1,
      "useStrength": 0.393469,
      "policyVersion": "session-relatedness-v1",
      "supportEventRefs": [
        "example-adoption-event"
      ],
      "evaluatedAt": "2026-12-15T02:05:01Z",
      "coverage": "complete",
      "layoutState": "approaching"
    }
  ]
}
```

overview `stats` 固定含 `sessionCount/entityCount/candidateEntityCount/relationCount/candidateRelationCount/contextReferenceCount`。Session 内的 `sessionGraph` 固定含 `sessionRef/entityRefs/candidateRefs/relationRefs/contextRefs/sessionWatermark/coverage/taxonomyVersion/projectionRevision`。context 包含 source Memory revision、事件和已证实的节点/关系引用，全部复用源 ref。`items` 可包含本地和 context 引用的节点/边，按 ref 去重，成员资格由 sessionGraph 判断。`items` 是 tagged union，类型为 `kind=entity`、`kind=candidateEntity` 或 `kind=relation`。规范 entity 使用 `entityRef`；Session 局部候选使用 `candidateRef`，不能伪装成全局实体。关系端点字段按端点 ID 种类使用 `fromEntityRef/toEntityRef` 或对应 `fromCandidateRef/toCandidateRef`。关系项含 `supportSummary` 的去重证据/来源事件/Session 计数。Memory `proposed` 节点可在本人页面展示并标注生命周期状态，但不得据此推导填写资格。MemoryRelation 当前 `proposed` 一律映射为候选边。未实现关系确认前，服务端不返回 confirmed 关系。

完整合成响应见 [student-memory-graph-response-v1.json](examples/student-memory-graph-response-v1.json)。首屏和每页默认最多 100 项，硬上限 200。游标由服务端签名，绑定本人账号代次、查询路径、筛选、taxonomy、snapshot 和上一页位置。`stats` 对该授权快照精确计数，不以当前 `items` 页长度推算。分页时允许 edge 先于端点到达，前端必须等两个实体/候选端点均已解析再画边，不能删去关系记录。

快照绑定授权版本、taxonomy hash、各 Session 水位、owner 版本摘要及相关 SQL 来源版本。不得公开 owner 全局序号。各存储版本无法组成原子快照时，返回 `coverage=partial` 和缺失来源。来源撤回、账号代次改变或权限变化使 snapshot/cursor 失效，返回 `409 snapshot_refresh_required` 并要求重新取快照，不能继续返回缓存内容。

接口不触发抽取、模型或历史补建。R/U 仅按有版本、可重放的 v1 规则计算。taxonomy、事件或来源 coverage 不足时明确返回 `unknown/partial`；完整数据且没有共同证据时 R 才返回 0。关联程度必须拆为实体边的证据覆盖与 SessionRelatedness 的 R/U，两者不互相代替。

## 6. 权限及来源投影

- 沿用正常学生会话及现有来源授权规则，教师预览 token 无权访问本人记忆接口。所有响应含错误均为 `Cache-Control: no-store`。
- 自己的记忆查看、助手检索、自动填写、一致性后台核对分别校验用途。已有事件只标 `memory_extraction`，不能直接改 `allowedUses` 来开放图谱。
- 新增本人查看投影由宿主验证学生所有权、账号代次、来源及删除状态后签发。后台跨教师核对权限不转移给教师，也不直接变成本人读取候选原文的权限。
- 活动摘要不包含 API Key、owner key、磁盘路径、内部 storage key、签名 URL、完整审计 bundle、标准答案或模型提示词。
- 详情只返回获授权的最小字段、来源位置和业务标题。打开来源继续走原权限入口，不绕过名单或文件访问控制。
- 不可见来源不显示可用于侧信道推断的标题、数量或关系。自己的可见记忆保留，但缺失来源使用笼统质量说明，前端不自行推测被隐藏内容。
- 正常完成、归档或停收按既有历史资格规则处理。删除、撤回、重置和账号代次变化重新校验，已删除内容不借图谱缓存复活。
- `proposed/active` 等存储状态与“已入库、可填写、可核对、可见”的宿主资格分别输出，不能把全部 proposed 简单显示成待审核或全部 active 视为可引用。

## 7. 前端接入方式

### 与登录页球体图谱保持同一套视觉实现

登录页 `BrandGraph` 的默认模式继续展示登录背景演示内容，学生页通过同一组件的业务数据接口提供真实数据。两处共用同一 Canvas 绘制、相机、球面布局、节点、连线、光晕、标签与拖动交互实现，不复制另一套球体或 2D 节点渲染器。深色球体背景、光晕、Canvas 滤镜、点云和标签样式也由同一组共享样式定义。taxonomy 映射到图谱类别色，实体类型决定节点聚簇，真实关系进入共享 link renderer；初始显示真实关系线，选中节点时突出其一跳关系；候选身份与关系仅用虚线及既有类别色作状态提示。学生页因图谱独占面板而居中呈现球体，登录页保留全屏组合中的左侧球心位置，这属于容器布局差异，不增加第二套球体视觉。活动、统计和来源详情继续采用学生端原有信息界面。

### 三类可见信息

1. 主画布展示真实 Session 子图。每个 Session 由其涉及的实体节点和有据关系边构成。全局相同实体使用同一稳定节点 ID，可被多个 Session 子图引用；多份来源、属性和出现记录分别挂到相应节点/连线，不能重复造实体，也不能跨 Session 混淆证据。
2. 底部活动列表显示实际系统动作、状态、时间和目标。没有原始对话时不显示虚构问答，现有演示分类和助手名单随真实投影替换。
3. 点击记忆打开详情，呈现来源、保存版本、草稿填入、正式提交引用及后续核对状态。缺失阶段明确标记未记录。

节点统计按实体身份去重，不按 Memory 记录数、来源数或属性数计数。专业由班级字段拆出的内容应引用原字段与已验证 span、父记忆或宿主分解依据，不能靠图谱前端字符串截取生成实体或关系。

### 连线和动效

- 默认展示已确认和候选的真实实体关系线；选中时突出直接一跳关系，未选中关系仍保留登录页一致的底层球体网络。
- 线段不带箭头、关系名称或悬浮关系文字。底层保留方向、谓词和证据，流动方向通过活动时间顺序、来源和目标详情表达。
- 真实关系稀少时保留孤立节点，不为了画面饱满调用 `neighborLinker` 或随机补边。
- 页面本身的旋转属于展示动画，不改变任何计数。节点增长、入库闪光、跨任务移动必须消费持久事件，断网或接口错误不切回演示数据。
- 新增、更新、移除通过稳定 ID 合并，分页、重新排序和重新挂载不重复播放。隐藏页面暂停轮询与动画，切换账号清空所有缓存。
- 首版建议只在面板可见时以可调的低频轮询获取活动，页面恢复立即同步。不要求新增 SSE/WebSocket 基础设施。
- 提供低动态效果设置和可操作的记忆列表，无法运行 Canvas 时仍可查看真实来源和活动。

### 任务距离

延续既有 R/U 分离设计。SessionGraph 是 Session 关联评估的内容输入。R 表达有依据的子图/任务内容相关度，参考确认的实体及关系结构和明确流程依赖；U 表达真实跨 Session 采用并随时间衰减。R/U 规则见统一实施规格，不用共享学号、空间邻近、单个通用实体或相同文字伪造相关度。仅共享实体节点引用不增加 U。

R/U 作为 Session 关联指标和状态摘要显示，不改变实体球体的位置、形状或实体关系。R/U 的权重、衰减和状态阈值仍需真实样本校准，不能当作已验证的生产结论。实体图形位置也不反向写入业务关系。

## 8. 分阶段实施清单

| 优先级 | 工作 | 主要落点 | 完成证据 |
| --- | --- | --- | --- |
| P0.1 | 依据统一实施规格登记 taxonomy、各类身份键、关系端点、证据 span、SessionGraph 成员、R/U policy 版本和兼容迁移；建立事件恢复/幂等方案 | 已落在领域 taxonomy、Core/Python gateway、`search_entities`、`memory_agent_fill.py`、`flow_instances.py`、Session 捕获及 worker | **代码完成，待可信业务目录和真实模型验收**。JS/Python schema、候选身份、边状态和事件幂等已定向校验 |
| P0.2 | 本人授权读投影、snapshot/cursor、coverage、分页和失效传播 | `memory_graph_projection.py`、`student_memory_graph.py`、API router | **代码完成**。同一 snapshot 的 overview/Session/detail/activity 已绑定，partial 不冒充 complete。双学生和教师预览需隔离环境复核 |
| P1.1 | 移除学生端模拟数据，以登录页共享球体呈现真实 Session 子图和详情 | `StudentMemory.tsx`、`BrandGraph.tsx`、共享 Canvas renderer | **代码完成初版**。学生端与登录页共用球体组件及样式，实体/关系来自 API，跨 Session 使用稳定 ref，生产构建通过 |
| P1.2 | 活动列表、选中一跳、来源与使用路径、事件驱动动效 | 图谱状态、activity 请求、来源详情 | **代码完成初版**。预填、替换、正式采用和 Memory 更新均可区分，来源/属性/直接关联详情已接入。浏览器视觉仍待验收 |
| P2.1 | 实装并以隔离真实样本评估版本化 R/U policy 与衰减状态 | SessionRelatedness 读投影和业务摘要 | **代码完成初版，校准未完成**。指标由来源/水位复算，只使用有效正式采用增加 U，未知不冒充零，不驱动球面位置 |
| P2.2 | 有证据的历史重建与聊天/助手使用扩展 | 现有 backfill、聊天来源及各渠道回执 | 缺失历史披露，补建不发通知、不重提业务、不生成虚构采用 |

P0.1 与 P0.2 的代码已完成，可以接真实静态图谱。P1 的代码已完成初版，浏览器视觉和真实事件链路仍需验收后才能宣称端到端记忆流动。P2 的任务距离校准、聊天使用和历史覆盖分别验收，不用局部能力概括全部记忆渠道。

与其他任务的边界包括保留既存工作区修改、不顺带重构整个审核系统、不新增情绪推断、不改答题卡评分业务、不在图谱读取时调用模型。前端文件已有未提交修改，实施时按当前内容叠加并单独检查差异。

## 9. 最必要的校验

只保留能够证明核心业务成立的检查，不扩大为全项目测试。

1. 隔离存储完成来源任务入库、目标任务预填、学生保留后提交的连续链路。原始引用可回溯，Memory 不因复用迁移归属，回填不形成独立支持。
2. 同链路检索、预填、提交分别重试，证明检索和草稿不增加 U，正式提交只计一次。多 Memory、多字段、修改或清空、Excel 文件哈希变化均有定向断言。
3. 最小权限与失效检查覆盖两个学生、教师预览、账号代次、来源撤回及删除，确认统计、详情、关系和活动同步收敛。
4. 检查 SQL 成功而事件延迟、owner 提交后丢响应、页面断网及分页变化。恢复后无虚构成功、重复节点或错误边。
5. 受影响 Python 静态检查、TypeScript 类型检查，加一轮必要的学生浏览器操作，核对空态、节点选择和阶段显示。只有确需交付构建时执行生产构建。
6. 最后用专用学生和专用流程走一次真实 MemoryAgent 抽取及复用，控制模型调用次数。此项未完成时，交付必须明确真实模型链路未验收。

当前真实本地样本不足，不在准备阶段补造生产记忆。后续优先使用隔离数据验证协议，再通过正常业务入口形成专用验收样本。

## 10. 准备完成条件及下一入口

代码阶段已完成现状映射、事件恢复、本人投影接口、SessionGraph、学生端真实适配和必要的定向校验。示例见 `docs/examples/student-memory-flow-v1.json`，仍全部为合成协议示意，不供页面充当真实数据。

截至 2026-12-16，生产 MemoryAgent 抽取已具备 taxonomy scope 和 `search_entities` 接口，但尚未用真实模型/真实学生数据验收。可信业务目录、真实样本 R/U 校准、历史补建和聊天来源扩展仍未完成，不能把本地代码通过表述为生产全链路已验收。
