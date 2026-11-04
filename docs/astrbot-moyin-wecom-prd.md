# AstrBot × Moyin × 个人微信作业集成 PRD

> 版本：0.5（通知闭环与情绪化表达边界版）｜更新日期：2026-11-02｜状态：通知闭环已完成本地实现，等待真实个人微信验收

## 1. 结论与本轮范围

推荐采用“个人微信作为入口、AstrBot 编排消息、Moyin 执行业务”的架构。学生在个人微信中查询作业、获取登录链接，在 Moyin H5 中填写、上传、提交和查看审核结果。教师继续使用 Moyin 教务后台。

本版本进一步确认：AstrBot 是最终消息交互层，负责微信收发、DeepSeek 对话、命令、记忆表达和主动消息出站；Moyin 后端是业务事实、权限、流程、截止时间、审核、文件和通知事件的唯一来源。AstrBot 不直接挂载或读取 `backend/storage/app.db`。详细改动评估见 [AstrBot 交互层架构评估](./astrbot-frontend-layer-architecture.md)。

服务器选择 Ubuntu 24.04 LTS + Docker Compose + Nginx HTTPS，单机单后端进程。个人微信使用 AstrBot 官方 `weixin_oc` 适配器和长轮询，不需要公网微信回调。Moyin H5 使用 `moyin.online`，AstrBot 管理后台通过 SSH 隧道访问。具体模板见 [服务器部署说明](../deploy/server-moyin-online.md)。

本轮已经继续编写身份安全、签名、防重放、SSO、撤销绑定、插件私聊限制、通知 Outbox/Worker 及部署模板。**本地代码不等于已经部署；真实个人微信、附件、模型和通知仍尚未完成端到端验收。**

关于“95%”：限定的一期路线在工程上可实施，但当前没有真实微信试点数据可以证明“95% 已达成”。95% 是约束范围内的交付目标，不是统计成功率，也不适用于任意学校 OA。以第 13 节的验收证据决定能否上线。

本轮不提交、不推送、不创建 PR。AstrBot 上游源码不做 Moyin 业务改造；插件保存在 Moyin 的 `integrations/astrbot_plugin_moyin`。

## 2. 业务目标与角色

### 2.1 要解决的问题

- 作业入口散落在群聊、网页和网盘，学生找不到待办。
- 教师需要反复答复“是否提交、是否通过、哪里需要修改”。
- 作业事实与聊天记录混在一起，难以确认当前状态。
- 后续希望逐个接入学校现有 OA，减少重复操作。

### 2.2 角色

| 角色 | 一期能力 | 当前限制 |
|---|---|---|
| 学生 | 私聊绑定、查询、进入 H5、查看提交结果 | 聊天内不填写表单、不操作答题卡、不上传或管理附件；正式提交在 Moyin H5 完成 |
| 教师 | 在原有后台创建、发布、审核、查看进度 | 插件暂未实现教师进度/审核命令 |
| 超级管理员 | 学生绑定码签发、账号绑定撤销、部署管理 | 当前为 API，尚无绑定管理 UI |
| 普通教师 | 为自己的教师账号签发绑定码 | 不允许为任意学生或其他教师发码 |

为降低越权风险，在没有经过验证的教师管理范围规则前，学生发码暂收紧到超级管理员。后续可按有效流程名单扩展。

## 3. 产品范围

### 3.1 一期目标

1. 个人微信私聊与账号绑定。
2. 查询本人可访问流程、已进入流程和进度。
3. 获取短时、一次性的 Moyin H5 登录链接。
4. 在现有 H5 完成表单、答题卡和已支持类型的文件上传、提交、审核反馈。
5. 发布、截止、提交和审核通知：发布、截止、审核通知的 Outbox 与可靠投递已完成本地实现，等待真实个人微信送达验收。
6. 权限、身份、安全审计和部署隔离。

### 3.2 微信作业提交边界与完整流程

微信消息层只负责提醒、查询和打开入口。复杂填写、附件处理、校验和正式提交均保留在 Moyin H5，四项聊天能力明确不纳入本项目：

- 在微信聊天中直接填写复杂表单；
- 在微信聊天中直接操作完整答题卡；
- 在微信聊天中上传普通文件或扫描件；
- 在微信聊天中删除、排序或替换扫描件。

一次作业的实际流程如下：

