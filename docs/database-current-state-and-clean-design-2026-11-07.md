# 墨印数据库现状与精简方案

核对日期：2026-11-07（Asia/Singapore）。代码基线：`96c7f94`。

> 后续状态：2026-11-08 已完成 JSON 切换，实际业务库现为 37 张原表。本文保留切换前的结构审计记录；当前事实、数据去向和运维步骤见 [实施及运维说明](database-json-storage-operations-2026-11-08.md)。

本文覆盖本地 `backend/storage/app.db` 的全部非 SQLite 内部表。字段、外键、唯一约束和行数来自只读查询，业务用途结合当前源码核对。**现状与末尾目标方案分开描述；目标方案尚未实施。**

## 1. 当前结论

- 当前共 **50 张表：49 张业务表、1 张迁移记录表，合计 438 个字段**。
- 文档生成已经采用“原文 OSS、暂存前前端 JSON、暂存后复用 OA”，没有独立导入任务表。
- 进度快照、风险评估、后台刷新游标表已经删除，不再持久化这些计算结果。
- Bot 仍复用学生、教师账号；不存在 `account_subjects`，四张 Bot 表通过角色和账号 ID 关联。
- `quick_check=ok`，`foreign_key_check` 无异常。这只能证明已声明外键的完整性，不能证明 JSON 引用、多态账号关联和权限都正确。
- 当前主要问题是**关联约束不足、少量可推导数据仍重复保存、一个可合并的反馈扩展表**。不能按空表数量判断是否删除。

| 业务域 | 表数 | 数据职责 |
| --- | ---: | --- |
| 账号、登录与注册 | 8 | 学生、教师、会话、注册准入、邀请、短信与找回密码 |
| OA 流程 | 7 | 流程草稿、发布版本、名单、素材、学生实例、教师预览 |
| 节点运行 | 6 | 节点状态、草稿、提交、延期、返工、模板下载 |
| 业务文件 | 2 | 学生上传、教师个人文件 |
| 审核与模型 | 9 | 自动任务、审核步骤、人工反馈、模型连接 |
| Bot 与通知 | 7 | 绑定、SSO、Outbox、防重放、幂等、通知偏好 |
| 记忆、情绪与人格 | 6 | 长期记忆、当前情绪、互动画像、对话证据、反思和变化历史 |
| 通用支撑 | 5 | 审计、导出、OSS 清理、评语、迁移记录 |
| **合计** | **50** | 含 1 张迁移记录表 |

### 1.1 已删除与仍保留的边界

| 对象 | 当前状态 |
| --- | --- |
| `flow_imports`、`flow_import_events` | 已删除；保存后的资料归 `flows`，操作事件归 `audit_logs` |
| `student_risk_assessments` | 已删除，教师风险接口已下线 |
| `student_progress_refresh_state` | 已删除，原后台刷新任务已下线 |
| `student_progress_snapshots` | 已删除，冻结快照读写和数据库导出已移除 |
| `psychology_sessions`、`psychology_support_requests`、`psychology_audit_events` | 已删除，不属于当前表结构 |
| `account_subjects` | 尚未创建，只是此前备选方案 |
| `/api/flow-imports`、`repositories/flow_imports.py` | 保留兼容命名，实际操作 OA 主表，不代表导入表仍存在 |
| `/api/student/progress-summary` | 仍存在，实时计算，响应中仍含速度、预计完成日期等规则推算字段；删除快照表不等于已删除整个预测接口 |
| `/api/bot/student/progress` | 读取 OA 实时业务事实，不依赖快照、风险表 |

### 1.2 字段去重已经完成的部分

`flows.authoring_meta_json.candidate` 已不再保存 `title`、`description`、`config`，而是读取 `flows.name`、`flows.description`、`flows.draft_config` 重建；仍保存 `schemaVersion`、`annotations`、`questions`。

本地一条文档生成流程的元数据现为 **61,376 个字符、90,212 个 UTF-8 字节**。SQLite `length(TEXT)` 得到的是字符数，不能直接称为文件字节大小。

## 2. 关键业务链路

### 2.1 OA 与文件

```mermaid
flowchart LR
    W[前端 JSON 工作区] -->|点击暂存| F[flows 草稿与导入依据]
    W -->|原文文件| O[OSS]
    F -->|原文 Key| O
    F -->|审核后发布| V[flow_versions]
    V --> I[flow_instances]
    I --> N[node_instances]
    N --> D[node_drafts]
    N --> S[node_submissions]
    S --> A[audit_runs / audit_jobs]
    F --> L[audit_logs]
    F --> R[flow_assets]
    R --> O
    N --> U[student_uploaded_files]
    U --> O
```

`flows.draft_config` 是可编辑配置，`flow_versions.config_snapshot` 是发布/预览时的配置，`node_submissions.payload_snapshot` 是正式提交内容。这三类 JSON 属于不同时间、不同责任主体，不能按“都保存 JSON”合并。

### 2.2 Bot 身份

```text
外部身份 (corp_id, platform, wecom_user_id)
  → wecom_identity_bindings
  → (account_role, account_id)
      student → student_accounts.id
      teacher → teacher_accounts.id

绑定码 bot_bind_codes → 待绑定账号
SSO bot_sso_tokens → 绑定记录 + 签发时账号
通知 bot_outbox → 接收账号 → 发送时选择有效平台绑定
```

学生 ID=1 与教师 ID=1 是不同账号；超级管理员也是教师账号，通过 `teacher_accounts.role` 区分权限。当前上述账号关系没有数据库外键，绑定和发送时由应用代码校验。

## 3. 全量表结构

本节完整保留现状，**不把建议删除字段提前从清单中省略**。每张表列出用途、当前行数、全部字段、外键及唯一约束。

标记：`PK` 主键；`NN` 显式 `NOT NULL`；`?` 可空；`D=` 默认值；`UQ` 唯一约束。SQLite 的部分 `TEXT PRIMARY KEY` 没有显式 `NOT NULL`，不能据 `PK` 推断已经强制禁止空值，后续重建时应补齐。JSON 在数据库中实际类型为 `TEXT`。

行数是核对时点的本地记录数，可能包含预览、失效或历史记录，不表示业务是否启用。

### 3.1 账号、登录与注册（8 张）

#### `student_accounts`

学生账号；正式学生与教师预览学生共用此表，用 account_kind 区分。 当前 2 行，12 个字段。

| 字段 | 类型与约束 | 含义 |
| --- | --- | --- |
| `id` | `INTEGER / PK` | 记录主键 |
| `student_no` | `TEXT / NN` | 学生学号 |
| `name` | `TEXT / NN` | 学生姓名 |
| `password_hash` | `TEXT / NN` | 密码校验哈希 |
| `must_change_password` | `INTEGER / NN / D=0` | 是否必须修改初始密码 |
| `status` | `TEXT / NN / D='active'` | 业务生命周期/执行状态 |
| `account_kind` | `TEXT / NN / D='normal'` | 正式/预览账号类型 |
| `preview_owner_teacher_id` | `INTEGER / ?` | 预览学生归属教师 |
| `created_at` | `TEXT / NN` | 创建时间 |
| `updated_at` | `TEXT / NN` | 最近修改时间 |
| `phone` | `TEXT / ?` | 安全手机号 |
| `phone_verified_at` | `TEXT / ?` | 手机号核验时间 |

外键：`(preview_owner_teacher_id) → teacher_accounts(id); DELETE NO ACTION`

唯一：`(preview_owner_teacher_id) WHERE preview_owner_teacher_id IS NOT NULL`；`(phone)`；`(student_no)`。

检查：`must_change_password IN (0, 1)`；`account_kind IN ('normal', 'preview')`。

#### `teacher_accounts`

教师与超级管理员账号，role 区分权限。 当前 1 行，11 个字段。

| 字段 | 类型与约束 | 含义 |
| --- | --- | --- |
| `id` | `INTEGER / PK` | 记录主键 |
| `employee_no` | `TEXT / NN` | 教师工号 |
| `name` | `TEXT / NN` | 教师姓名 |
| `password_hash` | `TEXT / NN` | 密码校验哈希 |
| `status` | `TEXT / NN / D='active'` | 业务生命周期/执行状态 |
| `role` | `TEXT / NN / D='teacher'` | 教师权限级别：teacher / super_admin |
| `created_at` | `TEXT / NN` | 创建时间 |
| `updated_at` | `TEXT / NN` | 最近修改时间 |
| `phone` | `TEXT / ?` | 安全手机号 |
| `phone_verified_at` | `TEXT / ?` | 手机号核验时间 |
| `must_change_password` | `INTEGER / NN / D=0` | 是否必须修改初始密码 |

外键：无显式外键。

唯一：`(phone)`；`(employee_no)`。

检查：`role IN ('teacher', 'super_admin')`；`must_change_password IN (0, 1)`。

#### `student_sessions`

学生网页登录会话，保存凭证哈希，不保存明文 Token。 当前 1 行，5 个字段。

| 字段 | 类型与约束 | 含义 |
| --- | --- | --- |
| `id` | `INTEGER / PK` | 记录主键 |
| `student_account_id` | `INTEGER / NN` | 学生账号 ID |
| `token_hash` | `TEXT / NN` | 凭证哈希 |
| `expires_at` | `TEXT / NN` | 有效期截止时间 |
| `created_at` | `TEXT / NN` | 创建时间 |

外键：`(student_account_id) → student_accounts(id); DELETE CASCADE`

唯一：`(token_hash)`。

#### `teacher_sessions`

教师网页登录会话，独立教师外键。 当前 1 行，5 个字段。

| 字段 | 类型与约束 | 含义 |
| --- | --- | --- |
| `id` | `INTEGER / PK` | 记录主键 |
| `teacher_account_id` | `INTEGER / NN` | 教师账号 ID |
| `token_hash` | `TEXT / NN` | 凭证哈希 |
| `expires_at` | `TEXT / NN` | 有效期截止时间 |
| `created_at` | `TEXT / NN` | 创建时间 |

外键：`(teacher_account_id) → teacher_accounts(id); DELETE CASCADE`

唯一：`(token_hash)`。

#### `registration_allowlist`

学生注册准入信息；与流程名单不同，允许导入后补全。 当前 1 行，5 个字段。

