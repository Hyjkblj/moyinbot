# 学生记忆图谱 v1 实施规格与验收边界

日期为 2026-12-16。状态为代码实现已覆盖 P0/P1、P2 读投影初版，真实模型和隔离样本尚未验收。

本文件收敛以下设计稿的字段、节点归属和关联语义，形成 v1 工程实施的统一约束。

- [我的记忆图谱接入准备与实施顺序](student-memory-graph-dataflow-preparation-2026-12-15.md)
- [MemoryAgent 实体图谱抽取 Tool 与 Skill 设计](memory-agent-entity-graph-tool-skill-design-2026-12-15.md)
- [学生自我记忆与任务星系整体架构](student-self-memory-galaxy-architecture-2026-11-20.md)

如果三个既有文档的字段或措辞和本规格冲突，以本规格定义的 v1 读模型、统计口径和状态语义为准。MemoryAgent 写入遵守 Tool/Skill 设计中的 host validator、事务回执和 taxonomy 规则。本文不代表对应代码、taxonomy 注册表或真实事件已经存在。

本次评估的结论是原有文档尚不足以支持无歧义实施。主要缺口是逐类型身份门槛、候选可见性、Session 成员与引用的区别、候选详情接口、跨存储快照、R/U 可重放规则，以及示例与状态的相互一致性。下文补齐这些设计约定。设计完整性、代码正确性、真实数据覆盖和视觉效果分别验收，文档不能保证“完美实现”。

## 1. v1 可交付范围

v1 必须能够从真实授权来源构造可追溯的实体及关系投影，展示各 Session 的局部子图、节点身份状态、关系状态、来源证据、Memory 流动和跨 Session 实际采用。每个合格实体出现为节点，每条有依据的实体关联出现为边。纯量事实显示为实体属性或证据，不生成事实节点。

v1 不把模型置信度、支持来源数量或画布距离解释为事实真值。关系详情显示 predicate、确认状态及证据支持范围。首期 Session R/U 输出带版本的数值摘要。图形位置仅表达稳定实体球面分布，不编码 R/U 分值。

验收分为三层。

1. **基础图谱与流动**需要真实事件、Session 子图、节点/边、来源详情、正式采用次数和分页快照一致。P0/P1 完成后方可宣称。
2. **关联度计算**执行本文件第 6 节的可重复规则，显示 policy version 和 coverage。需要真实样本评估之后才能把分数称为经过校准的业务相关度。
3. **关联度参数校准**涵盖 R/U 权重、衰减和状态进入/退出阈值。学生图谱与登录页共用同一球体 renderer，视觉复核另验证节点/边状态显示、筛选稳定性及交互。未完成样本评估时，不得将默认参数描述为已验证规律，也不得用球面坐标代表相关度分数。

## 2. 统一概念和字段

| 概念 | 唯一含义 | v1 字段/约束 |
|---|---|---|
| Memory record | 经现有 owner 保存的一条记忆记录 | `memoryRef`、`memoryRevision`、既有外层 `memoryType`、typed `content.category`、status、evidence refs |
| 实体节点 | 对实体 Memory 的图谱投影，不是一条属性事实 | typed content.category 为 `entity` 且身份可确认时使用 `entityRef`。Session 局部身份候选使用 `candidateRef` |
| 实体属性 | 实体相关的 fact Memory 或可验证字段主张 | `subjectEntityRef`/`subjectCandidateRef`、predicate/value/qualifiers、evidence refs。host 已验证的 fact-to-entity 映射可返回 `graphNodeRefs`。不单独成为节点 |
| 实体关联 | 两个实体节点间的 MemoryRelation 投影 | canonical 两端为 `fromEntityRef/toEntityRef`。局部候选端使用 `fromCandidateRef/toCandidateRef`。保存 predicate、状态、证据 |
| SessionGraph | 某 Session 的实体出现、该 Session 支持的关系及上下文引用投影 | `entityRefs`、`candidateRefs`、`relationRefs`、`contextRefs`、水位和 coverage |
| SessionRelatedness | 两个 Session 间由内容关联与实际复用形成的高层关联 | 独立于 MemoryRelation。不能绘成实体边 |

`memoryType` 沿用目前 `fact/preference/learning_event/goal/support_signal`。内部 typed content 的 `category=entity/fact` 决定是否为实体 Memory 或属性主张。v1 可见节点不得由 `category=fact` 直接创建。非图 source anchor（如 `moyin_form_submission`）留作事实主体和来源追溯，不作为学生语义节点，也不计入节点统计。

各状态维度分别表达下列含义。