1. 教师在 Moyin 后台发布流程，学生获得有效名单授权。
2. 学生在微信私聊发送 `/moyin flows`、`/moyin status`，或直接询问待办。
3. AstrBot 通过签名 Bot API 查询学生可见的流程和实例，只返回流程名称、节点状态、截止时间及 H5 入口。
4. 学生发送 `/moyin open <流程ID>`，AstrBot 让 Moyin 按原有名单规则进入流程并签发一次性 SSO 链接。
5. 学生打开 H5，在网页中填写表单、完成答题卡、上传或管理扫描件，并保存草稿。
6. 学生在 H5 点击“提交”。Moyin 后端按原有规则检查身份、节点状态、截止时间、字段、答题卡、文件状态和幂等键，然后创建审核任务。
7. AstrBot 只查询并解释 Moyin 返回的流程/审核状态；通知 Outbox 完成后，再由 AstrBot 投递发布、截止、退回或通过提醒。

作业格式由 Moyin 流程节点配置定义，包括表单字段、题目和选项、必填规则、文件类型/大小限制及扫描件要求。AstrBot 不重新定义微信作业格式，也不把自然语言直接拼成提交 payload。

正式提交使用 Moyin 原有学生业务 API，由 Moyin H5 调用：

```text
GET  /api/student/flow-instances/{instance_id}
PUT  /api/student/node-instances/{node_instance_id}/draft
POST /api/student/node-instances/{node_instance_id}/file
POST /api/student/node-instances/{node_instance_id}/scans
POST /api/student/node-instances/{node_instance_id}/submit
```

本项目已经完成的是 AstrBot 插件、签名访问、身份绑定、查询和 H5 跳转接入；不是重新实现 Moyin 的表单、文件和提交业务。当前不提供 `/moyin submit` 聊天命令，避免误提交和绕过网页校验。

### 3.3 单独评估的后续能力

- 微信公众号、微信客服或外部联系人：与个人微信 Bot 的用户身份模型不同，需要另行设计。
- 微信聊天内代填、代传或代提交作业：本项目明确不提供，统一跳转 Moyin H5。
- 自然语言直接执行提交、改分、审核、批量催交等操作。
- 所有学校 OA 的一次性通用接入。
- PostgreSQL、多实例和外部任务队列：当前仍是 SQLite 单机方案。

### 3.4 自动通知闭环与情绪化表达

四类正式通知闭环已经在本地代码中实现。AstrBot 作为前端交互和消息投递工具，Moyin 仍是通知事实、学生状态和权限的唯一来源；真实个人微信送达仍需在目标账号上验收。

正式通知按下面的链路实现：

```text
Moyin 业务事务 → bot_outbox → AstrBot 通知 Worker → weixin_oc → 学生微信
```

通知事件和触发点：

| 通知 | 事实触发点 | 去重业务键示例 |
|---|---|---|
| 作业发布 | Moyin 发布流程，为已注册且在有效名单中的学生生成发布事件 | `published:{flow_version}:{student}` |
| 截止提醒 | Moyin 定时扫描已创建的流程实例，生成临近截止/逾期事件 | `deadline:{node}:{student}:{window}` |
| 审核退回 | 审核任务完成且结果为 rejected | `review_rejected:{submission}:{attempt}` |
| 审核通过 | 审核任务完成且结果为 approved | `review_approved:{submission}:{attempt}` |

`bot_outbox` 至少保存事件类型、学生账号、业务幂等键、正文数据、状态、尝试次数、租约时间、下次重试时间、成功时间和最后错误。发布和审核事件与业务状态在同一数据库事务写入；截止提醒由 Moyin 的持久化扫描任务产生，不能只依赖 AstrBot `future_task`。当前流程实例采用懒创建，因此学生首次进入流程后才会进入节点级截止扫描；发布事件负责先把学生带到入口。

推荐状态转换为：`pending → leased → sent`；可重试失败回到 `pending` 并设置退避时间，超过上限进入 `dead_letter`，解绑、撤销或事件过期进入 `cancelled`。Worker 重启时回收 `lease_until` 已过期的事件。

AstrBot Worker 负责领取事件、发送、指数退避重试和回写结果。Moyin 在领取时检查绑定和账号仍有效，撤销会取消尚未完成的事件；免打扰设置和每日主动消息上限尚未接入，正式上线前需要补齐。Worker 停机后根据过期租约恢复 pending 事件，已成功事件按幂等键跳过，避免重复通知。

个人微信仍有平台限制：`weixin_oc` 需要学生最近消息产生的 `context_token`。没有有效 token 时，AstrBot 不能保证主动发送成功；Worker 会把发送失败回写为可重试或死信，不能把 Worker 调用成功当成手机必达。

可以加入“Bot 有情绪”的表达，但建议把“生气”实现为轻度、可关闭的催促语气，而不是惩罚机制。情绪必须由 Moyin 的确定性状态触发：未提交节点、临近或已经超过截止时间、审核结果；不能由模型猜测。

