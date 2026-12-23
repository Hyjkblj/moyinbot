# 学生自我记忆与任务星系：整体架构和数据结构设计

日期：2026-11-20；核心模型修订：2026-11-22；Session JSONL 与实体消歧补充：2026-11-23。状态：长期架构设计稿，学生记忆图谱 v1 已按下文补充决策接入代码。

2026-12-15 学生图谱 v1 实施字段、SessionGraph 成员、API 状态及 R/U policy 由 [图谱 v1 实施规格与验收边界](student-memory-graph-implementation-spec-2026-12-15.md) 收敛。本文描述更广泛的长期架构。v1 有具体冲突时按该规格实施。下文历史 JSON 示例仅解释概念，不能直接用作 v1 接口响应或迁移脚本。本人确认/纠错、聊天续接与全量历史等长期能力不因 v1 规格补齐而视为已交付。

2026-12-16 视觉实现决策：学生端记忆图谱与登录页共用 `BrandGraph` 的球体结构和样式，包括 Canvas 3D 节点、连线、球面类别聚簇、光晕、标签、相机与交互。v1 不再按本文早期概念稿为每个 Session 另画椭圆星系，也不让 R/U 或 `colliding` 状态改变节点坐标、球体间距或制造碰撞动画。Session 的子图成员由真实节点/关系及 Session 筛选表达；R/U 作为独立业务摘要展示。本文后续提到的星系距离和碰撞仅是长期概念提案，不能覆盖 v1 视觉与数据口径。

本稿根据本地 `graphiti/` 仓库及用户最新要求重新组织架构，取代旧稿以“全局 KV 与字段一致性”为中心的主线。旧稿中的学生隔离、OA 来源、冲突确认等约定继续保留；具体以本文为准。本文只确定整体结构、信息流和核心对象，不展开数据库部署、接口代码、模型参数或渲染实现。

## 1. 要构建的是什么

给每个用户建立一份随经历持续生长的“自我记忆”。它能回答：

- **我是谁**：身份、角色、所属关系、相对稳定的资料与偏好。
- **我在干什么**：正在处理的任务、目标、进度、当前缺什么信息。
- **我经历过什么**：做过的事情、提交过的材料、获得的结果、发生过的更正。
- **这些经历如何互相影响**：哪次任务的记忆被另一次任务使用，哪些任务逐渐形成联系。

填写时忘记课程编号、审核时前后描述不一致，是使用这份自我记忆的两个场景。系统的长期价值不仅是查表或比较两个字符串，而是帮助使用者理解自己的经历，并向审核者提供有依据的业务事实。

"我即是这个宇宙的总和”：用户所有 Session、RawEvent、长期 Memory 及它们之间有依据的 Relation，共同构成持续演化的自我。用户 ID 是归属边界；SelfView 只是可重建概览，不是代表全部自我的独立事实。AI 陪伴角色的表达状态属于面向该用户的运行状态，不能被抽取为用户自己的身份、经历或情绪。

## 2. 已确定的规则与本稿的解释

| 规则 | 架构含义 |
| --- | --- |
| Moyin 数据、AstrBot 聊天记录、行为序列是原始来源 | 通过来源适配器转成统一 RawEvent 外壳；原业务库和聊天来源不因适配而改为同一张表 |
| 每个 Session 一份完整事件 JSONL | 按 sessionId 追加该 Session 的全部 RawEvent；同一学生的跨 Session 查询通过轻量 manifest，不复制完整 payload |
| Session 是独立的 RawEvent 事件账本 | 可对应采集任务期间或 Bot 聊天期间；WorkingContext 是该文件的当前状态投影 |
| 一个任务一个 session，星系为早期概念草案 | v1 以共享球体展示所有实体；Session 子图通过成员、关系及 Session 筛选表达，不创建逐 Session 的椭圆球体 |
| R/U 表达 Session 之间的联系 | v1 将 R/U 作为业务摘要显示，不映射为实体位置或 Session 球体距离 |
| 跨 Session 正式采用 | v1 记录有效采用组、方向、衰减及 `layoutState` wire 状态；状态不驱动画布碰撞 |
| 长期没有跨 Session 使用 | U 随时间衰减并反映在摘要，不移动或重排球体节点；原始经历和确认事实不因此删除 |
| `{{变量}}` 不要求与存储名称完全一致 | 模板表达查询意图，由轻量模型对齐事实含义，再由后端取有来源的值 |
| 同键异值退回学生确认 | 先判断是否同一事实，再比较；不得由模型直接覆盖已确认值 |
| 每个 Session 按复用价值选择性构建长期记忆 | LLM + Tool 产出 semantic/episodic/procedural Memory 候选；不要求固定数量，不把每个事件或名词建成记忆 |
| 关系与 Session 续接共用 Relation 模块 | `memory_relation` 连接长期 Memory；`session_relatedness` 表达一般任务关联及 R/U；`session_continuation` 表达超时聊天 episode 是否延续同一具体事项；由 relationKind 区分端点和语义 |
| 原始事件、长期记忆与工作上下文分开 | RawEvent 是来源事件，Memory 是筛选后的长期对象，WorkingContext 是可更新、可重建的当前 Session 状态 |
| 记忆和关系只保留必要内容 | 原始事件证据可追溯；向量/Graphiti/3D 图均为可选投影，不另建并行可写的实体权威库 |
| 我是整个记忆宇宙的总和 | 前端可将 Session、Memory 和 Relation 投影为整体视图，不用一个中心节点代替自我 |

本稿采用两个设计解释，可在评审中调整：

1. **“碰撞”是可逆的关联与组合，不是不可逆地合并或删除原 session。** 否则无法实现日后拉远，也无法追溯任务来源。
2. **“按时间披露”包含时间线展示与按时间点读取。** 可以查看某时发生了什么，也可以回看当时系统已经知道什么；不能把后来才知道的答案放进过去的审核上下文。

### 2.1 当前核心模型：RawEvent、Memory、MemoryRelation、WorkingContext

本节是本稿当前的最小逻辑数据模型，优先于后续为解释领域场景而使用的 Entity、Fact、Episode、GalaxyLink 等细化名称。后续对象均映射到这四种模型、它们的类型化 `content`，或可重建投影；不再各自成为互相竞争的权威数据模型。

```mermaid
flowchart LR
    SQL[Moyin SQLite 与业务文件] --> A[来源适配器]
    CHAT[AstrBot 聊天与原绑定] --> A
    BEHAVIOR[用户行为序列] --> A
    A --> E[统一 RawEvent]
    E --> LOG[按 sessionId 追加的 Session JSONL]
    LOG --> MANIFEST[用户级 manifest：事件索引／水位／hash]
    LOG --> WC[WorkingContext 当前状态投影]
    LOG --> ORCH[选择性记忆处理]
    ORCH --> TOOLS[LLM + 受限读取／检索／校验工具]
    TOOLS --> M[Memory JSONL]
    TOOLS --> REL[Relation JSONL]
    M --> INDEX[可选向量／图检索投影]
    REL --> INDEX
    LOG --> INDEX
```

#### 来源、适配与 RawEvent

Moyin 数据库、AstrBot 聊天记录和用户行为序列是**现有原始来源**，不是同一张表，也不要求迁成一种源格式。来源适配器只把可用变化映射为共同事件封套，业务字段留在各自 `payload` 中。Moyin SQLite 继续作为正式提交、审核状态和文件元数据的业务权威；事件流用于有序回放、跨来源定位和记忆处理，不替代原记录。

适配器应保留稳定 `eventId` 和幂等键、来源系统/记录 ID/版本/hash/locator、服务端确认的用户及账号代次、发生和记录时间、主体、Session 归属、用途与质量状态。AstrBot 事件还携带创建该事件时的 `bindingId/bindingGeneration`；重试时不得改用当前新绑定。来源无版本或时间不可靠时显式标记 unknown/observed，不能伪造完整性。完整事件按 `sessionId` 写入对应 Session JSONL；文件只写稳定 `fileId/assetId/version/contentHash/locator` 及授权下载引用，不将二进制、对象存储内部 key 或临时签名下载 URL填进 JSONL。

```json
{
  "schemaVersion": 1,
  "eventId": "evt_demo_001",
  "idempotencyKey": "moyin:submission_001:v1:snapshot",
  "subject": {"userId": "u_demo", "accountGeneration": "g1"},
  "session": {"sessionId": "session_task_001", "sessionType": "collection_task", "sessionSeq": 1},
  "eventType": "moyin.submission.snapshot",
  "occurredAt": "2026-11-22T09:20:00+08:00",
  "recordedAt": "2026-11-22T09:20:03+08:00",
  "timeBasis": "source",
  "source": {
    "system": "moyin",
    "recordType": "node_submissions",
    "recordId": "submission_001",
    "recordVersion": 1,
    "contentHash": "sha256:demo",
    "locator": "payload_snapshot"
  },
  "actor": {"type": "student"},
  "domain": "oa",
  "payloadVersion": 1,
  "payload": {"status": "pending", "fields": {"courseName": "高等数学", "courseCode": "MATH101"}},
  "evidenceRefs": [{"sourceId": "submission_001", "version": 1, "locator": "payload_snapshot.fields.courseCode"}],
  "quality": {"captureMode": "source_reconciliation", "historyComplete": false}
}
```

Moyin 提交快照、AstrBot 聊天和用户操作共用外层封套；`eventType`、`source`、`payload` 可按来源变化。聊天用户消息和助手回复分别记录为事件；用户行为记录有业务意义的操作，不采集无差别点击遥测。模型输出不会直接写入 RawEvent 或原业务库。

#### Session JSONL 与跨 Session 索引

每个 `sessionId` 对应一份完整、只追加的 RawEvent JSONL，首行是 Session 元信息，后续每行是一条完整事件。Moyin 流程任务与 AstrBot 有边界的聊天 episode 分别创建 Session；同一聊天明确服务于某流程时，通过显式 relation/context 引用流程 Session，不因此把两类 Session 的原文混写。无法可靠归属的事件写入受控 `unassigned` 队列，不能由模型猜 sessionId。

Session JSONL 是事件 payload 的唯一完整账本，不从第二份用户级完整事件 JSONL 派生，也不把只含引用的瘦 Session 文件称为完整。跨 Session 查找/回放可使用按用户代次隔离的轻量 manifest，索引 `eventId + sessionId + sessionSeq + occurredAt + hash + source routing`；manifest 可从 Session JSONL 重建，不能复制完整 payload 或单独裁定事实。事件在各自文件内按 `sessionSeq` 追加；迟到事件保留原 `occurredAt` 和新的 `recordedAt/sessionSeq`，不回插覆盖。采集任务的暂停/恢复默认沿用原 Session；重新开始新的任务轮次可建新 Session 并保留前序 Session 引用。Bot 闲聊的超时关闭阈值待实施核定。

