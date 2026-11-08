# 墨印：仅保留原仓库表的 JSON 存储方案

设计日期：2026-11-07。当前代码：`96c7f94`；上游参照：本地保存的 `origin/main@0f65e14`，没有据此宣称已同步远端最新版本。

> 实施更新：本方案已于 2026-11-08 在本地完成，实际业务库由 50 张表变为 37 张表。以下保留设计时的评估语境；迁移结果与恢复规则见 [实施及运维说明](database-json-storage-operations-2026-11-08.md)。

**本版严格采用“数据库只保留原仓库已有表，本地新增业务全部使用 JSON”的约束。它是待实施设计，本次不迁移数据、不删除表、不改代码。**

## 1. 最终结构与边界

当前业务库有 50 张表，其中 37 张能在上述上游代码中找到定义，13 张为本地新增。

本版目标：

- 当前业务库保留这 37 张原仓库表，包含 `schema_migrations`；取消 13 张本地新增表。
- OA、账号、登录会话、审核、业务文件等继续使用原表。原表已经增加的 OA 来源、审核 JSON 字段继续使用。
- Bot 绑定、临时凭证、通知、长期记忆、情绪、互动画像和反思全部使用**服务端持久化 JSON**。
- 文档分析至暂存前仍使用前端 JSON；原文与附件复用已有 OSS；点击暂存后复用 OA 原表。
- 新增业务不塞进 `audit_jobs`、会话表或管理员账号，不把 `audit_logs` 改成可变任务队列。

**“全部 JSON”在这里指新增业务的权威数据格式与存储，不代表所有数据都放浏览器，也不代表直接让多个进程覆盖 JSON 文件。**

零新增表可以做到，但需要提供文件存储原先由数据库承担的原子写入、唯一性、崩溃恢复与清理能力。本版选择一条具体路线：**单机、单写入服务、JSONL 事务日志、定期快照**。

### 1.1 保留的原仓库表

| 业务 | 保留表 | 数量 |
| --- | --- | ---: |
| 账号与认证 | `student_accounts`、`teacher_accounts`、`student_sessions`、`teacher_sessions`、`registration_allowlist`、`teacher_invitations`、`sms_challenges`、`password_recoveries` | 8 |
| OA 流程 | `flows`、`flow_groups`、`flow_versions`、`flow_roster_entries`、`flow_assets`、`flow_instances`、`flow_preview_sessions` | 7 |
| 节点运行 | `node_instances`、`node_drafts`、`node_submissions`、`node_deadline_overrides`、`node_redo_dependencies`、`node_template_download_events` | 6 |
| 文件归属 | `student_uploaded_files`、`teacher_drive_files` | 2 |
| 审核与模型 | `audit_jobs`、`audit_runs`、`audit_manual_reviews`、`audit_manual_feedback`、`audit_manual_feedback_context`、`audit_manual_feedback_drafts`、`audit_manual_feedback_files`、`audit_script_runtime_states`、`audit_model_cards` | 9 |
| 通用支撑 | `audit_logs`、`material_export_jobs`、`user_deletion_jobs`、`teacher_review_remarks`、`schema_migrations` | 5 |
| 合计 | 36 张业务表、1 张迁移记录表 | **37** |

该清单来自“当前实际存在的表”与“上游建表定义”的交集，不是从历史文档的表数推断。上游代码中还有已经被本地历史迁移取消的 `audit_model_bindings` 等旧结构，本版不为凑齐上游历史建表语句而恢复它们。这里的“只保留原表”限定表的来源，不要求撤回此前已经完成的业务改造。

与上一版方案相比，本版也保留原有 `audit_manual_feedback_context`，不再以合并原表为目标；不新增 `account_subjects`。

### 1.2 取消的 13 张表及 JSON 去向

下列路径为 JSON 服务内部的逻辑记录名，不是新增数据库表，也不要求每条记录对应一个磁盘文件。

