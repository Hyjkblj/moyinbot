# astrbot_plugin_moyin

个人微信 / QQ 官方机器人 / 企业微信智能机器人私聊入口：绑定 Moyin 账号、查询流程/进度、获取一次性 H5 登录链接，并在普通对话中提供学生级的最小记忆、短期动态表达和 Moyin 业务上下文。复杂表单、答题卡、普通文件、扫描件及其删除/排序/替换均继续在 Moyin H5 中完成。QQ 首轮只接 WebSocket 消息列表单聊（C2C），企业微信智能机器人入站使用 `wecom_ai_bot` 统一 Webhook，主动通知可选用独立 `wecom-cli`。

记忆只按 Moyin 返回的 `accountId` 分区保存；模型不能决定学生身份。短期情绪状态只改变表达方式（例如先安抚压力、回答更简洁），不改变权限、业务状态，也不是心理诊断。自然语言业务上下文只用于回答“我的作业/流程/进度”等问题，实际查询、登录和打开流程仍通过现有 `/moyin` 指令。正式提交必须在 Moyin H5 内完成，使用 Moyin 原生字段校验、附件校验、截止时间、幂等和审核逻辑；插件不提供微信内填写、上传或提交作业的命令。

## 安装与配置

0.11.0 新增心理支持：普通私聊按话题使用经过审核的 AstrBot 原生知识库，`/moyin support` 打开学生自评与人工支持页面。无需安装额外 RAG 插件；随包知识及 WHO-5 都是尚不可启用的草稿。审核、独立加密配置、专门授权人员和代码复用分析见 [心理支持说明](../../docs/psychology-support.md)。

1. 后端配置至少 32 字节的随机 `BOT_API_KEY`、固定 `BOT_PUBLIC_BASE_URL`。正式环境要求 HTTPS；不得使用默认口令。
2. 将整个插件目录复制到 AstrBot 的 `data/plugins/astrbot_plugin_moyin`，或按 [服务器部署说明](../../deploy/server-moyin-online.md) 只读挂载。
3. 在插件配置中填写 `moyin_base_url`（容器内 `http://backend:8000`）、同一 `bot_api_key` 和唯一 `channel_id`（例如 `weixin-main-01`、`qq-main-01` 或 `wecom-main-01`）。`platform` 默认为 `weixin_oc`；QQ 选 `qq_official` 并填写 `adapter_id`；企业微信智能机器人选 `wecom_ai_bot` 并填写 AstrBot 实例 `adapter_id`。企业微信智能机器人不需要真实企业 ID，`channel_id` 就是 Moyin 内部的稳定隔离标识。QQ 官方机器人的“加好友”和消息列表单聊权限以 QQ 开放平台企业主体资质为前置条件。一个插件配置只服务一个所选平台/实例，切换平台或机器人账号时使用新渠道 ID；微信普通私聊可留空 `adapter_id`，定时任务必须填写。
4. 个人微信或 QQ 要启用 Outbox 通知投递时，将 `notification_worker_enabled` 设为 `true`；可按部署规模设置唯一的 `notification_worker_id`、轮询间隔和批量大小。企业微信智能机器人使用官方 CLI 主动私聊时，配置 `notification_transport=wecom_cli` 和独立 CLI 凭据后再开启 Worker；未配置 CLI 时保持关闭。固定 CLI 只向当前会话列表中可重新核对的单聊发送，不使用群推送 Webhook。
5. 微信选择原生 `weixin_oc` 适配器并扫码登录；QQ 选择官方 WebSocket；企业微信选择 `wecom_ai_bot` 并启用统一 Webhook。Moyin H5 的公网 HTTPS 地址仍需正常配置。企业微信智能机器人群聊只提示转私聊，不执行 Moyin 业务命令。
6. 超级管理员以已完成安全设置的 Moyin 教师会话调用 `POST /api/bot/bind-codes` 为学生单独发码。普通教师目前只能用该接口为自己生成教师绑定码，教师自助发码 UI 暂未提供。
7. 超级管理员可在 Moyin Web 的“用户管理 → 普通用户注册白名单”选择班级，预览整班后生成并下载逐人绑定码。仅为已注册且姓名匹配的正常学生发码，跳过项会说明原因。请将每条码单独分发给对应学生。
8. 学生在私聊发送 `/moyin bind <绑定码>`。新码未使用前长期有效，成功绑定一次后失效；重发会使该账号旧的未使用码失效，旧版本短期码仍按原时间到期。原码仅生成时展示，关闭页面后无法恢复。代码不会在群聊返回作业、身份或登录链接。
9. 管理员运行 `deploy/wecom_cli_pair.py` 从当前 CLI 单聊中选择学生会话并发送一次性配对码；学生完成 Moyin 绑定后，在同一私聊发送 `/moyin notify <配对码>`。配对码十分钟有效且只能使用一次。会话消失、不是单聊或 CLI 限流时，Outbox 按现有退避和死信策略处理。完整的官方 CLI 安装、授权、挂载和验收步骤见 [企业微信主动私聊通知指南](../../docs/wecom-cli-notifications.md)。

