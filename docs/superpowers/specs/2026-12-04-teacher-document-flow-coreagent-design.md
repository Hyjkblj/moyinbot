# 教师端文档生成接入 CoreAgent 设计

2026-12-04 完成本地代码收尾，待教师端端到端验收。

## 1. 目标

把教师上传 DOCX/PDF 到学生最终执行的流程草稿之间的生成职责重新划分。CoreAgent 负责在授权的文档证据中定位信息、整理成原子业务要求并说明不确定项。Moyin 确定性编译器依据经过校验的业务要求合并可合并的操作，生成现有 OA 节点和依赖。教师审核当前原文、实际节点和学生执行路径后，继续使用现有流程发布链路。

重点降低重复表单、重复上传、冗余通知及无来源前置依赖，同时发现漏掉的业务要求、字段必填性错误和描述与学生实际操作不符的问题。

成功标准如下。

- 每项会影响学生任务的业务要求都关联有效原文位置，并能追溯到一个或多个已编译节点，或标记为需教师处理的问题。
- 每个编译产生的学生提交动作都可追溯到至少一项业务要求。
- 相同提交机会中的重复要求合并为一项操作，合并后保留所有原文引用。
- 明确不同的对象、提交机会、时间、先后关系和审核安排保持独立。
- 生成结果通过现有 `validate_flow_config`，教师仍显式审核及发布。
- CoreAgent 只使用当前作业发放的文档引用。浏览器预览或停止分析均不会产生流程数据库写入。
- 不新增数据库表，复用现有 JSON 工作区、`flows` 草稿、公告附件及发布版本。

## 2. 现状与代码依据

旧版教师页面先上传文件和选择模型卡。后端解析原文，网页依次提交业务分析、候选节点生成及候选校验。两次模型调用分别生成业务分析及原生节点和连线。候选校验后可进行最多两次模型修复。

候选通过后，后端把业务节点保存到 OA 草稿，复用或补充「阅读通知与下载原文」首节点，并挂载学生可按权限下载的原始文件。随后进入设计器微调、名单、预览、文档审核及显式发布。 [工作区阶段](../../../backend/app/services/flow_import_workspace.py) · [候选契约与校验](../../../backend/app/domain/flow_import.py) · [保存与发布复核](../../../backend/app/repositories/flow_imports.py)

CoreAgent 提供 TypeScript `ToolRegistry`、限步 Agent Loop、每作业独立工具注册及 `inspect_document`、`read_evidence` 文档工具。工具通过 `DocumentGateway` 读取授权证据，并限制引用、定位、调用次数和响应体积。文档生成使用独立的 `runWorkflowAuthoringJob`，读取当前教师上传的工作区证据。 [文档工具定义](../../../../agent-harness-core/src/plugins/documents/tools.ts) · [文档生成作业](../../../../agent-harness-core/src/plugins/workflow-authoring/run-job.ts) · [Core Agent Loop](../../../../agent-harness-core/src/core/agent-loop/run-agent-loop.ts)

现有设计已明确，学生下载原文需挂在唯一的首通知节点，未暂存草稿使用浏览器隔离工作区，正式发布不能被模型调用。第三阶段表单和文件节点配置已使用 MemoryAgent TypeScript Core 的相邻接入模式，可供 runner 装配参考。

## 3. 范围

### 本期范围

- 复用已有 DOCX/PDF 解析及 PDF 本地 OCR、证据块、原文私有 OSS、模型卡、取消和工作区恢复。
- 在 `agent-harness-core` 增加文档生成专用 TypeScript 插件、Schema 和 job runner。
- 在 Moyin 增加该 runner 的受限调用适配器、作业证据 gateway、需求校验与确定性节点编译。
- 更新教师生成结果和文档审核必要的信息展示，包括业务要求、学生操作、来源及阻断问题。
- 复用现有流程草稿、附件引用、审核哈希、名单和发布事务。
- 使用工作区 JSON version 区分新旧生成任务，不自动改动已保存或已发布的流程。

