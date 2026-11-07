# AstrBot 长期记忆、人格与主动学习助手能力评估与目标设计

评估日期：2026-11-04  
设计修订：2026-11-05  
评估对象：本地 `AstrBot` 仓库（版本 4.29.3，HEAD `bf95022e9`）、Moyin 后端与 `astrbot_plugin_moyin`、企业微信通知链路。  
评估目的：核对以下四项尚未完成的目标，并把长期记忆、人格变化、主动沟通和学生状态服务收敛为可实施的最终目标设计。

目标描述：

1. 让 Moyin AI 助手成为具备 agentic chat、自动长期记忆、基础角色和按个人演化的互动风格的学生助手，结合 Moyin 数据形成“一生一档”的学业、认知、心理长期跟踪。
2. 根据 Moyin 提交时间序列预估学生学业进展。
3. 主动发现需要联系的学生，及时提醒学业材料采集。
4. 针对长期拖欠材料的学生做认知心理学相关的行为定量评估。

## 2026-11-05 目标修订：自动记忆与个人互动人格

用户不需要发送“记住”或保存指令。启用个人记忆后，系统应在正常聊天结束后自动整理偏好、自述事实、目标、约定和学习事件，完成去重、更正、合并及有效期维护；显式命令仅保留为查看、更正、删除等管理入口。明确自述和偏好可自动形成有效记忆，证据不足的推测保留为候选，等待后续上下文验证，不要求学生逐条确认，也不把助手自己的猜测写成学生事实。

个人互动人格需要在长期记忆之上持续更新：结合近期对话、相关历史记忆、之前的互动风格和学生反馈，定期反思哪些表达得到回应、哪些造成抵触，再缓慢调整温暖度、直接程度、主动程度和解释方式。每次调整保存来源证据、前后版本和原因；单次逾期或一句气话主要影响短期状态，不应立即改写长期风格。职责、业务权限和基础角色边界仍由配置与 Moyin 决定。

目标处理流程为：正常聊天 → 后台抽取与记忆维护 → 按学生持久化 → 定期反思并更新互动风格 → 下轮按需检索。足够多的上下文提供变化依据，但仅扩大上下文窗口不能保证持续演化；还需要持久的风格记录、更新机制以及跨会话与重启后的连续性验证。这是可实现的助手行为能力，尚不能据此声称具备真实情绪或经验证的心理判断。

代码复用以现有审查结果为基础：Persistent Memory 的 `on_llm_response`、`should_capture` 和相似度去重提供自动采集基础；其现有触发词过滤不等同于完整语义抽取。Angel Memory 的 `core/deepmind.py` 已有按轮数/空闲时间触发反思和记忆维护动作的机制，可继续复用其设计，并在许可证允许的方式下接入代码。不得直接共用其全局 SoulState 或公共记忆范围；所有候选和更新都必须绑定当前学生，经过 Moyin 的校验和持久化接口。

Angel 的 `core/soul/soul_state.py` 中，`reflect` 根据本轮反思更新情绪轴，`resonate` 让召回记忆按强度加权影响当前情绪，已有惯性与回归机制，可作为“历史记忆影响当前表达”的复用基础。但原状态只存在内存中，且 DeepMind 使用插件级单例，不能据此声称长期个人演化已经完成。其记忆合并实现还允许跨 scope 删除源记忆，接入前必须收紧学生边界。

**实现状态：自动记忆、记忆参与情绪反思、持久个人互动风格已接入代码，并通过离线工程验证。** Moyin 插件在正常私聊回复后异步整理记忆，无需保存指令；直接复用 Persistent Memory 的轻量采集筛选/分类代码，结合 AstrBot 当前模型进行语义提炼，不把触发词当作唯一入口。后台返回的记忆动作、情绪及风格候选经签名 API 在事务内检查用户原话、绑定代次、记忆版本和个人状态版本后生效。现有四张主表继续使用，新增个人风格、有限对话缓冲和反思审计；风格至少六个新轮次、三个不同原话证据，每维单次最多变化0.05。专业心理能力和真实长期人格一致性仍未验证。

具体接口、启停方式和运行限制见 [自动陪伴能力说明](automatic-student-companion.md)，实现与验证记录见 [本轮记录](superpowers/2026-11-05-automatic-companion-memory.md)。

**心理知识进展（2026-11-06）：** 保留复用 AstrBot 原生知识库的审核检索；按产品要求移除 Web 自评、人工支持队列及其专用数据表。知识卡仍为草稿，需专业审核后开放；没有获得临床有效性或专业评估能力的验证。数据边界、启用及清理部署步骤见 [心理知识说明](psychology-support.md)。

## 结论先行

AstrBot 适合作为消息接入和 Agent 编排层，已经提供 Persona、会话历史、上下文压缩、知识库 RAG、插件/MCP、LLM 钩子和实验性定时任务。它没有内置可以直接交付的“学生一生一档”长期记忆、学业预测、主动材料监控或心理行为评估产品。

当前最稳妥的边界是：

```text
个人微信 / QQ / 企业微信
        ↓
AstrBot：接收消息、Persona、模型调用、工具编排、表达策略、投递适配
        ↓ 受签名保护的 Moyin API
Moyin：学生身份、权限、流程、提交、截止时间、审核、通知事实、分析快照
        ↓
数据库 / Outbox / 分析任务 / 审计
```

Moyin 继续作为学生身份、业务事实和权限的唯一来源。AstrBot 不直接读取 Moyin SQLite，也不让模型根据姓名、昵称或对话内容选择 `student_id`。

截至本次审查，四项目标的状态如下：

