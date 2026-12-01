# MemoryAgent 第三阶段实施方案 · OA 一致性审核

2026-12-02 · 实施评审稿。本文提出第三阶段的交付范围、接口与上线顺序。

教师在流程节点的 AI 审核规则中使用 `{{变量}}` 校验学生填写。学生正式提交后，MemoryAgent 按当前学生解析变量指向的记忆实体或属性，并定位本次提交中表达同一事实的字段。Moyin 后端从可核验的记忆证据和正式提交取得双方值，按类型比较并定稿。确定是同一对象、同一事实、同一有效范围且值冲突时，沿现有退回流程让学生修正或提交更正依据。

## 1. 交付范围与实施默认值

| 交付 | 范围 |
| --- | --- |
| 节点 AI 审核规则 | 教师在节点规则中写 `{{变量}}`，可补充业务语境和比较要求。一份规则可引用多个变量，对该节点的每位学生分别解析。 |
| 原生表单 | 读取 `node_submissions.payload_snapshot` 和已发布字段定义，按语义找出规则要求核对的字段，最终使用真实 `fieldId` 和 `answerKey` 读取。网页与 Bot 正式提交共用后端入口。 |
| 固定格式文件 | 先接一份正式提交的 `.xlsx`，从登记的单元格范围中对齐当前字段含义，使用现有解析器和正式附件版本。可选的确切单元格配置可限定目标。 |
| 学生更正 | 明确冲突通过现有退回和重提入口处理。教师可在有授权的业务记录上复核更正，留存理由、引用和替代关系。 |
| 发布控制 | 节点默认关闭。先以 `observe` 记录结果，再对指定节点开启 `enforce`。同一发布版本的在途尝试绑定其提交时的规则，用最新权限和业务状态复核。 |

全局变量在同一学生账号代次内跨任务可复用，每个学生有各自的实体、属性和值。审核从该学生可用于 OA 的语义记忆查找候选，依据当前有权读取的正式通过记录复核。企微自述、私有 Memory、草稿、预览和助手生成文本均不具备该用途的读取资格。扫描件、自由版式文档、历史批量回填、热度维护和图谱属于后续能力。