| 字段 | 类型与约束 | 含义 |
| --- | --- | --- |
| `id` | `INTEGER / PK` | 记录主键 |
| `class_name` | `TEXT / NN / D=''` | 班级名称 |
| `student_no` | `TEXT / NN / D=''` | 学生学号 |
| `name` | `TEXT / NN / D=''` | 准入学生姓名 |
| `created_at` | `TEXT / NN` | 创建时间 |

外键：无显式外键。

唯一：`(student_no) WHERE student_no <> ''`。

普通索引：`(class_name)`。

#### `teacher_invitations`

教师注册邀请，记录签发、消费、撤销与有效期。 当前 0 行，11 个字段。

| 字段 | 类型与约束 | 含义 |
| --- | --- | --- |
| `id` | `TEXT / PK` | 记录主键 |
| `employee_no` | `TEXT / NN` | 教师工号 |
| `name` | `TEXT / NN` | 受邀教师姓名 |
| `token_hash` | `TEXT / NN` | 凭证哈希 |
| `status` | `TEXT / NN / D='active'` | 业务生命周期/执行状态 |
| `expires_at` | `TEXT / NN` | 有效期截止时间 |
| `created_by` | `INTEGER / NN` | 创建主体 |
| `created_at` | `TEXT / NN` | 创建时间 |
| `used_by_teacher_id` | `INTEGER / ?` | 消费邀请注册的教师 |
| `used_at` | `TEXT / ?` | 凭证使用时间 |
| `revoked_at` | `TEXT / ?` | 邀请撤销时间 |

外键：`(used_by_teacher_id) → teacher_accounts(id); DELETE SET NULL`

唯一：`(employee_no) WHERE status = 'active'`；`(token_hash)`。

检查：`length(employee_no) = 5 AND employee_no NOT GLOB '*[^0-9]*'`；`status IN ('active', 'used', 'expired', 'revoked')`。

#### `sms_challenges`

短信验证请求及校验状态；覆盖手机号绑定、改绑和找回用途。 当前 0 行，12 个字段。

| 字段 | 类型与约束 | 含义 |
| --- | --- | --- |
| `id` | `TEXT / PK` | 记录主键 |
| `role` | `TEXT / NN` | 账号角色 |
| `purpose` | `TEXT / NN` | 短信验证用途 |
| `account_id` | `INTEGER / ?` | 学生账号 ID；Bot 表中需结合 account_role 解释 |
| `phone` | `TEXT / NN` | 安全手机号 |
| `ip` | `TEXT / NN` | 请求来源 IP |
| `password_version` | `TEXT / NN` | 签发验证时的密码版本指纹 |
| `created_at` | `INTEGER / NN` | 创建时间（Unix 秒） |
| `expires_at` | `INTEGER / NN` | 有效期截止时间（Unix 秒） |
| `attempts` | `INTEGER / NN / D=0` | 已尝试次数 |
| `state` | `TEXT / NN` | 短信/找回流程状态 |
| `recovery_hash` | `TEXT / ?` | 找回流程凭证哈希 |

外键：无显式外键。

普通索引：`(ip, created_at)`；`(phone, created_at)`。

#### `password_recoveries`

找回密码的身份识别、短信确认、重置授权过程。 当前 0 行，11 个字段。

| 字段 | 类型与约束 | 含义 |
| --- | --- | --- |
| `token_hash` | `TEXT / PK` | 凭证哈希 |
| `role` | `TEXT / NN` | 账号角色 |
| `account_id` | `INTEGER / ?` | 学生账号 ID；Bot 表中需结合 account_role 解释 |
| `phone` | `TEXT / ?` | 安全手机号 |
| `password_version` | `TEXT / NN` | 签发验证时的密码版本指纹 |
| `ip` | `TEXT / NN` | 请求来源 IP |
| `created_at` | `INTEGER / NN` | 创建时间（Unix 秒） |
| `expires_at` | `INTEGER / NN` | 有效期截止时间（Unix 秒） |
| `state` | `TEXT / NN` | 短信/找回流程状态 |
| `attempts` | `INTEGER / NN / D=0` | 已尝试次数 |
| `reset_token_hash` | `TEXT / ?` | 重置密码凭证哈希 |

外键：无显式外键。

唯一：`(reset_token_hash)`。

普通索引：`(ip, created_at)`。

### 3.2 OA 流程（7 张）

#### `flows`

普通流程或固定模板的当前草稿；文档来源与人工审核元数据也在此表。 当前 4 行，21 个字段。

| 字段 | 类型与约束 | 含义 |
| --- | --- | --- |
| `id` | `TEXT / PK` | 记录主键 |
| `name` | `TEXT / NN` | 名称 |
| `description` | `TEXT / NN / D=''` | 流程描述 |
| `owner_id` | `TEXT / NN / D='teacher-local'` | 历史教师 ID 字符串，无账号外键 |
| `status` | `TEXT / NN / D='draft'` | 业务生命周期/执行状态 |
| `draft_config` | `TEXT / NN / D='{"nodes":[],"edges":[]}'` | 当前可编辑 OA 节点与连线配置 |
| `group_id` | `TEXT / ?` | 流程所属分组 |
| `kind` | `TEXT / NN / D='normal'` | 普通流程或固定模板类型 |
| `is_shared` | `INTEGER / NN / D=0` | 模板是否共享 |
| `created_at` | `TEXT / NN` | 创建时间 |
| `updated_at` | `TEXT / NN` | 最近修改时间 |
| `source_documents_json` | `TEXT / NN / D='[]'` | 原文 OSS 引用和文件元数据 |
| `authoring_meta_json` | `TEXT / NN / D='{}'` | 文档解析、分析、标注及校验依据 JSON |
| `authoring_status` | `TEXT / NN / D='NONE'` | 文档生成流程审核状态 |
| `authoring_version` | `INTEGER / NN / D=0` | 审核乐观并发版本 |
| `authoring_request_key` | `TEXT / ?` | 前端工作区保存幂等键 |
| `authoring_request_hash` | `TEXT / ?` | 首次暂存请求内容哈希 |
| `authoring_approved_hash` | `TEXT / ?` | 人工批准的草稿内容哈希 |
| `authoring_reviewed_by` | `INTEGER / ?` | 执行审核的教师 |
| `authoring_reviewed_at` | `TEXT / ?` | 人工审核时间 |
| `authoring_published_version_id` | `TEXT / ?` | 本次文档流程发布版本指针；当前无外键 |

外键：`(authoring_reviewed_by) → teacher_accounts(id); DELETE SET NULL`；`(group_id) → flow_groups(id); DELETE RESTRICT`

唯一：`(owner_id, authoring_request_key) WHERE authoring_request_key IS NOT NULL`。

检查：`kind IN ('normal', 'template')`；`is_shared IN (0, 1) AND (kind = 'template' OR is_shared = 0)`。

普通索引：`(group_id)`。

#### `flow_groups`

教师所属流程分组，组内有流程时禁止直接删除。 当前 0 行，5 个字段。

| 字段 | 类型与约束 | 含义 |
| --- | --- | --- |
| `id` | `TEXT / PK` | 记录主键 |
| `owner_teacher_id` | `INTEGER / NN` | 所属教师 |
| `name` | `TEXT / NN` | 名称 |
| `created_at` | `TEXT / NN` | 创建时间 |
| `updated_at` | `TEXT / NN` | 最近修改时间 |

外键：`(owner_teacher_id) → teacher_accounts(id); DELETE CASCADE`

唯一：`(owner_teacher_id, name)`。

检查：`length(name) BETWEEN 1 AND 60`。

普通索引：`(owner_teacher_id, created_at, id)`。

#### `flow_versions`

正式发布或学生预览时的版本快照；不能用可编辑草稿替代。 当前 3 行，8 个字段。

| 字段 | 类型与约束 | 含义 |
| --- | --- | --- |
| `id` | `TEXT / PK` | 记录主键 |
| `flow_id` | `TEXT / NN` | 流程 ID |
| `version_no` | `INTEGER / NN` | 流程发布序号 |
| `config_snapshot` | `TEXT / NN` | 版本配置快照 |
| `config_hash` | `TEXT / NN` | 配置内容哈希 |
| `status` | `TEXT / NN / D='published'` | 业务生命周期/执行状态 |
| `published_by` | `TEXT / NN` | 发布者标识，当前为文本 |
| `published_at` | `TEXT / NN` | 版本发布时间 |

外键：`(flow_id) → flows(id); DELETE CASCADE`

唯一：`(flow_id, version_no)`。

#### `flow_roster_entries`

某流程的学生准入名单，以姓名、学号匹配注册账号并检查访问权。 当前 2 行，8 个字段。

| 字段 | 类型与约束 | 含义 |
| --- | --- | --- |
| `id` | `INTEGER / PK` | 记录主键 |
| `flow_id` | `TEXT / NN` | 流程 ID |
| `student_no` | `TEXT / NN` | 学生学号 |
| `name` | `TEXT / NN` | 流程准入姓名，匹配学生身份 |
| `status` | `TEXT / NN / D='active'` | 业务生命周期/执行状态 |
| `created_at` | `TEXT / NN` | 创建时间 |
| `updated_at` | `TEXT / NN` | 最近修改时间 |
| `updated_by` | `TEXT / NN` | 修改主体 |

外键：`(flow_id) → flows(id); DELETE CASCADE`

唯一：`(flow_id, student_no)`。

检查：`status IN ('active', 'revoked')`。

#### `flow_assets`

正式节点素材，包括模板、正文图片、公告附件；仅存文件元数据，内容在 OSS。 当前 0 行，12 个字段。

| 字段 | 类型与约束 | 含义 |
| --- | --- | --- |
| `id` | `TEXT / PK` | 记录主键 |
| `asset_kind` | `TEXT / NN` | 模板、正文素材或公告附件类别 |
| `flow_id` | `TEXT / NN` | 流程 ID |
| `node_key` | `TEXT / NN` | 配置中的节点标识 |
| `storage_key` | `TEXT / NN` | OSS 对象 Key，不是文件内容 |
| `original_name` | `TEXT / NN` | 存储文件的原始/展示名称 |
| `content_type` | `TEXT / NN` | 文件 MIME 类型 |
| `size_bytes` | `INTEGER / NN` | 文件字节数 |
| `sha256` | `TEXT / NN` | 文件内容 SHA-256 |
| `etag` | `TEXT / NN` | OSS 返回的对象标识/校验元数据 |
| `created_by` | `INTEGER / NN` | 创建主体 |
| `created_at` | `TEXT / NN` | 创建时间 |