| 目标 | 当前状态 | 能力判断 | 必须补齐 |
|---|---|---|---|
| Agentic chat、稳定角色与个人互动风格 | 已接入按个人持久化的风格、反思及业务上下文 | 离线工程链路通过，需真实对话评测 | 风格一致性、工具权限审计和多副本运行验证 |
| 长期记忆与一生一档 | 四张原主表继续作为权威数据，已增加自动记忆及反思接口；向量索引仍为可选派生层 | 正常私聊自动整理已实现，需长期运行验证 | 真实模型抽取/纠错准确性、召回质量及迁移演练 |
| 提交时间序列学业进展预测 | 已有冻结快照、规则完成时间估计与离线评估工具；未训练预测模型 | 先收集真实成熟标签，再校准 | 真实历史样本、分组误差与校准后的概率 |
| 主动发现学生并提醒材料 | 事件和 Outbox 底座已有；策略和真实送达仍不完整 | 业务通知可实现；个人微信长期可达性不能默认保证 | 频控、免打扰、退订、失败补偿、投递验收 |
| 长期拖欠行为定量评估 | 已实现学习流程风险分层和教师复核；不含心理量表 | 可做可解释的学习流程遵从度风险，不可直接做心理诊断 | 时间外验证、同意和公平性审查 |
| 心理知识检索 | 保留原生 RAG 审核门控、来源与内容哈希校验；Web 自评和人工队列已移除 | 工程链路可验证；正式内容尚未开放 | 知识专业审核、真实检索与对话质量验收 |

“可实现”表示存在合理的工程路径，不表示当前代码已完成，也不表示可以对学生或学校承诺成功率。

## 审查范围和证据口径

本次以本地代码、仓库文档和已有实现为主要证据，并参考 AstrBot 官方文档链接。插件市场的宣传语、星标、单次演示和模型自报准确率不作为验收证据。除特别标注外，以下结论是代码和静态文档审查，不是生产压力测试或真实学生试验。

关键版本事实：

- `AstrBot/pyproject.toml` 声明版本为 `4.29.3`，项目许可证为 `AGPL-3.0-or-later`。
- 当前仓库已有 `moyin/docs/astrbot-student-companion-research.md`、`moyin/docs/third-party-astrbot-plugin-evaluation.md` 等调研；本文件把其中结论收敛到未完成目标和下一步决策。
- 用户已确认企业微信主动群聊和私聊方向；本次重点评估它能否承载可靠的学生级主动通知，以及还缺少哪些生产条件。

## AstrBot 原生能力能覆盖什么

### Agent、Persona 和工具权限

AstrBot 的 Persona 持久化 `system_prompt`、开场对话和工具列表，可以为“学校学习助手”定义稳定职责、表达风格和工具范围。自定义规则可以按 UMO 为会话选择 Persona、模型、插件和知识库。

这适合做一个稳定的学校助手人格，不能直接做出每个学生自动演化的人格。UMO 是平台实例、消息类型和会话标识，不是 Moyin 的 `accountId`；一个学生也可能有多个平台入口、多个会话或发生解绑换绑。因此，Persona 选择和学生身份绑定必须分开处理。

当前建议：

- 用一个或少量经过审核的 Persona 定义基础角色、职责和边界；个人表达风格由长期记忆与互动反思持续更新。
- 学生称呼、回答长度、提醒偏好等个性化内容放入学生状态或记忆服务，经权限校验后按轮注入。
- 不让模型自动修改系统人格、业务权限、教师可见范围或学生的永久标签。
- 业务工具只返回当前已绑定学生可见的数据；写操作继续由 Moyin 的确定性接口和确认流程执行。

官方插件开发文档还明确提示：稳定规则适合放 `system_prompt`，每轮变化的状态和短期记忆适合放 `extra_user_content_parts`，大块长期记忆或外部系统信息应通过 `llm_tool` 按需检索。这样既减少提示词缓存失效，也避免把所有学生资料塞进每次请求。

### 会话历史、上下文压缩和“长期记忆”边界

AstrBot 的 `ConversationV2` 保存平台、用户/会话标识、对话内容和 Persona；`PlatformMessageHistory` 按平台和用户/群会话保存消息链。这些能力可以支持“当前会话继续聊”和管理后台查看历史。

内置上下文压缩有两种策略：按轮次截断，或调用 LLM 把旧消息总结后保留部分近期内容。官方文档明确提醒，摘要不能保证保留每个细节，长期资料不应只依赖聊天记录。

因此，现有能力可以归类为：

| 层次 | AstrBot 当前能力 | 是否足以支撑一生一档 |
|---|---|---|
| 近期上下文 | 会话历史、工具调用记录、上下文窗口管理 | 不足，受会话和窗口限制 |
| 摘要上下文 | 截断或 LLM 压缩 | 不足，可能遗漏、错误或不可追溯 |
| 语义长期记忆 | 核心仓库没有按学生分区的事实/事件记忆服务 | 未完成，需要插件或 Moyin 服务 |
| 业务事实 | 可通过插件/MCP/HTTP 工具查询 | 可复用，但必须由 Moyin 授权和实时返回 |
| 公共资料 RAG | 内置知识库、Embedding、可选 Rerank | 适合学校制度和课程资料，不是学生私人记忆 |

仓库中仍有旧版 `dashboard/src/views/alkaid/LongTermMemory.vue`，并调用 `alkaid/ltm/*` 扩展接口；当前路由整体被注释，核心代码未定义这些 LTM 端点。它只有在安装并注册相应 Alkaid 插件时才可能工作，不能视为 AstrBot 核心已经提供长期记忆。

### 知识库和数据库接入

AstrBot 4.5+ 内置知识库使用“文档解析 → 分块 → Embedding → 检索 → 可选 Rerank → 生成”的 RAG 流程，支持 Markdown、PDF、DOCX、表格等资料。知识库不是永久写入模型的记忆，只有当前配置文件或会话选择它时才参与检索；远程 Embedding 服务还会接收待索引文本和查询。

这适合存放公开或经授权的学校规则、课程说明、材料模板和 FAQ。学生个人提交、心理相关信息和业务状态不应直接上传到公共知识库，也不能用 RAG 代替行级权限。

AstrBot 本身使用 SQLModel/SQLite 等内部数据结构，并不等于已经有 Moyin 数据库连接器。接入 Moyin 应使用受签名保护的最小 API、插件或 MCP 工具，返回当前学生必需的字段。禁止让 Agent 直接执行任意 SQL，也不要把整张学生表作为上下文交给模型。

