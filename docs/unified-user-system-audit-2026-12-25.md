# 统一用户强约束下的全系统评估

> 2026-12-30 最新跟进：单一管理员、Bot 能力补齐及未完成收尾已汇总至[统一管理员与 Bot 跟进表](unified-admin-bot-followup-2026-12-30.md)。按该表的任务编号去重跟进；本文保留历史发现与验证证据。


评估日期：2026-12-25。结论：**统一用户基础已经存在，但全系统尚未完成统一；部分接口成功是通过跳过、降级或旧主体适配实现，不能作为能力一致性验收。另有一处已用隔离模拟数据复现的 P0 身份授权问题，应首先修复。**

修复进度（2026-12-29）：P0 的审核与导出授权修复已有前序本地工作；P1-01 已将无旧账号外键的统一接收用户接入流程 Session、提交/草稿归档、附件证据读取、模板下载操作、审核事件和历史回填队列，但真实抽取回执、预填、图谱及完整来源覆盖仍未验收。P1-02 已完成动态内容、自动表单预填、显式记忆填写/apply 及一致性确认的 canonical 用户路由：无旧学生外键的统一接收者按 `userId + userGeneration` 和有效分配创建作业、读取本人来源并写入 canonical 回执/outbox。P1-02 仍未关闭，原因是 Excel 阶段、复杂审核来源、真实模型/浏览器/worker 重试和全量迁移验收仍开放。

## 1. 本次评估口径

系统只有“用户”。发布、接收、审核是用户在具体资源上的职责；管理权限由 capability 授予。旧凭据来源只能是内部兼容细节，不能决定入口、模型能力、个人记忆、文件处理、后台作业或通知资格。全局主体统一使用服务端解析的 `userId + userGeneration`，资源权限仍须单独校验。

允许因真实数据、用途授权、用户同意、任务配置、资源关系而产生行为差异。例如没有可用记忆可以留空，未获审核授权应拒绝；不允许因为旧账号类型而拒绝预填，或绕过本应执行的审核步骤。旧物理表可以分阶段保留，不能把创建虚假旧凭据作为新业务的前置条件。

本轮是状态评估和规范调整，未修改产品代码、修复漏洞、重启服务或部署。源码基线为 `feat/visual-redesign`、HEAD `dfeb999`，评估同时读取了现有未提交改动。既有改动包括归档适配、审核运行器、相关测试及依赖文件；均予以保留，不能把 HEAD 单独当作本轮所评工作树。

覆盖方式：

- 对 API 路由做静态清单，并检查主要业务仓储、后台 worker、前端入口和 AstrBot 插件。清单有 34 个包含 HTTP 装饰器声明的模块、351 条声明；未计算重复挂载别名及动态注册，不能解释为完整有效 URL 数量。模块依赖出现次数也不代表每个端点的最终授权。
- 对 P0 调用真实仓储授权函数进行隔离复核，数据为纯编造，数据库为内存 SQLite，未访问线上数据或网络。
- 其他结论以源码路径和现有测试断言为依据；本轮没有逐功能执行浏览器、真实模型、完整 worker、服务器迁移或外部消息送达验收。

证据：[路由静态清单](../../outputs/unified-user-audit-20261225/route-inventory.json)、[隔离授权复核结果](../../outputs/unified-user-audit-20261225/authorization-collision-probe.json)。输出文件位于仓库相邻的 `outputs` 目录，移交时需一并保留。

## 2. 可复用基础与全业务覆盖结果

已有 `UserContext`、稳定用户与代次、会话复核、组织成员、简单任务资源权限、个人云盘和部分统一事件。这些基础应继续使用，无需整体推倒。统一事件也已接入一部分抽取，不能笼统认定“所有统一用户都没有记忆”。缺口主要在旧业务到这些基础的完整接入。

| 业务域 | 当前可复用部分 | 强约束下的缺口 / 结论 |
| --- | --- | --- |
| 登录、注册邀请、身份与账号安全 | 用户锚点、会话映射及代次校验 | 旧邀请、会话、手机号限制与外部角色参数仍影响行为；所有业务上下文尚未统一 |
| 管理员、数据库管理与用户生命周期 | 管理能力检查、完整备份隐私限制、部分统一资源清理 | 外部管理 API、邀请及重置密码仍按旧类型和数字 ID 寻址；新旧主体命名空间的删除覆盖需要验证 |
| 组织、成员与收件人 | 组织以用户及代次管理，支持成员快照 | 收件 UI、名单模型、导入提示仍区分旧身份；批量选人未完全用户化 |
| 创建、发布、导入与模板 | 大量路由已使用统一 flow actor | owner ID 仍混用；模型连接受旧身份限制；预览仍构造旧身份上下文 |
| 可见范围、分配、任务列表 | `private_tasks` 资源策略和显式分配可复用 | 列表可见不等于所有后续提交、审核、导出采用同一主体 |
| 表单、条件、依赖、撤回及重发布 | 共用版本、实例和节点引擎，已有定向接入 | 仍需按同一用户职责切换验收；旧重发布语义与测试豁免不能作为统一完成依据 |
| 文件、扫描和答题卡 | 基础上传、审核、答题卡创作已有接入 | 两套文件上下文和附着路径；编号含义错配；真实视觉模型与 worker 重试未完整验收 |
| Excel 自动填写、提交门禁 | 已有排队、下载、回执及旧自动填写能力 | 新接收者主体与旧 worker 不兼容，自动门禁有条件跳过；手工提交通过不能关闭 |
| 人工审核与导出 | 路由基本接入统一 actor | **P0：跨旧表数字 ID 碰撞导致底层授权误放行** |
| 个人云盘 | `/me/drive` 所有权及下载权限隔离 | 可保留；需与任务文件统一引用、撤权及删除代次联合验收，不能据此认定任务文件已统一 |
| 归档、时间线与抽取 | 有统一事件、任务完成事件及有限来源抽取 | 原始 session、复杂流程、审核归档、历史来源仍依赖旧主体，部分直接跳过 |
| 记忆填写与一致性审核 | 旧证据校验、严格引用与审核机制可复用 | 入口直接拒绝一种旧凭据来源，自动入队和确认链路依赖旧外键 |
| 动态内容与记忆图谱 | 部分统一读取和统一来源可用 | 内容降级；图谱后台发现、缓存、dirty/ack 与主体仍不对齐 |
| 助手、活动记录及自动分析 | 旧助手、观察和评估能力可复用 | 客户端 audience 和旧 cookie 选身份；采集、私有记忆和分析资格仍受旧类型影响 |
| 通知、机器人与外部集成 | outbox、绑定和回执已有基础 | 通知来源查询、提醒、机器人功能、插件归档仍有旧身份限制 |
| 前端、文案、缓存与模型提示 | 统一工作台和部分共同入口 | 角色显示、模型菜单、登录落点、助手 audience、采集开关及部分缓存键仍有差异 |
| 安装、迁移、恢复及部署 | 有历史迁移和更新流程 | 本轮未验证全量旧数据迁移、回退、删除恢复和服务器部署，不能关闭 |

`/api/templates`、`/api/submissions` 等 501 占位接口属于尚未实现的能力；本次不把仅有占位或未见局部依赖声明解释为已证实的数据泄露。

## 3. 按优先级处理的发现

### P0-01：跨表数字账号 ID 被当作同一业务身份

[manual_reviews.py](../backend/app/repositories/manual_reviews.py:20) 的 `reviewer_authorized_for_flow` 将 `userId`、`accountId`、`id` 一起转成字符串与 `flow.owner_id` 比较。旧凭据表各自的数字 ID 没有命名空间，相同数字不代表同一个用户。[export_jobs.py](../backend/app/repositories/export_jobs.py:32) 复用该判断。

隔离复核：私有任务的 `owner_id = "27"`；另一模拟用户 `userId = "u_synthetic_receiver"`、代次为 `g_synthetic_receiver`、旧数字 `accountId = 27`，没有组织或任务授权。真实审核授权函数返回 `True`，导出授权函数返回版本记录，预期均应拒绝。该复核证明底层授权误判；未执行 HTTP 登录、导出 worker 或文件下载，不能扩大为已验证的端到端数据获取。