如启用 `persistent_memory_enabled`，先在 AstrBot 使用的 Python 环境安装 `integrations/astrbot_plugin_moyin/requirements-persistent-memory.txt`，并把 `persistent_memory_db_path` 指向独立的 D 盘目录。该索引只保存已确认记忆的派生向量和不可信文本，不能替代 Moyin 主库或绕过签名 API。

配置改动需要重载插件；插件卸载时关闭 HTTP 连接池。服务密钥和平台凭据不得放进消息、Git 或公开日志。

从 0.7.0 起，企业微信插件不再读取 `corp_id` 配置。升级旧配置时，把原来用于隔离的值迁移到 `channel_id`（推荐改成明确的内部值，例如 `wecom-main-01`），然后重新绑定学生；旧数据库绑定仍保存历史命名空间，不会自动迁移到新的渠道 ID。

## 支持的命令

第三阶段起，自然语言作业/进度上下文同时查询签名接口 `GET /api/bot/student/progress`，展示材料完成数、剩余数、逾期时长和 `not_started` 状态。预计完成时间只是近期完成速度的估计；未校准时不展示完成概率。教师风险评分与复核备注不会传给学生或 LLM。配套后端必须同步升级；默认最多注入 8 个流程摘要，原有学生记忆索引和通知发送器继续复用。

```text
/moyin help
/moyin bind <绑定码>
/moyin notify <主动通知配对码>
/moyin notifications on|off
/moyin unbind confirm
/moyin me
/moyin login
/moyin flows
/moyin status
/moyin open <流程ID>
/moyin remember <内容>
/moyin memory
/moyin forget <序号>
/moyin emotion
```

也可以在消息中提到 `Moyin` 并直接询问“是什么机器人”“怎么绑定”“怎么查作业”等常见问题；插件会返回固定的使用说明。其他自然语言仍交给 AstrBot 的普通对话处理，账号和作业数据不会因为关键词自动查询。

长期记忆、表达状态和主动联系偏好以 Moyin 后端的 `student_memory`、`student_affect_state`、`personality_events` 和 `notification_preferences` 为主库；JSON 文件只作为旧版本迁移期间的兼容缓存。插件通过签名 API 读取当前绑定学生的数据，解绑/换绑时清理派生缓存，不直接访问 Moyin SQLite。可选的 Persistent Memory 派生索引复用了固定版本的 LanceDB/BM25、时间衰减和访问强化实现，默认关闭，索引故障不会绕过主库权限。插件包含 Moyin Outbox 通知 Worker：开启 `notification_worker_enabled` 后，个人微信或 QQ 会领取发布、截止和审核事件，经当前 AstrBot 平台适配器发送后确认；企业微信智能机器人只有在配置独立 `wecom-cli` 发送器并完成学生配对后才启动该 Worker；消息推送 Webhook 仍不能定向学生。文件上传和正式提交由 Moyin H5 提供，不在插件内实现。