### 插件、钩子和主动任务

AstrBot 插件生态可以注册指令、消息事件、`on_llm_request`/`on_llm_response` 钩子、AI 工具、WebUI 页面、外部 API 和数据库访问。这为学生记忆、业务查询、事件采集和通知 Worker 提供了扩展点，但插件运行在 AstrBot 的同一 Python 进程中，安装来源不等于安全隔离。上线前应固定提交、审核许可证和依赖、限制工具范围、保留审计日志。

AstrBot 核心仓库声明 `AGPL-3.0-or-later`。如果后续修改核心、重新分发或把改动作为网络服务交付，需要单独完成许可证和源码提供义务评估；优先以外部插件、Moyin API 和独立服务完成业务适配，减少对上游核心的侵入。

原生主动型能力从 v4.14 引入，目前仍是实验性功能。`future_task` 可以在一次性或 Cron 时间唤醒 Agent，并通过 `send_message_to_user` 尝试投递；但它不是持续监控系统，不保证停机期间补发，也不负责业务事实、频控、学生身份或平台长期可达性。正式作业通知应走 Moyin Outbox 和投递回执，陪伴式问候才适合使用 AstrBot 定时任务。

## 长期记忆与学生人格的专项判断

### 当前 Moyin 插件已做到的最小闭环

`moyin/integrations/astrbot_plugin_moyin` 已有以下 MVP：

- 先通过 Moyin 绑定关系解析 `accountId`，模型不能自行猜测学生身份。
- `@filter.on_llm_request` 按学生注入状态和按需业务快照。
- 正常私聊自动整理个人记忆；学生通过“你记得我什么”等自然语言或语音转写查看有效记忆，学生端不提供手动增删命令。
- `student_state.py` 根据关键词和近期变化维护 `stress`、`warmth` 以及 `steady/gentle/supportive/focused/encouraging` 等表达模式。
- 作业和流程类问题只读取当前业务快照；复杂表单、答题卡、文件、扫描件和正式提交仍在 Moyin H5 完成。

这证明了“身份 → 状态 → 本轮上下文 → 回复”的原型路径可行，但不能称为完整长期记忆或心理跟踪。当前状态文件是 AstrBot `data/plugin_data/astrbot_plugin_moyin/student_state.json` 下的明文 JSON，适合单机单进程验证；缺少多副本锁、事务、版本、来源审计和解绑后的历史清理。

### 生产级“一生一档”需要的记忆分层

建议把“记忆”和“业务事实”分开，并把学生边界放在数据访问层：

| 层 | 示例 | 写入条件 | 读取条件 |
|---|---|---|---|
| 近期上下文 | 最近几轮聊天、当前任务 | 自动 | 当前会话 |
| 明确偏好 | 称呼、回答长度、提醒方式 | 学生明确说出或确认 | 当前 `accountId` |
| 学习事件 | 讨论过的难题、复习约定、材料退回原因 | 事件抽取 + 证据 | 相关任务和学生本人 |
| 状态快照 | 当前课程、节点、截止时间、提交状态 | Moyin 事务/定时快照 | 权限校验后实时读取 |
| 认知/心理线索 | 压力表达、求助意愿、支持偏好 | 明确同意、短期、可撤销 | 只用于支持表达或转介 |
| 公共知识 | 学校制度、课程说明、模板 | 管理员审核 | 选中的知识库 |

记忆记录至少应包含 `student_id/account_id`、类型、内容、来源事件、创建和更新时间、置信度、可见范围、过期时间、版本、纠错/删除状态。检索必须先按学生边界过滤，再做关键词/向量检索；不能先召回全体学生资料，再靠 Prompt 要求模型“不要泄露”。

换绑、解绑、撤销和平台身份变化必须清理缓存、会话选择、通知配对和待注入上下文。学生应能查看、纠正、删除自己的记忆，并能关闭个性化记忆。记忆召回需要评测“应该召回什么”“不应召回什么”“删除后是否不可召回”，而不是只看回答是否像人。

### 最终目标数据设计

最终生产方案以 Moyin 数据库为主库，AstrBot 只通过受签名 API 读写当前学生的最小上下文。以下四张表是长期记忆、性格变化和主动沟通的核心数据契约；不建议把它们存成 AstrBot 本地文件，也不建议让第三方插件拥有主库写权限。

#### `student_memory`

保存可以跨会话使用的学生记忆。写入必须有明确来源，模型抽取的内容默认进入待确认状态，不能直接变成永久事实。

```text
student_memory
- id                       # UUID
- account_id               # Moyin student_accounts.id，强制隔离键
- memory_type              # preference / fact / learning_event / goal / support_signal
- content_json             # 结构化内容，敏感字段单独加密
- source_type              # explicit_command / confirmed_chat / business_event / manual / chat_extraction
- source_ref               # 消息、流程、节点或人工记录的引用
- confidence               # 0..1，不能替代人工确认
- status                   # proposed / active / superseded / deleted
- valid_from / valid_until
- consent_scope            # 记忆用途和授权范围
- created_at / updated_at / deleted_at
- version                  # 乐观锁和审计版本
```

必须有按 `account_id`、`status` 和 `valid_until` 的索引，并用内容摘要或业务键去重。向量索引只能作为检索加速层，原始事实仍以关系表为准；删除时同步删除向量、缓存和摘要。

#### `student_affect_state`

保存当前表达状态，而不是给学生下心理诊断。它是每个账号一条可更新状态，状态变化必须由 `personality_events` 记录。

```text
student_affect_state
- account_id               # 主键
- mode                     # steady / supportive / focused / concerned / firm
- intensity                # 0..1，限制最大变化幅度
- reason_event_id          # 最近一次触发事件
- last_transition_at
- expires_at               # 到期自动回落
- cooldown_until           # 防止重复催促
- manual_override          # 人工暂停或指定模式
- version
- updated_at
```