| 状态维度 | 值 | 说明 |
|---|---|---|
| `classificationStatus` | `confirmed`、`candidate`、`unclassified` | 类别是否有字段语义或受信来源结构支持 |
| `identityStatus` | `confirmed`、`candidate`、`ambiguous`、`unresolved` | 来源实体是否能安全链接到规范实体 |
| `memoryStatus` | owner 原有 `proposed/active/superseded/deleted` 等 | 记忆生命周期，不由图谱改写 |
| `relationStatus` | `candidate`、`confirmed`、`rejected`、`invalidated` | predicate 关联证据及状态 |
| `coverage` | `complete`、`partial`、`unavailable` | 本次授权来源投影覆盖质量 |

`classified` 不作为合法状态。身份 `confirmed` 只代表实体身份键/权威映射充分，不等于 Memory 已审核或可填写。`proposed` entity Memory 可以成为身份已确认的规范实体，但页面仍展示其 Memory 生命周期状态。未确认身份的对象只成为 Session 局部 candidate node，不进入全局 canonical entity count。

## 3. 节点、关系及计数规则

### 实体节点

- 一份规范身份对应一个 `entityRef`，不同 Session 共享该 ID。ID 只由 host 根据 [Tool/Skill 规格](memory-agent-entity-graph-tool-skill-design-2026-12-15.md) 的类型专属身份规则生成。
- 缺少类型要求的身份信息、身份限定冲突或查询覆盖不足时，宿主为来源 occurrence 生成 `candidateRef`。候选不跨 Session 自动合并，可以被其他 Session 作为只读 context 引用。分类确定不自动确认身份。
- 若类型本身无法分类，记录在活动/待核验摘要并保留证据。不创建假类型的实体节点。
- 规范实体 count 按 snapshot 内去重后的 `entityRef` 计数。候选 count 按不同 `candidateRef` 计数。属性、Memory 数、来源数及 context reference 均不增加实体 count。

### 边

- 一条边必须有两个不同实体端点、taxonomy 注册的 predicate 和 host 验证的来源证据。只在相同来源文本中同时出现、单纯共享某实体、相似度高或模型 confidence 高，均不能生成 confirmed 边。
- 来源字段的显式语义映射可以证明关系提案合理，并允许作为 candidate edge 展示。班级名拆出的 `major_name` 不构成学校/学籍系统对班级隶属专业的权威确认。
- 新 MemoryRelation 当前写入状态为 `proposed`，v1 一律投影为 `candidate`。本版不提供关系确认 API，也不返回 `confirmed` entity relation。`confirmed` 保留给后续接入可审计的权威关系来源及审核回执时使用。SessionRelatedness 是独立计算出的投影关系，其 R/U 状态不等于确认的实体关系。
- 同一 `from/to/predicate/identityQualifiers` 按关系身份键合并为一条边。必要关系限定以 taxonomy 为准，新来源追加支持集。v1 新边有有效支持即为 candidate，全部支持失效则退出当前图谱并在授权历史标 invalidated。v1 没有 rejected/confirmed 的写入口，读取时保留这些枚举以兼容后续版本，不依据来源数量提升状态。
- 每条边固定返回 `supportSummary`，包括 `distinctEvidenceCount`、`distinctSourceEventCount`、`distinctSessionCount`、`lastSupportedAt`。证据去重键是 subject generation、来源 Session、source record ID/revision、locator、code point span 和内容 hash 的规范摘要。重新签发 token、重跑作业或换 operation ID 不增加证据数。source event 按事件 ID 去重，session 按 Session ID 去重。均只统计本人有权看到且当前有效的来源。lastSupportedAt 使用有效支持的业务发生时间最大值，无可信业务时间时返回 null 并标 partial。支持计数表示证据覆盖度。

v1 的实体关联“程度”不输出无依据的单一 confidence score。界面通过 predicate/方向、candidate 或 confirmed 状态、支持来源覆盖度和节点局部度数（相邻有效边数）表达关联。若后续需要标量强度，必须另出版本化定义，不能拿 `distinctSessionCount` 或视觉线宽冒充关联概率。

节点详情的关联度拆成 `confirmedNeighborCount`、`candidateNeighborCount` 和 `candidateEdgeCount`。neighbor count 对相同邻居实体/候选去重，即使两节点有多个 predicate 也只算一个邻居。`candidateEdgeCount` 分开显示尚未确认的关系条数。v1 现无确认流程，所以 confirmed counts 通常为 0。关系支持数不得合并为“强度分”。

### Session 子图成员

`SessionGraph` 区分本地出现与外来引用。

