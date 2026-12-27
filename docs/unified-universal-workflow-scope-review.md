# 统一办理能力补充范围评审

> 2026-12-25 强约束更新：统一用户适用于所有业务、功能、worker 和插件，不限于办理入口。下文进度记录保留为历史证据，不能覆盖新的能力一致性要求。当前缺口、优先级及验收标准见[全系统评估](unified-user-system-audit-2026-12-25.md)。

版本 1.0

## 评审结论（评审基线）

以下结论保留评审时的基线判断。当前本机状态和已经校正的内容以文末“本机进度对齐记录”为准。评审基线认为统一身份、简单任务和部分记忆入口已经完成，但所有账号尚未使用同一套办理能力。基线版本的 bound_flow_runtime 只允许 confirmation 和 announcement 节点，会拒绝表单、文件、审核配置、附件资源、条件分支和其他节点类型。教师身份进入旧教务流程时会触发 WORKFLOW_NODE_UNSUPPORTED。

本次补充目标是统一办理能力，而不是放宽一条校验。所有账号必须通过同一套 UserContext、任务分配、流程实例、节点状态、提交、审核、附件、记忆和进度链路。流程内部只区分发布者和接收者，不能按教师或学生身份选择不同业务能力。

## 必须补充的范围

### 统一执行上下文

所有办理接口统一从服务端 UserContext 获取身份，包含 userId、userGeneration、账号代次、组织成员关系和能力声明。accountType 仅保留为旧凭据兼容信息，不能参与业务能力判断。

统一路由覆盖流程列表、任务收件箱、进入流程、实例读取、节点草稿、提交、撤回、补交、重试、附件、审核、条件分支、截止时间、Excel、记忆预填和任务完成事件。

### 统一流程执行器

不再维护通知确认专用执行器和教师/学生旧执行器的能力差异。统一执行器复用现有流程实例、节点实例、草稿、提交、审核作业和附件服务。

执行器按节点类型选择处理器，节点类型是业务能力，身份只用于权限校验。处理器覆盖通知、确认、表单、文件、Excel/答题卡、条件分支、节点依赖、文档审核、扫描审核、人工审核、定时和截止时间。

### 统一审核、附件和记忆

审核者可以是发布者、授权组织成员或系统审核器，不能写死为教师。提交原文、私有附件、审核证据和记忆冲突详情继续按结果可见性保护。

任务附件固定版本和字节摘要。个人云盘文件发布或提交时生成任务独立快照。旧教师云盘和学生上传文件通过统一文件引用适配。

所有正式完成事件统一写入 task.completed。原教师账号和原学生账号都使用统一用户主体写入时间线、抽取队列和图谱。

## 迁移和兼容规则

1. 历史流程配置不改写原版本，读取时通过统一执行器适配。
2. 旧凭据表保留，但业务接口只接受统一会话。
3. authoring_mode=legacy 不再自动等于不可统一办理。
4. 无法映射的节点才返回 UNSUPPORTED_CAPABILITY，并列出节点类型和缺失处理器。
5. 禁止继续返回笼统的“尚未接入统一办理”。
6. 复杂流程接入前保留旧入口回退能力，统一入口和旧入口读取同一流程实例状态。

## 实施批次

### P0 路由和权限统一

- 建立统一 UserContext 依赖。
- 移除按 accountType 分流的业务判断。
- 统一流程、任务、节点、收件箱和实例读取接口。
- 将 WORKFLOW_NODE_UNSUPPORTED 改为能力注册表校验。

### P1 节点办理能力统一

- 接入表单、文件、确认、通知。
- 接入条件分支、节点依赖、截止时间和补交。
- 接入个人云盘文件选用和任务附件快照。

### P2 审核和结构化文件统一

- 接入文档审核、扫描审核、人工审核。
- 接入 Excel/答题卡填写、导出和确认。
- 统一审核权限和结果可见性。

### P3 记忆和历史链路闭环

- 所有任务完成事件进入统一记忆事件。
- 统一任务和旧流程均支持抽取、补偿、撤权失效和图谱读取。
- 完成模型替身、浏览器和双账号链路验收。

## 验收标准

- 任意有效统一用户都可以发布和接收任务。
- 同一流程由原教师账号或原学生账号办理时，节点能力和结果一致。
- 表单、文件、审核、分支、截止时间、Excel 和附件流程不再因账号类型分流。
- 撤销分配后，提交、附件、审核和记忆来源全部失效。
- 发布者只能读取结果可见性允许的内容。
- 接收者可以办理本人有资格的全部节点。
- 统一入口不再出现 WORKFLOW_NODE_UNSUPPORTED，除非能力注册表明确列出未实现的节点处理器。
- 历史流程、统一任务、个人云盘和记忆图谱使用同一用户授权链路。

## 本次不纳入范围

- 不修改企业微信登录协议。
- 不改变服务器部署。
- 不重写历史业务数据。
- 不在未完成能力适配前删除旧流程执行代码。

## 本机进度对齐记录

以下记录以当前本地工作树为准，用于区分已经接入的代码和评审目标中仍未完成的能力。原评审结论保留为目标说明，不把局部接入写成全量完成。

### 已接入

- `services/user_identity.py` 已提供服务端生成的 `UserContext`，包含 `userId`、`userGeneration`、凭据兼容字段、能力声明、组织成员范围和组织修订。统一任务事务会重新校验会话和用户代次。
- `student_flows.py` 的统一会话可进入 `bound_flow_runtime`，流程列表、进入流程、实例读取、草稿和提交使用用户对定位。统一执行器不再按 `accountType` 选择教师或学生处理器。
- `workflow_capabilities.py` 已成为节点能力注册表。统一入口会返回 `UNSUPPORTED_CAPABILITY`，并列出节点编号、节点类型、缺少的处理器和特性。当前已注册并接入通知、确认、表单、文件、条件分支、依赖门和答题卡基础处理；扫描审核、人工审核和高级附件特性仍按能力诊断阻断。
- 统一执行器已写入 `task.submitted`、`task.completed` 和按结果可见性裁剪的 `task.submission_received` 事件。统一任务附件已有发布版本、提交版本和字节摘要冻结逻辑。
- `agent-harness-core` 的 Moyin Session 已接受 `task.*` 事件，读取 `task.completed` 后关闭对应会话。

### 仍需实施

- 旧流程的文件上传、扫描、模板、公告资源、审核重试、Excel 和记忆填充路由仍通过历史学生账号外键。它们还没有统一的用户文件引用适配，教师统一会话不能办理这些节点。
- 学生记忆填充、一致性审核、观察和内容模板兼容路由仍直接依赖历史学生会话，尚未全部切换到 `UserContext`。
- 统一执行器仍未接入文件节点的扫描审核、审核脚本和高级附件特性；答题卡已接入草稿、条件可见性快照、必答校验、评分、提交和幂等重放，审核退回后的补交与撤回仍需组合验收。
- 绑定到统一用户的旧流程名单撤销现会递增分配与 ACL 修订，并写入 task.access_revoked。未绑定历史名单没有稳定用户主体，仍需迁移后才能进入统一撤权事件链路。统一记忆抽取源对统一任务沿用实时来源校验，旧流程完成事件则在抽取发现边界适配为 task.completed 并保留原始来源引用。
- 旧流程历史记忆读取仍限制学生兼容主体，教师统一主体、旧流程附件和 Excel 结果尚未形成同一授权链路。

### 对评审原文的校正

- `bound_flow_runtime` 当前已经具备表单、分支和依赖的基础处理，因此“只允许 confirmation 和 announcement”不再描述当前本机状态。
- 当前统一错误码为 `UNSUPPORTED_CAPABILITY`，响应包含结构化诊断。只有能力注册表没有处理器的节点或特性才会返回该错误。
- 统一入口优先使用统一会话。旧兼容路由仍保留历史会话回退，直到文件、审核、Excel 和记忆适配完成，不能把这段兼容代码当作统一办理能力已经完成。

### 实施批次状态