“生气”在产品文案中可以表现为“有点着急、需要认真处理”，在数据层统一映射为 `concerned` 或 `firm`，不保存“对学生生气”这种人格判断。状态只能改变称呼、语气、提醒强度和建议顺序，不能改变查询权限、成绩、提交结果或是否提供帮助。

#### `personality_events`

这是不可变的状态转移和审计日志，用于解释“为什么今天的助手更严肃”，也用于回放、纠错和离线评测。

```text
personality_events
- id
- account_id
- event_type               # published / due_soon / overdue / submitted /
                           # review_rejected / student_feedback / manual_reset
- source_ref               # 业务事件或消息引用
- from_mode / to_mode
- intensity_before / intensity_after
- reason_json              # 截止时间、逾期时长、提交结果等证据
- actor_type               # moyin_rule / student / teacher / operator
- created_at
```

事件写入必须幂等，业务键重复到达不能重复累加情绪强度。状态机只接受白名单事件；LLM 可以生成表达文案，但不能自行创建逾期事件、修改 `to_mode` 或写入证据。

#### `notification_preferences`

保存学生对主动联系的授权和节奏，通知 Worker 在领取事件前检查它。

```text
notification_preferences
- account_id
- channel                  # weixin_oc / qq_official / wecom_ai_bot
- enabled
- event_types_json         # 允许的通知类型
- quiet_start / quiet_end
- timezone
- max_per_day
- escalation_policy_json
- opt_out_at
- updated_at
```

解绑、停用、退订和换绑必须让旧渠道的待发送事件进入 `cancelled`；不能仅依赖 AstrBot 任务开关。偏好变更和发送决策都应写入审计日志。

### 短期表达状态机

当前已实现的基础层采用“业务事实触发、规则计算强度、到期读取时回落”的短期表达状态机。它不等同于最终目标中的长期人格演化；后续需要接入对话支持信号及反思产生的个人互动风格，并对模型提出的变化范围、证据和版本进行校验：

```text
steady
  ├─ due_soon ───────────────→ focused
  ├─ overdue(1h) ───────────→ concerned
  ├─ overdue(24h+) ──────────→ firm
  ├─ review_rejected ────────→ concerned
  └─ submitted/approved ─────→ supportive → steady
```

每次转移都要经过以下检查：当前学生绑定仍为 active、通知偏好允许、未处于冷却期、事件尚未处理过、状态未被人工暂停。提交或审核通过后降低强度；超过 `expires_at` 后按时间衰减回落。连续逾期只延长证据窗口，不能无限叠加表达强度。

推荐文案由固定模板和有限的 LLM 润色组成：

```text
事实：材料“实验报告”尚未提交，截止时间：2026-11-06 23:59。
状态：firm，强度：0.65。
允许表达：明确、关切、给出 H5 入口和下一步。
禁止表达：羞辱、威胁、制造内疚、虚构已联系老师、改变业务权限。
```

这样可以实现可感知的“性格变化”，同时保证每次变化可解释、可撤销、可测试。

### API 和写入边界

Moyin 对外暴露学生自助接口和 Worker 接口；AstrBot 不直接访问上述表：

| 接口 | 作用 | 写入来源 |
|---|---|---|
| `GET /api/bot/student/memories` | 查看当前学生可见记忆 | 只读 |
| `POST /api/bot/student/memories` | 学生明确要求记住或确认候选记忆 | 学生指令/确认 |
| `PATCH /api/bot/student/memories/{id}` | 更正记忆 | 学生本人/授权管理员 |
| `DELETE /api/bot/student/memories/{id}` | 删除并级联清理索引 | 学生本人/授权管理员 |
| `GET /api/bot/student/affect-state` | 查看当前表达状态摘要 | 只读；不返回内部心理推断 |
| `GET/PUT /api/bot/student/notification-preferences` | 管理主动联系授权 | 学生本人 |
| `POST /api/bot/personality-events` | 写入已验证业务事件 | Moyin 业务服务 |
| `claim/ack/fail` | 领取和回写通知 | 独立 `worker:<id>` |

服务端从签名身份和 binding 解析 `account_id`。请求体不得让模型选择任意账号；教师接口按班级和授权范围过滤；模型只能调用只读查询、记忆候选确认和通知偏好工具。

### 从当前 MVP 迁移到最终目标

当前 `student_state.json` 保留为兼容缓存，迁移按以下顺序进行：

1. 创建四张表和对应索引，先不删除 JSON；记录 `migration_version`。
2. 将每个账号的显式记忆导入 `student_memory`，来源标记为 `legacy_json`，默认置信度降低并允许学生确认。
3. 将 `stress/warmth/mode` 转换成 `student_affect_state`，只保留短期表达状态，不把历史情绪当作长期人格事实。
4. 为现有发布、截止、退回、提交事件补写 `personality_events`，使用原业务事件 ID 去重。
5. 把现有通知配置映射到 `notification_preferences`；没有明确授权的账号默认关闭主动陪伴消息。
6. 双读一段时间并比较 JSON/API 结果，确认无串线、无重复事件和无旧缓存注入后，再停止 JSON 写入。
7. 完成备份、回滚和删除演练后，才允许多副本部署。

第三方记忆插件如果被采用，只能作为 `student_memory` 的检索/抽取适配器，不能成为身份、权限、情绪状态或通知偏好的权威来源。第一阶段可以完全不依赖第三方插件，先用 Moyin 关系表 + 可选向量索引完成闭环。

### 第三方记忆插件的定位

现有 [第三方插件评估](third-party-astrbot-plugin-evaluation.md) 已比较 Persistent Memory、Angel Memory、Iris Memory、MemoryCompanion、PrivateCompanion 和 Proactive Chat。结论不变：没有单一插件同时保证多学生个人微信、严格学生隔离、情绪状态和作业通知。

建议只选一套长期记忆实现做隔离原型，并把学生身份和权限留在 Moyin：