外键：`(created_by) → teacher_accounts(id); DELETE NO ACTION`；`(flow_id) → flows(id); DELETE CASCADE`

唯一：`(id, asset_kind)`；`(storage_key)`。

检查：`asset_kind IN ('template', 'content', 'announcement')`；`size_bytes >= 0`；`asset_kind != 'content' OR ( content_type IN ('image/png', 'image/jpeg', 'image/webp') AND size_bytes BETWEEN 1 AND 5242880 )`；`asset_kind != 'announcement' OR ( content_type IN ('application/pdf', 'application/vnd.openxmlformats-officedocument.wordprocessingml.document', 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet', 'application/vnd.openxmlformats-officedocument.presentationml.presentation') AND size_bytes BETWEEN 1 AND 52428800 )`。

普通索引：`(flow_id, node_key, asset_kind)`。

#### `flow_instances`

一个学生在某流程版本下的执行实例，同版本同学生唯一。 当前 3 行，7 个字段。

| 字段 | 类型与约束 | 含义 |
| --- | --- | --- |
| `id` | `TEXT / PK` | 记录主键 |
| `flow_version_id` | `TEXT / NN` | 发布/预览版本 ID |
| `student_account_id` | `INTEGER / NN` | 学生账号 ID |
| `status` | `TEXT / NN / D='in_progress'` | 业务生命周期/执行状态 |
| `started_at` | `TEXT / NN` | 学生流程开始时间 |
| `completed_at` | `TEXT / ?` | 流程完成时间 |
| `last_active_at` | `TEXT / NN` | 学生流程最近活动时间 |

外键：`(student_account_id) → student_accounts(id); DELETE NO ACTION`；`(flow_version_id) → flow_versions(id); DELETE NO ACTION`

唯一：`(flow_version_id, student_account_id)`。

普通索引：`(student_account_id, flow_version_id, last_active_at)`。

#### `flow_preview_sessions`

教师学生视角预览，关联模拟学生、临时版本、实例与预览会话。 当前 1 行，10 个字段。

| 字段 | 类型与约束 | 含义 |
| --- | --- | --- |
| `id` | `TEXT / PK` | 记录主键 |
| `teacher_account_id` | `INTEGER / NN` | 教师账号 ID |
| `preview_student_account_id` | `INTEGER / NN` | 预览使用的模拟学生 |
| `flow_id` | `TEXT / NN` | 流程 ID |
| `flow_version_id` | `TEXT / NN` | 发布/预览版本 ID |
| `flow_instance_id` | `TEXT / NN` | 学生流程实例 ID |
| `token_hash` | `TEXT / NN` | 凭证哈希 |
| `status` | `TEXT / NN` | 业务生命周期/执行状态 |
| `expires_at` | `TEXT / NN` | 有效期截止时间 |
| `created_at` | `TEXT / NN` | 创建时间 |

外键：`(flow_instance_id) → flow_instances(id); DELETE NO ACTION`；`(flow_version_id) → flow_versions(id); DELETE NO ACTION`；`(flow_id) → flows(id); DELETE NO ACTION`；`(preview_student_account_id) → student_accounts(id); DELETE NO ACTION`；`(teacher_account_id) → teacher_accounts(id); DELETE NO ACTION`

唯一：`(token_hash)`；`(flow_instance_id)`；`(flow_version_id)`；`(teacher_account_id)`。

检查：`status IN ('active', 'cleaning')`。

### 3.3 节点运行（6 张）

#### `node_instances`

学生流程中的节点当前状态、返工代次和关键时间。 当前 42 行，10 个字段。

| 字段 | 类型与约束 | 含义 |
| --- | --- | --- |
| `id` | `TEXT / PK` | 记录主键 |
| `flow_instance_id` | `TEXT / NN` | 学生流程实例 ID |
| `node_key` | `TEXT / NN` | 配置中的节点标识 |
| `status` | `TEXT / NN` | 业务生命周期/执行状态 |
| `opened_at` | `TEXT / ?` | 节点开放时间 |
| `submitted_at` | `TEXT / ?` | 提交时间 |
| `approved_at` | `TEXT / ?` | 节点审核通过时间 |
| `or_winner_node_key` | `TEXT / ?` | OR 汇合节点采用的上游节点 |
| `attempt_no` | `INTEGER / NN / D=0` | 节点/提交尝试序号 |
| `attempt_reset_no` | `INTEGER / NN / D=0` | 节点重置代次 |

外键：`(flow_instance_id) → flow_instances(id); DELETE CASCADE`

唯一：`(flow_instance_id, node_key)`。

普通索引：`(flow_instance_id, status)`。

#### `node_drafts`

学生暂存输入；与不可覆盖的正式提交分开。 当前 0 行，3 个字段。

| 字段 | 类型与约束 | 含义 |
| --- | --- | --- |
| `node_instance_id` | `TEXT / PK` | 节点运行实例 ID |
| `payload` | `TEXT / NN` | 学生暂存的输入 JSON |
| `updated_at` | `TEXT / NN` | 最近修改时间 |

外键：`(node_instance_id) → node_instances(id); DELETE CASCADE`

#### `node_submissions`

节点一次正式提交的冻结内容，提交尝试和请求幂等分别唯一。 当前 3 行，7 个字段。

| 字段 | 类型与约束 | 含义 |
| --- | --- | --- |
| `id` | `TEXT / PK` | 记录主键 |
| `node_instance_id` | `TEXT / NN` | 节点运行实例 ID |
| `attempt_no` | `INTEGER / NN` | 节点/提交尝试序号 |
| `idempotency_key` | `TEXT / NN` | 正式提交请求幂等键 |
| `payload_snapshot` | `TEXT / NN` | 正式提交内容快照 |
| `status` | `TEXT / NN` | 业务生命周期/执行状态 |
| `submitted_at` | `TEXT / NN` | 提交时间 |

外键：`(node_instance_id) → node_instances(id); DELETE CASCADE`

唯一：`(node_instance_id, idempotency_key)`；`(node_instance_id, attempt_no)`。

普通索引：`(node_instance_id, attempt_no, submitted_at, status)`。

#### `node_deadline_overrides`

学生个人节点延期，不修改全班流程配置。 当前 0 行，6 个字段。

| 字段 | 类型与约束 | 含义 |
| --- | --- | --- |
| `flow_instance_id` | `TEXT / PK(1) / NN` | 学生流程实例 ID |
| `node_key` | `TEXT / PK(2) / NN` | 配置中的节点标识 |
| `deadline_at` | `TEXT / NN` | 个人覆盖的截止时间 |
| `reason` | `TEXT / NN` | 操作/延期原因 |
| `created_by` | `TEXT / NN` | 创建主体 |
| `created_at` | `TEXT / NN` | 创建时间 |

外键：`(flow_instance_id) → flow_instances(id); DELETE CASCADE`

#### `node_redo_dependencies`

一个学生流程中的返工等待边，源节点重做通过后再开放目标节点。 当前 0 行，3 个字段。

| 字段 | 类型与约束 | 含义 |
| --- | --- | --- |
| `flow_instance_id` | `TEXT / PK(1) / NN` | 学生流程实例 ID |
| `source_node_key` | `TEXT / PK(2) / NN` | 返工依赖的源节点 |
| `target_node_key` | `TEXT / PK(3) / NN` | 返工依赖的目标节点 |

外键：`(flow_instance_id) → flow_instances(id); DELETE CASCADE`

#### `node_template_download_events`

节点实例对指定模板的下载证据；不是每次下载都新增一行。 当前 0 行，5 个字段。

| 字段 | 类型与约束 | 含义 |
| --- | --- | --- |
| `node_instance_id` | `TEXT / PK(1) / NN` | 节点运行实例 ID |
| `template_asset_id` | `TEXT / PK(2) / NN` | 被下载模板素材 ID |
| `asset_kind` | `TEXT / NN / D='template'` | 模板、正文素材或公告附件类别 |
| `student_account_id` | `INTEGER / NN` | 学生账号 ID |
| `downloaded_at` | `TEXT / NN` | 模板下载时间 |

外键：`(template_asset_id, asset_kind) → flow_assets(id, asset_kind); DELETE RESTRICT`；`(student_account_id) → student_accounts(id); DELETE CASCADE`；`(node_instance_id) → node_instances(id); DELETE CASCADE`

检查：`asset_kind = 'template'`。

普通索引：`(student_account_id, node_instance_id)`。

### 3.4 业务文件（2 张）

#### `student_uploaded_files`

学生上传的原件/扫描件；上传时可未提交，后续关联正式提交。 当前 0 行，13 个字段。

| 字段 | 类型与约束 | 含义 |
| --- | --- | --- |
| `id` | `TEXT / PK` | 记录主键 |
| `node_instance_id` | `TEXT / NN` | 节点运行实例 ID |
| `student_account_id` | `INTEGER / NN` | 学生账号 ID |
| `submission_id` | `TEXT / ?` | 正式提交 ID |
| `storage_key` | `TEXT / NN` | OSS 对象 Key，不是文件内容 |
| `original_name` | `TEXT / NN` | 存储文件的原始/展示名称 |
| `content_type` | `TEXT / NN` | 文件 MIME 类型 |
| `size_bytes` | `INTEGER / NN` | 文件字节数 |
| `sha256` | `TEXT / NN` | 文件内容 SHA-256 |
| `etag` | `TEXT / NN` | OSS 返回的对象标识/校验元数据 |
| `page_count` | `INTEGER / NN / D=1` | 扫描材料页数 |
| `display_order` | `INTEGER / NN / D=0` | 文件展示顺序 |
| `created_at` | `TEXT / NN` | 创建时间 |

外键：`(submission_id) → node_submissions(id); DELETE SET NULL`；`(student_account_id) → student_accounts(id); DELETE CASCADE`；`(node_instance_id) → node_instances(id); DELETE CASCADE`

