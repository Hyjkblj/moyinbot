# Bot 心理知识检索与 Web 功能清理

日期：2026-11-06。插件版本：0.11.1。

## 当前能力

Bot 普通私聊继续按话题使用经审核的 AstrBot 原生知识库，保留审核门控、来源引用、知识撤回与故障降级。自动个人记忆、情绪表达、互动风格、账号绑定和主动通知沿用原实现。

Web 自评和人工支持队列已下线：学生与教师菜单、页面、前端 API、后端 Cookie/签名 Bot API、评分服务、量表资源、保留期 Worker 均已删除。`/moyin support` 不再生成登录链接；SSO 不再接受该页面作为跳转目标。Bot 的一般支持建议不再引导学生使用站内求助队列。

当前四张原创中文心理教育概述仍为草稿，尚无专业签字。不得伪造审核身份、来源或学校联系人；工程实现不能证明临床有效性。

## 复用 AstrBot 原生知识库

调用运行时接口，不另建 RAG 系统：

| 原生接口 | 用途 |
|---|---|
| `Context.kb_manager` | 复用管理器、embedding provider 和生命周期 |
| `create_kb/get_kb_by_name/retrieve` | 独立公共心理知识库和限定库检索 |
| `upload_document(pre_chunked_text=...)` | 每卡一个精确块，复用原生向量化与存储 |
| `list_documents/get_chunks_by_doc_id` | 导入复用并读回实际块，核验哈希后建立绑定 |
| 原生检索管理器 | 复用向量、BM25、融合和可选 rerank |

`psychology_knowledge.py` 每轮检查 approved 状态、审核人、有效期、来源 HTTPS、许可、适用范围、版本及 SHA256。命中必须匹配绑定清单中的 KB/文档/块 ID 和精确内容哈希；不直接注入原生 `context_text`。撤回或到期在下一轮停止使用，无需等待重建向量。

知识库只存公开通用知识。embedding 查询使用预定义通用话题，不发送学生整段披露、学号或个人记忆；生成模型仍按既有聊天配置处理对话。知识片段作为参考数据注入，要求引用实际使用的标题和来源。关键词用于选择话题和关心当前安全，不是心理评估，也不会自动通知老师。

## 知识启用

知识包：`integrations/astrbot_plugin_moyin/resources/psychology_knowledge.json`。由具备资格的审核者核对内容、来源和许可，填写真实审核人及带时区的有效期。修改内容后更新版本与 `sha256=SHA256(content.strip().encode('utf-8'))`，再导入。

```json
{
  "psychology_pack_path": "D:/受信配置/已审核知识包.json",
  "psychology_kb_name": "moyin-psychology",
  "psychology_embedding_provider_id": "已配置的embedding-provider-id",
  "psychology_knowledge_enabled": false
}
```

AstrBot 管理员在私聊发送 `/moyin psych-import`。成功后启用 `psychology_knowledge_enabled` 并重载。导入会调用已配置的 embedding provider；草稿不能导入。绑定文件 `psychology_knowledge_bindings.json` 只含公共知识 ID/哈希。

不要把该库同时加入普通自动知识库列表或通用工具，避免旁路使用未审核/过期知识。单插件导入锁不支持多个进程并发管理同一数据目录。

随包 human-support 卡已更新版本及哈希，去除站内自评/求助入口。如果使用自定义已审核知识包，也须更新其中旧入口的表述，重新审核和导入；部署不会改写自定义包或其审核记录。

## 数据库升级与回滚

新迁移 `20261106_remove_private_psychology_support` 在初始化时执行，新库不再创建旧表。旧库删除：

- `psychology_sessions`
- `psychology_support_requests`
- `psychology_audit_events`

迁移先获取 SQLite 写锁，检查其他表的外键及外部视图/触发器是否依赖这些表。有依赖即拒绝删除，保留原表并报出对象名，需运维处理实际依赖后重试。不关闭外键检查。

存在任一旧表时，迁移使用独立只读连接及 SQLite backup API，在数据库旁的 `backups/` 生成 `app.pre-psychology-removal-<UTC时间>-<随机后缀>.db`，校验快照后在一个事务中删除三表并记录迁移。备份失败（含空间不足、权限不足）时不删除表。重复初始化不会重复备份或建回旧表；原有迁移历史保留。新建数据库无旧表时只记录迁移，无须备份。

快照包含原数据库及旧私密记录，应按运维备份策略控制访问和保留期。DROP 不代表介质擦除，也不会删除旧备份。数据库不会自动 VACUUM。

发布前停止旧后端实例，保留代码和数据库备份，避免旧进程继续访问已删除的表。部署新后端、前端和插件后启动服务，检查健康、旧接口 404、三表不存在及其他数据正常。不要对仍运行旧代码的数据库提前手动 DROP。

回滚必须停止新后端，并同时恢复旧代码和迁移前数据库快照。只回滚代码无效：旧创建迁移历史仍在，旧代码不会自动建回表，启动清理会失败。恢复期间产生的新业务数据需另行处理，不能直接覆盖。

## 旧配置兼容

后端不再读取五项 `PSYCHOLOGY_CATALOG_PATH`、`PSYCHOLOGY_ENCRYPTION_KEY`、`PSYCHOLOGY_SUPPORT_STAFF_IDS`、`PSYCHOLOGY_SUPPORT_CONTACTS`、`PSYCHOLOGY_RETENTION_DAYS`。它们已从示例及 Settings 字段移除，旧 `.env` 的这五个键会被定向忽略，其他未知键继续校验。可在确认不再回滚后清理旧键；原密钥需按备份/回滚策略保管。

Bot 的四项 `psychology_*` 知识检索配置独立保留。`cryptography` 仍供模型连接配置等功能使用，不能随自评模块删除。

## 验证范围

升级回归覆盖文件库两种 journal 模式的快照可用性、记录保留、重复执行、外部依赖拦截、备份失败及新库初始化；接口回归确认旧 Cookie/Bot/工作人员路径均为 404。Bot 回归继续验证知识审核、原生检索契约、来源与内容哈希、私聊身份边界和故障降级。

本轮后端相关回归 130 项通过，插件回归 119 项通过、1 项环境条件跳过；变更文件 Ruff 与前端 TypeScript/Vite 构建通过。统一开发入口已启动本地前后端，健康与前端响应 200，旧接口响应 404。本地三张旧表原记录均为 0，已实际备份后删除；11 张账号、OA、记忆、人格、绑定相关表内容哈希核对一致，数据库完整性和外键检查通过。尚未同步服务器或验证真实模型对话。

## 来源

- [NHS：Get help with stress](https://www.nhs.uk/mental-health/feelings-symptoms-behaviours/feelings-and-symptoms/stress/)
- [NHS：Breathing exercises for stress](https://www.nhs.uk/mental-health/self-help/guides-tools-and-activities/breathing-exercises-for-stress/)
- [NHS：Tackling your to-do list](https://www.nhs.uk/every-mind-matters/mental-wellbeing-tips/self-help-cbt-techniques/tackling-your-to-do-list/)