### 不属于本期

- 自动发布流程或自动批准教师审核。
- 自动创建学生名单，臆测审核人、截止时间、文件模板、学生答案或业务规则。
- 执行由模型生成的脚本、SQL、任意 URL、shell 命令或数据库写操作。
- 新建 SQL 表、记忆存储、队列服务或公开文档存储。
- 引入当前运行时未支持的动态审批、会签、自动分支表达式或外部通知渠道。
- 重做 OA 画布。保存后的节点仍使用现有设计器编辑。

## 4. 方案选择

| 方案 | 实际职责 | 评估 |
| --- | --- | --- |
| CoreAgent 提取要求，Moyin 确定性编译 | CoreAgent 阅读已授权证据，产出结构化原子要求及归组建议。Moyin 编译器检查归组兼容性、要求覆盖、能力映射及依赖后生成 OA 配置。 | **采用。** 复用 TypeScript Core 文档工具，且把最终图结构和持久化留在可确定验证的业务代码中。 |
| CoreAgent 直接调用创建节点、连线及保存工具 | 模型每次调用一个图写入工具，逐渐拼接 OA 流程并决定保存时机。 | 能动态调整，但每次节点操作会扩大可变状态，需要处理部分写入、重试和图版本并发。不能满足最小职责下的流程生成要求。 |
| 继续使用阶段式 JSON 模型调用 | 使用当前模型 HTTP 客户端，强化现有分析 JSON 与图 JSON 提示词及校验。 | 改动较小，仍一次性让模型规划完整图，工具调用预算、按证据读取和逐项验证均未进入这条链路。 |

用户已指定 CoreAgent 与 Tools。本文件按受控工具编排作为实现方式。

## 5. 整体架构

```mermaid
flowchart TD
    T[教师上传文件及选择模型卡] --> P[Moyin 现有解析器与 OCR]
    P --> W[带签名的工作区及证据块 JSON]
    W --> H[Moyin 作业装配器与本次范围]
    H --> A[TypeScript CoreAgent 新工作流作业]
    A --> I[inspect_document]
    A --> R[read_evidence]
    A --> V[validate_requirement_plan]
    I --> G[工作区证据 gateway]
    R --> G
    V --> G
    A --> Q[最终 RequirementPlan JSON]
    Q --> C[Moyin 确定性流程编译器]
    C --> X[RequirementPlan 覆盖及原生 OA 校验]
    X --> UI[教师核对及原文定位]
    UI --> S[教师保存原有 OA 草稿]
    S --> D[现有设计器、名单、预览、审核与发布]
```

上传、解析、OCR、原始文件授权和文件生命周期继续由 Moyin 宿主负责。CoreAgent 运行于宿主启动的 Node.js 子进程，使用已选择的教师模型卡。CoreAgent 只处理本次有界作业和临时消息，不建立持久聊天 Session。

### 生成阶段

1. **解析** 使用当前 Moyin 上传、类型校验、SHA-256 校验、DOCX/PDF 解析、扫描页 OCR 及 `EvidenceBlock` 生成逻辑。
2. **证据定向读取** CoreAgent 先检查被授权的文档目录及覆盖范围，再按页、正文块或表格行列读取证据。Agent 不把全部 100000 字符直接塞入单次提示。
3. **要求提取** Agent 将业务语言拆为具有稳定 ID 的原子要求。不同执行人、提交机会、交付物、截止时间或明确先后关系分别记录。
4. **计划检查** Agent 使用 `validate_requirement_plan` 检查 Schema、证据引用、依赖及合并建议。宿主根据回执中的已读取索引复核计划，再将 `requirementPlanHash` 签入同一工作区。超过步数或最终 JSON 不符合契约时进入可重试失败状态。
5. **确定性编译** Moyin 复核签名工作区及方案，再生成表单、文件、通知、手动选择和依赖边。人工审核使用文件节点的原生配置。编译同时产出证据标注、节点映射、待核对项和发布阻断。
6. **业务校验及教师检查** Moyin 执行候选 Schema、表单配置、文件类型、字段必填、DAG、依赖、首通知附件和来源完整性检查。教师在暂存前查看实际学生操作和相关依据。
7. **继续原发布链路** 点击「保存草稿并进入设计器」才创建 OA 草稿、原文公告附件及元数据。后续名单、预览、文档审核和发布保持现有入口及审核哈希行为。

