# 103 → GitHub → 新服务器代码基线对齐清单（2026-12-31）

> 状态：盘点完成，82 个非保护代码/回归文件已在独立本地审查仓库形成 2 个代码提交；文档另成提交。本轮未推送，未移动 103 当前分支，未部署/重启/修改线上数据；三端尚未完成对齐。

## 1. 唯一基线与盘点范围

- 源目录：103 `/root/moyin`，分支 `feat/visual-redesign`，盘点起始 HEAD `9b245591d002984a5bab17b11a87898aa4ad821d`。
- 最初 GitHub 分支为 `514b55164bd98406816b6dc5c2455b6cc937122b`，领先量确为 **29**；盘点期间另一进程完成 push，远端现已到 `9b245591d002984a5bab17b11a87898aa4ad821d`。本轮仅执行 `git ls-remote` 核对，没有 push；不能再声称该 29 个提交仍未推送。
- 起始工作区 **100** 个改动/新增文件，包含已推进的 A01/A02、A03/B01—B04、记忆/升级预演及受保护文件；Git 本身不能提供未提交差异的逐行会话归属。
- 上次被中断的 B01 会话到中断前只执行了只读审计，未写产品文件。当前 B01 文件又有后续会话推进，不能以“中断”为由回退整文件；以本次 SHA-256 快照和实际差异判定。
- 遵循 MEMORY：统一 `userId + userGeneration`，仅一种管理员；绑定码不提权，私人数据不因管理员身份开放；存量绑定/授权不能一律删除；未能核实的恢复归 C03/deferred。
- 语义索引维持 **partial + deterministic**。本轮不安装语义模型，不生成模型批准发布文件，不改变相关运行配置。
- 机器可读完整清单：[code-baseline-alignment-2026-12-31.inventory.json](code-baseline-alignment-2026-12-31.inventory.json)。只含代码摘要、包版本、服务路径与分类，不含 `.env`、私钥、业务库、业务 JSON 或个人数据。

## 2. 最初 29 个提交（保留原历史，不重写）

| 提交 | 范围 |
| --- | --- |
| `04bfeb4` | fix: fence review feedback and receiver attachments |
| `83beba4` | fix: authorize workflow policy edits by user pair |
| `6fcc197` | fix: authorize workflow progress by canonical publisher |
| `94036d7` | fix: scope material and node parameter reads by user pair |
| `bffadfa` | fix: scope personal filling rules by canonical publisher |
| `bb3b2f1` | fix: remove personal filling debug output |
| `2d319f4` | fix: preserve canonical filling owner anchor |
| `a29a94a` | fix: preserve canonical owner anchors for filling replay |
| `828c3e3` | fix: authorize manual audit approval by user pair |
| `b1011b8` | fix: scope consistency sources by publisher pair |
| `c2d9a68` | fix: fence review sources by canonical publisher |
| `2c9bbb8` | fix: carry publisher identity into Excel prefill |
| `f329f4d` | fix: include canonical receiver files in material library |
| `eb4ea8f` | docs: separate remaining implementation backlog from acceptance |
| `630a320` | checkpoint: begin remaining unified user implementation |
| `0a45f6d` | fix: scope roster and workflow groups by canonical user |
| `0e6b421` | fix: authorize canonical historical memory sources |
| `e7c6a90` | fix: project graph sessions for canonical receivers |
| `a8fd75e` | fix: unify assistant notification and account capabilities |
| `826b0a2` | fix: authorize user administration by canonical capability |
| `f1fca82` | docs: record unified user implementation progress |
| `478aad4` | fix: present flow roster as unified users |
| `369b974` | docs: record roster UI implementation boundary |
| `404a636` | fix: make historical memory backfill resumable and receipt driven |
| `e94f84a` | checkpoint: begin canonical assistant conversation implementation |
| `58137ff` | feat: unify assistant conversations by canonical user |
| `5bd47ba` | checkpoint: begin canonical bot task execution |
| `b8597f8` | feat: run bot tasks with canonical receiver authorization |
| `9b24559` | checkpoint: begin single administrator and bot capability convergence |

## 3. 未提交文件逐项分类

A/B：A01/A02 的管理员权威、目标复核、发码、删除恢复保护，及与其同文件耦合的 A03、B01—B04；不伪称纯 A01/A02 补丁。M：记忆链路/旧库升级。D：候选制品/预演工具，依赖另一会话 owner 新 API，成套保留未提交。P：另一会话文件，排除提交。L：本地约束。所有文件均保留；本轮没有需要整文件回退的已证实 B01 残片。

