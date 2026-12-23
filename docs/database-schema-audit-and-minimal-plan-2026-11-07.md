# 墨印数据库：完整现状与最小精简方案

> 核对时间：2026-11-07 23:01:31（Asia/Shanghai）。现状来自本地 SQLite 只读事务；本文只生成文档，未实施表结构或业务代码调整。远程服务器数据库未在本次核对范围内。

**当前业务库为 50 张表、438 个字段；推荐终案为 49 张表、434 个字段。** 实质调整为一张一对一扩展表合并、两个重复学生字段删除、一个没有执行逻辑的预留策略字段删除；另规范旧命名和关联约束。既有版本、审核、幂等和记忆能力继续复用。完整字典见第 3 节，最终结构见第 6 节。

## 1. 当前数据库状态与核对范围

| 项目 | 实查结果 |
| --- | --- |
| 本文主库 | `backend/storage/app.db`，相对于墨印项目根目录 |
| 存储方式 | SQLite；实际 `journal_mode=wal`；应用连接启用 `foreign_keys=ON` |
| 表 / 字段 / 记录 | 50 / 438 / 151；不计 `sqlite_*` 内部表，行数包含预览、历史和任务记录 |
| 索引 | 113 个，含主键、唯一约束自动索引；其中显式创建索引 43 个 |
| 显式外键约束 | 56 条；复合外键按一条约束计 |
| 视图 / 触发器 | 0 / 0 |
| 检查 | `PRAGMA quick_check` 返回 `ok`；`PRAGMA foreign_key_check` 返回 0 条异常 |
| 旧文档 | [37 表说明](database-table-consolidation-audit.md) 是 2026-10-16 快照，不代表本次状态 |

默认配置是相对路径 `storage/app.db`。开发脚本先进入 `backend/` 再启动，所以默认业务库是 `backend/storage/app.db`。本地另有项目根目录的 `storage/app.db`，同样有 50 表，但只有 435 字段：`audit_model_cards` 少了 `thinking_json`、`encrypted_billing_credentials`、`owner_teacher_id`，且几乎无业务记录。不能因为两份文件同名、表数相同，就把它们当成同一业务库或据此覆盖。

**完整性检查的边界：** 检查只覆盖已声明外键。JSON 内资源引用、`role + account_id` 多态账号、历史文本操作人和跨表权限仍由应用校验；零外键异常不能证明这些关系全部有效。0 行也不能作为删表依据。

### 1.1 分组清单

| 分组 | 表数 | 保存内容 |
| --- | ---: | --- |
| 账号、登录与准入 | 9 | `student_accounts`、`teacher_accounts`、`student_sessions`、`teacher_sessions`、`teacher_invitations`、`registration_allowlist`、`sms_challenges`、`password_recoveries`、`teacher_review_remarks` |
| 流程定义、版本与资源 | 5 | `flows`、`flow_groups`、`flow_versions`、`flow_roster_entries`、`flow_assets` |
| 流程执行与学生材料 | 9 | `flow_instances`、`flow_preview_sessions`、`node_instances`、`node_drafts`、`node_submissions`、`student_uploaded_files`、`node_deadline_overrides`、`node_redo_dependencies`、`node_template_download_events` |
| 审核、模型与脚本 | 9 | `audit_runs`、`audit_jobs`、`audit_manual_reviews`、`audit_manual_feedback`、`audit_manual_feedback_context`、`audit_manual_feedback_drafts`、`audit_manual_feedback_files`、`audit_model_cards`、`audit_script_runtime_states` |
| 机器人身份与消息投递 | 6 | `wecom_identity_bindings`、`bot_bind_codes`、`bot_sso_tokens`、`bot_request_nonces`、`bot_action_idempotency`、`bot_outbox` |
| 学生记忆、互动风格与通知偏好 | 7 | `student_memory`、`student_affect_state`、`personality_events`、`student_interaction_profiles`、`student_companion_turns`、`student_reflections`、`notification_preferences` |
| 文件、异步任务与基础设施 | 5 | `teacher_drive_files`、`material_export_jobs`、`user_deletion_jobs`、`audit_logs`、`schema_migrations` |
| **合计** | **50** | 全部表只归入一个分组 |

### 1.2 当前已完成的合并与删除

| 对象 | 当前实现 |
| --- | --- |
| 普通流程与固定模板 | 共用 `flows`，通过 `kind`、`is_shared` 区分 |
| 模板、正文图片、公告附件 | 共用 `flow_assets`，通过 `asset_kind` 区分 |
| 节点定义与参数 | 位于原生 OA 配置；不另设节点配置副本表 |
| 文档生成 | 暂存前由浏览器 JSON 工作区管理；原文复用 OSS；暂存后落入 `flows`，事件复用 `audit_logs` |
| 导入专用持久化 | `flow_imports`、`flow_import_events` 已移除；同名 API/仓储文件仍可能保留兼容名称 |
| 生成候选的内容副本 | `authoring_meta_json.candidate` 已去除 `title`、`description`、`config`，从 OA 原生字段重建 |
| 流程资源版本关联 | 由配置和版本快照中的资源 ID 引用，不重建 `flow_version_assets` 等关联副本 |
| 答题卡标准答案与成绩 | 答案复用节点私有配置；成绩读取时计算，没有独立成绩或答题卡专用表 |
| 进度快照、风险刷新 | `student_progress_snapshots`、`student_risk_assessments`、`student_progress_refresh_state` 已移除；不应为展示汇总重新建副本表 |
| 心理工作流专用表 | 当前主库无 `psychology_*` 表；不要与现有陪伴记忆、互动画像混为一组 |

## 2. 主要关系与数据边界

```mermaid
flowchart LR
    T[teacher_accounts] --> F[flows]
    F --> V[flow_versions]
    V --> I[flow_instances]
    S[student_accounts] --> I
    I --> N[node_instances]
    N --> D[node_drafts]
    N --> U[node_submissions]
    N --> FILE[student_uploaded_files]
    U --> AR[audit_runs]
    U --> AJ[audit_jobs]
    I --> MF[人工审核与反馈历史]
    F --> A[flow_assets]
    A --> OSS[OSS 文件正文]
    FILE --> OSS
    B[外部平台绑定] -. 角色与账号ID .-> T
    B -. 角色与账号ID .-> S
    S --> M[记忆、表达状态、互动画像、反思]
    O[bot_outbox] -. 接收账号 .-> B
```

图为业务关系概览，箭头不全部代表数据库外键。精确外键及删除行为见下方逐表字典。

- `flows.draft_config` 保存当前可编辑设计；`flow_versions.config_snapshot` 保存发布或预览版本；`node_submissions.payload_snapshot` 保存学生当时提交。它们是不同阶段的事实。
- 正式审核任务保存脚本、参数、策略与证据快照，避免当前配置变化后无法解释历史结论。
- OSS 保存文件正文，数据库保存对象键、元数据和业务归属；签名下载链接临时生成，不作为持久化字段。
- 墨印账号、权限、记忆和偏好以业务库为准；AstrBot 或记忆插件的会话、向量索引有自己的生命周期，不计入本文 50 表。

## 3. 全量表结构字典

覆盖全部 **50 张表、438 个现有字段**，包括迁移追加字段。每表给出行数、字段、类型、默认值、外键、额外索引和 CHECK，避免只看初始 `CREATE TABLE` 漏掉增量结构。

记号：`PK` 为主键，`PK1/PK2` 为复合主键顺序；`NN` 为显式非空；`U` 为唯一；`I(...)` 为普通索引。外键删除行为中，`NO ACTION` / `RESTRICT` 会阻止仍被引用的记录直接删除。索引字段顺序保留，ASC/DESC 排序方向省略。

SQLite 有一项需特别注意：普通 rowid 表的 `TEXT PRIMARY KEY` 不自动等价于 `NOT NULL`。字典忠实显示原 DDL；最终重建表时应显式写 `TEXT NOT NULL PRIMARY KEY`。`INTEGER PRIMARY KEY` 则属于 rowid 主键。

时间字段当前存在两种存法：多数为带时区 ISO 时间的 `TEXT`；短信、找回密码、防重放有效期使用 Unix 秒 `INTEGER`。字段类型以实查为准，不混用比较。

### 分组 1：账号、登录与准入

### 3.1.1 `student_accounts` · 2 行 / 12 字段

一个正式学生或教师预览专用的模拟学生。

| 字段 | 类型 | 当前列约束 / 默认值 | 含义 |
| --- | --- | --- | --- |
| `id` | INTEGER | PK | 记录的稳定标识 |
| `student_no` | TEXT | NN；U | 学号 |
| `name` | TEXT | NN | 学生姓名 |
| `password_hash` | TEXT | NN | 密码校验哈希 |
| `must_change_password` | INTEGER | NN；默认 `0` | 是否必须先修改初始密码 |
| `status` | TEXT | NN；默认 `'active'` | 当前业务状态 |
| `account_kind` | TEXT | NN；默认 `'normal'` | 正式或预览账号类型 |
| `preview_owner_teacher_id` | INTEGER | 可空 | 预览学生所属教师 |
| `created_at` | TEXT | NN | 创建时间 |
| `updated_at` | TEXT | NN | 最近修改时间 |
| `phone` | TEXT | 可空；U | 安全手机号 |
| `phone_verified_at` | TEXT | 可空 | 手机号验证通过时间 |

**外键：** `preview_owner_teacher_id` → `teacher_accounts(id)` / 删除：`NO ACTION`。

**其他索引：** `U(preview_owner_teacher_id) WHERE preview_owner_teacher_id IS NOT NULL`；`U(phone)`；`U(student_no)`。

**CHECK：** `must_change_password IN (0, 1)`；`account_kind IN ('normal', 'preview')`。

### 3.1.2 `teacher_accounts` · 1 行 / 11 字段

一个教师或超级管理员账号。

| 字段 | 类型 | 当前列约束 / 默认值 | 含义 |
| --- | --- | --- | --- |
| `id` | INTEGER | PK | 记录的稳定标识 |
| `employee_no` | TEXT | NN；U | 教师工号 |
| `name` | TEXT | NN | 教师姓名 |
| `password_hash` | TEXT | NN | 密码校验哈希 |
| `status` | TEXT | NN；默认 `'active'` | 当前业务状态 |
| `role` | TEXT | NN；默认 `'teacher'` | 教师或超级管理员权限角色 |
| `created_at` | TEXT | NN | 创建时间 |
| `updated_at` | TEXT | NN | 最近修改时间 |
| `phone` | TEXT | 可空；U | 安全手机号 |
| `phone_verified_at` | TEXT | 可空 | 手机号验证通过时间 |
| `must_change_password` | INTEGER | NN；默认 `0` | 是否必须先修改初始密码 |

**外键：** 无显式数据库外键。

**其他索引：** `U(phone)`；`U(employee_no)`。

**CHECK：** `role IN ('teacher', 'super_admin')`；`must_change_password IN (0, 1)`。

### 3.1.3 `student_sessions` · 1 行 / 5 字段

一次学生登录会话；记录数不等于在线人数。

| 字段 | 类型 | 当前列约束 / 默认值 | 含义 |
| --- | --- | --- | --- |
| `id` | INTEGER | PK | 记录的稳定标识 |
| `student_account_id` | INTEGER | NN | 所属学生账号 |
| `token_hash` | TEXT | NN；U | 凭证哈希 |
| `expires_at` | TEXT | NN | 到期时间 |
| `created_at` | TEXT | NN | 创建时间 |