- Persistent Memory 的向量/BM25/时间衰减思路可参考，但默认作用域和无作用域历史记录需要审查和修复。
- Angel Memory 的事件、任务和情绪设计可参考；公开代码曾存在公共记忆和插件级情绪状态风险，不能直接用于多学生生产环境。
- Iris/MemoryCompanion/PrivateCompanion 的分层记忆和人格演进可作为设计资料，不能据平台元数据直接推断 `weixin_oc` 兼容。
- Proactive Chat 只能参考陪伴式主动联系，不能替代 Moyin 的业务通知 Outbox。

### 已固定的代码级复用方案

为避免“重新设计一套记忆系统”，实现阶段固定复用以下第三方提交，并把适配改动限制在边界层：

| 组件 | 固定版本和关键源码 | 直接复用内容 | Moyin 适配/禁止项 |
|---|---|---|---|
| Persistent Memory | `.runtime/third-party-review/persistent-memory-v0.4.2/main.py`，commit `79498f85cf852f2e0f42fb6ac4ae3ee4c1cbbf14` | `LanceMemoryStore` 的 LanceDB 表结构、`EmbeddingClient` 的缓存/重试、`MemoryRetriever` 的向量+BM25 融合、时间衰减、重要性、访问强化和 rerank 接口 | `integrations/astrbot_plugin_moyin/third_party/persistent_memory_adapter.py` 使用 `StrictScopedLanceMemoryStore` 覆盖 `_scope_where`，移除上游 `scope IS NULL` 回退；所有写入必须带 `moyin:{channel}:{adapter}:{account}` scope；LanceDB 只是派生索引，主库删除/解绑时同步清理 |
| Proactive Chat | `.runtime/third-party-review/proactive-chat-v1.3.0-beta.1/core/services/`，commit `95f459ef33208aa2c123c733ba1b5d2188dd0977` | `session_key.py` 的会话规范化、`scheduler_service.py` 的任务恢复/冷却、`storage_service.py` 的持久化、`delivery_report.py` 的投递结果模型 | 业务通知仍由 Moyin `bot_outbox` 领取和幂等确认；只把 quiet hours、cooldown、投递报告字段映射到 `notification_preferences` 和 Outbox，禁止再启动第二个发送器 |
| Angel Memory | `.runtime/third-party-review/angel-memory-5439014/llm_memory/`、`core/deepmind.py`、`tools/angel_recall.py`、`tools/angel_remember.py`，commit `5439014cdb6126aa91bbcb915f922764a108c8c8` | memory action 协议、记忆退休/审查提示、prompt assembler 的“不可信历史数据”包装；后续复用按轮数/空闲时间触发反思和记忆维护动作的机制 | 不复用其插件级 SoulState 单例和 `public` 作用域；个人状态必须按学生持久化，业务事件和对话反思均须有来源证据并经过 Moyin 校验 |

Persistent Memory 的固定源码和 MIT LICENSE 已随 Moyin 插件放在 `integrations/astrbot_plugin_moyin/third_party/`。适配器默认关闭；启用时先从签名 Moyin API 取得已确认记忆，再写入可重建的 LanceDB 索引，索引故障不会绕过权限或阻断业务对话。这样复用了第三方已验证的检索实现，同时保留 `student_memory`、`student_affect_state`、`personality_events` 和 `notification_preferences` 的 Moyin 主库契约。AGPL 的 Proactive Chat 和 Angel Memory 未复制进运行时，避免在未完成许可证审查时把其代码重新分发；当前只复用已审查的接口和数据结构。

第三方插件必须固定版本、核对实际 LICENSE、审查所有读写作用域，并用两个以上学生做串线、重启、换绑、删除和并发测试。

## 第三阶段：按优先级补齐可运行闭环

第三阶段首先解决第二阶段会影响正确性和日常使用的问题，再建设预测验证工具；不等同于后文 P3 心理研究。

1. **事实与权限。** 只分析有效学生名单中的最新已发布普通流程；通过 LEFT JOIN 覆盖 `not_started`，不为分析创建运行实例。控制节点与未选分支不计入完成分母，学生延期优先，截止时刻即算逾期。完成速度按不同已完成节点计数，重提、退回和系统审核失败不会加快速度；未来提交不会进入当前特征。已完成流程不累加闲置风险，一个活跃流程不会掩盖另一个未完成流程的闲置。
2. **冻结与复核。** `rules-v2` 快照按账号、流程版本、模型版本及 5 分钟桶首次写入后保持不变；迁移保留 `rules-v1` 历史，实例外键允许为空，新增冻结 `payload_json`。风险记录保存 `sourceRefs`，教师列表返回真实评估 `id`、因子、复核状态及 `refreshPending`。复核前重新验证名单、账号、流程归属、当前版本和有效期；查看与复核都有审计。改正复核结论会另记审计，自动刷新不会覆盖旧评估的分数、证据或复核结论。
3. **后台刷新与分页。** 独立 `run_progress_scheduler` 每秒推进最多 25 个账号，用数据库游标跨重启恢复；完整扫描后间隔 5 分钟再开始下一轮。每个账号使用 SAVEPOINT，坏数据记录日志并留待下一轮重试，后续账号继续处理。刷新同时生成账号总览和各教师的独立范围，通知 Outbox 不再承担分析刷新。学生 GET 优先读新鲜快照，缺失/过期时只读计算；教师 GET 读取最近冻结风险，按当前权限过滤、风险筛选和排序后分页，不限制于前 500 名学生。页面有最多 500 条的限制，响应为 `{items,total,limit,offset}`；`refreshPending=true` 表示等待后台刷新。账号/流程删除范围包含快照、教师范围评估及相关审计。
4. **真实可用的学生入口。** 网页 `GET /api/student/progress-summary` 和签名 Bot `GET /api/bot/student/progress` 仅返回本人事实。AstrBot 原业务上下文已接入完成数、剩余数、逾期和未开始状态，最多 8 个流程，继续复用第三方记忆索引；教师风险和内部备注不进入学生对话。
5. **预测验证。** 取消第二阶段未经校准的 14 天概率和人为构造的置信区间。未完成学生的 `completionProbability=null`、`confidenceInterval={}`，预计日期标记 `predictionKind=heuristic, calibrated=false`；已完成的 1.0 只是已观察事实。实时冻结函数拒绝历史回填，当前分支/延期/审核最终状态不能伪装成历史训练特征。

