# Moyin 统一用户改造实施规格

> 2026-12-30 更新：管理身份收敛为“管理员”，旧角色/凭据名称仅作兼容。当前补齐范围、未完收尾和去重状态见[主跟进表](unified-admin-bot-followup-2026-12-30.md)，不得据本文历史规划判断现已全部实现。


> 2026-12-25 强约束更新：全系统只使用统一用户；旧凭据来源仅为内部兼容细节，不得决定功能、权限或个人记忆资格。本文历史批次和测试组合不代表当前整体交付状态。当前缺口、优先级及验收标准以[全系统评估](unified-user-system-audit-2026-12-25.md)为准。

版本 v1.0，状态为可进入分批编码。本文是《统一用户、任务权限、个人记忆与个人云盘改动方案》的实施补充，字段、接口和批次以本文为准。

统一登录、系统管理员与企业微信的实施边界见[专项方案](unified-login-system-admin-wecom-design.md)。先兼容服务器旧账号和管理会话，再开启统一用户工作台及企微新能力。

## 1. 本轮交付与已确定决策

整体交付包含统一用户工作台、任意有效用户之间的任务收发、三档任务可见性、每人私有云盘，以及个人记忆的统一主体和任务事件。高级抽取、预填和一致性审核按后续批次逐项接入，但未接入前不得宣称全系统统一完成；基础身份、事件和来源权限随首批实现。

| 决策 | 确定内容 |
| --- | --- |
| 任务引擎 | 复用 `flows`、版本、分配、实例和节点，简单任务通过受限配置进入同一链路 |
| 身份 | 稳定 `userId`、`userGeneration`，旧凭据通过内部兼容映射接入；业务只使用统一用户，编号和组织属性不构成能力分层 |
| 账号物理结构 | 沿用现有两套凭据表，新增用户锚点字段，业务权限统一使用 UserContext |
| 扩展存储 | 用户目录、组织、会话映射和扩展作业由现有 JSON owner 管理，业务引用、分配和提交留在现有 SQLite 核心表 |
| 可见范围 | `private`、`organization`、`authenticated`，默认 `private` |
| 收件关系 | 显式分配决定执行资格，组织成员快照可批量生成分配 |
| 组织与并发 | 成员快照由 owner 原子冻结，任务写入由 SQLite 事务决定生效顺序 |
| 云盘 | 私有文件列表、上传、搜索、重命名、下载、删除、容量，以及任务文件选用和另存 |
| 云盘容量初值 | 每人 5 GiB，单文件 100 MiB，系统配置可调整 |
| 文件用于任务 | 复制为任务独立资产，正式发布或提交引用固定字节 |
| 记忆 | 统一用户解析器优先，原存储主体通过别名接入，个人事件按来源与用途处理 |
| 已有提交保护 | 旧节点按现有保护规则读取，新增任务显式声明提交结果的访问范围 |
| 实施对象 | 当前本地工作树，包括在途改动，实施时生成实际文件清单与基线摘要 |

腾讯文档的参考范围为个人创建资源、按资源授予访问资格的用户模式。任务分配、提交和记忆沿 Moyin 的业务契约实现。

## 2. 首要源码约束

### 2.1 现有提交保护必须进入新权限模型

`private_submission` 当前对 `form`、`file`、`answer_sheet` 返回 true。现有教师提交详情、材料库、节点进度和导出分别据此限制读取。任务发布者泛化后，这些校验仍需要通过统一策略执行。[提交保护规则](../backend/app/domain/memory_consistency.py)

新配置的节点字段为 `resultVisibility`。

| 字段值 | 发布者可读取的结果 | 接收者可读取的结果 |
| --- | --- | --- |
| 缺失 | 按旧 `private_submission` 与原有导出例外解析 | 按既有本人权限读取 |
| `receiver_only` | 通用整体办结状态，隐藏该节点内容和细节 | 本人提交、本人反馈和本人记忆来源 |
| `publisher_and_receiver` | 当前合法正式提交、允许的业务审核反馈和该节点进度 | 本人提交与反馈 |

处理顺序为本人执行访问、发布者管理访问、普通浏览访问。自发自收用户通过本人执行访问读取自己的私有结果。

一致性核对中的私人历史值、记忆原文、冲突依据、候选及本人确认细节属于接收者私有信息。发布者读取提交原文的授权只覆盖本次正式提交和允许展示的业务反馈。

已有 `answer_sheet` 成绩导出等例外按实际调用点单独登记，兼容入口沿用原授权。新接口分别检查 `submission.read`、`grade.read`、`audit.private.read`，将成绩与原始答案分别投影。

新建简单任务默认 `publisher_and_receiver`。发布页、收到任务页和提交按钮附近明确展示“发布者可查看本次提交”。提交回执记录对应版本和结果范围摘要。该字段在首次发布后固定，需调整时复制为新任务。历史配置缺失时，通过解析器保留原行为和原 config hash。

### 2.2 简单任务完成语义

当前 `compile_consistency` 会为部分表单、文件节点生成一致性审核。简单任务需要显式的 `completionPolicy=on_submit`，取值校验和执行规则一起实现。

- 仅新建的简单任务节点可使用 `on_submit`，节点类型为 `form`、`file` 或 `confirmation`。
- 简单任务根配置固定 `authoringMode=simple`，含一个办理节点，`edges=[]`。创建器经现有配置校验器入库。
- 正式提交前执行现有表单、文件、截止、依赖和幂等校验。成功后节点进入现有 `approved` 完成路径，推进实例完成。
- 提交回执同时记录 `acceptanceKind=self_submitted`。模型审核、人工审核与一致性核对使用各自明确的审核策略。
- `on_submit` 与审核脚本、人工审核步骤或强制一致性配置同时出现时，配置校验返回 `422 POLICY_CONFLICT`。
- 复杂流程以及缺失该字段的旧配置使用 `completionPolicy=engine`，进入原审核和状态机。

记忆抽取保留 `self_submitted` 证据等级。界面上的流程完成状态与事实可信程度分别保存，正式提交可形成本人陈述候选，OA 合格来源仍按既有用途和审核政策过滤。[提交运行逻辑](../backend/app/repositories/flow_instances.py)

## 3. 统一用户契约

### 3.1 UserContext

服务端生成以下结构，客户端传入的 userId 仅用于资源选择。

```json
{
  "userId": "u_8ce3a9f5e9024b20a591ff1c0f0f0a01",
  "userGeneration": "g_8ce3a9f5e9024b20a591ff1c0f0f0a02",
  "displayName": "示例用户",
  "accountStatus": "active",
  "credentialRef": {
    "accountType": "teacher",
    "accountId": 12,
    "accountGeneration": "legacy-created-at-digest"
  },
  "capabilities": [],
  "restrictedActions": [],
  "organizationRevision": 7
}
```

上例 ID 均为合成契约示例。`userId` 和 `userGeneration` 使用服务端生成的 UUID 标识。generation 在删除并重建账号时更新，资料变更只推进用户修订。

每个真实凭据一对一映射。v1 的凭据关联操作通过专用迁移管理，注册和日常登录按已映射关系执行。

### 3.2 JSON owner 记录