**外键：** `student_account_id` → `student_accounts(id)` / 删除：`CASCADE`。

**其他索引：** `U(token_hash)`。

### 3.1.4 `teacher_sessions` · 1 行 / 5 字段

一次教师登录会话。

| 字段 | 类型 | 当前列约束 / 默认值 | 含义 |
| --- | --- | --- | --- |
| `id` | INTEGER | PK | 记录的稳定标识 |
| `teacher_account_id` | INTEGER | NN | 所属教师账号 |
| `token_hash` | TEXT | NN；U | 凭证哈希 |
| `expires_at` | TEXT | NN | 到期时间 |
| `created_at` | TEXT | NN | 创建时间 |

**外键：** `teacher_account_id` → `teacher_accounts(id)` / 删除：`CASCADE`。

**其他索引：** `U(token_hash)`。

### 3.1.5 `teacher_invitations` · 0 行 / 11 字段

管理员向一个工号发出的一次注册邀请。

| 字段 | 类型 | 当前列约束 / 默认值 | 含义 |
| --- | --- | --- | --- |
| `id` | TEXT | PK | 记录的稳定标识 |
| `employee_no` | TEXT | NN | 教师工号 |
| `name` | TEXT | NN | 受邀教师姓名 |
| `token_hash` | TEXT | NN；U | 凭证哈希 |
| `status` | TEXT | NN；默认 `'active'` | 当前业务状态 |
| `expires_at` | TEXT | NN | 到期时间 |
| `created_by` | INTEGER | NN | 邀请发起人 ID；当前未声明教师外键 |
| `created_at` | TEXT | NN | 创建时间 |
| `used_by_teacher_id` | INTEGER | 可空 | 使用邀请完成注册的教师 |
| `used_at` | TEXT | 可空 | 消费时间 |
| `revoked_at` | TEXT | 可空 | 撤销时间 |

**外键：** `used_by_teacher_id` → `teacher_accounts(id)` / 删除：`SET NULL`。

**其他索引：** `U(employee_no) WHERE status = 'active'`；`U(token_hash)`。

**CHECK：** `length(employee_no) = 5 AND employee_no NOT GLOB '*[^0-9]*'`；`status IN ('active', 'used', 'expired', 'revoked')`。

### 3.1.6 `registration_allowlist` · 1 行 / 5 字段

一条允许注册的学生资料；允许不完整导入，和流程访问名单职责不同。

| 字段 | 类型 | 当前列约束 / 默认值 | 含义 |
| --- | --- | --- | --- |
| `id` | INTEGER | PK | 记录的稳定标识 |
| `class_name` | TEXT | NN；默认 `''` | 班级名称 |
| `student_no` | TEXT | NN；默认 `''` | 学号 |
| `name` | TEXT | NN；默认 `''` | 导入学生姓名，允许待补齐 |
| `created_at` | TEXT | NN | 创建时间 |

**外键：** 无显式数据库外键。

**其他索引：** `I(class_name)`；`U(student_no) WHERE student_no <> ''`。

### 3.1.7 `sms_challenges` · 0 行 / 12 字段

一次带用途、限流和消费状态的短信验证请求。

| 字段 | 类型 | 当前列约束 / 默认值 | 含义 |
| --- | --- | --- | --- |
| `id` | TEXT | PK | 记录的稳定标识 |
| `role` | TEXT | NN | 身份类别 |
| `purpose` | TEXT | NN | 短信验证用途 |
| `account_id` | INTEGER | 可空 | 业务账号标识，具体目标见外键或角色 |
| `phone` | TEXT | NN | 安全手机号 |
| `ip` | TEXT | NN | 请求来源 IP，用于限流 |
| `password_version` | TEXT | NN | 发起时密码指纹，改密后旧流程失效 |
| `created_at` | INTEGER | NN | 创建时间 |
| `expires_at` | INTEGER | NN | 到期时间 |
| `attempts` | INTEGER | NN；默认 `0` | 已尝试次数 |
| `state` | TEXT | NN | 当前验证流程状态 |
| `recovery_hash` | TEXT | 可空 | 关联找回流程的凭证哈希 |

**外键：** 无显式数据库外键。

**其他索引：** `I(ip, created_at)`；`I(phone, created_at)`。

### 3.1.8 `password_recoveries` · 0 行 / 11 字段

一次账号识别、短信验证、重置密码的找回流程。

| 字段 | 类型 | 当前列约束 / 默认值 | 含义 |
| --- | --- | --- | --- |
| `token_hash` | TEXT | PK | 凭证哈希 |
| `role` | TEXT | NN | 身份类别 |
| `account_id` | INTEGER | 可空 | 业务账号标识，具体目标见外键或角色 |
| `phone` | TEXT | 可空 | 安全手机号 |
| `password_version` | TEXT | NN | 发起时密码指纹，改密后旧流程失效 |
| `ip` | TEXT | NN | 请求来源 IP，用于限流 |
| `created_at` | INTEGER | NN | 创建时间 |
| `expires_at` | INTEGER | NN | 到期时间 |
| `state` | TEXT | NN | 当前验证流程状态 |
| `attempts` | INTEGER | NN；默认 `0` | 已尝试次数 |
| `reset_token_hash` | TEXT | 可空；U | 短信通过后签发的重置凭证哈希 |

**外键：** 无显式数据库外键。

**其他索引：** `I(ip, created_at)`；`U(reset_token_hash)`。

### 3.1.9 `teacher_review_remarks` · 0 行 / 4 字段

教师的一条常用评语；默认槽位即使清空也可能保留。

| 字段 | 类型 | 当前列约束 / 默认值 | 含义 |
| --- | --- | --- | --- |
| `id` | INTEGER | PK | 记录的稳定标识 |
| `teacher_id` | INTEGER | NN | 操作教师标识 |
| `default_index` | INTEGER | 可空 | 内置默认评语槽位；自定义可空 |
| `content` | TEXT | NN | 评语文字 |

**外键：** `teacher_id` → `teacher_accounts(id)` / 删除：`CASCADE`。

**其他索引：** `U(teacher_id, default_index)`。

**说明：** 不能按 `content` 为空就删除默认槽位，否则默认评语可能被初始化逻辑重新补回。


### 分组 2：流程定义、版本与资源

### 3.2.1 `flows` · 4 行 / 21 字段

一个原生 OA 流程或固定流程模板，同时承载已暂存的文档生成结果。

| 字段 | 类型 | 当前列约束 / 默认值 | 含义 |
| --- | --- | --- | --- |
| `id` | TEXT | PK | 记录的稳定标识 |
| `name` | TEXT | NN | 名称 |
| `description` | TEXT | NN；默认 `''` | 流程说明 |
| `owner_id` | TEXT | NN；默认 `'teacher-local'` | 教师 ID 的旧 TEXT 表示；无数据库外键 |
| `status` | TEXT | NN；默认 `'draft'` | 当前业务状态 |
| `draft_config` | TEXT | NN；默认 `'{"nodes":[],"edges":[]}'` | 原生 OA 当前节点、连线、参数及私有配置 JSON |
| `group_id` | TEXT | 可空 | 所属流程分组 |
| `kind` | TEXT | NN；默认 `'normal'` | 普通流程或固定模板 |
| `is_shared` | INTEGER | NN；默认 `0` | 模板是否上架共享 |
| `created_at` | TEXT | NN | 创建时间 |
| `updated_at` | TEXT | NN | 最近修改时间 |
| `source_documents_json` | TEXT | NN；默认 `'[]'` | 已暂存原文的 OSS 引用及元数据，不存原文二进制 |
| `authoring_meta_json` | TEXT | NN；默认 `'{}'` | 文档解析、分析、候选注释、校验等生成依据 JSON |
| `authoring_status` | TEXT | NN；默认 `'NONE'` | 文档生成结果的人工审核与发布子流程状态 |
| `authoring_version` | INTEGER | NN；默认 `0` | 审核并发控制版本 |
| `authoring_request_key` | TEXT | 可空 | 本机草稿暂存请求幂等键 |
| `authoring_request_hash` | TEXT | 可空 | 同一请求键对应的内容指纹 |
| `authoring_approved_hash` | TEXT | 可空 | 人工批准时的完整草稿指纹 |
| `authoring_reviewed_by` | INTEGER | 可空 | 最近审核的教师 |
| `authoring_reviewed_at` | TEXT | 可空 | 最近审核时间 |
| `authoring_published_version_id` | TEXT | 可空 | 本次文档生成流程对应的发布版本标识 |

**外键：** `authoring_reviewed_by` → `teacher_accounts(id)` / 删除：`SET NULL`；`group_id` → `flow_groups(id)` / 删除：`RESTRICT`。

**其他索引：** `U(owner_id, authoring_request_key) WHERE authoring_request_key IS NOT NULL`；`I(group_id)`。

**CHECK：** `kind IN ('normal', 'template')`；`is_shared IN (0, 1) AND (kind = 'template' OR is_shared = 0)`。

**说明：** 草稿内容只以 `name`、`description`、`draft_config` 为准；`authoring_meta_json.candidate` 不应再含三者副本。`status` 与 `authoring_status` 分别管理 OA 生命周期和生成审核流程。

### 3.2.2 `flow_groups` · 0 行 / 5 字段

教师的一个流程分组。

| 字段 | 类型 | 当前列约束 / 默认值 | 含义 |
| --- | --- | --- | --- |
| `id` | TEXT | PK | 记录的稳定标识 |
| `owner_teacher_id` | INTEGER | NN | 所属教师 |
| `name` | TEXT | NN | 名称 |
| `created_at` | TEXT | NN | 创建时间 |
| `updated_at` | TEXT | NN | 最近修改时间 |

**外键：** `owner_teacher_id` → `teacher_accounts(id)` / 删除：`CASCADE`。

**其他索引：** `I(owner_teacher_id, created_at, id)`；`U(owner_teacher_id, name)`。

**CHECK：** `length(name) BETWEEN 1 AND 60`。

### 3.2.3 `flow_versions` · 3 行 / 8 字段

某流程一次发布或预览时保存的版本快照。

| 字段 | 类型 | 当前列约束 / 默认值 | 含义 |
| --- | --- | --- | --- |
| `id` | TEXT | PK | 记录的稳定标识 |
| `flow_id` | TEXT | NN | 所属流程 |
| `version_no` | INTEGER | NN | 流程内版本号 |
| `config_snapshot` | TEXT | NN | 发布或预览时配置快照 JSON |
| `config_hash` | TEXT | NN | 配置指纹 |
| `status` | TEXT | NN；默认 `'published'` | 当前业务状态 |
| `published_by` | TEXT | NN | 发布人标识 |
| `published_at` | TEXT | NN | 发布时间 |

**外键：** `flow_id` → `flows(id)` / 删除：`CASCADE`。

**其他索引：** `U(flow_id, version_no)`。

**说明：** 运行版本固定流程骨架；系统仍允许按既定策略覆盖标题、截止时间等当前参数。正式答题卡成绩按当前答案规则计算，不应宣称全部运行行为永远冻结。

### 3.2.4 `flow_roster_entries` · 2 行 / 8 字段

某流程对一个学号的访问准入记录；可在学生注册前存在。

