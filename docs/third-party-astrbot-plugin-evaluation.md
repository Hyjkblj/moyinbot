# AstrBot 第三方插件评估与推荐组合

评估日期：2026-11-01

目标：在 AstrBot 上接入 DeepSeek 与个人微信 `weixin_oc`，为学生提供身份绑定、作业/OA 业务、长期记忆、个性化表达和主动通知。

评估范围：

1. [MemoryCompanion](https://github.com/menglimi/astrbot_plugin_memory_companion)
2. [Persistent Memory](https://github.com/zhanzhao2/astrbot-plugin-persistent-memory)
3. [Angel Memory](https://github.com/kawayiYokami/astrbot_plugin_angel_memory)
4. [PrivateCompanion](https://github.com/menglimi/astrbot_plugin_private_companion)
5. [Iris Memory](https://github.com/leafliber/astrbot_plugin_iris_memory)
6. [Proactive Chat](https://github.com/Pancakes-Labs/astrbot_plugin_proactive_chat)
7. [dafeiyu-astrbot](https://github.com/whyever77/dafeiyu-astrbot)

本报告基于 2026-11-01 可读取的仓库 README、metadata、配置 Schema、依赖和关键源码进行评估。没有把仓库宣传语当成生产验收结果；实际适配还要在固定版本、隔离数据目录和真实微信账号上测试。

## 1. 先给结论

**没有一个仓库可以单独满足“多学生个人微信 + 严格记忆隔离 + 情绪状态 + 作业通知”。**

正式方案推荐使用下面这一组：

```text
AstrBot 4.29.x + DeepSeek
        │
        ├── 现有 Moyin AstrBot 插件：身份绑定、作业/OA 权威业务
        ├── Persistent Memory：长期记忆底座（必须先做学生 scope 修复）
        ├── Proactive Chat：陪伴型主动联系（必须受 Moyin 通知策略约束）
        └── Moyin 自有 StudentState / Notification Outbox：情绪状态、权限和正式通知
```

只启用一套会接管 `on_llm_request` / `on_llm_response` 的长期记忆插件。不要把 MemoryCompanion、Persistent Memory、Angel Memory、Iris Memory 同时打开，否则会重复注入、重复捕获、作用域不一致，难以证明学生资料没有串线。

这套组合的关键是：**第三方插件提供通用能力，学生身份、权限、业务事实和通知可靠性仍由 Moyin 控制。**

## 2. 按目标逐项比较

| 仓库 | 当前公开版本/许可证 | 个人微信 `weixin_oc` | 记忆能力 | 情绪/陪伴 | 主动联系 | 主要问题 | 结论 |
|---|---|---|---|---|---|---|---|
| MemoryCompanion | 2.3.1；仓库未发现可核对的 LICENSE 文件 | metadata 只声明 `aiocqhttp` | 分层记忆、证据、ACL、衰减、迁移和诊断，设计最完整 | 依赖 PrivateCompanion 分工 | 记忆工具和协同能力 | 没有个人微信兼容声明；QQ/OneBot 历史导入明显；许可证需先向作者确认 | 设计参考，不直接安装 |
| Persistent Memory | v0.4.2；MIT | 未声明专门平台，AstrBot 通用插件路线 | LanceDB、BM25/向量混合、重排、自动捕获、召回、遗忘工具 | 没有完整情绪系统 | 无 | 默认依赖 Jina Embedding；默认 `session+global`；代码允许无 scope 记录参与检索，必须修复学生边界 | **生产记忆底座候选** |
| Angel Memory | metadata 2.0.4，代码注册版本仍为 1.3.37；GPL-3.0 | 未声明 `weixin_oc` | 基础记忆、工具回忆、知识库、仪表盘 | 有 soul 状态和四维情绪轴 | 不是通知调度器 | 私域固定包含 `public`；情绪是插件级单例，不按学生隔离；重载归中性 | **只适合本人试验** |
| PrivateCompanion | 7.0.12；仓库许可证文件为空，需确认授权 | 只声明 `aiocqhttp`、`qq_official`、`qq_official_webhook` | 与 MemoryCompanion 配套，含生活、关系、日程、记忆 | 功能最丰富 | 主动引擎、日程和环境感知 | 体量大、依赖多、平台不匹配、许可证不清晰；会扩大项目范围 | 不用于当前项目 |
| Iris Memory | v3.2.1；AGPL-3.0 | 其他平台为通用适配器降级，未证明 `weixin_oc` 全功能 | L1/L2/L3、FAISS、SQLite、知识图谱、画像、遗忘 | 主动回复和 Persona 自学习 | 有 SignalGate、冷却、退避 | 需要 Embedding；需要关闭 AstrBot 内置群上下文；与其他记忆插件重叠；人格自学习不适合自动改变学校规则 | 可做独立候选试验，不与推荐组合并用 |
| Proactive Chat | v1.3.0-beta.1；AGPL-3.0 | **metadata 明确声明 `weixin_oc`** | 依赖 AstrBot 对话上下文，不是长期记忆底座 | 有 per-session 状态、未回复计数、免打扰和提示词表达 | **强项** | 个人微信主动发送依赖 `context_token`；长期不互动可能失效；效果依赖模型和提示词；仍是 beta | **主动陪伴候选**，不能承接正式作业通知 |
| dafeiyu-astrbot | 项目 MIT；不是标准单插件 metadata | 面向 QQ + NapCat | 集成 LivingMemory、人格模板和记忆展示 | 角色、视觉、语音和生活系统丰富 | proactive_chat + cron + 自定义协调 | 是 QQ 全家桶/展示型项目，依赖 NapCat、QQ、B站、手机和多套外部服务；不是 WeChat 插件 | 只借鉴人格、调度和运维设计 |

### 2.1 MemoryCompanion

这是名单里记忆领域设计最完整的项目：长期记忆、短期上下文、断言、来源证据、ACL、自然衰减、审计回滚和迁移都考虑到了。它和 PrivateCompanion 的职责划分也很清楚。

但它的 `metadata.yaml` 只声明 `aiocqhttp`，README 的历史导入和命令也围绕 QQ/OneBot。当前目标使用 AstrBot 的个人微信 `weixin_oc`，不能把“通用 AstrBot 插件”直接等同于“个人微信已兼容”。

另外，仓库目前没有可核对的许可证文本。即使代码公开，也不应直接复制或改造后用于交付，除非作者明确授权。

### 2.2 Persistent Memory

它是最适合作为生产记忆底座的候选：MIT，功能边界相对集中，提供自动捕获、跨会话召回、混合检索和 `memory_forget` 等管理工具。

需要做一次小型适配后才能用于学生系统：

1. 作用域必须从 AstrBot UMO 映射到 Moyin `student_id`，并把渠道和 Bot 实例纳入 scope。
2. 正式配置使用纯学生 scope；关闭 `global` 和 `session+global`。
3. 清理所有允许 `scope IS NULL` 的检索分支，避免无作用域历史进入学生召回。
4. 写入、召回、工具、摘要、缓存、导入和删除必须使用同一 scope。
5. 解绑或换绑后废弃旧 scope 和缓存，不能只修改 Moyin 绑定表。

Embedding 和 Rerank 可以先关闭，用本地检索验收隔离，再决定是否接入 Jina 或兼容的 Embedding 服务。DeepSeek 聊天 API 本身不能自动提供 Embedding。

### 2.3 Angel Memory

它安装轻量，适合当前原服务器只有本人使用的体验。可以验证“明确记住一条偏好、换新对话后召回、动态表达是否有变化”。

它不适合作为多学生生产底座：`read_scopes()` 固定将公共域加入私域读取范围，映射失败会回退 public；情绪状态是插件级单例，多个学生会共享状态；重载后情绪归中性。GPL-3.0 也需要在交付时遵守相应许可义务。

因此它只保留在当前单用户效果试验，不进入正式组合。

### 2.4 PrivateCompanion

它和 MemoryCompanion 组合后的功能最接近“完整陪伴角色”：关系、日程、生活状态、主动联系、表达编排、备份和审计都覆盖了。

但是当前项目的难点是个人微信与学校业务隔离，而不是增加生活模拟能力。该插件声明的渠道没有 `weixin_oc`，并且依赖很多额外能力。把它接到 Moyin 会同时引入大量平台适配、状态机和权限边界，风险大于收益。

### 2.5 Iris Memory

Iris 的优势是把 L1 近期上下文、L2 向量记忆、L3 图谱、主动回复和 Persona 演进整合在一个插件里，且有本地门控、冷却、审批和回滚。

它的文档明确：QQ 全功能，其他平台通过通用适配器降级。对 `weixin_oc` 的图片、引用、主动消息、用户身份等关键行为没有充分证据。还必须配置 Embedding，并关闭 AstrBot 的部分内置群上下文，容易与现有系统产生配置耦合。

人格自学习也不能直接用于 Moyin：课程权限、作业状态、成绩规则和学生身份必须固定由业务系统控制。

### 2.6 Proactive Chat

这是名单中最贴近个人微信主动联系的候选，metadata 明确列出 `weixin_oc`。它有私聊白名单、持久化任务、免打扰时段、未回复计数、独立 WebUI 和动态提示词。

它适合“陪伴型主动问候”的体验，但不适合直接承接“作业截止通知”：

- 个人微信出站需要最近入站消息提供的 `context_token`；长时间未互动时，任务可能执行但发送失败。
- 任务、模型回复和平台投递是三个不同成功点，插件不能替代 Moyin 的通知 outbox、重试和审计。
- 版本仍是 beta，主动表达高度依赖模型和提示词。
- AGPL-3.0 的网络服务分发义务需要纳入交付合规。

正式作业通知应由 Moyin 创建通知记录、保存投递状态和失败原因；Proactive Chat 只用于低风险的陪伴型消息，或者暂时作为可替换的调度实验。

### 2.7 dafeiyu-astrbot

它不是一个可以直接装进当前项目的单一记忆插件，而是一套 QQ/NapCat 机器人全家桶：人格、LivingMemory、主动联系、视觉、语音、手机和 B 站活动都在其中。它的文档和运维记录对“如何把角色做得有连续性”有参考价值，许可证为 MIT。

当前目标没有 QQ/NapCat，也不需要 B 站、手机控制或生活房间。直接搬运会把系统从“学校事务助手”变成另一套 QQ 产品。

## 3. 推荐组合的实现边界

### 3.1 Moyin 仍然是权威系统

记忆插件不能决定以下内容：

- 学生身份和绑定关系；
- 学生能看到哪些课程、作业和 OA 流程；
- 截止时间、成绩、审核结论和提交结果；
- 是否允许发送正式通知；
- 解绑、换绑、删除后的权限回收。

这些都必须由现有 Moyin 后端根据 `student_id` 处理。模型上下文中的历史记忆只能辅助表达，不能覆盖业务接口结果。

### 3.2 学生记忆 scope

推荐的最终 scope 形态：

```text
moyin:{channel_id}:{adapter_id}:{student_id}
```

例如：

```text
moyin:weixin-main-01:weixin_personal_nygg:student-42
```

实际实现中不把学号直接暴露给模型；scope 只在插件和记忆库内部使用。学生解绑后，旧 scope 进入撤销状态，缓存和未来任务一并失效。

### 3.3 情绪状态

名单中的第三方插件都不能直接证明“每个学生独立、重启后持久的情绪状态”已经可靠实现。推荐在 Moyin 或专用轻量插件中保存：

```text
student_id
short_term_mood_signal
expression_mode
confidence
expires_at
updated_at
```

它只影响回复语气和主动联系频率，不影响业务权限；状态有过期时间，学生可以查看、关闭和删除。不要把“焦虑”写成永久人格，也不要使用生气、内疚或冷落逼迫学生互动。

### 3.4 主动联系

分成两条通道：

```text
正式业务通知：Moyin Notification Outbox → 投递适配器 → 回执/失败/人工补发
陪伴型主动消息：Proactive Chat 或 AstrBot future_task → 个人微信
```

不能用陪伴插件替代正式通知。微信通道是否允许长时间无互动的主动消息必须通过真实时间窗口验收，并准备网页、短信或企业微信作为补充入口。

## 4. 推荐的上线顺序

1. 保留当前 Moyin 绑定和 `/moyin` 业务命令，确认作业事实仍来自后端。
2. 先在空数据目录验证 Persistent Memory 的 scope 修复和跨学生隔离；不导入真实学生资料。
3. 使用两名测试学生进行 A/B：A 写入“只用三个要点”，B 写入不同偏好，交叉查询、重启、解绑和删除。
4. 再接 Proactive Chat，只允许测试 UMO，开启免打扰、频率上限和人工停用。
5. 连续测试个人微信短时间投递、重启恢复、长时间无互动、token 失效和失败回执。
6. 业务通知仍从 Moyin outbox 发出，先在网页查看投递状态，再决定是否允许微信补发。
7. 完成隐私、许可证和日志脱敏审查后，才扩大到真实学生。

## 5. 最终建议

### 推荐用于正式开发

```text
Moyin 现有身份/业务插件
+ Persistent Memory（先修复 scope、缓存和 NULL/global 过滤）
+ Proactive Chat（只做陪伴型主动消息，严格白名单和免打扰）
+ Moyin 自有 StudentState + Notification Outbox
+ AstrBot 原生 DeepSeek、人格和 future_task 作为基础能力
```

### 推荐用于当前原服务器单人体验

```text
AstrBot + DeepSeek
+ Angel Memory（空库、单用户、只做体验）
+ AstrBot 原生 future_task
```

这两个组合不能混为一谈。Angel Memory 是当前低成本体验工具，Persistent Memory + Proactive Chat 是经过 scope 修复后才考虑的正式方向。

### 明确不推荐

- 同时启用四套记忆插件；
- 把 MemoryCompanion + PrivateCompanion 直接用于 `weixin_oc`；
- 把 Iris 的自动 Persona 演进用于作业、成绩或权限规则；
- 把 dafeiyu-astrbot 整套 QQ/NapCat 方案搬到个人微信；
- 用 Proactive Chat 或 AstrBot future_task 替代 Moyin 正式通知系统。

## 6. 依据和披露

- 本次评估是公开仓库和关键文件的静态评估，不是所有插件的服务器实测。
- 已经完成的 Angel Memory 固定版本下载和试验方案，不代表已安装或已验收。
- 没有修改第三方仓库、提交、推送或发布任何代码。
- 采用 GPL/AGPL 插件前，需确认网络服务分发、修改源码和源码提供义务；MemoryCompanion 与 PrivateCompanion 的仓库许可证还需要作者明确确认。
- 第三方插件版本会变化。正式采用必须锁定 commit、保存依赖清单、建立独立数据目录并保留可回滚备份。