修复要求：以规范用户及代次解析 owner/reviewer，旧 ID 只经带类型命名空间的可信适配器映射；保持显式组织审核和资源授权。先补不同用户数字 ID 碰撞、不同代次、撤权的拒绝场景，再核对所有 owner 比较及导出消费者。[security.py](../backend/app/services/security.py:225) 的 `flow_owner_id` 仍对不同旧来源返回不同种类 ID，是需一并收敛的根源。

### P1-01：归档修复目前只完成告警止血，个人记忆链路仍存在分叉

- 兼容型 [task_sequence_capture.py](../backend/app/services/task_sequence_capture.py:14) 对无法解析旧主体的旧函数形状仍保留延迟归档分支；统一办理入口由 `bound_flow_runtime` 按用户代次归档，统一接收者的模板、上传和扫描操作也已写入同一 Flow Session。旧兼容分支不能替代 canonical 路径的运行时验收。
- [memory_flow_sessions.py](../backend/app/repositories/memory_flow_sessions.py:115) 已按当前用户锚点和有效分配解析流程 Session；提交、草稿、接收附件、模板/文件操作和人工审核结果均可归档。历史学生 FK 仍作为兼容适配器，不能据此推断复杂来源和所有后台回执已经覆盖。
- [unified_memory_sources.py](../backend/app/repositories/unified_memory_sources.py) 支持统一任务完成事件、非空文本及必要提交锚点；[memory_agent_jobs.py](../backend/app/repositories/memory_agent_jobs.py:201) 已接入这些来源。这是有效进展，但真实抽取回执、复杂节点组合、附件边界、图谱投影和完整历史 session 仍未做全量运行时验收。
- [memory_agent_queries.py](../backend/app/repositories/memory_agent_queries.py:102) 对规范用户和旧数字主体保留不同的来源引用适配器，并在 scope 内复核用户代次；两种引用不能跨 scope 混用。历史映射通过显式 backfill 计划接入，未解析项应保持 deferred。

修复要求：统一事件所有者、来源解析、session 引用及来源水位，按能力契约接入原始归档、抽取、预填和图谱。旧数据通过可审计映射接入，保留原文、来源资格、不可变历史和删除代次；不得伪造一个旧凭据以取得能力。

### P1-02：记忆填写、一致性审核和动态内容的全量运行时验收仍待补齐

- [student_memory_fill.py](../backend/app/api/routes/student_memory_fill.py:340) 已按 unified receiver 分流到 user-pair preview/apply、取消和回执函数；教师预览限制仍按真实预览用途保留。
- [student_memory_consistency.py](../backend/app/api/routes/student_memory_consistency.py:30) 已按 user pair 写确认；[memory_consistency.py](../backend/app/repositories/memory_consistency.py:80) 和 [memory_consistency_sources.py](../backend/app/repositories/memory_consistency_sources.py:221) 对无旧学生 FK 的实例复核当前分配、代次、文件和提交来源。
- [bound_flow_runtime.py](../backend/app/repositories/bound_flow_runtime.py:143) 对无旧 FK 接收者调用 `enqueue_available_user`；填写 worker 和回执保存 canonical pair。兼容学生 FK 仍保留，但不作为 canonical receiver 的能力开关。
- `content_template_jobs.py` 的无旧学生外键分支按规范用户代次加载本人统一任务候选并通过有界 worker 渲染。P1-02 剩余风险集中在真实模型、浏览器、worker 重试、复杂审核来源和全量迁移证据，不能由局部路由测试替代。

修复要求：根据用户、来源权限和实际记忆状态判定；普通接收者与真正预览用途分离。确认必须绑定提交、内容摘要、任务分配及用户代次，保留不可见节点的隐私规则和模型引用验证。

### P1-03：Excel 自动填写的全量运行时证据仍待补齐

本轮已将 canonical receiver 的发现、队列、claim/finish、memory collection、artifact owner 和提交门禁接入规范用户对；`bound_flow_runtime.py` 不再只对旧主体执行自动 Excel gate，`excel_memory_jobs.py` 也不再把 canonical 主体写入旧 `accountId` 后调用旧 `_node_target`。旧账号兼容路径保留。

仍需用真实模型、浏览器下载与确认、worker 重试、正式提交和审核结果核对实际单元格、来源引用、字节摘要和回执，才能关闭本项。

### P1-04：文件物理适配层仍待全量运行时验收

本轮已将 receiver 文件上下文和文件身份规则接入规范用户 pair：学生/教师旧账号只作为带命名空间的属性来源，`user_number/user_name` 是统一上传契约；旧文件表和 receiver 文件表仍作为存储适配层。canonical 上传执行与兼容路径相同的发布文件身份规则，提交、附件读取和撤权继续按 canonical pair 校验。

仍需用真实上传、替换、扫描、正式提交、文档身份审核、撤权和删除代次复演两套物理表的全链路，才能关闭本项。

### P1-05：生命周期的真实删除/恢复验收仍待补齐

本轮已把旧兼容 subject 与历史 `user:{uid}:{generation}` 纳入统一别名解析、extension purge/deletion summary，并将 canonical memory 队列、apply、outbox 纳入 SQL 删除图。旧物理表继续作为兼容适配器，不改变规范用户和代次的授权语义。

服务器级临时数据库验收已覆盖真实 JSON owner、删除预览/启动、SQL 行删除后墓碑别名清理，以及旧代次恢复禁用和新代次隔离。仍需真实 OSS 清理、含文件和在途作业的完整删除/恢复链路验证，才能关闭本项。

### P2-01：创建、模型连接、选人与预览存在旧身份前提

- [model_connections.py](../backend/app/api/routes/model_connections.py:29) 已改为接收服务端 flow actor，并要求规范用户代次；[audit_model_connections.py](../backend/app/services/audit_model_connections.py:37) 为模型卡增加 `owner_user_id + owner_user_generation` 作为主授权条件，旧 `owner_teacher_id` 只作兼容存储。模型卡查询、保存、删除、测试、余额和模型发现均按同一用户对复核。
- [flow_roster.py](../backend/app/api/routes/flow_roster.py:32) 和 [FlowRosterDialog.tsx](../frontend/src/features/academic-flow/FlowRosterDialog.tsx) 的名单字段、单独选人接口仍按旧来源拆分；组织底层用户锚点可沿用。历史名单导入可保留为格式适配，不能限定新选人的业务身份。
- [flow_previews.py](../backend/app/repositories/flow_previews.py:105) 的创建 owner 校验已优先使用发布者 `userId + userGeneration`，旧 `owner_id/teacher_account_id` 只作为预览物理适配。预览会话仍使用旧预览学生行，后续需要把预览主体和会话表彻底改成规范用户对。

验收应覆盖任意用户创建、模型生成、导入、预览、发布、撤回和重发布，核对资源 owner、预览隔离和模型授权。

### P2-02：图谱、助手、活动分析与前端没有采用同一能力开关

- [student_memory_graph.py](../backend/app/api/routes/student_memory_graph.py:44) 已允许统一会话；[memory_graph_projection.py](../backend/app/repositories/memory_graph_projection.py:913) 已处理部分统一来源。图谱 worker 现在能刷新 `student:` 和 `teacher:` canonical subject，且按用户代次构建 bootstrap；前端和缓存仍需全量撤权、dirty/ack、助手上下文验收。
- [ai.py](../backend/app/api/routes/ai.py:76) 由客户端 audience 选择旧 cookie 身份，部分对话与私有记忆能力仅适用于一种来源。[student_observations.py](../backend/app/api/routes/student_observations.py:46) 的时间线、活动和客户端采集依赖旧身份；[extension_worker.py](../backend/app/services/extension_worker.py:28) 的评估发现也未统一。采集同意及默认关闭规则必须保留。
- [App.tsx](../frontend/src/App.tsx:354) 按旧类型检查限制、选择登录落点、禁用 sequence（第 1066 行）及选择助手 audience（第 1163 行）。[ProfilePage.tsx](../frontend/src/features/auth/ProfilePage.tsx:32) 显示旧角色并限制模型菜单；[UnifiedWorkspaceShell.tsx](../frontend/src/features/workspace/UnifiedWorkspaceShell.tsx) 的布局、缓存上下文也需统一核对。