| 路径 | 字段及唯一性 |
| --- | --- |
| `users/{userId}` | generation、资料、status、revision、credentialRef、canonicalStorageSubject，用户 ID 唯一 |
| `userAliases/{accountType}/{accountId}/{accountGeneration}` | userId、generation、legacySubject、mappingRevision，别名一对一 |
| `userSessions/{tokenHash}` | userId、generation、credentialRef、credentialSessionRef、expiresAt |
| `organizations/{orgId}` | name、parentId、status、revision |
| `organizationMembers/{orgId}/{userId}` | generation、status、revision、source |
| `userOrganizations/{userId}/{orgId}` | 有效成员的反向索引，和成员记录在同一 owner 事务更新 |
| `control/organizationRevision` | 每次组织、父子树或成员变更递增 |
| `recipientSnapshots/{snapshotId}` | actor、taskId、目标列表、组织修订、摘要、expiresAt、状态 |
| `organizationOperations/{operationId}` | 管理操作的请求摘要、结果和过期时间，用于幂等重试 |
| `unifiedMigrations/{planId}` | manifestHash、阶段回执、原/新引用摘要和对账结果 |

上述记录通过已有 `@command` 入口事务读写。账号状态和删除代次在 SQLite 凭据行校验，JSON 用户目录只接受与该代次对应的引用。[owner 命令入口](../backend/app/core/extension_state.py)

### 3.3 旧账号锚点

在 `student_accounts`、`teacher_accounts` 追加 nullable 的 `user_id TEXT`、`user_generation TEXT`。真实账号完成回填后要求两者齐备，预览账号保留内部身份标识。

账号绑定流程为 SQL 创建凭据、owner 幂等生成别名、SQL 条件回填锚点。回填以原账号创建代次为条件，冲突进入人工核查清单。首次注册发生中断时，下次登录或迁移重试恢复同一映射。

新用户 API 需要 owner 身份解析可用，失败返回 `503 IDENTITY_UNAVAILABLE`。使用旧入口的已迁移账号也通过同一个用户映射器获取业务主体。

### 3.4 当前会话

新增 `moyin_user_session` Cookie，使用既有 token 生成、哈希存储及 Cookie 安全设置。有效期最多 14 天，并受对应旧凭据 session 的撤销和有效期约束。

`POST /api/auth/user-session` 通过当前有效旧会话选择账号。只有一个旧主体时自动选择，多个主体时返回 `409 ACCOUNT_SELECTION_REQUIRED` 和最小账号候选，用户选定后签发新会话。新登录成功同时建立统一会话。

新接口只从统一会话解析 UserContext。旧接口根据原会话找到同一主体。登录切换和退出使相关 UI 请求失效，清理按用户缓存的敏感视图；资源响应使用 `Cache-Control: no-store`。

强制改密、手机号绑定和初始凭据门槛沿用原账号规则，统一上下文返回允许的账户修复动作。每次受保护写入都在 SQL 事务中复核凭据状态、创建代次与用户锚点。

## 4. 权限判定与投影

### 4.1 服务端授权函数

新增 `domain/task_access.py` 表达纯判定规则，在 `repositories/task_access.py` 加载同一 SQL 快照中的任务、分配、版本和节点策略。现有教师、学生仓储逐批改为调用该入口。

固定动作集为 `task.read`、`task.edit`、`task.publish`、`task.assign`、`task.execute`、`submission.read`、`submission.export`、`grade.read`、`audit.private.read`、`drive.read`、`drive.write`、`memory.read`。

| 动作 | 确定的授权依据 |
| --- | --- |
| `task.read` | 发布者，或有效接收者，或已发布任务的三档可见性匹配 |
| `task.edit/publish/assign` | 当前用户是该任务发布者，凭据有效，任务状态允许 |
| `task.execute` | 当前用户有有效分配，版本有效，节点可执行 |
| `submission.read/export` | 本人执行，或发布者且对应节点授权管理读取 |
| `grade.read` | 本人成绩，或现有明确允许的任务成绩导出路径 |
| `audit.private.read` | 本次执行对应用户及内部明确用途作业 |
| `drive.read/write` | 文件所有者与当前用户及代次相同，状态允许 |
| `memory.read` | 记忆所有者与当前用户及代次相同，再按来源、用途及权限修订过滤 |

平台账号管理 capability 控制账户管理动作。任务业务读取通过上述资源授权。

### 4.2 响应投影

任务详情先形成 `viewer`、`receiver`、`publisher` 或 `publisher_receiver` 关系，再按动作集返回字段。

- viewer 返回已发布标题、说明、发布附件和展示用发布者姓名。
- receiver 额外返回本人 assignment、instance、办理配置与本人结果入口。
- publisher 额外返回编辑、范围、分配、允许的结果管理入口。
- 版本中的私有答案、评分密钥、记忆变量源值、生成稿和内部作者元数据通过既有 `public_config` 等投影剥离。
- 普通浏览返回已发布配置。发布者的草稿通过明确的编辑接口读取。

私有资源查无或无权统一返回 `404 RESOURCE_NOT_FOUND`。明确可见任务内的动作资格不足返回 `403 ACTION_FORBIDDEN`。

### 4.3 三档范围

`authenticated` 表示当前部署内所有已登录有效用户。`organization` 的 `organizationIds` 最多 100 项，选择时默认本级，通过 `includeDescendants` 明确包含子组织。`private` 限发布者与有效接收者。

草稿仅发布者可见。有效接收分配可以覆盖组织浏览限制。发布者修改组织范围时必须具有选择相应组织的资格，所属组织及持有 `organization.manage` 的管理用户可选择相应组织。

仅可浏览的用户下载发布附件，使用 `task.read` 校验。提交文件下载、预览、导出、另存以及助手读取都使用 `submission.read` 校验和节点结果策略。

## 5. 分配、组织与并发顺序

### 5.1 分配数据

保留 `flow_roster_entries.id` 为公开 `assignmentId`。原生用户分配填 `receiver_user_id` 和 generation，旧学号、姓名为迁移兼容字段。

新增 `binding_state=bound|pending_registration|preview`。业务状态继续使用 `active|revoked`，`assignment_revision` 初值 1，追加、撤销、恢复均单调递增。已绑定分配以 `(flow_id, receiver_user_id, receiver_user_generation)` 唯一。

未注册名单以 `(flow_id, student_no)` 在 `pending_registration` 状态唯一。绑定通过精确编号和姓名完成，若已存在同一用户分配则归并来源并记录回执。绑定前撤销的名单继续保持 revoked。

### 5.2 组织成员快照

组织选择先生成预览，最大 100 个组织、去重后最多 5000 人。预览固定组织修订、所选本级/下级范围、人数及人员摘要，5 分钟过期。

确认请求携带 previewRef、摘要、当前任务 ACL/分配修订。owner 在单个命令中检查 actor 当前用户、组织选择资格和组织修订，生成已冻结的 `recipientSnapshotRef`。该步骤是成员选择的确定时点，60 秒内可提交对应 SQL 操作。

后续组织成员变化由新的 organizationRevision 表示。本次按已冻结成员生成显式分配，接收名单在提交前向用户展示对应快照时间。受冻结影响的账号若已停用或代次变化，SQL 提交整批返回冲突并重新预览。

快照绑定 actor、taskId、operationId 和请求摘要。重复提交同一操作只产生一批分配。冻结后 SQL 失败可以在有效期内重试原操作；快照过期返回 `409 RECIPIENT_SNAPSHOT_EXPIRED`。

### 5.3 写入与撤权的确定顺序

任务编辑、分配、撤销、提交和最终结果登记使用已有 SQLite `BEGIN IMMEDIATE`，事务内加载发布者/接收者、用户凭据锚点、预期修订及版本。相互竞争的写入以 SQL 提交顺序生效。

组织权限负责浏览和成员选择，执行资格由已经固化的分配决定。组织成员退出影响后续浏览和新的成员选择，已有显式分配由任务撤销管理。