建议状态和表达模式：

```text
on_time    → supportive
due_soon   → focused
overdue    → concern / firm
paused     → 不主动发送
```

示例文案：“这份作业还没有提交，我有点着急，截止时间是今天 23:59。打开 Moyin 完成提交吧。”可以使用“担心、着急、认真提醒”等拟人化表达，但必须允许学生退订、设置免打扰和限制每日次数；不得辱骂、羞辱、制造内疚、威胁、拒绝服务或改变业务权限。通知模板已经根据作业状态选择表达模式；`student_state.py` 的聊天情绪状态仍只改变对话表达，不改变通知事实或权限。

正式通知的作业名称、截止时间、审核结果和 H5 链接必须来自 Moyin 模板数据；DeepSeek 最多润色语气，不能修改事实、截止时间、链接或通知类型。

## 4. 预期用户体验

### 4.1 首次使用

1. 管理员在已登录 Moyin 会话中为学生生成绑定码，单独交付给本人。
2. 学生私聊机器人发送 `/moyin bind <绑定码>`。
3. 系统校验一次性绑定码，建立个人微信 `user_id` 与 Moyin 账号映射。
4. 学生发送 `/moyin login`，打开 H5。
5. 未完成初始密码修改、手机号绑定时，继续执行 Moyin 原有安全补全流程，Bot 不绕过这些门槛。

新绑定码未使用前长期有效，成功绑定一次后失效；重发将使该账号旧的未使用码失效。历史短期码保留原有效期。超级管理员按班级预览、生成及导出见 [批量发码设计](class-bot-bind-codes.md)，无需数据库结构迁移。SSO 链接默认 5 分钟有效且仅能消费一次。不得在群内分发绑定码或登录链接。

### 4.2 日常使用

```text
/moyin help                查看帮助
/moyin bind <绑定码>       绑定账号
/moyin me                  查看当前绑定
/moyin login               获取网页登录入口
/moyin flows               查询可访问的已发布流程
/moyin status              查询已有流程进度
/moyin open <流程ID>       进入流程并获取填写入口
/moyin unbind confirm      确认解除当前绑定
```

群聊只提示转到私聊，不返回身份、作业、进度或 SSO 链接。插件固定只处理 `weixin_oc` 私聊；多 Bot 部署时才额外校验本地适配器 ID。

`open` 仍要求有效名单授权和完成安全补全。写操作网络超时不会自动重试；用户应到网页核对最终结果。

## 5. 架构与职责

```mermaid
flowchart LR
    W[个人微信] -->|长轮询| A[AstrBot 个人微信适配器]
    A --> P[Moyin 插件]
    P -->|内网 HTTP + HMAC 签名| B[Moyin Bot API]
    H[学生 / 教师浏览器] -->|HTTPS| C
    C --> F[Moyin 前端与 API]
    B --> M[Moyin 既有业务逻辑]
    F --> M
    M --> D[(SQLite / OSS / 审核任务)]
    M --> O[通知 Outbox]
    O -->|领取、发送、回执| A
```

- AstrBot 提供渠道适配、命令和后续自然语言工具编排。
- Moyin 负责账号状态、名单授权、流程、附件、提交、审核和业务事实。
- 插件通过白名单 HTTP API 调用 Moyin，不直接访问 SQLite，不接收 Moyin 密码或浏览器 Cookie。
- LLM 和长期记忆不能授予权限、替代提交记录或自行判断审核结果。
- 接入层使用 `channel_id + user_id` 标识 Bot 实例和外部用户；不再向个人微信请求传递 `corp_id/platform/platform_id`。
- 当前一个插件配置对应一个个人微信 Bot。多 Bot 部署时为每个 Bot 分配独立 `channel_id`。

## 6. 服务接口与数据

### 6.1 已编写接口