- `entityRefs` 只含有该 Session 自己的有效 RawEvent/Memory 支持的规范实体。
- `candidateRefs` 只含由该 Session 自己来源观察到、但尚无法全局归一的实体 occurrence。
- `relationRefs` 只含至少一份有效关联证据属于该 Session 的实体关系。某条规范边可以被多个 SessionGraph 引用，但每个 Session 的证据分别统计。
- `contextRefs` 记录该 Session 通过 `memory.prefill_applied` 或 `memory.reference_accepted` 引用到的 Memory/源实体，并附事件 ID、来源 Session 和用途。它用于展示“借用/采用”，不构成该 Session 的实体观察、属性证据、边支持或独立 Memory 支持。
- 仅发生预填或采用的目标 Session 可以没有本地 `entityRefs/candidateRefs/relationRefs`。它的可视子图仍可通过 `contextRefs.nodeRefs/relationRefs` 引用源节点和源边。源候选仍使用来源 Session 的 candidateRef，不生成目标候选或跨 Session 身份合并。只有宿主已有可验证 fact-to-entity 映射时才返回节点引用，不能由前端根据相同文本猜测。
- 一个 Session 内只被提及、无关系证据的实体是孤立节点。禁止布局算法补边。

SessionGraph envelope 固定含 `sessionRef`、`entityRefs`、`candidateRefs`、`relationRefs`、`contextRefs`、`sessionWatermark`、`coverage`、`taxonomyVersion` 和 `projectionRevision`。

每个 context 项固定含 `contextRef`、`memoryRef`、`memoryRevision`、`sourceSessionRef`、`eventRefs`、`useKind=prefill|accepted`、`nodeRefs`、`relationRefs`、`countsAsEntityOccurrence=false`、`countsAsEntityEvidence=false`。`nodeRefs` 的元素为 `{"kind":"entity","entityRef":"..."}` 或 `{"kind":"candidateEntity","candidateRef":"..."}`。无已证映射时两个引用数组为空。每个有效的 source/target/Memory revision 组合只生成一个 context，accepted 替代同一组合的 prefill 状态，eventRefs 保留沿袭。

全局画布按 entityRef/candidateRef 各创建一个渲染对象，Session 成员和 context 是对该对象的引用。选中目标 Session 可以高亮源节点并显示“外来引用”，不创建第二个独立节点。单独打开 Session 页面可以渲染其可视子图，但全局实体计数与来源始终不变。所有引用都须在同一 snapshot 内可解析，端点尚未分页加载时保留边记录等待解析。

## 4. Read API v1 固定 shape

既有 dataflow 文档中的本人授权、no-store、签名 cursor 和 snapshot 规则继续有效。通用 envelope 使用以下结构。

```json
{
  "schemaVersion": 1,
  "snapshotId": "opaque-snapshot",
  "asOf": "2026-12-15T00:00:00Z",
  "taxonomyVersion": "entity-taxonomy-v1",
  "coverage": {"status": "complete", "sources": []},
  "stats": {},
  "data": {},
  "nextCursor": null
}
```

`GET /api/student/memory/graph` 中 `stats` 固定包含 `sessionCount`、`entityCount`、`candidateEntityCount`、`relationCount`、`candidateRelationCount`、`contextReferenceCount`。`relationCount` 只数当前状态为 confirmed 的实体关系边，`candidateRelationCount` 数 candidate 边。各 Session 摘要使用同一计数定义，并含状态、水位和 coverage。

`GET /api/student/memory/sessions/{sessionRef}/graph` 的分页 `items` 使用以下 tagged union。

```json
[
{"kind":"entity","entityRef":"opaque-entity","entityKind":"group","entityType":"class_group","label":"示例班级","classificationStatus":"confirmed","identityStatus":"confirmed","memoryStatus":"proposed","sourceSessionRefs":["session-a"],"evidenceRefs":["event-a"]}
,{"kind":"candidateEntity","candidateRef":"opaque-session-candidate","entityKind":"academic_object","entityType":"academic_program","label":"示例专业","classificationStatus":"confirmed","identityStatus":"candidate","memoryStatus":"proposed","sourceSessionRefs":["session-a"],"evidenceRefs":["event-a"]}
,{"kind":"relation","relationRef":"opaque-relation","fromEntityRef":"opaque-entity","toCandidateRef":"opaque-session-candidate","predicate":"belongs_to_program","identityQualifiers":{},"relationStatus":"candidate","sourceSessionRefs":["session-a"],"evidenceRefs":["event-a"],"supportSummary":{"distinctEvidenceCount":1,"distinctSourceEventCount":1,"distinctSessionCount":1,"lastSupportedAt":"2026-12-15T00:00:00Z"}}
]
```

