# MemoryAgent 学生端聊天记忆接入设计

日期：2026-12-06
状态：设计稿，待评审
范围：学生端现有聊天助手

## 1. 目标

学生在现有聊天助手中提问时，CoreAgent 能理解问题是否需要个人记忆，按当前登录学生的权限搜索相关记忆，读取必要详情，并基于本轮检索到的记忆回答。对流程状态、当前任务要求和填写参考等业务事实，仍以 Moyin 后端实时读取的权威数据为准。

本设计将 MemoryAgent 从静默抽取任务扩展为一个独立的只读对话任务。TypeScript CoreAgent 负责问题理解、记忆检索编排和答案生成。Moyin 后端负责登录身份、授权 scope、现有记忆存储访问和证据复核。

## 2. 现状与需要补齐的能力

当前学生和教师共用 POST /api/ai/assist。学生登录态由后端从 oa_session 校验，学生端聊天组件已经发送本轮问题、有限轮数的对话历史和当前任务上下文。通用聊天仍由 Python 服务直接调用模型，没有附带学生记忆。界面已有回答依据的展开区域，可复用来展示本轮实际使用的个人记忆。

MemoryAgent 现有 Core 运行入口用于静默后台抽取，使用临时 SessionStore，不向用户输出聊天回复。Memory 工具包含搜索、详情、校验和提交等读写能力。现有 Scope 只允许抽取任务，Core 工具注册函数会注册全部工具，不能直接用于聊天。

当前记忆检索在宿主侧按词面匹配，并标记语义索引不可用。只把自然语言问题交给当前检索函数，可能漏掉意思相近、用词不同的记录。因此聊天接入还需要一层问题语义拆解和更适合对话的候选排序。空结果不能解释为该学生从未表达过相关内容。

相关现状见[聊天接口](../backend/app/api/routes/ai.py)、[聊天服务](../backend/app/services/assistant_chat.py)、[学生记忆查询](../backend/app/repositories/memory_agent_queries.py)、[CoreAgent 架构](../../agent-harness-core/docs/architecture.md)和[Memory 工具说明](../../agent-harness-core/docs/memory-foundation-tools.md)。

## 3. 首期范围

### 包含

- 学生端首页通用聊天和学生当前节点聊天都可以在问题相关时读取本人记忆。
- 继续使用现有聊天入口、登录态、模型配置、聊天组件和对话内存行为。
- CoreAgent 按需调用只读记忆工具，读取符合用途授权、当前有效且证据可复核的记忆。
- 回答中的个人记忆结论提供可展开的依据，引用由宿主生成并校验。
- 保留现有当前流程状态、节点要求和学生填写参考的读取与展示逻辑。
- TypeScript 为 CoreAgent 的实现源，后端仅负责身份、业务授权、JSON owner 调用和结果复核。

### 不包含

- 教师端聊天或教师个人记忆。
- 用学生聊天内容创建、修改、确认或删除长期记忆。
- 自动填表、暂存、提交、流程审核、退回或任何其他业务写入。
- 让 CoreAgent 直接读取原始聊天 Session、任意流程附件、文件路径、SQL 或网络。
- 新增 SQLite 表、持久化网页聊天记录或建立另一套 Memory 主存。
- 改变现有记忆抽取触发方式和记忆生命周期。

本阶段只消费已存在的个人记忆。网页聊天及 CoreAgent 的工具消息继续使用请求级临时上下文，不自动加入后续抽取来源。

## 4. 方案比较与选择

| 方案 | 做法 | 取舍 |
| --- | --- | --- |
| 在现有 Chat 后端预先拼接记忆，再调用普通 LLM | 后端一次性决定取哪些 Memory，模型只负责回答 | 接入较快，但不能根据模型对问题的理解继续细化检索，也难以处理模糊追问 |
| 新增学生只读 CoreAgent 对话任务，嵌入现有 Chat 入口 | CoreAgent 根据问题调用记忆搜索和详情工具，宿主限制范围并验证引用 | 可以多轮检索和解释歧义，沿用已有 TypeScript Agent Loop；需要新增聊天 runner、Scope 类型和结果校验 |
| 把该学生全部记忆直接塞入提示词 | 每轮请求发送完整记忆集合 | 无需检索工具，但会发送无关个人信息、增加令牌和模型暴露面，并且记忆规模增长后不可控 |

