# astrbot_plugin_moyin

个人微信 / QQ 官方机器人 / 企业微信智能机器人私聊入口：绑定 Moyin 账号、查询流程/进度，并在普通对话中提供学生级的自动记忆、个性化表达和 Moyin 业务上下文。复杂表单、答题卡、普通文件、扫描件及其删除/排序/替换均继续在 Moyin H5 中完成。QQ 首轮只接 WebSocket 消息列表单聊（C2C），企业微信智能机器人入站使用 `wecom_ai_bot` 统一 Webhook，主动通知可选用独立 `wecom-cli`。

记忆只按墨印返回的 `accountId` 分区保存；模型不能决定学生身份。正常私聊会自动整理可长期使用的记忆和个性化表达，学生无需发送开启、保存或删除命令；可用自然语言或语音转写询问“你记得我什么”查看。0.12.0 起，自然语言与 `/moyin` 命令共用业务动作：可以直接说“怎么绑定”“查看我的作业”“实验报告进度怎么样”；先列出作业后，还可接着说“第二个”“还差几项”“什么时候截止”。正式填写和提交必须在墨印网页完成。

自然语言默认启用（`nl_routing_mode=enabled`）；可选 `read_only`、`shadow`、`off`。明确规则不额外调用模型，歧义查询使用 `nl_provider_id` 指定的模型，留空复用当前会话提供商。纯语音在 AstrBot STT 配置正常时使用同一入口；绑定码和通知配对码必须用文字发送。

“怎么绑定”会引导提供一次性绑定码，五分钟内可直接发送码；“我要解绑墨印”会解释影响，两分钟内回复“确认解绑”才执行，普通“好”不能确认。通知开关仅作用于当前平台渠道，并保留原有免打扰和限额；其他渠道及单个作业提醒不自动扩展处理。业务焦点默认十分钟，换话题、换绑、取消或重载后重新确认。中文产品名称统一为“墨印”，`Moyin` 为英文标识。

该版本需同步更新墨印后端：新增 `GET /api/bot/student/work-summary`、通知开关的 enabled-only PATCH，以及绑定版本前置校验与幂等记录。后端摘要直接读取真实节点状态和截止时间，不推进流程，也不传递草稿、答案、内部风险或完整审核数据；具体缺失材料当前标为 unknown，聊天会提示到网页查看。详细设计见 [自然语言路由设计](../../docs/astrbot-moyin-natural-language-routing-design.md)。

## 安装与配置

0.11.1 保留普通私聊按话题检索经审核的 AstrBot 原生心理知识库；移除 Web 自评、人工支持队列及 `/moyin support` 页面入口。无需额外 RAG 插件，随包知识卡仍为待专业审核的草稿。审核、导入和数据库清理部署说明见 [心理知识说明](../../docs/psychology-support.md)。