```jsonl
{"schemaVersion":1,"eventId":"evt_chat_user_001","subject":{"userId":"u_demo","accountGeneration":"g1"},"session":{"sessionId":"session_chat_001","sessionType":"bot_chat","sessionSeq":1},"eventType":"astrbot.chat.user_message","occurredAt":"2026-11-22T09:21:00+08:00","recordedAt":"2026-11-22T09:21:01+08:00","source":{"system":"astrbot","recordType":"chat_turn","recordId":"conversation_001:turn_001","recordVersion":1,"locator":"turn_001"},"binding":{"bindingId":"binding_001","bindingGeneration":"binding_g1"},"actor":{"type":"student"},"payload":{"text":"申请材料需要填写本学期高数课程编号。"}}
{"schemaVersion":1,"eventId":"evt_file_001","subject":{"userId":"u_demo","accountGeneration":"g1"},"session":{"sessionId":"session_flow_001","sessionType":"collection_task","sessionSeq":1},"eventType":"moyin.file.attached","occurredAt":"2026-11-22T09:22:00+08:00","recordedAt":"2026-11-22T09:22:02+08:00","source":{"system":"moyin","recordType":"student_uploaded_files","recordId":"file_001","recordVersion":1},"actor":{"type":"student"},"payload":{"fileRef":{"fileId":"file_001","downloadRef":{"system":"moyin","resourceId":"file_001","authorization":"resolve_at_read_time"},"version":1,"contentHash":"sha256:demo","fileName":"申请材料.pdf"}}}
{"schemaVersion":1,"eventId":"evt_chat_reply_001","subject":{"userId":"u_demo","accountGeneration":"g1"},"session":{"sessionId":"session_chat_001","sessionType":"bot_chat","sessionSeq":2},"eventType":"astrbot.chat.assistant_reply","occurredAt":"2026-11-22T09:23:00+08:00","recordedAt":"2026-11-22T09:23:01+08:00","source":{"system":"astrbot","recordType":"chat_turn","recordId":"conversation_001:turn_002","recordVersion":2},"binding":{"bindingId":"binding_001","bindingGeneration":"binding_g1"},"actor":{"type":"assistant"},"context":{"replyToEventId":"evt_chat_user_001","relatedFlowSessionId":"session_flow_001"},"payload":{"text":"收到，我会继续记录本次任务进度。","deliveryStatus":"not_confirmed"}}
```

#### 四种核心模型

| 模型 | 存储职责 | 关键约束 |
|---|---|---|
| `RawEvent` | 所有已接入来源的规范化事件；按所属 Session、时间和文件内追加序号保存 | 追加写；保留来源版本和引用；原业务权威不迁移；覆盖可标 partial |
| `Memory` | 筛选后值得长期保留的统一记忆对象 | 使用 `type` 判别类型；必须有来源证据、用途域和状态；由 LLM 提议、后端校验/写入 |
| `MemoryRelation` | 记忆对象关系、Session 一般相关度和聊天 episode 续接 | 用 `relationKind` 区分端点和语义；不可混淆事实关系、估计相关度与事项续接 |
| `WorkingContext` | 一个 Session 当前任务状态的可更新投影 | 可重建，有 `asOfSessionSeq`；不并入长期 Memory，不代替原始事件 |

建议路径：

```text
memory/{userId}/{accountGeneration}/
  sessions/{sessionId}.jsonl       # 每个 Session 的完整 RawEvent 追加账本
  manifest/{YYYY-MM}.jsonl         # 跨 Session 的轻量事件索引/水位/hash
  memories/{YYYY-MM}.jsonl         # Memory 的创建、修订、替代和删除事件
  relations/{YYYY-MM}.jsonl        # 带 relationKind 的关系记录/修订
  working-context/{sessionId}.json # 可原子更新的 WorkingContext 快照
  projections/                     # 可重建的 user state / search 索引
```

首期可用 Pydantic 定义统一基类和按 `type/relationKind/eventType` 区分的结构化子模型，并从该定义生成 JSON Schema，避免手写两套规范。Pydantic 校验只保证结构合法；服务端还必须核验用户/绑定、来源引用、权限、冲突、幂等键和当前版本。manifest 只记录 `eventId/sessionId/sessionSeq/occurredAt/hash/source routing`，可从 Session 文件重建，不保存完整 payload，也不能成为第二套事实源。SQLite 或原子 JSON 文件可管理 WorkingContext；项目没有多实例低延迟需求前不必新增 Redis。向量索引和 Graphiti 均是可选可重建读投影，不是四个核心模型之一。

#### Memory 类型与分类

所有长期记忆使用同一外层 `Memory`，以 `type` 做判别，不使用 `classification.type` 和顶层 `type` 两种写法混用。`category` 是版本化、可扩充的类别标签；以下是首批建议，不是穷尽枚举。

| `type` | 用途 | 建议 `category` |
|---|---|---|
| `semantic` | 相对稳定的用户背景、偏好、兴趣、能力、目标、约束和有来源的领域事实/对象描述 | `profile`、`preference`、`interest`、`expertise`、`goal`、`constraint`、`fact`、`object` |
| `episodic` | 有起止时间或发生时间的对话事件、决策、项目进展、任务完成和重要经历 | `conversation_event`、`decision`、`project_milestone`、`task_completion`、`experience` |
| `procedural` | 可复用的操作习惯、工作流程、工具使用和问题解决模式 | `workflow_preference`、`interaction_preference`、`tool_usage`、`problem_solving` |

`Memory.content` 按 `type` 使用不同 Pydantic 子结构。Semantic 可表示一个对象或一条具体主张；Episodic 表示被选中长期保留的经历，不取代完整 RawEvent；Procedural 表示有证据的可复用行为模式。用户明确偏好和系统从多次交互归纳出的模式需标注来源/推断方式；单次行为不足以将模式写成稳定习惯。数值用数值和单位字段表达，不把需要计算的值塞入自由文本。

```json
{
  "schemaVersion": 1,
  "memoryId": "mem_demo_001",
  "userId": "u_demo",
  "accountGeneration": "g1",
  "type": "semantic",
  "category": "expertise",
  "content": {"summary": "用户熟悉 ROS2 和 MuJoCo", "attributes": {"knowledge": ["ROS2", "MuJoCo"], "domain": "embodied_ai"}},
  "sourceEventRefs": ["evt_demo_source_001"],
  "evidenceRefs": [{"eventId": "evt_demo_source_001", "locator": "payload.text"}],
  "domain": "private_memory",
  "allowedUses": ["student_assistant"],
  "status": "candidate",
  "validTime": {"from": null, "to": null},
  "recordedTime": {"fromSequence": 620, "toSequence": null},
  "revision": 1
}
```

状态建议为 `candidate / confirmed / disputed / superseded / invalid / deleted`；OA 审核状态独立由业务来源提供。LLM 不能自行指定 `confirmed` 或 `approved`。来源域、allowedUses、当前权限是硬过滤，不能被相似度、置信度或频次覆盖。

#### Relation 模型：MemoryRelation 与 SessionRelatedness

同一 Relation 存储和 Pydantic 基类使用 `relationKind` 判别，但类型化 payload 不互换：

1. `relationKind=memory_relation`：端点是两个 Memory ID；谓词可从 `supports`、`elaborates`、`contradicts`、`supersedes` 等少量关系起步；字段包含 `fromMemoryId/toMemoryId/predicate/evidenceRefs/status/validTime/revision`。矛盾关系不自动裁决哪边为真；替代关系不删除旧 Memory。
2. `relationKind=session_relatedness`：端点是两个 Session ID；保存 `contentRelatedness R`、状态、依据、两端 Session projection 版本/水位、策略版本和评估时间。它是可重算的任务联系投影，不是 Memory 之间的事实关系。

Session 相关度 R 根据目标连续/互补、明确任务依赖和输入输出需要计算；相同用户、通用词重合或共享一个常用资料本身不构成强相关。另一个量 U 表示有用户行为事件证明的实际跨 Session 采用；查询、预取和搜索不增加 U，U 随时间衰减，R 不因闲置自动降低。MemoryRelation 和 SessionRelatedness 可共存于 relations 流，但必须按 `relationKind` 分开验证、计算和授权。实际采用仍作为 RawEvent 记录，Relation 投影引用该事件，不用关系评分伪造行为。

#### SessionGraph：每个 Session 的实体关系子图

每个 Session 在图谱中表现为一张由多个实体节点及其有据关联边组成的子图 `SessionGraph`，而不只是包裹活动的星系容器。可记为 `G_s = (V_s, E_s)`。`V_s` 引用经过身份归一的实体节点，`E_s` 引用由该 Session 内的事件/Memory 证据支持的 MemoryRelation。SessionGraph 是四种核心模型的可重建投影，不增加第五种持久权威模型。

v1 进一步区分 `entityRefs`（本 Session 自有来源支持的规范节点）、`candidateRefs`（本 Session 来源中的身份候选）、`relationRefs`（有本 Session 关系证据的边）和 `contextRefs`（预填/采用引用的外来记忆）。使用事件只能形成上下文引用和 SessionRelatedness，不能充作目标 Session 的实体出现、事实、关系或独立支持。候选 ID 不能跨 Session 合并，具体成员规则见统一实施规格。

实体的规范身份以稳定节点 ID 全局去重。若同一实体在多个 Session 出现，各 SessionGraph 引用同一节点 ID；每个 Session 的出现记录、属性值、来源位置和关系证据仍保留各自归属。图谱全景是同一用户 Session 子图的并集，Session 间共享的节点仍只有一个规范实体。无关系证据时，子图可以包含孤立节点，不为填充画面自动补边。

SessionGraph 是计算 Session 相关度的内容输入之一。R 结合两张子图的实体/关联结构、任务目标、阶段、输入输出和明确依赖；共同出现一个通用实体或仅引用同一稳定节点，不能单独判成高度相关。U 只由有 RawEvent 支持的真实跨 Session Memory 采用产生，共享实体身份或搜索读取本身不增加 U。SessionRelatedness 仍是连接两个 Session 子图的高层关系，不应混同为实体边。

```json
{
  "schemaVersion": 1,
  "relationId": "rel_session_A_B_v1",
  "userId": "u_demo",
  "accountGeneration": "g1",
  "relationKind": "session_relatedness",
  "fromSessionId": "session_A",
  "toSessionId": "session_B",
  "contentRelatedness": {"status": "estimated", "score": 0.72, "basis": ["A 的任务结果是 B 明确需要的输入"]},
  "sourceWatermarks": {"session_A": 150, "session_B": 201},
  "supportEventRefs": ["evt_A_completed", "evt_B_requirement_loaded"],
  "useStrengthAtEvaluation": 0.4,
  "policyVersion": "session-relatedness-v1",
  "evaluatedAt": "2026-11-22T09:30:00+08:00",
  "revision": 1
}
```

#### WorkingContext 与 Session 投影

Session 是经过适配器归一、按 Session 归属的一段事件流：采集任务期间为 `collection_task`，与 Bot 聊天期间为 `bot_chat`。Task/聊天消息、Bot 回复、附件引用、明确的用户行为可按时间加入同一 Session 流；Task Flow ID 或明确的会话边界用于定 Session。无法确定的事件留作未归属，不让模型猜。