| 取消表 | JSON 逻辑记录 | 需要保留的职责 |
| --- | --- | --- |
| `bot_bind_codes` | `bindCodes/<codeHash>` | 绑定码、到期、单次消费、签发人 |
| `wecom_identity_bindings` | `bindings/<bindingId>` | 外部身份唯一归属、重绑代次、撤销 |
| `bot_sso_tokens` | `sso/<tokenHash>` | 一次性登录、绑定代次校验 |
| `bot_request_nonces` | `nonces/<nonceHash>` | 有效时间窗内拒绝请求重放 |
| `bot_action_idempotency` | `requests/<scope>/<requestId>` | 请求内容校验、结果回放 |
| `bot_outbox` | `outbox/<eventKey>` | 通知去重、租约、重试、发送结果 |
| `notification_preferences` | `subjects/<subjectKey>/notifications` | 通知开关、平台规则、静默时段、日限额 |
| `student_affect_state` | `subjects/<subjectKey>/affect` | 当前情绪、有效期、冷却、版本 |
| `student_interaction_profiles` | `subjects/<subjectKey>/profile` | 个人互动风格、开关、版本、处理位置 |
| `student_memory` | `subjects/<subjectKey>/memories/<memoryId>` | 多条长期记忆、来源、状态、删除标记 |
| `student_companion_turns` | `turns/<turnId>` | 对话证据、来源去重、处理状态 |
| `student_reflections` | `reflections/<reflectionKey>` | 反思依据、状态变化、幂等结果 |
| `personality_events` | `affectEvents/<eventId>` | 情绪变化依据、来源去重 |

这些业务仍然存在，变化的是持久化方式。不会因为取消表而取消自动记忆、人格演化或通知重试。

事件读取水位、删除意图、SSO 签发意图和日额度也作为服务内部的少量 JSON 控制记录保存；它们提供跨存储恢复与并发控制，不新增数据库表。

## 2. 整体架构

```mermaid
flowchart LR
    W[前端文档 JSON 工作区] -->|暂存| API[墨印后端]
    W -->|复用上传接口| OSS[现有 OSS]
    API --> DB[SQLite 原仓库表]
    API --> J[本机 JSON 状态服务]
    BOT[AstrBot / 通知 Worker] --> API
    REF[自动记忆与反思 Worker] --> API
    DB -->|原有审计日志中的业务事件| BRIDGE[事件读取器]
    BRIDGE --> J
    J --> WAL[JSONL 事务日志]
    J --> SNAP[JSON 快照与检查点]
    DB -->|文件引用| OSS
```

- 后端仍以学生、教师原表作为账号、状态、权限的权威来源。
- 所有新增 JSON 读写都经过同一个状态服务，API 与多个 Worker 不直接读写其文件。
- 状态服务是后端配套的一个本机进程，不额外引入 Redis、消息中间件或另一套数据库。
- 普通 OA 查询不依赖它；Bot 身份、凭证、通知与陪伴写入在服务不可用时返回暂时不可用，禁止退回到进程内临时状态继续执行。
- 原有已登录 OA 会话继续使用原会话表，Bot 一次性链接只负责创建这种会话。

## 3. JSON 文件如何持久化

### 3.1 目录与唯一写入者

默认目录放在实际数据库同级目录，通过绝对路径配置；本地默认位置为 `backend/storage/extensions-json/`。

```text
extensions-json/
  writer.lock
  journal/
    00000001.jsonl
    00000002.jsonl
  checkpoints/
    <generation>/
      state-0001.json
      state-0002.json
      manifest.json
  current.json
```

- `journal` 保存已提交的 JSON 变更，是恢复依据。
- 检查点是某个日志序号的完整状态快照；可以分片，不按账号创建无限数量的小文件。
- `current.json` 只指向最后一个已完整落盘的检查点；快照不是另一个可独立修改的数据来源。
- 唯一写入进程持有 OS 排他锁，进程崩溃后锁由 OS 释放。第二个写入进程必须拒绝启动，不能通过“锁文件存在多久”判断抢锁。
- API/Worker 使用受限的本机 IPC。Linux 可用 Unix socket，Windows 可用命名管道；不公开新增浏览器接口。