`login` 用于免登进入网页、完成初始密码修改和手机号绑定。未完成安全设置时 Bot 业务接口会拒绝查询和操作，网页仍使用 Moyin 原有权限与安全补全逻辑。SSO 链接默认 5 分钟有效；打开链接只显示确认页，点击登录才通过 POST 消费一次性 Token 并设置会话 Cookie。POST 必须携带匹配公共地址的 Origin；对于会省略 Origin 的嵌入式浏览器，仅当 Fetch Metadata 同时声明这是同源文档导航时才允许提交，跨站或无法证明同源的请求会被拒绝。个人微信必须先向 Bot 发过消息，AstrBot 才能保存该用户的上下文令牌并支持后续回复。学生收到作业提醒后，使用 `/moyin open <流程ID>` 打开 H5，在网页中填写表单、完成答题卡、上传或管理附件并点击正式提交。

`unbind confirm` 解除当前聊天身份，撤销该账号尚未使用的绑定码和 SSO 链接；不会注销已经建立的普通浏览器会话。管理员可调用 `POST /api/bot/accounts/{student|teacher}/{id}/revoke` 撤销该账号全部 Bot 绑定。误绑后应由管理员重新发码。

## 服务请求签名

个人微信插件使用精简的 `v2` 协议，不发送明文 `X-Moyin-Bot-Key`。插件发送：

- `X-Moyin-Bot-Channel`：管理员为 Bot 实例设置的 `channel_id`；
- `X-Moyin-Bot-User`：AstrBot 提供的用户 ID（QQ 为 C2C `user_openid`，不能用昵称或普通 QQ 号替代）；
- `X-Moyin-Bot-Timestamp`：Unix 秒；
- `X-Moyin-Bot-Nonce`：每次请求新生成的随机值；
- `X-Moyin-Bot-Signature`：HMAC-SHA256 十六进制签名。

签名原文为下面数组的 JSON（`ensure_ascii=True, separators=(",", ":")`），正文摘要基于实际发送的字节：

```text
["moyin-bot-v2", METHOD, RAW_PATH_WITH_QUERY, SHA256(BODY), CHANNEL_ID,
 USER_ID, TIMESTAMP, NONCE]
```

QQ 使用 `v3`，额外发送 `X-Moyin-Bot-Platform: qq_official` 并将平台加入签名原文：

```text
["moyin-bot-v3", METHOD, RAW_PATH_WITH_QUERY, SHA256(BODY), CHANNEL_ID,
 USER_ID, PLATFORM, TIMESTAMP, NONCE]
```

后端按平台头是否存在选择 v3/v2；平台头被篡改或删除会使签名失败。个人微信、QQ 和企业微信智能机器人绑定都按 `(channel_id, platform, user_id)` 区分。企业微信智能机器人使用后端兼容的 `v1` 请求头，插件把 `channel_id` 放入仍名为 `X-WeCom-Corp-Id` 的旧兼容字段，并签入消息 `from.userid` 和 `wecom_ai_bot` 平台字段；这里的值是 Moyin 内部命名空间，不是真实企业 ID。后端数据库列仍保留旧名称以兼容已有接口。个人微信和 QQ 的签名协议保持独立。企业微信入站仍使用 AstrBot 统一 Webhook；主动学生通知使用独立 `wecom-cli`，配对后只发送到当前可重新核对的单聊，不能把 `from.userid` 直接当作 CLI 会话键。

后端容忍默认 ±300 秒时钟偏差，持久化记录已用 nonce，重复请求被拒绝。服务间仍需可信内网或 HTTPS；签名保证完整性和来源，不加密正文，也不能抵御已获得服务密钥的攻击者。密钥轮换需同步双方并重启。当前未实现自动双密钥平滑轮换与业务限流。

HTTP 连接池会复用连接；网络异常返回脱敏提示。写操作不自动重试，避免网络超时后重复操作。插件当前不调用作业提交接口；提交结果、审核状态或结果不确定时，应到 Moyin 网页核对。

## 验证

本地必须先建立隔离 Conda 环境，详见 [PRD](../../docs/astrbot-moyin-wecom-prd.md)。HTTP 客户端离线测试：

```powershell
& .\deploy\run_isolated.ps1 -Project moyin -PythonArguments @('-m','pytest','-q','integrations/tests/test_moyin_client.py','--basetemp=D:\conda\envs\moyin-astrbot-prd\.cache\pytest-plugin','-p','no:cacheprovider')
```

命令从 Moyin 根目录执行。该测试不等于真实 AstrBot 插件加载或个人微信真机验收。