| 文件 | 任务归属 | 决策 |
| --- | --- | --- |
| `.gitignore` | 环境目录排除 | 保留；管理员与 Bot 组合变更，已入独立审查提交 `e1e27ef` |
| `AGENTS.md` | 本地约束 | 保留本地项目约束，暂不混入代码提交 |
| `backend/app/api/routes/auth.py` | A01/A02 已实现待验证 | 保留；管理员与 Bot 组合变更，已入独立审查提交 `e1e27ef` |
| `backend/app/api/routes/bot.py` | A01/A02/B01/B02/B03 共享契约 | 保留；管理员与 Bot 组合变更，已入独立审查提交 `e1e27ef` |
| `backend/app/api/routes/bot_group_flows.py` | B01/B04 群授权及发布 | 保留；管理员与 Bot 组合变更，已入独立审查提交 `e1e27ef` |
| `backend/app/api/routes/content_templates.py` | A03 本人资源授权 | 保留；管理员与 Bot 组合变更，已入独立审查提交 `e1e27ef` |
| `backend/app/api/routes/database_admin.py` | A01/A02 已实现待验证 | 保留；管理员与 Bot 组合变更，已入独立审查提交 `e1e27ef` |
| `backend/app/api/routes/personal_drive.py` | A03 本人资源授权 | 保留；管理员与 Bot 组合变更，已入独立审查提交 `e1e27ef` |
| `backend/app/api/routes/teacher_invitations.py` | A01/A02 已实现待验证 | 保留；管理员与 Bot 组合变更，已入独立审查提交 `e1e27ef` |
| `backend/app/api/routes/user_admin.py` | A01/A02 已实现待验证 | 保留；管理员与 Bot 组合变更，已入独立审查提交 `e1e27ef` |
| `backend/app/api/routes/workflow_admin.py` | B01/B04 群授权及发布 | 保留；管理员与 Bot 组合变更，已入独立审查提交 `e1e27ef` |
| `backend/app/core/database.py` | A01/A02 + 旧库/删除围栏 | 保留；管理员与 Bot 组合变更，已入独立审查提交 `e1e27ef` |
| `backend/app/core/extension_migration.py` | A01/A02 + 旧库/删除围栏 | 保留；管理员与 Bot 组合变更，已入独立审查提交 `e1e27ef` |
| `backend/app/core/extension_state.py` | 原会话保留 | 保留，禁止改写/暂存/提交/删除；交原会话处理 |
| `backend/app/core/memory_consistency_migration.py` | 记忆链路/旧库兼容 | 保留；记忆链路/旧库兼容，已入独立审查提交 `d5a1f62` |
| `backend/app/repositories/answer_sheet_policies.py` | A01/A02 已实现待验证 | 保留；管理员与 Bot 组合变更，已入独立审查提交 `e1e27ef` |
| `backend/app/repositories/audit_policies.py` | A01/A02 已实现待验证 | 保留；管理员与 Bot 组合变更，已入独立审查提交 `e1e27ef` |
| `backend/app/repositories/bot_outbox.py` | B01/B03 旧通知/投递围栏 | 保留；管理员与 Bot 组合变更，已入独立审查提交 `e1e27ef` |
| `backend/app/repositories/database_admin.py` | A01/A02 已实现待验证 | 保留；管理员与 Bot 组合变更，已入独立审查提交 `e1e27ef` |
| `backend/app/repositories/group_flow_tasks.py` | B01/B04 群授权及发布 | 保留；管理员与 Bot 组合变更，已入独立审查提交 `e1e27ef` |
| `backend/app/repositories/memory_consistency.py` | 记忆链路/旧库兼容 | 保留；记忆链路/旧库兼容，已入独立审查提交 `d5a1f62` |
| `backend/app/repositories/memory_graph_projection.py` | 记忆链路/旧库兼容 | 保留；记忆链路/旧库兼容，已入独立审查提交 `d5a1f62` |
| `backend/app/repositories/personal_filling.py` | B02/B03 私人通知与配对 | 保留；管理员与 Bot 组合变更，已入独立审查提交 `e1e27ef` |
| `backend/app/repositories/review_step_policies.py` | A01/A02 已实现待验证 | 保留；管理员与 Bot 组合变更，已入独立审查提交 `e1e27ef` |
| `backend/app/repositories/student_companion.py` | B02 规范私人主体 | 保留；管理员与 Bot 组合变更，已入独立审查提交 `e1e27ef` |
| `backend/app/repositories/student_reflection.py` | B02 规范私人主体 | 保留；管理员与 Bot 组合变更，已入独立审查提交 `e1e27ef` |
| `backend/app/repositories/teacher_invitations.py` | A01/A02 已实现待验证 | 保留；管理员与 Bot 组合变更，已入独立审查提交 `e1e27ef` |
| `backend/app/repositories/user_deletion.py` | A01/A02 + 旧库/删除围栏 | 保留；管理员与 Bot 组合变更，已入独立审查提交 `e1e27ef` |
| `backend/app/repositories/users.py` | A01/A02 已实现待验证 | 保留；管理员与 Bot 组合变更，已入独立审查提交 `e1e27ef` |
| `backend/app/repositories/workflows.py` | B01/B04 群授权及发布 | 保留；管理员与 Bot 组合变更，已入独立审查提交 `e1e27ef` |
| `backend/app/services/audit_model_connections.py` | A01/A02 已实现待验证 | 保留；管理员与 Bot 组合变更，已入独立审查提交 `e1e27ef` |
| `backend/app/services/audit_script_catalog.py` | A01/A02 已实现待验证 | 保留；管理员与 Bot 组合变更，已入独立审查提交 `e1e27ef` |
| `backend/app/services/bot_class_codes.py` | A01/A02 + B01 耦合 | 保留；管理员与 Bot 组合变更，已入独立审查提交 `e1e27ef` |
| `backend/app/services/bot_integration.py` | A02/B01 绑定与 SSO 生命周期 | 保留；管理员与 Bot 组合变更，已入独立审查提交 `e1e27ef` |
| `backend/app/services/bot_request_auth.py` | A/B 共享适配/回归源码 | 保留；管理员与 Bot 组合变更，已入独立审查提交 `e1e27ef` |
| `backend/app/services/bot_task_identity.py` | B02 规范私人主体 | 保留；管理员与 Bot 组合变更，已入独立审查提交 `e1e27ef` |
| `backend/app/services/memory_agent_fill_worker.py` | 记忆链路/旧库兼容 | 保留；记忆链路/旧库兼容，已入独立审查提交 `d5a1f62` |
| `backend/app/services/memory_agent_worker.py` | 记忆链路/旧库兼容 | 保留；记忆链路/旧库兼容，已入独立审查提交 `d5a1f62` |
| `backend/app/services/node_models.py` | A01/A02 已实现待验证 | 保留；管理员与 Bot 组合变更，已入独立审查提交 `e1e27ef` |
| `backend/app/services/notification_events.py` | B02/B03 私人通知与配对 | 保留；管理员与 Bot 组合变更，已入独立审查提交 `e1e27ef` |
| `backend/app/services/security.py` | A01/A02 + B01 耦合 | 保留；管理员与 Bot 组合变更，已入独立审查提交 `e1e27ef` |
| `backend/app/services/user_identity.py` | A01/A02 + B01 耦合 | 保留；管理员与 Bot 组合变更，已入独立审查提交 `e1e27ef` |
| `backend/runtime/memory-agent/core/plugins/memory/job-runner.js` | 记忆链路/旧库兼容 | 保留；记忆链路/旧库兼容，已入独立审查提交 `d5a1f62` |
| `backend/runtime/memory-agent/core/plugins/memory/run-memory-job.js` | 记忆链路/旧库兼容 | 保留；记忆链路/旧库兼容，已入独立审查提交 `d5a1f62` |
| `backend/runtime/memory-agent/core/plugins/memory/structured-form.js` | 记忆链路/旧库兼容 | 保留；记忆链路/旧库兼容，已入独立审查提交 `d5a1f62` |
| `backend/tests/conftest.py` | 原会话保留 | 保留，禁止改写/暂存/提交/删除；交原会话处理 |
| `backend/tests/test_bot_integration.py` | A01/A02/B01/B02/B03 共享契约 | 保留；管理员与 Bot 组合变更，已入独立审查提交 `e1e27ef` |
| `backend/tests/test_bot_outbox.py` | B02/B03 私人通知与配对 | 保留；管理员与 Bot 组合变更，已入独立审查提交 `e1e27ef` |
| `backend/tests/test_canonical_assistant_conversations.py` | A/B 共享适配/回归源码 | 保留；管理员与 Bot 组合变更，已入独立审查提交 `e1e27ef` |
| `backend/tests/test_canonical_bot_tasks.py` | A/B 共享适配/回归源码 | 保留；管理员与 Bot 组合变更，已入独立审查提交 `e1e27ef` |
| `backend/tests/test_group_flow_tasks.py` | B01/B04 群授权及发布 | 保留；管理员与 Bot 组合变更，已入独立审查提交 `e1e27ef` |
| `backend/tests/test_memory_agent_gateway.py` | A/B 共享适配/回归源码 | 保留；管理员与 Bot 组合变更，已入独立审查提交 `e1e27ef` |
| `backend/tests/test_memory_agent_worker.py` | 记忆链路/旧库兼容 | 保留；记忆链路/旧库兼容，已入独立审查提交 `d5a1f62` |
| `backend/tests/test_memory_consistency_audit.py` | 记忆链路/旧库兼容 | 保留；记忆链路/旧库兼容，已入独立审查提交 `d5a1f62` |
| `backend/tests/test_memory_consistency_confirmations.py` | 记忆链路/旧库兼容 | 保留；记忆链路/旧库兼容，已入独立审查提交 `d5a1f62` |
| `backend/tests/test_memory_consistency_recovery.py` | 记忆链路/旧库兼容 | 保留；记忆链路/旧库兼容，已入独立审查提交 `d5a1f62` |
| `backend/tests/test_memory_consistency_v3_transitions.py` | 记忆链路/旧库兼容 | 保留；记忆链路/旧库兼容，已入独立审查提交 `d5a1f62` |
| `backend/tests/test_memory_structured_form.mts` | 记忆链路/旧库兼容 | 保留；记忆链路/旧库兼容，已入独立审查提交 `d5a1f62` |
| `deploy/migrate_unified_users.py` | 记忆链路/旧库兼容 | 保留；记忆链路/旧库兼容，已入独立审查提交 `d5a1f62` |
| `docs/unified-login-system-admin-wecom-design.md` | 既有跟进记录 | 保留；随基线盘点文档提交，历史验证不算本轮证据 |
| `docs/unified-user-implementation-spec.md` | 既有跟进记录 | 保留；随基线盘点文档提交，历史验证不算本轮证据 |
| `docs/unified-user-system-audit-2026-12-25.md` | 既有跟进记录 | 保留；随基线盘点文档提交，历史验证不算本轮证据 |
| `frontend/src/App.tsx` | A03；群授权页另含 B01/B04 | 保留；管理员与 Bot 组合变更，已入独立审查提交 `e1e27ef` |
| `frontend/src/features/admin/DatabaseAdminPage.tsx` | A03；群授权页另含 B01/B04 | 保留；管理员与 Bot 组合变更，已入独立审查提交 `e1e27ef` |
| `frontend/src/features/admin/ModelCardsAdminPage.tsx` | A03；群授权页另含 B01/B04 | 保留；管理员与 Bot 组合变更，已入独立审查提交 `e1e27ef` |
| `frontend/src/features/admin/SystemAdminCenter.tsx` | A03；群授权页另含 B01/B04 | 保留；管理员与 Bot 组合变更，已入独立审查提交 `e1e27ef` |
| `frontend/src/features/admin/TeacherInvitationsAdminPage.tsx` | A03；群授权页另含 B01/B04 | 保留；管理员与 Bot 组合变更，已入独立审查提交 `e1e27ef` |
| `frontend/src/features/admin/UserAdminPage.tsx` | A03；群授权页另含 B01/B04 | 保留；管理员与 Bot 组合变更，已入独立审查提交 `e1e27ef` |
| `frontend/src/features/auth/AuthPortal.tsx` | A03；群授权页另含 B01/B04 | 保留；管理员与 Bot 组合变更，已入独立审查提交 `e1e27ef` |
| `frontend/src/features/auth/ProfilePage.tsx` | A03；群授权页另含 B01/B04 | 保留；管理员与 Bot 组合变更，已入独立审查提交 `e1e27ef` |
| `frontend/src/features/auth/TeacherInvitationRegistrationPage.tsx` | A03；群授权页另含 B01/B04 | 保留；管理员与 Bot 组合变更，已入独立审查提交 `e1e27ef` |
| `frontend/src/features/auth/authApi.ts` | A03；群授权页另含 B01/B04 | 保留；管理员与 Bot 组合变更，已入独立审查提交 `e1e27ef` |
| `frontend/src/types.ts` | A03；群授权页另含 B01/B04 | 保留；管理员与 Bot 组合变更，已入独立审查提交 `e1e27ef` |
| `integrations/astrbot_plugin_moyin/automatic_companion.py` | B02 规范私人主体 | 保留；管理员与 Bot 组合变更，已入独立审查提交 `e1e27ef` |
| `integrations/astrbot_plugin_moyin/client.py` | A/B 共享适配/回归源码 | 保留；管理员与 Bot 组合变更，已入独立审查提交 `e1e27ef` |
| `integrations/astrbot_plugin_moyin/group_drafts.py` | A/B 共享适配/回归源码 | 保留；管理员与 Bot 组合变更，已入独立审查提交 `e1e27ef` |
| `integrations/astrbot_plugin_moyin/main.py` | A/B 共享适配/回归源码 | 保留；管理员与 Bot 组合变更，已入独立审查提交 `e1e27ef` |
| `integrations/astrbot_plugin_moyin/notification_worker.py` | B02/B03 私人通知与配对 | 保留；管理员与 Bot 组合变更，已入独立审查提交 `e1e27ef` |
| `integrations/astrbot_plugin_moyin/wecom_cli.py` | B02/B03 私人通知与配对 | 保留；管理员与 Bot 组合变更，已入独立审查提交 `e1e27ef` |
| `integrations/tests/test_group_drafts.py` | A/B 共享适配/回归源码 | 保留；管理员与 Bot 组合变更，已入独立审查提交 `e1e27ef` |
| `integrations/tests/test_moyin_client.py` | A/B 共享适配/回归源码 | 保留；管理员与 Bot 组合变更，已入独立审查提交 `e1e27ef` |
| `integrations/tests/test_moyin_commands.py` | A/B 共享适配/回归源码 | 保留；管理员与 Bot 组合变更，已入独立审查提交 `e1e27ef` |
| `integrations/tests/test_notification_worker.py` | B02/B03 私人通知与配对 | 保留；管理员与 Bot 组合变更，已入独立审查提交 `e1e27ef` |
| `backend/app/core/extension_state.py.bak-20261229-114755` | 原会话保留 | 保留，禁止改写/暂存/提交/删除；交原会话处理 |
| `backend/app/repositories/administrator_roles.py` | A01/A02 已实现待验证 | 保留；管理员与 Bot 组合变更，已入独立审查提交 `e1e27ef` |
| `backend/tests/conftest.py.bak-20261229-114755` | 原会话保留 | 保留，禁止改写/暂存/提交/删除；交原会话处理 |
| `backend/tests/test_legacy_confirmation_upgrade.py` | 记忆链路/旧库兼容 | 保留；记忆链路/旧库兼容，已入独立审查提交 `d5a1f62` |
| `backend/tests/test_single_administrator_and_bot_capabilities.py` | A01/A02/B01/B02/B03 共享契约 | 保留；管理员与 Bot 组合变更，已入独立审查提交 `e1e27ef` |
| `backend/tests/test_update_candidate_builder.py` | 升级预演依赖待收口 | 保留未提交/deferred：预演工具依赖受保护 owner 新 API；成套交原会话收口 |
| `backend/tests/test_upgrade_preflight_tools.py` | 升级预演依赖待收口 | 保留未提交/deferred：预演工具依赖受保护 owner 新 API；成套交原会话收口 |
| `deploy/README-server-update-20261230.md` | 升级预演依赖待收口 | 保留未提交/deferred：预演工具依赖受保护 owner 新 API；成套交原会话收口 |
| `deploy/build_update_candidate.py` | 升级预演依赖待收口 | 保留未提交/deferred：预演工具依赖受保护 owner 新 API；成套交原会话收口 |
| `deploy/check_update_candidate.py` | 升级预演依赖待收口 | 保留未提交/deferred：预演工具依赖受保护 owner 新 API；成套交原会话收口 |
| `deploy/preflight_sandbox/sitecustomize.py` | 升级预演依赖待收口 | 保留未提交/deferred：预演工具依赖受保护 owner 新 API；成套交原会话收口 |
| `deploy/run_upgrade_rehearsal.py` | 升级预演依赖待收口 | 保留未提交/deferred：预演工具依赖受保护 owner 新 API；成套交原会话收口 |
| `deploy/snapshot_upgrade_storage.py` | 升级预演依赖待收口 | 保留未提交/deferred：预演工具依赖受保护 owner 新 API；成套交原会话收口 |
| `docs/onnx-minilm-emotion-semantic-followup-2026-12-30.md` | 既有跟进记录 | 保留；随基线盘点文档提交，历史验证不算本轮证据 |
| `docs/unified-admin-bot-followup-2026-12-30.md` | 既有跟进记录 | 保留；随基线盘点文档提交，历史验证不算本轮证据 |
| `frontend/src/features/admin/GroupFlowGrantsAdminPage.tsx` | A03；群授权页另含 B01/B04 | 保留；管理员与 Bot 组合变更，已入独立审查提交 `e1e27ef` |
| `frontend/src/features/admin/groupFlowGrantsAdmin.css` | A03；群授权页另含 B01/B04 | 保留；管理员与 Bot 组合变更，已入独立审查提交 `e1e27ef` |