| 批次 | 本机状态 | 尚缺的关键验收 |
| --- | --- | --- |
| P0 路由和权限统一 | 部分完成 | 附件、审核、Excel、记忆和管理入口仍有历史账号依赖；统一教师对缺少旧学生账号映射的路由返回结构化缺口，但没有完成统一适配。 |
| P1 节点办理能力统一 | 部分完成 | 表单、分支、依赖与截止时间基础处理已接入。文件附件快照、撤回、补交及端到端双账号一致性仍未完成。 |
| P2 审核和结构化文件统一 | 进行中 | 审核组织 ACL、幂等和答题卡统一提交/评分/结果读取已接入；扫描、审核脚本、Excel真实处理器和双账号结果验收仍缺。 |
| P3 记忆和历史链路闭环 | 部分完成 | 简单任务和绑定流程已产出事件，agent-harness-core 已消费 `task.*`。旧流程记忆抽取、历史结果权限和撤权后来源失效仍缺少闭环验收。 |

批次状态只代表代码接入情况，不等同于验收通过。当前没有完成文末全部验收标准。

### 本轮本机验证

- 已对本轮涉及的后端模块执行 `python -m py_compile`，语法检查通过。按项目约束，本轮没有运行测试套件。
- 本地开发服务仍在运行，`GET /api/health` 返回 200，`GET /student` 返回 200。启动日志显示核心 API 正常响应。
- 日志中仍有学生记忆图谱投影 worker 的既有 `ValueError` 延迟告警。它没有阻断健康检查和页面/API响应，属于记忆图谱 worker 后续独立修复项，不作为统一流程能力已完成的验收证据。
- 对通过 `get_workflow_receiver` 获取统一会话、随后仍依赖历史学生账号 ID 的旧处理器，统一教师会话现在返回结构化 `UNSUPPORTED_CAPABILITY` 诊断。其他直接依赖旧会话 cookie 的接口尚未全部接入这一诊断。真正的统一文件引用适配仍列在待实施范围内。

## 执行化任务拆分（本机下一轮）

本节把“仍需实施”改成可以逐项关闭的任务。每项任务都必须以统一会话中的发布者和接收者各跑一遍，并保留旧入口回退验证。

### U0 统一引用适配层（P0 收尾）

目标是让旧流程表结构继续保留 `student_account_id`，但统一入口只使用 `(userId, userGeneration)` 定位实例、文件和审核对象。

实施位置：

- 在 `repositories/flow_instances.py` 增加按统一用户和 `assignment_id` 解析实例的内部函数，禁止路由直接读取 `student_account_id`。
- 在 `repositories/task_files.py` 增加统一文件引用解析，输入固定为 `fileId + taskVersionId + assignmentRevision`，输出包含字节摘要、版本和可见性。
- 在 `services/user_identity.py` 增加“统一用户到历史流程主体”的只读解析结果，区分 `resolved`、`unmapped` 和 `revoked`，不把 `accountType` 当作能力开关。
- 在 `api/routes/student_flows.py`、`api/routes/flow_files.py`、`api/routes/manual_reviews.py`、`api/routes/export_jobs.py` 和 `api/routes/student_memory_*.py` 统一注入 `get_current_user_context`。

完成条件：教师统一会话在存在绑定用户主体时可以读取同一流程实例的文件、审核和导出状态。未绑定历史名单返回 `UNSUPPORTED_CAPABILITY`，诊断中包含 `nodeType`、`capability` 和 `mappingState`。撤销分配后上述接口全部返回资源不存在或授权变化，不能继续使用旧 `student_account_id` 读取。

### U1 文件节点闭环（P1）

扩展 `domain/workflow_capabilities.py` 注册 `file`、`attachment`、`resource` 节点处理器。复用 `task_files.py` 的发布快照和提交快照，记录 `taskVersionId`、`assignmentRevision`、`sha256` 和 `byteSize`。在 `repositories/bound_flow_runtime.py` 接入文件节点草稿、提交、撤回和补交，事件统一写入 `task.submitted`、`task.access_revoked`。

完成条件是同一版本的文件在教师和学生统一会话下摘要一致，撤回后旧附件无法通过旧事件或旧游标重新读取。

### U2 审核和重试闭环（P2）

把 `repositories/audit_jobs.py`、`audit_policies.py` 中以 `student_id` 为入口的函数改为接收已授权的实例或节点引用，再由统一上下文完成主体解析。统一 `manual_reviews.py` 的审核者权限，审核者来源为发布者、授权组织成员或系统审核器。审核退回时递增 `attemptNo`，失效上一轮附件和审核证据，重新生成节点状态与事件。重复 `operationId` 只能返回第一次结果。

完成条件是教师和学生统一会话的审核状态、退回原因、证据可见性一致，审核重试不产生重复提交或重复记忆事件。

### U3 Excel/答题卡闭环（P2）

为 `answer_sheet_authoring.py`、`answer_sheet_policies.py`、`teacher_node_exports.py` 增加统一任务版本和组织成员授权检查。Excel 导入、填写、导出均绑定 `taskVersionId` 和 `assignmentRevision`，导出结果写入统一附件快照。未接入的结构化节点必须由能力注册表返回明确的 `UNSUPPORTED_CAPABILITY`，不得落回按账号类型分流。

### U4 记忆与历史流程迁移（P3）

在 `repositories/memory_agent_jobs.py` 增加旧流程 `flow.completed` 到 `task.completed` 的适配记录，保留原流程版本和来源引用。将 `repositories/unified_memory_owner.py` 的历史会话查询改为先解析统一主体，再查询实例，只有确实无法映射时才返回缺口。将 `repositories/unified_memory_timeline.py` 的 `legacyAvailable` 改为能力或映射状态，而不是 `accountType`。增加撤权后的记忆事件、附件证据和图谱投影补偿任务。

### U5 端到端验收和回退

1. 绑定用户发布含表单、文件、条件分支、审核和 Excel 节点的流程。
2. 原教师账号和原学生账号分别以统一会话进入，核对节点列表、草稿、提交、审核、附件和进度。
3. 执行审核退回、补交、撤回、重试和截止时间边界。
4. 撤销分配后重复读取旧实例、附件、审核结果、记忆事件和图谱来源。
5. 使用历史兼容入口确认旧流程实例状态与统一入口一致。
6. 运行后端定向测试、`python -m py_compile`、`GET /api/health` 和 `GET /student`，记录命令与结果。

### 批次退出规则

- P0 只有在所有统一路由完成 UserContext 注入并且不再由 `accountType` 选择业务处理器后关闭。
- P1 只有在文件快照、撤回、补交和撤权读取验证通过后关闭。
- P2 只有在审核、Excel/答题卡、结果可见性和幂等重试验证通过后关闭。
- P3 只有在旧流程事件、记忆读取、撤权失效和图谱投影补偿验证通过后关闭。
- `UNSUPPORTED_CAPABILITY` 只能表示能力注册表中确实没有处理器的节点，不能作为旧账号映射失败的长期替代实现。

## 进度对齐快照（2026-12-23）

根据当前工作树重新核对 U0–U5。以下状态只反映代码证据，不代表端到端验收通过。

| 任务 | 当前状态 | 代码依据 | 下一步 |
| --- | --- | --- | --- |
| U0 统一引用适配层 | 进行中 | 实例、文件、扫描、内容资源、公告资源和管理入口均已使用统一用户主体或明确能力边界；审核入口已接入统一教师主体与组织 ACL，导出仍需继续验证真实处理器。 | 完成导出和剩余管理处理器接入，并补充撤权端到端测试。 |
| U1 文件节点闭环 | 进行中 | 已为统一执行器准备文件归属校验、服务端元数据冻结和 `submission_id` 回写逻辑，但能力注册表仍保持文件节点未启用，避免在扫描、审核和撤权闭环完成前误放行。 | 完成文件字节摘要快照、撤回、补交、扫描审核和撤权读取后再启用注册表。 |
| U2 审核和重试闭环 | 进行中 | 统一审核重试已按活动主体解析；人工审核列表、详情、通过和退回已接入统一教师主体，并按流程发布者或组织 ACL 成员授权。审核操作号幂等、当前 attempt 证据校验和迁移回归已完成，定向组合 83 项通过。 | 补充真实组织成员 API 双账号验收，并将退回、补交、撤权纳入 U5 日志。 |
| U3 Excel/答题卡闭环 | 进行中 | 导出任务路由已接入统一会话 owner key，复用 `material_export_jobs.owner_user_id` 队列和现有安全导出 worker。Excel 状态、重试、下载、回执、复制确认和答题卡填写仍有历史入口或能力缺口。 | 统一任务版本与接收者 ACL，随后接入真实导入、填写、答题卡导出处理器。 |
- U4 已完成旧流程完成事件的抽取侧适配：memory_agent_jobs.py 在发现边界将旧 flow.completed 投影为带原始来源引用的 task.completed，不改写历史账本；时间线已改用活动账号映射判断；unified_memory_owner.py 已按统一用户代次解析活动历史学生主体。
| U5 双账号端到端验收 | 进行中 | 已完成统一记忆、撤权、图谱、登录和审核回归前置；文件 API 仍受 registration_allowlist/扫描发布前置阻断。 | 按六步清单补齐文件、审核、Excel、历史兼容入口和撤权后的双账号日志。 |