统一后应显示任务职责和实际权限，缓存以规范用户及代次隔离；空数据、未同意、无资源授权应分别表示，不能笼统降级为缺少某种身份。

### P2-03：通知与插件的全量统一仍待补齐

[notification_events.py](../backend/app/services/notification_events.py:75) 现在同时为 canonical receiver user pair 和历史学生 FK 生成发布、审核和截止事件；[bot_outbox.py](../backend/app/repositories/bot_outbox.py) 增加了无旧外键的 `enqueue_event_for_user` 适配。通知来源、重试、回执和插件仍需全量运行时复核。

[bot.py](../backend/app/api/routes/bot.py:298) 的 `_student_id` 直接拒绝另一类用户；[bot_group_flows.py](../backend/app/api/routes/bot_group_flows.py:45) 的发布授权仍依赖旧 owner。[sequence_archive.py](../integrations/astrbot_plugin_moyin/sequence_archive.py:185) 跳过另一来源，插件 `main.py` 的任务、订阅等入口也有相同限制。

[wecom_pairing.py](../integrations/astrbot_plugin_moyin/wecom_pairing.py) 已有一次性配对和绑定快照复核，这些约束应保留；其 account_id 和提示仍围绕旧身份，外部 `user_id` 也不能直接视为应用规范 userId。渠道绑定应关联应用用户及代次，能力基于真实任务授权和用途同意。验收需要 outbox 生成、重试、幂等、回执、解绑和旧代次拒绝；本轮未向外部发送消息。

### P2-04：账号安全和管理入口仍有外部身份分层

[user_identity.py](../backend/app/services/user_identity.py:105) 的手机号限制、[sms_auth.py](../backend/app/api/routes/sms_auth.py:45) 的外部角色参数及旧会话选择、用户管理的 `{kind}/{account_id}` 都应通过统一账号安全接口和用户解析器收敛。管理 capability 可以保持特权，不能由某种旧业务身份自然获得；迁移时须保留现有管理员的合法授权和审计。

[teacher_invitations.py](../backend/app/api/routes/teacher_invitations.py) 的邀请格式及其[仓储](../backend/app/repositories/teacher_invitations.py:206) 的接受流程仍固定创建一种旧账号；应改为用户邀请和独立的组织/资源授权，兼容尚未使用的旧邀请。[database_admin.py](../backend/app/api/routes/database_admin.py) 的管理依赖和密码重置也需统一适配；其禁止通过业务管理会话下载完整私密备份的限制应保留，统一用户不赋予读取他人私人数据的权限。历史数据表名可以留在受控运维视图，不能继续作为普通用户分类。

## 4. 为什么此前通过仍不足以验收

这是新强约束对验收口径的收紧，也暴露出既有测试把能力差异写进了预期：

- [test_unified_review_steps.py](../backend/tests/test_unified_review_steps.py:512) 明确期待真实接收者预填 403，再验证手工表单成功；第 555 行认可动态内容降级。这些预期需要重写，不能作为统一能力完成的证明。
- 同文件第 715 行的归档回归重点是不告警和成功状态，没有证明生成真实 session、可用证据和抽取作业。
- 第 1041 行的 Excel 用例覆盖 queued、原文件下载与回执，没有完成“生成工作簿 → 正式提交 → 审核”的闭环。
- [test_memory_real_model_scenarios.py](../backend/tests/test_memory_real_model_scenarios.py) 的合成场景验证语义填写和比对函数，可用于模型行为证据，不能替代用户路由、存储、worker、权限和撤权的全链路验收。

此前的定向通过仍然有效，但只能证明实际覆盖的部分。需要区分普通无记忆、功能未接入、真实失败、用户未授权和暂时重试，不得把它们都当成可接受的空结果。

## 5. 建议实施顺序与关闭条件

| 顺序 | 调整范围 | 关闭条件 |
| --- | --- | --- |
| 1 / P0 | owner/审核/导出身份比较，排查同类混用 | 不同用户相同旧数字 ID 拒绝；同用户有效映射允许；跨代次、撤权拒绝；显式资源和组织授权正确 |
| 2 / P1 | 统一主体契约、旧别名、代次和生命周期清单 | 所有任务、文件、作业和回执可解析唯一用户；删除/恢复/旧代次故障注入通过；旧记录可追溯 |
| 3 / P1 | 共用执行器的归档、文件、Excel、预填、一致性确认、动态内容 | 同等授权与数据的用户得到相同实际事件、生成文件、门禁、审核和来源；失败重试不跳过必要步骤 |
| 4 / P2 | 创建、模型配置、名单导入、组织选人、预览；图谱/助手/分析 worker | 任意有效用户按资源职责完成全链路；后台发现、刷新与缓存一致；采集用途与同意约束保留 |
| 5 / P2 | 前端与提示、通知、机器人和外部集成 | 用户入口与文案一致；外部绑定、送达和回执可追踪，解绑/撤权生效；禁止旧身份能力开关 |
| 6 / 验收门槛 | 历史迁移、真实浏览器、真实模型、并发和服务器部署 | 完成下表跨域矩阵，并记录每项证据、限制和回退结果；没有仅以定向通过替代整体结论 |

其中第 2、3 步应按小闭环交付：先确立主体契约，再迁移具体链路，避免一次切换所有旧数据。前端去除身份分层可以随对应能力同步落地，不能只修改文案便关闭评估项。

## 6. 新的验收矩阵

旧凭据来源仅作为测试夹具维度，验证它不影响业务能力，不能恢复为产品身份。至少准备两个无关用户 A/B、同一用户的不同任务职责、可重合的旧数字 ID，以及重建后的新代次。

| 场景 | 必须核对的结果 |
| --- | --- |
| A 发布、B 接收；B 发布、A 接收；同用户切换职责 | 授权来自分配和资源关系，功能入口、实际执行与产物一致 |
| 旧 ID 相同、规范用户不同；同 userId 旧代次 | 审核、导出、文件、缓存、任务、确认及渠道均不越权 |
| private / organization / authenticated 与显式分配 | 可见、执行、审核、下载分别校验；组织移除、撤权和重新分配即时遵守既定契约 |
| 表单、复杂流程、文件、答题卡、扫描、Excel | 草稿、提交、撤回、退回、重试、截止和完成事件完整；门禁相同，生成文件可核对 |
| 无记忆、多个候选、冲突、确认、历史来源失效 | 留空/匹配/退回/确认行为有明确理由；不读取他人私有原文；结果绑定当前提交 |
| 归档 → 抽取 → 预填 → 一致性 → 图谱 | session、证据引用、作业、提交回执、水位与图谱修订串联；重新发布不抹去原始审计 |
| 模型错误引用、超时、无效 JSON、视觉识别失败 | 严格拒绝非法证据，按预算重试；失败状态可追踪，不伪装无记忆或自动通过 |
| 注册邀请、账号安全、管理 capability | 普通用户无业务身份分层；邀请仅授予指定关系/能力，密码与手机号策略按统一安全契约执行；私人备份限制保留 |
| 组织 Excel 双用户导入、模板/模型创作和预览 | 真实加入规范用户；发布、接收、预览隔离及模型配置授权正确 |
| 云盘选用、任务另存、文件命名和扫描归属 | 同一资产契约；用户属性含义正确，删除和撤权复核，不靠字段值冒充另一编号 |
| 通知、机器人、外部渠道 | 入队、幂等、重试、ack、解绑与旧代次隔离；发送使用专门验收渠道及授权 |
| 清理、删除、恢复、迁移中断及回滚 | 无孤立作业/回执/快照；新代次不继承旧权限；原证据可追溯，迁移有收据且可重放 |
| SQLite 并发、worker 崩溃、浏览器和部署 | 并发下无错误授权、丢提交或重复有效处理；真实交互、安装、数据升级和回退有记录 |