唯一：`(storage_key)`。

检查：`size_bytes >= 0`；`page_count > 0`；`display_order >= 0`。

普通索引：`(submission_id)`；`(node_instance_id, student_account_id)`。

#### `teacher_drive_files`

教师个人文件区；上传到个人区不自动成为流程素材。 当前 0 行，7 个字段。

| 字段 | 类型与约束 | 含义 |
| --- | --- | --- |
| `id` | `TEXT / PK` | 记录主键 |
| `owner_teacher_id` | `INTEGER / NN` | 所属教师 |
| `original_name` | `TEXT / NN` | 存储文件的原始/展示名称 |
| `content_type` | `TEXT / NN` | 文件 MIME 类型 |
| `size_bytes` | `INTEGER / NN` | 文件字节数 |
| `storage_key` | `TEXT / NN` | OSS 对象 Key，不是文件内容 |
| `created_at` | `TEXT / NN` | 创建时间 |

外键：`(owner_teacher_id) → teacher_accounts(id); DELETE NO ACTION`

唯一：`(storage_key)`。

检查：`size_bytes >= 0`。

普通索引：`(owner_teacher_id, created_at)`。

### 3.5 审核与模型（9 张）

#### `audit_jobs`

单脚本或审核步骤的可重试执行任务，保存运行版本、参数和结果。 当前 0 行，25 个字段。

| 字段 | 类型与约束 | 含义 |
| --- | --- | --- |
| `id` | `TEXT / PK` | 记录主键 |
| `submission_id` | `TEXT / NN` | 正式提交 ID |
| `node_instance_id` | `TEXT / NN` | 节点运行实例 ID |
| `flow_id` | `TEXT / NN` | 流程 ID |
| `node_key` | `TEXT / NN` | 配置中的节点标识 |
| `step_index` | `INTEGER / ?` | 审核步骤序号 |
| `snapshot_json` | `TEXT / NN / D='{}'` | 审核步骤执行依据快照 |
| `max_retries` | `INTEGER / NN / D=3` | 任务允许的自动重试次数 |
| `script_id` | `TEXT / NN` | 审核脚本标识 |
| `script_generation` | `INTEGER / NN` | 执行脚本代次 |
| `script_content_hash` | `TEXT / NN` | 执行脚本内容校验值 |
| `policy_generation` | `INTEGER / NN` | 审核策略代次 |
| `policy_hash` | `TEXT / NN` | 审核策略内容哈希 |
| `effective_params_json` | `TEXT / NN` | 本任务实际采用的脚本参数 |
| `effective_settings_json` | `TEXT / NN` | 本任务实际采用的执行设置 |
| `status` | `TEXT / NN` | 业务生命周期/执行状态 |
| `attempt_count` | `INTEGER / NN / D=0` | 任务已执行次数 |
| `next_attempt_at` | `TEXT / NN` | 下次允许执行/发送时间 |
| `result_json` | `TEXT / ?` | 任务或反思处理结果 |
| `error_message` | `TEXT / ?` | 任务/运行错误信息 |
| `cancellation_reason` | `TEXT / ?` | 任务取消原因 |
| `claimed_at` | `TEXT / ?` | 任务领取时间 |
| `finished_at` | `TEXT / ?` | 任务结束时间 |
| `created_at` | `TEXT / NN` | 创建时间 |
| `updated_at` | `TEXT / NN` | 最近修改时间 |

外键：`(flow_id) → flows(id); DELETE CASCADE`；`(node_instance_id) → node_instances(id); DELETE CASCADE`；`(submission_id) → node_submissions(id); DELETE CASCADE`

唯一：`(submission_id, step_index) WHERE step_index IS NOT NULL`；`(submission_id) WHERE step_index IS NULL`。

检查：`step_index >= 0`；`max_retries >= 0`；`script_generation > 0`；`policy_generation > 0`；`status IN ('pending', 'running', 'succeeded', 'failed', 'cancelled')`。

普通索引：`(flow_id, node_key, status)`；`(script_id, status)`；`(node_instance_id)`；`(status, next_attempt_at, created_at)`。

#### `audit_runs`

一次正式提交的多步骤审核运行进度，与单个自动任务区分。 当前 0 行，4 个字段。

| 字段 | 类型与约束 | 含义 |
| --- | --- | --- |
| `submission_id` | `TEXT / PK` | 正式提交 ID |
| `steps_json` | `TEXT / NN` | 审核步骤列表快照 |
| `step_index` | `INTEGER / NN / D=0` | 审核步骤序号 |
| `status` | `TEXT / NN` | 业务生命周期/执行状态 |

外键：`(submission_id) → node_submissions(id); DELETE CASCADE`

检查：`status IN ('active', 'completed', 'rejected', 'cancelled')`。

#### `audit_manual_reviews`

教师正式审核的依据快照、证据哈希、评语和操作人。 当前 0 行，9 个字段。

| 字段 | 类型与约束 | 含义 |
| --- | --- | --- |
| `id` | `TEXT / PK` | 记录主键 |
| `flow_instance_id` | `TEXT / NN` | 学生流程实例 ID |
| `node_instance_id` | `TEXT / NN` | 节点运行实例 ID |
| `node_key` | `TEXT / NN` | 配置中的节点标识 |
| `evidence_hash` | `TEXT / NN` | 被审核材料的内容指纹 |
| `evidence_snapshot` | `TEXT / NN` | 审核时点的材料证据快照 |
| `teacher_id` | `INTEGER / NN` | 操作教师 ID |
| `remark` | `TEXT / NN / D=''` | 教师评语 |
| `created_at` | `TEXT / NN` | 创建时间 |

外键：`(flow_instance_id) → flow_instances(id); DELETE CASCADE`

普通索引：`(node_instance_id, created_at)`。

#### `audit_manual_feedback`

已发布的教师反馈及附件选择，可保留多次修订。 当前 0 行，9 个字段。

| 字段 | 类型与约束 | 含义 |
| --- | --- | --- |
| `id` | `TEXT / PK` | 记录主键 |
| `flow_instance_id` | `TEXT / NN` | 学生流程实例 ID |
| `node_instance_id` | `TEXT / NN` | 节点运行实例 ID |
| `node_key` | `TEXT / NN` | 配置中的节点标识 |
| `evidence_hash` | `TEXT / NN` | 被审核材料的内容指纹 |
| `revision` | `INTEGER / NN` | 编辑/反馈/模型卡修订号 |
| `files_json` | `TEXT / NN` | 反馈附件 ID 列表及顺序 |
| `remark` | `TEXT / NN` | 教师评语 |
| `created_at` | `TEXT / NN` | 创建时间 |

外键：`(flow_instance_id) → flow_instances(id); DELETE CASCADE`

唯一：`(node_instance_id, revision)`。

普通索引：`(flow_instance_id, node_key)`。

#### `audit_manual_feedback_context`

反馈的可选一对一扩展，定位具体提交与审核步骤；目标合并到反馈主表。 当前 0 行，3 个字段。

| 字段 | 类型与约束 | 含义 |
| --- | --- | --- |
| `feedback_id` | `TEXT / PK` | 正式反馈 ID |
| `submission_id` | `TEXT / NN` | 正式提交 ID |
| `step_index` | `INTEGER / NN` | 审核步骤序号 |

外键：`(submission_id) → node_submissions(id); DELETE CASCADE`；`(feedback_id) → audit_manual_feedback(id); DELETE CASCADE`

#### `audit_manual_feedback_drafts`

教师尚未发布的附件选择和并发版本；不等于已发布反馈。 当前 0 行，4 个字段。

| 字段 | 类型与约束 | 含义 |
| --- | --- | --- |
| `node_instance_id` | `TEXT / PK` | 节点运行实例 ID |
| `evidence_hash` | `TEXT / NN` | 被审核材料的内容指纹 |
| `revision` | `INTEGER / NN` | 编辑/反馈/模型卡修订号 |
| `files_json` | `TEXT / NN / D='[]'` | 草稿选择的附件 ID 列表及顺序 |

外键：`(node_instance_id) → node_instances(id); DELETE CASCADE`

#### `audit_manual_feedback_files`

教师上传的批改文件；保留 OSS Key、来源和名称快照。 当前 0 行，10 个字段。

| 字段 | 类型与约束 | 含义 |
| --- | --- | --- |
| `id` | `TEXT / PK` | 记录主键 |
| `flow_instance_id` | `TEXT / NN` | 学生流程实例 ID |
| `node_instance_id` | `TEXT / NN` | 节点运行实例 ID |
| `evidence_hash` | `TEXT / NN` | 被审核材料的内容指纹 |
| `source_file_id` | `TEXT / NN` | 被批改的学生原件 ID |
| `source_name` | `TEXT / NN` | 被批改原件的历史名称 |
| `original_name` | `TEXT / NN` | 存储文件的原始/展示名称 |
| `storage_key` | `TEXT / NN` | OSS 对象 Key，不是文件内容 |
| `size_bytes` | `INTEGER / NN` | 文件字节数 |
| `created_at` | `TEXT / NN` | 创建时间 |

外键：`(flow_instance_id) → flow_instances(id); DELETE CASCADE`

#### `audit_script_runtime_states`

脚本热更新代次、内容/配置校验及并发运行状态；脚本正文在仓库。 当前 7 行，10 个字段。

| 字段 | 类型与约束 | 含义 |
| --- | --- | --- |
| `script_id` | `TEXT / PK` | 审核脚本标识 |
| `generation` | `INTEGER / NN` | 脚本运行代次 |
| `content_hash` | `TEXT / NN` | 脚本完整内容校验值 |
| `source_hash` | `TEXT / NN` | 脚本源码校验值 |
| `config_hash` | `TEXT / NN` | 配置内容哈希 |
| `max_concurrency` | `INTEGER / NN` | 脚本最大并发 |
| `status` | `TEXT / NN` | 业务生命周期/执行状态 |
| `error_message` | `TEXT / ?` | 任务/运行错误信息 |
| `updated_by` | `INTEGER / ?` | 修改主体 |
| `updated_at` | `TEXT / NN` | 最近修改时间 |