对 AstrBot 来源，必须分清三个 ID/边界：企业微信的长期聊天入口由 AstrBot platform session/UMO 定位（当前企微智能机器人适配器的私聊按 `from.userid`、群聊按 `chatid` 生成）；AstrBot `conversationId` 是该入口下的模型历史分支；MemoryAgent 的 `conversationEpisodeId/sessionId` 则是为记忆事件建立的分段。企业微信的聊天框可以持续不变；同一个 UMO 下，如果新学生消息与上一条学生消息相隔大于或等于 **30 分钟**，就关闭旧 Memory chat Session 并创建新 Session。Episode 超时不表示企业微信新建了聊天框。`msgid` 只用于消息去重。30 分钟是首版默认值并保留为可配置项；不能把 UMO 或 AstrBot conversationId 直接当作 episode 边界。

WorkingContext 保存“当前进行到哪里”：`sessionId/sessionType/taskRef/status/currentGoal/currentStage/recentEventRefs/decisions/pendingItems/fileRefs/conversationRefs/asOfSessionSeq/updatedAt`。它是当前快照，不是 RawEvent 或长期 Memory；快照落后可按 `asOfSessionSeq` 从该 Session JSONL 重建。用户整体当前状态由各活跃 WorkingContext 汇总成可重建 projection。

#### 四模型映射：兼容本稿中既有领域术语

| 既有术语 | 在四模型设计中的归属 |
|---|---|
| Session | RawEvent 完整追加写入的事件账本边界；每个 Session 一份 JSONL |
| Episode | 经筛选的 `type=episodic` Memory；所有交互原文仍由 RawEvent/来源保留 |
| Entity / Occurrence | `type=semantic` Memory 的对象型内容，以及同一 Memory 在 Session 中的来源/出现投影；不是新增独立真值表 |
| Fact | `type=semantic`、`category=fact` 的类型化 Memory 内容；主体、谓词、值、限定、双时间和来源都在内容结构里 |
| EntityRelation | `relationKind=memory_relation` 的 MemoryRelation；图形节点/边是读投影 |
| MemoryUse | 用户实际采用 Memory 的 `memory.reference_accepted` RawEvent；它为 SessionRelatedness 的 U 提供证据 |
| GalaxyLink | `relationKind=session_relatedness` 的 Relation 投影；布局坐标另属可重建 UI 状态 |
| VariableResolution | 记忆查询服务结果；需要审计时可记为 RawEvent，不单独充当长期事实 |
| Conflict | Memory 的 `disputed` 状态、`contradicts/supersedes` MemoryRelation 与确认流程事件组合；不是无来源的新真值 |
| Universe / SelfView | 由 RawEvent、Memory 和 WorkingContext 按水位生成的用户状态投影 |

因此，后续图检索或 3D 视图可以把对象型 Semantic Memory 显示为节点、把 MemoryRelation 显示为边；它们属于 Memory/Relation 的投影视图，不另设一套与 JSONL 记忆并行可写的 Entity/Fact 权威数据。

## 3. Graphiti 提供什么、还需要补什么

已查看的仓库版本：`graphiti-core 0.31.2`，本地提交 `9b8a463`。

### 3.1 可直接借鉴的模型

| Graphiti 概念 | 仓库中的作用 | 本系统中的对应 |
| --- | --- | --- |
| EpisodicNode | 保存原始片段 content、时间 valid_at、来源与元信息 | 一次有意义的经历片段 Episode |
| EntityNode | 实体对象节点与属性的图投影 | 可从对象型 Semantic Memory 构建；不作为独立可写权威模型 |
| EntityEdge | 带来源 episodes 和时间窗口的图关系 | 可从 MemoryRelation 构建；不直接裁决业务真值 |
| SagaNode | 将多个 Episode 串成连续故事，并保留摘要 | 一个任务 session 的故事线，作为星系的骨架 |
| HAS_EPISODE / NEXT_EPISODE | 故事与片段、片段间顺序 | 任务经历的归属与顺序 |
| group_id | 图分区 | 用户及用途域的分区，不作为每个 session 的替代物 |
| CommunityNode | 语义社区及摘要 | 可辅助形成主题概览，不能直接等同于任务星系 |
| 混合检索 | 语义、关键词、图关系联合查找 | 从自然问题或模板变量定位相关记忆 |

Graphiti 同时记录关系生效时间与系统创建/废止时间，适合回答“当时是什么情况”及“后来如何更正”。本设计在 Memory 和 Relation 中保留现实有效时间及记录水位；图层只作投影。

### 3.2 必须由本项目增加的能力

Graphiti 不直接提供本业务需要的用户经历账本、任务工作记忆、跨任务使用事件、星系距离与碰撞、模板变量解析、学生确认、OA 权限与审核裁决、3D 星系展示。这些都需要领域层实现，不能把仓库现有类名换名后当作功能已经具备。

Graphiti 的模型也可能自动进行实体消歧、关系失效处理。本系统不能据此让一句聊天自动废止 OA 已通过的 Memory；领域层必须保留来源域和业务确认状态，审核不直接信任模型维护的单一“最新边”。

### 3.3 JSONL 与 Graphiti 的关系

当前基线是 **Session RawEvent JSONL + Memory JSONL + Relation JSONL + WorkingContext 可更新投影**。Moyin SQLite 继续保存正式业务记录与审核状态；来源适配器把完整 RawEvent 追加到所属 Session JSONL，长期记忆由 Memory 表达。

- RawEvent 保存来源事件及适配后的必要交互；每个 Session JSONL 保存该 Session 的完整事件；Memory 保存筛选后的 semantic/episodic/procedural 记忆；Relation 保存 MemoryRelation、SessionRelatedness 和聊天 episode continuation 三种关系记录。
- WorkingContext 是每个 Session 当前状态的可更新投影，不混入长期 Memory；丢失后可按 RawEvent 水位重建。
- 向量索引与 Graphiti 可后续用作可重建检索投影，不是首期核心模型、权威数据源或上线前置条件。

原版 Graphiti 需要 Neo4j、FalkorDB 或 Neptune 等图后端，**没有原生 JSONL 文件驱动**。如果后续启用，必须从 RawEvent、Memory 和 Relation 的权威记录重建；不允许 Graphiti 的消歧或失效结果直接覆盖 Memory 状态。

首期可只实现四个核心模型、Pydantic 校验、JSONL 与可重建 WorkingContext；待检索收益、规模和延迟有实测需要后，再决定是否添加向量库或图后端。

## 4. 总体架构

```mermaid
flowchart TD
    SQL[Moyin SQLite 与业务文件] --> A[来源适配器]
    CHAT[AstrBot 聊天与绑定信息] --> A
    BEHAVIOR[用户行为序列] --> A
    A --> RAW[统一 RawEvent 封套]
    RAW --> LOG[按 sessionId 追加 Session JSONL]
    LOG --> MANIFEST[轻量用户 manifest]
    LOG --> SESSION[Session 事件读取]
    SESSION --> WC[WorkingContext 当前状态投影]
    SESSION --> ORCH[按复用价值触发 LLM + Tools]
    LOG --> TOOLS[读取来源／检索 Memory／校验提案工具]
    ORCH --> TOOLS
    TOOLS --> MEM[Memory JSONL<br/>semantic / episodic / procedural]
    TOOLS --> REL[Relation JSONL<br/>memory_relation / session_relatedness]
    MEM --> READ[本人助手／填写参考／审核证据]
    REL --> READ
    WC --> READ
    MEM -. 可选可重建索引 .-> INDEX[向量／Graphiti 读投影]
    REL -.-> INDEX
    SESSION --> UI[Session 与记忆可视化]
    WC --> UI
    REL --> UI
```

信息分为四层：

1. **经历层**：用户究竟做过什么、说过什么、收到什么结果。
2. **任务层**：这些经历属于什么任务，当前任务需要记住什么。
3. **自我事实层**：从经历中整理出的身份、关系、目标、事实和变化。
4. **服务层**：为填表、聊天、审核和图谱展示提供不同范围的答案。

同一条经历可服务多个场景，但用途不混同。OA 审核只使用有权读取的 OA 正式提交/文件，以已通过记录为主要历史依据；聊天和行为不是自动裁决学生填错的业务证据。

## 5. Session 事件账本与跨任务索引

### 5.1 来源适配、RawEvent 与存放

每个用户使用稳定 `userId` 并携带 `accountGeneration`，防止删除重建后混入旧账号经历。AstrBot 来源还必须携带采集事件当时的 `bindingId/bindingGeneration`；账号代次不能替代绑定代次。身份由服务端的 Moyin 与 AstrBot 绑定关系确定，不靠 AI 猜测姓名对应谁。各来源适配器保留原始业务存储，只转换所需事件和来源引用；不得将整库全量复制到记忆文件。

逻辑目录示意：

```text
memory/{userId}/{accountGeneration}/
  sessions/{sessionId}.jsonl        每个 Session 的完整 RawEvent 追加账本
  manifest/{YYYY-MM}.jsonl         跨 Session 的轻量事件索引／水位／hash
  memories/{YYYY-MM}.jsonl          Memory 创建／修订／替代／删除记录
  relations/{YYYY-MM}.jsonl         带 relationKind 的关系记录与修订
  working-context/{sessionId}.json  可重建的当前 Session 状态快照
  projections/                      用户状态及检索投影，可重建
```

Session JSONL 是来源适配后的完整追加账本；manifest 只保存跨 Session 查找所需的 `eventId/sessionId/sessionSeq/occurredAt/hash/source routing`，可从 Session 文件重建，不保存完整 payload，也不裁决事实。Memory 和 Relation 的修订也采用追加事件表达。WorkingContext 为频繁更新的投影，可原子替换 JSON 快照；若之后实测需要再落 SQLite 表，Redis 不是首期依赖。向量和图索引位于 projections 中，可丢弃重建。

原始接入优先复用已有认知序列、Moyin SQL 对账和 AstrBot 归档链路。当前实现将事件存为带校验的 JSON 段与索引，并非本文目标的 Session JSONL；捕获覆盖也明确为 partial。因此需要新增/收敛来源适配和 Session JSONL 账本层，不能把已有认知序列描述为完整 RawEvent Session JSONL。

### 5.2 RawEvent 一行记录什么

每行是一件可定位的来源或交互事件，例如 SQL 来源快照、用户/助手聊天轮次、附件引用、字段修改、审核状态变化或实际采用旧记忆的行为。RawEvent 保留来源记录引用和必要快照，不把整个数据库周期性复制成“新经历”，也不把每次鼠标移动都当有意义事件。

原始流追加记录，不因后来改值就重写过去。更新以新的提交、更正或撤销事件表示。文件正文可保存版本化引用与必要内容快照；只存一个指向可变数据库行的链接不足以恢复当时内容。

核心字段：