1. 后端配置至少 32 字节的随机 `BOT_API_KEY`、固定 `BOT_PUBLIC_BASE_URL`。正式环境要求 HTTPS；不得使用默认口令。
2. 将整个插件目录复制到 AstrBot 的 `data/plugins/astrbot_plugin_moyin`，或按 [服务器部署说明](../../deploy/server-moyin-online.md) 只读挂载。
3. 在插件配置中填写 `moyin_base_url`（容器内 `http://backend:8000`）、同一 `bot_api_key` 和唯一 `channel_id`（例如 `weixin-main-01`、`qq-main-01` 或 `wecom-main-01`）。`platform` 默认为 `weixin_oc`；QQ 选 `qq_official` 并填写 `adapter_id`；企业微信智能机器人选 `wecom_ai_bot` 并填写 AstrBot 实例 `adapter_id`。企业微信智能机器人不需要真实企业 ID，`channel_id` 就是 Moyin 内部的稳定隔离标识。QQ 官方机器人的“加好友”和消息列表单聊权限以 QQ 开放平台企业主体资质为前置条件。一个插件配置只服务一个所选平台/实例，切换平台或机器人账号时使用新渠道 ID；微信普通私聊可留空 `adapter_id`，定时任务必须填写。
4. 通知 Worker 默认启用；可按部署规模设置唯一的 `notification_worker_id`、轮询间隔和批量大小。企业微信智能机器人使用官方 CLI 主动私聊时，还必须配置 `notification_transport=wecom_cli` 和独立 CLI 凭据，并完成学生会话配对；默认开启不会绕过收件人映射。固定 CLI 只向当前会话列表中可重新核对的单聊发送，不使用群推送 Webhook。
5. 微信选择原生 `weixin_oc` 适配器并扫码登录；QQ 选择官方 WebSocket；企业微信选择 `wecom_ai_bot` 并使用 HTTP 回调或长连接。Moyin H5 的公网 HTTPS 地址仍需正常配置。群内个人业务命令提示转私聊；0.14.0 新增下述企微群文档解析。
6. 超级管理员以已完成安全设置的 Moyin 教师会话调用 `POST /api/bot/bind-codes` 为学生单独发码。普通教师目前只能用该接口为自己生成教师绑定码，教师自助发码 UI 暂未提供。
7. 超级管理员可在 Moyin Web 的“用户管理 → 普通用户注册白名单”选择班级，预览整班后生成并下载逐人绑定码。仅为已注册且姓名匹配的正常学生发码，跳过项会说明原因。请将每条码单独分发给对应学生。
8. 学生在私聊发送 `/moyin bind <绑定码>`。新码未使用前长期有效，成功绑定一次后失效；重发会使该账号旧的未使用码失效，旧版本短期码仍按原时间到期。原码仅生成时展示，关闭页面后无法恢复。代码不会在群聊返回作业、身份或登录链接。
9. 管理员运行 `deploy/wecom_cli_pair.py` 时，工具会从 Moyin 读取学生姓名并与当前 CLI 单聊名称做精确候选匹配；唯一匹配只会预选，仍需管理员确认，同名或未匹配时必须手动选择并确认。非交互指定的会话名称不一致但确认是昵称或备注时，才追加 `--allow-name-mismatch`。配对消息仍使用一次性配对码；学生完成 Moyin 绑定后，在同一私聊发送 `/moyin notify <配对码>`。配对码十分钟有效且只能使用一次。会话消失、不是单聊或 CLI 限流时，Outbox 按现有退避和死信策略处理。完整的官方 CLI 安装、授权、挂载和验收步骤见 [企业微信主动私聊通知指南](../../docs/wecom-cli-notifications.md)。

如启用 `persistent_memory_enabled`，先在 AstrBot 使用的 Python 环境安装 `integrations/astrbot_plugin_moyin/requirements-persistent-memory.txt`，并把 `persistent_memory_db_path` 指向独立的 D 盘目录。该索引只保存已确认记忆的派生向量和不可信文本，不能替代 Moyin 主库或绕过签名 API。

配置改动需要重载插件；插件卸载时关闭 HTTP 连接池。服务密钥和平台凭据不得放进消息、Git 或公开日志。

从 0.7.0 起，企业微信插件不再读取 `corp_id` 配置。升级旧配置时，把原来用于隔离的值迁移到 `channel_id`（推荐改成明确的内部值，例如 `wecom-main-01`），然后重新绑定学生；旧数据库绑定仍保存历史命名空间，不会自动迁移到新的渠道 ID。

## 支持的命令

### 企业微信群文档

0.14.0 需同时更新 AstrBot 的 `wecom_ai_bot` 文件接收实现和墨印后端 `POST /api/bot/documents/parse`。实际收到的文件回调会下载、解密为标准 `File`；插件只读取适配器受控临时目录中的文件，将字节通过原服务签名发送给墨印已有 DOCX／文本 PDF 解析器。无需新增密钥或学生绑定，不更改业务数据库结构。

`group_document_enabled` 默认启用，`group_document_group_ids` 默认为空（允许该适配器实际收到文件的群），可填写目标群 ID 限定范围。单条最多 3 份、合计 50 MiB；只支持 DOCX 与文本 PDF，旧 DOC 需另存为 DOCX，扫描 PDF 需先 OCR。失败明确提示，不会宣称已读正文。

群内单发文件会回复接收结果，随后 15 分钟内可 @墨印 提问；同轮文件加问题也可继续模型回答（以平台实际投递的形式为准）。正文只保存在内存，按适配器和群 ID 隔离，最多 8 个群、每群 3 份文档、模型可见合计 20000 字符，截取时明确标记。重载后清空；文件事件结束后删除临时二进制，并有适配器 TTL／容量兜底。

群通路不查询学生身份或个人记忆，正文仅作为不可信参考数据；已处理的 `File` 不再进入 AstrBot 默认文件提取，避免重复解析和本地路径注入。本版覆盖文件接收与解析，群通知自动创建 OA、发布和定时提醒属于后续业务。机器人不能拉取任意群历史附件，真实群是否投递文件回调仍需服务器实测。完整验证与实测步骤见 [实施说明](../../docs/wecom-group-document-ingestion-2026-11-13.md)。

### 个人业务

