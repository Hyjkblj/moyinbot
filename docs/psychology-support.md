# 心理知识、自评与人工支持

日期：2026-11-05。插件版本：0.11.0。

本轮将心理专业支持拆成三个可运行的工程环节：正常私聊中使用有来源的心理教育知识、自愿进行确定性计分的自评、向学校指定人员提交私密支持请求。工程实现不能替代心理专业人员，也不能证明临床有效性。随包资料保持草稿，未伪造专业审核、量表译文或学校联系人。

## 当前交付状态

| 能力 | 已实现 | 启用所需条件 |
|---|---|---|
| 心理知识检索 | AstrBot 原生 KB 检索、逐次审核有效性检查、KB/文档/块与哈希绑定、来源引用上下文、不可用降级 | 专业人员审核知识卡、配置 embedding、管理员导入、启用开关 |
| 自评 | 目录、明确同意、成年范围、版本冻结、确定性评分、结果管理、重试幂等 | 正式授权且经审核的题目/选项/适用范围，以及独立加密密钥 |
| 人工支持 | 学生自愿申请、可选分享结果、指定人员分页队列、状态机、版本冲突保护、撤回清除 | 加密密钥、真实在职支持人员账号和学校联系方式 |
| 个人持续更新 | 聊天沿用已有自动个人记忆和互动风格；本轮心理知识按当前话题检索 | 知识卡更新后重新审核导入；撤回或到期在下一次检索立即停用 |

当前提供四张原创中文心理教育概述草稿：学习压力、小步骤处理任务、舒适呼吸、寻求人工支持。资料链接在 2026-11-05 已核对可访问，但内容尚无专业签字。WHO-5 仅有官方来源元数据，未包含题目；不将合成测试量表包装成真实产品内容。

## 为什么复用 AstrBot 原生知识库

代码分析基于本地 AstrBot `bf95022e9d8a0c458f417ec5ae72210c00c4192b`，许可证为 AGPL-3.0。这里调用其运行时接口，没有复制另一个 RAG 系统，也未引入额外记忆插件。发布仍须按项目及 AstrBot 实际许可证履行义务。

| 原生代码 | 已核实设计与本轮复用点 |
|---|---|
| `astrbot/core/star/context.py` 的 `Context.kb_manager` | 复用现有管理器、embedding provider 和生命周期 |
| `knowledge_base/kb_mgr.py` 的 `create_kb/get_kb_by_name/retrieve` | 创建独立公共心理知识库，并明确限定一个库检索；处理其返回 `None/{}/results` 的约定 |
| `knowledge_base/kb_helper.py` 的 `upload_document` | 直接使用 `pre_chunked_text`；每卡一个精确块，复用向量化、落库和失败补偿 |
| 同文件 `list_documents/get_chunks_by_doc_id` | 按含版本及哈希的文档名复用已有导入，读回真正落库的块，核验后生成绑定文件 |
| `knowledge_base/retrieval/manager.py` 的 `RetrievalManager.retrieve` | 复用向量检索、BM25、RRF 融合和可选 rerank；不重写排序算法 |

代码级审查发现：原生 `KBDocument` 没有审核状态/内容哈希；原始上传文件持久化代码被注释，不能靠 `file_path` 核对内容。原生管理器还会直接生成未经过 Moyin 审核筛选的 `context_text`。因此新增 `psychology_knowledge.py` 只补审核门控、精确块绑定和输入最小化，不直接注入原生 `context_text`。

运行时以受信知识包为发布依据，重新检查 `status=approved`、审核人、有效期、来源 HTTPS、许可说明、成年学生适用范围、版本及 SHA256。检索结果还必须匹配已导入的 KB ID、文档 ID、块 ID、精确内容哈希；其他文档即使出现在检索结果中也不注入。知识撤回/过期不依赖删除旧向量才能生效。

## 学生与工作人员流程

学生登录后，从主页进入 `/student/support`；已绑定 Bot 可通过 `/moyin support` 获取一次性 SSO 链接。量表和求助在 H5 中由学生主动选择，普通聊天或模型不能代其同意、提交或分享。