组织浏览在返回内容前复核 owner 的 organizationRevision。成员快照发生变化时重新判权，最多重试一次，持续变化返回 `409 AUTHORIZATION_CHANGED`。分页游标绑定用户代次、任务目录修订和组织修订，变化后重新开始查询。

组织维护、范围设置和基于组织权限的任务附件另存通过同一应用内文件锁协调。持锁的宿主先从 owner 读取成员状态，再进入 SQL 写事务。OSS 复制在锁外执行，最终登记前重新取得锁并复核来源。组织下发以 owner 确认时冻结的名单为准，SQL 再检查账号代次与状态。

API 使用显式授权快照。一次读取线性化在最终校验的修订点，已返回的字节进入客户端生命周期。后台长作业在读取来源前和最终登记前复核同一资源授权与分配修订。

### 5.4 特殊状态

| 场景 | 实施规则 |
| --- | --- |
| 未打开任务 | 分配已生效即进入收到列表，实例首次 enter 时创建 |
| 重复 enter | 同一有效版本和用户只返回一个实例 |
| 撤销分配 | active 改 revoked，revision 递增，旧后台 scope 失效 |
| 恢复分配 | 恢复原记录及有效进度，revision 递增，新 scope 继续办理 |
| 新一轮收集 | 复制任务或使用已有版本修订契约，记录本轮来源 |
| 发布后新增接收者 | 使用当前有效版本，生成新收到事件 |
| 截止时间 | 沿用现有时区解析和节点截止校验，展示时间使用客户端时区 |
| 归档 | 收到/管理的历史只读，编辑、分配与新提交返回冲突 |
| 撤回 | 任务转 archived，附加 `closure_reason=withdrawn`，后续执行和普通浏览关闭；双方历史最小记录可追溯 |
| 删除 | 通过既有删除计划核对关联对象和结果，资源进入删除流程 |

## 6. SQLite 字段与约束清单

### 6.1 通用字段规范

用户引用均为两个字段，例如 `receiver_user_id TEXT`、`receiver_user_generation TEXT`。旧字段保留实际旧凭据引用，对超出原师生类型的新记录为空。通用仓储优先读取规范引用，旧记录通过迁移适配器映射。

普通核心记录要求规范用户引用齐备。预览记录具有明确 preview 标记，通过内部身份路径读取。JSON 目录中的用户引用由宿主执行存在性与代次核验，核心表之间继续使用现有 SQL 外键。

SQLite 迁移集中在 `core/database.py`。实际业务表重建沿用原完整 schema 增量变换，保留在途新增字段、CHECK、索引、外键和触发器。下表给出本轮必须实现的字段和约束。

| 表 | 规范字段及约束 | 旧字段处理 |
| --- | --- | --- |
| `student_accounts/teacher_accounts` | `user_id`、`user_generation`，各表 partial unique(user_id,user_generation) | 登录凭据继续使用原主键 |
| `flows` | publisher 用户对、`visibility`、`visibility_org_ids_json`、`include_descendants`、`acl_revision`、`recipient_revision`、`draft_revision`、`closure_reason` | `owner_id` 仅兼容真实旧教师来源 |
| `unified_task_catalog` | 固定单行，`revision` 在简单任务新增、修改或删除时由触发器递增，列表游标引用该修订 | 无 |
| `unified_memory_event_delivery` | `audit_id` 主键并级联引用 `audit_logs.id`，按归属用户和代次索引。空 `session_ref` 待同步，`retry_at`、`attempts` 记录重试。owner 落盘后登记 `session_ref` | 从已提交的 schemaVersion 2 审计事件回填 |
| `flow_versions` | published_by 用户对 | `published_by` 保留历史值，写入兼容来源 |
| `flow_roster_entries` | receiver 用户对、binding_state、assignment_revision、`received_at`、`source_json` | student_no/name 可空，旧 unique 改为条件唯一 |
| `flow_instances` | receiver 用户对、`assignment_id REFERENCES flow_roster_entries(id)` | student_account_id 改为 nullable，唯一键切为版本+规范用户 |
| `flow_groups` | owner 用户对，唯一键 owner+name | owner_teacher_id 改 nullable |
| `flow_assets` | created_by 用户对、`source_drive_file_id`、`source_drive_revision` | created_by 教师外键改 nullable |
| `teacher_drive_files` | owner 用户对、`status`、`operation_id`、`request_hash`、`sha256`、`etag`、`revision`、`source_json`、`updated_at`、`lease_until` | owner_teacher_id 改 nullable，原 storage_key 保留 |
| `student_uploaded_files` | uploaded_by 用户对、源云盘引用、版本、操作 ID | student_account_id 改 nullable |
| `node_template_download_events` | receiver 用户对 | student_account_id 改 nullable |
| `material_export_jobs` | requested_by 用户对、`scope_json`、`acl_revision` | teacher_id 改 nullable，活动索引使用规范请求人 |
| `teacher_review_remarks` | owner 用户对，唯一键 owner+default_index | teacher_id 改 nullable |
| `audit_manual_reviews` | reviewed_by 用户对 | teacher_id 改 nullable，界面取规范姓名 |
| `audit_model_cards` | owner 用户对及使用范围 | 当前迁移生成的 owner_teacher_id 保留 nullable |
| `audit_script_runtime_states` | updated_by 用户对 | updated_by 教师引用改 nullable |
| `node_deadline_overrides` | created_by 用户对 | created_by 文本保留历史 |
| `memory_prefill_jobs` | subject 用户对、`scope_json`，唯一 node+subject+attempt | student_account_id 改 nullable |
| `memory_fill_operations/memory_fill_apply_jobs` | subject 用户对，操作唯一键使用规范用户 | student_account_id 改 nullable |
| `memory_flow_event_outbox` | subject 用户对、任务/分配引用、事件 schemaVersion | student_account_id、node_instance_id、flow_instance_id 按事件 schema 可空 |
| `student_memory_graph_revisions` | user 用户对为主键，graph/privacy 修订沿用 | student_account_id 保留 nullable 映射 |
| `student_memory_graph_dirty` | user 用户对为主键，dirty 修订与来源 | student_account_id 保留 nullable 映射 |
| `flows.authoring_reviewed_by` | authoring_reviewed_by 用户对 | 原教师外键改 nullable |
| `audit_logs` | 新记录增加结构化 actor 用户及操作 scope 于 after_data | 历史 actor_id 与日志保留可追溯值 |

`node_submissions` 增加 `acceptance_kind TEXT`，取 `self_submitted|business_approved|legacy`；以及 `result_disclosure_json` 保存本次版本、结果范围和展示修订。旧记录默认 legacy，通过原审核链计算资格。

### 6.2 索引契约

索引名在实施代码中统一声明，索引内容固定如下。

```sql
CREATE UNIQUE INDEX idx_assignment_user
ON flow_roster_entries(flow_id, receiver_user_id, receiver_user_generation)
WHERE binding_state = 'bound';

CREATE UNIQUE INDEX idx_assignment_pending
ON flow_roster_entries(flow_id, student_no)
WHERE binding_state = 'pending_registration';

CREATE UNIQUE INDEX idx_instance_receiver
ON flow_instances(flow_version_id, receiver_user_id, receiver_user_generation)
WHERE receiver_user_id IS NOT NULL;

CREATE INDEX idx_received_tasks
ON flow_roster_entries(receiver_user_id, receiver_user_generation, status, received_at, id);

CREATE INDEX idx_published_tasks
ON flows(publisher_user_id, publisher_user_generation, status, created_at, id);

CREATE INDEX idx_visible_tasks
ON flows(status, visibility, created_at, id);

CREATE UNIQUE INDEX idx_drive_operation
ON teacher_drive_files(owner_user_id, owner_user_generation, operation_id)
WHERE operation_id IS NOT NULL;

CREATE UNIQUE INDEX idx_unified_operation
ON audit_logs(entity_id)
WHERE action = 'unified_operation_committed' AND entity_type = 'user_operation';
```