| 方法 | 路径（均以 `/api/bot` 开头） | 用途 / 认证 |
|---|---|---|
| POST | `/bind-codes` | 教师 Cookie；学生码仅超级管理员，普通教师仅本人 |
| POST | `/bind/consume` | 签名服务请求，消费一次性绑定码 |
| GET | `/me` | 签名服务请求，查询绑定 |
| POST | `/unbind` | 签名服务请求，解除当前身份绑定 |
| POST | `/accounts/{student或teacher}/{id}/revoke` | 超级管理员 Cookie，撤销该账号全部绑定 |
| GET | `/student/flows` | 查询本人有效名单内流程 |
| GET | `/student/instances` | 查询本人流程实例 |
| POST | `/student/flows/{flow_id}/enter` | 按原有授权进入流程 |
| GET | `/student/instances/{instance_id}` | 查询本人实例 |
| PUT | `/student/nodes/{node_instance_id}/draft` | 保存草稿 |
| POST | `/student/nodes/{node_instance_id}/submit` | Moyin H5 正式提交节点，复用业务幂等键；当前不由聊天插件调用 |
| POST | `/student/nodes/{node_instance_id}/audit/retry` | 复用原有审核重试 |
| POST | `/sso-url` | 为已绑定账号签发受限 SSO 链接 |
| GET | `/sso/consume` | 打开不消费 Token 的登录确认页，避免普通链接预取提前消费 |
| POST | `/sso/consume` | 表单提交 Token，原子消费并建立普通 Cookie 会话 |

学生业务接口使用签名服务认证，并校验角色、启用状态、普通学生账号、初始密码和手机号门槛。插件目前只调用绑定、查询、进入和 SSO 相关接口；草稿、提交、审核重试 API 属于 Moyin H5 的原有业务链路，当前没有相应聊天命令，插件也不直接拼接或提交作业 payload。

### 6.2 新增数据

- `bot_bind_codes`：绑定码哈希、账号、签发人、到期/消费时间。
- `wecom_identity_bindings`：当前数据库中的兼容表；个人微信 v2 将 `channel_id/user_id` 映射到该表，后续可迁移为通用命名。
- `bot_sso_tokens`：Token 哈希、账号、绑定 ID、固定内部路径、到期/消费时间。
- `bot_request_nonces`：已用请求随机码的哈希与到期时间，服务重启后仍防重放。
- 审计复用 `audit_logs`：发码、绑定、签发/消费登录链接、撤销与部分业务失败，不存原始凭据。

兼容已有原型数据库时，会给旧 SSO 表补 `binding_id` 并废弃没有绑定来源的旧 Token。上线迁移前必须备份；该规则尚需真实旧库恢复演练。

## 7. 安全规则与未解决边界

### 7.1 本轮已实现

- `BOT_API_KEY` 至少 32 字节，仅服务端配置。不再接受旧版明文 `X-Moyin-Bot-Key` 鉴权。
- HMAC v2 签名覆盖实际 HTTP 方法、原始路径与查询串、正文摘要、`channel_id`、用户、时间戳和 nonce；后端仍兼容企业微信 v1 请求。
- 默认容忍 ±300 秒时差；已用 nonce 持久化，重复请求拒绝。两端需同步时间。
- 绑定码、SSO Token 仅存哈希；事务保证一次性消费。
- 停用或特殊学生账号不能消费绑定码或通过 Bot 访问业务。
- 学生业务保留改初始密码和绑手机号要求；SSO 只建立普通会话，不能豁免网页权限。
- SSO 采用精确角色路由白名单，拒绝编码、路径点段、跨角色和外部跳转；生产必须配置固定 HTTPS origin，不信任请求 Host 生成链接。
- 解绑/管理员撤销会使该账号未使用的绑定码、SSO 链接失效；旧链接不会因重新绑定而复活。
- Bot 成功和已处理错误响应设置 `no-store`、`no-referrer`；参数错误不回显绑定码或 Token。
- 登录链接的 GET 只打开确认页，点击后 POST 才消费 Token；确认页使用严格 CSP、禁用脚本与嵌入，不展示账号或作业数据。
- SSO POST 要求与配置公共 origin 一致的 `Origin`；若嵌入式浏览器省略 `Origin`，仅接受同时带有 `Sec-Fetch-Site: same-origin`、`Sec-Fetch-Mode: navigate` 和 `Sec-Fetch-Dest: document` 的同源文档导航。跨站、`null` 或无法证明同源的请求均拒绝且不消耗 Token，避免跨站强制登录。
- 插件只允许个人微信私聊；复用 HTTP 连接池，网络错误对用户脱敏。学生必须先向 Bot 发消息，AstrBot 才能保存微信上下文令牌并支持后续回复。
- 服务器模板限制内部 Bot API 的公网访问，并对 Bot 请求体设置代理层大小限制。

### 7.2 必须继续披露