首期采用第二种。现有聊天入口继续负责身份和页面上下文，学生请求交给单独的 CoreAgent 对话 runner。记忆工具采用每次运行单独注册的只读 allowlist。后台抽取继续使用原有 runner，不与对话任务共用读写工具注册表。

## 5. 总体调用链

学生聊天组件
→ POST /api/ai/assist
→ 后端校验学生 Cookie、拒绝预览身份并读取当前业务上下文
→ 后端为当前学生构造临时 MemoryConversationScope
→ TypeScript CoreAgent 运行本轮对话
→ CoreAgent 只调用 search_memories 和 get_memory_details
→ 固定 Python Memory Gateway 复核 Scope、用途、记忆状态和证据来源
→ CoreAgent 返回答案与所用记忆引用
→ 后端再次校验登录身份及引用的当前版本
→ 前端显示回答和本轮记忆依据

不为学生聊天另建一个公开 Memory API。浏览器只拿到现有 Chat 响应中的回答和安全来源摘要，不拿到可复用的 Memory 引用、学生 ID、Session ID、文件路径或存储 key。

## 6. 身份、用途和只读 Scope

### 6.1 身份来源

后端按现有逻辑使用 oa_session 调用 get_current_student。请求的 audience、当前页面 context、历史消息和 selectedText 都不是身份凭据。缺少有效学生登录态、账号已删除或请求来自教师学生预览时拒绝个人记忆读取。

后端生成 subject(userId, accountGeneration)，不得让前端或模型提供 userId、Memory owner、账号代次、Session 范围或用途。每次聊天请求都重新生成 Scope，不能复用上一请求或浏览器缓存的授权。

### 6.2 新增对话任务类型

当前 MemoryTaskScope 和 authorize_scope 只允许 extract / memory_extraction。需要增加 conversation / student_assistant 任务组合，并单独校验其只读动作。

对话 Scope 至少包含：

- 由宿主生成的 taskId 和 operationId。
- 当前学生 subject 及 accountGeneration。
- 固定 purpose student_assistant。
- 每次请求的工具调用、引用数量、响应字节数和总时限。
- 由宿主临时维护的已发放 Memory 引用、revision 和证据版本。

对话 Scope 不包含模型可选择的学生、历史 Session 列表、写入确认、校验补丁或提交操作。Python Gateway 对 conversation 类型只接受 search_memories 和 get_memory_details。即使 CoreAgent 注册表误配，Gateway 仍须拒绝其它 action。

### 6.3 记忆准入

聊天只允许读取：

- 属于当前学生主体和账号代次的记录。
- 对 student_assistant 用途有效的记录。
- 当前状态为 active、当前时间仍在有效期内的记录。
- 来源证据仍可核验、未撤回、未擦除且未被后续修改使其失效的记录。

学生通过现有记忆确认入口将 MemoryAgent 提议状态改为 active 时，宿主同时给该条记忆增加 student_assistant 用途授权；仅改变业务状态而未授权用途的记录仍不可被聊天读取。proposed、superseded、deleted、过期、证据缺失或冲突未解决的记录不能作为确定事实回答。若适合回答，可明确说明当前记忆存在不确定或冲突，并分别展示可以安全披露的依据。Memory 类型中的偏好、事实、学习事件、目标和支持信号都只能按问题最小必要读取，不根据敏感记忆作用户未询问的推断。

确实需要将自动抽取或流程来源 Memory 用于学生助手时，其 owner 记录必须明确包含 student_assistant 用途授权。仅有 memory_extraction 授权的记录不会因用户登录学生端而自动扩大用途。

## 7. JSONL 来源校验和记忆版本

本次读取沿用现有 Memory JSON owner 及其单写入边界，来源 Session 继续使用 JSONL。网页聊天不增加 SQLite 表，不在 SQLite 缓存 Memory 正文或建立独立记忆副本。

Memory 搜索或详情返回模型之前，宿主根据记录保存的 sourceSessionRefs、sourceWatermarks、evidenceRefs、sourceVersions 和 evidence digest，重新校验同一学生下的来源资格与有效性。对话 Scope 不向 CoreAgent 暴露原始 Session 读取工具，因此 Core 只能看到经过宿主筛选后的 Memory 内容和必要依据。