## 6. CoreAgent 工具契约

每次作业创建新的 `ToolRegistry`。注册范围固定为文档读取和结构化方案检查。

### 复用 `inspect_document`

输入为本次作业的 `evidenceRef` 和可选游标。输出文档格式、可读块、页范围、覆盖状态和继续读取游标。Gateway 只通过本次工作区的文档 ID 和已验证解析块响应。

### 复用 `read_evidence`

输入为已发放的 `evidenceRef`、格式化 locator 和可选游标。输出有界的解析块，附原始 `blockId`、页码或正文定位、提取方式、SHA-256 及 parser version。引用 OCR 时携带 OCR 置信度，图片或缺失页报告为不完整覆盖。

这两个 Core 工具的既有通用参数校验和调用预算保留。Workflow adapter 根据签名工作区把 UUID `documentId` 转为本次只读证据引用，locator 仅能选择原解析器已产生的块，不允许填写文件路径、存储键或任意网址。解析已在 Python 宿主完成，Core gateway 使用经过签名的内存证据块索引，不重复下载和重新 OCR。

### 新增 `validate_requirement_plan`

此工具在 Core 侧执行纯校验，返回结构化状态及问题，不保存流程。

| 校验项 | 规则 |
| --- | --- |
| 结构 | schemaVersion 正确；字段只包含批准的枚举、长度和数组范围；业务要求 ID 唯一。 |
| 引用 | 每个业务要求、表单字段、上传材料和分支选项都要引用当前作业中 `read_evidence` 返回过的原文块。 |
| 关系 | `dependsOn` 引用现有要求且无环。`targetRequirementIds` 和分支选项的目标符合对应动作类型。 |
| 执行单位 | 每条必执行要求是单个动作，不能把“填写、上传、审核”塞进一个操作要求。操作语义可分别映射到受支持的节点能力。 |
| 合并建议 | `submissionGroupId` 表示同一提交机会。工具检查截止要求、明确先后关系、同名表单字段和材料格式。 |
| 覆盖信息 | 原文要求的动态审批、会签或自动条件路由以 `unsupported` 保留，并附出处及问题说明。 |

Tool 输出示意：

```json
{
  "status": "invalid",
  "issues": [
    {
      "code": "operation_group_deadline_conflict",
      "path": "/requirements",
      "requirementIds": ["req-a", "req-b"],
      "message": "同一提交分组中的截止时间不同，请拆分提交或标为待确认。"
    }
  ]
}
```

确定性 OA 编译作为 Moyin 内部领域函数执行，不暴露 `create_node`、`connect_nodes`、`save_draft`、`approve_review` 或 `publish` 工具。教师审批的权限始终来自当前已登录教师与原有发布代码。

## 7. RequirementPlan JSON

CoreAgent 最终返回 `schemaVersion = "2.0"` 的 RequirementPlan。Python 宿主再次完整校验，不信任工具回执代替最终校验。