- HMAC 不加密消息，也不能抵御服务密钥已泄露；仍需内网隔离/HTTPS、凭据权限和轮换。自动双密钥轮换未实现。
- SSO 当前仍是 Bearer 链接。普通 GET 预取不再消耗 Token，但转发和自动提交表单的安全扫描仍有风险；没有完成微信浏览器 OAuth 二次身份绑定，必须真实验证。
- 解绑不自动注销已经建立的普通浏览器会话。若账号失窃，应停用账号或使用原有会话管理流程，后续再做精确 SSO 会话撤销。
- 当前没有完整业务限流、失败签名审计、账号绑定管理 UI，以及所有业务写接口的统一审计覆盖。
- AstrBot 自身消息日志/历史可能包含绑定码或 SSO 链接；需在真实运行配置中关闭或脱敏，不声称已经验证。容器后端关闭 Uvicorn access log；Caddy 模板不启用访问日志。
- 所有文件、姓名、学号与审核结果按教育业务数据控制访问、保留和删除；是否发送给外部模型由学校授权和节点配置决定。插件的流程查询不需要调用模型。

## 8. 服务器部署方案

| 项目 | 选定方案 |
|---|---|
| 主机 | Ubuntu 24.04 LTS，试点建议 4 核 / 8 GB / 100 GB SSD |
| 容器 | Docker Compose v2，独立 Moyin 后端、前端、AstrBot 和 Caddy |
| 公网 | 80/443；SSH 限来源；不开放 8000、6195 |
| 域名 | `moyin.online` 提供 H5/API；个人微信长轮询不需要回调域名 |
| 回调 | 无个人微信公网回调；AstrBot 管理后台仍只通过 SSH 隧道访问 |
| 管理 | 6185 仅映射到服务器 `127.0.0.1`，使用 SSH 隧道 |
| HTTPS | Caddy 自动签发与续期，证书目录持久化 |
| 数据 | SQLite 与本地目录持久化；附件 OSS 独立备份 |
| 并发 | 单机单后端进程，暂不水平扩容 |

对于本方案，应为 Moyin H5/API 准备并绑定域名。个人微信接入本身不要求公网回调，但 H5 登录和 SSO 仍应使用 HTTPS；中国大陆服务器还需按实际云厂商处理备案。

部署模板已补前端 SPA 回退、后端审核脚本与文档运行依赖。模板的静态检查不等于镜像构建或服务器部署成功。Node/npm、AstrBot 镜像版本须与部署说明一起锁定和验收。

## 9. 本地依赖隔离

根据用户要求，使用 Miniconda 新建环境，不把依赖安装进 `base`：

| 环境 | Python | 用途 |
|---|---|---|
| `moyin-astrbot-prd` | 3.11.16 | Moyin 后端、API 和 HTTP 客户端测试 |
| `moyin-astrbot-poc` | 3.12.15 | AstrBot 专用运行/插件验证 |

两个环境实际位于 `D:\conda\envs`。Moyin 开发依赖限制 `httpx<0.28`、`pytest<8`，AstrBot 要求较新版本，不能混装。环境目录和真实密钥不进入 Git。

**用户要求：环境、依赖、下载缓存、构建临时文件与运行数据全部放 D 盘。** 新增 `deploy/run_isolated.ps1`，调用明确的 Conda 环境 Python，并将 TEMP/TMP、pip/uv、通用缓存和模型缓存设置到该环境的 `.cache`。同时设置 `PYTHONNOUSERSITE=1`，防止加载 C 盘 Roaming 中的用户包；退出后恢复调用进程的环境变量，不修改系统配置。

首次创建与 Moyin 安装命令（已存在环境时不要重新创建）：

```powershell
$env:CONDA_PKGS_DIRS='D:\conda\pkgs'
$env:TEMP='D:\conda\tmp'
$env:TMP=$env:TEMP
New-Item -ItemType Directory -Force $env:TEMP | Out-Null
conda create -p D:\conda\envs\moyin-astrbot-prd python=3.11 -y
conda create -p D:\conda\envs\moyin-astrbot-poc python=3.12 -y
# 在 moyin/backend 下；环境已存在，不要重复 create
& ..\deploy\run_isolated.ps1 -Project moyin -PythonArguments @('-m','pip','install','-e','.[dev]')
```

测试和验证也使用显式环境，不依赖当前终端恰好激活了哪个 Python：

```powershell
# moyin/backend
& ..\deploy\run_isolated.ps1 -Project moyin -PythonArguments @('-m','pytest','-q','tests/test_bot_integration.py','tests/test_bot_request_auth.py','tests/test_bot_client_roundtrip.py','tests/test_bot_schema_migration.py','--basetemp=D:\conda\envs\moyin-astrbot-prd\.cache\pytest-check','-p','no:cacheprovider')
# moyin 根目录
& .\deploy\run_isolated.ps1 -Project moyin -PythonArguments @('-m','pytest','-q','integrations/tests/test_moyin_client.py','--basetemp=D:\conda\envs\moyin-astrbot-prd\.cache\pytest-plugin','-p','no:cacheprovider')
```