| 字段 | 类型 | 当前列约束 / 默认值 | 含义 |
| --- | --- | --- | --- |
| `id` | INTEGER | PK | 记录的稳定标识 |
| `flow_id` | TEXT | NN | 所属流程 |
| `student_no` | TEXT | NN | 学号 |
| `name` | TEXT | NN | 流程名单中的姓名，允许在账号注册前保存 |
| `status` | TEXT | NN；默认 `'active'` | 当前业务状态 |
| `created_at` | TEXT | NN | 创建时间 |
| `updated_at` | TEXT | NN | 最近修改时间 |
| `updated_by` | TEXT | NN | 最近操作人标识 |

**外键：** `flow_id` → `flows(id)` / 删除：`CASCADE`。

**其他索引：** `U(flow_id, student_no)`。

**CHECK：** `status IN ('active', 'revoked')`。

### 3.2.5 `flow_assets` · 0 行 / 12 字段

某流程节点的一份模板、正文图片或公告附件；文件正文位于 OSS。

| 字段 | 类型 | 当前列约束 / 默认值 | 含义 |
| --- | --- | --- | --- |
| `id` | TEXT | PK | 记录的稳定标识 |
| `asset_kind` | TEXT | NN | 流程资源类型 |
| `flow_id` | TEXT | NN | 所属流程 |
| `node_key` | TEXT | NN | 配置中的节点键 |
| `storage_key` | TEXT | NN；U | OSS 对象键，不是临时签名 URL |
| `original_name` | TEXT | NN | 上传时文件名称 |
| `content_type` | TEXT | NN | 文件 MIME 类型 |
| `size_bytes` | INTEGER | NN | 文件字节数 |
| `sha256` | TEXT | NN | 内容 SHA-256，用于内容一致性校验 |
| `etag` | TEXT | NN | 对象存储返回的 ETag 标识 |
| `created_by` | INTEGER | NN | 创建或操作人标识 |
| `created_at` | TEXT | NN | 创建时间 |

**外键：** `created_by` → `teacher_accounts(id)` / 删除：`NO ACTION`；`flow_id` → `flows(id)` / 删除：`CASCADE`。

**其他索引：** `I(flow_id, node_key, asset_kind)`；`U(id, asset_kind)`；`U(storage_key)`。

**CHECK：** `asset_kind IN ('template', 'content', 'announcement')`；`size_bytes >= 0`；`asset_kind != 'content' OR ( content_type IN ('image/png', 'image/jpeg', 'image/webp') AND size_bytes BETWEEN 1 AND 5242880 )`；`asset_kind != 'announcement' OR ( content_type IN ('application/pdf', 'application/vnd.openxmlformats-officedocument.wordprocessingml.document', 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet', 'application/vnd.openxmlformats-officedocument.presentationml.presentation') AND size_bytes BETWEEN 1 AND 52428800 )`。

**说明：** `UNIQUE(id, asset_kind)` 看似与主键重叠，实际服务于下载记录的复合外键，不应单独删除。`sha256` 与 OSS `etag` 的算法、用途不同。


### 分组 3：流程执行与学生材料

### 3.3.1 `flow_instances` · 3 行 / 7 字段

一个学生在一个流程版本下的执行实例。

| 字段 | 类型 | 当前列约束 / 默认值 | 含义 |
| --- | --- | --- | --- |
| `id` | TEXT | PK | 记录的稳定标识 |
| `flow_version_id` | TEXT | NN | 运行所绑定的流程版本 |
| `student_account_id` | INTEGER | NN | 所属学生账号 |
| `status` | TEXT | NN；默认 `'in_progress'` | 当前业务状态 |
| `started_at` | TEXT | NN | 开始时间 |
| `completed_at` | TEXT | 可空 | 完成时间 |
| `last_active_at` | TEXT | NN | 最近活动时间 |

**外键：** `student_account_id` → `student_accounts(id)` / 删除：`NO ACTION`；`flow_version_id` → `flow_versions(id)` / 删除：`NO ACTION`。

**其他索引：** `I(student_account_id, flow_version_id, last_active_at)`；`U(flow_version_id, student_account_id)`。

### 3.3.2 `flow_preview_sessions` · 1 行 / 10 字段

一位教师当前的学生视角预览及待清理临时资源的定位记录。

| 字段 | 类型 | 当前列约束 / 默认值 | 含义 |
| --- | --- | --- | --- |
| `id` | TEXT | PK | 记录的稳定标识 |
| `teacher_account_id` | INTEGER | NN；U | 所属教师账号 |
| `preview_student_account_id` | INTEGER | NN | 预览使用的模拟学生 |
| `flow_id` | TEXT | NN | 所属流程 |
| `flow_version_id` | TEXT | NN；U | 运行所绑定的流程版本 |
| `flow_instance_id` | TEXT | NN；U | 所属学生流程实例 |
| `token_hash` | TEXT | NN；U | 凭证哈希 |
| `status` | TEXT | NN | 当前业务状态 |
| `expires_at` | TEXT | NN | 到期时间 |
| `created_at` | TEXT | NN | 创建时间 |

**外键：** `flow_instance_id` → `flow_instances(id)` / 删除：`NO ACTION`；`flow_version_id` → `flow_versions(id)` / 删除：`NO ACTION`；`flow_id` → `flows(id)` / 删除：`NO ACTION`；`preview_student_account_id` → `student_accounts(id)` / 删除：`NO ACTION`；`teacher_account_id` → `teacher_accounts(id)` / 删除：`NO ACTION`。

**其他索引：** `U(token_hash)`；`U(flow_instance_id)`；`U(flow_version_id)`；`U(teacher_account_id)`。

**CHECK：** `status IN ('active', 'cleaning')`。

### 3.3.3 `node_instances` · 42 行 / 10 字段

一个学生流程实例中某个节点的运行状态。

| 字段 | 类型 | 当前列约束 / 默认值 | 含义 |
| --- | --- | --- | --- |
| `id` | TEXT | PK | 记录的稳定标识 |
| `flow_instance_id` | TEXT | NN | 所属学生流程实例 |
| `node_key` | TEXT | NN | 配置中的节点键 |
| `status` | TEXT | NN | 当前业务状态 |
| `opened_at` | TEXT | 可空 | 节点开放时间 |
| `submitted_at` | TEXT | 可空 | 提交时间 |
| `approved_at` | TEXT | 可空 | 通过时间 |
| `or_winner_node_key` | TEXT | 可空 | OR 分支已生效的胜出节点键 |
| `attempt_no` | INTEGER | NN；默认 `0` | 提交尝试轮次 |
| `attempt_reset_no` | INTEGER | NN；默认 `0` | 返工或重置轮次基线 |

**外键：** `flow_instance_id` → `flow_instances(id)` / 删除：`CASCADE`。

**其他索引：** `I(flow_instance_id, status)`；`U(flow_instance_id, node_key)`。

### 3.3.4 `node_drafts` · 0 行 / 3 字段

一个节点实例当前尚未正式提交的学生输入。

| 字段 | 类型 | 当前列约束 / 默认值 | 含义 |
| --- | --- | --- | --- |
| `node_instance_id` | TEXT | PK | 关联节点实例 |
| `payload` | TEXT | NN | 当前未提交输入 JSON |
| `updated_at` | TEXT | NN | 最近修改时间 |

**外键：** `node_instance_id` → `node_instances(id)` / 删除：`CASCADE`。

**其他索引：** 无；主键索引不重复列出。

### 3.3.5 `node_submissions` · 3 行 / 7 字段

一个节点实例的一次正式提交；内容保留提交时快照。

| 字段 | 类型 | 当前列约束 / 默认值 | 含义 |
| --- | --- | --- | --- |
| `id` | TEXT | PK | 记录的稳定标识 |
| `node_instance_id` | TEXT | NN | 关联节点实例 |
| `attempt_no` | INTEGER | NN | 提交尝试轮次 |
| `idempotency_key` | TEXT | NN | 本次提交的请求幂等键 |
| `payload_snapshot` | TEXT | NN | 正式提交时的输入快照 JSON |
| `status` | TEXT | NN | 当前业务状态 |
| `submitted_at` | TEXT | NN | 提交时间 |

**外键：** `node_instance_id` → `node_instances(id)` / 删除：`CASCADE`。

**其他索引：** `I(node_instance_id, attempt_no, submitted_at, status)`；`U(node_instance_id, idempotency_key)`；`U(node_instance_id, attempt_no)`。

### 3.3.6 `student_uploaded_files` · 0 行 / 13 字段

学生在一个节点上传的原件或一组扫描材料中的一个文件；上传与正式提交分离。

| 字段 | 类型 | 当前列约束 / 默认值 | 含义 |
| --- | --- | --- | --- |
| `id` | TEXT | PK | 记录的稳定标识 |
| `node_instance_id` | TEXT | NN | 关联节点实例 |
| `student_account_id` | INTEGER | NN | 与节点归属重复；终案删除并通过节点链鉴权 |
| `submission_id` | TEXT | 可空 | 对应正式提交；上传后未提交时可空 |
| `storage_key` | TEXT | NN；U | OSS 对象键，不是临时签名 URL |
| `original_name` | TEXT | NN | 上传时文件名称 |
| `content_type` | TEXT | NN | 文件 MIME 类型 |
| `size_bytes` | INTEGER | NN | 文件字节数 |
| `sha256` | TEXT | NN | 内容 SHA-256，用于内容一致性校验 |
| `etag` | TEXT | NN | 对象存储返回的 ETag 标识 |
| `page_count` | INTEGER | NN；默认 `1` | 扫描材料页数 |
| `display_order` | INTEGER | NN；默认 `0` | 扫描文件展示顺序 |
| `created_at` | TEXT | NN | 创建时间 |

**外键：** `submission_id` → `node_submissions(id)` / 删除：`SET NULL`；`student_account_id` → `student_accounts(id)` / 删除：`CASCADE`；`node_instance_id` → `node_instances(id)` / 删除：`CASCADE`。

**其他索引：** `I(submission_id)`；`I(node_instance_id, student_account_id)`；`U(storage_key)`。

**CHECK：** `size_bytes >= 0`；`page_count > 0`；`display_order >= 0`。

**说明：** `submission_id` 可空表示先上传后提交；现有 `ON DELETE SET NULL` 也可能产生脱离原提交的记录，清理流程必须核验其实际归属。

### 3.3.7 `node_deadline_overrides` · 0 行 / 6 字段

某学生流程实例中某节点的个别截止时间。

| 字段 | 类型 | 当前列约束 / 默认值 | 含义 |
| --- | --- | --- | --- |
| `flow_instance_id` | TEXT | PK1；NN | 所属学生流程实例 |
| `node_key` | TEXT | PK2；NN | 配置中的节点键 |
| `deadline_at` | TEXT | NN | 该学生该节点的特殊截止时间 |
| `reason` | TEXT | NN | 变更或操作原因 |
| `created_by` | TEXT | NN | 创建或操作人标识 |
| `created_at` | TEXT | NN | 创建时间 |

**外键：** `flow_instance_id` → `flow_instances(id)` / 删除：`CASCADE`。

**其他索引：** 无；主键索引不重复列出。

### 3.3.8 `node_redo_dependencies` · 0 行 / 3 字段

某学生流程实例的一条返工等待关系。

| 字段 | 类型 | 当前列约束 / 默认值 | 含义 |
| --- | --- | --- | --- |
| `flow_instance_id` | TEXT | PK1；NN | 所属学生流程实例 |
| `source_node_key` | TEXT | PK2；NN | 需先重新完成的源节点 |
| `target_node_key` | TEXT | PK3；NN | 被阻塞的下游节点 |