候选边端点两个只能各取一个对应的 `from/toEntityRef` 或 `from/toCandidateRef` 字段。真实 API 可用 `sourceSessionRefs` 摘要已授权来源，不返回跨权限原文。详情请求返回经授权的原文片段和 locator。列表 endpoint 使用不透明 evidence ref。

### 路由、详情与分页

下表路径均以 `/api/student/memory` 开头。除首次 `/graph` 外都必须传 `snapshotId`。详情请求的可选 `memoryRevision` 只能选择同一 snapshot 授权的 revision，默认读取 snapshot 对应版本。

| 路径后缀 | `data` 必需字段 | 分页规则 |
|---|---|---|
| `/graph` | `sessions[]`、`sessionRelations[]` | 同一序列先按 sessionRef 返回所有 Session，再按 relationRef 返回关联，分配到两数组。一个 cursor 只推进这条序列，总页长为两数组长度之和 |
| `/sessions/{sessionRef}/graph` | `sessionGraph`、`items[]` | 先本地 entity/candidate，再本地 relation，再 context 引用的节点/边，按 kind/ref 排序并去重。同一 snapshot 的 sessionGraph envelope 各页相同 |
| `/sessions/{sessionRef}` | `session`、`sessionGraph`、`activitySummary` | 单对象。summary 含 lastEventAt 和有效 eventCount，不复制完整活动 |
| `/activity` | `items[]` | `(recordedAt,eventRef)` 降序，可按 sessionRef 过滤 |
| `/entities/{entityRef}` | `node`、`attributes[]`、`evidenceRefs[]`、`neighborSummary` | attributes 按 attributeRef 分页，每页重复同一 node 和 summary |
| `/candidates/{candidateRef}` | 与实体详情相同，node.kind 为 candidateEntity | 同上。仅在来源 Session 可授权，或通过目标 Session 的合法 context 可授权时读取，不能通过 ref 扩大范围 |
| `/entities/{entityRef}/relations` | `items[]` | 按 relationRef 分页，只含有效一跳关系，不递归 |
| `/candidates/{candidateRef}/relations` | `items[]` | 同上。context 仅授权其明确引用的关系，不附带开放源候选的全部邻域 |
| `/relations/{relationRef}` | `relation` | 单对象，实体关系详情，不接收 SessionRelatedness ID |
| `/memories/{memoryRef}` | `memory`、`attributes[]`、`evidenceRefs[]` | 按 attributeRef 分页，供 context 来源解析。memory 含 memoryRef/memoryRevision/memoryType/contentCategory/memoryStatus/eligibility/graphNodeRefs，不授予新的填写资格 |
| `/evidence/{evidenceRef}` | `evidence` | 单对象，含 sourceSessionRef、sourceEventRef、sourceRevision、locator、span/unit、excerpt 和可选业务入口。技术路径和鉴权 token 不返回 |

每页 `limit` 默认 100、最大 200，详情的可分页数组也遵守此限制。Session summary 使用 entityCount、candidateEntityCount、relationCount、candidateRelationCount、contextReferenceCount 这五项计数，口径沿用 overview，额外固定含 sessionRef、sessionType、displayName、status、sessionWatermark 和 coverage。有效本地节点与 context 共用的节点在 items 中只返回一次，成员身份从 sessionGraph 判断。全局 stats 也不重复计 context 节点。

节点详情 `attributes[]` 的每项固定含 attributeRef、memoryRef/revision、predicate、value、qualifiers、status 和 evidenceRefs，未知值不用空字符串填充。neighborSummary 固定含 confirmedNeighborCount、candidateNeighborCount、candidateEdgeCount，仅统计当前请求授权的一跳。活动摘要每项含 eventRef、eventType、sessionRef、occurredAt、recordedAt、actor、status、memoryRefs、sourceSessionRefs、target、evidenceRefs 和 countsAsAcceptedUse，无该项内容的数组返回空数组、对象返回 null。eventRef 是对持久 eventId 的不透明读引用。

SessionRelatedness 对同一无序 Session 对只返回一个对象，from/toSessionRef 按稳定 ref 排序。`directionalUseCount.sourceToTarget/targetToSource` 按该顺序解释，实际采用方向从事件读出，不因排序颠倒。必需字段为 relationRef、fromSessionRef、toSessionRef、contentRelatedness、directionalUseCount、acceptedUseCount、useStrength、policyVersion、supportEventRefs、evaluatedAt、coverage 和 layoutState。