目录使用服务账号权限，跟随数据库备份管理。生产环境只支持同一主机的可靠本地磁盘，不支持多台机器各自写副本或通过网络盘共享写入。

### 3.2 一次事务是一条完整日志

示意格式如下，值均为示例：

```json
{
  "schemaVersion": 1,
  "seq": 120,
  "operationId": "reflection:opaque-key",
  "at": "2026-11-07T08:00:00Z",
  "changes": [
    {"op": "put", "key": "subjects/opaque-subject/profile", "value": {"version": 4}},
    {"op": "put", "key": "turns/opaque-turn", "value": {"processed": true}}
  ],
  "checksum": "checksum-of-canonical-record"
}
```

这是提交封装示例，不是完整业务记录；实际 `value` 必须符合对应 JSON 模型。

提交顺序固定：

1. 验证账号归属、绑定代次、字段格式、版本前提和唯一键。
2. 在内存中形成整组变更；一次反思可以同时改记忆、情绪、画像、聊天处理标记与反思结果。
3. 追加一条完整 JSONL 记录，执行 flush 和 `fsync`。
4. 成功后更新内存状态并返回；未确认持久化的操作不返回成功。

`seq` 表示全局提交顺序，`operationId` 用于通信重试去重，`schemaVersion` 表示格式，`checksum` 用于检测损坏。它们不代替画像或记忆的业务版本。

若日志落盘后进程在回复前崩溃，调用方以同一 `operationId` 重试，服务返回此前结果。需要回放的结果在同一次提交中保存，并有明确有效期；不能只存在内存。涉及新凭证的结果不保存原始凭证文本。

磁盘满、短写或同步失败后停止继续写入并进入恢复流程，不能跳过失败尾部继续追加，造成无法区分的中间损坏。每次安全凭证占用都需要持久化，不能为提高吞吐改成只写内存后立即响应；这是本版需要承担的磁盘与延迟成本。

### 3.3 快照、恢复与损坏处理

- 启动时加载最后一个有效检查点，按 `seq` 重放后续日志，再开放接口。
- 仅允许丢弃末段日志中**确定未完整提交的尾部记录**。完整记录校验失败、序号断裂或中间日志损坏时停止开放写入，不能跳过后假装恢复成功。
- 检查点先写入新的不可变目录，校验、同步全部文件与必要目录，再原子切换 `current.json`；旧检查点与后续日志在新检查点确认前一直保留。
- 多个文件的 rename 不构成事务；事务原子性来自单条提交日志，检查点只缩短恢复时间。
- 内存索引由快照与日志重建，不另维护一份可能与业务文件分离提交的 JSON 索引。
- 网络请求和 LLM 调用不占用写入服务的临界区。单机多 Worker 受统一串行提交约束，不能把它描述为多机高可用方案。

## 4. 最小业务 JSON 结构

### 4.1 账号引用

`subjectKey` 由“学生/教师角色、账号 ID、原账号创建时间”确定，使用规范化编码。角色取账号类型，教师是否管理员仍读取 `teacher_accounts.role`。

带创建时间是为了隔离账号删除后可能复用的数值 ID；学生 ID=1 与教师 ID=1 也不能混为同一个人。请求不得自行提交一个 `subjectKey` 就获得权限，后端必须从当前数据库账号生成并校验它。

JSON 不复制学号、姓名、密码、账号状态和教师权限。账号资料与权限始终读原表；绑定、SSO、反思提交和通知发送前均重新检查有效性。

### 4.2 当前状态与长期记忆

| 记录 | 最小内容 | 保留理由 |
| --- | --- | --- |
| `profile` | `warmth, directness, initiative, detail, enabled, version, lastStyleSeq, updatedAt` | 个人风格、关闭开关、并发控制、证据处理位置 |
| `affect` | `mode, intensity, reasonEventId, lastTransitionAt, expiresAt, cooldownUntil, manualOverride, version, updatedAt` | 情绪时效与冷却独立于长期画像 |
| `notifications/<platform>` | `enabled, eventTypes, quietHours, timezone, maxPerDay, optOutAt` | 按当前已有平台与偏好语义保存；不预建升级策略字段 |
| `memories/<memoryId>` | `type, content, source, confidence, status, validFrom, validUntil, version, createdAt, updatedAt`，删除时增加 `deletedAt` | 自动采集、更新、遗忘、来源与并发 |