### B01 保留依据（按文件判断）

| 文件 | 已核对实现/保留原因 |
| --- | --- |
| `backend/app/services/bot_integration.py` | 签发/消费固定规范对、复核 SQL/owner、拒绝无固定对旧 active binding、幂等请求绑定代次、SSO 会话围栏。保留，不能回退为按当前账号推导旧绑定。 |
| `backend/app/services/bot_class_codes.py` | 批量签发固定目标规范对、管理员写入复核，与 A02 共享。保留。 |
| `backend/app/repositories/group_flow_tasks.py` | 固定管理员对、当前绑定、角色授权修订、精确四元来源及班级范围；重绑/撤权再授权须重新配置；停用保留记录。保留。 |
| `backend/app/repositories/administrator_roles.py` | 显式管理员授权及授权修订是群授权依赖；不能单独丢弃。保留。 |
| `backend/app/services/security.py`、`backend/app/services/user_identity.py` | Bot SSO 票据和已签发会话都检查绑定；管理会话独立密码认证。保留。 |
| `backend/app/repositories/bot_outbox.py` | 租约固定绑定代次，旧句柄失效；未固定规范主体的旧事件留待核验，不从当前账号补造身份。保留。 |
| `backend/app/api/routes/bot.py`、`bot_group_flows.py`、`workflow_admin.py` | 规范发码/撤销、当前管理员群授权、签名来源和群任务调用链，与 A02/B04 耦合。保留。 |
| `backend/app/core/extension_migration.py`、`backend/app/repositories/user_deletion.py` | 删除/恢复 fence 和管理员授权清理；未批量清空旧绑定。保留。 |
| `backend/app/repositories/workflows.py` | 正式发布事务再次核对群授权及 publisher，避免仅预检通过后越权发布。保留。 |
| `frontend/src/features/admin/GroupFlowGrantsAdminPage.tsx`、配套 CSS、`SystemAdminCenter.tsx`、`App.tsx` | 群授权管理入口及 capability/规范用户缓存隔离，与 A03/B04 成套保留。 |
| `integrations/astrbot_plugin_moyin/{client,group_drafts,main,notification_worker,wecom_cli}.py` | 签名 multipart、明确发布、精确私人收件配对/发送前复核；配对没有转为群授权。保留。 |
| `backend/tests/test_single_administrator_and_bot_capabilities.py`、`test_bot_integration.py`、`test_group_flow_tasks.py`、`test_bot_outbox.py` 及插件测试 | 现有回归源码随实现保留，本轮仅编译，不把历史通过记录当作本轮运行证据。 |