外键：`(updated_by) → teacher_accounts(id); DELETE NO ACTION`

检查：`generation > 0`；`max_concurrency BETWEEN 1 AND 32`；`status IN ('ready', 'updating', 'error')`。

#### `audit_model_cards`

教师模型连接及加密凭证；节点复用模型卡，不复制密钥。 当前 6 行，11 个字段。

| 字段 | 类型与约束 | 含义 |
| --- | --- | --- |
| `id` | `TEXT / PK` | 记录主键 |
| `vendor` | `TEXT / NN` | 模型服务商 |
| `name` | `TEXT / NN` | 名称 |
| `api_url` | `TEXT / NN` | 模型服务地址 |
| `encrypted_api_key` | `TEXT / NN` | 加密模型调用凭证 |
| `model` | `TEXT / NN` | 模型服务中的模型标识 |
| `revision` | `INTEGER / NN / D=0` | 编辑/反馈/模型卡修订号 |
| `updated_at` | `TEXT / NN / D=''` | 最近修改时间 |
| `thinking_json` | `TEXT / NN / D='{"mode":"default","effort":"default","budget":null}'` | 模型思考模式配置 |
| `encrypted_billing_credentials` | `TEXT / NN / D=''` | 加密计费查询凭证 |
| `owner_teacher_id` | `INTEGER / ?` | 所属教师 |

外键：`(owner_teacher_id) → teacher_accounts(id); DELETE NO ACTION`

唯一：`(owner_teacher_id, id)`。

### 3.6 Bot 与通知（7 张）

#### `bot_bind_codes`

将一次性绑定码关联到已有学生/教师账号，只存绑定码哈希。 当前 0 行，8 个字段。

| 字段 | 类型与约束 | 含义 |
| --- | --- | --- |
| `id` | `TEXT / PK` | 记录主键 |
| `code_hash` | `TEXT / NN` | 一次性绑定码哈希 |
| `account_role` | `TEXT / NN` | 学生或教师主体类型 |
| `account_id` | `INTEGER / NN` | 学生账号 ID；Bot 表中需结合 account_role 解释 |
| `created_by_teacher_id` | `INTEGER / NN` | 签发绑定码的教师 |
| `expires_at` | `TEXT / NN` | 有效期截止时间 |
| `used_at` | `TEXT / ?` | 凭证使用时间 |
| `created_at` | `TEXT / NN` | 创建时间 |

外键：`(created_by_teacher_id) → teacher_accounts(id); DELETE CASCADE`

唯一：`(code_hash)`。

检查：`account_role IN ('student', 'teacher')`。

普通索引：`(code_hash, expires_at, used_at)`。

#### `wecom_identity_bindings`

外部平台身份到墨印账号的绑定；历史表名沿用 wecom，实际支持 platform 分区。 当前 0 行，9 个字段。

| 字段 | 类型与约束 | 含义 |
| --- | --- | --- |
| `id` | `TEXT / PK` | 记录主键 |
| `corp_id` | `TEXT / NN` | 外部租户/机器人渠道标识 |
| `platform` | `TEXT / NN / D='wecom'` | 外部平台标识 |
| `wecom_user_id` | `TEXT / NN` | 外部用户 ID，名称沿用历史结构 |
| `account_role` | `TEXT / NN` | 学生或教师主体类型 |
| `account_id` | `INTEGER / NN` | 学生账号 ID；Bot 表中需结合 account_role 解释 |
| `status` | `TEXT / NN / D='active'` | 业务生命周期/执行状态 |
| `bound_at` | `TEXT / NN` | 当前绑定生效时间/代次依据 |
| `last_seen_at` | `TEXT / NN` | 平台绑定最近访问时间 |

外键：无显式外键。

唯一：`(corp_id, platform, wecom_user_id)`。

检查：`account_role IN ('student', 'teacher')`；`status IN ('active', 'revoked')`。

普通索引：`(account_role, account_id, status)`。

#### `bot_sso_tokens`

Bot 到网页的一次性登录凭证；当前既存绑定外键又存签发账号。 当前 0 行，9 个字段。

| 字段 | 类型与约束 | 含义 |
| --- | --- | --- |
| `id` | `TEXT / PK` | 记录主键 |
| `token_hash` | `TEXT / NN` | 凭证哈希 |
| `account_role` | `TEXT / NN` | 学生或教师主体类型 |
| `account_id` | `INTEGER / NN` | 学生账号 ID；Bot 表中需结合 account_role 解释 |
| `binding_id` | `TEXT / ?` | 外部身份绑定 ID |
| `redirect_path` | `TEXT / NN` | 受限的网页跳转路径 |
| `expires_at` | `TEXT / NN` | 有效期截止时间 |
| `used_at` | `TEXT / ?` | 凭证使用时间 |
| `created_at` | `TEXT / NN` | 创建时间 |

外键：`(binding_id) → wecom_identity_bindings(id); DELETE CASCADE`

唯一：`(token_hash)`。

检查：`account_role IN ('student', 'teacher')`。

普通索引：`(token_hash, expires_at, used_at)`。

#### `bot_outbox`

账号级业务通知、租约、重试和回执；发送时关联有效平台绑定。 当前 2 行，16 个字段。

| 字段 | 类型与约束 | 含义 |
| --- | --- | --- |
| `id` | `TEXT / PK` | 记录主键 |
| `event_type` | `TEXT / NN` | 业务事件类型 |
| `business_key` | `TEXT / NN` | 通知业务幂等键 |
| `account_role` | `TEXT / NN` | 学生或教师主体类型 |
| `account_id` | `INTEGER / NN` | 学生账号 ID；Bot 表中需结合 account_role 解释 |
| `payload_json` | `TEXT / NN` | 业务通知内容 JSON |
| `status` | `TEXT / NN / D='pending'` | 业务生命周期/执行状态 |
| `attempts` | `INTEGER / NN / D=0` | 已尝试次数 |
| `max_attempts` | `INTEGER / NN / D=8` | 通知最大尝试次数 |
| `next_attempt_at` | `TEXT / NN` | 下次允许执行/发送时间 |
| `lease_owner` | `TEXT / ?` | 通知领取者 |
| `lease_until` | `TEXT / ?` | 通知租约截止时间 |
| `sent_at` | `TEXT / ?` | 通知发送成功时间 |
| `last_error` | `TEXT / ?` | 最近一次发送错误 |
| `created_at` | `TEXT / NN` | 创建时间 |
| `updated_at` | `TEXT / NN` | 最近修改时间 |

外键：无显式外键。

唯一：`(event_type, business_key, account_role, account_id)`。

检查：`account_role IN ('student', 'teacher')`；`status IN ('pending', 'leased', 'sent', 'dead_letter', 'cancelled')`；`attempts >= 0`；`max_attempts BETWEEN 1 AND 100`。

普通索引：`(account_role, account_id, status, created_at)`；`(status, next_attempt_at, lease_until, created_at)`。

#### `bot_request_nonces`

签名请求防重放；短期 nonce 哈希和整数秒过期时间。 当前 0 行，2 个字段。

| 字段 | 类型与约束 | 含义 |
| --- | --- | --- |
| `nonce_hash` | `TEXT / PK` | 请求 nonce 哈希 |
| `expires_at` | `INTEGER / NN` | 有效期截止时间（Unix 秒） |

外键：无显式外键。

普通索引：`(expires_at)`。

#### `bot_action_idempotency`

绑定、解绑等操作的请求去重及结果回放。 当前 0 行，5 个字段。

| 字段 | 类型与约束 | 含义 |
| --- | --- | --- |
| `scope` | `TEXT / PK(1) / NN` | 幂等操作作用域 |
| `request_id` | `TEXT / PK(2) / NN` | 客户端请求 ID |
| `request_hash` | `TEXT / NN` | 幂等请求内容指纹 |
| `response_json` | `TEXT / NN` | 幂等操作返回结果 |
| `created_at` | `TEXT / NN` | 创建时间 |

外键：无显式外键。

普通索引：`(created_at)`。

#### `notification_preferences`

学生按通知渠道保存的启用状态、事件范围、静默时段与日限额。 当前 0 行，11 个字段。

| 字段 | 类型与约束 | 含义 |
| --- | --- | --- |
| `account_id` | `INTEGER / PK(1) / NN` | 学生账号 ID；Bot 表中需结合 account_role 解释 |
| `channel` | `TEXT / PK(2) / NN` | 通知渠道 |
| `enabled` | `INTEGER / NN / D=0` | 该通知渠道是否启用 |
| `event_types_json` | `TEXT / NN / D='[]'` | 订阅事件类型列表 |
| `quiet_start` | `TEXT / ?` | 静默开始时刻 |
| `quiet_end` | `TEXT / ?` | 静默结束时刻 |
| `timezone` | `TEXT / NN / D='Asia/Shanghai'` | 通知时区 |
| `max_per_day` | `INTEGER / NN / D=3` | 每日最多通知数 |
| `escalation_policy_json` | `TEXT / NN / D='{}'` | 升级提醒策略占位 JSON，当前未参与发送决策 |
| `opt_out_at` | `TEXT / ?` | 明确停止通知的时间 |
| `updated_at` | `TEXT / NN` | 最近修改时间 |

外键：`(account_id) → student_accounts(id); DELETE CASCADE`

检查：`enabled IN (0, 1)`；`max_per_day >= 0 AND max_per_day <= 100`。

### 3.7 记忆、情绪与人格（6 张）

#### `student_memory`

个人长期记忆事实、来源、有效期、删除状态和乐观并发版本。 当前 0 行，15 个字段。

| 字段 | 类型与约束 | 含义 |
| --- | --- | --- |
| `id` | `TEXT / PK` | 记录主键 |
| `account_id` | `INTEGER / NN` | 学生账号 ID；Bot 表中需结合 account_role 解释 |
| `memory_type` | `TEXT / NN` | 记忆类别 |
| `content_json` | `TEXT / NN` | 结构化记忆内容 |
| `source_type` | `TEXT / NN` | 记忆采集方式 |
| `source_ref` | `TEXT / ?` | 事件/记忆/对话来源标识 |
| `confidence` | `REAL / NN / D=1` | 记忆可信度 |
| `status` | `TEXT / NN / D='proposed'` | 业务生命周期/执行状态 |
| `valid_from` | `TEXT / NN` | 记忆生效时间 |
| `valid_until` | `TEXT / ?` | 记忆失效时间 |
| `consent_scope` | `TEXT / NN / D='assistant_context'` | 记忆使用范围 |
| `created_at` | `TEXT / NN` | 创建时间 |
| `updated_at` | `TEXT / NN` | 最近修改时间 |
| `deleted_at` | `TEXT / ?` | 软删除时间 |
| `version` | `INTEGER / NN / D=1` | 当前记录并发版本 |