不再有 `content_json` 套 JSON 字符串，直接保存对象。记录 ID 已由逻辑键表示时，值中不再重复保存 ID 与账号 ID；缺省的可选值省略，不为每个对象复制整套空字段。

记忆的删除标记需要保留足以防止再次自动采集的去重依据；可以清除原文内容，但不能直接删除后被旧对话再次学习。情绪到期只能改变情绪，不能清空画像或长期记忆。

JSON 化后不再依赖数据库 `CHECK`，由统一模型校验数值范围、枚举、时间与来源。画像和情绪保留各自版本，避免一次情绪自然过期使无关画像更新被覆盖。

### 4.3 聊天、反思与变化历史

| 记录 | 必要内容 |
| --- | --- |
| `turns/<turnId>` | `subjectKey, bindingId, bindingGeneration, sourceRef, seq, userText, assistantText, processed, discardedReason, createdAt` |
| `reflections/<reflectionKey>` | `subjectKey, bindingId, bindingGeneration, sourceTurnIds, evidence, profileBefore, profileAfter, result, createdAt` |
| `affectEvents/<eventId>` | `subjectKey, type, sourceRef, fromMode, toMode, intensityBefore, intensityAfter, reason, actor, createdAt` |

这里的对象键已经确定时不再存重复 `id`。反思键由账号、绑定代次和证据集合规范化计算；聊天来源唯一性按绑定代次与 `sourceRef` 检查，不能按聊天文本相同就去重。

反思链路：

1. 获取未处理证据及画像、情绪、记忆版本。
2. 在服务外进行 LLM 分析；正常聊天自动触发，不要求学生发送“保存记忆”。
3. 提交时重新验证账号有效、绑定代次、证据未处理以及相关业务版本。
4. 在同一 JSON 事务中更新记忆与当前状态、记录变化依据、标记证据已消费、保存反思回放结果。
5. 版本冲突则丢弃旧推断或重新分析；不能直接用旧 LLM 结果覆盖新状态。

历史与当前状态分开作为逻辑记录，避免每次更新画像都重写一个不断增长的历史数组。全局提交序号与聊天顺序也有不同职责，不能共用后让无关操作改变聊天处理位置。

### 4.4 绑定、凭证与防重放

| 记录 | 必要内容与约束 |
| --- | --- |
| `bindings/<bindingId>` | `platform, channelId, externalUserId, subjectKey, generation, status, boundAt, lastSeenAt`；外部身份三元组全局唯一 |
| `bindCodes/<codeHash>` | `subjectKey, issuedBy, expiresAt, usedAt`；有效绑定码只能消费一次 |
| `sso/<tokenHash>` | `bindingId, bindingGeneration, redirectPath, expiresAt, usedAt`；账号通过绑定推导 |
| `nonces/<nonceHash>` | `expiresAt`；只保存有效签名时间窗所需状态 |
| `requests/<scope>/<requestId>` | `requestHash, response, expiresAt`；同键异内容拒绝，同键同内容回放 |

外部身份唯一索引、账号有效绑定索引、凭证到期索引均在服务内从权威状态重建。所有检查与写入同一次串行提交，禁止“先读文件，之后另写文件”。

账号操作的幂等 scope 包含平台、渠道、外部身份、绑定代次与动作，回放前重新授权，重绑后不能读取旧账号的响应。尚未绑定的绑定请求按外部身份与绑定码摘要独立限定 scope，不能借请求重试跨账号复用旧结果。

绑定代次使用每次变更都不同的随机值，不依赖时间精度。重绑、撤销在一个 JSON 事务中改变代次，使旧 SSO、旧身份下的在途反思和旧领取凭证失效。对通知是重新按原接收账号寻找绑定，绝不跟随复用的绑定 ID 改发给新账号。