### 受保护文件及依赖

以下文件仅只读核对内容、差异和摘要，不修改、不暂存、不提交、不删除。`extension_state.py` 增加 parent-death/进程清理及 socket 探测；`tests/conftest.py` 的 teardown 调用其新增 `shutdown_spawned_servers`，两者应由原会话配套提交。A/B 产品代码未引用该新增清理 API；但 `deploy/run_upgrade_rehearsal.py:70,124` 显式导入/调用 `shutdown_spawned_servers`，依赖 P 组。因此 D 组 8 个预演/候选构建文件成套保留未提交，不把它们标成可独立使用的 Git 基线。隔离验证环境仍应注明是否包含这组 owner 生命周期补丁。

| 文件 | SHA-256（结束时须复核） |
| --- | --- |
| `backend/app/core/extension_state.py` | `5d6694dfde0378c2f0b589d7659804f2262e11010f7b8abf033ed5c51c4c646b` |
| `backend/app/core/extension_state.py.bak-20261229-114755` | `76f49182edfb2465be921c6174b3fbc6cdaff37fa7c44c17367972313ad29aa1` |
| `backend/tests/conftest.py` | `d68b04a3200a52cb48e66509c553244259784af3082ef02429f372ce3a792a79` |
| `backend/tests/conftest.py.bak-20261229-114755` | `5ef58109bc8af46055cad3b99fa772369aededaf77835d6ef20cf77d39dfe033` |