外键：`(account_id) → student_accounts(id); DELETE CASCADE`

唯一：`(account_id, memory_type, content_json) WHERE status <> 'deleted'`。

检查：`memory_type IN ('preference','fact','learning_event','goal','support_signal')`；`source_type IN ('explicit_command','confirmed_chat','business_event','manual','legacy_json','chat_extraction')`；`confidence >= 0 AND confidence <= 1`；`status IN ('proposed','active','superseded','deleted')`。

普通索引：`(account_id, valid_until)`；`(account_id, status, updated_at)`。

#### `student_affect_state`

每学生当前短期情绪/表达模式，有过期、冷却、人工覆盖和独立版本。 当前 1 行，10 个字段。

| 字段 | 类型与约束 | 含义 |
| --- | --- | --- |
| `account_id` | `INTEGER / PK` | 学生账号 ID；Bot 表中需结合 account_role 解释 |
| `mode` | `TEXT / NN / D='steady'` | 当前表达/情绪模式 |
| `intensity` | `REAL / NN / D=0` | 当前情绪强度 |
| `reason_event_id` | `TEXT / ?` | 当前情绪来源事件指针；当前无外键 |
| `last_transition_at` | `TEXT / NN` | 最近情绪变化时间 |
| `expires_at` | `TEXT / ?` | 有效期截止时间 |
| `cooldown_until` | `TEXT / ?` | 状态冷却截止时间 |
| `manual_override` | `INTEGER / NN / D=0` | 是否由人工覆盖情绪状态 |
| `version` | `INTEGER / NN / D=1` | 当前记录并发版本 |
| `updated_at` | `TEXT / NN` | 最近修改时间 |

外键：`(account_id) → student_accounts(id); DELETE CASCADE`

检查：`mode IN ('steady','focused','supportive','concerned','firm','gentle','encouraging')`；`intensity >= 0 AND intensity <= 1`；`manual_override IN (0,1)`。

#### `student_interaction_profiles`

每学生长期互动风格、自动反思开关和独立并发版本。 当前 0 行，9 个字段。

| 字段 | 类型与约束 | 含义 |
| --- | --- | --- |
| `account_id` | `INTEGER / PK` | 学生账号 ID；Bot 表中需结合 account_role 解释 |
| `warmth` | `REAL / NN / D=.5` | 表达温暖程度 |
| `directness` | `REAL / NN / D=.5` | 表达直接程度 |
| `initiative` | `REAL / NN / D=.5` | 互动主动程度 |
| `detail` | `REAL / NN / D=.5` | 回复详略风格值 |
| `enabled` | `INTEGER / NN / D=1` | 是否启用自动陪伴反思 |
| `version` | `INTEGER / NN / D=1` | 当前记录并发版本 |
| `last_style_seq` | `INTEGER / NN / D=0` | 上次风格更新处理到的对话序号 |
| `updated_at` | `TEXT / NN` | 最近修改时间 |

外键：`(account_id) → student_accounts(id); DELETE CASCADE`

检查：`warmth >= 0 AND warmth <= 1`；`directness >= 0 AND directness <= 1`；`initiative >= 0 AND initiative <= 1`；`detail >= 0 AND detail <= 1`；`enabled IN (0,1)`。

#### `student_companion_turns`

自动记忆/反思使用的短期对话证据队列，按学生和平台绑定隔离。 当前 0 行，10 个字段。

| 字段 | 类型与约束 | 含义 |
| --- | --- | --- |
| `seq` | `INTEGER / PK` | 全局递增对话序号 |
| `id` | `TEXT / NN` | 记录主键 |
| `account_id` | `INTEGER / NN` | 学生账号 ID；Bot 表中需结合 account_role 解释 |
| `binding_id` | `TEXT / NN` | 外部身份绑定 ID |
| `source_ref` | `TEXT / NN` | 事件/记忆/对话来源标识 |
| `user_text` | `TEXT / NN` | 学生对话文本 |
| `assistant_text` | `TEXT / NN / D=''` | 助手回复文本 |
| `processed` | `INTEGER / NN / D=0` | 对话是否已处理 |
| `discarded_reason` | `TEXT / ?` | 对话不再处理的原因 |
| `created_at` | `TEXT / NN` | 创建时间 |

外键：`(binding_id) → wecom_identity_bindings(id); DELETE CASCADE`；`(account_id) → student_accounts(id); DELETE CASCADE`

唯一：`(binding_id, source_ref)`；`(id)`。

检查：`processed IN (0,1)`。

普通索引：`(account_id, binding_id, seq)`。

#### `student_reflections`

一次反思的来源、建议、画像变化前后与幂等返回结果。 当前 0 行，10 个字段。

| 字段 | 类型与约束 | 含义 |
| --- | --- | --- |
| `id` | `TEXT / PK` | 记录主键 |
| `account_id` | `INTEGER / NN` | 学生账号 ID；Bot 表中需结合 account_role 解释 |
| `binding_id` | `TEXT / NN` | 外部身份绑定 ID |
| `source_key` | `TEXT / NN` | 反思来源集合幂等键 |
| `source_turn_ids_json` | `TEXT / NN` | 参与反思的对话 ID 列表 |
| `evidence_json` | `TEXT / NN` | 结构化证据或反思操作依据 |
| `profile_before_json` | `TEXT / NN` | 反思前的画像快照 |
| `profile_after_json` | `TEXT / NN` | 反思后的画像快照 |
| `result_json` | `TEXT / NN` | 任务或反思处理结果 |
| `created_at` | `TEXT / NN` | 创建时间 |

外键：`(binding_id) → wecom_identity_bindings(id); DELETE CASCADE`；`(account_id) → student_accounts(id); DELETE CASCADE`

唯一：`(account_id, binding_id, source_key)`。

普通索引：`(account_id, created_at)`。

#### `personality_events`

情绪变化业务历史，记录触发来源与前后状态，不是当前画像的副本。 当前 2 行，11 个字段。

| 字段 | 类型与约束 | 含义 |
| --- | --- | --- |
| `id` | `TEXT / PK` | 记录主键 |
| `account_id` | `INTEGER / NN` | 学生账号 ID；Bot 表中需结合 account_role 解释 |
| `event_type` | `TEXT / NN` | 业务事件类型 |
| `source_ref` | `TEXT / ?` | 事件/记忆/对话来源标识 |
| `from_mode` | `TEXT / NN` | 变化前表达模式 |
| `to_mode` | `TEXT / NN` | 变化后表达模式 |
| `intensity_before` | `REAL / NN` | 变化前情绪强度 |
| `intensity_after` | `REAL / NN` | 变化后情绪强度 |
| `reason_json` | `TEXT / NN / D='{}'` | 状态变化原因和证据 |
| `actor_type` | `TEXT / NN` | 事件来源类型 |
| `created_at` | `TEXT / NN` | 创建时间 |

外键：`(account_id) → student_accounts(id); DELETE CASCADE`

唯一：`(account_id, event_type, source_ref)`。

检查：`event_type IN ( 'published', 'due_soon', 'overdue', 'submitted', 'review_rejected', 'approved', 'student_feedback', 'manual_reset' )`；`intensity_before >= 0 AND intensity_before <= 1`；`intensity_after >= 0 AND intensity_after <= 1`；`actor_type IN ('moyin_rule', 'student', 'teacher', 'operator')`。

普通索引：`(account_id, created_at)`。

### 3.8 通用支撑（5 张）

#### `audit_logs`

跨业务通用审计，也承接文档暂存、审核、发布事件。 当前 33 行，9 个字段。

| 字段 | 类型与约束 | 含义 |
| --- | --- | --- |
| `id` | `INTEGER / PK` | 记录主键 |
| `actor_id` | `TEXT / ?` | 操作主体标识，通用审计不限定单一账号表 |
| `action` | `TEXT / NN` | 操作名称 |
| `entity_type` | `TEXT / NN` | 被操作对象类型 |
| `entity_id` | `TEXT / NN` | 被操作对象标识 |
| `before_data` | `TEXT / ?` | 变更前数据 |
| `after_data` | `TEXT / ?` | 变更后数据或事件内容 |
| `reason` | `TEXT / ?` | 操作/延期原因 |
| `created_at` | `TEXT / NN` | 创建时间 |

外键：无显式外键。

#### `material_export_jobs`

教师材料打包导出任务，保存结果文件名与过期时间。 当前 0 行，11 个字段。

| 字段 | 类型与约束 | 含义 |
| --- | --- | --- |
| `id` | `TEXT / PK` | 记录主键 |
| `teacher_id` | `INTEGER / NN` | 操作教师 ID |
| `version_id` | `TEXT / NN` | 导出关联版本 ID |
| `flow_name` | `TEXT / NN` | 发起导出时的流程名快照 |
| `status` | `TEXT / NN` | 业务生命周期/执行状态 |
| `filename` | `TEXT / ?` | 导出结果文件名 |
| `error` | `TEXT / ?` | 任务失败摘要 |
| `created_at` | `TEXT / NN` | 创建时间 |
| `finished_at` | `TEXT / ?` | 任务结束时间 |
| `expires_at` | `TEXT / ?` | 有效期截止时间 |
| `seen_at` | `TEXT / ?` | 用户查看导出任务时间 |

外键：`(version_id) → flow_versions(id); DELETE CASCADE`；`(teacher_id) → teacher_accounts(id); DELETE CASCADE`

唯一：`(teacher_id, version_id) WHERE status IN ('pending', 'running')`。

检查：`status IN ('pending', 'running', 'completed', 'failed', 'expired')`。

#### `user_deletion_jobs`