量表流程：查看目录 → 阅读并勾选同意 → 自报年龄 → 创建版本固定的会话 → 完整选择答案 → 服务端评分 → 查看/删除结果。当前支持等权求和乘系数，不支持反向题、缺项插补、常模换算或自动临床阈值；需要这些规则的量表必须先扩展评分引擎和验证。每次提交重新检查目录，版本或内容变化、撤回、审核到期均拒绝旧会话提交。评分使用明确的整数答案和配置规则，不调用模型。

人工支持流程：填写希望获得的帮助 → 明确同意 → 可选选择本人结果并单独同意分享 → 提交 → 查看状态/撤回。只受理到站内队列，不自动发微信、邮件或电话。工作人员登录 `/psychology-support`，仅配置名单内且启用、已完成首次改密的教师可访问；普通教师和超管均不自动获得权限。

状态为 `pending → accepted → contacted → closed`，也允许 `accepted → closed`。更新需提交 `expectedVersion`，防止多人覆盖；撤回或过期后不再向工作人员返回内容。队列支持每页 100 条。`contacted` 由实际处理人员登记，系统不会把它解释为已完成医疗转介。

## 数据与权限边界

原四张表 `student_memory/student_affect_state/personality_events/notification_preferences` 继续服务已有陪伴能力；本轮另建三张私密表，不把自评当普通长期记忆：

- `psychology_sessions`：量表版本和指纹、会话状态、加密后的题目快照/年龄/同意/答案/结果。
- `psychology_support_requests`：状态与版本、加密后的申请说明/处理备注/明确同意分享的结果。
- `psychology_audit_events`：主体、记录标识、状态和时间，不记录答案、原始原因或处理备注。

密文使用独立 `PSYCHOLOGY_ENCRYPTION_KEY` 对应的 Fernet；缺失/无效密钥拒绝私密写入，没有明文降级。幂等键经 HMAC 后存储；学生 ID 从现有 Cookie 或签名 Bot 绑定解析，模型无法挑选其他账号。API 响应 `no-store`，参数错误不回显请求正文。前端不将这些字段写入浏览器持久存储。

默认保留 30 天，启动接收请求前清理，后台每小时清理，API 每次读写也清理；闲置时最迟在到期后一小时逻辑清空密文。删除结果同时移除已分享的结果副本；撤回请求清空原因/备注/分享内容，仅保留最小状态记录。账号删除有级联清理。逻辑清空不是物理介质擦除，SQLite WAL 和备份须由运维同步执行保留策略。密钥需保存在专门的秘密配置中并备份；已有密文时不能直接换钥匙，必须先做重加密迁移。

知识库只存公开、已审核的通用知识，不存学生档案。发送给 embedding 的查询仅为预定义通用话题，例如“学习考试压力 自我照顾 寻求支持”，不发送学生整段披露、学号或个人记忆。聊天生成模型仍按既有聊天配置处理当前对话，不能据此声称整条模型链路不涉及个人信息。

知识片段以参考数据注入，要求输出实际使用的标题/来源链接；最终模型是否遵守仍须真实对话评测，工程测试不等于引用或专业建议准确率证明。关键词提示只用于选择通用话题及安全表达，不是心理评估。遇到可能涉及自身安全的文字，优先关心当前安全和现实中的帮助；不伪造热线号码、不声称已联系老师，也不把无人实时值守的队列称为急救通道。

## 启用方式

后端 `.env` 示例已加入以下字段，均需使用真实配置：

```dotenv
PSYCHOLOGY_ENCRYPTION_KEY=
PSYCHOLOGY_SUPPORT_STAFF_IDS=[]
PSYCHOLOGY_SUPPORT_CONTACTS=[]
PSYCHOLOGY_CATALOG_PATH=
PSYCHOLOGY_RETENTION_DAYS=30
```