```json
{
  "schemaVersion": "2.0",
  "title": "实习信息收集",
  "summary": "填写实习信息并提交登记表，由发布教师核对。",
  "requirements": [
    {
      "id": "req-form",
      "actor": "student",
      "action": "submit_form",
      "title": "填写实习基本信息",
      "deliverable": "实习基本信息",
      "submissionGroupId": "submission-a",
      "fields": [
        {
          "id": "company-name",
          "label": "实习单位",
          "type": "text",
          "required": true,
          "options": [],
          "evidenceRefs": ["doc-a-b3"]
        },
        {
          "id": "remark",
          "label": "备注",
          "type": "textarea",
          "required": false,
          "options": [],
          "evidenceRefs": ["doc-a-b4"]
        }
      ],
      "materials": [],
      "deadlineText": null,
      "dependsOn": [],
      "targetRequirementIds": [],
      "branchOptions": [],
      "evidenceRefs": ["doc-a-b3", "doc-a-b4"],
      "confidence": 0.96,
      "question": null
    },
    {
      "id": "req-file",
      "actor": "student",
      "action": "upload_file",
      "title": "上传实习登记表",
      "deliverable": "实习登记表",
      "submissionGroupId": "submission-a",
      "fields": [],
      "materials": [{"label": "实习登记表", "formats": ["xlsx"], "evidenceRefs": ["doc-a-b5", "doc-b-b2"]}],
      "deadlineText": null,
      "dependsOn": [],
      "targetRequirementIds": [],
      "branchOptions": [],
      "evidenceRefs": ["doc-a-b5", "doc-b-b2"],
      "confidence": 0.91,
      "question": null
    },
    {
      "id": "req-review",
      "actor": "teacher",
      "action": "teacher_review",
      "title": "审核实习登记表",
      "deliverable": "发布教师核对学生提交的登记表",
      "submissionGroupId": null,
      "fields": [],
      "materials": [],
      "deadlineText": null,
      "dependsOn": [],
      "targetRequirementIds": ["req-file"],
      "branchOptions": [],
      "evidenceRefs": ["doc-b-b2"],
      "confidence": 0.91,
      "question": null
    }
  ],
  "questions": []
}
```

The example is only a structural illustration. In the implementation, reviewer identity uses existing flow teacher review semantics and never an invented account ID. Review requirements target student upload requirements through `targetRequirementIds` and compile to that file node's existing teacher review setting.

The top-level object contains exactly `schemaVersion`, `title`, `summary`, `requirements` and `questions`. Each requirement contains exactly `id`, `actor`, `action`, `title`, `deliverable`, `submissionGroupId`, `fields`, `materials`, `deadlineText`, `dependsOn`, `targetRequirementIds`, `branchOptions`, `evidenceRefs`, `confidence` and `question`. `action` is one of `instruction`, `submit_form`, `upload_file`, `teacher_review`, `manual_choice` or `unsupported`. `actor` is `student` or `teacher`. A submission group is required for forms, uploads and student choices. Other actions use `null`. The compiler normalizes explicit ISO 8601 deadlines with an offset. Relative or incomplete deadline text is shown alongside the teacher's configured time. `required` is a boolean. `teacher_review` uses `targetRequirementIds` and `manual_choice` uses `branchOptions`.

Each atomic requirement has a source mapping. Repeated statements can reference the same `submissionGroupId` only when the submission itself is the same occasion. The host retains every source reference through compilation. If deadline, actor, delivery, required order, or review configuration differs, the compiler splits or reports a blocking issue. Similar wording alone is insufficient for merging.

The host stores the RequirementPlan, compiled candidate, source-to-node map and validation summary in the existing workspace JSON and authoring metadata JSON. It adds no SQL table and no permanent CoreAgent session.

## 8. Deterministic compiler and coverage invariants

The compiler is versioned independently from the LLM prompt. It maps only approved requirement actions.

| Requirement action | OA compilation |
| --- | --- |
| `instruction` | Merge process instructions into the entry announcement. Saving attaches the original documents there. |
| `submit_form` | Group by submission opportunity and deliverable. Compatible repeated fields with the same normalized label retain all source references. Preserve required and optional settings. |
| `upload_file` | Group by submission opportunity, deliverable and material. Use explicit formats from the source. Conflicting formats require correction, and unspecified formats prompt the teacher to check the default. |
| `teacher_review` | Bind existing manual review step to its target file node. A standalone student action is never invented for a reviewer action. |
| `manual_choice` | Use native option ports for explicit student choices. An action required after every option is connected to each port. Review checks that exclusive option targets remain unreachable via other links when that option is skipped. |
| `unsupported` or unclear critical behavior | Preserve a visible, evidence-linked blocking item for the teacher. Do not compile it as a supported node. |