DB 记录删除后仍需执行的 OSS 清理清单；任务本身不能随账号一起删除。 当前 4 行，5 个字段。

| 字段 | 类型与约束 | 含义 |
| --- | --- | --- |
| `id` | `TEXT / PK` | 记录主键 |
| `status` | `TEXT / NN` | 业务生命周期/执行状态 |
| `keys_json` | `TEXT / NN` | 剩余待清理 OSS Key 列表 |
| `error` | `TEXT / ?` | 任务失败摘要 |
| `created_at` | `TEXT / NN` | 创建时间 |

外键：无显式外键。

检查：`status IN ('pending', 'running', 'failed', 'completed')`。

#### `teacher_review_remarks`

教师常用评语和默认槽位，复用文字而非重复新增评语表。 当前 0 行，4 个字段。

| 字段 | 类型与约束 | 含义 |
| --- | --- | --- |
| `id` | `INTEGER / PK` | 记录主键 |
| `teacher_id` | `INTEGER / NN` | 操作教师 ID |
| `default_index` | `INTEGER / ?` | 默认评语槽位 |
| `content` | `TEXT / NN` | 评语正文 |

外键：`(teacher_id) → teacher_accounts(id); DELETE CASCADE`

唯一：`(teacher_id, default_index)`。

#### `schema_migrations`

已执行迁移编号与时间，属于结构管理元数据，不是业务表。 当前 32 行，2 个字段。

| 字段 | 类型与约束 | 含义 |
| --- | --- | --- |
| `id` | `TEXT / PK` | 迁移唯一编号 |
| `applied_at` | `TEXT / NN` | 迁移执行时间 |

外键：无显式外键。

## 4. 可合并、可复用与冗余判断

| 对象 | 判断 | 最精简的处理方式 |
| --- | --- | --- |
| 文档导入与 OA | 已复用，应继续保持 | 不恢复导入表；来源、审核门禁保留在 `flows`，事件使用 `audit_logs` |
| `flows.authoring_meta_json` | 仍有可推导内容 | `validation.formSchemas` 可由配置重新生成；错误/警告不再重复拼接保存；原文证据、业务分析、标注保留 |
| `flows.owner_id` | 类型与约束不足 | 改为明确的 `owner_teacher_id INTEGER` 外键，最终移除旧字段和 `teacher-local` 默认值 |
| Bot 的 `account_role + account_id` | 没有账号外键 | 当前只有学生/教师两种主体，改成两个互斥外键即可；无须新增 `account_subjects` |
| SSO 账号字段 | 可通过绑定推导，但涉及重绑隔离 | 用 `binding_id + binding_bound_at` 代替账号角色/ID；不能只留下 `binding_id` |
| `audit_manual_feedback_context` | 可选 1:1 扩展，适合合并 | 将可空 `submission_id`、`step_index` 并入反馈主表，删除扩展表 |
| `notification_preferences.escalation_policy_json` | 当前仅保存/回显，未参与发送决策 | 目标方案删除该字段及 API 中对应占位参数；现有发送规则继续使用启用、事件、静默时段和日限额 |
| `student_affect_state` 与 `student_interaction_profiles` | 同属学生，但不是同一状态 | 保留分表；情绪有 TTL，画像有独立并发版本，合并并不能消除这些字段 |
| 反馈 `files_json` 与反馈文件表 | 不是双份文件数据 | `files_json` 只保存文件 ID 和顺序；文件表保存 OSS 元数据，分别保留 |
| `flow_assets`、`teacher_drive_files`、`student_uploaded_files` | 文件描述相似，权限和生命周期不同 | 复用 OSS 服务和清理代码；不强行合成一张万能文件表 |
| `audit_runs` 与 `audit_jobs` | 审核进度与可重试执行任务不同 | 保留；步骤状态、任务重试和执行快照分别负责 |
| `audit_logs` 与 `personality_events` | 通用操作审计与情绪变化业务事实不同 | 保留；情绪去重、状态来源仍需专用事件记录 |
| 记忆、对话、反思 | 长期事实、短期证据、反思产物不同 | 保留分表，控制证据体积和保留期限 |
| 学生/教师会话表 | 形状相似，但已有真实账号外键 | 复用会话代码，暂不为减少一张表重新引入多态关联 |
| 导出任务与 OSS 清理任务 | 结果、重试条件不同 | 复用后台运行工具，不合并成包含大量可空字段的万能任务表 |

### 4.1 以下字段不能直接当作冗余删除

- `config_hash`、`authoring_approved_hash`、`authoring_request_hash` 分别服务版本比对、人工批准内容校验、保存幂等，不是一个哈希的三份副本。
- `authoring_status` 是文档生成流程的审核状态，`flows.status` 是 OA 生命周期状态；已发布流程的新草稿仍可能等待审核。
- `authoring_version` 用于审核并发，`flow_versions.version_no` 是发布序号，不能共用。
- `audit_jobs` 的脚本/策略代次、内容哈希、参数快照用于防止热更新期间错误领取或应用旧结果，不能替换为当前配置查询。
- `student_reflections.profile_before_json/profile_after_json` 是变化时点的历史；互动画像表只保存当前值，无法代替它们。
- `sha256` 是文件内容校验，OSS `etag` 是存储服务元数据，二者不保证等价。
- 反馈文件的 `source_name` 是历史来源名称；原始文件、节点可能在修订后不存在。`flow_instance_id` 还用于历史文件授权，不能只依赖当前节点反查。
- `node_instances` 状态/次数与提交表历史并非相同数据；返工和重新审核会改变当前状态，但不能改写提交历史。

## 5. 当前完整性与生命周期缺口

| 缺口 | 现状 | 目标处理 |
| --- | --- | --- |
| 账号删除未覆盖 Bot | `user_deletion` 未完整收集绑定码、平台绑定、SSO、Outbox | 同一事务完成撤销、关联清理、通知取消；新外键提供兜底 |
| SSO 与重绑 | 当前重绑可能复用绑定行 ID，签发/消费会校验账号一致 | 精简字段时加入绑定代次校验，禁止旧凭证跟随复用行指向新身份 |
| 发布版本指针 | `authoring_published_version_id` 无外键，也无同流程约束 | 保留精确指针，校验版本属于同一 `flow_id`，限制单独删除被引用版本 |
| 情绪来源指针 | `reason_event_id` 无外键 | 建立同学生事件校验；到期清理事件前先处理来源指针 |
| JSON 关系 | 原文 OSS Key、资源 ID、节点 Key 位于 JSON | 保存时校验格式/归属；清理时扫描草稿与全部保留版本引用 |
| 临时凭证与幂等数据 | 防重放 nonce 已按到期清理；其他表不能只因有过期字段就认为已自动清理 | 为 SSO、绑定码、幂等结果、Outbox 终态建立显式清理策略 |
| OSS 引用检查 | 当前工作区清理查 `flows.source_documents_json`；删除清理查部分文件表 | 统一检查全部文件归属表及原文 JSON，避免共享 Key 被误删 |
| 时间类型不统一 | 业务时间多为 ISO TEXT；短信、nonce 使用整数秒 | 先保持接口兼容；同一表固定一种时制，不混用本地时间和 UTC |

### 5.1 保留与清理规则

| 数据 | 当前或目标生命周期 |
| --- | --- |
| 暂存前 JSON | 当前由浏览器工作区管理；退出、恢复、过期均不依赖导入表 |
| 未暂存原文 OSS | 当前 48 小时租期，后台扫描增加 10 分钟宽限；清理前检查是否被流程引用 |
| 已暂存原文与证据 | 随流程保留；当前没有“发布后自动删原文”的策略 |
| 草稿、发布版本、提交与正式反馈 | 保留各自时点；修订/删除按业务事务处理，不能用当前值覆盖历史 |
| 对话原文队列 | 当前清理函数限制每学生最多 100 条、30 天；清理在相关业务调用时触发，不是独立定时删除保证 |
| 反思历史 | 当前每学生保留最近 500 条；原文被清理后也必须避免在多个 JSON 中复制完整对话 |
| 长期记忆 | 保留有效期、状态、来源和版本；删除标记承担防止自动重新学习的作用，不能直接当垃圾清空 |
| 情绪状态 | 每学生一行，有过期和冷却机制；不能把画像随情绪过期一并重置 |
| 通知、凭证、幂等结果 | 目标按业务有效期清理；Outbox 未完成状态不清理，幂等结果应覆盖允许重试的窗口 |
| OSS 清理任务 | 完成前持续保存剩余 Key；目标只在确认无任何存活引用后删对象 |

### 5.2 核对依据

表结构以本地数据库为准，以下源码用于确认用途和生命周期：

- [基础结构与迁移](/D:/Develop/Project/MoyinBot/moyin/backend/app/core/database.py:1)
- [OA 文档暂存与审核](/D:/Develop/Project/MoyinBot/moyin/backend/app/repositories/flow_imports.py:188)
- [临时 JSON 工作区与 OSS 清理](/D:/Develop/Project/MoyinBot/moyin/backend/app/services/flow_import_workspace.py:1)
- [Bot 账号校验](/D:/Develop/Project/MoyinBot/moyin/backend/app/services/bot_integration.py:126)
- [Bot 绑定与重绑](/D:/Develop/Project/MoyinBot/moyin/backend/app/services/bot_integration.py:268)
- [SSO 消费](/D:/Develop/Project/MoyinBot/moyin/backend/app/services/bot_integration.py:503)
- [账号删除范围](/D:/Develop/Project/MoyinBot/moyin/backend/app/repositories/user_deletion.py:1)
- [OSS 删除队列](/D:/Develop/Project/MoyinBot/moyin/backend/app/services/user_deletion_worker.py:12)
- [人工反馈与上下文](/D:/Develop/Project/MoyinBot/moyin/backend/app/repositories/manual_feedback.py:110)
- [陪伴数据迁移](/D:/Develop/Project/MoyinBot/moyin/backend/app/core/student_reflection_migration.py:1)
- [聊天与反思保留规则](/D:/Develop/Project/MoyinBot/moyin/backend/app/repositories/student_reflection.py:81)
- [当前实时进度计算](/D:/Develop/Project/MoyinBot/moyin/backend/app/repositories/student_progress.py:198)