## 7. 继续保留的历史风险

本轮未重新执行下列验收，不能更新为“已解决”：

- SQLite 并发锁：已有 WAL/超时及局部事务处理不等于并发验收。单独重跑通过不能关闭。旧重发布 `approvedAt` 的失效前快照与测试期望应按当前契约核对，不能用宽泛 xfail 隐藏实际语义错误。
- 模型引用：运行器已有严格引用白名单和剩余预算内的一次纠正重试，可保留；合成场景通过只证明有限输入，不能取消宿主复核或宣称所有真实输入稳定。
- 组织成员 Excel 双用户端到端、真实视觉模型及 worker 重试、真实浏览器交互、服务器迁移和部署仍需按新矩阵验收。此前交接还记录一项一致性恢复配置错误用例失败，本轮未重跑，须在相关链路实施时复核。

本报告不采用“统一完成百分比”。各项按实际权限、数据产物和后台闭环逐一关闭；在 P0 授权问题和 P1 关键链路解决前，整体状态应标记为“基础已接入，全系统统一尚未完成”。

## 8. 2026-12-27 修复执行记录

本轮在 `feat/visual-redesign` 上延续既有 P1-01 工作，没有切换分支或替换兼容存储。`memory_flow_sessions` 现在按当前用户锚点和有效分配定位统一流程 Session；对统一操作写入真实草稿、提交和接收附件事件，并在人工审核后归档通过/退回结果。接收附件读取同时核对当前用户代次、节点、提交尝试、审批状态、文件哈希和有效分配。兼容历史账号调用的既有路径仍保留。

新增回归使用隔离 SQLite 和编造 PDF，走实际 Session 捕获、附件读取、审核事件与一致性附件资格函数；验证有效读取、附件哈希、跨用户隔离、撤权阻断及账号代次变化阻断。定向验证通过：`test_memory_flow_sessions.py`、`test_memory_document_evidence.py`、`test_memory_attachment_extraction.py`、`test_unified_memory.py`、`test_unified_memory_extraction.py`、`test_private_tasks.py` 共 56 项通过；审核捕获新增后，归档/证据两模块 12 项通过。Ruff 对本轮文件通过，排除的 `SIM102`、`FURB162`、`TRY004` 是此前已存在的提示。

另一次包含一致性审计的更广测试为 89 项通过、3 项失败；失败均在工作簿用例调用 `get_manual_review` 时，因为该测试夹具创建的发布者账号没有建立统一用户锚点/发布者授权映射，按当前授权契约被拒绝。本轮未改该测试或审核授权逻辑；因此一致性审计整组不能记为通过。P1-02 队列/worker 主体迁移尚未实施，也未运行真实模型、浏览器或服务器验收。`bash deploy/run_dev.sh` 检测到 9000 已由 `moyin-astrbot-prd` Conda 环境的 Uvicorn 进程占用，安全退出且未停止它；现有健康接口及学生/教师入口均返回 200，因此本轮代码尚未加载到该运行进程。

## 9. 2026-12-28 P1-02 动态内容统一用户接入

针对已绑定统一用户但没有匹配 `student_accounts` 外键的接收者，原动态内容读取会直接返回模板默认内容，不检查该用户自己的统一任务记忆。本轮增加规范用户身份的来源访问：每次请求、worker claim 和完成都复核活动名单绑定、接收者代次、已发布流程版本及目标节点可见性；候选只从本人 `task.completed` 统一任务记忆读取，并沿用来源提交/节点批准/任务完成/证据摘要核验。无有效候选继续显示模板默认值，教师预览拒绝保持不变。存在匹配旧学生锚点的统一接收者继续走原 SQL 路径。

本轮没有为记忆填写操作、记忆填写 apply 队列或一致性确认表迁移主体，因此 P1-02 仍开放。只做了调用链、身份边界和队列状态业务逻辑审计及 `git diff --check`；按项目规范未运行测试、模型、浏览器或部署验收。详情见 `docs/superpowers/2026-12-28-p1-02-unified-dynamic-content.md`。

自动预填切片随后扩展了同一边界：四张记忆作业/回执表允许 canonical 用户代次和 assignment revision，旧部署通过幂等重建迁移保留旧行；流程进入和节点解锁为无旧学生 FK 的 bound receiver 排队，worker 重新核验当前目标，verified unified-task 记忆通过既有文本字段门控后写入草稿并发出 canonical memory outbox。随后显式表单 preview/apply、提交后的 accepted-use 事件和一致性审核/确认也接入规范用户代次；自动、人工和 v3 审核完成事件可写入 canonical Session，映射旧学生 FK 的 canonical 会话也纳入重试路径。当时 Excel artifact worker 尚未迁移；本轮已接入 canonical artifact worker，但 P1-02 仍未整体关闭。实现细节见 `docs/superpowers/2026-12-28-p1-02-unified-memory-fill-consistency.md`；本轮仅做 `py_compile`/`git diff --check`，未运行产品测试、模型、浏览器或部署。

## 10. 2026-12-28 P1-02 canonical Excel artifact接入

本轮继续在 `feat/visual-redesign` 补齐 Excel 记忆填写的最高剩余运行时缺口。`memory_fill_artifacts.workbook_target` 现在可按规范接收者的 `userId + userGeneration` 验证模板下载回执和待提交接收附件；显式 workbook preview/apply、暂存租约、生成文件注册、失败清理和 apply worker 均保留 canonical 用户及 assignment revision。生成的工作簿写入 `receiver_uploaded_files`，草稿 lineage、canonical memory outbox 事件和幂等回执同时落库；旧账号路径仍作为兼容适配器保留。启动时发现统一任务迁移在旧 schema 尚未安装 `flow_roster_entries.assignment_revision` 时提前回填，已改为检测列后再执行，避免阻塞后续私有任务迁移。

本轮项目 Python 环境已经安装，25 项记忆填写/Excel 聚焦测试通过，`git diff --check` 和修改模块 `py_compile` 通过。统一审核广测已能启动，但 19 项仍因测试环境未配置 HTTPS 记忆审核模型而无法发布流程，9 项通过；真实模型、浏览器、submit gate、worker 重试、迁移全量数据和服务器部署仍未验收。因此 P1-02 的 Excel canonical 实现已接入，P1-02 整体及 P1-03 仍不能标记为全量关闭。

## 11. 2026-12-28 P1-03 canonical Excel worker and门禁收敛

继续处理 Excel 自动填写的最高剩余运行时缺口：`excel_memory_jobs` 的 canonical receiver job 不再把 `user:{id}:{generation}` 填入 `accountId` 后走旧 `_node_target`。发现会扫描无 `student_account_id` 的 active bound receiver 实例；队列记录规范用户对、节点实例和 assignment revision；claim/finish 重新解析当前 assignment、generation、发布版本、节点状态和 memory collection。worker 的自动生成副本保留 canonical artifact owner，提交时 `bound_flow_runtime` 对 canonical receiver 同样执行模板下载、worker 状态和已确认副本门禁；Excel copy confirm 改走 receiver receipt。

本轮 `test_excel_memory_jobs.py` 与记忆填写/Excel 聚焦组共 31 项通过，修改模块 `py_compile` 和 `git diff --check` 通过。仍未把真实模型、浏览器下载/确认、自动 worker 重试、正式提交和审核串成端到端验收；P1-03 的 canonical 代码路径已补齐，但在完成这些运行时证据前不标记全量关闭。

## 12. 2026-12-28 P1-04 文件身份与接收者属性收敛

本轮修复文件身份语义分叉：接收者文件上下文不再把教师 `employee_no` 伪装成 `student_no`，而是由服务端按规范用户 pair 从匹配的学生/教师账号和名单快照解析 `user_number/user_name`；旧字段只作为兼容别名。canonical 上传不再跳过发布的 `fileIdentityRule`，规则支持旧 `{{学号}}/{{姓名}}` 与统一 `{{用户编号}}/{{用户姓名}}` 两种声明。文档身份审核新增 `userNumber/userName` 及“工号/用户编号”等标签别名，审核快照对 canonical 用户使用同一身份回退规则。