其余 owner、图谱、预填唯一键按相应字段表替换为用户对。旧约束清理必须与新约束安装同一迁移完成。

### 6.3 图谱触发器与预览

`memory_graph_*` 触发器逐个迁移到规范用户对，包括账号变化、submission 增删改、node eligibility、instance 增改删、版本、任务、roster、outbox 和上传文件变化。教师账号更新与学生账号更新都推进相应 privacy fence。

owner 中判断 `subjects/student:` 的写入失效逻辑改为经过主体解析器确定用户，保留旧物理前缀的有效修订通知。

预览继续使用既有隔离实例和到期清理，`flow_preview_sessions` 增加 owner 用户对和唯一 owner 索引，旧 teacher_account_id 改 nullable，preview 学生仅作为内部运行兼容身份。`student_accounts` 预览行增加 preview_owner 用户对以支持学生创建者预览。

预览产生的 instance 显式标记 `execution_kind=preview`，正式实例使用 normal。预览事件、上传和图谱始终按既有隔离规则处理。新前端共用预览页面，通用执行入口需要有效 preview token 与同一 owner 会话。

## 7. HTTP 契约

### 7.1 通用约束

- 时间统一保存 UTC ISO 8601，展示沿用客户端时区。
- 用户可见 ID 保留已有 UUID，assignment 使用原 roster 数字 ID。
- 写操作使用 `Idempotency-Key`，长度 1–128，按用户代次、路由和操作键作用域唯一。
- 需要防并发覆盖的请求携带期望修订，缺失返回 `428 REVISION_REQUIRED`，已变化返回 `409 REVISION_CONFLICT`。
- 错误结构为 `{"detail":{"code":"REVISION_CONFLICT","message":"内容已更新，请刷新","retryable":false}}`。旧路由保持原错误格式兼容，通用服务返回类型化业务错误。
- 列表 limit 默认 20、最大 100，使用稳定排序 `(createdAt,id)` 的不透明游标。
- 搜索标题长度最多 200，文件名与任务说明沿用现有净化和内容限制。

### 7.2 固定接口表

| 方法与路径 | 请求要点 | 成功结果 |
| --- | --- | --- |
| `POST /api/auth/user-session` | 可选 credentialChoice，对应有效旧会话 | 当前用户并设置统一 Cookie |
| `DELETE /api/auth/user-session` | 当前用户会话 | 204 并撤销当前统一及对应旧会话 |
| `GET /api/me` | 当前会话 | UserContext 的公开投影、账户门槛和开关 |
| `GET /api/users/search` | name/exactNumber、cursor | 可选择的最小用户资料 |
| `GET /api/tasks` | box=received/published/visible、query、cursor | 合法任务、关系和 allowedActions |
| `POST /api/tasks` | name、description、authoringMode | 201 draft，返回 taskId、draftRevision |
| `GET /api/tasks/{id}` | 当前用户 | 按关系投影的任务详情 |
| `PUT /api/tasks/{id}/draft` | config、answerSheetKeys、expectedDraftRevision | 新 draftRevision 和内容哈希 |
| `POST /api/tasks/{id}/recipient-preview` | userIds、orgIds、includeDescendants | previewRef、人数、摘要、组织修订、expiresAt |
| `PUT /api/tasks/{id}/recipients` | previewRef 或显式 userIds、expectedRecipientRevision、expectedAclRevision | 分配数量与新修订 |
| `DELETE /api/tasks/{id}/recipients/{assignmentId}` | expectedAssignmentRevision、expectedRecipientRevision | revoked 结果与新修订 |
| `POST /api/tasks/{id}/revision-impact` | 当前草稿或指定配置 | 既有迁移影响、配置/版本哈希 |
| `POST /api/tasks/{id}/publish` | expectedDraftRevision、expectedDraftConfigHash、expectedCurrentVersionId | 版本、分配、事件回执 |
| `PUT /api/tasks/{id}/access` | visibility、organizationIds、includeDescendants、expectedAclRevision | 新 aclRevision |
| `POST /api/tasks/{id}/enter` | 当前有效分配 | instanceId、任务配置和本人状态 |
| `POST /api/tasks/{id}/withdraw` | expectedAclRevision | 已撤回状态 |
| `GET /api/task-instances/{id}` | 本人或授权管理投影 | 实例、合法节点及 allowedActions |
| `PUT /api/task-nodes/{id}/draft` | payload、expectedDraftRevision | 草稿修订 |
| `POST /api/task-nodes/{id}/files` | multipart 文件、预期分配修订 | 本节点文件元数据 |
| `POST /api/task-nodes/{id}/submit` | payload、expectedDraftRevision、expectedAssignmentRevision | 提交、审核或完成状态 |
| `POST /api/task-nodes/{id}/copy-from-drive` | fileId、expectedFileRevision、expectedAssignmentRevision | copy 操作 ID 与状态 |
| `POST /api/tasks/{id}/assets/from-drive` | nodeKey、assetKind、fileId、expectedFileRevision、expectedDraftRevision | 复制操作 ID 与状态 |
| `GET /api/file-operations/{id}` | 本人作业 | pending/ready/failed 及合法目标引用 |
| `GET /api/task-files/{id}/content` | 当前任务或提交读取权 | 后端鉴权的字节流 |
| `GET /api/me/drive` | query、cursor | 本人 ready 文件、容量 |
| `POST /api/me/drive/files` | multipart 文件、操作键 | 201 文件，或已受理操作状态 |
| `PATCH /api/me/drive/files/{id}` | name、expectedRevision | 新文件名与修订 |
| `GET /api/me/drive/files/{id}/content` | 本人文件读取权 | 字节流 |
| `DELETE /api/me/drive/files/{id}` | expectedRevision | 202 deleting，重复请求返回当前状态 |
| `POST /api/me/drive/import-task-file` | taskFileId、expectedSourceRevision | 202 复制操作 |
| `GET /api/me/memory/...` | 既有图谱、来源、snapshot/cursor 参数 | 本人兼容投影 |
| `GET /api/me/memory/timeline` | 当前统一会话，limit、cursor | 本人活动、SessionRef、覆盖状态、可用来源和下一页 |
| `GET /api/me/memory/events/{eventId}/source` | 当前统一会话，事件 ID | 重新鉴权后的任务说明、允许的正式提交或个人文件元数据 |
| `GET /api/me/memory/legacy-sessions[/{instanceId}]` | 已绑定旧学生账号的统一会话 | 现行名单内的历史流程 Session、已验证的记忆和证据引用 |
| `GET /api/organizations` | 当前用户可选择范围 | 组织 ID、名称、类型及 revision |
| `GET /api/organizations/{id}/members` | 合法成员列表与分页 | 最小成员资料及 organizationRevision |
| `PUT /api/organizations/{id}` | 管理能力、name、type、parentId、status、expectedRevision，新建用客户端 UUID 和修订 0 | 组织及新修订 |
| `PUT /api/organizations/{id}/members/{userId}` | 管理能力、userGeneration、active、expectedOrganizationRevision | 成员变更后的全局组织修订 |
| `GET /api/organizations/import-preview` | 管理能力 | 白名单班级和精确匹配的学生统计、冲突数量、预览摘要 |
| `POST /api/organizations/import` | 管理能力、预览摘要、预览组织修订 | 稳定班级组织及成员导入回执 |