本机成功安装使用环境内的 uv 和单次清华镜像地址，未改全局 pip 配置，也没有修改项目依赖约束。uv 必须带显式 `--python D:\conda\envs\对应环境\python.exe`，避免误选当前终端的 base 环境。等价操作是在上述隔离脚本中调用 `-m uv pip install --python ... --default-index https://pypi.tuna.tsinghua.edu.cn/simple`；Moyin 参数为 `-e .[dev]`，AstrBot 在其仓库下参数为 `-r pyproject.toml --group dev`。

Windows 的 `conda run` 在捕获中文失败输出时曾触发 GBK 编码错误，因此这里使用隔离脚本直接运行已创建环境的 Python。系统 Docker/LibreOffice 安装、容器镜像构建与本地 Conda Python 环境是不同层面的动作。

## 10. 当前代码工作清单

以下均为本地未提交工作，包含前一版原型及本轮完善：

| 文件 / 目录 | 工作内容 |
|---|---|
| `backend/app/api/routes/bot.py` | 白名单 API、角色/安全门槛、发码限制、解绑/管理员撤销、响应脱敏与 SSO |
| `backend/app/services/bot_integration.py` | 一次性绑定/登录凭据、身份映射、事务消费、撤销、角色路由校验及审计 |
| `backend/app/services/bot_request_auth.py` | HMAC、请求完整性、时钟校验与持久 nonce 防重放 |
| `backend/app/core/database.py` | 集成表、nonce 表和旧 SSO 表兼容升级 |
| `backend/app/core/config.py`、`backend/.env.example` | 服务密钥、固定公网 origin、TTL、请求上限与时差配置 |
| `backend/app/api/router.py` | 挂载 Bot API |
| `backend/tests/test_bot_integration.py` | 身份、安全门槛、越权、撤销、过期、并发消费及 SSO 回归 |
| `backend/tests/test_bot_request_auth.py` | 正文/路径/身份篡改、过期、防重放、并发和请求上限 |
| `backend/tests/test_bot_client_roundtrip.py`、`test_bot_schema_migration.py` | 真实 ASGI 接口往返和旧 SSO 表兼容升级 |
| `integrations/astrbot_plugin_moyin` | 私聊命令、平台实例校验、HMAC HTTP 客户端、配置与说明 |
| `integrations/tests` | 插件客户端签名、错误脱敏与配置测试 |
| `integrations/install_astrbot_plugin.sh` | 将插件复制到 AstrBot 数据目录 |
| `deploy/docker-compose.integration.yml` 等 | Compose、HTTPS、域名、回调隔离与部署说明 |
| `deploy/run_isolated.ps1` | D 盘 Conda 环境启动、缓存隔离与禁用用户 site |
| `backend/Dockerfile` | 审核脚本、LibreOffice/字体、审核运行时和日志配置 |
| `frontend/Dockerfile`、`frontend/nginx.conf` | 前端镜像与 SPA 路由回退 |
| `.gitignore` / `.dockerignore` | 排除运行数据、密钥与构建无关文件 |

没有增加绑定管理前端页面。学生 `/student/flows/{id}` 复用已有路由；Moyin 与 AstrBot 仍是独立进程/容器。

## 11. 验证结果与证据

以下为 2026-10-31 的实际执行结果；所有最终验证均使用 D 盘隔离环境并禁用用户 site。

| 验证项 | 结果 | 边界 |
|---|---|---|
| Moyin、AstrBot 两个 Conda 环境与依赖安装 | 完成，双方 `pip check` 通过 | 无真实模型/平台凭据 |
| Moyin app import / OpenAPI | 通过，159 个路径 | 不代表每个业务接口均有端到端测试 |
| Bot 业务/安全集成测试 | 36 passed | 含来源校验、停用、权限、SSO、撤销、并发和过期 |
| 请求签名测试 | 13 passed | 正文/身份/路径篡改、重放与并发 |
| 插件 HTTP 客户端→真实 ASGI 路由往返 | 1 passed | 无外部网络，非个人微信真机 |
| 旧 SSO 表升级与重复初始化 | 1 passed | 模拟旧表；不是生产备份恢复演练 |
| 插件 HTTP 客户端测试 | 8 passed | 签名、配置与错误脱敏 |
| 真实 AstrBot Main 类命令策略测试 | 27 passed | FakeEvent/客户端；群聊/来源/命令限制，不发送消息 |
| 新增代码 Ruff、Git 空白检查 | 通过 | 未宣称整个上游仓库 lint 全通过 |
| AstrBot `main.py --help` | 通过 | Python 3.12 独立环境 |
| AstrBot 个人微信/安全相关测试 | 8 passed | 选定测试文件，非上游全量测试 |
| AstrBot 本地启动、插件实际加载 | HTTP 200，加载插件 0.2.0 成功 | 仅 `127.0.0.1:6186`，测试进程已停止 |
| Compose 配置解析 | 通过 | 没有 Docker 镜像构建和容器运行 |
| Caddy v2.11.7 配置语义校验 | `adapt --validate`、`validate` 通过 | 官方二进制摘要已核对，工具/日志在 D 盘；未启动站点 |