| 字段 | 含义 |
| --- | --- |
| eventId / idempotencyKey | 事件唯一身份和重试去重；不与 source record ID 混用 |
| userId / accountGeneration / binding | 所属用户及账号代次；聊天额外保存原采集绑定代次 |
| sessionSeq / occurredAt / recordedAt | Session 文件追加顺序、来源发生时间、进入账本时间 |
| eventType / actor | 事件类型及行为主体 |
| source / evidenceRefs | 来源系统、原记录 ID/版本/hash/locator 和可复核证据位置 |
| sessionId / sessionType | Session 身份与类型；未归属事件进入 `unassigned` 队列 |
| payload / payloadVersion | 按 eventType 区分结构的事件内容；不强行统一各来源字段 |
| domain / allowedUses / quality | 用途域、用途限制、覆盖状态、时间可信度及来源质量 |

所有 JSON 示例使用合成数据。对象展开形式便于阅读；实际 JSONL 中每个 RawEvent 紧凑为一行。

```json
{
  "schemaVersion": 1,
  "eventId": "ev_A_submit",
  "idempotencyKey": "moyin:submission_A1:v1:submitted",
  "subject": {"userId": "u_demo", "accountGeneration": "g1"},
  "session": {"sessionId": "S_A", "sessionType": "collection_task", "sessionSeq": 1},
  "occurredAt": "2026-11-20T01:00:00Z",
  "recordedAt": "2026-11-20T01:00:02Z",
  "timeBasis": "source",
  "source": {"system": "moyin", "recordType": "submission", "recordId": "submission_A1", "recordVersion": 1, "locator": "payload.fields"},
  "actor": {"type": "student"},
  "domain": "oa",
  "eventType": "oa.submitted",
  "payloadVersion": 1,
  "payload": {"courseName": "高等数学", "courseCode": "MATH101", "term": "2026-fall"},
  "evidenceRefs": [{"sourceId": "submission_A1", "version": 1, "locator": "payload.fields.courseCode"}],
  "quality": {"captureMode": "source_reconciliation", "historyComplete": false}
}
```

审核通过是下一条 `oa.approved` 事件，不把上述 pending 历史悄悄改成 approved。原始事件状态与“当前事实是否可用于审核”是两回事。

### 5.3 时间披露

每个 Session 文件内按 `sessionSeq` 物理追加，不因迟到事件插入并重排；展示可按 `occurredAt` 排序。某条旧经历今天才补录，必须保留今天的 `recordedAt`。跨 Session 不比较 `sessionSeq`；manifest 可提供定位，用户级时间线按发生时间和记录时间分别排序。

支持两种读取：事情在 T 时的有效状态，以及截止 T 系统已经掌握的资料。回放过去的审核，要同时限制当时可知范围；self 摘要、事实和星系位置都要用对应时间版本，不能只过滤原始事件却使用今天的总结。

## 6. Session、工作记忆与星系

### 6.1 Session 是什么

Session 是经来源适配后，按 `sessionId` 归属并追加写入其完整 JSONL 的 RawEvent 账本，有一个 WorkingContext 当前状态投影。它可以覆盖采集任务期间，也可以覆盖一个有界的 Bot 聊天 episode；例如“完成本次选课确认”是 S_A，“填写本次奖学金申请”是 S_B。若聊天因 30 分钟空闲而另开 Session，MemoryAgent 可校验它是否延续旧 episode 中的同一具体事项，并用 `session_continuation` 关系把多段 Session 组成一个可撤销的逻辑连续链。每段 JSONL 仍独立保存。Session 事件可包括用户/助手交互、附件稳定引用、表单/行为变化、审核结果及来源事件定位。事件账本完整记录交互，WorkingContext 仅保留当前任务阶段、决定、待办和必要引用。

Session 归属优先由业务任务/流程实例、AstrBot 会话上下文和用户明确选择确定。同一任务在 Moyin 与 AstrBot 间切换仍归同一 Session；一个聊天窗口可先后关联多个 Session。普通聊天无法可靠归属时可建立 `bot_chat` Session 或暂记为 unassigned，不为了让每条消息都能入某个任务而强行猜测。重新开始新的采集任务轮次可创建新 Session，并保留前序 Session 引用。

### 6.2 工作记忆保存什么

```json
{
  "sessionId": "S_B",
  "userId": "u_demo",
  "accountGeneration": "g1",
  "sessionType": "collection_task",
  "taskRef": "flow_instance_scholarship_01",
  "goal": "完成本次奖学金申请",
  "status": "active",
  "startedAt": "2026-11-20T02:00:00Z",
  "asOfSessionSeq": 105,
  "currentState": {
    "currentStep": "填写课程信息",
    "decisions": [],
    "pendingItems": ["填写课程编号"],
    "fileRefs": ["file_001"],
    "conversationRefs": ["conversation_001:turn_001"]
  },
  "updatedAt": "2026-11-20T02:05:00Z"
}
```

WorkingContext 是可重建的状态投影，不另行生成事实证据；`asOfSessionSeq` 标明它反映的 Session 文件水位。经历、助手回复、提交和文件引用仍以 RawEvent 和原业务来源为依据。若某段经历值得长期保存，另生成 `type=episodic` Memory 并引用相应 RawEvent；不必把每段交互都升级为长期 Memory。

任务结束后，WorkingContext 可压缩、归档或过期；RawEvent 依来源保留策略管理，已写入的 Memory 与 Relation 继续按各自有效期和删除规则管理。关闭 Session 不等于删除事件或长期记忆。

### 6.3 初始分裂如何与“同一个我”共存

每个 session 先形成局部事实视图和任务内关系。系统可知道两个任务提到同一个用户或同一门课程，但**共享身份不自动等于任务间有强联系**。

逻辑上区分：

- 对象投影层：对象型 Semantic Memory 可呈现“高等数学”等对象。
- Session 来源层：相似对象在不同 Session 的 Memory 保留各自来源引用；查询层可做有版本的对象消歧投影。
- Session 相关层：SessionRelatedness 根据任务目标、流程、输入输出和依据计算；相同名称/通用词不代表强相关。
- 使用联系层：只有发生跨任务采用，才形成 `memory.reference_accepted` RawEvent，并更新 SessionRelatedness 的 U。

前端可选择、可全局引用的是对象型 Semantic Memory 或 fact-category Memory。对象的 Session 来源、evidenceRefs 和 subjectMemoryId 可用于形成任务内投影；多个 Session 的 Memory 经授权消歧后可在读投影中显示为同一对象，但不新增并行可写实体主表。

因此 Graphiti 对象消歧可作为检索投影的候选，不直接合并/改写 Memory，也不能把对象相似当作 Session 碰撞。“我”由所有 Session、Memory 与 Relation 共同表达。

## 7. 自我记忆的核心数据结构

### 7.1 四个核心模型与领域投影

| 核心模型／投影 | 解决的问题 | 持久职责 |
| --- | --- | --- |
| `RawEvent` | 哪个来源在何时产生了什么事件 | 统一事件封套、用户/代次、来源与版本、Session、payload、证据及质量 |
| `Memory` | 哪些信息值得跨 Session 长期保留 | 统一 ID/type/category、类型化 content、来源、用途、状态和有效时间 |
| `MemoryRelation` | 两条长期记忆之间是什么关系 | 带 `relationKind` 的有据关系记录；同一关系流还承载 Session 相关度投影 |
| `WorkingContext` | 当前 Session 进行到哪里 | 按事件水位可重建、频繁更新的当前状态快照 |
| Session | 如何组织任务或 Bot 聊天期间的工作记忆 | 是 RawEvent 的追加账本边界，不是第五种长期 Memory 模型 |
| Universe / SelfView | 如何显示用户整体状态 | 从 RawEvent、Memory、Relation 和 WorkingContext 派生的可重建投影 |

此前使用的 Episode、Entity、Occurrence、Fact、EntityRelation、MemoryUse、GalaxyLink、VariableResolution、Conflict 是 Memory 内容形态、RawEvent 类型、Relation 子类型或查询/状态投影，不另设平行的可写权威模型。具体映射见本节后文。SelfView 中每个摘要段必须回指 RawEvent/Memory；一次低分不能直接变成“我能力差”，一次紧张不能变成永久人格标签。

```json
{
  "universeId": "universe_u_demo_g1",
  "userId": "u_demo",
  "accountGeneration": "g1",
  "sessionWatermarks": {"S_A": 202, "S_B": 105},
  "sessionScope": "all_owned_sessions",
  "entityScope": "all_owned_session_entities",
  "identityFactRefs": ["F_student_number"],
  "roleFactRefs": ["F_enrolled_student"],
  "activeSessionIds": ["S_B"],
  "goalFactRefs": ["F_scholarship_goal"],
  "experienceEpisodeRefs": ["ep_A1", "ep_B1"],
  "summaryBlocks": [{"text": "已完成选课确认，正在填写奖学金申请。", "refs": ["ep_A1", "ep_B1"]}]
}
```

此对象是一张宇宙目录：身份、角色和目标都指回事实，经历指回片段；具体值不在目录里另存一份。scope 表示可查询的完整归属范围，不要求把所有实体装入一个大 JSON 响应。各 Session 的 WorkingContext 以自己的 `asOfSessionSeq` 标记处理水位，跨 Session 查询再用 manifest 的版本化快照描述覆盖范围，避免回放时误用后来的总结。

### 7.2 Memory：三种长期记忆类型

长期记忆使用一个统一外层模型 `Memory`，通过 `type` 区分 `semantic / episodic / procedural`；`category` 是可扩充的子分类。各类型共享身份、来源、用途、状态、时间和版本字段，`content` 使用类型化结构。Entity、Fact、Episode 不再作为并行权威模型。

| type | 用途 | 首批建议 category |
|---|---|---|
| `semantic` | 相对稳定的用户背景、偏好、兴趣、能力、目标、约束及有来源的业务主张 | `profile`、`preference`、`interest`、`expertise`、`goal`、`constraint`、`fact`、`object` |
| `episodic` | 有时间和上下文的对话事件、决策、项目进展、任务完成和重要经历 | `conversation_event`、`decision`、`project_milestone`、`task_completion`、`experience` |
| `procedural` | 有证据且可复用的工作流程、交互偏好、工具使用及问题解决模式 | `workflow_preference`、`interaction_preference`、`tool_usage`、`problem_solving` |

```json
{
  "schemaVersion": 1,
  "memoryId": "mem_course_code_v1",
  "userId": "u_demo",
  "accountGeneration": "g1",
  "type": "semantic",
  "category": "fact",
  "content": {
    "subjectMemoryId": "mem_course_math_v1",
    "predicate": "course.code",
    "value": {"type": "string", "normalized": "MATH101"},
    "qualifiers": {"term": "2026-fall"},
    "selfRelation": "enrolled_course"
  },
  "sourceEventRefs": ["evt_A_submit"],
  "evidenceRefs": [{"eventId": "evt_A_submit", "locator": "payload.fields.courseCode"}],
  "domain": "oa",
  "allowedUses": ["oa_consistency", "student_assistant"],
  "sourceReviewStatus": "approved",
  "status": "confirmed",
  "validTime": {"from": null, "to": null},
  "recordedTime": {"fromStreamSeq": 105, "toStreamSeq": null},
  "revision": 1
}
```