绑定码、SSO、会话凭证只保存哈希。签发端在内存中生成原始值，提交哈希；原始凭证不得写入日志、快照、审计或幂等回放结果。签发响应丢失时重新签发并撤销旧凭证。

nonce 在校验时间窗、请求体和签名后，必须持久化占用成功才能继续执行业务。重试可以换 nonce，但业务变更仍用原 `requestId` 防止重复执行。重启不能清空仍处于有效时间窗的 nonce；明显的服务器时间回退必须阻止凭证处理直至时钟恢复。

### 4.5 通知队列

`outbox/<eventKey>` 的最小内容：

```text
subjectKey
eventType
businessKey
payload
status                 pending / leased / sent / dead_letter / cancelled
attempts
nextAttemptAt
lease                  仅领取时存在：workerId / leaseToken / until / bindingId / bindingGeneration
sentAt                 发送成功时存在
lastError              失败时存在，裁剪并脱敏
createdAt
expiresAt              有业务截止时间时存在
```

- `eventKey` 由接收账号、事件类型和稳定业务键生成；不按每次扫描时间生成新键。
- `payload` 不重复保存接收账号和平台用户资料。平台、渠道、外部用户在领取时从有效绑定读取。
- 最大重试次数等默认规则放服务策略；只有事件确有不同覆盖值时才单独保存。
- 同一事务校验通知偏好、静默时段、日限额及租约，写入领取结果；并发领取需要将有效预占一并计入限额，不能只统计已发送条数。
- 每次领取生成新的 `leaseToken`。确认或失败同时匹配 token，避免同一 Worker 的旧请求误确认新租约。
- 发送前复核账号与绑定代次，成功后确认；崩溃后恢复过期租约，未绑定且未过期事件保持待处理。

日额度使用 `quotas/<subjectKey>/<platform>/<localDay>` JSON 控制记录，保存已预占的逻辑事件键，计数从集合推导，不重复存一个可漂移的总数。预占与领取同一事务；同一事件当日重试复用原名额，不再增加计数。为简化不确定发送结果的处理，预占后当日不退还名额，失败、取消、租约超时也保持占用；这可能使实际发送少于配置上限。清理终态通知不能清掉当天额度。额度限制逻辑通知数量，外部重复送达次数无法由本地严格控制。

提醒在领取与发送前还要读取 OA 实时状态，核对截止时间代次、节点状态和原接收账号；延期、已完成、重新审核等情况下取消失效提醒。生成新事件键不会自动取消旧 pending/leased 事件，实施时必须包含旧任务失效逻辑。

外部平台发送与本地 JSON 提交没有共同事务。发送成功、确认前崩溃可能导致重复发送；本版提供持久重试和稳定幂等键，平台支持时执行去重，不能承诺第三方消息严格只发送一次。

绑定复核完成到第三方接收之间仍可能发生重绑，代次屏障只能禁止新的旧代次放行，不能保证撤回已经交给平台的在途消息。

## 5. SQLite 与 JSON 之间的一致性

### 5.1 OA 业务成功后通知不丢

复用原有 `audit_logs` 的追加审计职责：

1. OA 发布、提交、审核等需要通知的业务变更，与其审计事件使用**同一个 SQLite 事务、同一个连接**提交。
2. 事件数据使用原 `after_data` JSON 保存必要来源标识，不新增 `payload_json` 列；不复制完整流程或文件。
3. 事件读取器按原日志 `id` 递增读取。
4. 将一批事件转换为确定的 `eventKey`，在**同一个 JSON 事务**中入队并推进读取位置。
5. OA 提交后读取器崩溃，可以恢复扫描；JSON 已提交而回复丢失，也不会重复入队。

原有 `audit_logs` 的字段是 `id, actor_id, action, entity_type, entity_id, before_data, after_data, reason, created_at`。本版使用这些现有字段，不把审计行更新为租约、重试或发送状态。

通知来源必须能确定事件发生时的接收账号代次。例如在 `after_data` 中保存必要的 `subjectKey` 与业务引用，不能仅保存一个数字账号 ID，再在补读时把它指向后来复用该 ID 的账号。接收人快照服务这个时间点的准确性，不复制姓名、权限或整份流程配置。