因此，P0 仍为部分完成，P1 仍为部分完成，P2 仍未完成但审核主体授权已接入，P3 已完成事件适配和撤权读取校验但缺少补偿验收。当前优先级转为 U2 审核退回/幂等闭环与 U5 双账号证据，不再把已接入的审核 ACL 记为能力缺口。

## U0–U5 完成登记

本次按优先级完成了 U0 的第一段可复用基础代码，其他批次保持真实状态，避免把“有旧实现”误记为“统一办理已完成”。

| 任务 | 已完成的可复用部分 | 仍缺的实现 | 是否可关闭 |
| --- | --- | --- | --- |
| U0 | 统一实例解析、文件上传、扫描上传、扫描管理、文件下载和浏览器文件下载的用户锚点校验；映射状态诊断；记忆审计、填充预览、心跳、模板、参考文件、内容资源、公告资源、Excel、审核重试、人工审核和导出管理缺口统一返回 | 审核、导出和内容资源的真正处理器接入；撤权端到端验证 | 否 |
| U1 | 文件能力已在注册表中声明，旧文件服务可复用 | 统一文件节点处理器、快照引用、撤回、补交 | 否 |
| U2 | 统一审核重试主体解析；人工审核组织 ACL；审核 operationId 唯一重放；当前 attempt 与证据快照校验 | 真实组织成员双账号 API 验收和 U5 组合日志 | 否 |
| U3 | Excel 状态、重试、下载、回执和复制确认均有统一会话的结构化缺口边界；旧 Excel/答题卡服务和导出服务仍可定位 | 统一任务版本、接收者 ACL、统一结果快照和真实处理器 | 否 |
| U4 | flow.completed 和 task.completed 均被记忆作业识别；旧完成事件在抽取发现边界适配为 task.completed 并保留原始 sourceRef；记忆时间线的 legacyAvailable 已改为活动账号映射判断 | 历史主体映射、教师统一主体读取、撤权后的来源补偿 | 否 |
| U5 | 已有语法和健康检查入口 | U0–U4 双账号端到端证据和回退日志 | 否 |

本轮验证：系统 Python 的模块导入因缺少 `pymupdf` 无法完成，项目后端 `.venv` 导入成功；修改涉及模块均已通过 `.venv\Scripts\python.exe -m py_compile`。

下一轮执行顺序固定为 U0 文件下载与扫描管理，随后是 U0 审核和导出入口。U1–U4 只有在 U0 授权适配完成后才进入实现，U5 最后执行。

### 继续完善记录（本轮）

- U0 修正了统一实例解析的授权条件。查询现在必须匹配实例自身的 `assignment_id`、统一用户代次、活动账号和活动名单，避免同一流程存在多个分配时串读实例。
- U0 修正审核和导出入口的会话边界。统一会话统一返回结构化 `UNSUPPORTED_CAPABILITY`，不再用 `accountType` 选择是否进入旧处理器。旧教师 cookie 仍走兼容实现。
- U4 修正历史记忆主体解析。历史流程记忆先重新校验统一会话，再按 `(userId, userGeneration)` 查找活动的历史学生主体，允许已完成映射的统一会话读取同一历史来源，无法映射时返回来源不存在。
- U1 准备了文件节点基础提交处理。统一执行器现在要求提交的 `file.fileId` 属于当前节点、当前历史主体且尚未提交，并在成功提交后绑定对应 `submission_id`。由于能力注册表仍未启用该节点，这部分逻辑尚未作为统一入口能力发布。文件审核、扫描集合和高级资源快照仍未关闭。
- U3 导出管理已取消统一会话的占位拒绝。统一会话使用 `userId` 作为导出任务 owner key，现有队列按 owner 和流程版本去重，并继续通过安全导出 worker 生成结果。流程发布者字段仍是历史 `flows.owner_id`，因此完整 U3 仍需完成发布者主体迁移和接收者 ACL。
- 定向验证中 `test_workflow_capabilities.py` 的 7 项通过。`test_flow_files_api.py` 当前仍有既有环境前置失败：注册接口要求 `registration_allowlist` 记录，而流程名单导入没有自动建立该记录；确认扫描流程发布也会因扫描审核能力缺口返回 422。这两项不能作为 U1 统一文件闭环通过证据。
- 本轮只完成授权和主体解析修正，没有把文件、审核、Excel 或图谱补偿标记为已完成。U1、U2、U3、U5 仍需真实处理器和双账号验收证据。

### 继续完善记录（统一文件引用与资源读取）

- `student_flows.py` 的旧流程接收入口继续通过服务端统一会话解析活动名单主体，不把统一会话的账号 ID 猜作学生外键。对缺少历史接收主体的路由返回结构化 `UNSUPPORTED_CAPABILITY`，诊断明确记录 `mappingState=unmapped`。
- 文件上传、扫描上传、扫描集合查询、删除和排序现在在执行 SQL 的同一事务内复核用户代次、活动账号和活动分配。分配在对象存储写入期间被撤销时，元数据事务拒绝登记新文件；上传端同时清理未登记的对象。
- 文件下载、模板下载、填写参考、公告资源元数据及下载复用统一名单主体解析。兼容入口和既有存储表未删除，统一接入依赖当前有效分配锚点。
- 审核入口已允许统一教师主体进入；发布者直接授权，组织可见流程按 `visibility_org_ids_json` 与成员/祖先组织范围授权，统一学生仍返回结构化能力缺口。导出队列的统一 `userId` owner key 仍需真实处理器验收，不能据此认定 U3 完成。
- 验证记录：`py_compile` 涉及三个后端模块通过；从 `backend/` 执行 `test_workflow_capabilities.py` 为 7 passed。组合运行 `test_account_login.py` 为 18 passed、1 failed，失败是该测试对完成事件审计日志尾部顺序的断言。`test_flow_files_api.py` 与能力测试组合为 7 passed、5 failed，其中注册前置返回 403、扫描审核流程发布返回 422，和上文记录的既有前置失败一致。端到端统一文件、撤权竞态和双账号回退仍未验收。
- 本轮按 `bash deploy/run_dev.sh` 本地启动开发服务，`GET /api/health` 和 `GET /student` 均返回 200，随后停止本次启动的进程；没有改动部署。P0/P1/P2/P3 仍不能关闭，U5 尚未开始。
- U5 验收前置回归：从 backend/ 执行 test_unified_memory.py、test_unified_memory_extraction.py 和 test_account_login.py，结果为 19 passed、1 warning。该结果覆盖统一双账号记忆、撤权来源失效、图谱读取和登录会话，不代表文档六步全部完成。

### 继续完善记录（内容资源统一用户解析）

- U0 内容资源读取入口已增加统一用户适配：内容图片和公告附件先用 userId + userGeneration 校验活动账号、活动名单和分配状态，再解析历史学生主体读取资源。
- 旧学生入口继续使用历史账号兼容路径；统一会话无法通过活动名单映射时返回资源不存在，不会把统一教师账号 ID 当作学生外键。
- 本轮项目虚拟环境的 py_compile 通过；定向测试 test_unified_management_adapters.py、test_workflow_capabilities.py 及统一学生流程用例共 11 项通过。
- U0 的导出真实处理器、U1 文件节点闭环、U2 审核退回与幂等、U3 Excel/答题卡和 U5 双账号撤权验收仍未关闭；U2 组织审核者主体授权已完成接入。