复杂设计器现有节点资产、审核、延期、重置、预览、导出等接口以相同规范用户服务适配。第一批保留原 URL 并复用服务，通过 `allowedActions` 进入，下一批逐项迁移到 `/api/tasks` 的命名空间。通用 URL 的已开放动作覆盖上述固定接口及实际 UI 使用的资产动作。

### 7.3 典型任务响应

```json
{
  "taskId": "example-task-id",
  "name": "请确认材料",
  "status": "published",
  "visibility": "private",
  "relation": "receiver",
  "aclRevision": 3,
  "recipientRevision": 2,
  "assignment": {
    "id": 18,
    "revision": 1,
    "receivedAt": "2026-12-20T08:00:00+00:00",
    "instanceId": null,
    "status": "not_entered"
  },
  "allowedActions": ["task.read", "task.execute"]
}
```

### 7.4 错误码与幂等

| 状态 | code | 调用方动作 |
| --- | --- | --- |
| 401 | SESSION_REQUIRED | 重新登录 |
| 403 | ACCOUNT_RESTRICTED | 展示改密或绑定入口 |
| 404 | RESOURCE_NOT_FOUND | 结束当前资源视图 |
| 409 | REVISION_CONFLICT / ASSIGNMENT_REVOKED / AUTHORIZATION_CHANGED | 刷新任务和权限 |
| 409 | RECIPIENT_SNAPSHOT_EXPIRED | 重新预览成员 |
| 409 | IDEMPOTENCY_CONFLICT / OPERATION_EXPIRED | 使用新的明确操作，原结果可按 receipt 查询 |
| 413 | FILE_TOO_LARGE | 展示节点或云盘文件上限 |
| 422 | POLICY_CONFLICT / INVALID_RECIPIENT / INVALID_ORGANIZATION | 修正输入 |
| 422 | QUOTA_EXCEEDED | 删除本人文件或调整额度 |
| 428 | REVISION_REQUIRED | 先读取资源修订 |
| 503 | IDENTITY_UNAVAILABLE / SOURCE_UNAVAILABLE / STORAGE_UNAVAILABLE | 保留输入并可重试 |

SQL 业务幂等复用 `audit_logs` 的 `unified_operation_committed` 回执，`entity_id` 为用户代次和操作键的摘要，after_data 含路由、请求摘要、目标引用和结果修订。事务内查重、执行业务、写回执一起提交。请求摘要不同返回冲突。回放前重新判权，返回当前合法投影和原 receipt。回执超过 30 天转最小过期摘要，同一键返回 OPERATION_EXPIRED。

## 8. 云盘文件与跨存储操作

### 8.1 配额与对象状态

`DRIVE_USER_QUOTA_BYTES` 初值 5368709120，`DRIVE_MAX_FILE_BYTES` 初值 104857600。总配额和单文件采用服务端字节数校验，部署可调整。任务附件和节点提交继续应用其单独限制。

`teacher_drive_files.status` 取 `uploading|copying|ready|deleting|deleted|failed`。ready 可读，uploading/copying 预留额度，deleting 在实际完成清理前计入已用额度，deleted/failed 由已记录的清理结果决定释放额度。

上传直接在 SQL `BEGIN IMMEDIATE` 下计算该用户的 ready/deleting 大小与 uploading/copying 预留总和，加入本次大小后校验配额并插入操作行。后续 OSS 写入在事务外完成。每个操作生成唯一 storage_key，文件名净化沿用 `PurePosixPath` 和现有 storage 工具。

### 8.2 上传与恢复

1. multipart 文件在服务器临时文件中获取实际大小并计算 SHA-256，校验限制与用户当前状态。
2. 登记上传行及操作摘要，预留额度，lease 初值 5 分钟，长操作每 30 秒续租。
3. 写入唯一 OSS key，获取 etag，核实大小和内容依据。
4. 最终 SQL 事务核对用户、操作状态、租约 token 和预留大小，转为 ready 并返回文件。
5. OSS 已写而 SQL 未提交的操作，由原 operationId 重试检查对象元数据并完成登记。无法确认时继续保留处理中。
6. 租约过期的操作由恢复 worker 领取，核对请求摘要和对象元数据后完成或清理，状态回写必须匹配领取 token。

个人文件上传首期使用原后端上传入口形式，配额预留和持久状态补入该链路。

### 8.3 云盘到任务、任务到云盘

文件复制操作以现有 JSON owner 作业记录承载长操作状态，目标私有文件使用其 SQL 行预留配额，目标任务文件由现有资产或上传仓储登记。

| 阶段 | 规则 |
| --- | --- |
| 创建 | 冻结源 ID、源修订/哈希、目标任务/节点、用户、预期草稿与分配修订 |
| 读取 | 校验源为本人文件，或当前任务文件具有相应读取权 |
| 复制 | 生成唯一目标 key，执行 OSS copy，记录目标 etag 和源哈希 |
| 登记 | SQL 事务内复核用户、源 ready/合法状态、目标任务权限、节点和修订，登记资产并写操作回执 |
| 源已变化 | 返回 SOURCE_CHANGED，目标未登记对象进入清理队列 |
| 目标已撤权 | 标记取消并清理目标对象 |
| 回写未知 | 通过目标 key、operationId 和原回执查询，恢复相同登记 |

云盘文件删除与复制竞争时，删除先登记 deleting 就会阻断复制最终登记；复制先登记完成则保留已形成的独立任务对象。已有目标对象的授权由目标任务决定。

云盘文件重命名推进文件 revision，正式任务资产使用复制时固定的名称。任务另存形成个人独立副本，其来源和操作人在 source_json 中记录。

### 8.4 删除、下载与失效

个人删除先写 deleting 和持久操作，再调用 OSS 删除，最终写 deleted 并释放额度。失败保持 deleting 以便重试，界面显示删除中/失败。元数据 tombstone 至少保留到操作幂等窗口结束。

动态任务文件的新入口使用后端鉴权字节流。过渡期旧签名链接继续遵循现有有效期，切换后新签发策略需要在发布说明中列明最长失效窗口。已有有效签名链接和用户主动保存的副本按其自身有效期和生命周期处理。

任务资产、正式提交文件和个人文件具有独立 key。对象清理只接受已经登记的精确 key，恢复扫描仅在任务专属前缀中处理有操作记录对应的对象。

## 9. 记忆主体、事件与用途

### 9.1 兼容主体解析

新增 `resolve_user_subject(userId,generation,purpose)`。解析器返回规范用户、受控 legacySubject、canonicalStorageSubject、隐私修订及允许读取来源。

v1 物理记忆和 Session 继续定位到已绑定的 legacySubject，同一用户唯一主写。通用接口、作业和 Core 通过明确的 storageSubject 引用调用。原有 `student:{id}:{createdAtHash}` 或 `teacher:...` 只作为兼容存储标识。

`subject_identity`、`validate_subject`、回执授权和删除屏障增加统一用户校验，原引用的代次校验仍参加验证。旧 token、旧 snapshot 在切换后要求重新获取，原证据 ID 与事件 ID 在来源适配器中可重放。

### 9.2 通用事件信封