## 4. 新服务器只读代码核对

- `huangwy@111.14.140.133:/ai/users/huangwy/moyin`：无 `.git`；对比 758 个本地指定代码/运行时/前端源码/依赖声明及 deploy 文件，**一致 193、不同 209、缺失 356**。缺失数含前端源码及维护工具，不能解释为同等数量的生产故障。逐文件双端 SHA-256 见 inventory JSON。
- 实际运行插件目录 `astrbot/data/plugins/astrbot_plugin_moyin` 另行核对：31 个文件中 21 个一致、10 个不同、0 个缺失；不能只同步仓库 integrations 而漏掉进程加载目录。
- 服务元数据只读显示 `moyin-backend.service` 与 `moyin-web.service` active；`moyin-astrbot.service` 未找到 unit/为 inactive，不据此推断 AstrBot 进程不存在。切换前须重新定位全部 worker/owner/插件写入者。

| 关键文件 | 新服务器与当前 103 工作树 |
| --- | --- |
| `backend/app/services/user_identity.py` | 缺失 |
| `backend/app/repositories/users.py` | 缺失 |
| `backend/app/repositories/administrator_roles.py` | 缺失 |
| `backend/app/core/database.py` | 不同 |
| `backend/app/core/extension_state.py` | 不同 |
| `backend/app/core/extension_migration.py` | 不同 |
| `backend/app/services/security.py` | 不同 |
| `backend/app/services/bot_integration.py` | 不同 |
| `backend/app/services/bot_class_codes.py` | 不同 |
| `backend/app/repositories/group_flow_tasks.py` | 不同 |
| `backend/app/repositories/bot_outbox.py` | 不同 |
| `backend/app/repositories/workflows.py` | 不同 |
| `backend/app/api/routes/user_admin.py` | 不同 |
| `backend/app/api/routes/bot.py` | 不同 |
| `backend/app/api/routes/bot_group_flows.py` | 不同 |
| `backend/app/repositories/memory_graph_projection.py` | 不同 |
| `backend/app/services/memory_agent_worker.py` | 不同 |
| `backend/app/services/memory_agent_fill_worker.py` | 不同 |
| `backend/pyproject.toml` | 不同 |
| `backend/uv.lock` | 缺失 |
| `frontend/package.json` | 缺失 |
| `frontend/package-lock.json` | 缺失 |
| `frontend/src/App.tsx` | 缺失 |
| `frontend/src/features/admin/GroupFlowGrantsAdminPage.tsx` | 缺失 |