### 继续完善记录（U1 普通文件节点处理器）

- 统一执行器的普通 file 节点已注册为可用处理器。提交仍要求文件属于当前节点、当前实例主体且尚未提交，并将服务端文件元数据冻结到提交快照。
- 文件节点提交继续绑定 submission_id；扫描审核、文件审核步骤、额外资源快照和撤回/补交闭环仍保持能力缺口诊断，不提前放行。
- test_workflow_capabilities.py 与管理适配定向测试共 11 项通过，相关模块 py_compile 通过。
- U1 尚未关闭：仍需完成文件快照读取、撤回、补交、撤权后的旧附件失效和双账号验证。

### 继续完善记录（U1 文件提交快照字段）

- 普通 file 节点提交快照已补齐 taskVersionId、assignmentRevision、sha256、byteSize 和 ETag，字段均来自服务端流程实例与文件记录。
- 客户端提交的文件名、大小、摘要和版本字段不会覆盖服务端快照；同一操作仍受节点归属、实例主体和幂等键校验。
- 本轮相关模块 py_compile 通过，定向测试共 12 项通过。
- U1 的撤回、补交、扫描审核、撤权后的旧附件失效和双账号端到端验证仍未关闭。
- U5 文件验收前置回归：test_workflow_capabilities.py、test_unified_management_adapters.py 与 test_flow_files_api.py 共 11 passed、5 failed；5 项失败均卡在既有 registration_allowlist 注册 403 或扫描审核流程发布 422 前置，未进入文件上传/撤回断言，不能作为文件实现回归失败证据。

### 继续完善记录（U1 提交撤回边界）

- 统一接收者新增节点提交撤回入口。已批准且流程尚未完成的当前提交可撤回，提交状态改为 cancelled，节点恢复可编辑，并写入 task.submission_withdrawn 事件。
- 已完成流程、无当前提交或非批准状态的提交不能撤回；旧兼容入口不伪装支持，返回结构化能力缺口。
- 本轮相关模块 py_compile 通过，定向测试 12 项通过。
- 文件旧附件在撤回后的下载失效校验和补交新附件仍需继续补齐，U1 尚未关闭。

### 继续完善记录（U1 撤回附件读取保护）

- 统一文件下载现在要求文件为空提交草稿，或其提交仍为 approved 且节点仍为 approved；撤回后旧提交状态为 cancelled，旧附件不会继续生成下载链接。
- 本轮 py_compile 通过。文件定向用例受既有 registration_allowlist 前置 403 影响未能完成，能力与管理定向测试 11 项通过。
- U1 仍需补交新附件的完整端到端验证，以及撤权后的附件、事件和记忆来源一致性验证。

### 继续完善记录（U2 统一审核重试主体解析）

- 审核重试路由现在支持统一接收者：先用 userId 和 userGeneration 校验活动学生主体与名单分配，再调用现有审核作业重试逻辑。
- 无活动映射的统一会话返回资源不存在，不会猜测历史学生外键；旧学生入口继续使用兼容路径。
- 本轮 audit_jobs/student_flows 相关模块 py_compile 通过，定向测试 12 项通过。
- U2 仍需审核者主体授权、退回递增 attemptNo、审核证据失效和幂等重试的完整闭环。
- U2 审核回归已恢复迁移一致性：测试夹具现在执行统一 identity、private task、flow actor 和 assignment 迁移；test_memory_consistency_audit.py 与 test_unified_management_adapters.py 组合结果为 33 passed、1 warning。

### 继续完善记录（U2 当前边界）

- 统一审核重试已经通过活动用户主体解析接入；审核管理入口现支持流程发布者和组织 ACL 成员，统一教师只能读取其组织 ACL 范围内的组织可见流程。
- 组织授权成员作为审核者已接入四个审核入口；重复 operationId 的同内容重放和异内容冲突已接入。审核退回后由下一次学生提交递增 attempt_no，并以当前提交快照替换旧证据；真实组织成员 API 组合验收仍待 U5。
- U2 组织审核者授权已接入四个审核入口：列表、详情、通过和退回均把统一教师主体传入 manual_reviews；发布者保持直接授权，组织可见流程按 published visibility_org_ids_json 与组织成员/祖先范围校验，私有流程和非匹配成员拒绝。定向管理与审核回归为 34 passed、1 warning。
- 当前 U2 只关闭了统一会话到审核重试作业的主体适配，不代表审核闭环完成。

### 继续完善记录（U3 Excel 入口主体适配）

- Excel 记忆状态、失败重试、下载、下载回执和复制确认入口现在通过统一用户主体解析活动历史学生账号，再复用现有安全 Excel 服务。
- 未映射或已撤销分配仍会在主体解析阶段失败，不会猜测学生外键；答题卡填写、评分、成绩导出和任务版本快照已由统一执行器处理，Excel导入/填写与组织成员结果授权仍未放行。
- 本轮 student_flows py_compile 通过，定向测试 12 项通过。
- U3 已接入答题卡统一执行器：草稿与提交保存可见性上下文，提交绑定发布版本和分配修订，教师管理入口使用统一流程主体，结果导出复用冻结提交快照；Excel 记忆任务现绑定发布版本、模板指纹和 assignmentRevision，结果导出支持发布者或组织 ACL 成员。Excel真实导入/填写处理器和双账号组合验收仍缺。

### 继续完善记录（U4 完成事件顺序）

- 当发布者与接收者是同一统一用户时，不再重复写入 task.submission_received；task.submitted 和 task.completed 保持连续尾部事件，避免同一主体收到重复接收通知。
- 统一登录与流程回归测试 12 项全部通过，相关模块 py_compile 通过。
- 不同发布者与接收者之间仍保留 task.submission_received；旧流程 flow.completed 已完成抽取侧适配并保留原始来源。统一任务撤权后的时间线、记忆领取、来源读取和图谱读取均已有实时失效校验；历史来源补偿仍需 U5 双账号验收。

### 继续完善记录（U2 审核退回与幂等）

- 人工审核请求新增可选 operationId，审核记录保存节点级操作号并建立唯一约束。相同操作号和相同证据、评语、通过结果会重放原审核记录，不再次发布反馈、推进流程或写入第二条审核记录；同号异内容返回冲突。
- 审核退回后，当前提交仍绑定原 attempt；学生再次提交时沿用现有 submit_node 递增 attempt_no，新的提交快照成为当前证据，旧 evidence hash 不再匹配当前材料。审核作业和记忆来源继续按 s.attempt_no = n.attempt_no 且高于 attempt_reset_no 读取。
- 本轮 test_unified_management_adapters.py、test_memory_consistency_audit.py、test_student_insights.py 和 test_memory_flow_sessions.py 共 83 项通过、1 个既有 Starlette/httpx 弃用警告；相关模块 py_compile 通过。
- U2 仍需真实组织成员 API 双账号验收，以及把退回/补交/撤权组合到 U5 六步日志中；代码层幂等和 attempt 证据边界已完成。

### 继续完善记录（U3 答题卡统一处理器）

- bound_flow_runtime 已接入 answer_sheet 节点的草稿、提交和条件可见性处理。草稿与最终提交均保存服务端可见性上下文；最终提交通过发布版本答案键重新评分，并校验必答题、及格分数和题目快照。
- 同一节点重复提交使用相同幂等键时重放原答题卡尝试，客户端再次携带被可见性规则裁剪的字段不会生成第二次 attempt。提交结果仍按 flowVersionId、assignmentRevision 和当前用户分配读取。
- 答题卡 authoring、迁移、成绩导出和答案策略入口改用统一流程主体解析；非教师统一主体仍拒绝进入教师管理操作。
- 定向验证：test_excel_memory_jobs.py、test_answer_sheet.py、test_answer_sheet_authoring.py、test_answer_sheet_authoring_integration.py、test_unified_management_adapters.py、test_workflow_capabilities.py 共 122 passed、1 warning。Excel状态/重试等旧兼容入口仍需要真实统一任务版本和接收者 ACL 验收，U3 不关闭。

### 继续完善记录（U3 Excel 版本与组织授权）