文件身份新增 8 项聚焦测试全部通过，隔离 SQLite 复核了无旧学生外键但有统一用户锚点的接收者可解析正确用户姓名和编号；修改模块 `py_compile`、`git diff --check` 通过。完整上传、文档审核、浏览器和服务器端到端证据仍待补齐，P1-04 不标记全量关闭。

## 13. 2026-12-28 P1-05 主体别名与生命周期清理补齐

本轮补齐主体命名空间和删除覆盖：统一主体解析器返回旧兼容 subject 与历史 `user:{userId}:{userGeneration}` 别名；extension deletion summary、purge projection 和恢复清理同时匹配两种 key，避免旧 Excel job/receipt 在 `user:` 命名空间残留。SQL 删除 scope 增加 canonical memory prefill、fill operation、apply job、memory outbox，并继续通过 node instance → flow instance → assignment 的 owner 图删除 receiver 文件和模板回执。

私有任务、统一云盘、记忆操作相关 47 项测试通过；新增 SQL 删除后墓碑别名、投影清理和维护扫描回归 3 项通过，恢复围栏及 gateway 相关用例在隔离重跑中通过。修改模块 `py_compile`/`git diff --check` 通过。真实 OSS 清理、含文件和在途作业的完整链路仍未验收，P1-05 不标记全量关闭。

## 14. 2026-12-29 P1-05 服务器级删除屏障复演

在临时 SQLite 数据库和单个 JSON owner 进程中复演了删除流程：旧 `user:{userId}:{userGeneration}` 记录进入 deletion preview，删除启动后 SQL 账号行被移除；owner 重启时仍凭墓碑别名清理旧 subject 记录、回执，并保留 `purged` 删除屏障。随后恢复同一旧创建代次，`enforce_restore_fences` 将账号禁用；使用同一数字 ID 但新创建代次重新建立账号时，旧墓碑不影响新代次。

该复演只使用本地临时数据，未连接生产 OSS，也未覆盖含真实文件、在途上传和失败重试的完整服务器链路。P1-05 继续保持未全量关闭。

## 15. 2026-12-29 P1-01 统一接收者文件操作归档切片

发现无历史学生外键的统一接收者虽然写入 receiver 文件表，却没有像兼容学生路径一样留下模板下载、替换上传和扫描管理的 Flow Session 操作事件。现在 SQL 提交后按规范用户代次调用幂等 `download_template`、`replace_uploaded_file`、`add_pending_scan`、`delete_pending_scan` 和 `reorder_pending_scans` Session 归档；JSON owner 暂时不可用时只记录延迟，不回滚已成功的文件操作。

本切片已完成 `py_compile` 与 `git diff --check`，仍需在真实浏览器下载、抽取 worker 和完整来源覆盖验收中复核。

## 16. 2026-12-29 删除 OSS 与在途文件操作屏障

删除 SQL 阶段会把仍在执行的 `user_file_operations` 标成 `discarding` 并保留行到租约结束。删除 worker 现在在处理每个对象键时同时检查 `pending`/`discarding` 文件操作，发现仍有在途操作就保留对象，等待文件操作完成后再由同一删除作业重试。这样不会在上传或复制尚未完成时提前删除 OSS 对象。该切片只做代码级修复，未连接真实 OSS，也未运行常驻 worker。

## 17. 2026-12-29 P2-02 图谱助手与活动分析主体收敛

活动分析、认知序列、客户端事件、助手上下文和学生记忆聊天现在接受并复核 `userId + userGeneration`，再解析当前兼容账号行。重新认证会同时比较数字账号和规范用户对，旧 `account_id` 调用继续作为兼容路径。学生观察路由从当前会话传递规范主体，空数据、失效代次和未授权主体不会通过旧数字 ID 获得访问。代码级静态检查已通过，未启动模型、worker 或服务。

## 18. 2026-12-29 P2-01 模型卡与预览主体收敛

模型卡校验、节点引用和使用计数优先按发布者规范用户对查询，旧教师账号字段仅保留兼容回退。流程预览会话保存发布者 `preview_owner_user_id + preview_owner_user_generation`，解析 token 时按同一规范主体和发布者字段复核，旧会话继续使用教师账号条件。群文档创建草稿也会把经办教师规范用户对写入流程发布者字段。代码级静态检查已通过，未启动服务或 worker。

## 19. 2026-12-29 P2-03/P2-04 集成与安全主体字段补齐

机器人绑定响应、通知 outbox 和 AstrBot 私聊归档携带规范用户对，通知投递在事件包含规范主体时复核当前绑定的用户代次。短信挑战、密码恢复和管理用户列表保存并返回规范用户对，完成操作时复核账号当前代次，旧历史记录继续兼容。该切片没有发送外部消息，也没有连接真实企微、短信或 OSS。

教师邀请现在在签发时生成待使用的规范用户对，接受邀请创建教师账号时沿用该对，并在邀请和审计返回中保留 `userId + userGeneration`。旧数据库会在初始化时补齐邀请列，历史邀请仍可按旧路径接受并继续由登录映射补齐主体。管理数据库编辑器继续只作为特权运维入口，不能通过物理账号类型扩大普通用户能力。

企业微信 pairing store 也保存规范用户对。新挑战在签发、消费和投递时核对用户代次，旧 pairing 行保持可读并在下一次确认时补齐字段。

## 21. 2026-12-29 P0 审核反馈下载与 P1 接收附件提交屏障

人工反馈文件的教师下载和预览现在传递服务端规范 reviewer，并复用发布者/组织审核 ACL。仓储仍接受旧 `teacher_id` 作为内部兼容参数，但不会再直接把它和流程 `owner_id` 做业务授权比较。统一接收者附件提交同时核对提交对应的节点实例、`receiver_user_id` 和 `receiver_user_generation`，混入其他节点或其他用户的文件会被拒绝。旧学生账号附件仍走原有兼容表路径。上述改动通过 Python 静态编译和 diff 检查，未启动服务或 worker。

流程审核规则、答题卡标准答案和结构化审核步骤的读写入口也改为传递完整 flow actor，并按发布者规范用户对授权，旧 owner 字段仅在没有 canonical publisher 字段的旧流程上回退。模型卡验证使用同一用户对，避免相同数字教师 ID 在策略编辑时产生跨用户碰撞。

## 20. 2026-12-29 代码级验证边界

全部修改 Python 模块通过 `py_compile`，前端通过 `npx tsc -b --pretty false`，仓库通过 `git diff --check`。使用 `backend/.venv` 运行定向回归时，部分旧测试继续暴露既有环境和契约问题。观察分析用例在多页活动读取后检测到 JSON 序号变化，需单独追踪只读请求的 owner 序号语义；流程审核 HTTP 用例因测试环境未配置 HTTPS 记忆审核模型而在发布前返回 422。此次没有把这些结果记为全量通过，也没有在小服务器上启动常驻服务、worker 或完整测试套件。

## 22. 2026-12-29 个人填写规则发布者主体收敛

个人填写规则的读写入口现在传递完整流程 actor，并按 `publisher_user_id + publisher_user_generation` 校验草稿、正式版本及规则来源。规范主体通过账号当前代次复核后使用 `user:{userId}:{userGeneration}` 作为规则状态命名空间，同时读取旧教师主体下的历史规则以保持迁移兼容。通知读取和填写预览签名带出来源发布者规范用户对，来源主体变化时阻断历史建议复用。规则文档同时保留发布者账号锚点，计算器按规范用户对优先校验，只有来源仍是未迁移流程且旧 owner 与同一账号锚点一致时才允许兼容回退。标量旧调用仅匹配尚未迁移的流程，避免旧数字 owner 字段命中已有规范发布者流程。

本切片通过修改模块 `py_compile` 和 `git diff --check`，未运行产品测试、模型、浏览器或部署验收。个人填写完整历史来源、worker 重试及跨用户端到端矩阵仍需单独验收，P1-02 整体继续保持未全量关闭。

## 23. 2026-12-29 手工审核与一致性来源发布者授权收敛