服务器另有三个历史运行时文件：

- `backend/runtime/memory-agent/fill-job-runner.js`：保留至发布清单逐项确认/移入回退目录；旧根级 JS/package.json 可能遮蔽新 Core/MTS，不能覆盖后遗留并宣称同版。
- `backend/runtime/memory-agent/job-runner.js`：保留至发布清单逐项确认/移入回退目录；旧根级 JS/package.json 可能遮蔽新 Core/MTS，不能覆盖后遗留并宣称同版。
- `backend/runtime/memory-agent/package.json`：保留至发布清单逐项确认/移入回退目录；旧根级 JS/package.json 可能遮蔽新 Core/MTS，不能覆盖后遗留并宣称同版。

## 5. 依赖差异与统一目标

代码基线采用 103；依赖规范采用同一 Git 提交内的 `backend/pyproject.toml` + `backend/uv.lock`、前端/JS `package-lock.json`。103 当前环境也有漂移，不以 `pip freeze` 覆盖声明或直接复制 venv。以下 103 列为 `backend/.venv`，目标列是 lock 版本（多版本按 Python/platform marker 选取）。

| 包/运行时 | 仓库约束/锁定目标 | 103 实装 | 新服务器后端实装 |
| --- | --- | --- |
| Python | 项目 >=3.11；隔离环境拟统一 3.11.18，须按 lock marker 选包 | 3.11.15 | 3.11.18 |
| `onnxruntime` | 1.20.1（assessment 可选，不含模型制品） | 1.32.0 | 1.31.1 |
| `tokenizers` | 0.22.1（assessment 可选，不含模型制品） | 未安装 | 未安装 |
| `numpy` | 2.4.6/2.5.5 | 2.4.6 | 2.4.6 |
| `cryptography` | 50.0.0 | 51.0.1 | 50.0.0 |
| `httpx` | 0.27.2 | 0.29.0 | 0.27.2 |
| `fastapi` | 0.166.0 | 0.169.1 | 0.162.2 |
| `starlette` | 1.10.0 | 1.11.2 | 1.10.0 |
| `pydantic` | 2.14.4 | 2.14.4 | 2.14.3 |
| `pydantic-settings` | 2.16.4 | 2.16.4 | 2.16.2 |
| `uvicorn` | 0.56.0 | 0.58.0 | 0.54.0 |
| `python-multipart` | 0.0.34 | 0.0.37 | 0.0.33 |
| `jinja2` | 3.1.6 | 3.1.6 | 3.1.6 |
| `pymupdf` | 2.2 | 2.3 | 2.1 |
| `markitdown` | 0.1.7 | 0.1.7 | 0.1.7 |
| `jsonschema` | 4.26.0 | 4.26.0 | 4.26.0 |

- `onnxruntime==1.20.1`、`tokenizers==0.22.1` 位于可选 `assessment`；安装包不等于安装/启用模型。本次不安装任何包。后续若保留 assessment，双端均按 lock 安装该 extra；若仅 deterministic，则双端都不选该 extra，不靠现有漂移包满足能力。
- AstrBot 与后端必须分环境：插件要求 `httpx>=0.28,<1`，后端要求 `<0.28`；不能合并到同一 venv。新服务器 AstrBot 为 Python 3.12.16，103 AstrBot 为 3.11.18。四个环境的完整包版本、后端 67 项/AstrBot 82 项双端包差异及前端安装包见 JSON。AstrBot 宿主无本仓库统一传递锁，须固定实际宿主 commit 与插件依赖快照后另行锁定，不能声称 uv.lock 约束了宿主。
- .local/bin/uv 在新服务器项目目录尚不存在，Git 2.34.1 已有；Git 元数据缺失不等于未安装 Git。Node/npm 已核对为 24.18.0/11.16.0。Node/npm 固定项目内 `.local/node` 的 24.18.0 / 11.16.0；前端和 `backend/runtime/javascript` 均从各自 package-lock 用 `npm ci`，不使用系统 Node，不把 node_modules、venv、Conda、模型或运行配置提交到 Git。
- `deploy/install.sh` 当前用宽范围 `uv pip install`，且含 apt/sudo 与 venv clear，不是新服务器本次对齐命令；后续改用隔离新环境 `uv sync --locked`，不直接运行此安装脚本。

