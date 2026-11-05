# AstrBot 作为最终交互层的整体改动评估

日期：2026-11-02
状态：目标架构评估，未提交、未推送

## 结论

将 AstrBot 作为学生和教师的最终交互层是可行的，也是当前改动量最小、复用现有能力最多的方案。

目标边界应固定为：

```text
个人微信 / 其他消息平台
        ↓
AstrBot：收发消息、DeepSeek、记忆表达、命令、主动发送
        ↓ 受签名保护的 HTTP API
Moyin：身份、权限、流程、作业、截止时间、审核、文件、通知事实
        ↓
SQLite / OSS / 审核任务
```

AstrBot 是交互层，不应直接打开 Moyin SQLite，也不应自己判断学生身份、作业状态、截止时间或审核结果。Moyin 是业务事实和权限的唯一来源。

## 当前代码能直接保留的部分

当前本地插件已经覆盖了目标架构的大部分基础能力：

- `weixin_oc` 私聊入口和平台实例校验；
- Moyin 账号绑定、解绑和身份查询；
- HMAC v2 服务请求签名、防重放和连接池；
- `/moyin flows`、`status` 等查询命令；账号设置和 OA 填写统一由 Moyin 网页承接；
- 学生级记忆、动态表达模式和业务上下文注入；
- 群聊隔离、敏感记忆拒绝、缓存按学生账号隔离；
- 作业查询、提醒和 H5 入口跳转。

### 作业填写和提交的边界

微信聊天不承接作业编辑页面。以下四项能力明确不在 AstrBot 插件范围内：

- 在聊天窗口填写复杂表单；
- 在聊天窗口操作完整答题卡；
- 在聊天窗口上传普通文件或扫描件；
- 在聊天窗口删除、排序或替换扫描件。

学生收到作业提醒后，流程固定为：

1. 学生在微信中发送 `/moyin flows` 或询问待办；
2. AstrBot 调用 Moyin 只读接口，返回流程名称、节点状态、截止时间和 H5 入口；
3. 学生点击一次性 H5 链接，在 Moyin 页面完成表单、答题卡、文件和扫描件操作；
4. Moyin H5 使用现有学生接口保存草稿并执行校验；
5. 学生在 H5 点击正式提交，Moyin 后端完成权限、截止时间、字段、答题卡、文件、幂等和审核任务校验；
6. AstrBot 只负责查询提交结果并向学生解释状态，不能代替 H5 拼接提交数据或绕过 Moyin 校验。

正式提交使用 Moyin 原有业务 API（由 H5 调用），不是 AstrBot 新定义的微信作业格式：

```text
GET  /api/student/flow-instances/{instance_id}
PUT  /api/student/node-instances/{node_instance_id}/draft
POST /api/student/node-instances/{node_instance_id}/file
POST /api/student/node-instances/{node_instance_id}/scans
POST /api/student/node-instances/{node_instance_id}/submit
```

因此作业字段、答题卡题目、文件类型和大小限制仍由 Moyin 流程节点配置决定。当前不新增 `/moyin submit` 聊天命令；若未来需要“提交已保存草稿”，也必须先增加独立的确认、幂等和撤销保护接口，不能让模型直接调用 H5 提交接口。

这部分属于“交互层基础”，不需要把 AstrBot 上游源码改成 Moyin 专用版本，也不需要把数据库挂载给 AstrBot。

## 必须调整或新增的部分

### 1. 把业务查询从摘要升级为学生待办摘要

当前 `/api/bot/student/flows` 和 `/api/bot/student/instances` 适合回答流程级问题，但主动提醒需要更细的数据。建议新增一个只读接口，例如：

```text
GET /api/bot/student/summary
```

返回当前已绑定学生可访问的：

- 待完成节点；
- `effectiveDeadline`；
- 节点状态；
- 是否已提交；
- 审核状态和退回原因；
- 附件要求和缺失情况；
- 学生可见的流程名称。

内部数据库查询仍由 Moyin repository 完成，AstrBot 只接收最小必要字段，不接收密码、学号、内部权限范围或整份流程配置。

### 2. 正式通知 Outbox（本地已实现）

正式作业通知不能只靠 AstrBot 的 `future_task`。当前由 Moyin 在业务事务中写入事件，AstrBot 只负责领取和发送：

```text
bot_outbox
- id
- event_type
- account_role / account_id
- business_key
- payload_json
- status
- next_attempt_at
- attempts
- max_attempts
- lease_owner
- lease_until
- sent_at
- last_error
- created_at
```