**外键：** `flow_instance_id` → `flow_instances(id)` / 删除：`CASCADE`。

**其他索引：** 无；主键索引不重复列出。

### 3.3.9 `node_template_download_events` · 0 行 / 5 字段

一个节点实例对一份主模板的下载事实；重复下载不新增同一主键记录。

| 字段 | 类型 | 当前列约束 / 默认值 | 含义 |
| --- | --- | --- | --- |
| `node_instance_id` | TEXT | PK1；NN | 关联节点实例 |
| `template_asset_id` | TEXT | PK2；NN | 下载的主模板资源 |
| `asset_kind` | TEXT | NN；默认 `'template'` | 固定 template，参与复合外键以限制资源类型 |
| `student_account_id` | INTEGER | NN | 与节点归属重复；终案删除并通过节点链鉴权 |
| `downloaded_at` | TEXT | NN | 记录的下载时间 |

**外键：** `template_asset_id, asset_kind` → `flow_assets(id, asset_kind)` / 删除：`RESTRICT`；`student_account_id` → `student_accounts(id)` / 删除：`CASCADE`；`node_instance_id` → `node_instances(id)` / 删除：`CASCADE`。

**其他索引：** `I(student_account_id, node_instance_id)`。

**CHECK：** `asset_kind = 'template'`。


### 分组 4：审核、模型与脚本

### 3.4.1 `audit_runs` · 0 行 / 4 字段

一次提交的顺序审核步骤快照及当前进度。

| 字段 | 类型 | 当前列约束 / 默认值 | 含义 |
| --- | --- | --- | --- |
| `submission_id` | TEXT | PK | 这次审核所属的正式提交，同时为主键 |
| `steps_json` | TEXT | NN | 审核步骤定义快照 JSON |
| `step_index` | INTEGER | NN；默认 `0` | 当前正在执行的步骤序号 |
| `status` | TEXT | NN | 当前业务状态 |

**外键：** `submission_id` → `node_submissions(id)` / 删除：`CASCADE`。

**其他索引：** 无；主键索引不重复列出。

**CHECK：** `status IN ('active', 'completed', 'rejected', 'cancelled')`。

### 3.4.2 `audit_jobs` · 0 行 / 25 字段

一次提交对应的单脚本自动审核任务，或分步骤审核中的一个自动任务。

| 字段 | 类型 | 当前列约束 / 默认值 | 含义 |
| --- | --- | --- | --- |
| `id` | TEXT | PK | 记录的稳定标识 |
| `submission_id` | TEXT | NN | 任务所属正式提交，不能为空 |
| `node_instance_id` | TEXT | NN | 关联节点实例 |
| `flow_id` | TEXT | NN | 任务入队时的流程归属，兼用于策略任务检索和取消 |
| `node_key` | TEXT | NN | 任务入队时的节点定位，兼用于策略任务检索和取消 |
| `step_index` | INTEGER | 可空 | 为空表示单脚本任务；非空表示顺序审核步骤 |
| `snapshot_json` | TEXT | NN；默认 `'{}'` | 任务执行依据快照 JSON |
| `max_retries` | INTEGER | NN；默认 `3` | 允许自动重试的上限 |
| `script_id` | TEXT | NN | 脚本目录标识 |
| `script_generation` | INTEGER | NN | 任务绑定的脚本代次 |
| `script_content_hash` | TEXT | NN | 任务绑定脚本的内容指纹 |
| `policy_generation` | INTEGER | NN | 审核策略代次 |
| `policy_hash` | TEXT | NN | 审核策略内容指纹 |
| `effective_params_json` | TEXT | NN | 任务最终生效参数快照 JSON |
| `effective_settings_json` | TEXT | NN | 任务最终生效设置快照 JSON |
| `status` | TEXT | NN | 当前业务状态 |
| `attempt_count` | INTEGER | NN；默认 `0` | 已执行次数 |
| `next_attempt_at` | TEXT | NN | 下次允许领取或执行时间 |
| `result_json` | TEXT | 可空 | 结构化处理结果 JSON |
| `error_message` | TEXT | 可空 | 最近错误信息 |
| `cancellation_reason` | TEXT | 可空 | 任务取消原因 |
| `claimed_at` | TEXT | 可空 | 任务领取时间 |
| `finished_at` | TEXT | 可空 | 任务终止或完成时间 |
| `created_at` | TEXT | NN | 创建时间 |
| `updated_at` | TEXT | NN | 最近修改时间 |

**外键：** `flow_id` → `flows(id)` / 删除：`CASCADE`；`node_instance_id` → `node_instances(id)` / 删除：`CASCADE`；`submission_id` → `node_submissions(id)` / 删除：`CASCADE`。

**其他索引：** `U(submission_id, step_index) WHERE step_index IS NOT NULL`；`U(submission_id) WHERE step_index IS NULL`；`I(flow_id, node_key, status)`；`I(script_id, status)`；`I(node_instance_id)`；`I(status, next_attempt_at, created_at)`。

**CHECK：** `step_index >= 0`；`max_retries >= 0`；`script_generation > 0`；`policy_generation > 0`；`status IN ('pending', 'running', 'succeeded', 'failed', 'cancelled')`。

### 3.4.3 `audit_manual_reviews` · 0 行 / 9 字段

教师针对一组材料作出的正式审核记录，保留当时的证据。

| 字段 | 类型 | 当前列约束 / 默认值 | 含义 |
| --- | --- | --- | --- |
| `id` | TEXT | PK | 记录的稳定标识 |
| `flow_instance_id` | TEXT | NN | 所属学生流程实例 |
| `node_instance_id` | TEXT | NN | 审核时节点实例标识；当前无外键，保留历史定位 |
| `node_key` | TEXT | NN | 配置中的节点键 |
| `evidence_hash` | TEXT | NN | 本次材料证据集合指纹 |
| `evidence_snapshot` | TEXT | NN | 审核时材料证据快照 JSON |
| `teacher_id` | INTEGER | NN | 审核教师历史 ID；当前未声明外键 |
| `remark` | TEXT | NN；默认 `''` | 教师评语 |
| `created_at` | TEXT | NN | 创建时间 |

**外键：** `flow_instance_id` → `flow_instances(id)` / 删除：`CASCADE`。

**其他索引：** `I(node_instance_id, created_at)`。

### 3.4.4 `audit_manual_feedback` · 0 行 / 9 字段

教师正式发布的一版评语及反馈文件选择。

| 字段 | 类型 | 当前列约束 / 默认值 | 含义 |
| --- | --- | --- | --- |
| `id` | TEXT | PK | 记录的稳定标识 |
| `flow_instance_id` | TEXT | NN | 所属学生流程实例 |
| `node_instance_id` | TEXT | NN | 发布时节点实例标识；当前无外键，避免修订替换破坏历史 |
| `node_key` | TEXT | NN | 历史节点键；可在原节点实例被替换后继续定位反馈 |
| `evidence_hash` | TEXT | NN | 本次材料证据集合指纹 |
| `revision` | INTEGER | NN | 编辑或发布修订号 |
| `files_json` | TEXT | NN | 所选反馈文件 ID 数组 JSON |
| `remark` | TEXT | NN | 教师评语 |
| `created_at` | TEXT | NN | 创建时间 |

**外键：** `flow_instance_id` → `flow_instances(id)` / 删除：`CASCADE`。

**其他索引：** `I(flow_instance_id, node_key)`；`U(node_instance_id, revision)`。

### 3.4.5 `audit_manual_feedback_context` · 0 行 / 3 字段

一份反馈可选的提交、审核步骤上下文；当前以一对一扩展表保存。

| 字段 | 类型 | 当前列约束 / 默认值 | 含义 |
| --- | --- | --- | --- |
| `feedback_id` | TEXT | PK | 对应正式反馈 |
| `submission_id` | TEXT | NN | 这份反馈对应的正式提交 |
| `step_index` | INTEGER | NN | 审核步骤序号 |

**外键：** `submission_id` → `node_submissions(id)` / 删除：`CASCADE`；`feedback_id` → `audit_manual_feedback(id)` / 删除：`CASCADE`。

**其他索引：** 无；主键索引不重复列出。

**说明：** 并不是每份反馈都有上下文；只有满足单来源且存在审核运行记录等条件时才写入。

### 3.4.6 `audit_manual_feedback_drafts` · 0 行 / 4 字段

一个节点实例当前未发布的反馈文件选择及编辑版本。

| 字段 | 类型 | 当前列约束 / 默认值 | 含义 |
| --- | --- | --- | --- |
| `node_instance_id` | TEXT | PK | 关联节点实例 |
| `evidence_hash` | TEXT | NN | 本次材料证据集合指纹 |
| `revision` | INTEGER | NN | 编辑或发布修订号 |
| `files_json` | TEXT | NN；默认 `'[]'` | 所选反馈文件 ID 数组 JSON |

**外键：** `node_instance_id` → `node_instances(id)` / 删除：`CASCADE`。

**其他索引：** 无；主键索引不重复列出。

### 3.4.7 `audit_manual_feedback_files` · 0 行 / 10 字段

教师上传的一份批改文件；原件名称与批改件名称分别保留。

| 字段 | 类型 | 当前列约束 / 默认值 | 含义 |
| --- | --- | --- | --- |
| `id` | TEXT | PK | 记录的稳定标识 |
| `flow_instance_id` | TEXT | NN | 所属学生流程实例 |
| `node_instance_id` | TEXT | NN | 上传时节点实例标识；当前无外键，保留历史定位 |
| `evidence_hash` | TEXT | NN | 本次材料证据集合指纹 |
| `source_file_id` | TEXT | NN | 被批改学生原件的标识，按历史引用保存 |
| `source_name` | TEXT | NN | 被批改原件当时的文件名称快照 |
| `original_name` | TEXT | NN | 教师上传的批改件名称 |
| `storage_key` | TEXT | NN | OSS 对象键，不是临时签名 URL |
| `size_bytes` | INTEGER | NN | 文件字节数 |
| `created_at` | TEXT | NN | 创建时间 |

**外键：** `flow_instance_id` → `flow_instances(id)` / 删除：`CASCADE`。

**其他索引：** 无；主键索引不重复列出。

**说明：** `source_file_id`、`source_name` 是历史原件依据；不能改成随原件删除而级联丢失反馈的关系。下载权限目前沿存活的流程实例判定。

### 3.4.8 `audit_model_cards` · 6 行 / 11 字段

一张模型连接卡，复用接口、加密凭据和模型选项。

| 字段 | 类型 | 当前列约束 / 默认值 | 含义 |
| --- | --- | --- | --- |
| `id` | TEXT | PK | 记录的稳定标识 |
| `vendor` | TEXT | NN | 模型服务商 |
| `name` | TEXT | NN | 名称 |
| `api_url` | TEXT | NN | 模型接口地址 |
| `encrypted_api_key` | TEXT | NN | 加密后的模型 API 凭据 |
| `model` | TEXT | NN | 模型名称 |
| `revision` | INTEGER | NN；默认 `0` | 连接配置修订号 |
| `updated_at` | TEXT | NN；默认 `''` | 最近修改时间 |
| `thinking_json` | TEXT | NN；默认 `'{"mode":"default","effort":"default","budget":null}'` | 推理模式、强度与预算选项 JSON |
| `encrypted_billing_credentials` | TEXT | NN；默认 `''` | 加密后的余额查询凭据 |
| `owner_teacher_id` | INTEGER | 可空 | 连接卡所属教师；现有结构允许空值 |