Explicit `dependsOn` requirements compile to edges. Independent submissions open in parallel after the entry announcement. Moyin validates connectedness, acyclicity and legal branch ports. Native branch controls and teacher review steps have no independent deadline setting. A source deadline for either action becomes a release blocker.

Coverage invariants:

1. Every non-informational actionable requirement resolves to a compiled node, an explicit node parameter, or a blocking teacher item.
2. Every compiled student-submit node references at least one requirement ID.
3. A teacher review requirement resolves to a file node and actual manual review configuration.
4. Every form field and file constraint maps to its originating evidence or a blocking teacher question.
5. A single operation group cannot combine conflicting deadline, actor, output, explicit ordering or review constraints.
6. The `announcement` root and source attachment linkage remain a save-time host transformation and are included in final compiled graph validation.

The teacher may save a syntactically valid draft to inspect and resolve generation blockers in the existing designer. The document approval endpoint checks the saved native graph against the stored RequirementPlan and refuses approval while a blocking requirement is unmapped or unsupported. The approval hash remains bound to the final native config, name, description and answer keys.

## 9. Runtime, state and deployment

- `agent-harness-core` contains a dedicated `workflow-authoring` plugin with `runWorkflowAuthoringJob`, the RequirementPlan contract and the per-job tool registry.
- The runner reuses the existing DeepSeek-compatible provider, `Agent`, fresh `ToolRegistry`, cancellation signal and ephemeral `SessionStore`. It creates no saved conversation history.
- Moyin supplies the authenticated owner, selected model-card credentials, signed document IDs, parser output, source hashes and job deadline through the existing trusted host boundary. The API secret stays in a process environment variable or existing credential bridge. It is excluded from job JSON, tool outputs, workspace metadata and logs.
- The Python gateway serves only evidence in the current signed workspace. It validates ownership, lease, workspace version, document hash and extraction hash before invoking Core and before accepting its result.
- The Core bundle is built and packaged at a fixed backend runtime entry, matching the existing TypeScript MemoryAgent deployment pattern. Python invokes a fixed Node executable and job-runner path with bounded JSON stdin/stdout and a strict time limit.
- The runner returns read and complete-read evidence indexes with the plan. The host validates each index against the signed workspace block list and turns unread image or budget-limited blocks into teacher questions. Tool budgets are enforced at both the Core tool boundary and the workspace gateway.
- Temporary output uses the existing signed browser workspace and IndexedDB restoration behavior. Saving uses `save_workspace` and existing `flows`, `flow_assets`, `authoring_meta_json` and `authoring_status` fields. No new database table is introduced.
- Existing published versions and their student progress remain untouched. Existing saved authoring jobs retain their stored native candidate. New workspaces carry an authoring version so they can use the CoreAgent pipeline.

Initial budgets follow existing contracts. The tool loop uses at most 8 model steps. Document tools use the existing maximum 20 calls per job, up to 5 references, 32 KiB per result and 96 KiB total. The whole authoring job has a host timeout compatible with the configured import proxy. Parser limits stay at 50 MiB, 100000 extracted characters, current page limits and existing OCR page/time budgets.

## 10. Failure handling and trust boundary

- Parser and OCR errors return the existing stage-specific retry state. The original uploaded files remain available until workspace expiry.
- Tools report their status to the current job. Incomplete reading or image coverage becomes a teacher question. Timeouts and invalid final results surface as analysis failures that can be retried.
- `finishReason = max_steps`, malformed RequirementPlan, incomplete source mapping or interrupted tool outcome fails the authoring stage. A natural-language response cannot be treated as a valid plan.
- The host rechecks the signed plan before compilation, candidate validation and initial saving. An older CoreAgent workspace with no plan signature can reanalyze the same signed evidence while its upload lease is active. The candidate remains editable.
- Prompt injection inside source text, OCR, filenames or previous model output remains untrusted content. No tool performs arbitrary network, filesystem, SQL, shell or publication side effects.
- Cancellation from the browser aborts the model process and current read. A cancelled or timed-out job does not change the saved OA flow.
- Analysis can be rerun and produce a new signed plan. A save retry with the same workspace, sources, plan and candidate returns the already saved draft. Derived analysis and coverage are recomputed by the server.