离线工具、数据契约和运行命令见 [冻结预测离线评估](student-progress-offline-evaluation.md)。只读导出冻结预测，标签必须另行证明连续观察；评估要求完整成熟窗口、按时间切分并剔除跨界窗口，输出 Brier、日期 MAE、校准分桶/ECE、覆盖率、冷启动和无预测计数，以及 JSON/Markdown 报告。没有真实样本时输出无可评估样本；测试中的合成数据只验证程序正确性，不能作为预测效果。

本阶段不新增记忆架构或第二个通知发送器：仍复用已固定 Persistent Memory 源码及适配器，进度事实复用 Moyin 的版本配置、分支和截止规则。个性化提醒实验与概率模型训练要在真实数据和学生授权具备后开展；教师学业风险复核页面 UI 尚未实施。后续心理知识任务保留审核检索，Web 量表工作流和人工支持页面已于 2026-11-06 移除。

本地验收：后端相关测试共 91 项、AstrBot 插件相关测试 59 项通过；包含三个平台的签名 ASGI 调用、503 名学生分页、冻结/升级/撤权/删除、批处理恢复及离线导出/评估。目标变更文件 Ruff 通过。通过统一开发入口启动后，`127.0.0.1:9000/api/health` 与前端 `127.0.0.1:6173` 均返回 200；学生与教师接口未登录返回 401。本机 Bot 服务密钥未配置时 Bot 入口返回 503，真实平台送达和生产规模压测未在本阶段执行。

截至 2026-11-07，当前实现已按业务下线决定移除 `student_risk_assessments`、`student_progress_refresh_state`、`student_progress_snapshots`、教师风险接口、后台风险刷新调度和冻结快照导出。学生进度接口只从 OA 实时事实计算；Bot 和学生入口不再读取或生成持久化进度快照、风险评分或人工复核记录。下方关于进度快照、风险表、风险接口和后台风险扫描的内容属于历史方案记录。

## P1 二阶段已落地内容（历史记录，以上述第三阶段为准）

本轮已把第一版“进度事实 + 可解释流程风险 + 人工复核”接入 Moyin，仍保持第三方插件只做派生检索或设计复用：

- `backend/app/core/database.py` 增加迁移 `20261105_student_progress_risk`，创建 `student_progress_snapshots` 和 `student_risk_assessments`，并补充学生、节点实例和提交查询索引。
- `backend/app/repositories/student_progress.py` 复用 `version_config()`、`effective_deadline()` 和分支路由解析，按已发布流程和有效名单计算完成数、剩余数、7/30 天提交速度、提交耗时中位数、逾期时长、退回率、规则型预计完成时间、14 天完成概率和证据置信度。快照以 5 分钟时间桶幂等 upsert，模型版本为 `rules-v1`。
- 风险只表达“学习流程拖欠/材料完成风险”。评分由逾期、未活跃、退回和剩余工作量构成；证据不足返回 `insufficient`。`audit_error` 被视为可重试的系统审核异常，不计为学生退回。
- `GET /api/bot/student/progress` 只返回当前签名绑定学生的进度事实，不返回内部风险标签；身份仍由 `_bot_identity` → `_student_id` 推导，请求不能传入 `account_id`。
- `GET /api/workflow-admin/student-risk` 和 `PUT /api/workflow-admin/student-risk/{assessment_id}/review` 供教师查看和复核。普通教师刷新自己名下已发布流程的学生，超级管理员可查看全部；复核状态为 `confirmed` 或 `dismissed`，并保留教师、备注和时间。
- 截止扫描 `generate_deadline_events()` 会在业务通知事实提交后尽力刷新相关学生快照；刷新失败只记录日志，不阻断 Outbox。账号删除范围已加入新快照、风险表以及四张学生伴随表。
- 验证已覆盖迁移幂等、进度/逾期/幂等快照、教师范围和复核权限：`backend/tests/test_student_progress.py`；现有伴随、Bot 和 Outbox 回归测试保持通过。

第二阶段曾按请求即时刷新，遗漏未进入流程的学生；第三阶段已补齐并改为后台扫描与读取冻结结果。风险仍是支持性业务规则，不能用于心理诊断、成绩、权限或处分。

## 四项未完成能力的实现评估

### 1. 根据提交时间序列预估学业进展

当前已有数据支持规则型分析快照和完成时间估计。第三阶段已补 `not_started`、后台刷新、冻结导出和离线时间切分评估工具；真实样本的模型训练、概率校准及效果评估仍待数据积累。

第一版应从规则和统计基线开始，按“学生 × 流程版本 × 节点 × 截止时点”生成特征：

- 已完成必需节点 / 必需节点总数；
- 近 7/14/30 天提交次数、提交间隔和趋势；
- 打开到提交的耗时中位数；
- 退回率、`attempt_no`、逾期次数与累计逾期时长；
- `last_active_at`、剩余工作量和有效截止时间；
- 当前节点是否已发布、是否已有草稿、附件是否缺失。

输出应包括预计完成日期、未来 7/14 天完成概率、置信区间、证据数量和模型版本。冷启动学生只返回规则提示和“数据不足”，不能输出虚假的精确概率。

建议数据结构：

```text
student_progress_snapshots
- student_id / flow_version_id / node_id / as_of
- completed_required / total_required / remaining_required
- pace_7d / pace_30d / median_submit_hours
- overdue_hours / rejection_rate / last_active_at
- predicted_finish_at / completion_probability / confidence_interval
- model_version / evidence_json / consent_scope
```

验证必须按时间切分训练、验证和测试，避免用未来提交泄露标签。报告 Brier score、MAE、校准曲线、覆盖率和分年级/班级/渠道的误差。预测只用于帮助学生安排时间和触发温和提醒，不能直接改变成绩、权限或教师处分。

### 2. 主动发现并提醒学业材料

Moyin 已有 `bot_outbox`、事件生成、领取租约、幂等业务键、重试、失败和回执；现有通知事件覆盖发布、截止和审核状态。企业微信 CLI 发送器也已支持绑定学生的定向单聊，但真实账号送达仍需验收。