**外键：** `owner_teacher_id` → `teacher_accounts(id)` / 删除：`NO ACTION`。

**其他索引：** `U(owner_teacher_id, id)`。

**说明：** `owner_teacher_id,id` 索引的唯一性与全局主键有重叠，但前缀仍可用于按教师查询；是否替换索引应依据查询，不按“重复唯一”直接删。

### 3.4.9 `audit_script_runtime_states` · 7 行 / 10 字段

一个审核脚本的当前热更新、可用状态和并发配置；源码仍在脚本目录。

| 字段 | 类型 | 当前列约束 / 默认值 | 含义 |
| --- | --- | --- | --- |
| `script_id` | TEXT | PK | 脚本目录标识 |
| `generation` | INTEGER | NN | 当前脚本代次 |
| `content_hash` | TEXT | NN | 脚本及配置组合内容指纹 |
| `source_hash` | TEXT | NN | 脚本源码指纹 |
| `config_hash` | TEXT | NN | 脚本 config.json 的内容指纹 |
| `max_concurrency` | INTEGER | NN | 该脚本允许的并发数 |
| `status` | TEXT | NN | 脚本可用、更新或失败等运行管理状态 |
| `error_message` | TEXT | 可空 | 最近错误信息 |
| `updated_by` | INTEGER | 可空 | 最近操作人标识 |
| `updated_at` | TEXT | NN | 最近修改时间 |

**外键：** `updated_by` → `teacher_accounts(id)` / 删除：`NO ACTION`。

**其他索引：** 无；主键索引不重复列出。

**CHECK：** `generation > 0`；`max_concurrency BETWEEN 1 AND 32`；`status IN ('ready', 'updating', 'error')`。


### 分组 5：机器人身份与消息投递

### 3.5.1 `wecom_identity_bindings` · 0 行 / 9 字段

一个外部平台用户到墨印学生或教师账号的绑定；虽有 wecom 旧名，现也用于微信、QQ。

| 字段 | 类型 | 当前列约束 / 默认值 | 含义 |
| --- | --- | --- | --- |
| `id` | TEXT | PK | 记录的稳定标识 |
| `corp_id` | TEXT | NN | 旧字段名，现表示 Bot 渠道命名空间 |
| `platform` | TEXT | NN；默认 `'wecom'` | 适配器平台类型，参与身份隔离 |
| `wecom_user_id` | TEXT | NN | 旧字段名，现表示平台用户标识 |
| `account_role` | TEXT | NN | 学生或教师账号类别 |
| `account_id` | INTEGER | NN | 业务账号标识，具体目标见外键或角色 |
| `status` | TEXT | NN；默认 `'active'` | 当前业务状态 |
| `bound_at` | TEXT | NN | 绑定时间 |
| `last_seen_at` | TEXT | NN | 最近识别到该绑定的时间 |

**外键：** 无显式数据库外键。

**其他索引：** `I(account_role, account_id, status)`；`U(corp_id, platform, wecom_user_id)`。

**CHECK：** `account_role IN ('student', 'teacher')`；`status IN ('active', 'revoked')`。

**说明：** `account_role + account_id` 是应用层多态关联，没有到两张账号表的数据库外键。`corp_id` 和 `wecom_user_id` 是兼容旧名称。

### 3.5.2 `bot_bind_codes` · 0 行 / 8 字段

一个待消费的账号绑定码；只存哈希，不存明文绑定码。

| 字段 | 类型 | 当前列约束 / 默认值 | 含义 |
| --- | --- | --- | --- |
| `id` | TEXT | PK | 记录的稳定标识 |
| `code_hash` | TEXT | NN；U | 绑定码哈希 |
| `account_role` | TEXT | NN | 学生或教师账号类别 |
| `account_id` | INTEGER | NN | 业务账号标识，具体目标见外键或角色 |
| `created_by_teacher_id` | INTEGER | NN | 签发绑定码的教师 |
| `expires_at` | TEXT | NN | 绑定码到期边界；当前兼容默认不失效的绑定码 |
| `used_at` | TEXT | 可空 | 消费时间 |
| `created_at` | TEXT | NN | 创建时间 |

**外键：** `created_by_teacher_id` → `teacher_accounts(id)` / 删除：`CASCADE`。

**其他索引：** `I(code_hash, expires_at, used_at)`；`U(code_hash)`。

**CHECK：** `account_role IN ('student', 'teacher')`。

### 3.5.3 `bot_sso_tokens` · 0 行 / 9 字段

一次短期单点登录凭证，绑定签发时的账号和外部身份。

| 字段 | 类型 | 当前列约束 / 默认值 | 含义 |
| --- | --- | --- | --- |
| `id` | TEXT | PK | 记录的稳定标识 |
| `token_hash` | TEXT | NN；U | 凭证哈希 |
| `account_role` | TEXT | NN | 学生或教师账号类别 |
| `account_id` | INTEGER | NN | 业务账号标识，具体目标见外键或角色 |
| `binding_id` | TEXT | 可空 | 关联外部身份绑定 |
| `redirect_path` | TEXT | NN | SSO 登录后的站内跳转路径 |
| `expires_at` | TEXT | NN | 到期时间 |
| `used_at` | TEXT | 可空 | 消费时间 |
| `created_at` | TEXT | NN | 创建时间 |

**外键：** `binding_id` → `wecom_identity_bindings(id)` / 删除：`CASCADE`。

**其他索引：** `I(token_hash, expires_at, used_at)`；`U(token_hash)`。

**CHECK：** `account_role IN ('student', 'teacher')`。

### 3.5.4 `bot_request_nonces` · 0 行 / 2 字段

一个已见请求 nonce 的哈希，用于有效时间窗内防重放。

| 字段 | 类型 | 当前列约束 / 默认值 | 含义 |
| --- | --- | --- | --- |
| `nonce_hash` | TEXT | PK | 防重放随机值的哈希 |
| `expires_at` | INTEGER | NN | 到期时间 |

**外键：** 无显式数据库外键。

**其他索引：** `I(expires_at)`。

### 3.5.5 `bot_action_idempotency` · 0 行 / 5 字段

一个操作请求的指纹及可重放响应，用于重复请求返回同一结果。

| 字段 | 类型 | 当前列约束 / 默认值 | 含义 |
| --- | --- | --- | --- |
| `scope` | TEXT | PK1；NN | 幂等操作的隔离作用域 |
| `request_id` | TEXT | PK2；NN | 调用方请求标识 |
| `request_hash` | TEXT | NN | 请求内容指纹 |
| `response_json` | TEXT | NN | 已处理请求的响应快照 JSON |
| `created_at` | TEXT | NN | 创建时间 |

**外键：** 无显式数据库外键。

**其他索引：** `I(created_at)`。

### 3.5.6 `bot_outbox` · 2 行 / 16 字段

一条发给墨印账号的业务通知，含领取租约、重试和死信状态。

| 字段 | 类型 | 当前列约束 / 默认值 | 含义 |
| --- | --- | --- | --- |
| `id` | TEXT | PK | 记录的稳定标识 |
| `event_type` | TEXT | NN | 事件类别 |
| `business_key` | TEXT | NN | 通知对应的业务幂等标识 |
| `account_role` | TEXT | NN | 学生或教师账号类别 |
| `account_id` | INTEGER | NN | 业务账号标识，具体目标见外键或角色 |
| `payload_json` | TEXT | NN | 通知业务载荷 JSON |
| `status` | TEXT | NN；默认 `'pending'` | 当前业务状态 |
| `attempts` | INTEGER | NN；默认 `0` | 已尝试次数 |
| `max_attempts` | INTEGER | NN；默认 `8` | 投递最大尝试次数 |
| `next_attempt_at` | TEXT | NN | 下次允许领取或执行时间 |
| `lease_owner` | TEXT | 可空 | 当前投递领取者 |
| `lease_until` | TEXT | 可空 | 投递领取租约截止时间 |
| `sent_at` | TEXT | 可空 | 成功发送时间 |
| `last_error` | TEXT | 可空 | 最近投递错误 |
| `created_at` | TEXT | NN | 创建时间 |
| `updated_at` | TEXT | NN | 最近修改时间 |

**外键：** 无显式数据库外键。

**其他索引：** `I(account_role, account_id, status, created_at)`；`I(status, next_attempt_at, lease_until, created_at)`；`U(event_type, business_key, account_role, account_id)`。

**CHECK：** `account_role IN ('student', 'teacher')`；`status IN ('pending', 'leased', 'sent', 'dead_letter', 'cancelled')`；`attempts >= 0`；`max_attempts BETWEEN 1 AND 100`。

**说明：** 唯一键防同一业务事件给同一账号重复入队；当前是账号级投递，不保证同一账号每个平台都单独收到一份。


### 分组 6：学生记忆、互动风格与通知偏好

### 3.6.1 `student_memory` · 0 行 / 15 字段

一条按学生隔离、带来源和有效期的长期记忆。

| 字段 | 类型 | 当前列约束 / 默认值 | 含义 |
| --- | --- | --- | --- |
| `id` | TEXT | PK | 记录的稳定标识 |
| `account_id` | INTEGER | NN | 业务账号标识，具体目标见外键或角色 |
| `memory_type` | TEXT | NN | 记忆类别 |
| `content_json` | TEXT | NN | 记忆内容 JSON |
| `source_type` | TEXT | NN | 记忆产生方式 |
| `source_ref` | TEXT | 可空 | 产生记忆的聊天或业务来源标识 |
| `confidence` | REAL | NN；默认 `1` | 记忆可信度，0 到 1 |
| `status` | TEXT | NN；默认 `'proposed'` | 当前业务状态 |
| `valid_from` | TEXT | NN | 记忆生效时间 |
| `valid_until` | TEXT | 可空 | 记忆失效时间 |
| `consent_scope` | TEXT | NN；默认 `'assistant_context'` | 记忆用途标签；当前查询未据此筛选，不能视为权限控制 |
| `created_at` | TEXT | NN | 创建时间 |
| `updated_at` | TEXT | NN | 最近修改时间 |
| `deleted_at` | TEXT | 可空 | 记忆逻辑删除时间 |
| `version` | INTEGER | NN；默认 `1` | 并发更新版本 |

**外键：** `account_id` → `student_accounts(id)` / 删除：`CASCADE`。

**其他索引：** `U(account_id, memory_type, content_json) WHERE status <> 'deleted'`；`I(account_id, valid_until)`；`I(account_id, status, updated_at)`。

**CHECK：** `memory_type IN ('preference','fact','learning_event','goal','support_signal')`；`source_type IN ('explicit_command','confirmed_chat','business_event','manual','legacy_json','chat_extraction')`；`confidence >= 0 AND confidence <= 1`；`status IN ('proposed','active','superseded','deleted')`。

**说明：** 记忆主数据在墨印业务库；第三方向量索引只能是可重建派生数据。当前有普通聊天自动提取、反思代码，不等于服务器已完成启用验收。

### 3.6.2 `student_affect_state` · 1 行 / 10 字段

一个学生当前的短期表达模式和强度；不是完整长期人格。