新增集成相关测试共 **86 项通过**，不是全仓库测试通过声明。Moyin 当前实测环境为 FastAPI 0.162.0、Starlette 1.10.0、httpx 0.27.2、pytest 7.4.4；TestClient 存在一条非失败的 httpx 弃用警告，后续升级需与项目版本约束统一处理。

扩展执行现有 `test_role_auth.py` 和 `test_health.py`：8 passed、1 failed。失败项是 `test_student_prefixed_routes_preserve_student_authentication`，期待无白名单注册返回 201，实际返回 403。已在未修改的基线提交 `0f65e14` 的独立 D 盘副本复现同样失败；不是本次 Bot 改动新增的回归。本轮不降低现有注册白名单门槛。

AstrBot 运行数据与启动日志位于 `D:\conda\envs\moyin-astrbot-poc\.runtime\astrbot-smoke`，复用了本地已有 WebUI 静态文件。未使用真实个人微信、公网域名、服务器或 DeepSeek，未完成真实扫码、移动浏览器 SSO、OSS 文件或通知闭环。

首次 uv 安装曾使用 C 盘默认缓存并因空间不足失败；随后全部切换到 D 盘。自动审批以 `blocked by policy` 拒绝清理本轮 C 盘缓存，也拒绝删除工作区 D 盘生成缓存，因此这些缓存尚未清理，没有绕过或删除其他任务缓存。后续隔离脚本避免再使用 C 盘缓存。

## 12. 未完成问题与风险登记

优先级：P0 阻止上线；P1 必须在小规模试点扩大前处理；P2 后续增强。

| 级别 | 问题 | 影响与下一步 |
|---|---|---|
| P0 | 真实平台/浏览器未联调 | 校验回调、UserId、SSO Cookie、客户端预取和移动端兼容 |
| P0 | 真实个人微信通知送达未联调 | 本地 Outbox、重试、去重和停机恢复已实现；仍需用真实 `weixin_oc` 账号验证 `context_token`、消息送达和失败回写 |
| P1 | 真实旧库备份恢复尚未演练 | 新签名、撤销、模拟旧表升级和应用加载已通过本地测试，仍需生产数据副本恢复演练 |
| P1 | 一次性 Bearer 链接与 AstrBot 日志风险 | 真实预取测试、消息日志脱敏，必要时改成 OAuth 校验消费 |
| P1 | 限流与凭据轮换不完整 | 增加分主体限流、告警与轮换步骤 |
| P1 | 撤销不注销现有浏览器会话 | 明确账号失窃处置，后续跟踪 SSO 会话 |
| P1 | 管理 UI、教师管理范围和全量审计缺失 | 目前管理员通过 API 操作，逐步补页面与范围授权 |
| P1 | 文档系统依赖和 OSS 未真实验收 | 验证 DOCX、图片、大小限制、上传、下载和审核 |
| P1 | Docker 镜像/Node 版本尚未完成构建验证 | 服务器锁定版本并完成镜像启动与文档渲染验收 |
| P1 | SQLite/进程内任务依赖单机 | 单进程试点；扩大规模前压测与迁移评估 |
| P1 | 原有注册回归用例与当前白名单策略不一致 | 基线同样失败；更新测试准备数据并独立回归，不能绕过注册安全规则 |
| P2 | 自然语言工具、教师命令未实现 | 先只读工具，写操作显式授权与业务幂等 |
| P2 | 多学校 OA 没有逐个确认接口 | 一校一连接器，不做任意 OA 兼容承诺 |

已处理的上一版问题：`Response` 引用错误、停用账号漏拦截、教师任意学生发码、SSO 路由前缀过宽、静态请求头身份、缺少解绑、群聊返回凭据及每次请求新建客户端。上述“已处理”指代码实现，最终以测试和真实平台验收为准。

## 13. 验收与实施顺序

### 阶段 A：隔离环境与本地回归（本轮执行）