`PSYCHOLOGY_SUPPORT_STAFF_IDS` 为专门授权账号的数字 ID 数组；联系方式为 `[{"title":"学校支持渠道","url":"https://实际地址"}]` 或含 `phone` 的条目。不要填测试联系人。`PSYCHOLOGY_CATALOG_PATH` 指向受运维控制的 JSON，结构参见 `backend/app/resources/psychology_scales.json`。只有专业人员核对正式内容、语言版本、许可、成人适用范围和计分方法后，才能填写 reviewer/reviewedAt/reviewExpiresAt 并发布 approved 状态；测试中的合成题目不可用于学生。

知识包参见 `integrations/astrbot_plugin_moyin/resources/psychology_knowledge.json`。将审核后的包置于 AstrBot 主机受信本地目录，更新内容时重新计算 `sha256=SHA256(content.strip().encode('utf-8'))`，更新版本及审核字段。由有资格的审核者填写真实身份和时间；时间使用带时区 ISO8601。

AstrBot 插件配置：

```json
{
  "psychology_pack_path": "D:/受信配置/已审核知识包.json",
  "psychology_kb_name": "moyin-psychology",
  "psychology_embedding_provider_id": "已配置的embedding-provider-id",
  "psychology_knowledge_enabled": false
}
```

管理员在配置入口私聊 `/moyin psych-import`，导入成功后启用 `psychology_knowledge_enabled` 并重载插件。该命令只接受配置路径，不接受聊天中传入文件或审核声明；非 AstrBot 管理员不能导入。实际导入会调用已配置 embedding provider；草稿无法导入。绑定清单位于插件数据目录 `psychology_knowledge_bindings.json`，只包含公共知识 ID/哈希。

不要把心理库同时加入 AstrBot 普通自动知识库列表或通用工具，避免旁路使用未审核/过期知识。其他插件也不应直接接管本功能的检索注入。当前导入锁为单插件实例锁，同一数据目录不支持多进程并发管理导入。

## 接口与验收

学生接口前缀为 `/api/student/psychology` 和 `/api/bot/student/psychology`，提供 `catalog`、`scales/{id}`、`sessions`、`sessions/{id}/submit`、`results`、`DELETE results/{id}`、`requests`、`DELETE requests/{id}`。工作人员使用 `/api/psychology-support/requests` 的 GET 与 `PUT /{id}`，仍需 Cookie 登录和专门名单授权。

自动测试使用明确标记的合成测试资料，验证评分、答案合法性、成年限制、同意、重放、撤回与配置变更、账号隔离、专门授权、状态版本、加密、清除、真实 Bot 签名 ASGI 请求；知识测试核对原生 manager 的实际返回约定、导入复用、来源与块哈希、撤回、内容漂移和故障降级。

本轮验证：后端相关回归 93 项通过；插件完整回归先通过 120 项（1 项环境条件跳过），新增私聊身份接入测试后，相关 70 项再次通过，合计覆盖 121 项不同插件测试。两环境 Ruff 检查及前端 TypeScript/Vite 构建通过。已用 SQLite backup API 备份本地库，统一重启前后端，确认健康检查与两个页面路径返回 200、三张新表就绪、数据库完整性正常。页面返回 200 仅证明开发服务可访问；尚未进行浏览器交互或真实模型验收。

上线仍需完成：真实知识卡专业审核、量表内容与许可核对、学校值守与接洽规则、真实 embedding 检索及模型引用质量评测、真人对话和应急场景演练。当前没有完成心理测量效度、临床评估、未成年人同意流程，也未向任何真实学生发送消息或建立真实求助请求。

## 来源

- [WHO-5 官方元数据](https://www.who.int/publications/m/item/WHO-UCN-MSD-MHE-2024.01)
- [NHS：Get help with stress](https://www.nhs.uk/mental-health/feelings-symptoms-behaviours/feelings-and-symptoms/stress/)
- [NHS：Breathing exercises for stress](https://www.nhs.uk/mental-health/self-help/guides-tools-and-activities/breathing-exercises-for-stress/)
- [NHS：Tackling your to-do list](https://www.nhs.uk/every-mind-matters/mental-wellbeing-tips/self-help-cbt-techniques/tackling-your-to-do-list/)