- Excel 记忆任务快照新增 assignmentRevision，并在队列复用、worker 完成回写和下载前重新核对。分配撤销、重新绑定或修订变化会使旧任务和旧产物重新排队，不能继续作为当前接收者的填写副本。统一执行器提交 automatic Excel 节点时复用模板下载、记忆副本生成和复制确认闸门，不能绕过旧学生入口的提交前置条件。
- 答题卡成绩导出不再只接受流程 owner。发布者仍可直接读取，组织可见流程的组织成员按统一用户组织 ACL 读取；私有流程和非成员继续返回资源不存在。
- 定向验证：test_excel_memory_jobs.py、test_answer_sheet_authoring_integration.py、test_unified_management_adapters.py、test_workflow_capabilities.py 共 31 passed、1 warning。
- U3 尚未关闭：Excel真实导入/填写处理器和发布者/组织成员双账号端到端日志仍待完成。

### 继续完善记录（U3 Excel 任务版本锚定）

- Excel 记忆任务目标现在保存 assignmentRevision，队列复用、worker 完成回写、下载和复制确认均沿用同一发布版本与分配修订。重新绑定或撤销分配后，旧任务会重新排队，旧副本不会继续作为当前填写文件。
- 真实 XLSX 处理器生成的记忆填写副本现在同时写入 taskVersionId、assignmentRevision、sha256、byteSize 和 ETag；表单/工作簿记忆填写的目标快照也携带分配修订，提交前会重新校验。
- 本轮验证：Excel 状态/任务、答题卡 authoring、统一管理适配、能力注册和工作簿填写定向测试 47 passed、1 warning，相关模块 py_compile 通过。
- U3 仍未关闭：还需用真实统一会话分别执行发布者和组织成员的导入、填写、下载/确认、提交，并保留发布者事件与接收者结果可见性的双账号端到端日志。

### 继续完善记录（U3 导出 ACL 与双账号审计）

- 通用资料导出队列现在在创建、列表、标记已读、下载和安全重建时统一校验发布者或组织 ACL 成员；组织成员不再因为流程历史 owner 字段而被拒绝。
- 导出任务保存 owner_user_id + owner_user_generation 快照，后台 worker 按该代次重新恢复 reviewer；代次撤销或变化时任务不能继续打包旧流程材料。
- 导出下载写入不含提交正文的 workflow_export_downloaded 审计记录，记录 taskVersionId、统一用户主体和 publisher/reviewer 关系，发布者与组织成员可形成可核对的双账号日志链路。
- 本轮验证：账户登录 12 项、Excel/答题卡/管理适配/能力注册 31 项，共 43 passed、1 warning；U3 还需补真实组织成员账号的浏览器级 Excel 导入、填写、提交和撤权后读取日志。

### 继续完善记录（文件命名与学生身份核验）

- 文件节点新增可选 `fileIdentityRule` 配置，支持 `{{学号}}`、`{{姓名}}` 文件名模板。
- 文件名校验由服务端完成，学号和姓名来自当前已授权学生账号。客户端提供的身份字段不会参与授权或校验。
- 文件名规则支持严格拦截和上传提醒。模板扩展名仍由模板或上传格式决定，规则不能绕过原有文件类型和大小限制。
- 学生上传界面显示按本人账号展开后的命名建议。提醒模式返回 `filenameWarnings`，不会改变文件存储摘要或审核结果。
- 正文身份核验只匹配文档观测中明确标注为“学号”或“姓名”的字段。自由文本不会被推测为身份，账号字段不会写入普通记忆候选。
- 正文身份不一致会进入文件审核冲突。启用的身份字段缺失时保持未完成，不能自动通过。
- 已同步更新发布参数接口、文件上传上下文、统一流程配置校验、V3 文件审核输入和学生端提示。
- 实施说明见 `docs/file-identity-verification-implementation-2026-12-23.md`。

本轮验证：文件身份规则与正文显式身份字段定向测试 36 项通过，后端 Python 语法检查通过，前端 TypeScript 与 Vite 生产构建通过（5177 个模块）。全量记忆审核回归仍有旧测试夹具缺少 `flow_roster_entries.binding_state` 的环境错误，该错误与文件身份功能无关。

### 当前范围评审校正

文件命名和正文身份核验属于 U1/U2 的补充能力，不能单独视为 U1 或 U2 完成。文件扫描集合、审核脚本、统一文件快照撤权、组织成员双账号端到端验收以及服务器安装仍需按原退出规则完成。

### 继续完善记录（统一模板下载闭环）

- 统一接收者现在可通过 `userId + userGeneration` 下载文件节点模板。
- 模板下载会在同一校验链路内确认活动账号、绑定名单、分配代次、节点状态和发布版本，不能通过猜测历史学生账号绕过授权。
- 模板下载回执支持统一用户写入，并在写入前重新校验绑定状态，撤权竞态不会留下有效下载记录。
- 普通文件节点仅配置 `templateAsset` 时不再被 `task_asset_snapshot` 能力缺口阻断；`referenceAsset`、公告和其他内容资源仍保持能力保护。
- 新增能力回归覆盖模板-only 放行和参考资源继续阻断。

本轮验证：`test_workflow_capabilities.py` 10 项通过，相关后端模块 `py_compile` 通过。U1 的扫描审核、补交端到端和双账号撤权日志仍未关闭。

### 继续完善记录（统一审核步骤与补交闭环）

- 统一执行器现在接受文件/确认节点的 `fileReviewSteps`：扫描集合先校验模板文件名，再冻结到提交快照并绑定 `submission_id`；结构化步骤写入 `audit_runs`，由现有 `file_review_tasks.enqueue_steps` 生成 `audit_jobs`。
- 文件节点显式配置 `manual` 步骤时恢复人工审核入口；`has_manual_review` 不再用节点类型推断隐私，只有确实配置人工步骤才进入教师审核。人工审核查询同时读取流程的 `owner_id`、`visibility` 和 `visibility_org_ids_json`，组织 ACL 判断不再因缺列报错。
- 退回后的文件/确认节点允许重新保存草稿和提交；新提交递增 attempt，旧审核证据按当前 attempt 失效。仅配置人工步骤的节点不会因缺少 AI 作业而无法审核。
- 新增 `unified_task_completion.record_task_completed`：审核作业或人工审核使流程完成时，为统一接收者写入一条幂等的 `task.completed`，重复完成通知不会重复写入。
- 统一能力诊断放行结构化审核步骤；无步骤的强制人工审核仍返回 `manual_review` 缺口，未规范化的 `scanAuditEnabled` 仍返回 `scan_audit` 缺口。
- 旧文件测试夹具补齐注册名单、手机号、视觉审核模型卡和旧身份开关，避免把环境前置误判为产品回归。

本轮验证：`test_unified_review_steps.py` 3 项、`test_workflow_capabilities.py` 14 项、`test_flow_files_api.py` 5 项，合计 22 项通过，1 个既有 Starlette/httpx 弃用警告。未执行真实视觉审核 worker、组织成员双账号 API、撤权后的旧附件与事件组合验收；U1/U2 仍未关闭。

### 继续完善记录（组织审核 ACL、撤权与审核完成）

- 组织成员审核路径补齐了流程 ACL 字段读取，并将审核者身份继续传入人工反馈草稿、发布、附件上传和删除；组织成员不再只能查看审核详情、却在通过或写入反馈时因缺少发布者身份返回 404。
- 新增组织成员双账号 API 验收：管理员创建组织并加入第二位教师；发布者发布组织可见流程后，组织成员可以查看并批准人工审核，非成员管理员被拒绝。
- 新增撤权验收：人工审核通过并完成流程后撤销名单，旧实例读取、旧附件下载和人工审核详情均返回不存在/无权；统一事件账本写入一条 `task.access_revoked`。
- 新增审核完成验收：扫描审核作业从运行态完成并返回通过后，节点与流程完成，且只写入一条统一 `task.completed`。
- 新增多节点验收：表单提交后文件节点解锁，文件人工审核通过后流程完成；只有最终完成时写入一条 `task.completed`。
- 定向回归：`test_unified_review_steps.py` 7 项、`test_workflow_capabilities.py` 14 项、`test_flow_files_api.py` 5 项、`test_unified_management_adapters.py` 5 项，合计 31 项通过，1 个既有 Starlette/httpx 弃用警告。
- 修复已有本地数据库启动失败：`audit_manual_reviews.operation_id` 唯一索引原先由基础 SCHEMA 在迁移加列之前创建。移除基础 SCHEMA 中的索引，统一由迁移步骤在加列后创建；旧库和全新测试库均可初始化。
- 本地 `bash deploy/run_dev.sh` 启动验证通过：`GET /api/health` 返回 200 与 `{"status":"ok"}`，`/student` 和 `/login` 均返回 200；当前开发服务保持运行（后端 127.0.0.1:9000，前端 127.0.0.1:6173）。