对象型 Semantic Memory（如课程）与它的 fact-category Memory（如课程编号）仍是同一 `Memory` 模型的不同内容。`subjectMemoryId` 可指向另一条 Memory；Memory 及其属性是事实记录，图谱的实体节点和实体关系是可重建读投影，不另建可独立写入的 Entity/Fact 权威数据。学生图谱的明确基本盘是一个实体身份对应一个节点，实体与实体间有证据的关联对应连线。因此 fact-category Memory 不自动成为一个“事实节点”，而应作为实体节点属性或关系的来源证据；纯量属性不单独成为实体。Semantic 表示相对稳定或可复用的主张；Episodic 表示值得记住的特定经历；Procedural 表示可重复使用的做法。用户明说“我喜欢先看理论”可成为 semantic preference；可复用的“学习新技术先看理论再实践”需用户明示或多次有据观察，不能从一次行为推断为稳定习惯。一次事件不值得长期保留时只留 RawEvent，不必生成 Episodic Memory。

#### 图谱实体分类与节点边映射（2026-12-15 补充）

实体类型不能与 `Memory.type/category` 混用。建议实体使用版本化的 `entityKind + entityType` 两层分类，关系继续使用有证据的 `predicate`。`entityKind` 为稳定上位类，`entityType` 为具体业务对象类型。首期建议包含 person、group、organization、academic_object、project、document、concept、place、tool、event 等上位类；具体类型按本地业务逐步登记，例如 student、class_group、academic_program、course、assessment、research_project。Memory 的 `semantic/episodic/procedural` 及 `fact/preference/goal/object` 仍用于记忆记录自身分类。

节点以规范化类型、稳定身份标识和必要限定去重。名称、别名、字段内容与模型语义相似度都不能单独证明两个实体相同。没有足够分类证据时保留原始名称并标记 `unclassified`，不能强行合并。类型未知、身份不明、关系待核验都应在投影中显式保留状态。

以“24软件工程3班”为例，班级本身对应一个 `group/class_group` 节点。仅当来源字段语义或经验证的文本跨度证明“软件工程”指向专业实体时，才投影另一个 `academic_object/academic_program` 节点，并建立 `belongs_to_program` 关系。`24` 暂按班级名称中的来源文本保留；只有来源字段定义或上下文足以确定它代表届别后，才能把它规范为限定信息。此例说明分类与证据要求，不表示生产抽取已支持该拆分。

该两层分类是面向实体节点的图谱分类，不能替代现有 MemoryAgent 的 `entityType`。当前抽取 schema 只校验 `entityType` 是 slug，业务身份字典另有 course、exam、assessment、program、project 等类型。实施时需要统一类型注册表及 `taxonomyVersion`，明确旧 `entityType` 到新两层字段的迁移映射，并由同一映射服务于抽取、实体消歧、关系校验和读投影。

对象型 `semantic/category=object` 的 content 应至少表达 `entityType`、规范名候选和身份限定。不同叫法以有来源的 alias 候选附在该对象 Memory 的版本化内容中；alias 保存原始写法、规范化形式、支持它的 occurrence/evidence refs 及 `candidate/confirmed/rejected` 状态。每次 Session 的原句/字段值仍在 RawEvent 中，不被规范名覆盖。Agent 可以提“高数”可能是“高等数学”的别名，但只有直接来源提及、稳定业务 ID、权威字段映射或通过验证的消歧决策才能把 alias 标为 confirmed；纯模型生成的同义词不能变成可用于自动检索/合并的已确认 alias。

示例对象 Memory：

```json
{
  "schemaVersion": 1,
  "memoryId": "mem_course_math_2026_fall",
  "userId": "u_demo",
  "accountGeneration": "g1",
  "type": "semantic",
  "category": "object",
  "content": {
    "entityType": "course_offering",
    "canonicalName": "高等数学",
    "identityQualifiers": {"term": "2026-fall", "courseId": "course_123"},
    "aliases": [
      {
        "surfaceForm": "高数",
        "normalizedValue": "高等数学",
        "status": "confirmed",
        "evidenceRefs": [{"eventId": "evt_B", "locator": "/payload/courseName"}]
      }
    ]
  },
  "sourceEventRefs": ["evt_A", "evt_B"],
  "domain": "oa",
  "allowedUses": ["oa_consistency", "student_assistant"],
  "status": "candidate",
  "revision": 2
}
```

上述只是 Memory schema 的设计示例：alias 确认状态与整个对象 Memory 的业务 `status` 分开；结构化对象身份足够强，可以先形成语义链接提案，但 `sourceReviewStatus=approved` 只能由 Moyin 正式审核来源决定。

状态建议为 `candidate / confirmed / disputed / superseded / invalid / deleted`。来源审核状态独立保存；LLM 不能自行指定 `confirmed` 或 `approved`。比较主张时按主体、predicate、规范值、限定条件和双时间构造比较键；冲突时保留各来源，不覆盖历史。

### 7.3 Relation：MemoryRelation、SessionRelatedness 与聊天事项续接

关系共用 Relation 模块和 JSONL，以 `relationKind` 区分端点及语义，不增加第五种核心模型。MemoryRelation 连接两个 Memory；SessionRelatedness 表达两个 Session 的一般任务相关度/使用强度；聊天事项续接连接两个分段的 AstrBot Session。

| relationKind | 端点 | 表达内容 | 主要字段 |
|---|---|---|---|
| `memory_relation` | `fromMemoryId`、`toMemoryId` | 支持、补充、矛盾、替代等有来源的记忆关系 | `predicate`、`evidenceRefs`、有效时间、status、revision |
| `session_relatedness` | `fromSessionId`、`toSessionId` | Session 内容相关度 R 与实际采用强度 U 的可重算投影 | R 依据/状态、水位、U 的采用事件汇总、policyVersion、evaluatedAt |
| `session_continuation` | `fromSessionId`（新 episode）、`toSessionId`（旧 episode） | 30 分钟切分后，新 chat episode 是否延续旧 episode 中的同一具体事项；验证通过后共享一个逻辑 `continuityGroupId` | `decision`、匹配依据和反证、`evidenceRefs`、两端水位、policyVersion、status、revision |

```json
{
  "schemaVersion": 1,
  "relationId": "rel_memory_supports_v1",
  "userId": "u_demo",
  "accountGeneration": "g1",
  "relationKind": "memory_relation",
  "fromMemoryId": "mem_course_code_v1",
  "toMemoryId": "mem_course_math_v1",
  "predicate": "attribute_of",
  "evidenceRefs": [{"eventId": "evt_A_submit", "locator": "payload.fields"}],
  "status": "active",
  "revision": 1
}
```

`memory_relation` 只在关系能帮助检索、解释或处理冲突时建立，不为每对 Memory 自动连边。首期候选谓词为 `supports / elaborates / contradicts / supersedes / attribute_of / instance_of`；例如“2026 秋高等数学开课实例 `instance_of` 高等数学课程概念”。具体谓词须纳入版本化 schema；替代不删除旧 Memory，矛盾不自动裁决真假。

`session_relatedness` 沿用 §8 的 R/U 规则：R 基于 SessionGraph 中有证据的实体/关联结构，再结合目标、类型/阶段、输入输出范围和明确流程依赖；U 基于有 RawEvent 证据的真实跨 Session 采用。仅共享通用实体或同一节点引用不单独证明高度相关，也不增加 U。`session_continuation` 则是在新学生消息到达时，对 30 分钟切分前后的 chat Session 判断是否仍在处理同一件具体事项。只有指代、对象/事项身份及未完成状态等证据足够一致，才能将其加入同一个逻辑 `continuityGroupId` 并合并读取 WorkingContext；仅主题相似、提到同一课程或同一实体，最多建立一般 Session 相关度，不能自动续接。证据不足返回 ambiguous/separate，不融合。续接 relation 可撤销、可重算；所有原始 Session JSONL 与时间边界保持独立。三种 Relation 不代表事实真实性或访问权限。

### 7.4 每个 Session 如何有条件地构建长期 Memory

处理单位是当前 Session 的新增 RawEvent、来源证据和 WorkingContext。规则限定用户、Session、用途、来源资格、敏感限制和确定性字段映射；LLM 根据版本化 Memory Schema 选择是否值得长期保存。候选需有直接来源证据、对用户经历有意义，并有跨 Session 引用、追踪、核对或解释价值。没有价值时返回 `skip`，不把每条消息、每个字段和每个事件都转成 Memory。

抽取按增量触发：任务阶段性提交、重要结果、用户明确要求记忆或 Session 收束；不为普通聊天无条件调用模型，也不反复扫描完整历史。长材料按来源定位读取；模型不默认收到该用户所有历史。

**LLM + Tool 调用闭环：**

1. 后端绑定 user/account/binding generation、Session、用途、事件水位和来源权限；模型不能指定用户或扩大权限。
2. 向 LLM 提供选择准则、版本化 Schema、有限 WorkingContext/新增事件目录和受限工具；模型先判断 `skip / read_more / propose / unresolved`。
3. 按需调用 `get_session_events`、`read_evidence`，并用 `search_memories` / `get_memory_details` 查找当前用户和用途可访问的既有 Memory。
4. LLM 输出类型化 `memories[]` 和可选 `relations[]`；每个候选带 `type/category/content/sourceEventRefs/evidenceRefs/reuseRationale`。提案内 `localRef` 仅供本次候选互相引用，正式 ID 由服务端分配。
5. `validate_memory_patch` 用 Pydantic/JSON Schema 校验结构，再由后端验证证据存在、权限、版本、重复、冲突和时间，返回 `new / revise_existing / possible_duplicate / unresolved / rejected`。
6. 仅通过校验的候选可以调用 `commit_memory_patch`，按 `operationId` 幂等追加到 Memory/Relation JSONL，重新检查来源版本和预期水位。OA approved 状态只能来自正式业务审核，不能由模型生成。
7. 工具返回写入回执或拒绝原因；模型失败、来源过期或权限不足不能伪装成 `skip` 或成功。

| 工具 | 职责 |
|---|---|
| `get_session_events` | 读取当前 Session 指定水位后的事件目录和有限 WorkingContext |
| `read_evidence` | 核验权限/版本并读取精确来源片段 |
| `get_entity_taxonomy` | 返回当前签名版本的实体类型、身份规则和关系端点约束 |
| `search_memories` | 按文本、type/category、限定条件检索少量 Memory |
| `search_entities` | 按实体类型、稳定标识和限定条件查找同类型节点候选；只读，不自动归并 |
| `get_memory_details` | 重新核验权限后读取最小必要内容和来源 |
| `validate_memory_patch` | 校验候选，不确认事实；返回问题分类和校验凭据 |
| `commit_memory_patch` | 按凭据、幂等键和预期版本追加 Memory/Relation 记录 |

