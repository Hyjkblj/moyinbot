# MemoryAgent 第三阶段实施文档

2026-12-03 修订 · OA 跨流程记忆一致性审核

## 1. 师生操作与组件职责

教师在流程节点的 AI 审核规则中写入 `{{变量}}`。例如「核对实习材料上的接收单位是否与 `{{公司名}}` 一致」。`{{公司名}}` 只是示例，变量也可以是 `{{当前项目名}}`、`{{本学期课号}}` 或 `{{实习起始日期}}`。同一条规则逐个学生运行。本次字段可以叫「实习单位」或「签约企业」，AI 根据规则、字段含义、实体角色和适用时间找到同一事项，再判断本人记忆值与本次填写的含义是否一致。

| 组件 | 职责 |
| --- | --- |
| MemoryAgent | 通过既有 TypeScript 抽取任务从 Session 提取和更新实体、事实、所属关系和来源。OA 流程实例正式完成并归档后进入后台抽取队列。 |
| 教师端 | 发布节点规则，查看该学生的当前提交和一致性状态。教师响应中的一致性数据仅包含模式、任务状态和结论。既有普通材料审核按节点配置进行。 |
| 一致性 AI | 使用 TypeScript 入口，按教师规则解析变量并比较本次字段值与该学生的合资格 Memory 值。返回逐变量结构化结论及本次任务临时引用。 |
| Moyin 宿主 | 验证学生身份与 OA 来源资格，提供本次提交和记忆候选，复核 AI 引用，并将结果转换为现有节点状态。 |

学生修改被退回的字段后，正常提交会建立新的正式尝试并重新审核。一致性审核没有教师确认或改判入口。学生端提示来自本次提交的字段名称，教师端没有历史值、来源定位、Memory 引用、证据摘要或模型解释。

[抽取任务](../backend/app/services/memory_agent_worker.py) · [审核入口](../backend/runtime/memory-agent/audit-job-runner.mts) · [教师审核详情](../frontend/src/features/academic-flow/TeacherProgressPanel.tsx) · [学生提交页](../frontend/src/features/academic-flow/StudentRuntimePage.tsx)

## 2. 数据归属与时间

| 数据 | 持久化位置 | 审核用途 |
| --- | --- | --- |
| 流程 Session 事件 | `extensions-json/sessions/flow/*.jsonl` | 以事件 ID、序号、事件时间和内容摘要核验来源。 |
| 抽取后的实体与事实 | 现有 JSON owner，使用 JSON 快照及 `journal/*.jsonl` | 提供当前有效的同学生同账号代次实体名称、属性值及其语义上下文。 |
| 已发布规则、当前 OA 提交和审核回执 | 现有 OA SQLite 表及其 JSON 字段 | 存发布配置、当前尝试、业务授权和审核结果。回执保留结论、本次字段定位及校验摘要。 |

早期的学生陪伴功能曾使用 SQLite `student_memory` 表，2026-11-08 已迁移到 JSON owner。第一阶段的 Session 归档与 Memory 抽取已经使用 JSON/JSONL，早于第二阶段填写。第三阶段早期实现曾读取 SQLite 中的 OA 历史字段值参与比较。本次将取值路径切换到 JSON owner 中的学生 Memory，SQLite 继续承载 OA 业务记录和审核队列，沿用现有表与列。 [JSON 存储迁移记录](database-json-storage-operations-2026-11-08.md)

Session 时间戳记录事件何时发生。同一 Session 可以先后追加多条事件，抽取出的单条实体或事实也能单独修订、失效或删除。审核读取时固定候选和来源摘要，并在提交审核回执前重新取样。若同一轮模型调用期间发生 Memory 撤销、来源退回或当前材料变化，宿主丢弃旧结论并重排。流程重发时，仍然有效的提交继续使用原 Session 和事件，后续事件记录各自的发布版本。

[JSON owner](../backend/app/core/extension_state.py) · [OA Session](../backend/app/repositories/memory_flow_sessions.py) · [Memory 取值](../backend/app/repositories/memory_consistency_sources.py) · [回执定稿](../backend/app/repositories/memory_consistency.py)

## 3. 正式提交路径