```json
{
  "schemaVersion": 2,
  "eventId": "example-event-id",
  "eventType": "task.received",
  "actorUserId": "example-publisher-user-id",
  "subjectUserId": "example-receiver-user-id",
  "subjectGeneration": "example-generation",
  "taskRelation": "receiver",
  "taskId": "example-task-id",
  "taskVersionId": "example-version-id",
  "assignmentId": 18,
  "assignmentRevision": 1,
  "instanceId": null,
  "nodeInstanceId": null,
  "occurredAt": "2026-12-20T08:00:00+00:00",
  "sourceRevision": 2,
  "permissionRevision": 3,
  "operationId": "example-operation-id"
}
```

| 事件类型 | 必须存在的定位 | 触发位置 |
| --- | --- | --- |
| `task.published` | task、version、publisher subject | 发布 SQL 事务 |
| `task.received` | task、version、assignment、receiver subject | 首次有效分配/恢复生成对应 revision 事件 |
| `task.entered` | assignment、instance | enter 事务 |
| `task.submitted` | instance、node、submission、attempt | 提交事务 |
| `task.completed` | instance、最终版本 | 现有实例完成事务 |
| `task.submission_received` | task、submission 引用、publisher subject | 正式提交事务，载荷受结果策略过滤 |
| `task.access_revoked` | task、assignment 或组织来源修订 | 撤权事务或 owner 权限修订事件 |
| `drive.file_registered` | file、文件修订、owner subject | 文件 ready 事务 |
| `memory.prefill_applied/replaced/reference_accepted` | 原事件必须定位及统一用户 | 现有采用链路 |

事件 ID 从业务操作、事件类型、归属用户代次和分配/提交修订确定生成。单次操作给双方产生各自事件，重试复用原业务事件 ID。

schemaVersion 2 复用 B1 的 `audit_logs` 事件信封和同事务触发器创建 `unified_memory_event_delivery`。`unified_memory_timeline_v1` 扫描既有 schemaVersion 2 事件回填投递索引，保留原 eventId。owner 在 `subjects/{legacySubject}/unifiedMemory/` 按 eventId 持久登记事件与 Session 后，SQL 才确认投递。旧节点采用事件继续使用自己的 schemaVersion 1 存储和处理链，两个入口只消费各自的信封。

### 9.3 Session 定位

发布者管理 Session 用 `(userGeneration,taskId,publisher)`，接收者办理 Session 用 `(userGeneration,taskId,assignmentId,receiver)`。首次收到时即获得稳定 SessionRef，enter 后只增加 instance 引用。迁移中的旧 instance Session 通过唯一别名接入该 SessionRef。

同一实例重提和版本迁移继续使用原 Session。复制为新任务产生新 Session。一个业务用户在任务中同时承担两种关系时，通过各自 relation 区分语境。

文件登记使用归属用户代次和文件 ID 定位个人云盘 Session。首版时间线读取单独的本人活动事件和当前来源，正式文本、正文和文件名称不复制到活动账本。历史流程账本和记忆证据仍通过原学生主体及原校验读取。

### 9.4 来源、抽取和真实采用

| 来源 | 时间线 | 长期事实候选 | OA 预填/核对 |
| --- | --- | --- | --- |
| 收到、发出、打开任务 | 本人事件 | 任务经历 | 按具体业务字段资格 |
| 草稿 | 本人操作 | 由原规则决定的草稿语境 | 使用已保存草稿的原行为 |
| on_submit 正式提交 | 本人提交 | self_submitted，保留本人陈述性质 | 需满足用途资格，完成状态作为执行事实 |
| 通过已有审核的正式提交 | 本人提交及审核 | 合格业务来源候选 | 按原用途规则 |
| 个人文件登记 | 文件元数据事件 | 元数据 | 原文事实由实际读取证据支持 |
| 主动要求阅读个人文件 | 已授权读取活动 | 经过证据校验的候选，保留文档主体 | 正式 OA 来源依相应用途过滤 |
| 私人聊天 | 本人聊天 Session | 既有个人助手候选 | 按原 OA 来源规则过滤 |

结果公开范围、执行完成模式与记忆来源可信度分开建模。发布者侧 `task.submission_received` 默认只登记管理事件及当前合法结果引用，受保护节点的载荷通过策略投影。

Core 的 scope 新增 `subjectUserId`、`subjectGeneration`、`storageSubject`、`taskRelation`、`purpose`、`sourceRevisions`、`permissionRevision`。Python 宿主签发 scope，TS Core、运行时 JS 和 owner 校验使用同一契约。

### 9.5 撤权、缓存和失败

SQL 分配撤销推进任务 ACL 和本人图谱 privacy fence。owner 组织修订进入图谱与列表缓存的授权依赖。读取 snapshot/cursor、原文、Memory 详情和 Tool ref 时复核来源实时权限。缓存返回 coverage/partial 与待同步状态沿用既有机制。

发布者任务管理权只覆盖任务结果策略允许的内容，私人记忆和一致性冲突明细通过本人作用域读取。包含受限来源的摘要、嵌入和 WorkingContext 需要携带 source refs 并参加同一授权过滤。

业务完成事件延迟入库时，任务仍以 SQL 成功结果显示，记忆显示同步中。owner 短暂不可用时，事件保留 pending，恢复按 eventId 去重派发。

## 10. 迁移步骤与恢复契约

### 10.1 迁移工具

增加本地迁移入口 `deploy/migrate_unified_users.py`，提供 `preview`、`apply`、`verify`、`rollback-projection` 子命令。实际编写代码的批次实现该入口。

预览输出 planId、源码/数据库 schema 版本、SQL 关联摘要、owner 修订、统计、冲突清单和 manifestHash。应用必须引用原计划，源数据摘要变化则重新预览。

### 10.2 有序迁移批次

| 批次 | 动作 | 完成断言 |
| --- | --- | --- |
| M1 | 为真实旧账号生成 owner 用户映射及 SQL 锚点 | 每个账号代次唯一，预览账号分开统计 |
| M2 | 回填发布者、文件 owner、审核/导出操作者 | 所有可定位历史记录有规范用户，孤立项有明确阻断清单 |
| M3 | 回填 bound/pending 名单、实例和上传主体 | 每个正式实例有且仅有一个接收分配 |
| M4 | 重建受影响表、唯一键、外键和触发器 | foreign_key_check、索引和行级摘要通过 |
| M5 | 切换图谱修订、owner 别名、队列 scope 和 Session alias | 原始 Memory/Event 引用可追溯，事件计数去重一致 |
| M6 | 迁移旧教师云盘、配额和原对象 key | 文件条数/总字节与来源一致，legacy 未计算哈希明确标记 |
| M7 | 生成组织候选预览，管理员维护教师成员 | 组织名称/父子关系无歧义、成员有有效用户代次 |
| M8 | 开启通用入口，逐项验证旧新路由投影 | 既有业务与新收发各有验收记录 |

旧文件哈希未知时以 `sha256=NULL` 表示，原下载可用。复制、用于任务或进入证据前通过后台有界读取补算并记录核验状态。

M4 在维护窗口停止旧 API/worker 写入后执行。先保存配套 SQL、owner 和 Session 清单；数据库连接在事务外设置重建所需 PRAGMA，采用 SQLite 完整重建流程建立新表、复制显式列、替换、恢复索引触发器、foreign_key_check 后提交。启动新版本前恢复 foreign_keys 并复核。

同一批迁移失败可回滚未提交 SQL；已经提交的 owner 映射通过原 planId 恢复幂等继续，未关联的用户映射标记 pending_activation。用户行为入口在批次 verify 完成后开启。

### 10.3 历史异常处理