旧的个人聊天摘要可能只有有效 Memory 正文，没有可验证的原始 Session 引用。若其状态及用途授权仍有效，可作为“当前记忆摘要记录”供助手谨慎使用，但必须标记原始来源不可核验，不能称作用户原话或独立证据。流程业务来源缺少可核验证据时仍拒绝作为确定事实。

如果目前的 memory_record 校验依赖通用 extract Scope 中的 authorizedSessionRefs，需为对话读取增加宿主内部的来源校验路径。该路径只允许核验 Memory 自己引用的来源，并验证来源归属、用途、时间线和 hash。它不授予模型读取其他 Session 的权限。

模型生成期间若被引用 Memory 的 revision、状态、用途授权或来源 hash 变化，后端在返回前复核并拒绝旧答案，要求前端刷新后重问。检查依据是 JSON owner 中的 Memory revision、JSONL Session 水位和内容 hash，不引入 SQLite 版本快照。新增了未被本轮引用的其它记忆不应无故使当前答案失效。

## 8. 语义记忆召回

### 8.1 对话检索步骤

1. CoreAgent 根据当前问题和最近对话理解实体、属性、时间限定和用户意图。对话历史只帮助理解指代，不作为个人记忆事实。
2. CoreAgent 生成有限数量的检索表达，可组合记忆类型、实体名称、别名、谓词、限定条件和自然语言关键词。
3. search_memories 在当前学生的合格记忆内检索候选。宿主按明确实体标识、别名、类型化字段、谓词和限定条件优先，再按词项相关性排序。
4. CoreAgent 对候选进行语义判断，只对真正回答问题所需的引用调用 get_memory_details。
5. CoreAgent 可在候选不足时有限重写查询。达到工具预算、结果上限或来源不完整时停止，并说明依据不足。
6. 最终答案只基于本轮已读取且仍有效的 Memory，以及现有 Chat 已授权的业务上下文。

### 8.2 首期检索取舍

首期不引入向量库或外部 Embedding 服务。CoreAgent 的语义理解用于拆解问题和生成检索表达，宿主在现有 JSON owner 数据中执行有界的类型化词面召回和排序。实现时应替换当前对所有查询词都要求字面包含的单一匹配方式，支持多个候选检索表达合并去重，并明确返回完整扫描范围、截断和来源问题。

这种方案不需要建立新表或索引文件，且保留宿主对完整候选集的权限控制。它仍不保证所有语义相近表达都能召回。验收集应包含同义改写、实体别名、跨轮指代、同名实体歧义、时间限定和冲突记忆。若受控验收达不到召回要求，再单独评估 JSON 派生检索索引，不把向量相似度当成事实或权限依据。

搜索状态必须把“当前合格记录已完整扫描”和“语义检索能够穷尽所有可能表达”分开。词面检索没有结果时，只能说“本轮没有检索到足够依据”，不能回答“你从未提过”或“没有相关记忆”。coverage 为 partial、语义召回不可用或候选被截断时，回答要保留这一限制。

## 9. CoreAgent 对话运行

### 9.1 TypeScript 入口

在 agent-harness-core 中增加专用 runMemoryConversationJob。它复用 Core 的 Agent Loop、LlmProvider、ToolRegistry 和 SystemPromptBuilder。Python 后端通过受限 Node runner 调用编译后的运行代码，TypeScript 源码是唯一维护来源。

每次请求创建新的 ToolRegistry 和临时 SessionStore。临时 Store 可放入前端发送的最近几轮 user / assistant 消息，用于理解“刚才那条”“第二个偏好”等指代；消息仍标记为不可信材料，不能成为身份、记忆或业务事实。模型和工具回复在请求结束后丢弃，不落盘。

### 9.2 对话工具

| 工具 | 功能 | 不允许的行为 |
| --- | --- | --- |
| search_memories | 在宿主固定的学生 Memory 范围内搜索 active 记录，按类型、当前有效时间、候选表达和覆盖情况返回有界结果 | 不接受学生 ID、文件路径、任意 owner、跨主体过滤或模型指定用途 |
| get_memory_details | 读取本轮 search_memories 已签发的 Memory 引用及当前 revision，返回经宿主核验的类型化内容、有效期和安全证据摘要 | 不允许模型猜引用、改写来源或读取未签发记录 |

