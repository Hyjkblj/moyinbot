# 原表与 JSON 存储实施及运维说明

日期：2026-11-08。对应已批准的 `database-original-tables-json-only-design-2026-11-07.md`。

## 1. 数据归属

| 位置 | 保存内容 |
| --- | --- |
| SQLite 原有 37 张表 | 账号、会话、OA、审核、文件归属、审计和既有后台任务；含 `schema_migrations`，不计 SQLite 内部表 |
| 浏览器 JSON | 文档解析、LLM 分析、候选编辑及暂存前恢复；点击暂存后复用 OA 原表 |
| 服务端 JSON | Bot 绑定、凭证摘要、防重放、通知、长期记忆、情绪、画像、对话证据与反思 |
| 已有 OSS | 文档原文与附件二进制；JSON 保存引用 |

本轮没有给原表添加通用扩展列，也没有建立新的扩展表。原表此前已经存在的业务字段继续使用；“保留原表”不表示回退上游字段或业务版本。

取消的 13 张表及去向：

| 旧表 | JSON 逻辑记录 |
| --- | --- |
| `wecom_identity_bindings` | `bindings/<id>` |
| `bot_bind_codes` | `bindCodes/<codeHash>` |
| `bot_sso_tokens` | `sso/<tokenHash>`、`sessionIntents/<sessionHash>` |
| `bot_request_nonces` | `nonces/<hash>` |
| `bot_action_idempotency` | `requests/`；旧请求只留失效摘要，不复制原始凭证 |
| `bot_outbox` | `outbox/<eventId>`、`quotas/` |
| `student_memory` | `subjects/<subjectKey>/memories/<id>` |
| `student_affect_state` | `subjects/<subjectKey>/affect` |
| `personality_events` | `affectEvents/<id>` |
| `notification_preferences` | `subjects/<subjectKey>/notifications/<channel>` |
| `student_interaction_profiles` | `subjects/<subjectKey>/profile` |
| `student_companion_turns` | `turns/<id>` |
| `student_reflections` | `reflections/<id>` |

`subjectKey` 由角色、账号 ID 和创建时间摘要组成，账号数值 ID 被复用时不会继承旧状态。JSON 对象内部不再套一层 JSON 字符串。

## 2. 磁盘结构与运行

目录随实际 `DATABASE_PATH` 的父目录确定，本地默认如下：

```text
backend/storage/
  app.db
  extensions-json/
    current.json                 当前检查点指针
    checkpoints/<generation>/   分片 JSON 与校验清单
    journal/*.jsonl             追加事务日志
    ipc.key                     本机 IPC 认证密钥
    writer.lock                 单写入者 OS 锁
    service.log                 启动与故障诊断
  extension-deletions.json      独立的最新删除屏障
  migration-backups/            切换前 SQLite 完整备份
  application-backups/          切换后的配套 ZIP 备份
```

API 与 Worker 都通过认证的本机 IPC 调用同一个 JSON 写入进程。Windows 使用命名管道，Linux 使用 Unix socket。只有完整事务日志落盘后才返回成功；JSON 文件不能手工拼接、覆盖或由多个进程各写各的。

统一通过 `bash deploy/run_dev.sh` 启动本地开发服务，启动器负责 JSON 写入进程的清理与重启。运行时服务故障向相关接口返回 503；绑定代次或并发版本冲突返回 409。数据库已迁移但 JSON 缺失、不匹配或校验失败时拒绝启动，不会生成空记忆继续提供身份服务。

## 3. 业务一致性