## 11. Teacher experience

Generation progress follows the backend stages for parsing, analysis, compilation and validation.

The result view shows student actions, fields, material settings, deadlines, dependencies and branch destinations. Source buttons open the linked extraction blocks. The result view and review dialog distinguish release blockers from items that call for manual checking. The review dialog shows the saved draft's current deadlines alongside the original requirements.

The saved OA draft enters the existing designer. The existing source notice, student roster, preview, authoring review and explicit publish requirements remain.

## 12. Implementation sequence

1. Define versioned TypeScript RequirementPlan contract, runtime prompt, job runner and reuse `inspect_document`/`read_evidence` through an in-memory gateway backed by verified extraction blocks.
2. Add per-job `validate_requirement_plan` and enforce evidence references, operation grouping, field optionality, dependencies, cancellation and step limits in the runner.
3. Add Moyin host adapter, repeat RequirementPlan validation, deterministic compilation, requirement-to-node mappings and coverage invariants.
4. Run the same compiled result through existing candidate validation, source announcement attachment logic, draft persistence and review-hash requirements.
5. Switch new workspace generations to the versioned CoreAgent runner. Keep already-saved and published native configurations readable and unchanged.
6. Present compiled operations and blocking coverage issues in the teacher result surface.
7. Verify synthetic duplicate, conflicting-date, optional-field, parallel-submit, explicit-dependency, scanned-PDF, unsupported-action, save-retry and unapproved-publish scenarios.

## 13. Acceptance examples

| Original requirement | Expected compiled route |
| --- | --- |
| Two documents repeat “submit the same internship registration form”; deadline and reviewer are identical. | One file-upload node with manual review. Both evidence references stay attached. |
| A student enters details online and uploads a signed PDF at the same deadline. | Form and file nodes are parallel after the source notice, each linked to its evidence. |
| The form must pass review before a different final file can be submitted. | Two submit nodes and an edge supported by explicit dependency evidence. |
| The same form appears once for the first review and once again for final confirmation at another deadline. | Two form operations with distinct time constraints and source links. |
| “Add a note if needed.” | Optional form field. The generated JSON Schema does not mark it required. |
| “The AI decides the applicant's department and routes it for a departmental joint approval.” | A visible blocking issue describing unsupported automatic routing and approval. No fake manual-choice branch is created. |

Approval is ready when the design covers the integration, trust boundaries, operation compilation rules, existing draft/publish compatibility and the acceptance cases. The user subsequently requested implementation of the tools from this design. The local implementation status is tracked below.

## 14. Local implementation record

The current local branch contains the TypeScript CoreAgent workflow-authoring runner, `inspect_document` and `read_evidence` registration, `validate_requirement_plan`, and a JSON-line Node entry point. The TypeScript job requires that cited blocks were actually returned by a successful bounded read. It reports blocks read completely so the host can expose unread-image or budget-limited evidence as a teacher question.

Moyin contains the signed workspace pipeline selector, Python process adapter with cancellation, independent RequirementPlan validation, deterministic native OA compiler, existing JSON metadata persistence, and saved-draft coverage checks before approval and publication. Review checks cover required and optional fields, explicit file formats and deadlines, required dependency edges, branch targets, teacher review configuration, unsupported requirements, and unmapped student actions. No SQL table or automatic publication was added.

This delivery includes the code, the bundled Node runtime and the documented teacher workflow. This round used source review. The teacher upload, real model, OSS, draft recovery, review and publication are part of the user's end-to-end acceptance.