工作流管理中的手工审核批准现在传递完整流程 actor，并在同一 SQL 快照中按 `publisher_user_id + publisher_user_generation` 校验流程发布者。旧 owner 字段只保留未迁移流程的兼容回退，审核审计记录使用规范 `userId`。一致性审核、动态内容和表单预填的历史来源查询也携带发布者规范用户对，跨发布者来源在未明确允许时会被拒绝。上述代码切片通过修改模块 `py_compile` 与 `git diff --check`，未运行产品测试、模型、浏览器或部署验收。

Excel 记忆填写的 canonical 接收者目标现在同时保存流程发布者规范用户对，并将其传递到工作簿预填来源授权，避免 canonical 任务只能读取尚未迁移的旧 owner 来源。该补丁通过 `py_compile` 与 `git diff --check`，真实工作簿、浏览器下载和 worker 重试仍待验收。

教师材料库、版本材料下载和节点材料下载现在同时读取 `student_uploaded_files` 与 `receiver_uploaded_files`，并复用当前流程发布者及有效接收名单授权。统一接收者没有历史学生外键时，其已提交文件仍可进入同一材料结果。代码通过 `py_compile` 与 `git diff --check`，真实存储和浏览器链路仍待验收。

## 25. 2026-12-29 OA 一致性来源的 canonical 接收者授权补齐

无历史 `student_accounts` 外键的统一接收者现在可以按 `receiver_user_id + receiver_user_generation` 读取本人已完成流程的历史来源。来源查询同时核对绑定名单、节点版本、提交尝试、审核状态和当前用户代次；旧学生外键路径继续使用原兼容映射。已有学生外键的统一主体在 Session 解析时也会复核绑定名单状态，撤权后不再沿旧 FK 继续读取。保留 OA Session 的历史版本集合也改为传递规范用户对，避免 canonical Session 因版本集合为空被拒绝。一致性候选的 MemoryAgent scope 现在携带接收者规范 `userId + accountGeneration`，不再把空的旧数字主体序列化为 `None`。

新增隔离 SQLite 回归覆盖 canonical 来源允许、跨代次拒绝、历史版本集合、一致性 scope 主体传递和撤权后的 Session 拒绝，6 项通过。修改模块 `py_compile` 与 `git diff --check` 通过。V3 一致性广测仍有 10 项在既有测试夹具的 `candidate_epoch/save_progress` 初始化处失败，未将其记为本切片回归；真实模型、worker、浏览器和部署链路仍未验收。

## 26. 2026-12-29 图谱 Session 的 canonical 接收者发现

图谱投影在接收者没有历史学生外键时，现在按 `receiver_user_id + receiver_user_generation` 查询 active bound assignment，并把规范用户对传入 Session、证据和提交回执校验。已有学生外键的统一主体也会在图谱 Session 读取时复核绑定状态；名单撤权后不再沿旧 FK 枚举或确认已接受的提交。待处理 outbox 与提交摘要在 canonical 用户路径按规范用户对读取，旧学生图谱修订表继续作为兼容路径。

图谱投影新增 7 项定向回归，包含 canonical Session 枚举、撤权阻断和无旧 FK 的 accepted-use 提交校验，连同图谱缓存组共 21 项通过。修改模块 `py_compile` 与 `git diff --check` 通过，现有 `FURB162` 时间解析提示未改变。未启动图谱 worker、模型或服务器。

## 24. 2026-12-29 剩余实现工作与验收边界

当前工作已经拆成两类。仍需编码的范围包括流程名单和分组的规范发布者授权、助手/观察/前端能力上下文、通知与 AstrBot 主体、账号安全和管理边界，以及历史记忆来源、Session 回填和图谱闭环。具体文件、接口边界和逐项交付条件见 [统一用户剩余实现计划](superpowers/plans/2026-12-29-unified-user-implementation-backlog.md)。

Excel、文件身份、删除屏障、记忆填写核心路径和模型卡/预览已经有 canonical 代码切片，剩余主要是模型、浏览器、worker 重试、OSS、迁移、并发和服务器部署验收。实现任务完成前不把全系统标记为仅剩验收，验收也不能反向替代未实现的入口或能力开关。

## 25. 2026-12-29 剩余实现批次进展

已完成的实现批次包括流程名单/分组的规范发布者授权、助手统一会话和用户代次限流、前端账户中心能力上下文、通知与 AstrBot 绑定代次复核、账号邀请/短信恢复/数据库管理 capability，以及历史来源和图谱 Session 的 canonical 接入。用户管理删除和密码初始化入口现在按 `account.manage` 授权，目标账号重置会在存储事务内再次校验规范用户对。

该批次当时将仍需编码的主要事项归纳为两项（此归纳不完整，已在第 27 节更正）：其一是名单及审核等前端页面仍有“学生/教师”文案和旧字段命名，需要改为用户职责和用户编号表达；其二是历史回填 worker 的复杂来源覆盖、失败重试和迁移回执还需补齐。真实模型、浏览器、OSS、并发和服务器部署继续作为独立验收工作。

本轮已将流程名单对话框的主要入口改为“用户/用户编号”表达，并保留学号、工号文件格式的兼容解析。前端 TypeScript 全量校验多次因进程被系统以退出码 137 终止，未获得编译诊断；修改文件已通过差异检查，后端修改模块均通过 `py_compile`。

## 27. 2026-12-29 历史回填续跑、证据快照与回执修复

本批修复历史回填的实际运行缺口。重复建立旧范围计划不再引用未定义变量；空范围和重复 apply 保留游标；统一任务回填可以在多次 apply 间续跑，并通过固定 audit 上界和 `hasMore` 分页，避免把首批预览当作全部范围。周期发现按持久游标轮转规范用户对，缺映射旧主体保留明确 deferred 记录及只读兼容预览。周期发现仍不启用抽取，必须显式 apply。

历史流程统一复用真实提交归档，保留原提交、两类上传附件及可追溯审核结果，再以完整的完成账本水位调用授权来源读取器，使用实际 `sourceVersion` 和 job fingerprint。队列达到全局或单主体上限、来源暂不可用时停在未处理项；失败任务或 `pendingCommit` 精确恢复句柄不会被重复 apply 覆盖。规范用户计划与旧数字适配计划使用独立运行标识，避免补映射后误复用旧预览。

领取、释放、退避重试、尝试耗尽和完成都会同步历史流程及统一任务回执。临时来源错误保留 queued/deferred 并退避；撤权或失效来源才终止。`no_change` 完成前重新校验来源；若操作已 committed 但来源回执失效，保留精确句柄与已提交结果，覆盖记为 partial。`coverage`、`user_coverage` 和 `unified_task_backfill_coverage` 均区分范围枚举与实际抽取完成，附件文档尚未读取也不能标记完整覆盖。旧实例没有 assignment ID 时，规范用户 Session 和发现器仍须复核当前有效旧名单，撤权不能通过 canonical 路径绕过。

回归还发现并修复两处启动问题：分组代次迁移原有非聚合 `HAVING` 导致 SQLite 初始化失败，现按两类凭据表中的唯一有效规范锚点回填；JSON owner 启动时 IPC 密钥改为完整写入并同步后原子发布，避免轮询客户端读到零字节文件。共享测试夹具在切换内存 owner 前关闭临时进程，降低隔离回归的内存占用。

最终关联回归共 **70 passed**（79.36 秒），覆盖历史回填、任务队列、Session、来源授权、统一任务抽取、worker 及 IPC 启动。12 个修改 Python 文件语法编译通过，定向 Ruff（忽略修改前已有 FURB162/TRY004/BLE001）与 `git diff --check` 通过；`extension_state.py` 的 I001/UP037/PLW0406 与 HEAD 基线一致。通过 `bash deploy/run_dev.sh` 在临时空数据库执行启动检查，`/api/health` 返回 ok，前端入口 HTTP 200，随后正常关闭临时服务。未运行浏览器或前端全量 TypeScript 构建，未部署服务器。测试使用临时数据库、账本和合成证据，不调用真实模型、OSS 或外部消息。