| 异常 | 处理 |
| --- | --- |
| 源账号已删除、创建代次不明 | 记录 unresolved，涉及资源维持受限状态，迁移明示范围 |
| 同一用户或名单重复 | 预览去重计划及保留 ID，绑定与修订回执明确 |
| 旧实例无有效名单 | 保留记录但迁移为 revoked assignment，历史访问按原合法策略核查 |
| 未注册名单 | pending_registration，注册后精确匹配绑定 |
| 文件对象缺失 | 标记 missing source，阻止新引用及模型读取 |
| 队列旧 scope 无可靠代次 | 已完成回执只读，未执行作业重新签发 scope |
| 老签名 URL | 记录原有效期，后续新下载使用新权限入口 |

正式开启新入口的前提是所有当前活跃资源的阻断项归零。历史不可恢复记录单独列出受限范围和数量，由迁移报告解释其现状。

### 10.4 回退与删除屏障

新业务数据生成后，运行兼容新字段与用户主体的回退版本。关闭新写入口，等待或取消在途复制/审核/预填作业，通过精确对象 key 对账，再恢复受控读取。

`rollback-projection` 仅重建索引、映射投影和 UI 开关，记录回执。历史删除、用户代次、权限修订和已提交事件继续沿单调顺序校验。

## 11. 实施批次与依赖

### B0，身份和记忆基础

交付 UserContext、owner 用户映射、SQL 锚点、统一 Cookie、主体解析器、事件 schema、权限动作及迁移 preview。旧业务通过统一映射器调用。

主要文件为 `services/security.py`、`core/extension_state.py`、`core/extension_migration.py`，新增 `services/user_identity.py`、`repositories/users.py`、`domain/task_access.py`。身份与记忆协议同时确定。

完成条件为双 cookie 选择明确、账号代次隔离、旧流程权限对齐、统一主体读取本人旧记忆成功。

### B1，泛化业务表与任务服务

完成 M2–M5，泛化发布、名单、实例、文件、预览、审核和触发器，补通用任务服务及节点结果策略。所有师生真实账号可使用已有流程能力，on_submit 作为新简单任务完成策略实现。

主要范围为 `workflows.py`、`flow_roster.py`、`flow_instances.py`、`flow_previews.py`、`flow_runtime_state.py`、上传文件仓储、审核/导出及路由。

完成条件为四种组合完成私有任务，旧受保护节点的详情、材料、导出和助手访问与原策略一致。节点 memory 功能按用户 scope 运行或返回明确的能力状态，业务完成依据相应配置执行。

### B2，全用户云盘及任务文件

实现文件状态、配额、恢复 worker、OSS 快照复制、任务另存和共用页面，完成教师旧云盘迁移。

主要范围为 `routes/personal_drive.py`、`repositories/personal_drive.py`、`services/object_storage.py`、`OssMaterialLibraryView.tsx` 与上传组件。新增文件作业服务接入原 extension worker。

完成条件为师生文件归属、并发配额、源删除竞争、OSS 失败及复制后 SQL 回写恢复全部通过业务审计和规定的定向验收。

### B3，组织、三档范围与统一工作台

完成成员管理最小界面、组织候选迁移、快照下发、公开发现与通用侧栏。任务列表、目录检索、统计、正文和附件共用权限服务。

前端从现有路由进入 `/tasks`、`/drive`、`/memory`。`UNIFIED_WORKSPACE` 开启后，教师和学生新登录均进入 `/tasks`，并复用本次认证的凭据选择。强制改密与学生绑定手机号在原页面完成。统一会话检查失败时进入原工作台。已登录用户访问旧工作台或原流程链接时，沿用原路由和授权。

完成条件为三档范围、多组织去重、成员变动、游标失效、普通浏览与正式收件的权限投影满足验收表。

#### 统一登录落点本地验收

以 `aad4a3f` 为代码基线，在暂存源码的生产构建上使用 Chrome、临时 SQLite 和独立 JSON owner 验证。师生分别登录同一浏览器时，统一工作台始终显示本次登录的账号。教师完成首次改密后进入工作台，学生依次完成改密和手机号绑定后进入工作台。门槛完成前，任务接口返回 `403 ACCOUNT_RESTRICTED`。手机号绑定使用 SMS 服务替身，挑战生成、账号校验和绑定写入使用真实后端。

`GET /api/tasks/availability` 返回有效的 `workspaceEnabled`。工作台开关、统一身份读写或私有任务任意一项关闭时，该值为 `false`。关闭工作台开关或模拟统一会话检查失败时，浏览器均回到原工作台。通过 20 项定向回归，覆盖开关组合、私有任务、共享范围和本人时间线。现有注册测试缺少注册名单数据，注册返回 403 已在基线复现。

### B4，双方任务事件与本人记忆时间线

在 B0 协议基础上接入发出、收到、提交、完成、撤权和文件登记事件，统一我的记忆页面与本人来源入口。发布管理 Session 与接收办理 Session 具有独立语境。

完成条件为同一个用户的两种关系可连贯追溯，eventId 幂等、owner 延迟重放、来源撤权和跨用户隔离正确。

B0–B4 构成首个完整业务版本。开发可以逐批合入兼容代码，用户入口按闭环统一开放。

#### B4 本地验收回执

本地基线为 `0f39f35`，本批迁移为 `unified_memory_timeline_v1`，事件与 Session 信封版本为 2。验收使用测试账号、临时 SQLite 和独立 JSON owner，既有审计事件回填与重跑使用原 eventId。当前 `UNIFIED_MEMORY_EVENTS` 默认关闭。

- 53 项定向回归覆盖本人时间线、个人云盘、三档可见性、私有任务、历史 Session、记忆证据和数据库管理。M03、M04 验证了双方事件隔离、结果权限过滤、owner 不可用和落盘后 SQL 回执中断的重放。M06 验证了本人正式提交保留 `self_submitted` 等级，并排除在旧流程的已审核证据入口之外。
- 使用暂存源码生产构建和 Chrome 验证了 M02。学生在页面发布私有任务，结果设为仅提交人可见。教师从收到列表打开并完成文本提交，后台自动同步。接收者可在同一 Session 查看办理轨迹和本人回复，发布者只能查看办理通知，其他账号的来源请求返回 404。撤销分配后，原来源立即返回 404，刷新时间线撤下来源入口，后台继续同步撤权事件。业务只产生一份正式提交，SQL 确认七条活动回执。
- M01 本地验证了旧流程 Session、活动记录读取和名单撤权，生产存量的 Memory 与证据引用仍需抽样。M05 本地验证了时间线来源撤权，摘要、图谱、Tool 与预填需完成 B5 验收。真实 OSS 与服务器上传限制仍待验收。

### B5，高级记忆与兼容收尾

逐项验收所有用户的抽取、图谱、预填、一致性核对、显式 sourceForm 映射、Bot/助手及导出。Core TS 与运行时输出保持同版本。对来源 still-valid、partial coverage、冲突确认和真实使用分别记录结果。

最终梳理旧字段读取和旧命名空间依赖，后续按实际调用证据安排兼容代码收敛。

## 12. 必须覆盖的验收场景

下面给出可直接分配实施的验收编号。与项目约定一致，编码过程中以业务逻辑审计为主，相关定向校验和真实业务验收在对应批次收尾执行并记录依据。