仍未关闭：真实视觉审核模型调用和 worker 重试链、统一教师作为文件/扫描接收者、Excel 真实导入填写与组织成员双账号组合、U5 六步验收日志和服务器安装。

### 继续完善记录（统一教师接收文件与扫描）

- 新增 `receiver_uploaded_files` 和 `receiver_template_download_events`，以 `receiver_user_id + receiver_user_generation` 记录无历史学生账号的统一教师文件、扫描件和模板下载回执；学生接收者继续使用既有 `student_uploaded_files`。
- 文件上传、扫描上传/排序/删除、模板下载、文件下载和统一执行器提交均按接收者是否存在历史学生账号分流；统一教师现在可以下载模板、上传文件或扫描件、提交并完成流程。
- 教师接收者的文件/扫描提交继续校验活动分配、节点状态、模板文件名、文件类型、大小、扫描页数和扫描顺序，并绑定当前 `submission_id`；完成后写入统一 `task.completed`。
- 教师接收者的审核步骤和扫描审核仍返回 `receiver_review` 能力缺口；发布者导出、进度视图和人工审核读取尚未纳入 receiver 文件表，不能视为全量统一。
- 新增两项教师接收验收：模板下载后上传文件并提交、下载本人已通过文件；模板下载后上传扫描件并提交。定向回归合计 33 项通过。

- 账号删除预览与清理纳入 `receiver_uploaded_files`、`receiver_template_download_events`，并在共享存储键检查中保护 receiver 文件；统一教师接收的文件不会在账号删除后遗留。

本轮验证：`test_unified_review_steps.py` 9 项、`test_account_login.py` 12 项，合计 21 项通过；此前同一工作树的 33 项定向回归通过。教师接收者的审核、发布者导出和进度视图仍未纳入 receiver 文件表，不能视为全量统一。

仍未关闭：教师接收者的审核/扫描审核与发布者导出、真实视觉审核 worker 重试链、Excel 真实导入填写与组织成员双账号组合、U5 六步验收日志和服务器安装。

### 继续完善记录（教师接收者审核、导出与重试链）

- 新增 `submission_files.py`，按 `submission_id` 合并 `student_uploaded_files` 与 `receiver_uploaded_files`，供审核证据、审核材料、有效文件修订、人工反馈附件和发布者导出统一读取。
- 教师接收者的审核步骤和扫描审核已接入：移除 `receiver_review` 阻断；人工审核列表、详情、通过、退回和反馈附件支持 `student_account_id IS NULL` 的接收者；审核证据和审核材料读取 receiver 文件；历史学生账号为空时跳过仅适用于学生的记忆会话回写。
- 发布者导出支持组织成员和教师接收者：非私有的确认/扫描节点导出包含接收者姓名、模板下载回执和 receiver 扫描件；进度视图此前已按接收者输出。`file` 节点仍按 `private_submission` 设计不进入节点导出和资料归档，不能把该产品边界误记为 receiver 读取缺口。
- 视觉审核步骤任务启用重试预算：`create_audit_job` 对步骤任务设置 `max_retries=3`；`fail_audit_job` 按 1/5/15 秒退避回到待处理，超过预算后置为失败并将节点/提交标为 `audit_error`。新增教师接收扫描审核的重试与最终失败验收。
- 统一学生 Excel 记忆入口验收：真实 XLSX 模板发布后，统一学生会话可读取 Excel 记忆状态、下载原模板并写入下载回执。真实记忆填写 worker 已有独立测试，但该测试当前只用基础 `SCHEMA`，缺少 `assignment_revision`、`assignment_id`、`user_id`、`authoring_mode` 等迁移列，本轮未通过；产品数据库由迁移补齐这些列。教师接收者仍没有历史学生账号，自动 Excel 提交继续返回 `UNSUPPORTED_CAPABILITY`。
- 组织成员双账号审核已有独立 API 验收；本轮未新增组织成员 Excel 双账号日志。
- 本轮验证：`test_unified_review_steps.py`、`test_workflow_capabilities.py`、`test_flow_files_api.py`、`test_unified_management_adapters.py`、`test_excel_memory_jobs.py` 合计 43 项通过，1 个既有 Starlette/httpx 弃用警告；相关模块 `py_compile` 通过。

仍未关闭：教师接收者自动 Excel 与组织成员 Excel 双账号日志、真实视觉模型 API 调用验收、U5 六步验收日志和服务器安装。

### 继续完善记录（统一教师角色业务可用性）

- 统一教师接收者已覆盖主业务链：任务/流程列表、进入、草稿、提交、撤回、补交、文件与扫描上传、模板下载、文件下载、人工审核、扫描审核、审核重试、发布者导出和 Excel 节点手动填写。
- 审核重试按接收者分配解析，不再只查历史学生账号；教师接收者重试失败审核后回到 `reviewing`，并可继续完成流程。
- 浏览器下载支持教师接收者的文件和模板：`downloads/file` 回退 receiver 文件，`downloads/template` 使用 receiver 模板回执；不再只支持历史学生文件。
- 自动 Excel 节点对教师接收者改为手动填写路径：允许下载模板、上传填写后的 XLSX 并提交，不再因缺少历史学生账号返回 `UNSUPPORTED_CAPABILITY`；学生记忆副本仍只适用于有学生主体的接收者。
- 学生个人记忆预填、记忆审核标注和学生进度汇总仍以学生主体为业务对象，不向教师角色伪造学生主体；同一用户拥有学生账号时通过学生身份进入。
- 本轮验证：`test_unified_review_steps.py`、`test_workflow_capabilities.py`、`test_flow_files_api.py`、`test_unified_management_adapters.py`、`test_excel_memory_jobs.py` 合计 44 项通过，1 个既有 Starlette/httpx 弃用警告。

仍未关闭：学生个人记忆类功能对统一学生主体的完整验收、组织成员 Excel 双账号日志、真实视觉模型 API 调用验收、U5 六步验收日志和服务器安装。

### 继续完善记录（统一学生记忆与下载可用性）

- 统一学生的填写参考预览、在线心跳和学生进度汇总不再直接返回能力缺口：通过统一用户解析活动学生主体后复用既有处理器；教师接收者没有学生主体时，心跳返回成功、进度返回空快照。
- 浏览器下载支持统一学生和教师接收者的填写参考与反馈附件：参考优先按 receiver 分配读取，反馈附件按 receiver 分配校验；文件、模板、参考、反馈四类下载均不再因统一身份被统一阻断。
- 教师接收者新增 receiver 填写参考读取；统一学生仍回退历史学生参考读取。
- 本轮验证：统一学生/教师、能力注册、文件、管理适配和 Excel 状态共 45 项通过，1 个既有 Starlette/httpx 弃用警告；相关模块 `py_compile` 通过。
- 更宽 legacy workflow 回归仍有既有失败（注册 allowlist 前置、旧断言与当前发布语义不一致），本轮未将其归因于统一角色适配，也未声称全系统回归绿灯。

仍未关闭：legacy workflow 回归清理、组织成员 Excel 双账号日志、真实视觉模型 API 调用验收、U5 六步验收日志和服务器安装。

### 继续完善记录（草稿保存语义与旧工作流回归）