实体图谱接入复用现有 ToolRegistry、`memory-extraction` Skill、`validate_memory_patch` 和 `commit_memory_patch`，不建立第二套 Agent 或写入通道。分类词表由版本化宿主 taxonomy 提供，Core 从 host 获取同一版本，Python validator 执行权威校验。Skill 负责教模型如何提出实体、属性和关系候选，Tool 负责受限查询和结构化验证，host 才能根据字段映射、授权证据、身份规则及端点约束决定分类和归并状态。结构化表单路径已能把 `class_name` 的原文跨度生成班级/专业候选和 `belongs_to_program` 候选边。当前缺少可信业务目录时仍保留 Session 局部 candidate。学生端图谱读投影、事件 outbox、SessionGraph 和本人 API 已按 v1 规格落地，真实模型和隔离样本仍待验收。详细设计见 [MemoryAgent 实体图谱 Tool 与 Skill 设计](memory-agent-entity-graph-tool-skill-design-2026-12-15.md)。

抽取质量以人工标注集评估：报告三类 Memory 的 precision、重要记忆漏提率、重复率、无证据率、歧义转 unresolved 比例、工具读取量、延迟和成本。测试集必须含“无值得长期复用事件”；门槛待真实样本评估后确定。

#### 7.4.1 不同名称指向同一实体时如何对齐

跨任务实体消歧必须覆盖不同名称指向同一对象的情况，而不是仅做字符串去重。例如 Session A 写“高等数学”，Session B 写“高数”，如果学生身份相同、课程 ID 或其他独立身份依据相符且学期限定一致，就应识别为同一个对象型 semantic Memory，并把两处出现分别保留为 occurrence/evidence。对象的原始名称 `surfaceForm` 不被规范名覆盖；经过验证的“高数”可作为该对象的 alias，并保留 alias 来源。

名称相同也不一定是同一对象。对象需要明确类型和身份层级：例如“高等数学”这个课程概念与“2026 秋高等数学”这一次开课不是同一层级；同课程跨学期的开课实例应分别建对象，再用有证据的 `memory_relation` 表达 `instance_of`/相关关系（谓词须由版本化 schema 约定）。考试、活动、文件和人员也要按其自身身份字段和时间范围消歧。

消歧按以下步骤执行：

1. **硬隔离**：先按已验证 `userId + accountGeneration`、用途域及当前权限过滤候选。跨学生名称再相似也不合并。
2. **候选召回**：按实体类型、规范化名称/别名、稳定 ID、身份限定和已批准字段映射检索；可用语义检索扩大候选，但候选召回本身不构成同一实体证据。
3. **身份比较**：优先比较权威业务 ID；其次比较有来源的显式别名/更名关系；再比较完整名称与缩写/拼写/语言变体；最后核对学期、校区、所属课程/活动、时间和其他类型化属性。每个比较信号须回指来源 occurrence/evidence。
4. **区分强弱证据**：权威 ID 相等且限定兼容，或经授权的明确更名/别名映射且无反证，可形成自动链接提案；仅名称近似、模型语义相似或向量相近，最多产生待核验候选。权威稳定 ID 不同、限定互斥或可信来源明确表示不同对象时禁止合并。学生自填的课程编号等属性值不自动算权威身份键；同一对象出现属性值不一致时先保留同一对象下的冲突事实，不能仅凭异值将实体拆开。
5. **输出判定**：使用 `link_existing / create_candidate / ambiguous / unresolved`。结果包含候选 Memory ID、实体类型、匹配/反证信号、两端 evidence/session refs、水位、覆盖状态和 `policyVersion`。缺学期/校区等可能改变身份的关键限定时返回 `ambiguous`，不猜。
6. **保存别名和决策**：alias 至少含 `normalizedValue`、原始写法、证据引用、状态（candidate/confirmed/rejected）、决策版本。Agent 生成但无直接提及或权威映射支持的别名不能成为 confirmed alias。链接/拆分/撤销追加为 Memory patch 或 MemoryRelation 修订；原始 Session JSONL 不变，索引可重建。

学生确认或管理员审核不是所有强身份匹配的硬性前提，但**仅凭语义近似的低证据归并不能自动确认**。上线门槛应在标注数据上分别评估同一实体召回率、误合并率、歧义识别率；误合并损坏来源归属，自动链接阈值应优先压低误合并，并允许用户/运营纠正后追加拆分事件。

### 7.5 WorkingContext：Session 当前状态

WorkingContext 是可更新的当前 Session 状态快照，不是 RawEvent，也不是长期 Memory。字段包括 `userId/accountGeneration/sessionId/sessionType/taskRef/status/goal/currentStage/decisions/pendingItems/fileRefs/conversationRefs/asOfSessionSeq/updatedAt`。事件流仍是交互记录依据；快照带水位，可由 Session JSONL 重建。

```json
{
  "schemaVersion": 1,
  "userId": "u_demo",
  "accountGeneration": "g1",
  "sessionId": "session_task_001",
  "sessionType": "collection_task",
  "taskRef": "flow_instance_001",
  "status": "active",
  "goal": "完成本次信息采集",
  "currentStage": "填写中",
  "decisions": [],
  "pendingItems": ["补齐剩余表单字段"],
  "fileRefs": ["file_001"],
  "conversationRefs": ["conversation_001:turn_001"],
  "asOfSessionSeq": 3,
  "updatedAt": "2026-11-22T09:22:02+08:00"
}
```

### 7.6 Schema 版本与既有图概念映射

四种核心模型分别由 Pydantic v2 定义并生成 JSON Schema：RawEvent payload 按 eventType 区分；Memory 按 `type` 区分；Relation 按 `relationKind` 区分；WorkingContext 单独校验状态快照。Pydantic 校验结构；服务端仍须验证用户/绑定、来源版本、权限、冲突和幂等。每个 Session JSONL 每行是合法单行 JSON，不写行内注释；修订追加新 revision/status 记录，不覆写旧行。

| 既有图概念 | 当前核心模型中的归属 |
|---|---|
| Episode | 被选中长期保留时对应 `type=episodic` Memory；其余交互仅为 RawEvent |
| Entity / Occurrence | semantic Memory 的 object content、Session 来源和 evidenceRefs；图节点为可选读投影 |
| Fact | `type=semantic/category=fact` Memory |
| EntityRelation | `relationKind=memory_relation` |
| MemoryUse | 真实采用行为对应 RawEvent，作为 SessionRelatedness 的 U 证据 |
| GalaxyLink | `relationKind=session_relatedness` 投影；坐标为可重建 UI 状态 |
| VariableResolution | 查询服务的有来源响应；需要审计时可记 RawEvent，不成为长期 Memory |
| Conflict | Memory 的 disputed 状态、contradicts/supersedes Relation 和确认 RawEvent 组合 |
| Universe / SelfView | 从四种模型按时间水位生成的用户状态投影 |

对象型 Semantic Memory 可用于 3D 图中的节点，MemoryRelation 可用于关系边，SessionRelatedness 用于星系距离；这些都是投影，不增加独立权威存储。

## 8. 从跨任务使用到星系碰撞

### 8.1 什么才算一次有效跨 Session 采用

S_B 真正将 S_A 的 Memory 用于填写、回答或明确选择采用，才产生一条 `memory.reference_accepted` RawEvent。仅搜索到候选、自动预取、重复刷新、LLM 反复读取同一提示，都不算新的用户采用。Memory 仍是原有来源，不因被 B 使用而迁移所有权。

```json
{
  "schemaVersion": 1,
  "eventId": "evt_memory_use_A_to_B_01",
  "eventType": "memory.reference_accepted",
  "subject": {"userId": "u_demo", "accountGeneration": "g1"},
  "session": {"sessionId": "S_B", "sessionType": "collection_task", "sessionSeq": 8},
  "occurredAt": "2026-11-20T02:05:00Z",
  "recordedAt": "2026-11-20T02:05:00Z",
  "actor": {"type": "student"},
  "payload": {
    "sourceSessionId": "S_A",
    "targetSessionId": "S_B",
    "memoryRefs": ["mem_course_code"],
    "action": "accepted_filling_reference",
    "targetEventRef": "evt_B_form_updated"
  }
}
```

这条 RawEvent 是实际采用证据；Relation 的 Session 使用强度投影可按此类事件去重计算。被采用的 Memory 仍指向原始来源；B 不会把借来的值伪装成 B 新发现的独立证据。后台审核比对可另记系统事件，但不自动计为用户习惯。

采用整个对象型 Memory 时引用其 `memoryId`；采用一个主张时引用对应 fact-category Memory。只是讨论或解析但未实际采用，不记作用户使用强度。

使用变量时区分“表达已解析”和“记忆已采用”：解析结果是服务响应或可选审计 RawEvent；只有实际采用并有目标操作/用户确认事件时，才记录 `memory.reference_accepted`。同一目标操作重试不得重复增加 U。

### 8.2 任务相关度、使用强度与距离