因此不需要另起一套“模型主动找人”系统，建议把主动能力拆成确定性业务事件和有限的文案生成：

```text
Moyin 事务/截止扫描
  → material_missing / due_soon / overdue / review_rejected
  → bot_outbox（幂等键、租约、重试、死信）
  → AstrBot Worker
  → 当前绑定的企业微信/个人微信会话
  → delivered / retryable / blocked / cancelled 回执
```

需要新增或补齐：

- 学生通知偏好：渠道、通知类型、免打扰时间、每日上限、退订和升级策略；
- 材料缺失的最小字段：流程、节点、材料名、截止时间、H5 入口和下一步；
- 解绑、换绑、停用、退订时撤销待发送事件；
- 长时间无响应时降频或暂停，不能靠“生气、失望、羞辱”逼迫互动；
- 失败原因、重试次数和人工补偿入口；
- 将业务事实和通知模板固定，LLM 只能在白名单事实内润色，不能决定是否欠交或编造截止时间。

企业微信、个人微信的主动投递还受会话令牌、好友关系、平台权限和限流影响。AstrBot 任务执行成功不等于手机已收到；验收必须记录发送请求、平台回执、客户端可见结果和失败重试。

### 3. 认知心理学相关的长期拖欠行为评估

AstrBot 没有内置心理量表、临床诊断或经验证的认知评估。可以做的是“学习流程遵从度/材料拖欠风险”这一可解释业务指标，并明确它不是心理诊断、人格判断或能力结论。

示例评分（仅作为待验证的规则起点）：

```text
lateness  = min(1, overdue_hours / 72)
inactivity = min(1, hours_since_last_active / 168)
rejection  = min(1, rejections / 3)
missing    = missing_required / required

risk_score =
  0.35 * lateness +
  0.25 * inactivity +
  0.20 * rejection +
  0.20 * missing
```

实际实现还应加入近 90 天时间衰减、`evidence_count`、`confidence`、当前流程阶段和数据缺失标记。风险记录建议包含：

```text
student_risk_assessments
- student_id / as_of / score / band
- factors_json / evidence_count / confidence
- reviewer / reviewed_at / expires_at
- consent_scope / source_model_version
```

触发流程应为“风险分层 → 人工复核 → 温和提醒/教师看板/支持转介”，不能由模型直接处罚、降低权限、给出抑郁/注意力障碍等诊断。涉及未成年人或敏感心理信息时，应取得明确同意、限定用途和保留期限，并提供纠正、删除、申诉和人工联系渠道。聊天中的压力关键词只能影响短期支持语气，不能直接当作心理测量。

验收应使用时间外标签评估 AUROC、PR-AUC、召回@top-k、校准和人工复核一致性，并比较不同年级、班级、渠道的误报和触达差异。没有标注数据前，不应宣称该评分能够识别“认知问题”。

## 推荐数据和接口边界

Moyin 侧至少需要提供以下受权限保护的能力：

| 能力 | 建议接口/数据 | 访问主体 |
|---|---|---|
| 当前学生待办 | `GET /api/bot/student/summary` | 已绑定学生或通知 Worker |
| 长期记忆 | `GET/POST/DELETE /api/bot/student/memories` | 学生本人；系统按 `accountId` 过滤 |
| 进度快照 | `GET /api/bot/student/progress` | 学生本人；教师按授权范围 |
| 网页进度事实 | `GET /api/student/progress-summary` | 当前学生会话；不返回风险 |
| 风险评估 | 已下线 | 当前不生成风险评分 |
| 人工复核 | 已下线 | 当前不保留风险复核状态 |
| 通知偏好 | `GET/PUT /api/bot/student/notification-preferences` | 学生本人 |
| 通知投递 | `claim/ack/fail` | 独立 `worker:<id>` 身份 |

所有接口都应：

- 在服务端从签名身份和绑定关系解析学生，不接受模型传入任意 `student_id` 作为授权依据；
- 返回最小字段，不返回密码、绑定码、签名、内部权限范围和无关学生数据；
- 记录访问主体、业务键、模型/插件版本、结果和失败原因；
- 对记忆和心理相关字段支持加密、保留期限、导出、删除和撤回同意。

## 分阶段实施路线

### P0：先把事实、身份和通知做稳（1–2 周）

- 固定 AstrBot 作为交互层，Moyin 作为事实和权限层。
- 将 `student_state.json` 的关键状态迁移到 Moyin API 或受控的单写服务；补并发锁、版本和解绑清理。
- 定义 `material_missing`、`due_soon`、`overdue`、`review_rejected` 事件和统一 payload。
- 增加退订、免打扰、每日上限、失败回执和人工死信处理。
- 完成企业微信真实 Bot、绑定学生、发布流程、通知送达、重复、停机恢复和撤销测试。

### P1：长期记忆和可解释风险分层（2–4 周）

- 只选一套记忆方案，先实现学生 scope、来源、纠错、删除和检索日志。
- 已增加 `student_progress_snapshots`，输出规则基线和证据；模型训练仍放到 P2。
- 风险评估表、教师复核 API 和后台刷新已按业务决定下线；Bot 学生进度 API 继续提供 OA 当前事实。
- 已覆盖进度快照幂等、教师范围和复核权限；记忆召回、换绑、跨平台和多副本测试仍需继续扩展。

### P2：预测和个性化节奏（4–8 周）

- 第三阶段已完成数据冻结、只读导出、成熟标签的时间切分评估工具，以及未开始学生和后台批量扫描；尚未得到真实样本的预测指标。
- 在具备足够历史样本后做生存分析、校准后的概率模型或其他统计模型。
- 按学生主动同意实验不同提醒时间、文案和频率，使用分阶段或 A/B 对照评估打开率、提交率和误打扰。
- 将稳定人格、学生偏好、短期表达线索和业务事实完全分层。

### P3：认知/心理研究合作