- [x] 两个 Miniconda 独立 Python 环境。
- [x] 编写签名、权限、撤销、SSO 与插件私聊安全改造。
- [x] 编写服务器 Compose/HTTPS/域名模板。
- [x] 完整依赖安装、应用 import、OpenAPI、health 与新测试通过。
- [x] AstrBot 隔离环境启动和实际插件加载验证。
- [x] 更新准确测试证据与剩余问题；原有 1 项注册测试失败单独披露。

### 阶段 B：真实个人微信与服务器试点

- 提供服务器、真实域名、个人微信扫码账号和管理员测试账号；不把密钥写进 PRD。
- 锁定镜像版本，构建并启动，完成证书和可信域名验证。
- 用 1 个流程、2 个学生完成：发码 → 私聊绑定 → 安全补全 → 查作业 → H5 保存/上传/提交 → 审核/退回/重交。
- 越权账号、停用账号、过期链接、重复消费、错误签名和群聊入口均被拒绝。
- 未绑定人员不会得到他人数据，文件签名下载继续受 Moyin 权限控制。
- 展开基于实测流量的性能验收：至少 100 次查询/回复样本，目标成功率 ≥99%、普通查询 p95 ≤3 秒；记录样本和故障，不把目标当作已测指标。

### 阶段 C：通知闭环

- 设计 `bot_outbox`：事件、业务 ID、幂等键、接收人、状态、租约、重试、失败原因与人工补偿。
- 写入业务事件与发送解耦；至少一次投递，消费幂等；不能仅依靠内存定时器。
- 验证实际个人微信适配器的长轮询、上下文令牌续期、主动发送能力和接收者有效性。
- 测试停机恢复、超时、重复发送、撤销绑定、名单撤销及截止提醒去重。
- 完成通知后，才把“收发作业与提醒闭环”标记完成。

### 阶段 D：对话模型与 OA 连接器

AstrBot 是可接模型的 Agent/机器人框架，不等于 DeepSeek 本身。接入 DeepSeek 需要合法可用的 API/Provider 配置；长期记忆还需单独验证保存、召回、删除和用户隔离。情绪化或类人效果不作为作业正确性的依据。

先提供只读工具（本人作业、当前状态、教师授权进度），事实来自 Moyin API。写操作仍由确定性业务和权限执行。

每个 OA 先确认官方 API、认证、唯一用户 ID、附件和回调方式、内网连通及授权范围，再实现连接器。无接口、验证码或页面自动化的系统另行评估。

## 14. 交付状态

所有改动保留在当前本地 Moyin 工作树；不提交、不推送、不修改远端。真实外部凭据、服务器部署和平台通知仍是待完成工作，不能把本 PRD 或原型当作生产验收报告。

## 15. 最小实践实现（2026-11-01）

在不引入第三方记忆插件的前提下，`integrations/astrbot_plugin_moyin` 已增加一套最小学生陪伴层：

- **认主**：每次自然语言请求先通过 Moyin `/api/bot/me`，只接受已绑定的 `student` 身份；模型不能根据昵称或聊天内容选择账号。群聊和非个人微信入口不注入学生上下文。
- **记忆**：按 Moyin `accountId` 分区保存明确记忆，支持 `/moyin remember`、`/moyin memory`、`/moyin forget`；记忆做去重、数量上限、敏感凭据拒绝和原子 JSON 写入。
- **动态情绪**：根据近期消息中的压力、进展和表达偏好选择 `supportive`、`gentle`、`encouraging`、`focused`、`steady` 表达模式，并按时间衰减；只改变语气，不改变权限、业务状态，也不是心理诊断。
- **业务锚定**：检测作业、流程、OA、待办、提交、截止、审核、成绩、附件、课程等关键词时读取当前学生的流程和实例摘要，作为本轮临时上下文；查询、进入流程通过 Moyin 指令，填写、上传、扫描件管理和正式提交统一在 Moyin H5 完成。
- **模型安全**：记忆、偏好和业务名称以 JSON 标记为“不可信数据”，不注入服务密钥、绑定码、签名、学生内部 ID；业务快照缓存键包含学生账号，绑定/解绑/进入流程后清理。

本实现的状态文件位于 AstrBot `data/plugin_data/astrbot_plugin_moyin/student_state.json`，属于单机单进程 MVP：明文、无跨进程锁，解绑不会自动清理历史状态。扩展到多学生生产环境前，应把状态迁移到 Moyin 数据库，增加账号撤销清理、事务/锁、审计和备份。通知 Outbox、发布/截止/审核事件、Worker 回执、退避、死信和停机恢复已在本地实现；真实个人微信送达仍需在目标账号上验收。新增通知、状态、命令与客户端测试已通过；完整后端测试仍需按部署环境复跑。