此前“只剩两项编码”的判断不够完整，不作为全系统完成结论。`bot.py` 中多处 `_student_id` 能力门槛、`ai.py` 的账号类型 audience/旧会话适配，以及 `user_admin.py` 对外旧类型目标接口等仍需逐项核实与收敛。历史脏数据、缺失映射、无法追溯的审核来源和 partial 文档回执继续保留恢复或验收事项；不能用本批定向通过替代真实模型、浏览器、迁移、并发与部署验收。

## 28. 2026-12-29 助手会话、任务上下文和 Bot 续聊主体收敛

助手会话读取、开始/完成/取消、清空/新建、个人化及跨端续聊设置、历史回答复核和个人记忆工具现在传递服务端规范用户对，解析实际存储 namespace；同号的两类凭据用户不再共用私人会话。会话归档保存规范 Session subject 与 user actor；worker 可发现非学生来源用户的聊天来源，旧 student 来源仍按原命名空间复核。记忆来源读取兼容 raw flow、网页聊天和 unified-task 来源，并检查证据解析主体与当前用户一致。

助手上下文不再根据原账号类型决定办理或发布资格。接收节点和表单历史参考按当前有效名单、任务分配、预览隔离和代次授权；发布流程、版本摘要/列表及导出上下文按规范发布者授权。首页同时显示本人办理和本人发布的职责，摘要计入无旧学生外键的有效接收者。只读查询保留有界分页、规模限制和 SQL 时间预算。audience 为兼容呈现参数；缺规范映射的旧凭据仍限原 namespace，旧非学生凭据携带持久会话参数会被拒绝，不能借同号进入其他用户会话。

Bot 续聊状态与上下文读取改为规范绑定主体，企微事件 intake 也按同一用户 namespace 归档，跨端读取继续要求当前绑定代次、用户同意与内容过滤。关闭个人化时仍可使用普通助手；显式关闭网页消息采集后，新消息不会成为抽取来源。

旧 Bot 绑定在后续受签名请求解析时，仅对与当前账号物理主体及代次完全一致的旧占位标识补齐真实统一映射；映射 JSON 命令完成后再独立写入 SQL 锚点，避免嵌套 owner 事务回滚留下跨存储不一致。已有规范用户对必须同时通过当前 SQL 锚点、JSON alias、物理主体和删除屏障检查，失效规范代次不会被自动升级。首次绑定返回结构和绑定记录内规范用户对的冻结、全生命周期重绑仍需后续收敛，本批不将其标记完成。

本批新增规范会话、表单参考和旧绑定升级回归共 20 项通过；关联助手、表单、记忆 worker 与 Bot 文件共 165 项中 160 项通过，5 项旧 Bot 集成用例仍因测试直接查询已移除的 SQL 绑定表或 owner 临时状态错配失败，未归因于本批主体逻辑，需单独修复测试隔离/兼容清理。Python 编译、Ruff（相较 HEAD 无新增诊断）、diff check 通过；隔离 `bash deploy/run_dev.sh` 的 health 和前端入口均为 200，服务已关闭。另一会话的 owner 生命周期、通用测试进程清理及备份改动保留在工作树，不纳入本批提交。

后续实现顺序：先统一 `bot.py` 中任务列表、进入、草稿、提交、审核重试的接收者授权，再统一个人记忆、陪伴状态及通知偏好入口，随后收敛 `user_admin.py` 的旧类型目标接口及调用方。保留当前绑定复核、显式用户同意、有效任务分配、管理 capability 和代次屏障；不能仅删除 `_student_id` 检查后将数字 ID 继续传入旧仓储。真实模型、浏览器、OSS、并发和服务器部署继续单独验收，本批不代表全系统只剩验收。

## 29. 2026-12-30 Bot 任务办理的规范接收者运行器

Bot 的任务列表、进入、实例读取、草稿、提交和审核重试已改用规范接收者授权。内部 `bot_binding` 身份记录仅由签名请求解析结果构造，在任务 SQL 快照内再次复核当前绑定 ID、boundAt、绑定 generation、外部渠道标识、账号当前用户对、JSON alias、删除屏障和账号设置限制。Bot 绑定的认证方式不是密码登录，不获得系统管理员 capability；浏览器会话继续保留原凭据复核。数字账号仍仅用作带类型的存储适配。

草稿/提交支持可选 `expectedDraftRevision`，提交保留原幂等键。审核重试在真正修改 job 的事务中核对同一绑定凭据和规范用户对。进度与摘要按本人有效名单和任务实例读取，支持无旧学生外键的接收者，保留最新发布版本、预览隔离、有界分页、只读取数和隐私字段裁剪。

独立审查发现“最新发布版本查询误用于全部实例列表”的 P2：发布 v2 后，仍可办理的 v1 实例消失。现使用单独的规范实例查询，保留所有仍有有效分配的已发布实例，排除预览；已归档版本和撤权实例不再显示。已映射的旧账号仍可能留有未锚定的学生 FK 实例，签名身份解析现先复核规范主体，再复用幂等名单/实例迁移，在打开任务事务前补齐锚点并复用原实例；迁移冲突按 403/503 处理，不能按同号跨表回退。

最终定向与关联回归共 **52 passed**（112.72 秒），包含 15 项新增 Bot 主体/任务场景；9 个本批 Python 文件编译通过，Ruff 相较实施前检查点无新增诊断，`git diff --check` 通过。通过 `bash deploy/run_dev.sh` 在临时数据库启动，health ok、前端 HTTP 200，随后正常停止；未部署服务器。回归使用隔离 SQLite/owner、合成任务和真实本地签名 HTTP；签名完成场景采用公告节点，表单提交保留原一致性审核状态。测试禁用模型相关后台循环，不连接真实企微、模型或 OSS。另一会话 owner 生命周期和通用测试清理改动继续保留、不纳入提交。

后续仍需实现 Bot 个人记忆、陪伴/通知偏好旧入口、绑定规范用户对的持久冻结生命周期，以及管理用户规范目标接口；这些仍是编码工作。真实企微、浏览器、模型、OSS、并发、迁移和服务器部署另行验收。本批不意味着全系统只剩验收。

## 30. 2026-12-30 单一管理员身份的产品约束更新

用户明确要求只保留一种“管理员”身份，将原超级管理员与管理员收敛，取消此前建议的核心超管/业务管理员分层。原教师承担的系统管理、名单管理、任务创建发布、材料审核职责纳入该管理员身份；普通用户保持统一用户主体和资源职责授权。此为新的实施目标，不能把现有 super_admin/system_admin 字段兼容视为已完成迁移。

后续实现需统一管理员身份解析、初始化、管理入口、前端文案、绑定码签发和企微群创建授权，既有任务/名单/群授权保留可追溯归属和代次校验。绑定只识别用户，普通用户不会因绑定或原教师凭据自动获得管理员权限；管理员绑定可用于授权业务操作，账号/数据库等管理操作仍须满足相应认证要求。管理员身份合并不扩大私人记忆可读范围。历史账号迁移需显式核对目标，不能批量提升所有旧教师或静默删除既有管理员。

本次仅更新项目约束和开发目标，未修改运行代码、账号权限或服务器配置。

## 31. 2026-12-30 补齐开发暂停于文档整理与收尾去重

用户要求先形成可跟进文档，并补充最新文档中未完成的收尾、识别重叠。已建立[统一管理员与 Bot 能力补齐、收尾跟进表](unified-admin-bot-followup-2026-12-30.md)，以 A01—A03、B01—B04、C01—C06 分别跟进管理员/管理目标/前端、绑定/私人能力/提醒/企微发布，以及测试构建、记忆Excel实际闭环、迁移生命周期、真实验收、当前批次审查与交付。

历史回填 `404a636`、助手 `58137ff` 和 Bot 办理 `b8597f8` 已实现的部分继续有效，不重复列为待开发；尤其历史版本实例遗漏已修复，上一批独立审查、本地启动及提交已完成。早期 Bot 五个失败、其他一致性夹具/环境问题及前端 137 尚无整体关闭证据，集中归 C01，不能被最新 52 项通过覆盖。已有 canonical Excel、文件、删除和图谱实现的真实来源、产物、worker/OSS/恢复证据分别合并为 C02—C04。