若现在某条路径是在业务提交后才另写审计，实施时必须改成同事务，否则本方案不能保证这条路径的通知来源完整。读取位置之前的原日志是否可清理，也必须纳入统一保留规则；未被 JSON 接收的事件不能提前删除。

到期提醒没有天然人工操作事件，可以扫描 OA 实时事实，以“账号、流程实例、节点、截止时间代次、提醒类型”生成稳定业务键。重扫只补缺，延期后不得复用已失效截止时间的旧提醒。

### 5.2 SSO 与原会话表

SQLite 会话与 JSON token 无法一次原子提交，因此明确采用“失败时拒绝访问，必要时重新获取链接”的语义：

1. 后端先核对原账号与权限，在内存生成新会话原始 token。
2. JSON 原子消费 SSO，同时保存短期会话签发意图，内容仅有会话哈希、账号引用与有效期。
3. 向原学生/教师会话表插入哈希，保持原 Cookie、权限及过期机制。
4. JSON 确认签发完成后才发送 Cookie。确认服务不可用或结果不明时，不向浏览器发 Cookie。
5. 未完成意图由恢复器按哈希撤销可能已经写入的会话；跨进程崩溃允许链接失效，不允许恢复为可再次消费。

签发意图只有 `pending → confirmed` 或 `pending → aborted` 两条原子转移。恢复器只能中止仍为 pending 的意图，不能补偿撤销 confirmed。已经 aborted 的意图即使发生迟到的 SQLite 插入，也只能持续清理，不能转回 confirmed 或返回 Cookie。

恢复器不能仅按一个短超时就与仍在写 SQLite 的签发请求竞争。需要签发租约和相应会话哈希的持续撤销记录：后端在插入前及回 Cookie 前确认意图有效；已放弃意图的哈希在原会话有效期内继续拒绝签发并重复清理，防止迟到写入。插入会话的 SQLite 事务还必须核对账号创建时间，禁止把旧意图写到复用数值 ID 的新账号。状态服务未恢复完成时，新签发的未确认会话不进入可用路径。

原始会话 token 在确认前只存在签发请求内存中，不返回浏览器，也不经 RPC 结果回放；因此不要求普通 OA 的每次会话校验都查询 JSON 服务。SSO 的跳转路径继续使用现有白名单，链接预览 GET 不消费凭证，实际消费维持显式确认语义。

已确认签发的 OA 会话沿用现有会话生命周期；普通解绑是否注销已登录 OA 会话须保持现有产品语义，不能把一次性链接撤销悄悄扩大成所有网页会话退出。

### 5.3 账号删除与 ID 复用

所有删除入口统一进入以下状态机：

```text
请求删除 → JSON 已冻结 → 原账号与业务已删除 → JSON 清理完成
```

- 先持久化删除意图，将该 `subjectKey` 标记为删除中，撤销绑定与凭证，取消待发通知，禁止新的反思提交。
- 随后执行原 SQLite 账号删除与现有 OSS 清理任务；保留原业务删除范围，不扩大到其他学生。
- 任一步失败均保留意图继续重试；不因进程重启自动解冻。删除请求在冻结后中断时，由恢复任务继续，不能依赖调用方再次点击。
- JSON 清理涵盖当前状态、记忆、聊天、反思、变化事件和幂等结果，随后压缩含这些内容的历史日志。
- 删除与外部发送同时发生时，已交给第三方的在途请求不能保证撤回；冻结后不得再领取新任务。
- 数值 ID 被新账号使用时，其创建时间不同，生成新的账号引用，不能继承旧 JSON。

直接执行数据库 SQL 删除无法与文件服务共同原子化。后台应定期按账号代次核对孤儿 JSON；所有实际授权仍重查原账号，避免孤儿状态被继续使用。

清理完成后保留不含聊天、记忆内容的最小删除记录，例如账号引用摘要与删除时间，阻止旧备份和迟到操作重建已删除主体；该记录与未完成删除意图由 JSON 服务维护，不建立新表。

## 6. 生命周期、体积和备份