本次只编写文档，没有执行结构变更、数据删除、测试或服务重启。历史文档 `database-table-consolidation-audit.md` 描述 2026-10-16 时点，不应再用其表数代表当前数据库，也不能把该历史本地快照直接视为 moyin 原仓库基线。

## 6. 最终推荐：保留业务边界的最小结构

**目标是 48 张业务表 + 1 张迁移记录表，共 49 张表；不新增统一主体表、文件总表或任务总表。** 相比当前只取消 1 张可选的 1:1 扩展表，主要收益来自明确外键、去掉可推导内容和补齐清理闭环。其余表沿用第 3 节结构，仅实施下列明确变更。

### 6.1 OA：只保留一个草稿来源

`flows` 保留现有 21 个字段的职责，`owner_id TEXT` 替换为 `owner_teacher_id INTEGER NOT NULL REFERENCES teacher_accounts(id)`；对存量教师 ID 做回填，无法归属的历史值先人工映射，禁止直接强转或默认归给管理员。

| 字段组 | 最终内容 |
| --- | --- |
| 流程本身 | `id, name, description, owner_teacher_id, status, kind, is_shared, group_id, draft_config, created_at, updated_at` |
| 文件来源 | `source_documents_json`，只保存原文 ID、名称、类型、大小、SHA-256、OSS Key |
| 分析依据 | `authoring_meta_json`，保留解析块、业务分析、来源标注、问题、模型/提示词来源；不放流程副本 |
| 审核与幂等 | `authoring_status, authoring_version, authoring_request_key, authoring_request_hash, authoring_approved_hash, authoring_reviewed_by, authoring_reviewed_at, authoring_published_version_id` |

`authoring_meta_json` 最终规则：

- `candidate` 仅保留 `schemaVersion/annotations/questions`，标题、描述和节点配置继续从 OA 主字段读取。
- `validation.formSchemas` 不持久化；按当前配置生成。校验状态或历史结论必须注明校验对象哈希，不能把旧结论显示为对当前草稿的保证。
- 原文分析问题与候选问题各存自身来源；展示时合并，`validation.warnings` 不重复保存整份问题列表，仅保留校验器独有警告。
- 保存成功后无需继续保存可推导的空 `errors` 或重复 `valid=true`。发布失败信息保留一份，不另建任务记录。
- 旧 `legacyImportId` 等迁移追溯值可归已有审计事件后移除；解析证据和原文引用不随此清理。

`flows.draft_config`、`flow_versions.config_snapshot`、提交快照继续分别保留。`audit_logs` 统一记录暂存、审核、发布和变更，不在元数据 JSON 内再复制完整事件列表。

### 6.2 Bot：两个真实外键，取消多态账号字段

绑定码、平台绑定、通知接收人统一使用以下关系，取代原来的 `account_role + account_id`：

```sql
student_account_id INTEGER REFERENCES student_accounts(id) ON DELETE CASCADE,
teacher_account_id INTEGER REFERENCES teacher_accounts(id) ON DELETE CASCADE,
CHECK (
  (student_account_id IS NOT NULL) <> (teacher_account_id IS NOT NULL)
)
```

最终只允许一个账号外键非空；角色从对应字段推导，不再重复保存角色字符串。

| 表 | 最终字段（完整） |
| --- | --- |
| `bot_bind_codes` | `id, code_hash, student_account_id, teacher_account_id, created_by_teacher_id, expires_at, used_at, created_at` |
| `wecom_identity_bindings` | `id, corp_id, platform, wecom_user_id, student_account_id, teacher_account_id, status, bound_at, last_seen_at` |
| `bot_outbox` | `id, event_type, business_key, student_account_id, teacher_account_id, payload_json, status, attempts, max_attempts, next_attempt_at, lease_owner, lease_until, sent_at, last_error, created_at, updated_at` |
| `bot_sso_tokens` | `id, token_hash, binding_id, binding_bound_at, redirect_path, expires_at, used_at, created_at` |

目标结构保留原有密码/Token 哈希、租约、重试、有效期等必要字段；`payload_json` 不再另存与接收人外键相同的身份副本。平台表名可后续统一，但改名本身不是精简收益。

SSO 的 `binding_id` 改为必填外键，`binding_bound_at` 保存签发时的绑定代次。消费时要求绑定有效、代次未改变、账号仍有效。重绑/撤销在同一事务使旧凭证失效，且每次有效绑定代次必须改变；不能直接省略代次字段。

Outbox 使用两条部分唯一索引，继续保证同一账号、同一业务事件只入队一次：

```sql
CREATE UNIQUE INDEX uq_bot_outbox_student_event
ON bot_outbox(event_type, business_key, student_account_id)
WHERE student_account_id IS NOT NULL;

CREATE UNIQUE INDEX uq_bot_outbox_teacher_event
ON bot_outbox(event_type, business_key, teacher_account_id)
WHERE teacher_account_id IS NOT NULL;
```

同一索引包含学生、教师两个可空字段时，SQLite 的 NULL 唯一性语义不能提供同等保证。账号硬删除时清理其绑定码、绑定、SSO、Outbox；解绑时保留原有业务选择与审计语义。短信找回中的账号在尚未识别时允许未知，不套用“恰一非空”，仍保持独立校验。

此方案适用于当前只有学生/教师两类主体的项目；若未来引入更多账号类型，再单独评估统一账号模型，当前不预建 `account_subjects`。

### 6.3 人工反馈：只合并可选的一对一扩展

取消 `audit_manual_feedback_context`，最终 `audit_manual_feedback` 为：

```text
id TEXT NOT NULL PK
flow_instance_id TEXT NOT NULL FK → flow_instances.id
node_instance_id TEXT NOT NULL
node_key TEXT NOT NULL
evidence_hash TEXT NOT NULL
revision INTEGER NOT NULL
files_json TEXT NOT NULL            # 附件 ID 列表，保留顺序
remark TEXT NOT NULL
created_at TEXT NOT NULL
submission_id TEXT NULL FK → node_submissions.id ON DELETE SET NULL
step_index INTEGER NULL
UNIQUE(node_instance_id, revision)
```

没有步骤上下文的反馈，`submission_id/step_index` 同时为空；有上下文时二者同时存在，`step_index >= 0`。删除提交时，以清理触发器或统一删除事务先清空 `step_index`，再配合 `SET NULL`，确保约束成立。**不能将旧扩展表的 `ON DELETE CASCADE` 原样搬到反馈主表，否则会误删本应保留的反馈历史。**

`audit_manual_feedback_drafts`、`audit_manual_feedback_files`、`audit_manual_reviews` 保留：分别处理编辑并发、上传文件和正式审核证据，不能因反馈主表合并而一起删除。反馈查询、审核时间线、修订归档、账号删除和数据库管理也同步改为主表字段。

### 6.4 陪伴与通知：保留状态边界，移除空能力字段

- 记忆、情绪、互动画像、对话证据、反思结果、情绪事件六张表继续保留；不把个人长期记忆并入 OA 或通用日志。
- `student_affect_state.reason_event_id` 必须引用同学生的有效事件；采用外键加同学生校验，或同一事务统一维护。
- `student_reflections` 保存必要操作依据与前后状态；`result_json` 是幂等回放结果，不能因内容少而删除。
- `notification_preferences` 删除未参与执行的 `escalation_policy_json`，其余十个字段保留：`account_id, channel, enabled, event_types_json, quiet_start, quiet_end, timezone, max_per_day, opt_out_at, updated_at`。
- 两类账号会话、两类密码恢复流程维持当前业务边界；业务函数复用，表结构不为追求相似外形而混合。

### 6.5 约束、索引和清理闭环

1. `flows.owner_teacher_id`、Bot 两类账号外键及引用字段补齐索引；字段改名期间只暂时兼容，最终不长期双写新旧字段。
2. `authoring_published_version_id` 校验版本归属当前流程。可使用触发器同时检查插入/修改与被引用版本删除；若采用复合外键，应处理 `flows/flow_versions` 的循环删除顺序。
3. `audit_logs` 增加 `(entity_type, entity_id, id)` 索引，服务流程审核历史和删除查询；不因当前 33 条记录就忽略后续增长。
4. 新建/重建表的业务 ID 显式 `NOT NULL`；用于查询的 JSON 增加 `json_valid` 与顶层类型校验，字段取值增加必要 `CHECK`。
5. 所有路径统一执行账号删除：先撤销外部身份和凭证，再删除业务关系；聊天证据与反思按学生外键级联，同时保证删除预览/教师关联时不扩大到其他学生。
6. 所有 OSS 删除统一检查 `flow_assets`、`teacher_drive_files`、`student_uploaded_files`、反馈文件、来源 JSON 等引用；DB 删除与清理任务入队处于同一事务。
7. 将过期凭证、幂等结果、终态通知和已完成清理任务纳入明确保留策略；不得删除仍用于重复请求回放或防止遗忘记忆再次采集的记录。

### 6.6 实施顺序与完成标准

| 顺序 | 改动 | 完成标准 |
| --- | --- | --- |
| 1 | 补齐账号删除和 OSS 引用检查 | 账号移除后 Bot 凭证、绑定与通知不残留可用关系，共享文件仍可访问 |
| 2 | 所有者与 Bot 外键迁移 | 全部存量账号可映射；非法/双重接收人不能入库；旧字段删除 |
| 3 | SSO 精简及重绑代次 | 重绑后旧链接无法消费；同一凭证只能消费一次；权限重新校验 |
| 4 | 反馈上下文合并 | 历史反馈、步骤时间线、修订归档一致；提交删除不会误删反馈 |
| 5 | JSON 派生内容去重、通知占位字段清理 | 原文证据可定位；修改后的草稿不会沿用旧审核结论；通知行为保持可解释 |
| 6 | 外键、约束、索引、保留策略复核 | 空库初始化与存量升级得到同一目标结构，外键完整；取消的表不会重建 |

目标结构为 **49 张总表（含迁移表）**。先减少确定的重复，再收紧关系；不新建身份镜像、重复流程表、重复文件索引或万能任务表。当前仍保留的网页进度推算与离线评估代码，如决定完全停用，也应按接口/工具独立下线，不以新增表替代。