管理员补齐以 `9b24559` 为实施前检查点，代码仍未提交；管理员角色/认证与管理目标、发码/群授权、个人仓储规范参数已接入工作树，另一会话 `extension_state.py`、`conftest.py` 及备份仍保留，归属和依赖在 C06 核实。

## 32. 2026-12-30 管理员与 Bot 组合回归及前端构建

在组合工作树上运行 `test_single_administrator_and_bot_capabilities.py`、`test_bot_integration.py`、`test_bot_outbox.py`、`test_group_flow_tasks.py`，共 **92 passed**（214 秒）。新增管理员能力覆盖规范角色显式授予/撤销与代次、敏感数据库台账管理员允许/普通用户拒绝、规范用户目标管理接口和过期角色快照拒绝；Bot能力覆盖两种旧凭据来源同一能力契约、私人记忆/陪伴/通知偏好主体隔离、绑定目标代次冻结、重绑后群授权失效，以及撤销接收分配后提醒投递阻断。

本轮修改 Python 模块 `compileall` 通过，`git diff --check` 通过；使用项目固定 Node `24.18.0`/npm `11.16.0` 完成前端 `tsc -b` 与 Vite production build（5177 modules，26.86 秒），只有既有 chunk 大于 500 kB 的提示。以临时 `DATABASE_PATH` 执行 `bash deploy/run_dev.sh`，`/api/health` 返回 ok、前端入口 HTTP 200，随后正常停止并清理临时目录。对相关 Python 文件运行 Ruff 全量扫描得到 27 项诊断，尚未与本批实施前检查点做增量比对，因此不据此判定为本批引入或归零。未独立审查、未连接真实企微/模型/OSS、未部署服务器；本批仍不可发布。具体继续项见[管理员与 Bot 跟进表](unified-admin-bot-followup-2026-12-30.md)的 A01—A03、B01—B04、C01—C06。

### 32.1 B04 发布重试状态恢复

复现并修复群流程正式发布 SQL 事务成功、但 JSON owner 发布回执丢失后的重试失败：原逻辑会用已变化的 flow version 基线再次调用 `publish_flow`，收到草稿修订冲突，群任务仍停在 `draft_ready`。现在发布命令在每次首次或重复请求时先重新核验群授权，再核实该群任务的流程 owner 和正式版本；SQL 已有正式版本时只补记并返回 `published`，不会再创建版本。回归覆盖同一请求重复提交及模拟 JSON 回执丢失后的重试，要求正式版本数量仍为 1。

该测试先按原代码失败（重试收到 `GroupFlowError: 草稿发布校验未通过，流程仍保持草稿状态`），修复后 `backend/tests/test_group_flow_tasks.py` **17 passed**。修改模块编译和定向 Ruff 通过。插件定向组当前由 backend 虚拟环境运行时有 26 项在 AstrBot fixture 导入阶段因缺 `google.genai` 报错、10 项通过；这属于当前测试环境缺依赖，未改 AstrBot 安装或其 checkout。实际企微收件、真实 Bot 掉线恢复和整条任务办理仍待 C04 验收，B04 不关闭。

### 32.2 A02 绑定码审计操作者采用规范身份

管理员可以由任一有效用户凭据显式授权。Bot 单码、班级批量码和撤码原来都通过 `created_by_teacher_id` 写 `teacher:{数字ID}` 审计 actor；当管理员来自 student 物理凭据时，这会把日志归给不相关的同号教师。现在按已经复核的规范 user pair 写 `user:{userId}:{userGeneration}`。绑定码内部 `issuedBy` 继续保存兼容主体 key，保留删除/恢复 tombstone 清理语义，不把存储 namespace 冒充成业务审计身份。

新测试先观察到错误 `teacher:1`，修复后组合管理员、Bot 集成与群任务 **88 passed**（196.96 秒）。class-code 旧组另行执行有 17 项失败，诊断是直接查询已删除 SQL 表、引用不存在的旧测试 helper 和旧认证状态预期；这些历史夹具缺口不由本次改动引入，已归入 C01。相关模块 `py_compile` 和差异检查通过；完整独立审查与部署仍未进行。

## 33. 2026-12-30 Docker 构建缓存清理与 A02 管理接口补齐

开发前 `docker system df` 显示 Build Cache 132 项、9.24 GB、均未 active；镜像 5 个（3 个 active）、运行容器 2 个、卷 0 个。执行 `docker builder prune --all --force`，清理后 Build Cache 为 **0 B**；容器和镜像保持原状。

管理 API 新增规范用户对单码发放及目标代次写入复核；用户管理列表接入生成一次性 Bot 绑定码、解除目标全部 Bot 绑定。绑定码审计操作者记录为含代次的规范用户标识，绑定码 owner 的兼容 issuedBy 仍保留物理代次以支持删除/恢复 fence。授权和竞争窗口冲突均以 409 返回。管理员/Bot/outbox/群任务组合回归最终 **96 passed**，新增发码审计、规范目标、撤销绑定回归通过；前端 `tsc -b` 与 production build 通过（仅大 chunk 提示）。Ruff 对照 HEAD 后，bot_integration.py 与 bot_class_codes.py 均无新增诊断；新增管理员回归测试文件通过 Ruff。

AstrBot 测试环境已隔离修复：安装 Miniconda 到 `/root/miniconda3`，使用 conda-forge 创建仓库本地忽略环境 `.conda-astrbot`（Python 3.11.18），安装 AstrBot `/root/AstrBot/requirements.txt`、项目的 PyMuPDF 测试依赖及 pytest/pytest-asyncio；运行四组 `test_group_drafts.py`、`test_moyin_commands.py`、`test_group_documents.py`、`test_wecom_group_files.py` 共 **143 passed**。其中 11 个旧命令测试起初只提供 legacy `{role, accountId}` mock，和当前插件要求的规范用户对不一致；已更新测试 helper 与主动通知 actor 断言到 `userId + userGeneration`，包括管理员/普通用户同一能力契约。仅余 Python 依赖弃用/asyncio 配置提示，没有测试失败。

为保持项目环境原状，`backend/.venv` 的 pytest 恢复到原 `7.4.4`，临时装入的 pytest-asyncio、pip 和 setuptools 已移除。Miniconda 环境被 `.gitignore` 排除。其它未关闭范围不变：旧班级发码测试仍有 17 项依赖已删除 SQL 表/旧夹具；存量教师资源归属核对、真实企微/模型/OSS/浏览器验收、独立审查和最终交付仍待处理。没有停止或重建 Docker 容器，没有部署。

### 33.1 A02 班级批量绑定码目标代次栅栏

班级批量预览现在读取规范 `user_id/user_generation` 并在 owner 中解析对应 alias；统一用户映射缺失或不一致的名单账号显示为跳过。目标规范用户对进入预览 digest，防止名单核对后代次变化而沿用旧确认。每条绑定码写入时再次对物理学生主体执行 `resolve_mapping`；目标变化会使 owner 事务整体失败，由 HTTP 端返回冲突，不保留部分批次。公开预览投影移除内部用户 ID/代次字段。

本切片按用户本轮要求未运行测试，仅 `py_compile` 和 `git diff --check` 通过；需纳入之后约定的统一测试验收批次。

### 33.2 A03 个人云盘与内容模板的统一用户入口

个人云盘上传、删除和下载路由原先直接依赖 `get_current_teacher` 与旧 teacher cookie；内容模板预览也采用同一旧凭据依赖。现在两处统一改为 `get_current_flow_actor`，支持已验证的任一规范用户会话，并继续由个人云盘事务内 `recheck_user_session` 校验当前会话、用户代次和 owner ACL。旧教师会话仍通过 flow actor 的既有兼容适配生成规范身份；旧云盘文件所有权仍受 teacher-created-at fence 限制。内容模板 preview 仅运行无状态语法/值校验，没有转为跨用户读写数据。

本切片未运行测试；修改模块 `py_compile` 与 `git diff --check` 通过。