| 数据 | 本版规则 |
| --- | --- |
| 暂存前文档 JSON | 维持浏览器工作区恢复与过期规则，不进入新建数据库表 |
| 文档原文与附件 | 继续复用 OSS；未暂存原文沿用 48 小时租期与扫描宽限；已暂存原文随流程引用保留 |
| nonce | 保留至签名接受窗口结束；不提前回收，过期后统一压缩 |
| 绑定码、SSO | 沿用当前业务有效期；单次消费后保留覆盖并发/重试窗口的凭证摘要 |
| 幂等结果 | 至少覆盖接口允许重试的窗口；凭证签发结果不包含原始值 |
| 当前情绪、画像、偏好 | 每账号有界；情绪 TTL 不影响其他状态 |
| 长期记忆 | 每条独立状态、版本和有效期；配额按条数与总字节控制，超限进入合并/归档，不默默遗忘有效事实 |
| 对话证据 | 延续每学生最近 100 条、最长 30 天的上限，并改为显式定时清理；未消费但超限的证据需记录丢弃原因 |
| 反思历史 | 延续每学生最近 500 条；回放窗口与证据保留应协调，不能提前清掉仍允许重试的结果 |
| 情绪事件 | 保留当前状态正在引用的依据，其他记录按明确历史窗口归档/清理；不先删依据留下悬空引用 |
| Outbox | 未完成事件不因日志轮转而删除；过期取消与死信有明确原因；终态去重摘要覆盖来源重放窗口 |
| 日志与检查点 | 按体积和恢复时长轮转/压缩；仅有墓碑不代表历史明文已物理清除 |

需要限制单条对话、单条变更与单次事务大小，拒绝超限输入，而不是在一次反思提交中生成无限 JSON。具体字节阈值在实现时结合现有 API 上限设置，不在本设计中编造吞吐或容量承诺。

快照和日志中不放文档二进制、完整 OSS 文件副本或长期有效的签名下载链接。文件引用仍为 OSS Key，临时访问地址按权限即时签发。

备份使用匹配的 SQLite 与 JSON 检查点，记录两边水位。因为没有跨存储事务，一致备份必须短暂冻结相关写入并排空签发等跨边界操作，再完成检查点与数据库快照。原文 OSS 沿用已有备份策略。

备份包含已删除账号的旧明文时，需要到期删除或受控密钥销毁策略；最小删除记录需另保留可恢复的最新副本，不能只跟着待恢复的旧备份一起回退，也不能随普通历史压缩删除。恢复旧备份后必须先应用最新删除记录和孤儿核对，再开放 Bot 与陪伴接口；无法取得最新删除记录时暂不开启这部分能力。

## 7. 迁移步骤

| 阶段 | 内容 | 完成条件 |
| --- | --- | --- |
| 1. 确定模型 | 固定 37 张保留清单、JSON 版本和各接口语义 | 13 张新增表全部有唯一数据去向，必要状态无遗漏 |
| 2. 建立 JSON 服务 | 单写入、事务日志、恢复、检查点、权限、定时清理 | 多 API/Worker 经过同一入口，重启后权威状态完整 |
| 3. 接入 SQLite 边界 | 原审计事务、事件水位、账号冻结删除、SSO 签发补偿 | 不依靠数据库和文件一起提交的假设 |
| 4. 冻结并迁移 | 暂停新增业务入口、通知领取、反思提交，排空在途操作；原 OA 可使用受控维护窗口 | 数据库快照与 JSON 初始检查点来源一致 |
| 5. 切换读写 | 导入绑定、偏好、状态、记忆、证据、反思、事件、幂等与通知；新读写仅访问 JSON | 没有长期双写，没有旧 SQL 后门继续更新新增表 |
| 6. 验证后移除 | 关闭旧建表和旧查询路径，删除 13 张表，更新导出/管理/删除工具 | 活跃业务库仅剩清单中的 37 张表；重启与空库初始化不再重建取消表 |

迁移细节：