contentRelatedness 固定含 status、score、components、evidenceRefs 和 coverage。components 固定含 entityOverlap、relationOverlap、declaredDependency，其中 v1 的 relationOverlap 为 null。两个方向有效采用组数之和等于 acceptedUseCount。useStrength 为 `[0,1]` 的 U，U coverage unavailable 时为 null，partial 时只代表已知下界。layoutState 枚举 separated/approaching/associated/colliding/unknown。policyVersion 统一放在 SessionRelatedness 顶层，两个示例不得另用 usePolicyVersion 或 useStrengthAtEvaluation。

不存在或无权访问的 ref 均返回 404 resource_not_found，不透露来源是否存在。未登录返回 401 authentication_required，非正常学生会话返回 403 self_access_required。错误 envelope 和成功响应都禁止缓存。

完整合成响应、目标 context 展示和两 Session 共享一个规范节点的独立身份场景见 [API 示例](examples/student-memory-graph-response-v1.json)。示例中的 hostTrustedIdentity 仅作输入说明，不属于公开 API 字段。

### 一致快照

- 首个 overview 请求建立 snapshot，后续 SessionGraph、详情、activity 和 relations 查询必须携带同一签名 `snapshotId`。
- Cursor 绑定本人账号代次、路径、筛选、taxonomy hash、snapshot 和上一页位置。相同 cursor 重放得到相同页。不得静默跨 snapshot 续页。
- owner、SQL、Session JSONL 不能取得共同原子版本时，返回 `coverage=partial` 并指出可公开的来源质量码。统计只代表该 snapshot 已证明的范围，不把 partial 当 complete。
- 来源失效、权限变化、账号代次改变或 taxonomy revision 变化使 snapshot 失效，返回 `409 snapshot_refresh_required`。客户端丢弃旧数据并重新载入。
- 同一页面一次渲染不能混入不同 snapshot 的统计和边端点。更换学生身份立即清空本地缓存。
- `coverage=complete` 只在本人授权内 Memory/Relation owner、支持集、所统计 Session 水位、相关 SQL 提交/填写沿袭和 taxonomy snapshot 均已对齐时返回。任何必需来源缺失、延迟或版本不匹配即为 partial。coverage 同时提供 overview 和逐 Session 状态，不能用整体 complete 掩盖局部缺口。

## 5. 证据、幂等和显示语义

`evidenceSpans` 均使用宿主签发的 `sourceEvidenceRef`，并用 Unicode code point 半开跨度 `[start,end)`。JS/Python 对 token 的学生代次、Session、源事件/文件 revision、locator、watermark、hash 和范围进行复核。活动引用、candidateRef、entityRef、relationRef 均由 host 产生。读取 API 不触发抽取或模型调用。

关系重复提交时按 taxonomy 规定的方向性及身份键幂等合并。相同 owner operation 重试必须返回同一 receipt，不重复加实体、边、支持来源或活动。源事件撤销、Memory 删除、账号重置或允许用途收窄后，同一投影链路同步失效节点/边支持、context references、来源详情、统计与 cursor。原始审计保留在原授权域，不经图谱缓存复活。

UI 不用线宽表示业务强度。首版建议候选边用虚线、确认边用实线，`supportSummary` 以文字或详情呈现，视觉样式须有图例和低动态选项。关系方向与 predicate 在详情中显示，画布默认不加箭头或关系文字。节点/边选择只展开一跳，不写入业务记录。实际采用事件连接源/目标 Session 的是跨 Session 高层连线，实体 MemoryRelation 不能替代它。

<a id="session-relatedness-v1"></a>

## 6. Session 关联度 R/U policy v1

实体边的证据覆盖与 Session 之间内容相关度分别计算。以下权重、衰减和状态阈值是本次设计补入的初始默认值，尚无真实数据校准结果。它们支持确定性实现与必要校验，不能作为已验证的业务结论。任何参数改变都递增 policyVersion，旧 snapshot 继续绑定原版本。

### R 内容相关度

`session-relatedness-v1` 只使用双方本地来源中身份确认的 canonical entity 和业务系统明确声明的任务依赖。候选、context 引用、标题相似、模型 confidence 不参与 R。