- OA 业务与待同步事件在同一个 SQLite 事务内写入原 `audit_logs`。后台每 5 秒将事件入 JSON 队列并推进读取位置；停用主体会先写入 `deferredAudits/<auditId>`，重新启用时优先补回通知和情绪事件；删除或代次变化写入 `cancelledAudits/<auditId>`。数据库编辑器不能删除尚未接收的扩展事件。
- 一次反思在一个 JSON 事务内完成记忆、情绪、画像、证据消费与反思结果。旧记忆版本或绑定代次不再允许覆盖当前状态。
- SSO 消费后生成仅含会话哈希的签发意图，写原会话表，再确认 JSON 意图，最后返回 Cookie。未完成签发可补偿撤销；原始 token 不进入 JSON、事务日志、审计和回放结果。
- 通知领取包含独立租约 token。发送前再检查绑定、账号、实时 OA 来源、通知偏好和限额。关闭通知或将日额度设为 0 会阻止已领取但尚未发送的任务。
- 账号删除使用“冻结 JSON → 删除原 SQL 业务 → 清理 JSON → 压缩历史日志”。数据库编辑器的账号删除入口关闭，统一使用已有用户管理中的删除预览和确认。停用账号保留记忆与队列。
- 直接 SQL 删除账号后，后台按账号创建代次清理孤儿 JSON；接口授权始终重查原账号。旧备份中的已删除账号在启动时被停用并清除会话。

## 4. 生命周期

| 数据 | 实现规则 |
| --- | --- |
| 绑定码、SSO、nonce | 按原有效期清理；凭证只存哈希，服务时钟明显回退时拒绝使用 |
| 传输回放结果 | 1 小时，回放前重查账号与绑定代次 |
| 绑定/解绑业务幂等 | 1 天；迁移前请求 ID 保留 7 天拒绝再次执行 |
| 会话签发意图 | pending 租约 60 秒；aborted 在原会话有效期内持续补偿清理 |
| 停用主体事件 | 延迟记录保留完整事件内容，直到同一账号代次重新启用；删除或代次变化后转为取消摘要 |
| 个人记忆 | 每条 32 KiB、每账号 1000 条及总计 2 MB；超限明确拒绝，不默默覆盖有效记忆 |
| 对话证据 | 每学生最近 100 轮、最长 30 天；每绑定最多 24 轮待处理上下文，丢弃留原因 |
| 反思 | 最近 500 条，裁剪结果仍覆盖 7 天回放窗口 |
| 情绪事件 | 保留 90 天详情及当前状态引用的来源；更早记录转为哈希键和事件 ID 的去重摘要 |
| 通知终态 | 保留 30 天详情，之后仅保留哈希键、账号代次、事件 ID 和终态，避免重扫重新发送；未完成任务继续保留 |
| 日额度 | 同一事件当日重试复用名额，预占后不退还；到期清理额度记录 |
| 删除屏障 | 独立持久保存，不随一般 JSON 清理删除 |

检查点每 500 次提交或日志达到 16 MiB 生成；普通轮转保留前一个完整检查点及恢复所需日志。账号清除使用删除压缩，不保留带该账号明文的旧活动检查点和已覆盖日志。历史应用备份不属于活动目录清理范围，须按备份保留制度另行到期清除。

情绪与通知的去重摘要随事件数增长，账号删除时一并清理；本版不为限制文件体积而提前失效去重职责。普通历史详情的裁剪在后续检查点轮转后释放旧日志空间，不能据此承诺精确到秒的物理删除。

## 5. 备份

超级管理员接口：

- `GET /api/admin/database/extensions/status`：状态、提交序号、审计读取位置。
- `POST /api/admin/database/backup`：下载配套 ZIP；数据库编辑器修改前也自动创建同类备份。

备份期间串行化 JSON 写入并持有 SQLite 写入屏障。ZIP 包含 `app.db`、当前 JSON 检查点、检查点指针、删除账本和 `backup.json` 水位清单。只复制 `app.db` 已不能作为完整应用备份。OSS 继续使用既有存储及备份策略，不复制进 JSON 包。

迁移前备份保存了旧结构，可能含旧凭证、聊天等数据，应限制目录访问。旧绑定码与旧 SSO 在切换时统一失效，原已登录网页会话继续遵循既有有效期。

## 6. 恢复顺序