- 绑定、记忆、聊天等现有 ID 能保留则保留，避免人为重写所有引用。
- 旧绑定码与 SSO 在切换时统一失效并重新签发，避免缺少新绑定代次的凭证继续使用；这是可见行为变化，需给出明确提示。原已登录 OA 会话维持既有生命周期。
- 有效 nonce 必须迁移，不能用“停机过一次”当作清空重放窗口的理由。
- 幂等回放中若有旧原始凭证，替换为已失效结果，不能原样复制到 JSON 日志。
- 先导入现有 Outbox，再以冻结时审计最大 ID 初始化读取水位；冻结后新事件继续从该水位读取。不能从零扫描后重复发送全部历史通知。
- 通知按原账号级去重与平台选择语义迁移，不自动向后来接入的平台补发历史已发送消息。
- 导出、数据库管理、账号删除和生命周期任务都改为调用 JSON 服务；只导出 SQLite 不再是完整备份。

观察期前的原数据库备份放在 D 盘受控目录，不等于在活跃库长期保留旧表。切换后若需要回滚，应再次冻结，把新 JSON 的有效变化反向导入后再切回；直接恢复旧数据库会丢失切换后的业务数据。

## 8. 后续实施的验收边界

1. 表清单为本版 37 张；取消的 13 张表不再初始化、查询或导出。
2. 单机多个 Worker 下，外部身份不能双重绑定，绑定码与 SSO 不能重复消费，nonce 重放被拒绝。
3. 在日志写入、返回成功、检查点切换等位置中断后，恢复结果符合已确认提交，不应用不完整尾部记录。
4. 旧反思不能覆盖新画像；一次提交不会只改情绪却漏记证据消费或反思结果。
5. 重绑后旧凭证和旧在途提交失效；账号删除后不残留可用身份，重用数值 ID 不继承旧数据。
6. OA 已提交事件在进程中断后可以补入通知；租约过期可以恢复，迟到确认不能误确认新领取。
7. 对外发送只承诺本地去重、可恢复重试及平台支持范围内的去重；不以测试结果宣称第三方严格只发送一次。
8. JSON 服务不可用时，普通 OA 仍按原表工作；相关 Bot 能力明确失败，不能静默降级成无持久化状态。
9. 原文 OSS、暂存前前端 JSON、暂存后 OA、自动采集个人记忆和变化依据均保持明确的数据归属。

本节是实施时必须验证的行为，本次设计没有运行测试或启动新服务。

## 9. 最终建议版

**数据库保留当前 37 张原仓库表；13 张新增表全部取消。新增业务统一进入一个服务端 JSON 状态服务，以 JSONL 事务日志保证多对象提交，以检查点控制恢复时间。**

存储分工固定为：

| 位置 | 唯一职责 |
| --- | --- |
| 原 SQLite 表 | 原有账号、OA、会话、审核、文件归属和审计；审计事件连接 OA 与通知 |
| 前端 JSON | 文档分析、候选编辑、暂存前恢复 |
| 服务端 JSON | Bot 身份与运行状态、通知、长期记忆、情绪、画像、证据与反思 |
| 原 OSS | 文档与附件二进制 |

本版不新增 Bot/陪伴数据库字段，不建立万能扩展表，不把全部历史塞进账号一行。代价是新增一套需要维护的 JSON 持久化服务，以及 SQLite/JSON 边界的恢复与补偿；它满足本次“只保留原表”的约束，但不能把减少 13 张表等同于减少同等数量的业务职责。

源码依据：上游表定义来自本地 `origin/main` 的建表语句；当前结构来自只读 `backend/storage/app.db`。关键行为可查 [Bot 凭证](/D:/Develop/Project/MoyinBot/moyin/backend/app/services/bot_integration.py:503)、[防重放](/D:/Develop/Project/MoyinBot/moyin/backend/app/services/bot_request_auth.py:241)、[通知领取](/D:/Develop/Project/MoyinBot/moyin/backend/app/repositories/bot_outbox.py:224)、[反思事务](/D:/Develop/Project/MoyinBot/moyin/backend/app/repositories/student_reflection.py:313)、[账号删除](/D:/Develop/Project/MoyinBot/moyin/backend/app/repositories/user_deletion.py:1)。