`business_key` 用于去重，例如：

```text
deadline:<node_instance_id>:24h
review_rejected:<submission_id>:<attempt_no>
published:<flow_version_id>:<student_account_id>
```

事件必须和作业状态更新在同一数据库事务中产生，避免“作业已经发布但通知没有记录”。当前状态转换为 `pending → leased → sent`，可重试失败回到 `pending`，超过次数进入 `dead_letter`，解绑或撤销进入 `cancelled`；过期租约会在下一次领取时恢复。

### 3. AstrBot 增加通知投递 Worker

AstrBot 插件增加独立的投递任务，职责只有：

1. 从 Moyin 受保护 API 领取一批待投递通知；
2. 依据当前 `channel_id` 和绑定关系找到目标微信用户；
3. 调用 AstrBot/个人微信适配器发送；
4. 把成功、失败、暂不可达结果回写 Moyin；
5. 对可重试错误使用退避，对永久错误进入人工补偿状态。

Worker 不能直接读 `backend/storage/app.db`。当前 Compose 只给 backend 挂载数据库目录，这个隔离应保留。

由于个人微信发送凭据位于 AstrBot 内部，通知领取接口使用受限的 Bot Worker 身份，不能把普通学生的 `user_id` 当作全局拉取权限。当前实现：

- 在现有 HMAC v2 协议中使用 `worker:<id>` 身份，并限制为领取、成功回执和失败回写三个端点。

接口只返回当前 Bot 实例允许投递的通知，不返回全校通知或其他 Bot 的数据。

### 4. 领取时检查绑定和账号状态

Moyin 领取通知时检查：

- 当前绑定仍为 active；
- 学生账号仍启用；
- 事件没有被撤销或过期；

免打扰、退订和每日主动消息上限尚未接入，正式上线前需要补齐；当前 Worker 不声称已经提供这些控制。

解绑、换绑和管理员撤销必须让旧通知进入 cancelled/expired，不能继续发送给原微信用户。

### 5. 记忆和情绪状态的生产化迁移

当前 `student_state.json` 适合单机单进程验证。AstrBot 作为最终交互层后，仍可以保留“本地表达缓存”，但正式多学生部署应将以下数据迁移到 Moyin：

- 明确记忆；
- 用户表达偏好；
- 免打扰和主动通知设置；
- 最近主动联系时间；
- 主动消息配额和退订状态。

迁移后，AstrBot 每轮只获取当前学生的最小上下文，不保存全局学生数据，也不因为重启丢失业务状态。

## 交互方式的最终分层

| 交互内容 | 入口 | 权威来源 | 是否允许模型直接决定 |
|---|---|---|---|
| 普通问答、解释概念 | AstrBot + DeepSeek | 对话上下文 | 允许生成表达 |
| 记忆和称呼 | AstrBot 插件 / Moyin 状态 API | 当前学生状态 | 只能按用户明确指令写入 |
| 查询作业、流程、进度 | AstrBot 命令或自然语言 | Moyin API | 不允许编造 |
| 登录和打开流程 | AstrBot 生成一次性链接 | Moyin SSO | 不允许自行拼接链接 |
| 填写、答题卡、上传、正式提交 | Moyin H5 | Moyin 业务服务 | 不允许模型在聊天中代填、代传或绕过页面提交 |
| 发布、截止、审核通知 | Moyin Outbox → AstrBot Worker | Moyin 业务事务 | 不允许只靠模型判断 |
| 陪伴式问候 | AstrBot future task / Worker | 用户设置和安全策略 | 只能在授权策略内生成内容 |

## 主动聊天的重新定位

批准 AstrBot 为最终交互层后，主动能力应拆成两类：

### 正式业务通知

例如作业发布、截止提醒、审核退回、审核通过。这类消息必须走：

```text
Moyin 业务事务 → bot_outbox → AstrBot Worker → 个人微信
```

要求可追踪、可重试、可撤销、可审计。AstrBot 原生 `future_task` 不能单独承担这类职责。

通知事件应在 Moyin 的确定性业务状态变化处产生：流程发布时生成 `published` 事件，Moyin 按有效截止时间扫描生成 `due_soon`/`overdue` 事件，审核任务完成时生成 `review_rejected` 或 `review_approved` 事件。每个事件使用唯一 `business_key` 去重，例如 `deadline:<node>:<student>:24h`。