1. 发布时保存节点规则原文及模式，编译 1 至 8 个变量引用。表单使用发布过的字段，文件节点使用模板登记的 XLSX 单元格。每次正式提交固定自己的规则、节点和尝试号。
2. `enforce` 将提交置为审核中，并使用现有审核队列执行一致性步骤。缺省配置关闭审核。已有的 `observe` 模式继续记录 AI 结论，业务提交按原审核流程推进。
3. 宿主只从当前学生的有效账号代次取 Memory，当前试点复用同一流程所有者的、同一学生有权访问且仍处于当前通过状态的 OA 来源，可跨流程或跨节点。私聊、草稿、预览、本次提交、同节点的旧尝试、失权和撤销来源均排除。个人编辑后的值与原 OA 来源解绑。由私聊触发的抽取按私聊用途保存。事实与同一任务中合资格的所属实体可以通过临时编号关联。Memory 值、临时编号和模型原文仅用于执行。
4. TypeScript 审核模型结合字段标签、值、实体角色和适用时间按含义比较。对于明确的简称或等价格式可返回一致。学号、编号等必须保留有意义的前导零。同一事实无法定位、证据缺失或出现多个不相容的历史候选时返回无法判定。宿主只接受合法变量和输入引用，模型自由文本不进入业务回执。
5. JSON owner 定稿时复核该轮的输入和 Memory 及其来源摘要。对通过后仍有普通材料审核的文件节点，一致性步骤先定稿，随后普通步骤可以按队列运行。普通审核推进时复核学生此次提交的原件摘要，材料发生变化时重新排队进行一致性审核。已经定稿的一致性步骤以当时的有效 Memory 为准。

| AI 结论 | 强制模式下的动作 |
| --- | --- |
| 核对一致 | 一致性步骤通过。有普通审核时进入下一步，否则推进节点。 |
| 核对不一致 | 退回学生并指出本次冲突字段。普通审核步骤停止，学生修改后重新提交。 |
| 暂时无法核验 | 缺少记忆、语义无法消歧或超过取样边界时，学生收到可重试的审核异常。模型或存储异常也沿现有重试机制处理。 |

站点管理员通过 `ASSISTANT_CHAT_BASE_URL`、`ASSISTANT_CHAT_API_KEY`、`ASSISTANT_CHAT_MODEL` 和 `ASSISTANT_CHAT_TIMEOUT_SECONDS` 提供 HTTPS 审核模型连接。教师编辑规则时只配置业务内容和目标单元格。已有携带 `modelCardId` 的规则可继续读取。旧版等待人工确认的在途强制任务在启动时改由 AI 重新审核。

第三阶段的审核入口随 Moyin 源码交付，由 Node 24 运行。后台抽取沿用第一阶段的 Core 构建产物 `backend/runtime/memory-agent/job-runner.js`。

[规则编译](../backend/app/domain/memory_consistency.py) · [审核队列](../backend/app/repositories/audit_jobs.py) · [模型调用](../backend/app/services/memory_consistency_runner.py) · [普通材料审核](../backend/app/repositories/file_reviews.py)

## 4. 当前覆盖与验收

- 当前输入包括原生表单和一份固定模板 XLSX。每个文件节点可登记最多 20 个单元格。已验证工作簿的显示型编号保留前导零。公式和错误单元格进入无法核验。自由版式 Word、PDF、扫描件和 OCR 尚未进入这条链路。
- 单次最多核验 256 条具备 OA 来源信息的有效 Memory，提供 48 个候选和 100 个当前字段。私人记忆与已删除记忆不占用这两项额度。Session 检查也有数量和体积限制，模型请求最多 64 KiB。超过边界时不自动通过或退回。合资格历史尚未抽取时，需要现有抽取任务产出记忆后再核对。
- 仅包含本阶段改动的本地快照通过 73 项回归，其中阶段三用例 21 项，覆盖同一规则按本人取值、冲突退回和重提、候选实体归属和私聊排除、流程重发、Memory 或来源变化后的重排、教师响应最小化、观察模式及普通材料审核。用例对比审核写入前后的 SQLite schema，结果一致。
- CoreAgent 163 项测试通过，审核入口和前端 TypeScript 类型检查通过。Python 宿主已通过实际 TypeScript 进程连接本机 HTTPS 模型替身。
- 较广的回归仍有基线问题，包括旧版注册和上传假设、已迁移的陪伴状态表及两个测试文件的旧导入。真实模型的语义判断质量、真实 OSS 和服务器师生联调仍待验收。

[第三阶段本地回归](../backend/tests/test_memory_consistency_audit.py)