以下为概念模型。R/U 的可执行首版公式、字段、状态门槛和最小验收例统一见 [图谱 v1 实施规格 §6](student-memory-graph-implementation-spec-2026-12-15.md#session-relatedness-v1)。本节未给精确值的概念不得作为实现者自行填入的默认值。

星系距离表达任务之间的联系，需要同时考虑“任务本身有多相关”和“最近实际上互相用了多少记忆”。这是对前版主要根据使用次数计算距离的修正：**任务相关度决定基础距离，近期实际使用在此基础上进一步拉近。** 两个量分别保存、分别更新，不能把引用次数直接命名为全部任务相关度。

任务内容相关度 R 根据以下信息形成可解释的投影：

| 依据 | 如何判断 | 例子 |
| --- | --- | --- |
| 任务目标 | 是否服务同一目标、连续目标或互补目标 | 课程学习与该课程的期末备考 |
| 任务内容和限定条件 | Session 目标、任务类型/阶段、输入输出范围和时间条件是否连续或互补 | 选课确认与同学期课程申请 |
| 材料、输入与输出 | A 的结果是否是 B 所需的材料或变量 | 选课确认留下课号，奖学金申请需要该课程信息 |
| 明确业务依赖 | 任务定义或有依据的经历是否明确 A 是 B 的前置/后续 | 实习登记是本次实习总结的前置任务 |

R 由 Session 任务定义、类型/阶段、输入输出范围、明确流程依赖和有依据的 Session 事件计算；不依赖独立 Entity 模型，也不能只比较标题或通用词。轻量模型可辅助判断，必须输出证据引用、两端投影水位、策略版本和不确定状态。姓名、账号标识、统一表格词或“已提交”等通用内容不构成强相关依据。资料不足时保留 unknown。

已知相关度用 0～1 的相对尺度表达，数值是布局信号而非客观真值；资料不足保存 unknown，采用保持分离的中性基础布局，不把 unknown 当作确定无关。任务定义、材料或限定条件有变化时重算并保留版本；纯粹长时间没访问只衰减使用强度，不凭空抹掉两任务已经成立的内容关联。高 R 可以让两个新星系相对更近，但必须保留清晰间距，不能自动碰撞或合并。

`memory.reference_accepted` RawEvent 表示一次有向的实际采用：A → B 表示 B 在 Session 中采用了 A 来源的 Memory。`session_relatedness` Relation 汇总两个方向、按时间衰减得到 U。真实采用也可作为证据重新评估 R，但不因初始相关度低阻止合法检索；同一目标操作重试不重复计数。

```json
{
  "schemaVersion": 1,
  "relationId": "rel_session_A_B_v1",
  "userId": "u_demo",
  "accountGeneration": "g1",
  "relationKind": "session_relatedness",
  "fromSessionId": "S_A",
  "toSessionId": "S_B",
  "contentRelatedness": {
    "status": "estimated",
    "score": 0.65,
    "basis": ["A 记录的本学期课程信息是 B 明确需要的填写输入"],
    "sourceRefs": ["submission_A1:/fields/course_code", "task_B:/needed_course_information"],
    "sourceWatermarks": {"S_A": 202, "S_B": 319},
    "evaluatedAt": "2026-11-20T03:00:00Z"
  },
  "directionalUses": {"A_to_B": 4, "B_to_A": 1},
  "lastUsedAt": "2026-11-20T02:05:00Z",
  "useStrengthAtEvaluation": 0.72,
  "evaluatedAt": "2026-11-20T03:00:00Z",
  "state": "colliding",
  "supportUseIds": ["use_A_to_B_01"],
  "policyVersion": "session-relatedness-v1",
  "revision": 1
}
```

示例省略其他使用记录，仅用于说明结构，0.65/0.72 不是生产参数。U 考虑近期有效复用次数、跨日持续性、采用内容是否与实际任务环节有关，并随未使用时间衰减。姓名、学号等基础变量的有效使用可正常留痕，但应降低其对任务聚合的贡献，避免所有星系被公共变量拉成一团。

在相同 U 下，R 越高，任务基础及目标距离越近；在相同 R 下，U 越高，目标距离进一步缩小。无新增复用时 U 下降，距离逐渐回到 R 对应的基础间距，因此相关任务闲置后仍可比无关任务更近。低 U 为 separated，增强中为 approaching，衰减拉远中可显示 separating，持续高 U 为 colliding/associated；仅 R 高不能碰撞，进入与退出使用不同门槛，减少反复闪动。

**新建 Session 先有距离，基础布局对齐任务相关度，再由采用事件动态改变距离。** 初始没有 `memory.reference_accepted` 就没有碰撞；长期不用恢复的是各 Session 对自己的相关度基础间距，并非所有星系恢复同一距离。在有限宇宙视图中设合理上限，不无限飞离到无法找到。Memory 投影数量变化引起星系半径变化时应保持初始可辨认间隙，不能仅因视觉拥挤判定业务碰撞。

碰撞可以表现为星系外轮廓相交或形成关联群，但两个任务仍保留独立中心、颜色、sessionId 和来源。碰撞状态依据使用强度及持续性判定，物理动画只负责平滑展示；拖拽、缩放、隐藏关系均不改变使用统计。坐标、初始布局种子等属于可重建的展示状态，不是原始事实。多个任务同时存在时由布局协调距离，不承诺每一对目标距离都能精确实现。

多个星系形成关联群后，原 sessionId、事实来源和时间线仍然保留。衰减后解除组合即可恢复分离，不需要拆解已经删除的任务数据。

**距离是任务内容相关度与近期实际使用的联合视觉表达，不是真实性的评分，也不是权限。** 星系很远的课程编号仍然可能正确；很近的两个任务仍可能存在事实冲突。相关度、使用强度和布局须按当前查看者获授权的用途域计算，不能通过距离变化泄露私人对话或不可见任务。

### 8.3 距离演化的明确计算与更新约定

通用更新机制按以下约定落地。`session-relatedness-v1` 的初始 H/C、权重、阈值及持续性条件由统一实施规格固定。参数仍须真实样本评估；HTML 中的交互演示值不能作为生产结论。

**访问强度的统计口径**：沿用 8.1 的有效跨 Session 采用。用户在 B 中实际采用 A 的 Memory，用于回答、填写或明确选择使用，才增加一次联系。仅打开图谱、点选 Memory、搜索命中、变量解析、自动预取和同一动作重传均不增加强度；系统审核比较另记日志，不自动计入用户跨 Session 习惯。

| 步骤 | 处理约定 |
| --- | --- |
| 任务新建 | 评估 R，形成相关度对应的基础间距；即使 R 高也保持分离，无引用不碰撞 |
| 任务内容变化 | 按目标、对象、材料输入输出及业务依赖重新评估 R；保留依据、任务版本和计算时间 |
| 发生采用 | 追加带唯一目标事件的 `memory.reference_accepted` RawEvent，更新 A→B 或 B→A 的统计；不迁移 Memory 来源 |
| 汇总强度 | 汇总两个方向的有效采用，近期采用贡献更大，较久的采用贡献更小；基础身份资料降低权重 |
| 时间经过 | 按当前时间衰减 U；历史使用次数不减少，任务内容未变时不因闲置而降低 R |
| 映射距离 | R 决定基础间距，U 决定进一步拉近程度；U 衰减时恢复至 R 对应的基础间距 |
| 碰撞与退出 | 强度跨过进入门槛并满足持续性条件时碰撞；低于退出门槛后恢复分离，两个门槛分开以减少抖动 |
| 前端运动 | 将当前坐标平滑移向目标坐标；展示/隐藏关系线不参与计算 |

推荐将相关度基础间距与时间衰减使用项分开，用来保证“相关任务本来更近，常用会更近，闲置仍会分开”：

```text
每次引用的当前贡献 = 引用权重 × 2^(-距该次引用的时间 / 衰减半周期 H)
使用强度 U = 1 - exp(-所有有效引用的当前贡献之和 / 饱和系数 C)
基础距离 D_base(R) = 较远分离距离 - (较远分离距离 - 相关任务的最小分离距离) × R
目标距离 = D_base(R) - (D_base(R) - 碰撞靠近距离) × U
```

H、C 均为正值；R、U 落在 0～1 之间。unknown 的 R 用中性布局策略处理，不先填一个伪确定分数。H 是单次使用贡献衰减一半所用时间，不是事实保质期。相关任务的最小分离距离仍大于两星系半径之和及可辨认间隙；碰撞靠近距离允许轮廓交叠。R 单独不能突破分离下限；仅 U 在真实引用后才能驱动碰撞。v1 的具体值按统一实施规格执行，是否适合实际业务需在隔离验收样本中校准，并以 policy version 保留变更。

**更新时机**：Session 创建、目标/材料等实质变化时更新 R；新 `memory.reference_accepted` RawEvent 入账时更新 U，必要时以新证据重新评估 R；打开宇宙、恢复页面及页面定时刷新时按当前时间重算 U。回放历史使用当时可知的 Session 资料、R 版本与采用事件，不使用今天的相关度。用户离线期间不必持续模拟坐标，但重新打开不能沿用离线前未衰减的旧 U。

**保存什么**：Session 提供目标、类型/阶段、输入输出要求和依赖的来源引用。RawEvent 保存实际采用行为。`relationKind=session_relatedness` 分别保存 contentRelatedness（状态、分数、依据及两端 sourceWatermarks）与 directionalUses、lastUsedAt、useStrengthAtEvaluation、evaluatedAt、status、supportEventRefs 和 policyVersion。基础/目标距离可作为可重建缓存，坐标是独立展示状态。R、U、事件次数及坐标分别保存，不互相冒充。

例如“选课确认 A”与“同学期高数期末备考 C”涉及同一课程，基础距离可比两个无关任务更近；“奖学金申请 B”若明确需要 A 的课程信息，也有可说明的输入依赖。B 多次采用 A 的课号后进一步靠近并可碰撞；长期不用，A/B 拉远至其相关度基础距离。两者关于课程的内容关联、事实和使用历史仍保留。多个星系由布局协调成近似距离，不承诺每一对距离在 3D 中都能精确满足，视觉碰到不能代替真实使用触发碰撞。

## 9. 全局记忆变量：表达可以自由，取值必须有依据

### 9.1 从名称相等改为含义对齐

发布者可以写：

```text
请参考 {{本学期高数课号}} 核对申请材料中的课程编号。
```

底层可能保存对象型 Semantic Memory“高等数学（2026 秋）”以及它的 `course.code` fact-category Memory。占位符不需要等于 memoryId、category 或 predicate。

对象型 Semantic Memory、fact-category Memory 及 MemoryRelation 可以按用户和用途查询。`{{本学期高数}}` 可解析为对象型 Memory 的结构化内容，`{{本学期高数课号}}` 可解析为事实 Memory 的值，`{{本学期高数的任课教师}}` 可沿有证据的 MemoryRelation 查找关联 Memory。单值要求下存在多个候选则返回 ambiguous。

“Memory 可全局查询”不表示所有角色都能读取；返回与否及能否用于审核仍由来源用途、当前权限与记忆状态控制。私人聊天 Memory 不因支持模板查询而对 OA 发布者开放。

解析路线：

1. 读出变量自然表达及发布者给出的任务语境。
2. 在当前学生、用途和时间范围内检索少量候选 Memory/Relation。
3. 由轻量模型判断变量表达对应哪个 Memory type/category/content 字段与限定条件。
4. 后端复核身份、类型、来源和当前冲突状态，返回值及 Memory/evidence 引用。
5. 当前任务真正使用后，才记录跨 session 使用关系。

这保留稳定事实键用于一致性比较，但不要求发布者提前知道或手工注册每个完全一致的名称。常用对齐结果可缓存为“表达＋任务语境 → 查询意图”，缓存语义映射而不是永久缓存某学生的值。

### 9.2 解析结果结构

```json
{
  "expression": "{{本学期高数课号}}",
  "userId": "u_demo",
  "targetSessionId": "S_B",
  "purpose": "oa_consistency",
  "resolvedIntent": {
    "memoryId": "mem_course_code_v1",
    "type": "semantic",
    "category": "fact",
    "predicate": "course.code",
    "qualifiers": {"term": "2026-fall"}
  },
  "status": "resolved",
  "value": "MATH101",
  "memoryRefs": ["mem_course_code_v1"],
  "evidenceRefs": [{"eventId": "evt_A_submit", "locator": "payload.fields.courseCode"}],
  "sourceSessionIds": ["S_A"],
  "resolvedAt": "2026-11-20T02:04:00Z"
}
```

返回状态至少包括 resolved、missing、ambiguous、conflicted、forbidden、unavailable。只有“高数课号”却查到多个学期时，要求补充上下文；轻量模型不能凭常识补出一个课程号。

模型负责对齐含义，不负责创造变量值、决定业务真伪或扩大读取权限。轻量与高效是选型目标，实际要验证结构化输出、中文同义表达、歧义识别和耗时，不能仅凭模型尺寸承诺准确率。

### 9.3 全局 KV 在新架构中的位置

全局 KV 是已确认 Semantic Memory 的便捷投影，键是稳定的“记忆语义＋限定条件”，值携带 memoryRefs、revision、有效时间和冲突状态。`{{变量}}` 是查询入口，RawEvent 与 Memory 才提供依据。

因此不再维护“占位符文本 → 一个裸字符串”的独立真值表，也不要求每个使用场景都从头扫描全量 JSONL。全局变量可以跨所有有权读取的 session 查找，不必先发生星系碰撞才能访问。

## 10. 给使用者和审核者的两条服务路线

### 10.1 填表忘记课程编号

S_A 的正式来源事件形成课程编号 Semantic Memory 并经业务审核确认 → S_B 填申请时询问“上次的高数课号” → 轻量模型对齐 Memory → 返回编号和来源 → 学生采用并追加 `memory.reference_accepted` RawEvent → 更新 SessionRelatedness 的 U。

这条路线不自动提交表单。学生可以看懂答案从哪来，也可以指出它不适用于当前学期。

### 10.2 前后描述不一致

当前提交先形成 OA RawEvent → 将自然字段/描述映射为带限定条件的 Semantic Memory 提案 → 检索同用户同用途有权读取的 Memory 和最新 OA 来源 → 明确同一主张异值则进入确认 → 学生修正当前表或提出旧值更正依据 → 沿既有审核通过后追加 RawEvent 并修订 Memory → 更新 KV 与 SelfView 投影。

例如课程编号 MATH101 与 MATHI01，确认是同一门课同一学期后属于异值；若分别属于不同校区或学期，先完善限定条件，不能仅因名称相似退回。

审核检索不以 SessionRelatedness 分数、Memory 热度或 top-K 召回代替完整检查。对已确定比较键，应覆盖全部有权读取的有效历史；覆盖不足明确标记，不能“没有搜到”就当一致。向量/图索引延迟时需核验最新业务来源，避免刚通过的事实尚未反映到 Memory 投影而漏掉。

Graphiti 自动失效、Session 相关度和模型建议，都不能替代学生确认及业务审核。存在冲突时保留原 Memory 并标注 disputed，不通过建立关系来消除不同值。

## 11. 星系展示与时间演化

沿用学生侧分层 3D 展示要求，但分层依据从静态类型聚类改为任务星系：

- **全景**：整个宇宙表示“我”，每个 Session 展示为一张由实体节点及有据关系边构成的子图，可按星系布局呈现，并显示任务名、状态、时间及 Session 子图间的 R/U 关系，不另以单一中心实体代替自我。
- **子图内部**：节点引用全局唯一的规范实体 ID，边引用 MemoryRelation；Session 局部出现、属性和证据仍分别归属原 Session。某实体出现在多个 Session 子图中时共享同一节点身份，不重复计为多个实体。
- **外来引用**通过 context 引用源节点和获授权的源边，可在目标 Session 的可视子图中高亮，全局只渲染一个节点。引用不会增加目标 Session 的本地观察、关系证据、独立支持或 R 特征。
- **节点焦点**：点击任意可见 Memory 投影后聚焦并展开其 MemoryRelation，侧栏展示 Session 来源、内容、证据、变量引用和冲突；可围绕该 Memory 继续问答。
- **演化概览**：可显示任务间使用次数、最近使用时间与强度，帮助理解距离变化；关系线只表达连接，不作为关系内容详情入口。
- **时间轴**：回放任务产生、复用靠近、碰撞成群、长期未用而分离的过程。

MemoryRelation 采用按需显示，具体交互约定如下：

1. 初始未选中 Memory，MemoryRelation 线为 0；显示 Session 星系和按类型/状态筛选的 Memory 投影。
2. 点击 Memory m，只用普通直线段连接与 m 直接相关的 MemoryRelation，不自动递归展开二跳。线段没有箭头、关系名称或悬浮关系文字；侧栏展示 Memory 自身内容、来源、Session 和冲突。
3. 点击另一个 Memory 替换上一次局部展开；点击空白、清除选择或按 Escape，关系线恢复为 0。
4. 跨 Session 采用关系可显示为无箭头虚线；底层依据是 `memory.reference_accepted` RawEvent 和 SessionRelatedness，不把展示线当作新事实。
5. 隐藏只影响渲染，不删除 Memory 或 Relation。变量解析、图查询和 OA 审核使用完整且有权读取的数据；边过多时分页或渐进加载。

前端投影应分别提供 sessionId/任务范围、Memory type/status、可见范围、邻接 Relation、跨 Session 采用与星系布局状态；默认响应可以只带概览，选中后再读取有权限的一跳 Relation。展示状态中的 selectedMemoryId、visibleRelationIds 不写回为事实或采用事件。

展示无箭头不等于底层图无方向：MemoryRelation 的端点、谓词及证据，采用 RawEvent 的来源/目标 Session 仍完整保存，继续用于变量查询、审核溯源和相关度汇总。取消的是关系内容的界面呈现，不是底层数据语义。

物理坐标是任务相关度和近期使用强度的近似布局，多组距离不一定能在三维空间精确同时满足；演化概览可区分任务相关度、使用次数及最近使用，不把像素距离当精确统计。位置变更平滑、分层加载、可减少动画，保留实体列表与来源视图；关系本身仍只画无箭头线段。

关联强度衰减影响星系布局与默认显示优先级，不删除历史、不降低事实可信度、不解除业务一致性检查。该关系图始终仅表示同一用户内部的任务联系，不生成跨学生碰撞。

## 12. 需要保留的几个边界

1. **原始数据与记忆数据分离。** SQLite、AstrBot 和行为来源各自保留权威格式；适配器写统一 RawEvent。不是每个 RawEvent 都生成长期 Memory。
2. **三类长期记忆共用一个外壳。** semantic/episodic/procedural 由 Memory.type 区分；WorkingContext 是 Session 状态投影，不是第四种长期记忆。
3. **Session JSONL 是完整事件账本。** 每个 Session 的所有 RawEvent 与 payload 保存在对应 JSONL；manifest 只做可重建索引；WorkingContext 带 `asOfSessionSeq`，不能取代事件证据。
4. **关系类型不可混淆。** memory_relation 连接 Memory；session_relatedness 连接 Session 并保存 R/U；相关度不是事实真值、权限或长期记忆类型。
5. **原始事件不等于确认记忆。** 聊天自述、正式 OA 提交和审核通过状态有不同来源资格；Memory 必须引用来源，OA 审核不能使用私人聊天作为依据。
6. **重复处理不创造证据。** 同一 RawEvent 按幂等键去重；仅真实采用事件影响 U，摘要/索引/检索不能循环写回成新来源。
7. **删除和撤权必须传播。** 当前权限覆盖历史读取；删除事件/水位使 Memory、Relation、WorkingContext、索引和缓存失效，并纳入恢复对账。
8. **派生投影不取代权威。** 向量/Graphiti/3D 图可重建；不能让索引状态或模型消歧直接覆盖 Memory/来源。

如后续采用 Graphiti，分区可按用户/账号代次和用途域组织，Session ID 可映射为 Saga/session 标识。Graphiti group_id 不能替代 Moyin 来源授权；抽取时不得默认把其他 Session 的 RawEvent/Memory 纳入当前 WorkingContext。

## 13. 从现状到新架构的实施顺序

| 阶段 | 交付重点 | 判断是否完成 |
| --- | --- | --- |
| 1. 来源适配与 RawEvent | Moyin/AstrBot/行为来源适配、统一封套、Session JSONL 与轻量 manifest、来源覆盖和 Pydantic Schema | 三类来源保留本体；事件可去重、追溯、按 Session 水位及发生/记录时间回放 |
| 2. Session 与 WorkingContext | 按 sessionId 生成 Session 流；可重建当前上下文投影 | 任务事件和聊天/文件引用有序；快照水位正确；未归属事件不猜测归类 |
| 3. 三类 Memory 与 Relation | 选择性 LLM+Tool；semantic/episodic/procedural；MemoryRelation 与 SessionRelatedness | 只保存有证据且值得复用的 Memory；Schema、权限、来源、版本校验；R/U 语义分开 |
| 4. 记忆服务和业务审核 | 有来源查询、填写参考、同键冲突确认和 OA 审核证据 | 业务事实完整校验不依赖 top-K；聊天/私人 Memory 不污染 OA 判定 |
| 5. 检索与可视化投影 | 可选向量/Graphiti、3D Session 星系、Memory 节点、按需 MemoryRelation | 投影可重建；Session 相关度只表达 R/U；界面不改变权威 Memory/Relation |

本轮不固定具体模型、图数据库品牌、碰撞阈值和前端帧率，不增加与整体设计无关的实现细节。运行原版 Graphiti 需要额外派生图后端这一事实必须在实施选型时落实；不能因本稿保留 JSONL 而省略。

建议以一个完整故事做首轮验收：**选课任务 A 留下编号 → 申请任务 B 找回编号 → 前后异值退回确认 → 审核后更新 → 多次复用使 A/B 靠近 → 停用后逐渐拉远 → 回到过去时间点仍能看到当时事实。** 再补两学生隔离、聊天不污染审核和含糊变量等反例。

## 14. 仓库参考与本轮产出边界

本稿依据以下实际代码和说明形成，不将 README 的性能描述当作本项目已验证结果：

- `graphiti/README.md`：时序事实、来源、混合检索、图后端与轻量模型结构化输出边界。
- `graphiti/graphiti_core/nodes.py`：EpisodicNode、EntityNode、SagaNode、CommunityNode。
- `graphiti/graphiti_core/edges.py`：EntityEdge 双时间字段、Episode 来源、故事顺序边。
- `graphiti/graphiti_core/graphiti.py`：add_episode、saga、previous_episode_uuids、identity_properties。
- `graphiti/graphiti_core/search/search_filters.py`：事实时间过滤。
- `moyin/backend/app/repositories/sequence_sources.py` 与 `cognitive_sequence.py`：现有业务快照对账、用户序列及校验归档。
- `moyin/integrations/astrbot_plugin_moyin/sequence_archive.py`：绑定归属的聊天归档和待传处理。

本稿早期包含独立 HTML 合成交互示意。2026-12-16 的产品代码已完成学生图谱读投影、本人 API、事件恢复、MemoryAgent taxonomy/search_entities 链路和真实数据页面接入。HTML 仍只用于演示视觉参数，不代表真实学生数据或真实模型验收。当前未接入 Graphiti 图后端，可信业务目录和真实 R/U 校准仍未完成。

交互示意见工作区 `outputs/student-self-memory-html-20261120/memory-universe.html`（相对于本仓库根目录为 `../outputs/student-self-memory-html-20261120/memory-universe.html`）。它是可直接用浏览器打开的单文件，保留用户原始 HTML 不变；旧版结构说明页也保留。示例含 3 个任务、17 个分层实体、14 条任务内语义关系，以及可模拟的跨任务采用事件。

评审顺序：初始观察星系间距和零条实体连线 → 选中实体检查一跳关系及来源/对话 → 清除后恢复零条线 → 解析 `{{本学期高数课号}}`，确认解析不增加使用 → 模拟独立采用，观察靠近与碰撞 → 推进闲置时间，观察拉远与历史保留 → 导出 JSON 查看对象引用。验证仅针对此合成交互示意，不代表生产数据接入、模型语义对齐或 OA 一致性审核已经验收。