自然语言查询使用签名接口 `GET /api/bot/student/work-summary`，展示已通过与剩余必需节点数、真实截止时间及学生可见的退回理由；节点数不等于文件或材料数量。列表每页最多 8 项，可说“下一页”“上一页”，也可直接按流程名称搜索全部可见流程。查询实时读取业务状态，不把预计完成时间作为截止时间。复杂状态筛选及具体缺失材料请在墨印网页核对。教师风险评分与内部复核备注不会传给学生或分类模型，原有学生记忆索引和通知发送器继续复用。

```text
/moyin help
/moyin bind <绑定码>
/moyin notify <主动通知配对码>
/moyin notifications on|off
/moyin unbind confirm
/moyin me
/moyin flows
/moyin status
```

也可以直接询问“墨印是什么机器人”“怎么绑定”“怎么查作业”等常见问题；私聊中说“你记得我什么”“查看我的个人记忆”可查看当前账号的自动记忆。无业务请求的自然对话继续交给 AstrBot，单独提到“老师”“文件”等词不会新增业务查询。

长期记忆、表达状态和主动联系偏好以 Moyin 后端的 `student_memory`、`student_affect_state`、`personality_events` 和 `notification_preferences` 为主库；JSON 文件只作为旧版本迁移期间的兼容缓存。插件通过签名 API 读取当前绑定学生的数据，解绑/换绑时清理派生缓存，不直接访问 Moyin SQLite。可选的 Persistent Memory 派生索引复用了固定版本的 LanceDB/BM25、时间衰减和访问强化实现，默认关闭，索引故障不会绕过主库权限。插件的通知 Worker 默认启用；个人微信或 QQ 会领取发布、截止和审核事件，经当前 AstrBot 平台适配器发送后确认；企业微信智能机器人只有在配置独立 `wecom-cli` 发送器并完成学生配对后才能定向发送，消息推送 Webhook 仍不能定向学生。文件上传和正式提交由 Moyin H5 提供，不在插件内实现。

学生收到作业提醒后，请直接在 Moyin 网页中进入流程，在网页中填写表单、完成答题卡、上传或管理附件并点击正式提交。插件可以识别企业微信消息中的附件名称、扩展名、推断 MIME 和本地大小，并将这些元数据作为本轮不可信上下文；不会在聊天层下载、解析或把文件二进制传给模型。账号初始密码和手机号由 Moyin 网页的现有注册/管理员流程处理，不再通过 Bot 提供入口。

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

HTTP 连接池会复用连接；网络异常返回脱敏提示。业务写操作不自动重试，避免网络超时后重复操作；下面的独立归档使用事件 ID 幂等重试。插件当前不调用作业提交接口；提交结果、审核状态或结果不确定时，应到 Moyin 网页核对。

## 企业微信 MemoryAgent Session

企业微信插件设为 `memory_session_enabled: true` 后，后台使用签名 `/api/bot/me` 核验当前机器人实例上已绑定的学生私聊。学生账号代次与流程 Session 使用相同标识。普通回复和流式回复关联原消息，写入时再次核验绑定代次。绑定、配对命令和敏感凭证会跳过或按私聊归档规则脱敏。

账本目录依次取 AstrBot 适配器配置或平台设置中的 `moyin_memory_session_root`、环境变量 `MOYIN_MEMORY_SESSION_ROOT`、AstrBot 数据目录下的 `memory-sessions`。Core 使用同一个根目录读取 `chat/`。每个适配器账本由一个 AstrBot 进程写入，30 分钟分段使用企业微信消息附带的可信时间。进程异常退出或后台队列积压可能造成采集缺口。现有企业微信回调适配器没有提供消息编辑或撤回事件。

## P0 认知序列采集

新增独立 `sequence-pending/` JSON 队列，通过签名 `POST /api/bot/student/sequence-events` 交付已绑定学生私聊的可观测事件。此队列与反思窗口、`automatic_companion_enabled`、`notification_worker_enabled` 和自然语言路由开关独立；不会按 4000 字符、100 轮或30天裁剪。每个事件先原子写入并 fsync，后端按原事件 ID 回执后才删除待投递项；重试沿用收件时核验的绑定 ID、boundAt、generation，禁止用后来账号重新归属。大事件分片传输并校验完整 JSON UTF-8 SHA256；403/409/422拒绝项进入本机隔离目录，后台会记录覆盖异常，不循环补给新绑定。