- `entityOverlap` 为双方 eligible entityRef 集合的加权 Jaccard。类型权重由 taxonomy 登记，v1 的 student/teacher 为 0，其余登记类型为 1。交集和并集分别按实体身份去重后求权重和，任一集合为空或加权并集权重为 0 时，此分量为 0，禁止执行 0/0。
- `declaredDependency` 为双方存在有效明确前置/输入依赖时取 1，否则取 0。流程定义读取失败与“已读定义且无依赖”分别处理。
- v1 无实体关系确认入口，因此 `relationOverlap=null`，不把 candidate edge 纳入计算，也不为不可用分量预留虚假权重。后续可在新 policy 中引入确认关系结构。
- 双方必要输入 coverage 完整时，`R = 0.8 * entityOverlap + 0.2 * declaredDependency`，status 为 estimated。完整数据且没有共同特征时为 0。
- 必要输入、taxonomy 或依赖定义覆盖不足时，status 为 unknown，score 为 null，缺失分量为 null。`contentRelatedness.coverage` 独立说明 R 输入质量，不用图谱记录 coverage 代替它。
- coverage complete 只说明数据已完整读取，不代表候选身份已确认。两个只有候选的完整子图且无明确依赖，按该规则返回 R=0。这是首版特征受限的结果，界面须注明“基于已确认身份”，不能解释成所有语义均不相关。

R 不随使用频率衰减，输入水位、taxonomy 或依赖 revision 改变时重算，结果带分项和 evidenceRefs。

### U 实际使用强度

采用事件由正式提交记录中仍保留、来源有效且最终字段/单元格值 hash 匹配的记忆引用产生。提交成功即具备计入条件，后续最终审核尚未完成并不阻止计入。被拒绝、撤回或被新 attempt 替代后，该旧提交不再贡献当前 U。查看、搜索、预填、草稿、仅文本相同但来源沿袭已丢失的修改均不计入。

1. 单条沿袭按 subject generation、submissionAttemptRef、memoryRef/revision 和目标 locator 去重。
2. 每条沿袭只归属其回执记录的有效 originSessionRef，不按 Memory 的多个支持 Session 分摊或多计。origin 无法证明时不计 U，coverage 降为 partial。
3. 按 `(sourceSessionRef,targetSessionRef,submissionAttemptRef)` 合并为采用组。同组多个字段或同一 Memory 重复引用只算一个组，同组不同 Memory 去重后取权重算术平均。
4. 权重在同一个 policy 注册。entity Memory 的 student/teacher 为 0.25，其余登记类型为 1。fact Memory 按 predicate 映射，student_name/student_id/teacher_name/teacher_id 为 0.25，class_name/major_name/grade_name/class_index 为 1。未知 predicate 或其他 category 默认 0.25，并返回 weightBasis=default，不由模型或前端猜类型。后续扩充映射须递增 policy。
5. 两个方向的有效组共同构成这对 Session 的 U，directionalUseCount 分别统计。source 与 target 相同不形成跨 Session 采用。

以 UTC 评估时刻 t、业务发生时刻 t_i 和去重组的 eventWeight_i 计算。

```text
contribution_i = eventWeight_i * 2 ^ (-(t - t_i) / H)
U = 1 - exp(-sum(contribution_i) / C)
H = 30 days
C = 2
```

只纳入发生时间已知且不晚于 t 的有效组。未来或未知业务时间保留为质量问题，不能补成当前时间。返回 useStrength 时保留至少 6 位小数，示例展示可四舍五入。若采用事件 coverage partial，数值为已知事件的下界，layoutState=unknown。unavailable 时 useStrength=null。不能因漏读记录宣称分离或零次采用。

### 状态与确定性重放

P 表示最近 30 日有至少 3 个有效采用组，且覆盖至少 2 个不同 UTC 日期。按下列优先顺序计算，命中一条即停止。

| 顺序 | 条件 | 新状态 |
|---|---|---|
| 1 | U coverage 不完整 | unknown |
| 2 | P 且 U >= 0.60，或 P 且上一可信状态为 colliding 且 U >= 0.45 | colliding |
| 3 | U >= 0.60，或上一可信状态为 associated/colliding 且 U >= 0.55 | associated |
| 4 | U >= 0.25，或上一可信状态为 approaching/associated/colliding 且 U >= 0.20 | approaching |
| 5 | 其他完整输入 | separated |

初次无历史状态时从 separated 起算。`colliding` 仅是 v1 状态枚举中的高采用状态，不表示球体发生空间碰撞。失去 P 后不再保留该状态，并按后续条件降级。这样进入和退出门槛无不可达分支，U=0 一定回到 separated。

状态是可重建投影。按持久事件的 recordedAt/eventRef 顺序及每日 UTC 00:00 的衰减检查点重放，最后在响应 evaluatedAt 计算一次。任意页面轮询的中间状态不写回为新的权威检查点，不让访问频率改变滞回结果。迟到事件、撤销和覆盖修复从受影响检查点重放，历史 snapshot 保留其原水位，不用未来信息覆盖过去。policyVersion 变化从 separated 重新评估，不沿用另一版本的状态。

### 与登录页一致的球体呈现