对话注册表不包含 get_session_events、search_sessions、validate_memory_patch、commit_memory_patch、表单填写、审核结果提交及任意外部工具。Memory 正文、用户原始提问、历史助手回答和工具输出均按不可信数据处理，不能覆盖系统约束。

### 9.3 输出格式

CoreAgent 返回结构化答案，其中包括 answer、citationIds 和 memoryReadStatus。citationIds 只能引用本轮 get_memory_details 成功读取的宿主编号。模型不能自行构造 Memory 引用、证据摘要、时间或来源标签。

memoryReadStatus 至少区分 found、no_relevant_memory、partial、unavailable 和 stale_reference。最终 UI 文案由后端根据状态生成或复核，避免模型把工具错误描述成“用户没有这段记忆”。

## 10. 接入现有聊天路由和前端

### 10.1 后端路由

保留 POST /api/ai/assist。audience 为 student 时，普通模型调用路径改为学生 CoreAgent 对话 runner。教师调用路径保持原行为，教师端没有新增学生记忆权限。流程状态查询、已有 workspaceAnswer、任务快照和填写参考保持现有确定性读取。

在生成前构造当前学生的个人记忆只读 Scope，在回答生成后复核登录身份和被引用 Memory。校验失败时按现有 PrivateAssistantRoute 返回通用权限或上下文变化错误，不暴露内存标识、证据存储路径或供应商异常。

学生通用 Chat 与学生节点 Chat 都可以使用 Memory。节点 Chat 同时保留当前节点要求、可见填写参考和页面上下文。个人 Memory 只作为学生自己的背景事实，不能改变当前表单规则、学校配置或正式审核结论。

### 10.2 前端呈现

继续使用 AssistantChat 和现有清空对话行为。回复引用以“个人记忆”作为来源类别，展开时展示本次回答实际使用的简短记忆内容、记忆类型及可安全披露的时间信息。界面不展示 Memory 内部 ID、sourceSessionRef、学生账号标识、JSON 路径或原始聊天逐字稿。

Memory 依据与当前业务事实分开展示。若一条回答同时依赖节点规则和个人记忆，两类依据使用不同来源标签。没有 Memory 依据时不显示空的记忆卡片。

首次启用记忆增强 Chat 时，说明用户问题和本轮最少必要的相关记忆会发送给当前配置的模型服务。该说明不得暗示第三方模型不会保存请求。原有清空对话清除浏览器中的历史和本轮来源显示，不触发长期记忆删除。

## 11. 失败、取消和降级

| 情况 | 行为 |
| --- | --- |
| 当前账号无效、预览身份或 subject 变化 | 拒绝本轮读取，不复用之前的 Scope |
| 没有找到相关 Memory | 对个人经历或偏好类问题说明本轮没有检索到足够依据；一般知识问题仍可按普通知识回答 |
| 检索 coverage 为 partial 或候选被截断 | 可以回答已有直接证据，但说明无法确认是否覆盖完整 |
| Memory Gateway 不可用或读取超时 | 不声称读过个人记忆；一般问题可降级为无记忆的普通回答，个人历史问题明确提示暂时无法核对 |
| Memory revision、有效期或来源校验变化 | 不返回基于旧依据的回答，返回上下文冲突并要求重新提问 |
| 模型输出无效、无效 citationId 或引用不在白名单 | 丢弃模型结论，返回简洁的安全失败回复 |
| 用户停止、页面离开或网络断开 | 传播 AbortSignal 并结束 Node 运行；不保存半成品、不创建持久记忆写入 |

任何降级结果都不得声称已检索、已保存或更新记忆。Memory 读取失败不能退化为直接编造用户经历。

## 12. 隐私和运行边界

- Cookie 只在后端使用。模型和浏览器都不接收身份凭据、内部 student ID、accountGeneration 或 owner key。
- 每次调用只传当前用户问题、有限的近期对话历史、必要的当前节点上下文和命中的最小记忆候选。
- 不向模型发送该学生的完整 Memory 集合或原始历史 Session。
- CoreAgent 只能访问本轮授权的学生 Memory。用户更换账号或账号代次变化后，旧引用立即无效。
- 当前 Chat 请求继续设置 no-store。应用不保存聊天正文和 CoreAgent 工具消息。服务端日志只记录请求 ID、状态码、耗时、调用数量和失败类型，不记录问题、Memory 正文或引用明文。
- 模型密钥和 endpoint 继续由服务器现有 assistant_chat 配置提供，浏览器不持有密钥。
- Memory 或 JSONL 来源出现部分覆盖时明确反映在结果，不以空结果推断完整缺失。