| 字段 | 类型 | 当前列约束 / 默认值 | 含义 |
| --- | --- | --- | --- |
| `account_id` | INTEGER | PK | 业务账号标识，具体目标见外键或角色 |
| `mode` | TEXT | NN；默认 `'steady'` | 当前短期表达模式 |
| `intensity` | REAL | NN；默认 `0` | 模式强度，0 到 1 |
| `reason_event_id` | TEXT | 可空 | 触发当前模式的变化事件标识；未声明外键 |
| `last_transition_at` | TEXT | NN | 最近模式切换时间 |
| `expires_at` | TEXT | 可空 | 当前短期表达状态的到期时间 |
| `cooldown_until` | TEXT | 可空 | 模式切换冷却截止时间 |
| `manual_override` | INTEGER | NN；默认 `0` | 是否处于人工覆盖状态 |
| `version` | INTEGER | NN；默认 `1` | 并发更新版本 |
| `updated_at` | TEXT | NN | 最近修改时间 |

**外键：** `account_id` → `student_accounts(id)` / 删除：`CASCADE`。

**其他索引：** 无；主键索引不重复列出。

**CHECK：** `mode IN ('steady','focused','supportive','concerned','firm','gentle','encouraging')`；`intensity >= 0 AND intensity <= 1`；`manual_override IN (0,1)`。

### 3.6.3 `personality_events` · 2 行 / 11 字段

一次有来源、有前后状态的表达模式变化事件。

| 字段 | 类型 | 当前列约束 / 默认值 | 含义 |
| --- | --- | --- | --- |
| `id` | TEXT | PK | 记录的稳定标识 |
| `account_id` | INTEGER | NN | 业务账号标识，具体目标见外键或角色 |
| `event_type` | TEXT | NN | 事件类别 |
| `source_ref` | TEXT | 可空 | 外部消息或业务事件的稳定来源标识 |
| `from_mode` | TEXT | NN | 变化前模式 |
| `to_mode` | TEXT | NN | 变化后模式 |
| `intensity_before` | REAL | NN | 变化前强度 |
| `intensity_after` | REAL | NN | 变化后强度 |
| `reason_json` | TEXT | NN；默认 `'{}'` | 变化原因结构 JSON |
| `actor_type` | TEXT | NN | 规则、学生、教师或操作员等触发主体类型 |
| `created_at` | TEXT | NN | 创建时间 |

**外键：** `account_id` → `student_accounts(id)` / 删除：`CASCADE`。

**其他索引：** `I(account_id, created_at)`；`U(account_id, event_type, source_ref)`。

**CHECK：** `event_type IN ( 'published', 'due_soon', 'overdue', 'submitted', 'review_rejected', 'approved', 'student_feedback', 'manual_reset' )`；`intensity_before >= 0 AND intensity_before <= 1`；`intensity_after >= 0 AND intensity_after <= 1`；`actor_type IN ('moyin_rule', 'student', 'teacher', 'operator')`。

### 3.6.4 `student_interaction_profiles` · 0 行 / 9 字段

一个学生持久化的互动风格画像及反思游标。

| 字段 | 类型 | 当前列约束 / 默认值 | 含义 |
| --- | --- | --- | --- |
| `account_id` | INTEGER | PK | 业务账号标识，具体目标见外键或角色 |
| `warmth` | REAL | NN；默认 `.5` | 互动亲和度，0 到 1 |
| `directness` | REAL | NN；默认 `.5` | 表达直接程度，0 到 1 |
| `initiative` | REAL | NN；默认 `.5` | 互动主动程度，0 到 1 |
| `detail` | REAL | NN；默认 `.5` | 回复详略偏好，0 到 1 |
| `enabled` | INTEGER | NN；默认 `1` | 该能力是否启用 |
| `version` | INTEGER | NN；默认 `1` | 并发更新版本 |
| `last_style_seq` | INTEGER | NN；默认 `0` | 最近已用于风格更新的对话单调游标 |
| `updated_at` | TEXT | NN | 最近修改时间 |

**外键：** `account_id` → `student_accounts(id)` / 删除：`CASCADE`。

**其他索引：** 无；主键索引不重复列出。

**CHECK：** `warmth >= 0 AND warmth <= 1`；`directness >= 0 AND directness <= 1`；`initiative >= 0 AND initiative <= 1`；`detail >= 0 AND detail <= 1`；`enabled IN (0,1)`。

### 3.6.5 `student_companion_turns` · 0 行 / 10 字段

一次普通聊天的原话证据及自动整理处理状态。

| 字段 | 类型 | 当前列约束 / 默认值 | 含义 |
| --- | --- | --- | --- |
| `seq` | INTEGER | PK | 内部自增单调游标，用于增量窗口处理 |
| `id` | TEXT | NN；U | 对外证据引用的稳定 UUID；与内部 seq 职责不同 |
| `account_id` | INTEGER | NN | 业务账号标识，具体目标见外键或角色 |
| `binding_id` | TEXT | NN | 关联外部身份绑定 |
| `source_ref` | TEXT | NN | 外部消息或业务事件的稳定来源标识 |
| `user_text` | TEXT | NN | 学生原话 |
| `assistant_text` | TEXT | NN；默认 `''` | 助手回复原文 |
| `processed` | INTEGER | NN；默认 `0` | 该对话是否已完成整理处理 |
| `discarded_reason` | TEXT | 可空 | 原话证据被舍弃的原因 |
| `created_at` | TEXT | NN | 创建时间 |

**外键：** `binding_id` → `wecom_identity_bindings(id)` / 删除：`CASCADE`；`account_id` → `student_accounts(id)` / 删除：`CASCADE`。

**其他索引：** `I(account_id, binding_id, seq)`；`U(binding_id, source_ref)`；`U(id)`。

**CHECK：** `processed IN (0,1)`。

**说明：** 原话证据需要独立保留期限；`processed` 不表示可以无条件删除，反思来源仍可能引用其 UUID。

### 3.6.6 `student_reflections` · 0 行 / 10 字段

一次自动反思的证据、结构化结果和画像变化依据。

| 字段 | 类型 | 当前列约束 / 默认值 | 含义 |
| --- | --- | --- | --- |
| `id` | TEXT | PK | 记录的稳定标识 |
| `account_id` | INTEGER | NN | 业务账号标识，具体目标见外键或角色 |
| `binding_id` | TEXT | NN | 关联外部身份绑定 |
| `source_key` | TEXT | NN | 本次反思证据窗口幂等键 |
| `source_turn_ids_json` | TEXT | NN | 反思引用的对话 UUID 数组 JSON |
| `evidence_json` | TEXT | NN | 本次记忆动作、表达与风格计划及其证据 |
| `profile_before_json` | TEXT | NN | 反思前互动风格快照 JSON |
| `profile_after_json` | TEXT | NN | 反思后互动风格快照 JSON |
| `result_json` | TEXT | NN | 应用结果摘要：记忆变化 ID、失效 ID 和风格是否改变 |
| `created_at` | TEXT | NN | 创建时间 |

**外键：** `binding_id` → `wecom_identity_bindings(id)` / 删除：`CASCADE`；`account_id` → `student_accounts(id)` / 删除：`CASCADE`。

**其他索引：** `I(account_id, created_at)`；`U(account_id, binding_id, source_key)`。

### 3.6.7 `notification_preferences` · 0 行 / 11 字段

某学生在一个渠道的通知开关、免打扰和频率规则。

| 字段 | 类型 | 当前列约束 / 默认值 | 含义 |
| --- | --- | --- | --- |
| `account_id` | INTEGER | PK1；NN | 学生账号；并非通用学生/教师账号 |
| `channel` | TEXT | PK2；NN | 通知渠道 |
| `enabled` | INTEGER | NN；默认 `0` | 该能力是否启用 |
| `event_types_json` | TEXT | NN；默认 `'[]'` | 允许通知的事件类别 JSON |
| `quiet_start` | TEXT | 可空 | 免打扰开始本地时刻 |
| `quiet_end` | TEXT | 可空 | 免打扰结束本地时刻 |
| `timezone` | TEXT | NN；默认 `'Asia/Shanghai'` | 解释免打扰时刻所用的时区 |
| `max_per_day` | INTEGER | NN；默认 `3` | 每天最多通知次数 |
| `escalation_policy_json` | TEXT | NN；默认 `'{}'` | 仅存储和回传的升级策略 JSON；当前未用于投递，终案删除 |
| `opt_out_at` | TEXT | 可空 | 学生关闭通知的时间 |
| `updated_at` | TEXT | NN | 最近修改时间 |

**外键：** `account_id` → `student_accounts(id)` / 删除：`CASCADE`。

**其他索引：** 无；主键索引不重复列出。

**CHECK：** `enabled IN (0, 1)`；`max_per_day >= 0 AND max_per_day <= 100`。

**说明：** 当前投递检查开关、事件类别、免打扰时区和日上限；`escalation_policy_json` 仅存储和回传，没有升级投递消费逻辑，终案不保留此预留字段。


### 分组 7：文件、异步任务与基础设施

### 3.7.1 `teacher_drive_files` · 0 行 / 7 字段

教师个人文件区的一个文件；不等于流程资源。

| 字段 | 类型 | 当前列约束 / 默认值 | 含义 |
| --- | --- | --- | --- |
| `id` | TEXT | PK | 记录的稳定标识 |
| `owner_teacher_id` | INTEGER | NN | 所属教师 |
| `original_name` | TEXT | NN | 上传时文件名称 |
| `content_type` | TEXT | NN | 文件 MIME 类型 |
| `size_bytes` | INTEGER | NN | 文件字节数 |
| `storage_key` | TEXT | NN；U | OSS 对象键，不是临时签名 URL |
| `created_at` | TEXT | NN | 创建时间 |

**外键：** `owner_teacher_id` → `teacher_accounts(id)` / 删除：`NO ACTION`。

**其他索引：** `I(owner_teacher_id, created_at)`；`U(storage_key)`。

**CHECK：** `size_bytes >= 0`。

### 3.7.2 `material_export_jobs` · 0 行 / 11 字段

教师对一个流程版本发起的一次异步材料导出。

| 字段 | 类型 | 当前列约束 / 默认值 | 含义 |
| --- | --- | --- | --- |
| `id` | TEXT | PK | 记录的稳定标识 |
| `teacher_id` | INTEGER | NN | 操作教师标识 |
| `version_id` | TEXT | NN | 要导出的流程版本 |
| `flow_name` | TEXT | NN | 导出任务创建时的流程名称 |
| `status` | TEXT | NN | 当前业务状态 |
| `filename` | TEXT | 可空 | 导出结果文件名称 |
| `error` | TEXT | 可空 | 最近任务错误 |
| `created_at` | TEXT | NN | 创建时间 |
| `finished_at` | TEXT | 可空 | 任务终止或完成时间 |
| `expires_at` | TEXT | 可空 | 到期时间 |
| `seen_at` | TEXT | 可空 | 用户已查看导出结果的时间 |

**外键：** `version_id` → `flow_versions(id)` / 删除：`CASCADE`；`teacher_id` → `teacher_accounts(id)` / 删除：`CASCADE`。

**其他索引：** `U(teacher_id, version_id) WHERE status IN ('pending', 'running')`。

**CHECK：** `status IN ('pending', 'running', 'completed', 'failed', 'expired')`。

### 3.7.3 `user_deletion_jobs` · 4 行 / 5 字段

数据库业务记录删除后仍待清理的一批 OSS 对象键。