`bot_outbox` 需要保存学生账号、当前绑定、事件正文、状态、尝试次数、租约、下次重试时间、成功时间和最后错误。发布/审核事件与业务事务一起写入；截止事件由 Moyin 持久化 Worker 扫描生成。AstrBot Worker 领取事件后重新检查绑定和退订设置，通过 `weixin_oc` 发送，再把 delivered、retryable、blocked 或 cancelled 回写 Moyin。租约过期后可以恢复未完成事件，成功事件按业务键幂等跳过。

### 陪伴式主动聊天

例如“最近复习得怎么样”。这类消息可以使用 AstrBot 原生定时任务或主动聊天插件，但必须受以下限制：

- 学生主动开启；
- 可随时退订；
- 有免打扰时间和每日上限；
- 长期没有回复时自动暂停或降低频率；
- 不伪装成正式作业通知；
- 不因为动态情绪改变业务权限。

个人微信的 `context_token` 仍是硬限制：学生长期没有发消息时，AstrBot 可能无法主动发送。任务执行成功也不能直接等同于手机收到。

### 情绪化提醒的边界

可以把未交作业表达成轻度拟人化的“着急”或“认真催促”，但情绪只影响文案和提醒频率。触发条件必须来自 Moyin 的未提交状态、截止时间和审核结果，不能由模型猜测。建议使用 `supportive`、`focused`、`concern`、`firm` 四种表达模式，并让学生可以退订、设置免打扰和每日上限。禁止辱骂、羞辱、威胁、制造内疚、拒绝查询或改变作业权限。

例如：

```text
这份作业还没有提交，我有点着急，截止时间是今天 23:59。打开 Moyin 完成提交吧。
```

正式通知 Outbox 已连接发布、截止扫描和审核结果；通知模板根据业务状态选择轻度拟人化表达。`student_state.py` 的聊天情绪状态仍只根据聊天内容计算表达模式，不改变通知事实、权限或作业状态。

## 改动量评估

| 模块 | 当前状态 | 评估 |
|---|---|---|
| AstrBot 作为消息入口 | 已有 | 保留 |
| DeepSeek 对话 | 已有配置能力 | 保留 |
| 学生绑定与身份认证 | 已实现基础版 | 保留并补撤销联动 |
| 自然语言查询 | 已有最小版 | 扩展学生待办摘要 |
| H5 登录/填写/提交 | Moyin 已有 | 保留 H5，不迁移到聊天 |
| 直接数据库访问 | 未采用 | 明确禁止 |
| 正式通知 | 已实现本地闭环 | Outbox、截止扫描、Worker、回执和重试已完成；仍需真实个人微信送达验收 |
| 陪伴式主动聊天 | 可用 AstrBot 原生任务试验 | 先做单用户验证 |
| 记忆/情绪生产化 | 本地 MVP | 迁移到 Moyin 状态 API |
| 教师/管理员交互 | 仍使用 Moyin Web | 暂不迁移到 AstrBot |

## 可行性判断

- **AstrBot 作为最终交互层：约 95% 可行。** 现有接入、签名、绑定、命令和 H5 跳转已经覆盖主要路径。
- **学生查询、登录和流程引导：约 90% 可行。** 还需要补节点级待办和截止字段的接口。
- **正式作业主动通知：本地工程可行性约 90%–95%。** Outbox、投递 Worker、回执、去重、退避和租约恢复已经实现；剩余不确定性主要来自个人微信 `context_token` 的长期可达性，以及尚未完成真实账号端到端验收。
- **陪伴式主动聊天：单用户短时场景约 80% 可行。** 长时间不互动、多学生规模和稳定送达仍受 `context_token` 限制。
- **所有学校 OA 通用接入：不可按 95% 承诺。** 必须逐校确认 API、认证、附件和回调能力。

## 推荐实施顺序

1. 固定 AstrBot 作为唯一消息交互层，禁止直接挂载 Moyin 数据库。
2. 增加 `/api/bot/student/summary`，补充自然语言待办查询。
3. 在真实个人微信账号上验收已实现的 `bot_outbox`、通知事件和投递状态 API。
4. 实测个人微信 `context_token` 在最近互动、1 小时、24 小时和重新扫码后的行为。
5. 增加退订、免打扰、每日上限和通知类型设置。
7. 将记忆、偏好和主动设置迁移到 Moyin 后端。
8. 最后接入陪伴式主动聊天和更多 OA 连接器。

## 本地代码工作披露

本次本地代码已新增 Outbox、发布/截止/审核事件、通知投递 Worker、签名接口和定向测试；没有安装额外第三方插件、连接服务器或提交推送。真实个人微信主动投递仍需在目标账号上验收，且受 `context_token` 平台限制。