## 6. 本地整理提交方案与执行证据

检测到盘点期间另一进程 push 后，未对共享分支/暂存区进行写入。为完成已授权的可审查提交，使用独立本地 clone `/root/outputs/code-baseline-review-20261231`，分支 `review/baseline-alignment-20261231`，固定父提交 `9b245591d002984a5bab17b11a87898aa4ad821d`。该 clone 的 origin 是本地 `/root/moyin`，没有配置或执行 GitHub push；103 原分支和暂存区保持原样。

| 提交 | 范围 | 文件数 |
| --- | --- | --- |
| `e1e27ef` `feat: converge canonical administrator and Bot authorization flows` | A01/A02 及同文件耦合 A03/B01—B04，含显式管理员、规范发码、绑定/SSO/群授权、私人主体、通知、群发布与前端/插件、既有回归源码 | 66 |
| `d5a1f62` `fix: preserve canonical memory and legacy upgrade receipts` | 旧确认回执原子迁移、canonical graph dirty、表单证据/回执链、fill runner、旧 schema 盘点及既有回归源码；依赖上一提交，不单独 cherry-pick | 16 |
| 文档提交（同审查分支） | 本清单/机器清单、统一用户/管理员跟进及既有语义待办文档；最终 SHA 见交付 `DELIVERY.json` | 7 |

两个代码提交的 82 个 Git blob 均与 103 快照按原仓库 `core.autocrlf=input` 规则计算的 blob 一致。审查 clone 复用原仓库 CRLF 归一化配置，仅改变提交文本的行尾表示，不改写 103 源文件。`extension_state.py` 和 `tests/conftest.py` 在审查提交中仍是父提交版本；两个 `.bak` 未进入历史。D 组 8 个工具文件仍保留未提交。源码 SHA 与 Git blob 双列记录在 inventory JSON。

交付将额外生成完整分支 bundle 和 `DELIVERY.json`（提交 SHA、bundle 摘要、校验结果），存放 `/root/outputs/code-baseline-delivery-20261231/`，方便只读核对及后续导入，不是安装包。没有直接导入/快进 103 共享分支。

基础校验已通过：**71 个 Python 文件 `py_compile`**（含暂未提交的维护工具；排除 P 组与 `.bak`，字节码仅落 `/tmp`）、**`git diff --check`**、**Node 24.18.0 / npm 11.16.0 前端 `tsc --project frontend/tsconfig.json --noEmit --incremental false`**；不导入业务 app、不启动 owner、不运行测试套件、不调用模型。历史 MEMORY 的 96/187 等结果仅作来源记录，不算本轮证据。

## 7. 新服务器同步具体步骤（仅方案，等待确认）

### 7.1 提交与推送边界

1. 确认其他会话暂停共享 Git 写入后，先复核 103 HEAD 和当前文件仍匹配本清单，再导入审查分支；不能直接在脏工作区 `merge --ff-only` 覆盖同文件。建议先保留本轮明确列出的 82 个已纳入文件补丁与未跟踪新增文件，再仅对清单内文件核对“与审查 blob 等价”后清理其工作区差异，最后快进；若不等价，停止逐项处理。P/D/L 组不在清理范围。该回填会改当前代码 checkout，等待确认，不在本轮执行。原会话需独立收口受保护 owner/conftest 与 D 组依赖，明确发布基线。当前 103 工作树不能直接等同任何 Git commit。
2. 已在独立 clone 按 103 快照整理上述 2 个代码提交和文档提交。确认后可从 bundle 导入只新增审查 ref：`git fetch /root/outputs/code-baseline-delivery-20261231/baseline-review.bundle refs/heads/review/baseline-alignment-20261231:refs/heads/review/baseline-alignment-20261231`，再按上一步受控快进或直接推该审查分支供 GitHub review。复核完整提交清单、基础校验和不含密钥/数据；把经审查最终提交完整 SHA 固定为 `BASELINE_SHA`。最终回复先列将推送的提交范围，获准后才执行普通 fast-forward push；禁止 force push、改 SSH/凭据或绕过权限。
3. 对 GitHub 执行只读 `git ls-remote origin refs/heads/feat/visual-redesign`，确认 SHA 与待交付完全一致。推送凭据失败则停报，不换账号绕过。若分支有他人新提交，先重新核对合并范围。

### 7.2 先在全新旁路目录补 Git，保持运行目录不变

下列命令为待确认后的模板。`BASELINE_SHA` 必须换成上一步确认过的完整 SHA；GitHub 私有仓库无权限时停止，按现有授权申请只读权限；无网络时可由 103 的已审查提交生成 git bundle 并校验摘要导入，不能用匿名压缩包冒充 Git 基线。