学生端和登录页共用 `BrandGraph` 及 `useGraph` Canvas 3D 渲染、球面布局、相机、光晕、标签、节点和连线 renderer。学生端传入本人授权的图谱数据，不调用登录页演示节点生成和增长流程。实体类型决定稳定类别色与球面聚簇；稳定实体引用生成稳定球面位置，筛选 Session 不改变同一实体的身份或类别。所有 Session 的同一规范实体或候选只绘制一个节点。

本地 Session 成员、context 引用和来源由接口投影决定。Session 筛选只改变当前可见的真实节点/边集合，不复制跨 Session 共享节点。候选身份通过共享节点 renderer 的虚线外环提示，候选关系通过共享 link renderer 的虚线提示。实体关系默认随登录页图谱的交互方式仅在选中节点时突出一跳关系。

Session R/U、`layoutState` 和 accepted-use 统计作为带 coverage 的业务摘要呈现，不映射成第二组 Session 球体、椭圆边界、节点坐标、球体间距或碰撞动画。旧 `layoutState` 枚举为 v1 wire contract 的状态字段，界面以文字解释，不把名称当作真实空间布局。视觉位置仅表达实体类别聚簇与稳定球面分布，不充当相关度分值，也不反向推导实体关系或采用事件。

### 最小验收例

1. 两个完整且无共享 canonical 特征/依赖的 Session 返回 R=0，必要输入缺失返回 unknown。
2. 相同非通用 canonical 实体提高 R，只有 student/teacher 身份相同不提高 R，context 和 candidate 均不提高 R。
3. relationOverlap 在 v1 为 null，不把候选边当作确认结构计分。
4. 搜索、预填、草稿、同 attempt 重试不增加采用组。一次正式提交的有效沿袭只产生对应 source/target 的一个组。
5. 多 Memory 的组权重可按登记映射复算，同一 Memory 多字段不放大权重。多支持 Session 不产生多份采用。
6. 普通信息单组刚发生时 U=1-exp(-1/2)，约为 0.393469，进入 approaching。单组即使重复请求也不能进入高采用状态。
7. 跨 2 日的 3 组普通信息且 U>=0.60 时进入 colliding wire state。撤销或衰减后的每条降级路径都符合有序规则。
8. 相同水位、policy、evaluatedAt 重放结果一致，快照刷新不会随机重排节点。

## 7. 从规格到实施的阻塞项及退出条件

### 实施前须锁定

1. 建立真实 taxonomy registry 文件和哈希，逐 type 填齐权威 ID 来源、required qualifier、谓词端点、泛型 `relatednessWeight` 和通用身份标记。
2. 给 JS Core 与 Python owner 增加相同的结构/evidence 校验。不允许 JS-only 校验。确认现有 SQLite/JSON owner 的事务、回执和 backfill 对候选/identity key/relation support 的兼容迁移。
3. 落地本人接口读取快照、coverage 与候选/规范实体 union，严格验证多存储权限、账号代次、cursor 失效。
4. 活动/outbox 覆盖填入、最终提交、Memory commit、来源撤回。明确数据库提交成功而 RawEvent 延迟时的恢复流程。
5. 使两个现有合成示例通过 JSON 解析及本文件的语义校验。统一字段拼写和状态枚举。

v1 的边界为本人只读图谱、真实采用流和可重放 R/U，未包含候选实体确认、合并、拆分或 alias 确认界面/API。taxonomy 已提供稳定权威 ID 时可由宿主规范归并。其他来源出现的 `candidateRef` 保持 Session 局部、只读待核验，不能因“用户以后可能确认”而预留隐式接口或自动合并。若产品需要本人纠错/确认，必须在单独阶段定义操作权限、来源审阅、并发 revision、不可变决策回执和撤销/拆分行为。

### 迁移、发布与回滚

- 首次上线先 dry-run，按学生代次和来源水位形成迁移清单，区分可证明的 canonical、局部 candidate、source_anchor 和 legacy_unclassified。旧 entity key 不能因名称相同直接升级为新身份。
- 有可信 ID 的旧实体建立旧 ref 到规范 ref 的版本化映射，保留原 ref 的可解析性。同一原始记录不得仅因 taxonomy 升级增加节点。缺少原始跨度的旧数据标 coverage partial，不能补造证据或静默当新抽取结果。
- 迁移批次使用独立 operation ID、base revision 和 receipt，可中断续跑并核对数量/hash。只补建已存在的提交与来源沿袭，禁止重提业务、发通知或运行无关模型。
- SQL/outbox 的最小 DDL、实际 owner 索引名和受影响文件在 P0.1 编码计划中登记。先迁移读旧兼容与恢复路径，再开启事件生产，最后开放本人 UI。它们是落地时的工程清单，不能作为任意改变本规格语义的入口。
- 失败回滚先关闭新 UI/采集开关，保留已提交业务和不可变回执，再退回兼容读投影。不能通过删除真实提交、来源或新事件“回滚”。owner/SQL 新增字段采用可回读升级，旧消费者忽略不了的新结构必须由 schema version 拦截。
- 验收记录至少保存版本、隔离样本范围、source watermarks、统计核对、模型是否实际调用和已知未验收项，不以合成示例代替真实链路。