| 字段 | 类型 | 当前列约束 / 默认值 | 含义 |
| --- | --- | --- | --- |
| `id` | TEXT | PK | 记录的稳定标识 |
| `status` | TEXT | NN | 当前业务状态 |
| `keys_json` | TEXT | NN | 尚待清理的 OSS 对象键数组 JSON |
| `error` | TEXT | 可空 | 最近任务错误 |
| `created_at` | TEXT | NN | 创建时间 |

**外键：** 无显式数据库外键。

**其他索引：** 无；主键索引不重复列出。

**CHECK：** `status IN ('pending', 'running', 'failed', 'completed')`。

### 3.7.4 `audit_logs` · 33 行 / 9 字段

一次通用业务操作及其必要的前后状态、原因。

| 字段 | 类型 | 当前列约束 / 默认值 | 含义 |
| --- | --- | --- | --- |
| `id` | INTEGER | PK | 记录的稳定标识 |
| `actor_id` | TEXT | 可空 | 审计操作主体标识，可保留历史文本 |
| `action` | TEXT | NN | 操作名称 |
| `entity_type` | TEXT | NN | 被操作对象类别 |
| `entity_id` | TEXT | NN | 被操作对象标识 |
| `before_data` | TEXT | 可空 | 操作前必要状态 JSON |
| `after_data` | TEXT | 可空 | 操作后必要状态 JSON |
| `reason` | TEXT | 可空 | 变更或操作原因 |
| `created_at` | TEXT | NN | 创建时间 |

**外键：** 无显式数据库外键。

**其他索引：** 无；主键索引不重复列出。

### 3.7.5 `schema_migrations` · 32 行 / 2 字段

一项已完成的数据库迁移标记。

| 字段 | 类型 | 当前列约束 / 默认值 | 含义 |
| --- | --- | --- | --- |
| `id` | TEXT | PK | 稳定迁移标识，不是业务实体 ID |
| `applied_at` | TEXT | NN | 迁移完成时间 |

**外键：** 无显式数据库外键。

**其他索引：** 无；主键索引不重复列出。

**说明：** 不能用记录条数证明所有结构完全一致；有些列由其他初始化函数补齐。

## 4. 可以结合、复用与必须保留的部分

| 范围 | 推荐处理 | 依据与边界 |
| --- | --- | --- |
| 学生 / 教师登录 | 保留两类账号和会话表，复用密码、令牌、过期清理等服务 | 两类账号有不同业务属性；不要为了减表数制造大量空字段，或把现有真实外键改成通用 `role + id` |
| 各类文件 | 复用 OSS 上传、下载、校验、清理组件；保留用途表 | 学生原件、流程资源、教师个人文件、批改稿具有不同权限和生命周期；现阶段不新增万能文件表 |
| 人工反馈上下文 | 合入正式反馈表 | 一对一扩展只有提交和步骤，适合可空列；详见终案 |
| 上传文件 / 下载记录中的学生 ID | 删除重复存储 | 节点实例已唯一绑定学生，统一沿节点 → 流程实例鉴权 |
| 文档生成与 OA | 继续复用 `flows`、`flow_versions`、`audit_logs` 和 OSS | 不重建导入任务、候选内容、原文附件或导入事件的平行表 |
| 流程定义与版本 | 保持两表 | 一个可编辑、一个保留版本，职责和生命周期不同 |
| 学生草稿与提交 | 保持两表 | 草稿覆盖更新，提交保留历史；不能合成单行并反复覆盖 |
| 审核运行与审核任务 | 保持两表 | `audit_runs` 管理整个顺序步骤；`audit_jobs` 管理可重试、可领取的执行任务 |
| 通知与审计 | 复用事件构造，保持 `bot_outbox` 与 `audit_logs` 独立 | Outbox 需要租约、重试、幂等和死信，审计日志没有这些语义 |
| 短期表达 / 长期互动画像 / 变化依据 | 保持状态、画像、反思和事件的边界 | 状态回答“现在怎样表达”，画像回答“长期怎样互动”，反思回答“为何改变” |
| 在线感知与进度汇总 | 复用现有名册、实例、节点、最近活动查询 | 不因为展示实时汇总再增加状态快照、预测、风险或刷新游标表 |
| 通知升级预留字段 | 删除 `escalation_policy_json` | 当前只有存储和回传，没有执行消费方；不把没有实现的能力保存在最终结构里 |

### 4.1 看似重复、实际有用途的字段

| 字段或组合 | 保留原因 |
| --- | --- |
| `flows.status` / `authoring_status` | OA 生命周期与文档生成审核子流程是两种状态 |
| `authoring_request_key` / `authoring_request_hash` | 前者识别重试，后者防同一个键提交不同内容 |
| `authoring_version` / `authoring_approved_hash` | 前者防旧页面并发覆盖，后者锁定已审核内容；改动后需重新审核 |
| `authoring_reviewed_by/at` / `authoring_published_version_id` | 记录责任人与本次生成结果的发布落点，不能用最新任意版本替代 |
| `node_submissions.attempt_no` / `idempotency_key` | 提交轮次与网络重试是不同维度 |
| `audit_jobs` 中脚本、策略、有效参数哈希与快照 | 用于执行一致性、热更新取消和历史追溯，不以当前设置覆盖 |
| 审核任务 `flow_id/node_key/node_instance_id` | 兼用于入队定位、按节点或策略检索和取消；此轮不在未重写任务调度前连带删除 |
| `sha256` / `etag` | 前者为内容哈希，后者是 OSS 对象标识，不能假设 ETag 永远等于内容哈希 |
| 反馈 `flow_instance_id/node_key` / 原节点标识 | 发布修订可能替换节点，历史反馈仍须按存活流程实例授权、定位 |
| 反馈文件 `source_name` / `original_name` | 分别是学生原件当时名称、教师上传批改件名称 |
| 下载记录 `asset_kind='template'` | 参与复合外键，保证引用资源确实为模板；删除会削弱约束 |
| 对话 `seq` / UUID `id` | 前者用于单调增量窗口，后者用于稳定证据引用与反思幂等 |
| `student_reflections.profile_before_json/profile_after_json` | 保存画像变化的历史依据，不能替换成仅指向当前画像 |
| Outbox `attempts/max_attempts/lease_owner/lease_until` | 各自负责重试上限、并发领取、超时回收 |

## 5. 当前值得修正的结构问题

1. **数据库路径依赖工作目录。** 两份同名数据库已有迁移差异。部署应将 `DATABASE_PATH` 解析为固定绝对路径，并在启动日志打印脱敏后的路径；结构核对按实际打开的库进行。
2. **流程所属教师缺真实约束。** `flows.owner_id` 是 TEXT，仍保留 `teacher-local` 旧默认值；目标改为整数教师外键。迁移须先解析现有值，无法映射时中止，不自动归给管理员。
3. **两处学生归属重复且缺一致性约束。** 上传文件和下载事件既保存节点又保存学生，可能互相矛盾；应删除重复列并统一关联鉴权。
4. **反馈上下文被拆成一对一表。** 可以直接合并，但需要保留“没有上下文”的合法反馈。
5. **部分账号是应用层多态关联。** Bot、短信、找回密码使用角色和账号 ID；保留现有表边界时必须统一做角色白名单、账号存在与状态检查，并在注销时显式处理，不能声称数据库外键已覆盖。若未来决定统一账号体系，应单独设计，不夹带在这次最小精简里。
6. **部分历史引用不能套普通级联删除。** 人工反馈、材料快照、历史操作人应有明确保留策略；尤其不能因节点修订或教师账号删除丢失已发布反馈依据。
7. **JSON 和非 INTEGER 主键的约束有缺口。** 新建或重建表时显式非空主键，并按字段要求加 `json_valid` 与对象/数组类型校验；资源 ID、节点键的业务引用仍需应用验证。
8. **清理策略须与生命周期对应。** 过期会话、SSO、nonce、绑定码、短信流程、对话原话、成功任务和死信采用各自保留期限；长期记忆、正式提交、反馈、审计不能用同一条按时间删除策略处理。
9. **通知升级策略只有存储契约。** `escalation_policy_json` 被 API 写入和回传，但投递检查未消费；最终删除，未来有明确可执行规则时再设计。`student_memory.consent_scope` 则保留为已有记忆用途标签，当前不是读取权限过滤条件。

这些是结构与实现审计结论，不代表已观察到数据损坏。清理空表或删除有效的幂等、审计、安全字段不在推荐方案内。

## 6. 最终推荐：49 表、434 字段

这是一版保留当前已执行功能边界、可逐步迁移的最小方案。**表数减少 1，字段净减少 4；不增加新表或预留业务字段。** 本节是设计目标，并未执行迁移。

### 6.1 明确的变更清单

| 当前对象 | 最终对象 / 调整 | 表数变化 | 字段数变化 |
| --- | --- | ---: | ---: |
| `audit_manual_feedback_context` + `audit_manual_feedback` | 删除上下文表，把可空 `submission_id`、`step_index` 合入反馈主表 | -1 | -1 |
| `student_uploaded_files.student_account_id` | 删除；通过节点归属获取学生 | 0 | -1 |
| `node_template_download_events.student_account_id` | 删除；通过节点归属获取学生 | 0 | -1 |
| `notification_preferences.escalation_policy_json` | 删除；当前没有通知升级执行方 | 0 | -1 |
| `flows.owner_id TEXT` | 改名 `owner_teacher_id INTEGER`，加真实教师外键，去掉 `teacher-local` 默认值 | 0 | 0 |
| `wecom_identity_bindings` | 改名 `bot_identity_bindings`，`corp_id` → `channel_id`，`wecom_user_id` → `platform_user_id` | 0 | 0 |
| 其他 43 张表 | 保持字段集合；按上述原则复用服务、补必要约束 | 0 | 0 |
| **合计** | **50 → 49 表；438 → 434 字段** | **-1** | **-4** |

“其他 43 张”不含被删除的上下文表及另外 6 张改动表。改名不增加字段；Bot 对外旧接口、签名版本和旧字段名称需要兼容映射，不能直接破坏微信或 QQ 接入。

### 6.2 三张业务表的最终结构

以下 SQL 展示最终结构，供评审和实施使用，**不是可以在现库直接执行的在线迁移脚本**。其余列的业务含义仍以第 3 节为准。