- 草稿保存改用 `validate_flow_draft`：允许未完成扫描审核、循环 DAG 和已发布节点之间的连线编辑；删除已发布节点仍在草稿保存时拒绝。发布、修订影响和发布校验继续执行完整 `validate_flow_config(require_publishable=True)`。
- 发布流程先比较 `expectedDraftConfigHash`，再执行 DAG/审核脚本等完整校验；草稿哈希过期时优先返回 `409 草稿已变更，请重新确认修订影响`，不再先被循环 DAG 等 422 覆盖。
- 旧工作流回归从 10 passed / 27 failed 改善到 13 passed / 25 failed；`test_incomplete_scan_audit_can_be_saved_as_draft_but_not_published` 和 `test_republish_checks_stale_hash_before_validating_changed_dag` 已通过。
- 剩余旧工作流失败主要集中在注册 allowlist 前置（403）、旧断言对草稿/修订行为的预期以及测试环境；这些失败不是统一教师/学生入口的阻断。

仍未关闭：legacy workflow 回归清理、组织成员 Excel 双账号日志、真实视觉模型 API 调用验收、U5 六步验收日志和服务器安装。

### 继续完善记录（已发布节点参数归属与测试环境对齐）

- 依据 `docs/superpowers/specs/2026-10-15-node-config-consolidation-design.md`，已发布节点的 `title/requirement/startAt/deadlineAt` 由专用参数接口实时修改；整份草稿保存保留服务端最新参数，避免旧页面覆盖。测试改为通过 `form-parameters` / `confirmation-parameters` / `file-parameters` 验证真实编辑路径。
- 修复普通确认节点被草稿保存无端写入 `fileReviewSteps: []` 的问题，减少无意义配置漂移。
- 草稿校验继续放宽：允许悬空连线，发布和修订影响仍严格拒绝非法 DAG。
- 测试环境补齐注册 allowlist、学生手机号绑定和教师/学生会话切换，避免旧工作流用例在进入业务前被 403 阻断。
- `tests/test_workflows.py`：**23 passed**；统一角色定向回归：**45 passed**。
- `tests/test_workflow_republish.py` 仍有 14 条失败：这些旧用例用已发布节点的标题/要求/布局变化触发新版本，而当前设计把这类修改定义为实时参数、不再触发版本迁移。要恢复它们，需要把用例改成结构性变更（如新增节点/连线）并调整节点断言，而不是放宽草稿覆盖保护。

仍未关闭：legacy workflow 回归清理、组织成员 Excel 双账号日志、真实视觉模型 API 调用验收、U5 六步验收日志和服务器安装。

### 继续完善记录（统一参考材料下载）

- 统一执行器不再把文件/确认节点的 `referenceAsset` / `referenceAssets` 判为缺少处理器；模板和填写参考均可通过统一入口读取。
- 统一教师接收者和统一学生均新增参考材料下载验收：API 下载与浏览器另存均通过 receiver 分配或历史学生主体校验。
- 内容图片和公告附件仍保持能力保护，因为当前 `*_for_user` 读取只解析历史学生主体，教师接收者尚无对应的 receiver 资源读取处理器。
- 本轮验证：统一角色、能力注册、文件、管理适配和 Excel 定向组合 **46 passed**。

仍未关闭：内容图片/公告附件的 receiver 读取、legacy workflow 回归清理、组织成员 Excel 双账号日志、真实视觉模型 API 调用验收、U5 六步验收日志和服务器安装。

### 继续完善记录（教师接收者个人记忆自动填写与统一用户发布）

- 教师接收者现在可以读取自动 Excel 记忆状态、下载原件、提交下载回执并重试准备任务。模板下载回执写入 `receiver_template_download_events`，与统一接收者身份同键，不再回退历史学生外键。
- 记忆主体对教师接收者使用 `user:{userId}:{userGeneration}`，只记录该用户本人的行为、下载与填写结果，不引入任务共享记忆。
- 已验证任意有效统一用户（含统一学生）都能创建草稿、导入名单并发布任务。
- 本轮验证：统一角色、能力注册、文件、管理适配、Excel 与旧工作流组合 **71 passed**。

仍未关闭：内容图片/公告附件的 receiver 读取、数据迁移执行、legacy workflow 回归清理、组织成员 Excel 双账号日志、真实视觉模型 API 调用验收、U5 六步验收日志和服务器安装。

### 继续完善记录（统一数据迁移对账）

- `deploy/migrate_unified_users.py` 的 `preview`、`apply` 和 `verify` 现在同时盘点统一业务资源：流程发布者、名单接收者、实例分配、学生文件、统一接收文件、任务文件快照、流程资源、个人云盘和记忆来源。
- 对账项包括发布者缺失、绑定名单缺少接收者、实例缺少主体或分配、旧文件/资源/云盘/记忆归属未映射、接收文件归属无效和外键违规；`verify` 存在任一项时返回 `ok: false` 并以非零退出。
- preview/apply/verify 排除 `account_kind = 'preview'` 的演示账号，避免把预览数据误判成真实用户缺口；正常账号按运行中的统一会话映射回填。
- 本地库已执行 `preview → apply → verify`：正常账号 7 个全部通过，资源对账 `issues: []`，`foreignKeyViolations: 0`，`ok: true`。
- 新增 `test_unified_migration_reconciliation.py` 覆盖资源缺口、演示账号排除、只读预览、重复预览一致性和旧账号无锚点 schema。
- 仍未关闭：legacy workflow 回归清理、组织成员 Excel 双账号日志、真实视觉模型 API 调用验收、U5 六步验收日志和服务器安装。

### 继续完善记录（公告与内容资源的统一接收者读取）

- 统一执行器不再以 `task_asset_snapshot` 占位阻断内容图片和公告资源；这些资源由发布版本快照与统一接收者路由共同解析，模板、参考文件、公告附件、公告图片和答题卡图片均按当前用户绑定与版本读取。
- 新增教师接收者内容资源解析：校验名单绑定状态、接收者用户代次、教师账号状态、发布版本与资源引用，不伪造历史学生外键。
- 公告附件元数据和下载、公告图片和内容图片接口在统一会话下先按原学生锚点解析，失败后按教师接收者解析；统一学生与教师接收者均只能读取本人绑定流程版本的资源。
- 新增教师接收者公告附件、公告图片和统一执行器进入验证；定向资源、能力、答题卡与迁移对账组合 **50 passed**，复核资源能力与迁移对账 **19 passed**。
- 仍未关闭：legacy workflow 回归清理、组织成员 Excel 双账号日志、真实视觉模型 API 调用验收、U5 六步验收日志和服务器安装。

### 收尾记录（资源授权加固与迁移对账边界）

- 统一教师接收者的内容图片和公告附件解析增加 `r.flow_id = v.flow_id` 条件，避免实例的 `assignment_id` 跨流程错配时通过另一流程的有效名单读取资源；与历史学生路径的流程级名单校验保持一致。
- 三处统一资源入口改用 `unified_content_asset` 和 `unified_announcement_file` 共用解析函数，保持“先学生锚点、后教师接收者锚点”的顺序和原 404 语义。
- 新增负向验收：非接收教师读取 404、跨流程 assignment 错配读取 404、名单撤权后读取 404；公告附件与内容图片共用同一套授权边界。
- `deploy/migrate_unified_users.py` 的任务文件快照从仅盘点改为关系校验：孤立节点、提交归属不一致、版本归属不一致、实例版本与快照版本不一致分别计入 `TASK_FILE_*` 问题码；缺少相关表或列时该项跳过，兼容旧库。
- 明确 `preview` 为只读信息报告，存在缺口时仍退出 0；`apply` 和 `verify` 返回 `ok` 并以非零退出表示存在缺口，服务器迁移应以 `verify` 作为门禁。
- `resource_inventory` 的发布者、名单、实例、云盘和资源归属仍以统一锚点是否为空为主，不逐一验证统一用户是否仍存在或处于 active；`receiver_uploaded_files` 验证账号存在性。这是本轮明确的“锚点完整性”边界，不等于全量引用完整性。
- 清理 `bound_flow_runtime.py` 未使用的 `node_by_key` 导入。
- 本轮验证：`test_unified_review_steps.py`、`test_unified_migration_reconciliation.py` 和 `test_workflow_capabilities.py` 定向组合 **38 passed**（1 个既有 Starlette/httpx 弃用警告）；改动模块 `py_compile` 通过。完整后端测试套件未执行。
- 仍未关闭：legacy workflow 回归清理、组织成员 Excel 双账号日志、真实视觉模型 API 调用验收、U5 六步验收日志和服务器安装。