```bash
BASELINE_SHA=<已确认的完整提交SHA>
git clone --no-checkout --branch feat/visual-redesign git@github.com:Hyjkblj/moyinbot.git /ai/users/huangwy/moyin-releases/$BASELINE_SHA
git -C /ai/users/huangwy/moyin-releases/$BASELINE_SHA checkout --detach "$BASELINE_SHA"
git -C /ai/users/huangwy/moyin-releases/$BASELINE_SHA rev-parse HEAD
git -C /ai/users/huangwy/moyin-releases/$BASELINE_SHA status --porcelain
```

不在旧运行目录执行 `git reset --hard`、`git clean`、整目录 rsync --delete 或覆盖式 git checkout。旁路 checkout 的 `.git` 是正式元数据。切换时若必须沿用原路径，应先完整保留旧目录，再把已核对 checkout 设置为 `/ai/users/huangwy/moyin`；运行数据经显式清单映射/迁移，不能把旧服务目录直接纳入 Git。

### 7.3 在旁路目录建立统一依赖（需另行确认后才安装）

```bash
cd /ai/users/huangwy/moyin-releases/$BASELINE_SHA
export PATH="$PWD/.local/node/bin:$PWD/.local/bin:$PATH"
# 先离线/按固定校验和准备项目 Node 24.18.0、npm 11.16.0、uv 0.11.25
# 项目内工具准备就绪后，选择现有 Python 3.11.18 创建全新后端 .venv
.local/bin/uv sync --project backend --python /ai/users/huangwy/moyin/envs/moyin-backend/bin/python --locked --no-dev
# assessment 如确定需要，双端统一追加 --extra assessment；不下载模型制品
npm --prefix frontend ci
npm --prefix backend/runtime/javascript ci
.local/bin/uv pip check --python backend/.venv/bin/python
```

103 也在新的隔离环境按同一 SHA 和 lock 建环境、核对包版本，不就地改现有运行 venv。AstrBot 另建环境，固定宿主来源 commit 和宿主 lock，再安装同 SHA 插件要求；保留原插件配置/数据，采用 `integrations/astrbot_plugin_moyin` 的 Git 源生成部署副本并校验摘要。没有完成该宿主锁定前，依赖全量一致仍未关闭。

### 7.4 正式切换、数据迁移和回退（必须另外确认）

1. 确认维护窗口、精确 unit/worker/owner 和服务管理方式；先只读重新核对运行目录与本清单摘要。D 组预演工具当前尚未入本轮提交，不能从审查基线直接调用；须由原会话先与 P 组依赖一起提交并审查，或者另做无该 API 依赖的工具，不可临时复制半套。
2. 停止相关写入者、确认 JSON owner 退出后，配套备份 SQLite（含 WAL 处理）、完整 storage/附件、JSON owner、两个删除账本、配置、实际插件与静态入口；保留权限及摘要。在线迁移快照不能代替整套冷备。
3. 在副本内按最终提交工具执行旧库初始化与统一身份 preview/apply/verify；资源 owner、管理员授权、绑定/群授权、删除代次逐项对账，无法核实保留 deferred，不把所有旧账号提升为管理员。不得在本阶段对真实数据库执行。
4. 经副本对账和审批后才切换代码、映射运行数据及现有密钥配置；按精确清单把三个旧根级 runtime 文件移入回退目录，不静默覆盖/删除。静态产物、实际 AstrBot 插件与后端同一 SHA。语义保持 partial + deterministic。
5. 按既有服务方式启动并做真实权限/绑定/群发布/通知/附件/记忆验收（另阶段授权）；记录 Git SHA、依赖快照、前端/插件摘要。不可用 HTTP 200 替代业务结果。
6. 回退需成套处理代码、数据库迁移及 owner/删除账本；迁移后新写入与新删除发生时不得直接恢复旧库复活数据。

### 7.5 后续所有修改从 Git 走

- 单一源分支为 `feat/visual-redesign`，合并/默认分支策略另定；不擅自把旧 main 作为最新或强制改主分支。
- 开发从已确认 SHA 建分支/提交，GitHub 审查后发布固定 SHA；服务器只拉取已审查提交，不再手改线上源码；实际插件副本/前端产物按该提交构建，配置和数据独立。
- 关闭对齐需要：103 非保护产品文件与 Git 相同、保护补丁归属已解决、GitHub SHA 相同、目标运行 SHA/插件/前端摘要及依赖一致，并完成另行授权的迁移与真实验收。本轮尚不宣称达成三端对齐。

## 8. 尚需确认的动作与完成边界

- **共享分支写入协调**：检测到的 push 已由只读 ls-remote 确认到 `9b24559`，本轮无 push；当前原分支未被本轮移动。等待其他会话停写确认后才导入/快进，避免把别人后续变更混入或覆盖。
- **GitHub 提交范围**：拟发布 `9b24559` 之后上述 3 个审查提交（2 代码 + 1 文档）；P/D/L 不含在内。推送前最终回复先说明范围；无凭据/权限时停止，不改密钥、不换身份绕过。
- **另一会话归属**：P 组 4 文件保持原摘要；D 组 8 文件依赖其 API 保留未提交。原会话收口和审查后，才能把完整 103 运行实现称为一个 Git 发布基线。
- **依赖统一**：新建隔离后端/AstrBot 环境、锁定宿主、选定 assessment extra、双端按锁定版本重建均待确认；当前环境未安装/卸载任何包，未装模型。
- **新服务器变更**：旁路 clone/依赖准备、维护窗口、停写者、配套冷备、迁移、代码/静态/插件切换及回退动作均未执行。真实模型/OSS/企微/浏览器验收不在本轮基础校验内。