采集包括唤醒检查阶段的原消息对象/STT前组件快照、预处理后消息、模型请求及响应、工具请求及结果、生成终态、回复准备、实际 `send/send_streaming` 尝试/返回/异常，以及墨印通知的发送尝试和返回。流式记录逐个公开片段，排除未公开思维；返回仅代表适配器调用返回，不宣称用户实际收到了消息。凭证、密码、绑定/配对码、URL授权参数和内嵌二进制在本地持久化之前排除；未知可序列化元信息保留，循环引用和不能序列化字段原位标为 unavailable。附件仅保留可用引用/元信息/哈希，不能保证已删除临时文件的二进制可恢复。完整私聊只在后台归档，学生四部分页面及任务时间线不展示聊天记录。

实际边界：平台转成 AstrBotMessage 之前丢失的字段无法由插件恢复；唤醒快照到首次签名身份核验并落盘之间存在进程崩溃窗口；未通过前置访问/预处理阶段、会话等待器提前拦截和其他插件提前结束的路径可能只有缺口，没有完整终态。未绑定/无法核验/绑定生效晚于收件时间的内容不保存到学生名下，也不在后来重试归属。运行5分钟后记录观察窗结束及终态未知，不能把未知当作无回复或发送成功；进程被杀时后台需依据未闭合receipt对账。普通群聊、其他插件绕过 event.send 的主动发送、平台内部吞掉的发送异常不在本采集器保证范围内。本轮只做语法与业务静态审计，未进行真实平台或故障恢复验收。

队列和隔离目录包含私人原文，不能作为公开Web目录或打进Git。运维需监控积压、最早未确认时间和磁盘容量；磁盘故障会记录脱敏错误，继续聊天业务，同时取消该区间的完整性声明。后台删除不能自动清除离线AstrBot副本：删除学生时，先停止该插件，再对每台曾持有此学生队列的主机执行显式清理。以下命令默认只计数，不打印正文；将绝对路径改成实际插件数据目录，账号ID为墨印内部ID。

```powershell
python sequence_queue_cleanup.py --queue D:\AstrBotData\plugin_data\astrbot_plugin_moyin\sequence-pending --account-id STUDENT_INTERNAL_ID
python sequence_queue_cleanup.py --queue D:\AstrBotData\plugin_data\astrbot_plugin_moyin\sequence-pending --account-id STUDENT_INTERNAL_ID --apply --plugin-stopped
```

也可用 `--binding-id REVOKED_BINDING_ID` 精确清理一个绑定；该方式即使当前无队列，也会保存本机删除屏障。清理会匹配待投递与隔离档案并持久保存删除屏障，恢复插件后旧绑定不能重新排队。未能解析的条目不会擅自删除，输出 `invalidEntriesRequireReview` 必须由受控运维核查。清理与插件数据恢复必须保留最新 `deletion-barriers/`，不能用旧备份覆盖；账号删除工单只有在后端与所有插件副本清理完成后才能关闭。隔离原文不会自动无限重试，保留期和人工处置应纳入站点数据保留策略，当前不自动销毁未确认队列。

## 验证

0.17.0 在原有学生主动私聊提醒中附加本人待填字段和经过明确规则核对的历史参考。学生无需先提问；教师可在发布前为下一版本准备规则。仅支持原生结构化正式记录的最近值和独立事件计数，不把重填次数当活动次数，不自动提交。配置、口径、降级和本地验收见 [个人填写提醒说明](../../docs/personal-filling-reminder-usage-2026-11-15.md)。后端和插件需配套更新；旧后端仍可发送基础提醒。

0.16.0 新增已授权企微群的固定流程草稿创建：原文阅读/下载 → 学生文件上传。经办教师先配置精确群发送者及班级授权，随后在原群上传 DOCX/文本 PDF 并单独 @请求创建；后台保存真实未发布草稿。教师在墨印管理端按文件名和班级核对草稿后发布。在原群发送“查询建流程”可查看最近任务，也可附文件名、班级或创建日期筛选；旧任务编号查询仍兼容。聊天回复使用流程名称和状态，不展示内部编号或带编号路径。完整范围、授权与验收见 [群文档草稿说明](../../docs/group-document-draft-usage-2026-11-15.md)。原有学生私聊提交仍在网页完成，普通群文档问答不自动创建或发布流程。

本地必须先建立隔离 Conda 环境，详见 [PRD](../../docs/astrbot-moyin-wecom-prd.md)。HTTP 客户端离线测试：

```powershell
& .\deploy\run_isolated.ps1 -Project moyin -PythonArguments @('-m','pytest','-q','integrations/tests/test_moyin_client.py','--basetemp=D:\conda\envs\moyin-astrbot-prd\.cache\pytest-plugin','-p','no:cacheprovider')
```

命令从 Moyin 根目录执行。该测试不等于真实 AstrBot 插件加载或个人微信真机验收。