### 继续完善记录（旧式人工审核兼容）

- `domain/file_review_steps.py` 新增 `legacy_manual_steps` / `apply_legacy_review_steps_to_config`：对没有 `fileReviewSteps` 的 file/confirmation 节点，如果配置了 `manualReview` 或 `autoApprove=False`，按只读视图合成一个稳定的 manual 审核步骤；空中列表同样归一化。
- 统一执行器 `bound_flow_runtime` 在进入流程、草稿/提交和能力诊断前应用该视图；人工审核仓库 `file_reviews.has_manual_review` 和证据步骤索引同步识别旧式配置，避免运行时与教师审核界面各自判断。
- 新合成的步骤只用于运行时和审核 UI，不回写发布版本、不改历史配置；同一旧节点再次提交时步骤 ID 稳定，不会产生重复审核结构。
- 仍保持门禁：form 节点的 `manualReview`/`autoApprove=False`、`auditScriptId` 无步骤、`scanAuditEnabled` 无步骤、`memoryFill` 和动态正文。
- 新增 `test_unified_legacy_manual_review_steps_are_synthesized`（统一学生旧式人工审核通过并完成流程）以及教师接收者的 legacy/structured 双参数用例；`test_workflow_capabilities.py` 改为接受 file 旧式人工审核、继续阻挡 form 旧式人工审核。
- 本轮验证：`test_unified_review_steps.py` 与 `test_workflow_capabilities.py` 组合 **37 passed**（1 个既有 Starlette/httpx 弃用警告）；完整后端测试套件未执行。
- 仍未关闭：legacy workflow 回归清理、组织成员 Excel 双账号日志、真实视觉模型 API 调用验收、U5 六步验收日志和服务器安装。

### 继续完善记录（旧版节点级审核脚本兼容）

- `legacy_review_steps` 进一步识别 file/confirmation 节点的节点级 `auditScriptId`：没有结构化步骤时合成旧式 `['ai']`，同时配置 `manualReview` 时合成 `['ai', 'manual']`；统一执行器复用既有旧式审核作业路径（`audit_runs` + `step_index IS NULL` 的 `audit_jobs`）。
- 节点级审核脚本仍沿用发布时已冻结的脚本参数、生成代次和策略；运行时归一化不回写发布快照，也不改变旧入口行为。
- 保持门禁：`scanAuditEnabled` 无步骤、`memoryFill`、动态正文、form 的旧式人工审核仍不支持；教师手动批准旧式 AI 作业的路径未冒充为顺序审核。
- 新增 `test_unified_legacy_audit_script_submission_and_completion`：旧式脚本提交后生成 `audit_runs ['ai']` 和 `step_index IS NULL` 的作业，完成作业后节点与流程通过；能力测试新增节点级审核脚本放行断言。
- 本轮验证：`test_unified_review_steps.py` 与 `test_workflow_capabilities.py` 组合 **39 passed**（1 个既有 Starlette/httpx 弃用警告）；完整后端测试套件未执行。
- 仍未关闭：legacy workflow 回归清理、组织成员 Excel 双账号日志、真实视觉模型 API 调用验收、U5 六步验收日志和服务器安装。

### 继续完善记录（表单记忆填写与旧版扫描审核）

- 移除统一执行器的 `memoryFill` 能力门禁。统一学生通过既有 `student_memory_fill` 路由和 `student_account_for_actor` 解析历史学生主体，`memory-fill/prefill` 返回 200；教师接收者没有学生主体时预填返回 403，但表单/手动 Excel 仍可正常提交并完成流程。
- `legacy_review_steps` 新增旧版 confirmation 扫描审核兼容：读取 `scanAuditEnabled`/`scanAuditMode`/`scanAuditPrompt`/`scanAuditThreshold`，复用 `image-visual-audit` 或 `image-visual-score-audit` 的默认参数与模型卡，合成结构化步骤；新发布版本原本已在发布时归一化，本次补齐旧发布快照的运行时视图。
- 保持门禁：动态正文 `contentTemplates`、form 节点的旧式人工审核；教师接收者的个性化记忆内容仍按学生主体边界处理。
- 新增统一学生 `memory-fill/prefill` 与手动提交、教师接收者预填 403 后手动提交、旧版 pass_fail/score 扫描审核放行测试；`test_unified_review_steps.py` 与 `test_workflow_capabilities.py` 组合 **42 passed**（1 个既有 Starlette/httpx 弃用警告）。
- 仍未关闭：legacy workflow 回归清理、组织成员 Excel 双账号日志、真实视觉模型 API 调用验收、U5 六步验收日志和服务器安装。

### 继续完善记录（动态正文统一接收）

- 移除统一执行器对 `contentTemplates` 的 `description` / `requirement` 能力门禁；动态正文由发布版本快照和现有 `content_template_jobs` 队列解释，不再阻止统一会话进入流程。
- 内容读取入口改用 `get_workflow_receiver`：统一学生通过 `read_receiver_content` 解析活动历史学生主体后复用 `read_content`，读取本人真实个性化正文；旧学生入口保持原路径。
- 教师接收者没有学生记忆主体时只返回发布时编译的模板 fallback（变量默认值/“未提供”），并附带 `personalization: unavailable` 标记；不读取、不返回任何学生真实记忆或个性化渲染结果。
- 新增 `read_catalog` 只读 JSON owner 命令供 fallback 读取；catalog 缺失或来源变化时在 API 进程按当前发布快照重新编译 fallback，仍受目标节点可见性、名单绑定、接收者代次和教师账号状态校验。
- 前端 `PersonalizedContent` 识别 `fallback` 状态，显示“当前账号没有学生记忆，以下为模板默认内容”并停止轮询；统一学生仍按 queued/partial/ready 轮询刷新。
- 新增统一学生真实动态正文、教师接收者 fallback、撤权后 404 测试；`test_unified_review_steps.py` 与 `test_workflow_capabilities.py` 组合 **44 passed**；前端 TypeScript/Vite 生产构建通过。
- 当前统一执行器主要配置门禁已清空；form 节点的旧式人工审核仍按 `flow_import` 的无效配置处理。
- 仍未关闭：legacy workflow 回归清理、组织成员 Excel 双账号日志、真实视觉模型 API 调用验收、U5 六步验收日志和服务器安装。

### U5 本地验收记录（2026-12-24，隔离合成数据）

- 新增 `backend/tests/test_unified_u5_acceptance.py`，在临时 SQLite、合成教师/学生/流程上执行，不读写真实业务数据。
- 覆盖：
  - 统一学生与统一教师接收者分别办理同一流程：表单 → 条件分支 → 文件人工审核 → 确认完成；
  - 审核退回、重新提交、批准、撤回已批准提交、再次提交与完成；
  - 撤权后实例、文件、人工审核和旧兼容入口均拒绝读取，并写入 `task.access_revoked`；
  - 旧 `oa_session` 学生入口读取同一实例与统一入口状态一致；
  - 截止时间为过去的节点提交被拒绝；
  - 配置模型连通性探测。
- 结果：`test_unified_u5_acceptance.py` 在 `MOYIN_ACCEPTANCE_REAL_MODEL=1` 下 **3 passed**；与 `test_unified_review_steps.py`、`test_workflow_capabilities.py`、`test_unified_migration_reconciliation.py` 组合 **51 passed**（1 个既有 Starlette/httpx 弃用警告）。`py_compile` 通过；本地 `9000/api/health` 为 ok，`6173/student` 与 `/login` 均 200。
- 真实模型：本机 `.env` 存在 `ASSISTANT_CHAT_*` 的 Key 和模型，`assistant_chat_enabled=false`；验收测试仅在进程内临时开启并调用固定合成 JSON 提示，确认连通性，未改 `.env`、未发送真实学生数据，也未验证审核模型卡的业务语义。
- 未覆盖：真实浏览器视觉、企微/QQ 实收、真实记忆语义映射、真实视觉审核 worker、主流程内 Excel 节点（由既有 Excel 定向测试覆盖）、服务器迁移与线上数据。
- 结论：本地 API/数据库级 U5 主链通过；不能据此宣称线上验收或真实客户端验收完成。