依据包括 [第三阶段前置范围](memory-agent-phase-2-design-2026-12-01.md#1-范围与方案)、[原有一致性审核设计](student-memory-ontology-and-consistency-design-2026-11-20.md#7-oa-一致性审核)、[同键异值退回约定](student-memory-ontology-and-consistency-design-2026-11-20.md#182-同键异值退回确认)、[定稿一致性审查 F2](student-memory-global-consistency-review-2026-11-20.md)和 [Core 审核工具设计](../../agent-harness-core/docs/memory-agent-tools-and-autofill-design.md#73-一致性审核3-个)。项目既定的 JSON 单写入与正式业务数据归属见 [项目记忆](../MEMORY.md)。

## 2. 当前代码与接入点

| 已有结构 | 第三阶段落点 |
| --- | --- |
| Core 的 `Agent.run` 装配 `SessionStore`、`SystemPromptBuilder`、`LlmProvider` 和 `ToolRegistry`。`runAgentLoop` 按 `maxSteps` 请求模型并执行工具，通用 `AgentScope` 只有 `sessionId` 与取消信号。 | 新建 `plugins/audit/` 把宿主签发的业务 scope 绑定到独立注册表。沿用 Fill runner 的临时 store、受限子进程和结构化结果投影。Core 的聊天 Session 和领域 Session 仍各自承担现有职责。 |
| `submit_node` 原子保存提交快照、附件与尝试号。普通表单可以直接 `approved`，已通过表单重提也走直接通过分支。 | `enforce` 表单在该事务内建立 `reviewing` 提交、审核 run 和一致性任务。正式样本从同一提交快照取得。 |
| `audit_jobs` 和 worker 按脚本 runtime generation、内容 hash 和策略领取。`complete_audit_job` 将 `passed` 归约为业务状态，普通脚本缺少 `passed: true` 会走失败分支。 | 增加内建一致性执行分支及类型化结果入口。复用 `audit_jobs`、重试、当前尝试与恢复机制，显式区分人工复核、技术失败和业务不一致。 |
| `file_reviews.finish_step` 推进文件顺序审核。`manual_approve_audit_job` 和 `decide_file_review` 也能定稿，后者可改判末步。现有通用人工通过要求待审附件。 | 一致性作为实质审核步骤。把附加证据复核挂到所有受控的最终通过入口。表单待核对接入已有教师查看路径，增加按提交及回执约束的处理动作。 |
| `personal_filling.source_record` 已实现按正式发布版本、名单、账号、真实流程、有效尝试和路由读取结构化通过记录。`effective_files` 能识别正式审批后的有效附件替换。 | 复用可共享的资格判定和定位方式。审核另外验证发布者的来源授权和用途，使用审核专属 scope。复用 `memory_document_parser`；文件读取及授权由 OA 宿主提供。 |

[Core 架构](../../agent-harness-core/docs/architecture.md) · [Agent](../../agent-harness-core/src/core/agent/agent.ts) · [Agent Loop](../../agent-harness-core/src/core/agent-loop/run-agent-loop.ts) · [ToolRegistry](../../agent-harness-core/src/core/tools/registry.ts) · [Fill runner](../../agent-harness-core/src/plugins/fill/job-runner.ts) · [正式提交](../backend/app/repositories/flow_instances.py) · [审核队列](../backend/app/repositories/audit_jobs.py) · [顺序审核](../backend/app/repositories/file_reviews.py)

### 2.1 依据使用场景核对现有能力

| 环节 | 现有能力与本期缺口 |
| --- | --- |
| 教师配置 | 设计器已有节点审核配置和脚本参数。`version_config` 会叠加部分实时参数。本期在同一个节点配置入口增加一致性规则编辑区，将 `consistencyReview` 固定在实际发布快照，避免脚本参数热更新影响已提交的规则。表单节点也能配置独立的一致性审核。 |
| 记忆语义 | 第一阶段已有 `entity`、`fact`、别名、`subjectMemoryRef` 和限定信息，但不同作业生成的 `predicate` 和别名可能不同。现有 `search_memories` 是抽取任务下的确定性检索，返回 `partial`。本期由审核专属查询在同一学生范围内发放候选，由 MemoryAgent 完成语义对齐。 |
| 值与证据 | 第一阶段提案通常为 `proposed`，`allowedUses` 为 `memory_extraction`，证据引用与 hash 主要锁定事件。事件证明存在来源，审核还需要从正式提交取到具体字段或单元格的原值。本期由 OA 宿主签发精确证据引用并读取原值。 |
| 历史覆盖 | 抽取有首次启用水位，且后台运行可能落后于正式审核。本期需要对已授权的正式通过记录提供按任务补取，并在仍无法定位时报告覆盖不足，确保变量不会因抽取延迟被判定为无历史。 |

[节点审核编辑器](../frontend/src/features/academic-flow/AcademicFlowDesigner.tsx) · [发布参数叠加](../backend/app/repositories/published_node_parameters.py) · [记忆检索](../backend/app/repositories/memory_agent_queries.py) · [Memory 提交](../backend/app/repositories/memory_agent_operations.py) · [Session 证据记录](../backend/app/repositories/memory_flow_sessions.py) · [抽取起始水位](../backend/app/repositories/memory_agent_jobs.py)

## 3. 全局变量规则与语义对齐

教师在节点 AI 审核规则中写入需要核对的语义，例如「请核对本次材料里的实习单位是否与 `{{公司名}}` 一致」。`{{公司名}}` 是通用语法的一个示例。相同机制可解析 `{{本学期高数课号}}` 或 `{{当前实习起始日期}}`。变量表达、当前提交的字段名和记忆里的名称、属性键或别名分别来自各自的上下文。

| 同一条 `{{公司名}}` 规则 | 本次提交中的字段 | 本人记忆中的候选 | 对齐后比较 |
| --- | --- | --- | --- |
| 学生 A | `实习单位` | `接收单位` 所指向的实习公司实体及其名称 | 按学生 A 的实习事项和正式来源核对 |
| 学生 B | `企业全称` | `签约企业` 所指向的实习公司实体及其名称 | 按学生 B 的实习事项和正式来源核对 |

提交字段包括稳定的定位、标签、说明、类型与邻近上下文。对每个变量引用，MemoryAgent 分别定位本次待核对字段和该学生记忆里的实体或属性。字段名称可以随表单版本、文档模板或学生实际提交的材料而异。同一原生表单版本仍使用发布时的稳定字段 ID。候选按节点业务语境、主体、实体类型、关系、时间和用途过滤。若同一学生存在两段实习而规则与上下文无法确定是哪一段，返回歧义。如果规则校验的是名称，取实体中可核验的名称属性。如果规则校验的是实体身份，双方均须能定位到可验证的同一身份体系。

同一个节点可写「核对当前实习单位与 `{{公司名}}` 一致，并核对起始日期与 `{{当前实习起始日期}}` 一致」。两个变量分别携带各自的字段定位、记忆实体或属性、有效时间和比较结果。若同一变量在两条校验中重复出现，每条保留自己的字段定位。仅当语义和限定相同时复用本次变量解析结果。

[全局变量语义解析](student-self-memory-galaxy-architecture-2026-11-20.md#9-全局记忆变量表达可以自由取值必须有依据)

### 3.1 发布配置与来源契约

在节点 AI 审核配置中增加可选 `consistencyReview`。教师保存规则原文，可填写事项、周期、比较字段等线索。发布时提取 `{{变量}}` 并检查语法、支持的节点类型及显式约束。允许中文、空格和常见业务标点，拒绝空标签、未闭合、嵌套和可执行表达式。`variableRef` 按规则 ID 与出现序号生成，每个已启用的节点规则至少引用一个变量。规则、模式及比较约束计入 `policyHash`，审核 job 在提交事务中固定本次规则。节点预览可以使用合成字段验证语法和定位，学生记忆在正式审核时按学生解析。规则文本及变量结果通过结构化数据递交给一致性审核步骤。

| 属性 | 约定 |
| --- | --- |
| `schemaVersion`、`mode` | 初版 `1`，模式为 `observe` 或 `enforce`。配置缺省即关闭。生产开关只控制新提交的接入。在途任务显式暂停或继续。 |
| `rules[].id`、`ruleText` | 保存规则 ID 和教师输入的原文。每个 `{{变量}}` 编译出 `variableRef`，携带自然语言表达及所属规则。可以在规则文字中给出事项、周期或比较要求。 |
| `targetHint` | 可选。教师可指定当前字段或许可范围，为运行时消歧提供线索。无提示时由 MemoryAgent 在本次提交的可审核字段中对齐。表单定位最终使用 `fieldId` 和 `answerKey`，固定 Excel 使用登记的范围与实际单元格。 |
| `sourceScope` | 宿主按当前学生、发布者、流程版本和审核用途确定。默认枚举当前节点以外、该发布者有权使用的正式来源，包括同一流程的其它节点和合资格历史流程。教师可选缩小流程范围或指定业务条件。历史字段名称由 MemoryAgent 对齐。 |
| `qualifiers`、`validTime`、`valueType` | 主体来自已授权流程实例。对象、学期、考试等限定取自规则语境、正式材料或已授权关系。教师可补充日期口径、计分尺度、单位等业务约束。后端校验最终比较类型及转换。 |
| `rules[].allowFirstBaseline` | 默认 `false`。启用时，允许该规则下有可解析当前值、完整覆盖且经授权范围内确无历史记录的提交建立首条基线。 |
| `auditModelCardId` | 节点语义对齐使用流程发布者的兼容审核模型卡。宿主可复用已有且仍适用的已验证映射。新的语义映射由 MemoryAgent 从宿主签发的候选中提出。 |

同一学生账号代次内的比较键由 `entityKey + propertyKey + qualifiers + applicableValidTime` 组成。`entityKey` 来自已验证的业务 ID 或受规则约束的复合身份，`propertyKey` 来自已验证的字段语义。这个键是审核任务里的比较表示。同一含义可以对应不同的历史 `predicate`，教师编写规则时使用自然语言。标识符保留前导零，数值按十进制精确比较，日期按业务时区和有效期归一。必要的对象、学期或单位缺失时返回歧义。`0` 和 `false` 是值。格式差异按规则定义归一。

### 3.2 候选发放、对齐与原值复核

1. **建立审核范围。** Python 宿主以已领取的任务确定 `taskKind=audit`、`purpose=oa_consistency`、学生账号代次、当前正式提交、节点规则版本及可访问 OA 来源。通过 JSON owner 读取候选元数据时，根据来源类型、事件业务引用和当前 OA 权限筛选，签发 OA 专用候选。既有记录按原 `allowedUses` 管理。只从授权 OA 材料构建审核投影。混合来源的记录只使用可从授权 OA 材料独立重建的部分，私有别名和会话内容留在抽取用途内。
2. **按任务提供候选。** 从现有 Memory 读取同一学生的实体、属性、别名、关系及已知限定。结合规则表达、节点业务语境、当前字段定义和已授权来源字段的标签做有界候选召回。条件包括属性语义、对象角色及有效时间，可跨不同 `predicate` 和字段标签。命中上限时返回任务内游标和覆盖情况。允许在授权范围内定向读取旧通过记录及新近通过但尚未抽取的记录，在本次任务内生成只读候选及证据，供同一个 MemoryAgent 对齐。按次补取结果带正式来源引用，持久 Memory 仍由抽取链路维护。
3. **固定语义对齐。** MemoryAgent 对每个 `variableRef` 提议 `fieldRef`、`candidateRef`、需要时的 `attributeRef`，以及引用业务关系或限定的理由码。候选选择时只提供字段说明、必要的对象限定与来源语境。本次待比值及其在其它字段或文本中的转述从投影中剔除。用于确定对象的其它结构化字段可按规则提供，例如实习批次。后端用一次不可变的 `bundleRef` 固定映射，同一运行拒绝变更已定的映射去试探比较结果。
4. **复核并取值。** 根据候选指向的正式来源签发 `evidenceRef`，绑定 `submissionId`、`attemptNo`、`flowVersionId`、字段 ID 与 `answerKey`，或绑定有效文件版本、内容 hash、工作表与准确单元格。现有事件只有提交级引用时，先以正式材料定义定位精确字段。出现多个合理定位时返回歧义。后端从锁定定位读取类型化原值及身份限定，复核对齐所用别名或关系的证据。能够直接支撑自动比较的依据包括相同的业务 ID 与属性、经校验的字段语义映射，或正式材料里足以区分其它候选的角色及结构化限定。只有标签相似度而缺少这些依据时进入待核对。按完整比较键检查同范围的通过历史。可缓存表达与语境指向的查询语义，各学生的实体和取值在本次任务重新解析。

读取历史时检查账号代次、真实流程、正式版本、有效名单、当前发布者的范围、当前有效尝试及审核状态。排除本次提交及草稿、被退回、被替代、已重置、作废和失权记录。Memory 候选的相似度、热度和数量只用于定位。`proposed` 可作为定位线索，审核依据须能从允许用于 OA 的正式记录独立复核。覆盖按变量记录，使用正式来源清单登记已扫描、已排除、尚未读取及语义待确认的范围。查询命中上限、已知来源读取失败或仍有可能匹配的来源未能消歧时返回 `partial`。完成授权范围核查才可判定一致或自动退回。

若历史字段由第二阶段填写而来，读取同一次正式提交的 `memory_fill_json` 摘要及附件 hash，按派生链归并同源材料。仅可用已授权的独立 OA 原始证据证明异值，不能把 `proposed`、私聊或单纯复制升级为独立依据。无法确认派生位置的固定表格按 `partial` 处理。正式附件校验文件归属、发布模板与固定定位、有效文件版本和内容 hash。`effective_files` 可能提供有 `content_version` 但暂无可信 hash 的人工替换件，首批对该字段回报覆盖不足，待可固定版本与 hash 后再取作证据。公式缓存、隐藏格和 OCR 结果不用于自动退回。

对于历史已经通过的配置样本，可明确标记为基线。范围内如果还有可写入的新来源，启用强制审核前应核对该组来源的终审入口接入了同一比较规则和定稿校验。基线后来可写入新版本时也做这项检查。未覆盖的入口保持观察，并在启动核对中标明涉及的流程与规则。

[现有历史来源读取](../backend/app/repositories/personal_filling.py) · [正式附件版本](../backend/app/repositories/effective_files.py) · [填写派生链](memory-agent-phase-2-design-2026-12-01.md#52-回执与跨存储恢复)

## 4. Core 工具、宿主协议与结果

```mermaid
flowchart LR
    S["正式提交与持久审核任务"] --> H["宿主固定目标、规则和权限"]
    H --> C["MemoryAgent 按学生对齐变量、记忆和当前字段"]
    C --> B["宿主核验来源并比较本次值与记忆证据值"]
    B --> R["生成有证据的审核结果"]
    R --> V["SQLite 定稿事务复核当前证据"]
    V --> A["现有审核步骤与学生处理入口"]
```

`AuditTaskScope` 由已领取任务创建，绑定 `schemaVersion`、`taskRef`、`attemptToken`、`taskKind=audit`、`purpose=oa_consistency`、`subjectGeneration`、`targetHash`、`policyHash`、截止时间与限额。使用教师模型卡时，宿主另固定卡的身份和 revision，定稿前复核。`candidateRef` 是宿主签发给某个变量的短期引用，可指向带版本的 Memory，也可指向从正式材料按任务补取的候选。后端回执按实际来源记录 `memoryRef/revision` 或正式候选来源。Node 只接受本次任务已签发的引用。固定 Python gateway 重新查询任务、账号、发布规则和当前材料。TypeScript 和 Python 使用同一份版本化契约及测试样例。

| 工具 | 参数与宿主返回 |
| --- | --- |
| `get_audit_target` | 首次调用 `{}`，续页 `{ variableRef, cursor }`。返回变量表达和规则语境、已授权的 `fieldRef`，以及按变量签发的 `candidateRef` 和可用 `attributeRef`、限定引用与候选覆盖。只提供定位语义所需的投影。 |
| `build_consistency_bundle` | `{ mappings: [{ variableRef, fieldRef, candidateRef, attributeRef?, basisRefs }] }`。每个变量最多提交一个映射，`basisRefs` 引用已发放的业务限定或关系。宿主校验引用、锁定映射，核验历史和双方原值，返回 `bundleRef`、`bundleHash` 和逐变量状态、覆盖及证据引用。没有映射且无法确定原因的变量记录为 `unmapped`，进入待核对。只有宿主确认完整扫描与确无候选时才记录 `missing`。 |
| `propose_audit_result` | `{ bundleRef, bundleHash, issues: [{ variableRef, fieldRef, evidenceRefs, reasonCode }] }`。宿主验证引用归属与理由码后签发短时 `proposalRef`。允许提交空 `issues`，宿主仍按全部必核变量生成结果和提示。 |

参数层拒绝任意路径、资源 ID、学生 ID、SQL 和自由检索范围。给模型的结果只含必要字段语义、限定及最小证据视图。当前和历史材料读取在宿主内完成。模型回答正文及工具内嵌伪造引用当作数据处理。Core job 的 stdout 只投影 `taskRef`、状态和实际工具回执产生的 `proposalRef`，拒绝以模型自然语言、空结果或 `max_steps` 当作审核结果。短时证据包和提案可参照 Fill 使用 JSON owner 保存引用、摘要及过期时间，按学生代次纳入清理。附件原文和工具对话不写入作业或日志。最终业务回执留在 SQLite。

首批沿用 Fill 的保守上限，最多 8 模型步、16 次工具调用、64 个签发引用、单次工具 15 秒、单次结果 32 KiB、累计结果 192 KiB，宿主作业总时限 90 秒。以上是初始配置上限。计数、分页和取消由程序执行。需要新建语义映射时使用发布者审核模型卡，并在宿主校验 HTTPS、模型名称、原生 tool calling 及端点兼容性。现有 `DeepSeekProvider` 适配 OpenAI 风格 `/chat/completions`，模型卡还可能使用其他供应商或自定义请求选项。首批仅对验证兼容的卡启用语义辅助，确定性规则可无模型运行。模型密钥由 Python 解析后只供本次 Node runner 使用，Python 证据子进程不继承该密钥。

| 逐项结果 | `enforce` 处理 |
| --- | --- |
| `consistent`、`temporal_change` | 覆盖完整且有明确比较键或业务有效时间时，本检查步骤通过。其它审核步骤继续执行。 |
| `insufficient_evidence` 且覆盖完整、历史为空 | 规则明确允许建立首条基线且本次值可解析时，本步骤标记「无历史对照」并继续；其余进入业务待核对。已有记录失权或读取失败时不适用首条基线规则。 |
| `conflict` | 同键同范围、证据完整且合资格历史形成单一相异值时，经定稿事务复核后走现有退回。历史自身互相冲突、其它必核规则未完成、或来源无法按权限解释时转人工核对，保留冲突证据。 |
| `ambiguous`、`conflicted`、`forbidden`、业务性 `insufficient_evidence` | 保持 `reviewing`，任务完成并记录 `needs_review`。分别说明当前字段或记忆候选歧义、历史多值、来源失权、无足够依据。涉及失权时仅展示可披露原因。教师可补充节点语境或提交可核验的更正依据。 |
| `unavailable`、技术性 `partial` | 临时故障按现有退避重试，重试耗尽进入 `audit_error`。固定预算内无法遍历完整范围时转待核对，由教师缩小规则语境或授权范围后复算。旧版本或已取消任务终止。 |

宿主逐条汇总必核规则。存在技术性缺口时走重试，有业务歧义时走待核对。自动退回须所有必核规则均完成，并至少有一项符合退回条件。确定性路径直接产生与 Core 路径同形的审核结果。接到 `proposalRef` 时，宿主读取自己生成的整份比较结果，模型返回的 `issues` 仅提供可验证的解释线索，遗漏字段不能把冲突变成通过。

每个变量分别记录 `resolutionStatus` 与 `comparisonStatus`。前者可取 `resolved`、`missing`、`ambiguous`、`conflicted`、`forbidden` 或 `unavailable`。未能形成映射且原因未确定时，记录 `ambiguous` 并附 `unmapped` 原因码。后者在取得有效值并确认可比时产生，取 `consistent`、`conflict` 或 `temporal_change`，其余按证据不足或技术失败处理。`conflicted` 表示历史自身有多个有效值。`conflict` 表示同一比较范围内，本次填写与有依据的单一历史值不同。模型提出的高置信度用于排序。宿主需要完整覆盖、可定位的证据和可验证的对象及语义限定才能自动定稿。缺少其中任一条件时按表中待核对或重试路径处理。

`audit_jobs.result_json.consistency` 保存 `schemaVersion`、`mode`、`submissionId`、`attemptToken`、`targetHash`、`policyHash`、`scopeFingerprint`、`outcome` 及 `items[]`。`outcome` 取 `step_passed`、`conflict` 或 `needs_review`。每项保存 `ruleId`、变量引用、字段定位、记忆引用及版本、实体或属性引用、语义限定、变量解析状态、判定码、覆盖、正式来源引用和证据摘要。技术失败沿用队列的错误记录与退避字段，保留错误代码供运行诊断。向学生和教师渲染原始值前，按当前权限重新读取证据引用。

`observe` 保存同一结构化结果，按现有业务路径决定审核状态。观测记录只保留原因码、版本引用、覆盖和最小摘要。学生侧返回允许本人查看的定位、原因和下一步，教师侧按当前来源权限投影。Outbox 继续使用原有业务事件和幂等键，外部通知只带状态和任务入口，历史值留在经授权的网页视图。

## 5. 作业、状态与并发定稿

1. **任务接入。** 复用 `audit_jobs` 和 `audit_runs`。使用保留的内建执行器标识 `memory-consistency`，以 `snapshot_json.executor` 及配置版本识别。保留 `script_id/generation/content_hash` 既有列，通过明确的内建分支验证执行器版本和发布规则。领取、恢复、取消、学生重试及工作列表均识别该分支，避免旧脚本目录扫描取消内建任务。`enforce` 把一致性步放在普通 AI、评分和人工步骤之前，并保存合成步骤序列到本次 `audit_runs`。原步骤仍按原有 ID 和相对顺序绑定。`observe` 在同次提交事务建立任务，允许对当前 `reviewing` 或 `approved` 的正式提交观测，业务状态机忽略该任务。观测任务使用保留的 `step_index=2147483647`，由 `executor` 与 `mode` 分支领取，排除在普通步骤数、索引和脚本展示之外，复用现有唯一索引及删除级联。运行时把启用节点既有的文件审核配置适配成一次提交内的步骤快照，保留旧版脚本或人工步骤的有效行为。`enforce` 的表单同时具有 `autoApprove=false` 时，仍需人工通过，明确建成末尾人工步骤。
2. **执行。** 从同一只读业务快照取目标和来源范围，记录变量表达、比较键、`memoryRef/revision`、原始证据引用，再计算 `targetHash`、`policyHash` 与 `scopeFingerprint`。正式证据指纹由稳定排序后的比较键、授权状态、所有合资格历史的提交与尝试标识、来源状态、有效文件版本及摘要生成，包含无记录的比较键。附件读取采用受限对象存储与字节哈希复核，在 SQLite 写事务之外完成。使用现有 job ID 和领取 `attempt_count` 组成执行凭据，恢复后旧执行结果不能完成新尝试。模型和解析取消沿用 worker 的取消检查。
3. **提交。** `complete_consistency_audit(job_id, attempt_token, result)` 使用 `BEGIN IMMEDIATE`，核对当前任务、提交和审核步骤，再以同一个连接重查来源范围和目标指纹。新增、撤回、改判、换文件、名单变化、重置及模型配置变动均使相关结果失效并重建，或终止已失权任务。模型、OSS、文件解析和 JSON owner IPC 均在写事务外。进入事务前复核本次记忆引用与版本。事务内以正式证据重新判断比较前提，记忆和索引状态不单独作为定稿依据。短事务复核文件元数据与版本，文件 key 应满足当前不可变存储约定。待核对结果保存于 `result_json`，保持步骤待处理。通过才推进当前步骤，退回才执行现有退回状态与业务通知。
4. **最终通过。** 审核步通过后若后面还有内容或人工审核，最后一个通过入口仍需在自身 `BEGIN IMMEDIATE` 下跑共同的 `verify_consistency_finalization(connection, submission_id)`。覆盖 `submit_node` 的直接通过与已批准重提分支、`complete_audit_job` 的普通分支、`finish_step` 的顺序审核末步，以及 `manual_approve_audit_job` 和人工改判。受控的直接通过先进入一致性任务。最后定稿遇到新证据时保持 `reviewing`，重排一致性任务，事务内保留普通审核结果和发生在当前提交、材料及策略快照上的步骤回执。一致性重新通过后，状态机只推进那些仍匹配快照的已完成步骤，遇到变更则重执行对应步骤。两个不同提交先后获得 SQLite 写锁，后定稿者需要看见前者通过后形成的新可比较记录。
5. **更正。** 学生沿现有修正与重提路径提交。确需更正已通过事实时，授权审核者必须核对当次 `submissionId`、证据包指纹、受影响的历史事实与更正依据。经同一事务定稿后，将替代关系及理由写入现有审核结果和审计记录，旧提交保留历史版本。历史查询仅在更正提交及更正授权仍有效时应用该替代关系，并把关系及版本纳入 `scopeFingerprint`。更正被撤回时重新按当前有效记录判定。历史冲突无法得到明确授权或证据时保持 `needs_review`。跨流程更正权限以所有被替代来源均获授权为前提，首批试点由同一发布者处理。
6. **恢复。** SQLite 持久结果以 `jobId + attemptToken` 关联，业务转移、回执与原有通知审计事件一起提交。进程在提交后退出时查询既有回执。扩展 JSON 与 Session 通过既有 `capture_review_transition` 及可重放捕获记录消费结果；持久对账引用绑定提交及状态，不重新抓取后来变化的草稿。账号冻结检查在读取和定稿前执行，SQL 定稿依据正式账号与业务行状态。现有账号删除冻结先写 JSON 再执行 SQLite 删除，强制审核试点需验证冻结到删除的并发路径。若要求冻结发生即禁止业务定稿，需先使删除冻结在同一个 SQLite 定稿边界可见。字典或图谱投影可以异步恢复，审核证据由正式 OA 主存读取。

[现有任务恢复与重试](../backend/app/repositories/audit_jobs.py) · [教师顺序审核](../backend/app/repositories/manual_reviews.py) · [通知审计记录](../backend/app/repositories/bot_outbox.py) · [Session 审核事件](../backend/app/repositories/memory_flow_sessions.py) · [账号删除顺序](../backend/app/repositories/user_deletion.py)

## 6. 实施任务

### 任务一 · 发布规则与确定性比较

预定新增 `backend/app/domain/memory_consistency.py`，在 `domain/workflow.py`、`repositories/workflows.py` 与现有审核配置入口校验发布策略。教师端在 `frontend/src/features/academic-flow/AcademicFlowDesigner.tsx` 的节点配置中接入规则、变量预览和校验错误。新增 `repositories/memory_consistency_sources.py`，提供 `list_audit_candidates(connection, target, policy, variable_ref, cursor)`、`build_consistency_bundle(connection, target, policy, mappings)` 及 `compute_scope_fingerprint(connection, target, policy, verified_mappings)`，共用来源选取逻辑。验证映射后，定稿用同一套查询重查全部影响范围。发布时编译节点规则里的 `{{变量}}`，执行时按学生、任务与用途签发候选。

- [ ] 交付发布与历史来源测试，覆盖同一发布者非同一学生、跨发布者、无权限及教师预览，核对同名异义、不同学期、`00123`、`0`、单位不明、合法时间变化和历史多值。用同一条规则分别审核两个学生，覆盖本次字段名与记忆属性名各异、实体同名但角色不同、多个候选无法消歧，以及多个通用变量在同一规则中的独立解析。
- [ ] 交付固定 XLSX 定位、内容版本校验与第二阶段来源链去重。覆盖原件、派生副本、人工替换缺 hash、重复提交和公式格。

### 任务二 · Core 审核 runner 与 Python 网关

预定新增 `agent-harness-core/src/plugins/audit/{types,protocol,tools,python-gateway,job-runner}.ts`，从 Core `src/index.ts` 导出 `registerAuditTools`、`createPythonAuditGateway` 和 `runMemoryAuditJobRequest`。在后端 `services/memory_consistency_gateway.py` 接收固定调用，在 `services/memory_consistency_runner.py` 装配入站任务、取消和模型卡。

- [ ] 交付三工具的 scope、引用发放、提案验证、限额与取消测试，覆盖变量与字段引用串用、跨学生候选、伪造模型成功、新一次领取收到旧 worker 结果、不兼容模型卡及错误 stdout。验证待比值不会进入候选选择上下文，错填值即使命中另一实体也不会影响变量对齐。
- [ ] 用确定性 provider 验证真实 Node → Python → 宿主调用链。核对 stdin、stdout、stderr、作业结果和 provider 输入各自的字段白名单。

### 任务三 · 现有审核状态机与教师确认

修改 `repositories/audit_jobs.py`、`services/audit_job_worker.py`、`repositories/flow_instances.py`、`repositories/file_review_tasks.py`、`repositories/file_reviews.py` 和 `repositories/manual_reviews.py`。按 `audit_jobs.result_json.consistency` 投影结果。现有学生页面与教师审核界面补充字段定位、待核对状态和按引用执行的教师处理动作。服务端权限检查先于历史证据展示。

教师提交详情增加待核对投影。拟在 `api/routes/workflow_admin.py` 增加 `POST /api/workflow-admin/node-instances/{node_instance_id}/consistency-review`。处理请求绑定 `submissionId`、预期 `scopeFingerprint`、动作（`recheck` 或 `confirm_correction`）、当前已签发的更正材料与历史引用以及理由。`recheck` 重新入队并返回 `202`。`confirm_correction` 通过服务端定稿校验后返回本步骤回执。证据或尝试变动返回 `409`。有后续审核步骤时，整个提交的通过仍需通过末步复核。学生通过已有正式提交入口修正与重提。

- [ ] 交付 `observe` 与 `enforce` 的任务生命周期，覆盖普通表单、已通过表单重提、单文件顺序 AI 与人工步骤、人工改判、学生重试和启动恢复。
- [ ] 让两个独立 SQLite 写连接并发定稿同一比较键的异值，用例要求后定稿者重查。再覆盖通过后撤回来源、审核步骤间更换附件、来源名单撤权、账号代次变化、进程在提交后退出和不重复推送退回事件。补测 `approved` 观测任务能领取、`observe` 的失败不会改变提交状态，`enforce` 的表单人工末步不会被跳过，定稿重新检查会复用仍有效的文件审核步骤。
- [ ] 交付现有教师界面与学生重提入口的业务验收，区分真正冲突、业务待核对和服务失败。校验隐私隔离、发布规则变更、结构化提示、历史更正和原审核步骤可见性。

### 任务四 · 集成与发布试点

- [ ] 从 `agent-harness-core` 执行 `npm test`、`npm run typecheck` 和 `npm run build`。从 `moyin/backend` 执行 `python -m pytest -q tests/test_memory_consistency_sources.py tests/test_memory_consistency_audit.py tests/test_flow_runtime.py tests/test_audit_script_runtime.py`，并在 `moyin/frontend` 执行类型检查。新增测试文件按本文任务命名。遵循项目既有 Node 与开发启动规范。[项目约定](../AGENTS.md)
- [ ] 在指定的合成学生与流程上走完整网页链路，先验证表单，再验证固定 Excel。使用同一组节点规则分别验证学生 A / B 的不同字段名、不同记忆实体和不同值，另验证非公司类变量、同学期异值、不同学期合法差异、历史空但覆盖完整、历史未授权、历史本身冲突、重复提交同一记忆来源、网络和 OSS 故障、规则变更和正式重提。
- [ ] 先发布观察模式，汇总实际触发数、各状态分布、人工复核量和误报样本。试点样本中，非法来源、歧义、技术失败及跨学生读取不得触发自动退回。对明确冲突、合法时间差异和并发定稿各保留一条可追溯验收记录，再启用指定节点强制模式。
- [ ] 核对关闭开关与回退。停止新任务接入，检查挂起任务和审核 run。明确继续、人工接管或取消后重提的路径，保留正式提交、已定稿结果及审计记录。含一致性步骤的在途提交先收敛到可由旧版本识别的状态，再回退应用。

### 核心使用场景验收

教师在一个节点保存规则「核对实习单位与 `{{公司名}}` 一致，并核对实习起始日期与 `{{当前实习起始日期}}` 一致」。使用同一规则快照和两名合成学生，源字段和提交字段采用不同名称，日期用例延伸到固定 `.xlsx`。同一版本原生表单使用共享的已发布字段 ID，学生材料的不同表述通过授权附件或不同正式来源版本覆盖。

| 场景 | 预期结果 |
| --- | --- |
| A 的历史字段「接收单位」解析为海岬科技，B 的历史字段「签约企业」解析为松林数据，两人分别填自己的公司 | 两人的 `{{公司名}}` 各自 `resolved` 并判 `consistent`。规则版本相同，候选、值及证据分别归属当前学生。 |
| A 的本次值误填为另一段实习的公司，节点与正式材料已给出当前实习批次 | MemoryAgent 仍将变量绑定到当前批次。日期一致且所有必核项有完整覆盖时，仅公司字段产生 `conflict` 并按强制模式退回。 |
| A 同批同时有两个有效的历史公司值，或本次材料同时存在两个无法区分的待核字段 | 历史多值记为 `conflicted`，字段歧义记为 `ambiguous`。两者均进入 `needs_review`。 |
| 日期变量使用 `{{当前实习起始日期}}`，历史表单写「入岗时间」，当前材料是登记的 Excel 日期格 | 独立对齐日期的字段、属性及批次，按模板和业务日期归一后比较。公式缓存或无法确认单位时转待核对。 |
| 只有私聊候选、正式证据只能定位到事件且没有明确字段，或来源尚未抽取 | 私聊候选不发放。字段无法定位时进入待核对。有可访问的正式通过记录时执行任务内补取，成功后沿同一语义链路比较。 |

验收记录关联节点规则版本、学生代次、变量状态、字段定位、证据引用、比较结果与最终业务回执。观察样本按变量类型和来源记录覆盖率、对齐结果及错误退回数，避免只凭一个变量示例推断其他变量的效果。

## 7. 需要在评审中确认的实施默认值

- 原生表单和固定 Excel 共用节点 `{{变量}}` 规则。教师可选填线索帮助消歧。首批跨流程来源范围、观察模式及强制审核策略作为试点默认值。
- 采用现有审核作业持久化一致性任务，增加内建执行分支。MemoryAgent 做语义对齐，后端用正式 OA 来源验证变量依据，并通过 SQLite 定稿事务复查比较范围。
- 教师更正动作携带当前证据包指纹、目标历史记录和更正理由。现有跨流程授权不足时进入待核对，涉及更大授权范围的更正规则另行评审。

## 8. 本地实现与验收边界

- CoreAgent 通过 TypeScript 的 `align_audit_variables` 接收宿主已筛选的字段和候选描述，只返回本次任务的引用。当前实现一次性投影有界候选，宿主在进程外取正式业务原值、比较和写回执。节点规则、任务参数和回执分别使用既有 `flow_versions.config_snapshot`、`audit_jobs.snapshot_json` 和 `audit_jobs.result_json`。记忆继续由现有 JSON 服务读取。本阶段代码不含数据库迁移。
- 支持原生表单及登记单元格的固定 XLSX。同标签或有原值与事件证据支持的 Memory 别名可参与强制比较。只有模型提出的语义对应关系时会记录候选比较，交教师核对。授权来源超出本次上限、无法读取或无法唯一定位时进入待核对。
- 教师可在当前提交详情重新核对或凭理由确认待核对项。确认绑定本次提交和证据指纹。已审文件改判时，证据变动会先触发重检，原审核决定继续有效，直到教师完成改判。学生修改已通过的强制审核表单后，新提交重新审核，下游按既有更正机制重新计算。
- 当前版本把需要复杂时态判断或同名实体消歧的记录交由教师核对。跨提交确认值的替代关系仍待实现。
- 本地部署使用编译后的 `agent-harness-core/dist/plugins/audit/job-runner.js`。试点先在节点编辑器选用本流程发布者的 HTTPS 工具调用模型卡，配置观察模式，用合成学生验证后再切换强制审核。真实模型与实际对象存储的联调结果需单独记录。
- 本地验证覆盖了隔离 SQLite 与 JSON owner、两个学生的来源隔离、撤销历史提交后的重检、教师权限和失效回执、已审状态下的失败重试，以及 Python 通过标准输入调用编译后的 TypeScript。模型接口联调使用本机 HTTPS 替身。SQLite 表清单在提交与审核前后相同。