1. 停止本项目 API、通知/反思 Worker 与 JSON 写入进程，确认没有旧版本继续写入。保留当前状态，以便撤销错误恢复。
2. 在独立目录解压一个完整配套 ZIP，核对 ZIP 完整性、SQLite `quick_check` 及清单。
3. 从独立的最新备份取得 `extension-deletions.json`。**不能使用旧 ZIP 内的旧删除账本覆盖线上最新账本。**无法取得最新屏障时不要开放 Bot、陪伴与恢复账号的登录。
4. 将 SQLite、JSON 当前检查点与指针作为一组恢复；放置最新删除账本。不要混用不同应用备份的数据库与检查点。
5. 在维护窗口通过统一入口启动。启动时校验 SQL/JSON 迁移标记、日志、检查点和删除屏障，停用恢复出的已删除旧代次账号并清除其会话；再执行删除压缩。
6. 核对表清单、JSON 状态、账号授权和日志后开放流量。恢复中失败应停止，不可删除报错文件以强制开启。

日志只允许丢弃末尾尚未完整写出的记录。完整记录校验失败、提交序号断裂或检查点损坏时拒绝恢复，不能跳过中段继续运行。

配套旧备份恢复会回退备份之后的正常业务变化；不能直接把迁移前 SQLite 恢复到仍使用新 JSON 的服务。若要回旧程序，必须在维护窗口做专门的反向迁移。

## 7. 能力边界

本实现用于单机、同一数据目录的多个 API/Worker，不能把本机 IPC 与 JSON 文件直接扩展成多主机共享存储。外部消息发送与本地状态不共用事务，提供持久重试与本地去重；发送成功而确认前中断，仍可能重复送达。

本地副本验证不等于 QQ 或微信的实际收发验收，也不表示已发布到远端服务器。

## 8. 本地实际迁移结果

2026-11-08 12:22（Asia/Shanghai）完成实际业务库切换，随后通过统一入口启动：

| 核对项 | 实际结果 |
| --- | --- |
| 非 SQLite 内部表 | 50 → **37**，13 张取消表不存在 |
| 原业务数据 | 35 张原业务表逐表内容指纹一致；`audit_logs`、`schema_migrations` 按预期追加 |
| 已迁移旧数据 | 通知 2 条、情绪事件 2 条、当前情绪 1 条；其余旧扩展表为空 |
| SQLite | `quick_check=ok`，`foreign_key_check` 0 项异常 |
| 本地隔离验证 | 19 项主链路、3 项历史保留去重、1 项空库及重复初始化校验通过 |
| 运行 | 后端健康、前端页面、前端 API 代理均为 HTTP 200；JSON 服务正常 |
| 迁移前备份 | `backend/storage/migration-backups/pre-json-20261108T042222.db` |
| 配套备份 | `backend/storage/application-backups/20261108T042222891481-d4385800.zip` |
| 本机核对报告 | `backend/storage/json-cutover-report-2026-11-08.json`（仅计数、指纹与路径，不含业务正文） |

保留的 37 张表清单：

```text
audit_jobs, audit_logs, audit_manual_feedback, audit_manual_feedback_context,
audit_manual_feedback_drafts, audit_manual_feedback_files, audit_manual_reviews,
audit_model_cards, audit_runs, audit_script_runtime_states,
flow_assets, flow_groups, flow_instances, flow_preview_sessions,
flow_roster_entries, flow_versions, flows, material_export_jobs,
node_deadline_overrides, node_drafts, node_instances, node_redo_dependencies,
node_submissions, node_template_download_events, password_recoveries,
registration_allowlist, schema_migrations, sms_challenges, student_accounts,
student_sessions, student_uploaded_files, teacher_accounts, teacher_drive_files,
teacher_invitations, teacher_review_remarks, teacher_sessions, user_deletion_jobs
```

切换后需使用上述配套备份流程。迁移前数据库备份保存旧结构，用于受控回滚准备，不能与新的 JSON 目录混用。