```sql
CREATE TABLE audit_manual_feedback (
    id TEXT NOT NULL PRIMARY KEY,
    flow_instance_id TEXT NOT NULL
        REFERENCES flow_instances(id) ON DELETE CASCADE,
    node_instance_id TEXT NOT NULL,
    node_key TEXT NOT NULL,
    evidence_hash TEXT NOT NULL,
    revision INTEGER NOT NULL,
    files_json TEXT NOT NULL CHECK (
        json_valid(files_json) AND json_type(files_json) = 'array'
    ),
    remark TEXT NOT NULL,
    created_at TEXT NOT NULL,
    submission_id TEXT REFERENCES node_submissions(id) ON DELETE RESTRICT,
    step_index INTEGER,
    UNIQUE (node_instance_id, revision),
    CHECK (
        (submission_id IS NULL AND step_index IS NULL)
        OR
        (submission_id IS NOT NULL AND step_index IS NOT NULL AND step_index >= 0)
    )
);
CREATE INDEX idx_audit_manual_feedback_node
    ON audit_manual_feedback(flow_instance_id, node_key);
CREATE INDEX idx_audit_manual_feedback_submission
    ON audit_manual_feedback(submission_id);

CREATE TABLE student_uploaded_files (
    id TEXT NOT NULL PRIMARY KEY,
    node_instance_id TEXT NOT NULL
        REFERENCES node_instances(id) ON DELETE CASCADE,
    submission_id TEXT REFERENCES node_submissions(id) ON DELETE SET NULL,
    storage_key TEXT NOT NULL UNIQUE,
    original_name TEXT NOT NULL,
    content_type TEXT NOT NULL,
    size_bytes INTEGER NOT NULL CHECK (size_bytes >= 0),
    sha256 TEXT NOT NULL,
    etag TEXT NOT NULL,
    page_count INTEGER NOT NULL DEFAULT 1 CHECK (page_count > 0),
    display_order INTEGER NOT NULL DEFAULT 0 CHECK (display_order >= 0),
    created_at TEXT NOT NULL
);
CREATE INDEX idx_uploaded_files_node
    ON student_uploaded_files(node_instance_id);
CREATE INDEX idx_uploaded_files_submission
    ON student_uploaded_files(submission_id);

CREATE TABLE node_template_download_events (
    node_instance_id TEXT NOT NULL
        REFERENCES node_instances(id) ON DELETE CASCADE,
    template_asset_id TEXT NOT NULL,
    asset_kind TEXT NOT NULL DEFAULT 'template' CHECK (asset_kind = 'template'),
    downloaded_at TEXT NOT NULL,
    PRIMARY KEY (node_instance_id, template_asset_id),
    FOREIGN KEY (template_asset_id, asset_kind)
        REFERENCES flow_assets(id, asset_kind) ON DELETE RESTRICT
);
```

反馈上下文删除行为须明确：**现状**发布修订会先把旧提交及反馈快照写入 `audit_logs`，再删除旧提交和节点；上下文随提交删除，正式反馈主记录保留。**目标**用 `RESTRICT` 防止未处理上下文就删除提交，同时保留既有修订语义：

- 发布修订：先保存现有审计快照，再按即将删除的提交 ID，将反馈的 `submission_id`、`step_index` 同时置空，最后删除旧提交和节点；反馈正文、证据指纹、历史节点键和批改文件继续保留。
- 整个流程、账号或预览资源清理：需要删除反馈的场景，先显式删除对应反馈主记录，再删除提交和节点；不能等待更后面的流程实例级联来解除 `RESTRICT`。
- 普通单条提交删除：未执行上述历史处理时由外键拒绝，避免遗漏生命周期处理。

这要求同步更新 `workflows._audit_and_remove_node`、完整流程删除、预览清理和账号注销入口；仅修改 DDL 会阻断现有修订流程。

`audit_manual_feedback.node_instance_id` 仍保存发布时的历史标识，本方案不新增到当前节点的级联外键；授权仍使用存活的 `flow_instance_id`。合并的 `submission_id/step_index` 保持同空或同非空，适用于没有单一审核步骤上下文的反馈。

删除学生冗余列后的唯一归属链为：

```text
student_uploaded_files.node_instance_id ─┐
                                      ├→ node_instances.flow_instance_id
node_template_download_events         ─┘      → flow_instances.student_account_id
```

例如下载原件时，按以下关联核验归属，并继续执行原有流程名册、提交可见性等检查：

```sql
SELECT f.*
FROM student_uploaded_files AS f
JOIN node_instances AS n ON n.id = f.node_instance_id
JOIN flow_instances AS i ON i.id = n.flow_instance_id
WHERE f.id = :file_id
  AND i.student_account_id = :student_id;
```

这不是去掉学生权限过滤，而是将过滤依据集中到唯一的归属来源。`submission_id` 非空时，还必须验证其 `node_instance_id` 与文件节点一致。

### 6.3 流程所有权与 Bot 命名规范

流程所有权目标列：

```sql
owner_teacher_id INTEGER NOT NULL
    REFERENCES teacher_accounts(id) ON DELETE RESTRICT
```

同时把 `idx_flows_authoring_request` 的前缀从 `owner_id` 改为 `owner_teacher_id`，保留其 `WHERE authoring_request_key IS NOT NULL` 条件；所有权限查询、分组归属检查、导入幂等、导出和注销路径一并更新。禁止保留旧所有者列和新列双写。

Bot 绑定目标结构：

```sql
CREATE TABLE bot_identity_bindings (
    id TEXT NOT NULL PRIMARY KEY,
    channel_id TEXT NOT NULL,
    platform TEXT NOT NULL,
    platform_user_id TEXT NOT NULL,
    account_role TEXT NOT NULL CHECK (account_role IN ('student', 'teacher')),
    account_id INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'revoked')),
    bound_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    UNIQUE (channel_id, platform, platform_user_id)
);
CREATE INDEX idx_bot_bindings_account
    ON bot_identity_bindings(account_role, account_id, status);
```

这里保留现有多态账号契约，不假装 `account_id` 已有真实外键，也不新增 `account_subjects` 中间表。绑定、SSO、通知和注销通过同一个账号解析函数校验角色、账号存在、状态和渠道。已有 SSO、对话、反思的 `binding_id` 外键全部指向改名后的表。

### 6.4 最终 49 张表一览

`notification_preferences` 保留当前字典中除 `escalation_policy_json` 外的 10 个字段，主键和学生外键不变。迁移前如发现非空升级策略，先写入既有审计记录留存，再删除列；API 兼容期可返回固定空对象，非空输入明确返回“不支持通知升级策略”，不继续静默保存。此字段不是当前通知开关、免打扰或频率控制的执行依据。

| 分组 | 最终表名 | 表数 |
| --- | --- | ---: |
| 账号、登录与准入 | `student_accounts`、`teacher_accounts`、`student_sessions`、`teacher_sessions`、`teacher_invitations`、`registration_allowlist`、`sms_challenges`、`password_recoveries`、`teacher_review_remarks` | 9 |
| 流程定义、版本与资源 | `flows`、`flow_groups`、`flow_versions`、`flow_roster_entries`、`flow_assets` | 5 |
| 流程执行与学生材料 | `flow_instances`、`flow_preview_sessions`、`node_instances`、`node_drafts`、`node_submissions`、`student_uploaded_files`、`node_deadline_overrides`、`node_redo_dependencies`、`node_template_download_events` | 9 |
| 审核、模型与脚本 | `audit_runs`、`audit_jobs`、`audit_manual_reviews`、`audit_manual_feedback`、`audit_manual_feedback_drafts`、`audit_manual_feedback_files`、`audit_model_cards`、`audit_script_runtime_states` | 8 |
| 机器人身份与消息投递 | `bot_identity_bindings`、`bot_bind_codes`、`bot_sso_tokens`、`bot_request_nonces`、`bot_action_idempotency`、`bot_outbox` | 6 |
| 学生记忆、互动风格与通知偏好 | `student_memory`、`student_affect_state`、`personality_events`、`student_interaction_profiles`、`student_companion_turns`、`student_reflections`、`notification_preferences` | 7 |
| 文件、异步任务与基础设施 | `teacher_drive_files`、`material_export_jobs`、`user_deletion_jobs`、`audit_logs`、`schema_migrations` | 5 |
| **合计** | 不额外增加导入、成绩、在线、风险或文件副本表 | **49** |

### 6.5 迁移实施顺序与验收条件

1. 确认服务实际打开的绝对数据库路径；对 SQLite 进行一致性备份，保留匹配的代码版本、配置和 OSS 对象。WAL 模式下不能只复制一个可能仍在写入的 `.db` 文件。
2. 核对两处待删学生 ID 与节点所属学生完全一致；核对所有 `owner_id` 可映射到真实教师；核对反馈上下文没有孤儿或非法步骤。发现冲突时先修复，不静默丢弃。
3. 修改仓储与鉴权查询，统一学生归属链和账号解析；更新所有者字段、绑定表名及兼容映射。保留原有名册、预览、历史反馈可见性校验。
4. 通过受控迁移重建受影响表、回填反馈上下文、恢复索引与外键；删除旧表、旧列和双写逻辑。新增稳定迁移标记，不以人工改库代替迁移。
5. 完成结构检查：49 表 / 434 字段；迁移前后正式反馈、提交、文件引用与预览定位完整；`quick_check` 通过；`foreign_key_check` 无异常；JSON 内资源、节点和步骤另做业务校验。
6. 验证学生与教师登录、原件上传下载、主模板下载、跨学生越权拒绝、流程发布修订、反馈发布及历史下载、账号注销、SSO、微信与 QQ 绑定、通知重试、自动记忆与反思。通过后再清理旧备份之外的临时产物。

本次仅完成文档与只读核验，上述迁移及功能验收尚未执行。最终方案的取舍是：**只保存一份当前事实；提交、版本、证据和批准内容按各自时点留存；能共用的能力复用服务，确实同一实体的一对一扩展才合并。**

## 7. 主要源码依据

| 范围 | 核对入口 |
| --- | --- |
| 基础表、启动迁移、连接设置、生成元数据压缩 | [core/database.py](../backend/app/core/database.py) |
| 自动审核统一结构与索引 | [core/audit_migration.py](../backend/app/core/audit_migration.py) |
| 资源表合并、版本直接引用 | [core/flow_consolidation.py](../backend/app/core/flow_consolidation.py)、[core/flow_asset_reference_migration.py](../backend/app/core/flow_asset_reference_migration.py) |
| 文档生成直接复用 OA、审核指纹、暂存幂等 | [repositories/flow_imports.py](../backend/app/repositories/flow_imports.py) |
| 发布修订、学生运行和历史节点 | [repositories/workflows.py](../backend/app/repositories/workflows.py)、[repositories/flow_instances.py](../backend/app/repositories/flow_instances.py) |
| 反馈上下文与历史附件授权 | [repositories/manual_feedback.py](../backend/app/repositories/manual_feedback.py)，尤其上下文写入和 `feedback_download` |
| 文件归属与下载鉴权 | [repositories/flow_files.py](../backend/app/repositories/flow_files.py)、[repositories/flow_templates.py](../backend/app/repositories/flow_templates.py) |
| 短信、找回与账号密码指纹 | [services/sms_recovery.py](../backend/app/services/sms_recovery.py) |
| Bot 平台身份、绑定和 SSO | [services/bot_request_auth.py](../backend/app/services/bot_request_auth.py)、[services/bot_integration.py](../backend/app/services/bot_integration.py) |
| 通知幂等、领取、重试和死信 | [repositories/bot_outbox.py](../backend/app/repositories/bot_outbox.py) |
| 自动提取、反思和互动画像 | [core/student_reflection_migration.py](../backend/app/core/student_reflection_migration.py)、[repositories/student_reflection.py](../backend/app/repositories/student_reflection.py) |
| 记忆与表达状态 | [repositories/student_companion.py](../backend/app/repositories/student_companion.py) |
| 当前答案与实时成绩 | [repositories/answer_sheet_keys.py](../backend/app/repositories/answer_sheet_keys.py)、[repositories/answer_sheet_grades.py](../backend/app/repositories/answer_sheet_grades.py) |
| 删除后的 OSS 清理 | [repositories/user_deletion.py](../backend/app/repositories/user_deletion.py)、[services/user_deletion_worker.py](../backend/app/services/user_deletion_worker.py) |
| 默认路径与实际启动目录 | [core/config.py](../backend/app/core/config.py)、[deploy/run_dev.sh](../deploy/run_dev.sh) |