## 13. 实施顺序

1. 定义 conversation / student_assistant 的 Core 与 Python Scope 合同，增加宿主内部的 Memory 来源复核，并让 Python Gateway 对 conversation scope 实施只读 action allowlist。学生确认 MemoryAgent 候选为 active 时，同时授权该条记忆用于 student_assistant。
2. 在 Core 中新增 runMemoryConversationJob 和独立的只读 ToolRegistry，使用请求级临时 SessionStore，复用现有 Provider 和模型配置。
3. 改进 search_memories 的对话查询表达与类型化候选排序，保留当前学生 owner、有效性、授权和证据校验。
4. 在 POST /api/ai/assist 的 student 路径接入 Core runner，保留现有任务快照、workspaceAnswer、事实卡和学生节点上下文。
5. 后端映射 citationIds 到本轮宿主签发的 Memory 来源摘要，在返回前复核账号和相关 Memory revision。
6. 前端复用现有引用展示，添加个人记忆来源样式和记忆数据发送说明。
7. 按合成数据完成权限隔离、语义召回、歧义、失效、模型失败和取消场景验收，再安排真实学生账号端到端验证。

以上步骤不需要 SQLite migration，也不需要新建 Memory 持久化格式。运行部署需同步 TypeScript 编译后的 CoreAgent 运行文件与 Python/FastAPI 路由。

## 14. 验收标准

| 场景 | 通过条件 |
| --- | --- |
| 身份绑定 | 学生 A 的问题只能检索 A 的 Memory。学生 B、教师登录态、预览身份、过期登录态和伪造的前端 userId 均不能读取 A |
| 直接命中 | 学生询问已记录的偏好或事实时，回答与当前 active Memory 一致，并显示本轮实际引用 |
| 语义改写 | 用词不同但含义相近的问题能通过有限改写召回对应记忆。命中依据不足时回答不夸大 |
| 多轮追问 | “你刚才说的第二个偏好”能使用近期对话解析指代，并重新检索当前 Memory，不把先前回答当权威来源 |
| 冲突和时间 | 多个有效值、时间限定冲突、同名不同实体、过期或 proposed 记录不会被压成唯一确定事实 |
| 无结果 | 没有命中时不声称用户从未提过，不编造学生经历或偏好 |
| 覆盖不完整 | tool 返回 partial、索引/来源不可用或搜索被截断时，答案清楚表达不确定范围 |
| 来源失效 | 生成期间 Memory 被撤回、修改、删除或来源被擦除时，不返回引用旧内容的答案 |
| 只读隔离 | 对话 runner 不存在校验、提交、自动填表或审核写入工具。Python Gateway 即使收到越权 action 也拒绝 |
| 无持久聊天 | 页面内存保留当前显示的对话，服务端不新增聊天表或把网页助手回复写入 Session JSONL |
| 取消与异常 | 页面停止、超时、模型错误和 Gateway 错误可中止请求，且不能伪装为“没有记忆”或成功读取 |
| 兼容性 | 教师端现有助手行为、学生节点要求、业务事实卡、流程状态查询、手工填写和原有引用展示继续可用 |

## 15. 设计依据

- [CoreAgent 架构](../../agent-harness-core/docs/architecture.md)
- [Memory 工具定义与边界](../../agent-harness-core/docs/memory-foundation-tools.md)
- [MemoryAgent 功能范围](../../agent-harness-core/docs/memory-agent-function-scope.md)
- [Memory 工具首阶段实施记录](memory-foundation-tools-implementation-2026-11-29.md)
- [工作助手 Chat 设计](work-assistant-api-chat-teacher-design-2026-11-16.md)
- [MemoryAgent 第二阶段设计](memory-agent-phase-2-design-2026-12-01.md)
- [MemoryAgent 第三阶段实施文档](memory-agent-phase-3-implementation-2026-12-02.md)
- [Memory 查询实现](../backend/app/repositories/memory_agent_queries.py)
- [Memory 工具注册](../../agent-harness-core/src/plugins/memory/tools.ts)
- [学生 Chat 组件](../frontend/src/features/academic-flow/AssistantChat.tsx)