| 编号 | 输入/操作 | 需要观察的结果 |
| --- | --- | --- |
| U01 | 两个旧会话同时有效，选择用户 A | 所有新请求固定 A，切到 B 后 A 缓存和作业响应失效 |
| U02 | 删除旧账号，再以相同数字 ID 重建 | 旧云盘、Session、snapshot、Tool ref、绑定和回执受到新代次隔离 |
| U03 | owner 映射已建，SQL 锚点回填前崩溃 | 重试恢复相同 userId，目录内无重复有效用户 |
| U04 | 原强制改密或手机号门槛未完成 | 修复入口可达，业务动作按原门槛限制 |
| T01 | 四种师生组合各建一个任务 | 统一发布、收到、提交、结果流程完成 |
| T02 | 同一人自发自收，分别浏览管理和本人执行 | 两种关系权限明确，本人私有结果可读 |
| T03 | 多组织重复命中同一个人 | 一份 assignment，一个当前版本 instance |
| T04 | 有分配但从未 enter | 收到列表可见，状态 not_entered |
| T05 | 相同 enter/submit/publish 请求重试 | 只产生一份业务记录及对应每用户事件 |
| T06 | 撤销与提交竞争，分别改变锁取得顺序 | 先提交产生有效记录或先撤销阻断提交，结果可追溯 |
| T07 | 重新发布期间携带旧草稿和版本哈希 | 返回冲突，旧进度按已有迁移契约完整保留 |
| T08 | 旧 form/file/answer_sheet 访问详情、材料和导出 | 原保护及成绩导出例外逐项对齐 |
| T09 | 新 receiver_only 及 publisher_and_receiver 节点 | 提交内容、私有审核和来源按相应策略投影 |
| T10 | 简单 on_submit 与审核配置冲突 | 配置 422，合法 on_submit 正式提交后完成 |
| A01 | 全部可见任务被普通浏览者访问 | 正文和发布附件可读，名单、提交和私人记忆不可达 |
| A02 | 组织成员退出后重放列表游标和下载 | 授权重新校验，旧游标失效 |
| A03 | 组织快照预览后成员发生变化 | freeze 检查旧 revision 返回冲突，重新预览生效 |
| A04 | 冻结确认后成员变化，60 秒内提交 | 按明确冻结快照分配，记录快照时点与摘要 |
| A05 | 冻结后账号停用或代次变化 | SQL 整批拒绝，零新增分配 |
| F01 | 两笔上传各自未超额，合计超配额 | 事务预留仅允许额度内操作 |
| F02 | OSS 已写、SQL ready 前进程退出 | 同 operationId 恢复同一对象和文件记录 |
| F03 | 文件复制成功、任务登记前撤权 | 登记被阻断，目标对象进入清理 |
| F04 | 原云盘文件复制入任务后删除 | 正式任务副本可按任务权限读取 |
| F05 | 复制时源文件进入 deleting | 按最终事务校验失败，副本临时对象可清理 |
| F06 | 任务文件另存后撤销原任务访问 | 原任务按撤权处理，明确另存的个人副本按本人云盘管理 |
| F07 | 删除失败、租约过期、重复删除 | 额度和文件状态一致，重试后完成 |
| M01 | 老学生记忆从统一入口读取 | 原证据、Memory、Session 引用可追溯 |
| M02 | 教师收到并提交任务 | 时间线及新记忆 scope 归对应 userId |
| M03 | 一次提交分别进入双方事件队列 | actor 与 subject 区分，发布者载荷经过结果策略过滤 |
| M04 | owner 不可用后恢复 | SQL 提交成功、记忆同步中，eventId 重放完成 |
| M05 | 撤销任务来源后读取摘要、图谱、Tool、预填 | 来源权限重新校验，隐私修订和缓存正确失效 |
| M06 | 简单提交完成，尝试作为高可信 OA 来源 | 按 self_submitted 证据等级和用途过滤 |
| G01 | 迁移 preview 后源数据改变 | apply 拒绝旧 manifest，重新预览 |
| G02 | M4 重建失败后恢复 | 旧 SQL 事务可回滚，owner 映射按原 plan 幂等继续 |
| G03 | 运行兼容回退版本 | 新业务记录可读，删除屏障与权限修订继续有效 |
| G04 | 删除用户后恢复较旧 SQL/JSON 备份 | 最新删除账本阻断旧身份、别名和资源权限复活 |

验收回执记录代码基线、迁移计划、参与账号代次、事件/文件/提交 ID、实际观察和未覆盖项。模型替身、静态审计、真实 OSS、真实模型与真实用户验收分别标明证据来源。

## 13. 实施就绪判断

### 13.1 功能开关与开启顺序

所有新增写入口使用服务端配置开关，开关值进入 `/api/health` 的受保护诊断和发布回执。关闭开关只停止新写入，不删除已经产生的统一数据。

| 开关 | 默认 | 开启条件 | 关闭行为 |
| --- | --- | --- | --- |
| `UNIFIED_IDENTITY_READ` | false | M1 verify 通过 | 新接口返回 `503 IDENTITY_UNAVAILABLE`，旧路由继续原逻辑 |
| `UNIFIED_IDENTITY_WRITE` | false | B0 U01–U04 通过 | 不创建新的用户映射或统一会话 |
| `UNIFIED_TASK_PRIVATE` | false | B1 T01–T10 通过 | 不开放通用任务写入，旧教师发布继续可用 |
| `UNIFIED_DRIVE` | false | B2 F01–F07 通过 | 个人云盘写入口关闭，原教师文件入口按兼容策略保留 |
| `UNIFIED_TASK_VISIBILITY` | false | B3 A01–A05 通过 | 新任务只能 private，组织和 authenticated 配置返回 422 |
| `UNIFIED_MEMORY_EVENTS` | false | B4 M01–M06 通过 | SQL 业务继续提交，事件保留 pending，不触发新的抽取 |
| `UNIFIED_WORKSPACE` | false | B0–B4 完成回执存在，统一身份读写与私有任务均已启用 | 新登录进入原工作台，保留手动导航 |

开关只能按 B0 → B1 → B2 → B3 → B4 顺序开启。任何批次验收失败先关闭对应新写入口，保留兼容读取和回执查询。`UNIFIED_TASK_PRIVATE` 开启后，旧流程的发布者适配仍需经过 UserContext，但不改变旧配置行为。

### 13.2 编码任务的固定顺序

每个批次按以下顺序开发，避免先改前端造成两套权限语义。

1. 先实现纯数据和判权函数，建立旧账号、统一用户、任务关系和资源状态的输入输出。
2. 再实现 SQLite 迁移、JSON owner 命令和幂等回执。迁移工具先 preview，应用在独立维护窗口执行。
3. 将现有仓储和后台作业切到统一判权入口，保留旧接口适配。所有写入入口都带 UserContext 和预期修订。
4. 接入 outbox、云盘恢复和权限修订失效，确认 SQL 成功与扩展状态延迟时的可观察结果。
5. 最后接通前端页面和导航。页面只使用服务端 `allowedActions`，不在客户端推断身份权限。
6. 开启开关前保存基线、迁移 manifest、受影响记录统计和回滚入口。开关变更写入审计日志。

批次输出至少包括源码文件清单、DDL 迁移 ID、owner schema 版本、接口变更清单、开关状态、验收编号和未覆盖项。任何新增表、字段、索引或触发器必须在本文第 6 节补充后再编码。

### 13.3 可实施边界

本文已确定产品默认值、用户与存储归属、提交保护、简单任务完成语义、组织快照时点、核心字段/约束、接口错误与幂等、云盘状态、记忆事件、开关和迁移顺序。

可以从 B0 开始实施。每批进入编码时按该批实际工作树生成精确迁移和改动清单，使用本文编号作为完成条件。真实组织成员、存量异常数量、OSS 状态及模型效果由迁移预览和相应验收补充，记录到实施回执。这些运行时数据不会改变本文的字段、权限和回滚契约。