- 工程层保留审核知识检索；Web 自评和人工支持队列已移除，见 [心理知识说明](psychology-support.md)。
- 正式知识目前为不可启用草稿；专业审核、真人对话质量和临床有效性尚未完成，不提供心理测量或诊断。
- 生产系统只输出支持和转介信号，不输出临床诊断或高风险自动决策。

## 验收标准

### 身份和记忆

- 两名学生在同一服务实例中互相不能召回对方记忆、业务事实或通知。
- 重启后已授权记忆可恢复；解绑、换绑和删除后旧内容不可再被召回。
- 每条记忆有来源和时间；模型不能把未确认推测写成永久事实。
- 正常聊天无需保存指令即可提取明确偏好、自述事实和学习约定；自动抽取、合并、纠错及排除助手猜测需要单独验收。
- 记忆召回、误召回、删除后召回和敏感字段泄露都有可重复测试。

### 人格状态和情绪表达

- 多次互动及反馈可以逐步更新同一学生的长期互动风格，记录依据及版本，跨会话和重启后继续生效；单次情绪波动不应直接覆盖长期风格。当前已通过模拟模型和真实签名 API 的离线验证，真实长期一致性待评测。
- 重复接收同一个业务事件只产生一条 `personality_events`，不能重复累加强度或重复发送。
- `due_soon`、`overdue`、`review_rejected`、`submitted` 和 `approved` 能按状态机进入预期模式，并在 `expires_at` 后自动回落。
- 两名学生的 `student_affect_state`、状态转移日志和表达文案完全隔离；一个学生的逾期不会改变另一个学生的语气。
- 学生关闭陪伴、进入免打扰或被人工暂停后，系统不再自动升级表达强度；恢复授权后从当前业务事实重新计算。
- LLM 只能在白名单事实和当前模式内生成文案，不能自行制造逾期事实、修改状态、改变权限或生成心理诊断。
- 学生提交或审核通过后，下一次对话应回到支持/平稳表达；人工重置必须留下操作者和原因。

### 业务和主动通知

- 事件端到端延迟、重复发送率、失败重试和死信有监控；幂等键重复消费不产生第二条消息。
- 学生可以暂停或退订；免打扰时段不发送；绑定撤销后待发送事件取消。
- 企业微信/个人微信分别报告请求成功、平台接受、客户端可见和失败原因，不能把任务执行成功当作送达成功。

### 预测和风险

- 时间切分评估，报告覆盖率、置信区间、Brier/MAE/校准，不只报告平均准确率。
- 风险分层有证据、有效期和人工复核；没有数据时返回“不足以判断”。
- 预测或风险分数不改变成绩、权限、作业结果和学生能否获得帮助。
- 分年级、班级、渠道的误报、漏报和触达率可比较并接受审查。

## 主要风险与决策

1. **把会话历史当长期记忆**：会导致摘要丢失、跨学生串线和无法解释。决策：记忆独立建模，按学生边界检索。
2. **把 Persona 当学生人格画像**：稳定 system prompt 不会自动形成长期画像。决策：人格模板与学生状态分离，状态只能在明确规则下变化。
3. **让模型直接读数据库**：扩大越权、提示注入和敏感数据泄露面。决策：只调用最小化、签名、审计的业务工具。
4. **把主动任务当业务通知系统**：停机、令牌过期和重复发送无法被原生任务完整解决。决策：业务事件走 Outbox/Worker，定时 Agent 只用于陪伴型任务。
5. **把拖欠分数解释为心理结论**：会造成误判、污名化和高风险自动决策。决策：只做流程遵从度风险，人工复核，心理问题仅做支持/转介。
6. **同时启用多套记忆插件**：多个钩子可能重复注入或使用不同作用域。决策：原型阶段只启用一套，固定版本并做隔离回归。

## 证据索引

本地代码和文档：

- `moyin/integrations/astrbot_plugin_moyin/README.md`
- `moyin/integrations/astrbot_plugin_moyin/main.py`
- `moyin/integrations/astrbot_plugin_moyin/student_state.py`
- `moyin/integrations/astrbot_plugin_moyin/notification_worker.py`
- `moyin/docs/astrbot-student-companion-research.md`
- `moyin/docs/third-party-astrbot-plugin-evaluation.md`
- `moyin/docs/astrbot-frontend-layer-architecture.md`
- `moyin/docs/wecom-cli-notifications.md`
- `AstrBot/astrbot/core/db/po.py`
- `AstrBot/astrbot/core/conversation_mgr.py`
- `AstrBot/docs/zh/use/context-compress.md`
- `AstrBot/docs/zh/use/knowledge-base.md`
- `AstrBot/docs/zh/use/proactive-agent.md`
- `AstrBot/docs/zh/use/custom-rules.md`
- `AstrBot/docs/zh/dev/star/guides/storage.md`
- `AstrBot/docs/zh/dev/star/plugin.md`

官方公开参考：

- [AstrBot 4.29.3 自定义规则](https://github.com/AstrBotDevs/AstrBot/blob/bf95022e9d8a/docs/zh/use/custom-rules.md)
- [AstrBot 4.29.3 上下文压缩](https://github.com/AstrBotDevs/AstrBot/blob/bf95022e9d8a/docs/zh/use/context-compress.md)
- [AstrBot 4.29.3 知识库](https://github.com/AstrBotDevs/AstrBot/blob/bf95022e9d8a/docs/zh/use/knowledge-base.md)
- [AstrBot 4.29.3 主动型能力](https://github.com/AstrBotDevs/AstrBot/blob/bf95022e9d8a/docs/zh/use/proactive-agent.md)
- [AstrBot 插件开发：LLM 请求钩子](https://github.com/AstrBotDevs/AstrBot/blob/bf95022e9d8a/docs/zh/dev/star/plugin.md)
- [AstrBot 会话与 Persona 数据结构](https://github.com/AstrBotDevs/AstrBot/blob/bf95022e9d8a/astrbot/core/db/po.py)

本文件描述审查结论和建议方案，不代表生产上线、真实平台送达、心理评估有效性或第三方插件授权已经完成。