### 最小产品验收

- 源 Session 生成的班级和专业候选使用原文 span。没有可信 institution/class/program IDs 时各自保持 Session 局部身份，专业边保持 candidate，不做跨 Session 合并。
- 带权威 ID 的同实体跨 Session 共享 `entityRef`。同名而身份限定冲突返回两个节点或 ambiguous，不覆盖已有实体。
- 目标仅发生复用的 Session 通过 context 引用源节点/源边，并显示采用事件和 SessionRelatedness，不新增实体 occurrence、属性 Memory 或边证据。全局不复制节点。
- 任何关系都能回溯到各支持源。每 Session 关系支持分开归属。去掉来源后 coverage、candidate/confirmed 状态、计数及 snapshot 一致更新。
- 专门验收权限隔离、账号代次、来源撤销、跨存储 partial、cursor 稳定与 owner 未知提交恢复。
- 真实 MemoryAgent 抽取需在隔离学生/流程中验证。合成 JSON 和静态 schema 测试不能替代模型/完整运行时验收。

完成本规格仅代表设计决策足以进入分阶段开发。还需真实样本校准 Session 相关度系数和视觉效果，再宣称预期动态图谱已完全验收。

## 2026-12-16 实施记录

已完成以下工程落点。

- P0.1 基础契约已扩展到生产作业 scope。新增 `search_entities` 只读 Tool，并在 Core TypeScript、运行时 JavaScript、Python gateway/owner 和现有 MemoryAgent Tool 注册链路中使用同一 taxonomy 身份字段校验。查询结果只能作为候选引用，不能确认身份。
- Memory 图谱读投影已落地到 `memory_graph_projection.py`，从本人授权的 Memory、MemoryRelation、Session JSONL、SQL outbox 和提交沿袭重建 SessionGraph。投影覆盖节点、候选、属性、关系、context、活动、来源 span、SessionRelatedness 和 accepted-use 状态。
- 学生只读接口已注册，覆盖 overview、SessionGraph、Session 详情、活动、实体/候选详情、关系、Memory 和证据详情。overview 首次签发带账号代次绑定的 snapshot，后续资源需要同一 snapshot。详情数组和关系列表支持 limit/cursor。响应统一 no-store，未登录请求返回 401。
- 填入、替换、正式提交和 Memory revision 的 SQL/owner outbox 已接入。正式采用只有当前提交 attempt、最终值或文件哈希、Memory revision、单一来源 Session 和有效权限均匹配时才计入 U。待同步或来源不完整时显示 partial/unknown，不冒充成功。
- 学生端 `StudentMemory.tsx` 已移除演示数据调用，使用真实接口加载 Session 子图、稳定实体/候选 ID、实体关系、Session R/U、活动和来源详情。球体与登录页共用 `BrandGraph` 数据模式、稳定实体布局和共享 renderer；R/U 保留为业务摘要，不驱动第二套 Session 球体布局。

本轮定向验证通过 Python 图谱投影/实体契约/Session/outbox 相关 40 项、Core Memory Tool/Job 相关 47 项、Core typecheck、前端生产构建和 Python 语法检查。前后端开发服务已按 `bash deploy/run_dev.sh` 运行，`/api/health` 为 200，图谱接口已出现在 OpenAPI，匿名图谱请求返回 401。

仍未完成的验收边界只有三类。第一，尚未接入可信业务目录，因此稳定 ID 仍由后续宿主适配器提供，当前真实实体保持 candidate。第二，R/U 参数尚未用隔离真实样本校准。第三，尚未调用真实模型或真实学生账号完成端到端验收，不能把当前结果表述为真实 MemoryAgent 模型链路已通过。历史补建、聊天渠道扩展和教师/本人候选确认仍属于 P2 或规格明确的后续范围。

## 8. 本次文档校验记录

2026-12-15 的文档静态校验仍有效。2026-12-16 补充了代码级定向验证和本地服务边界检查。文档示例、合成数据和定向 fixture 不被当作真实模型数据。真实 MemoryAgent、真实学生权限、多账号隔离和浏览器视觉仍需隔离环境验收。
