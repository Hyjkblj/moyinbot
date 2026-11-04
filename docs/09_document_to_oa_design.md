# 文档转 OA 流程设计方案

版本：v1.0  
日期：2026-11-03  
适用系统：Moyin（墨印）

> 2026-11-04 实施说明：本文是完整架构设计，含尚未实现的扩展项。当前代码已完成 FastAPI 文档导入、LLM 分析/组装、Schema 与原生流程校验、现有设计器微调、单人审核及发布事务约束。实际操作、API 和合同以[实现与使用说明](./document-flow-import-usage.md)为准。当前先保存草稿供微调，再审核并发布；持久化使用 `flow_imports` / `flow_import_events` 两张表。现有 `confirmation` 是视觉/扫描材料节点，`branch` 是学生手动选择，人工审核仅面向流程所属教师；自动条件路由、动态审批人、OCR、三栏原始版式预览、逐项/批量审核等扩展未实现。Word 使用正文块定位，实际候选 Schema 为 `flow-import-candidate.schema.json`，并非文末完整方案的参考 Schema。

## 1. 方案结论

新增“文档转 OA”能力：教师上传一份或多份 DOCX/PDF，系统解析文档结构和业务语义，生成带证据链、置信度和校验结果的流程候选；教师在审核工作台逐项确认、修改或退回；审核通过后，候选结果写入现有流程草稿，继续使用 Moyin 已有的 DAG 校验、真实预览和发布事务，生成不可变 `flow_versions` 快照。

这项能力只负责“文档 → 可审核的流程草稿”。模型输出永远不能直接成为线上流程，也不能直接执行模型生成的代码、SQL、URL 或脚本。现有学生运行时、名单授权、节点状态、提交、审核和通知机制继续作为唯一运行时。

推荐的 v1 范围是：中文 DOCX/PDF、文本和表格解析、可选 OCR、表单/文件/人工审核/通知/条件分支的候选生成、证据定位、人工审核、保存草稿和审核后发布。复杂版式、跨文档推理、自动连接外部系统、任意脚本生成和自动无人工发布放到后续版本。

## 2. 对当前 Moyin 的分析

仓库已经具备承接该功能的基础：

| 现有能力 | 位置 | 设计中的复用方式 |
|---|---|---|
| FastAPI API、React/Vite 前端 | `backend/app`、`frontend/src` | 增加导入域 API 和审核工作台，沿用现有会话与错误处理 |
| 流程草稿与发布 | `backend/app/api/routes/workflows.py`、`backend/app/repositories/workflows.py` | 导入结果写入 `flows.draft_config`，继续调用 `validate`、`preview`、`publish` |
| DAG、节点稳定 ID、时间窗和发布校验 | `backend/app/domain/workflow.py` | 导入后执行同一套领域校验；补充导入专用错误码 |
| 不可变发布快照和哈希 | `flow_versions.config_snapshot/config_hash` | 保存候选快照、输入哈希、输出哈希和最终发布快照 |
| 节点类型和表单 | `frontend/src/types.ts`、`AcademicFlowDesigner.tsx` | 导入器输出现有 `AcademicFlowConfig` 兼容配置 |
| OSS 私有存储、短期签名下载 | `backend/app/services/object_storage.py`、`flow_assets` | 保存原文、解析产物和证据预览，下载前再次做权限检查 |
| 异步审核 worker、LLM 客户端和隔离执行器 | `backend/app/services/audit_job_worker.py`、`audit_llm_client.py`、`audit_script_executor.py` | 复用任务、重试、取消、模型配置加密和 JSON 输出校验 |
| 人工审核、审核历史和审计 | `manual_reviews`、`audit_logs` 相关模块 | 增加候选流程审核记录，保留 before/after/reason/evidence |

当前流程节点 `kind` 为 `branch`、`or_gate`、`announcement`、`answer_sheet`、`confirmation`、`file`、`form`。因此通用 OA 的人工审批在 v1 映射为 `confirmation` 或 `file + fileReviewSteps(kind=manual)`；如果产品必须展示独立的“审批节点”，再新增 `approval` kind，并同步升级后端校验、前端类型、运行时和迁移。v1 不建议先引入第二套流程 DSL。

## 3. 产品结构：四个核心模块

教师端入口为“从文档创建流程”。产品只呈现四个核心模块；扫描、OCR、队列、权限、审计和对象存储属于底层支撑能力，不单独作为业务模块。

### 模块一：文档解析

接收 DOCX/PDF，完成安全检查、真实类型识别、文本/表格/版面解析和可选 OCR，产出统一的文档中间结构。每个段落、表格、标题和图片保留页码、坐标、字符范围和文本哈希，作为后续 AI 分析的证据。

### 模块二：AI 业务分析

基于解析结果识别流程名称、参与角色、表单字段、材料要求、审批动作、时间限制、条件分支、通知内容和风险提示。AI 只输出带证据、置信度、假设和缺失项的结构化候选，不直接创建线上流程。

### 模块三：流程组装与标注 JSON Schema 校验

将 AI 分析结果组装成 Moyin 流程候选：生成节点、连线、表单 JSON Schema、审核步骤、条件表达式和节点参数；为每个字段、节点、连线附加 `confidence` 与 `evidenceRefs`；执行 JSON Schema、业务规则、DAG、权限和表达式安全校验。校验不通过时进入对应失败状态，不能跳到人工审核或发布。

### 模块四：人工微调与发布

审核员在原文证据、流程画布和属性面板之间微调字段、节点、审批角色、时间、条件和通知内容。审核通过后先保存为现有 Moyin 流程草稿，再经过真实预览和发布确认，生成不可变 `flow_versions` 快照。

四个模块之间的完整链路如下：

```text
上传 DOCX/PDF
    ↓
安全扫描、真实类型识别、SHA-256 去重
    ↓
解析文本/表格/版面，保留页码、坐标、字符范围和文本哈希
    ↓
规则抽取标题、角色、字段、时间、条件、材料和动作
    ↓
LLM 以 JSON Schema 结构化输出候选流程
    ↓
Schema 校验 + 业务校验 + DAG 校验 + 权限/表达式校验
    ↓
生成候选草稿，低置信度项和缺失信息进入待确认清单
    ↓
人工审核：原文证据 ↔ 字段/节点/连线 ↔ 流程画布
    ↓
保存为 Moyin 流程草稿
    ↓
真实学生预览、再次校验
    ↓
人工确认发布，生成不可变 flow_versions 快照
```

审核工作台采用三栏布局：左侧显示 PDF 页码或 DOCX 页面预览，中间显示候选流程 DAG，右侧显示节点/字段属性和校验问题。点击任一字段、节点或边时，左侧跳转到 `evidenceRefs` 指向的页码和文本范围。关键字段必须人工确认，包括审批角色、截止时间、条件表达式、金额/数量、敏感字段和对外通知内容。v1 采用单人审核并发布：同一个有权限的流程 owner 或受委派审核员完成审核、微调和发布确认，不要求第二人复核。

审核员可以：

1. 接受、修改或拒绝单个字段、节点、连线和审核步骤。
2. 直接从证据创建缺失字段或节点。
3. 批量接受置信度达到阈值的普通描述字段；关键字段不能批量跳过。
4. 退回生成任务并填写原因；重新生成必须产生新候选版本，不覆盖原候选。
5. 只保存草稿，或在审核通过后进入现有发布确认流程。

## 4. 状态机和不变量

### 4.1 Workflow Generation 主状态

对产品和 API 暴露以下主状态，状态名保持稳定，不使用多个 Boolean 字段拼接进度：

```text
UPLOADED
   ↓
PARSING
   ↓
ANALYZING
   ↓
GENERATING
   ↓
VALIDATING
   ↓
PENDING_REVIEW
   ├──────────────→ REJECTED
   ↓
APPROVED
   ↓
PUBLISHING
   ↓
PUBLISHED
```

失败状态按阶段分别保存，并支持从原失败阶段重试：

```text
PARSING       → PARSING_FAILED       → retry → PARSING
ANALYZING     → ANALYZING_FAILED     → retry → ANALYZING
GENERATING    → GENERATING_FAILED    → retry → GENERATING
VALIDATING    → VALIDATING_FAILED    → retry → VALIDATING
PUBLISHING    → PUBLISHING_FAILED    → retry → PUBLISHING
```

`REJECTED` 表示人工明确驳回，必须记录原因；如果审核员要求修改，使用 `PENDING_REVIEW → GENERATING` 生成新的候选版本，旧版本保留。所有失败状态都保留 `error_code`、`error_message`、`failed_stage`、`attempts`、`last_failed_at` 和可重试信息；失败任务不能直接跳到 `PENDING_REVIEW`、`APPROVED` 或 `PUBLISHED`。`PUBLISHED` 不可回退修改，后续变更创建新的导入任务或流程版本。

系统内部可以继续记录 `SCANNING`、`OCR_RUNNING`、`EXTRACTING`、`LLM_CALLING` 等 worker 子状态，但这些是实现细节，必须映射到上述主状态：扫描、OCR 和结构提取映射到 `PARSING`，规则/模型业务理解映射到 `ANALYZING`，JSON 流程组装映射到 `GENERATING`。

### 4.2 候选版本和审核记录

候选流程的 `status` 直接使用 4.1 的主状态；审核记录单独保存审核员决定、意见和证据，不再用 `draft/needs_review/changes_requested` 等第二套进度状态。审核退回修改时，候选状态回到 `GENERATING` 并生成新的候选版本，原候选和审核记录均保留。

不变量：

- 原始文件、解析结果、LLM 输入输出、候选 JSON、审核记录和发布包均不可变；编辑通过新版本或 JSON Patch 生成新快照。
- 只有 `schemaValid=true`、`domainValid=true`、所有阻断错误为零且必审角色全部通过，候选才可变为 `approved`。
- 只有 `approved` 候选可发布；发布操作只能调用现有流程发布事务。
- 每个导入请求以 `requestId + sourceSha256s + profileHash` 幂等；同一文档哈希可复用解析缓存，但不能绕过权限和人工审核。
- 发布使用 `If-Match` 或 `expectedDraftConfigHash` 乐观锁，冲突返回 `409`，不能覆盖教师在设计器中的新修改。

### 4.3 现有运行时状态

导入功能不改变现有流程实例状态机。发布后仍由 `flow_versions`、`flow_instances`、`node_instances`、`submissions` 管理学生运行；名单持续授权、截止时间和审核规则沿用现有实现。

## 5. 领域模型

| 实体 | 关键字段 | 说明 |
|---|---|---|
| `DocumentAsset` | `id`, `owner_id`, `storage_key`, `mime`, `size_bytes`, `sha256`, `scan_status` | 原始 DOCX/PDF；对象存储私有 |
| `DocumentParseRun` | `id`, `asset_ids`, `parser_version`, `ocr_version`, `status`, `blocks_json`, `issues_json` | 解析结果和证据块 |
| `WorkflowGenerationRun` | `id`, `request_id`, `extraction_id`, `model_card_id`, `prompt_version`, `input_hash`, `output_hash`, `status`, `usage_json` | LLM 调用和成本审计 |
| `WorkflowCandidate` | `id`, `flow_id?`, `version`, `status`, `definition_json`, `runtime_config_json`, `validation_json`, `provenance_json` | 候选流程版本；未审核前不对学生可见 |
| `CandidateReview` | `id`, `candidate_id`, `reviewer_id`, `decision`, `comment`, `evidence_json`, `before_hash`, `after_hash` | 单人审核和字段级修改记录 |
| `ReleasePackage` | `id`, `candidate_id`, `snapshot_hash`, `manifest_json`, `status`, `published_version_id` | 发布前不可变包 |
| `ImportJob` | `id`, `candidate_id`, `state`, `attempts`, `next_attempt_at`, `error_code` | 异步任务、重试和取消 |

建议首期在 SQLite 新增独立表，不把解析块、模型输出和审核内容塞入 `flows` 单个字段。大文本可以 JSON 存储，列表、状态、哈希、所有者、候选版本和任务状态使用独立列并建立索引。原始文档和页面预览只存 OSS 引用。

建议索引：`document_assets(owner_id, sha256)`、`import_jobs(state, next_attempt_at)`、`workflow_candidates(flow_id, version)`、`candidate_reviews(candidate_id, created_at)`、`audit_logs(entity_type, entity_id, created_at)`。

## 6. JSON Schema 契约

使用 JSON Schema Draft 2020-12。完整可校验文件见 [`docs/schemas/document-to-oa-v1.schema.json`](./schemas/document-to-oa-v1.schema.json)。顶层统一包装：

```json
{
  "schemaVersion": "1.0",
  "artifactType": "workflowCandidate",
  "artifactId": "uuid",
  "payload": {}
}
```

支持五类 artifact：`generationRequest`、`extractionResult`、`workflowCandidate`、`reviewRecord`、`releasePackage`。

### 6.1 输入文档和解析证据

`SourceDocument` 至少包含：`documentId`、`fileName`、`mediaType`、`sizeBytes`、`sha256`、`storageRef`、`uploadedBy`、`uploadedAt`。系统根据文件内容识别类型，不能只信任扩展名或客户端 MIME。

解析块保存 `blockId`、`type`、`text`、`page`、`order`、`bbox`、`textHash`。事实、字段、节点和连线都使用：

```json
{
  "confidence": 0.91,
  "evidenceRefs": [
    {"documentId": "...", "page": 2, "blockId": "p2-b7", "charStart": 14, "charEnd": 58}
  ]
}
```

`confidence < 0.75` 默认进入人工确认；审批人、时间、条件、金额、敏感信息即使置信度较高也必须人工确认。

### 6.2 流程候选

候选包括：

- `formSchema`：标准 JSON Schema object，字段可递归，支持 `x-field-id`、`x-sensitive`、`x-confidence`、`x-evidenceRefs`。
- `runtimeConfig`：兼容 Moyin `AcademicFlowConfig` 的 `nodes` 和 `edges`，私有答案使用 `answerSheetKeys` 分离保存。
- `provenance`：生成时间、模型卡、提示词版本、输入 SHA-256 列表和输出哈希。
- `validation`：Schema 校验、领域校验、错误和警告。

JSON Schema 只负责类型、必填、枚举、格式和局部约束；以下规则必须由 `domain_validator` 代码实现：

1. 节点 ID、边引用、分支端口和合流规则。
2. DAG 无环、至少一个入口和可达出口、无孤立节点。
3. 表单 `required` 必须引用已定义字段。
4. 角色、部门、名单策略必须存在且在当前租户可用。
5. 条件表达式只能使用白名单字段、运算符和函数，禁止 Python、JavaScript、SQL、模板执行。
6. 敏感字段必须有数据范围、保留期限和导出策略。
7. 审核步骤的模型卡、人工角色、阈值和脚本版本必须存在。
8. 时间必须带时区，节点截止时间不能早于上游截止时间。

### 6.3 现有节点适配

| 文档语义 | Moyin 节点 | 适配规则 |
|---|---|---|
| 填写申请信息、提交基础资料 | `form` | JSON Schema 字段转换为现有 `infoFields`，保留原 Schema 和证据 |
| 上传证明、附件、模板文件 | `file` | 生成扩展名、大小、模板和审核步骤 |
| 部门负责人审批、确认承诺 | `confirmation` 或 `file + fileReviewSteps` | `manual` 审核步骤绑定角色；需扫描时沿用现有扫描审核配置 |
| 自动校验、评分、AI 审核 | `fileReviewSteps` 的 `ai/score` 或现有审核脚本 | 固定 model/script ID、版本和配置哈希 |
| 通知、告知、提醒 | `announcement` | 正文和附件作为内容资产，发布前检查外链和敏感信息 |
| 满足条件后、按选项进入 | `branch` | `branches` 与 `sourcePort=branch:<id>`，条件只使用白名单表达式 |
| 任一路径汇合 | `or_gate` | 至少两个上游和一个下游，复用现有 DAG 规则 |
| 标准答案或选择题 | `answer_sheet` | 私有答案写入 `answerSheetKeys`，不能送入前端候选展示 |

适配时 `node.id` 必须是稳定的业务 ID，不能使用标题、页码或画布坐标。原文变化后重新生成，应通过 diff 显示节点匹配结果，不能静默重写已发布节点。

## 7. 文档解析和生成实现

### 7.1 解析器

DOCX：使用 `python-docx` 读取段落、样式、表格、页眉页脚；必要时使用 LibreOffice 生成 PDF 页面预览。PDF：优先使用 PyMuPDF/pdfplumber 提取文本和坐标；无文本层时按页进入 OCR。解析器输出统一的 `ExtractionResult`，不直接输出流程配置。

解析限制建议：单文件 50 MB、PDF 500 页、DOCX 解压后 500 MB、单任务 10 分钟；超限进入可解释的 `rejected` 或 `partial`。密码 PDF、损坏文档、扫描质量不足和 Zip bomb 都要返回可操作错误。

### 7.2 生成策略

采用“规则优先、LLM 补全”的混合策略：

1. 规则提取标题层级、编号、表格列、时间表达式、角色关键词（负责人/审批人/部门）、材料关键词（附件/证明/模板）和条件关键词（若/当/满足）。
2. 将规范化证据块和规则事实送入 OpenAI-compatible JSON 模式模型；模型只能生成 Schema 允许的 JSON。
3. 服务端校验后最多自动修复两次。修复只针对 Schema 错误和缺失字段，不允许模型覆盖原文证据。
4. 仍有错误时进入人工 JSON 修复或“仅保存解析结果”，不能进入发布。
5. 模型请求前对身份证号、手机号、银行卡号等敏感信息做可逆脱敏映射；模型返回后恢复映射并记录脱敏规则版本。

模型参数使用低温度、固定模型卡和提示词版本。保存 `model_card_id`、`prompt_version`、输入/输出哈希、token 用量、耗时和供应商响应 ID，方便重放和成本核算。

## 8. API 设计

所有接口使用现有会话认证、教师权限和统一错误格式；所有写接口支持 `Idempotency-Key`，候选修改支持 `If-Match`。

| 方法 | 路径 | 作用 |
|---|---|---|
| `POST` | `/api/flow-imports` | 上传 multipart DOCX/PDF，创建导入任务，返回 `importId` 和 `assetIds` |
| `GET` | `/api/flow-imports/{id}` | 查询任务状态、进度、问题、重试次数和候选版本 |
| `POST` | `/api/flow-imports/{id}/analyze` | 触发或重试解析/生成；幂等 |
| `GET` | `/api/flow-imports/{id}/extraction` | 查询解析块、事实和证据；按权限分页 |
| `GET` | `/api/flow-imports/{id}/draft` | 获取当前候选流程、Schema、校验结果和证据 |
| `PATCH` | `/api/flow-imports/{id}/draft` | 以 JSON Patch 修改候选，生成新候选版本 |
| `POST` | `/api/flow-imports/{id}/validate` | 执行 Schema、领域和发布前校验 |
| `POST` | `/api/flow-imports/{id}/review/submit` | 提交人工审核，创建审核任务 |
| `POST` | `/api/review-tasks/{id}/decision` | 审核员通过、退回或驳回，写入证据和意见 |
| `POST` | `/api/flow-imports/{id}/save-draft` | 将已确认候选映射到 `flows.draft_config` |
| `POST` | `/api/flow-imports/{id}/publish` | 再次校验并内部复用现有 `/api/workflows/{flowId}/publish` 事务 |
| `GET` | `/api/jobs/{id}` | 查询解析、OCR、LLM 和发布任务通用状态 |

发布请求至少携带 `candidateVersion`、`expectedDraftConfigHash`、`reviewId` 和 `Idempotency-Key`。后端必须在同一事务内检查审核完成、候选哈希、流程所有者和现有草稿版本；成功后写 `flow_versions`、`audit_logs` 和发布关联，失败整体回滚。

## 9. 权限、隐私和安全

权限按“原文资产、候选流程、审核任务、已发布流程”分别检查：

- 上传者和流程 owner 可查看原文和候选；被指派审核员只读其任务范围。
- 学生不可见草稿、解析证据、模型提示词、私有答案和审核内部备注。
- 发布需要一名有权限的流程 owner 或受委派审核员完成审核并发布；v1 不强制第二人复核。管理员代办或兜底时必须留下原因和审计记录。
- OSS 使用私有前缀和短期签名 URL，签名生成前再次检查实体权限。
- 上传先流式写临时对象，再做魔数识别、大小/页数、杀毒、Zip bomb、宏和路径穿越检查；失败对象进入补偿删除队列。
- 用户已允许将含敏感信息的 DOCX/PDF 发送给模型供应商处理。实际调用仍只允许使用已批准的供应商和模型卡，并记录供应商、区域、留存策略、输入哈希和调用 ID；脱敏仍作为降低暴露面的可选策略，脱敏失败不再自动阻断，但必须产生告警和审计记录。
- 所有模型输出视为不可信数据；禁止执行其中的脚本、SQL、命令、网络请求和任意表达式。
- 审核日志采用追加写入，包含 actor、时间、实体、before/after hash、reason、evidenceRefs 和 request correlation ID。

敏感字段策略至少包括：字段级脱敏、角色/部门数据范围、导出是否允许、保留天数和删除策略。删除原文前必须检查是否仍被候选、发布包、审核记录或学生提交引用。

## 10. 失败恢复和一致性

底层 worker 任务可以使用 `queued/running/succeeded/partial/failed/cancelled` 子状态，但必须映射回 4.1 的主状态；主状态中的阶段失败使用 `PARSING_FAILED`、`ANALYZING_FAILED`、`GENERATING_FAILED`、`VALIDATING_FAILED`、`PUBLISHING_FAILED`。所有任务带指数退避、最大尝试次数和死信记录。解析失败可以切换解析器或 OCR；LLM 超时/限流可以切换同一供应商白名单内的模型；Schema 修复失败转人工编辑。

典型错误处理：

| 场景 | 行为 |
|---|---|
| 重复上传同一 SHA-256 | 复用资产或要求确认，不重复存储 |
| OSS 成功、数据库失败 | 记录补偿任务并删除未引用对象 |
| 解析部分成功 | 状态 `partial`，保留可用块，列出缺失页和人工补录项 |
| 模型不可用 | 保留解析结果，允许人工上传/编辑候选 JSON |
| 审核期间候选被修改 | 旧审核自动失效，要求重新提交审核 |
| 发布时草稿哈希变化 | 返回 `409 Conflict`，保留候选和当前草稿 |
| 发布中进程退出 | 以幂等键和事务状态恢复；不得产生半个 `flow_version` |
| 学生已存在旧版本 | 复用现有版本迁移/影响分析规则，不静默改写学生状态 |

## 11. 可观测性和运营指标

所有 API、worker、OSS、解析器和 LLM 日志带 `correlation_id`、`import_id`、`asset_id`、`candidate_id`、`flow_id`。建议采集：

- 上传成功率、病毒/类型拦截数、去重命中率。
- 解析成功率、`partial` 比例、OCR 页数、解析耗时 P50/P95。
- LLM 首次 Schema 通过率、修复次数、token、费用、模型错误率。
- 候选人工修改率、低置信度项数量、关键字段确认率。
- 审核等待时长、退回率、发布成功率、发布冲突数。
- 队列深度、重试次数、死信数量、补偿删除失败数。

队列堆积、解析失败率、敏感数据拦截、模型供应商不可用和发布事务失败触发告警。支持按 `import_id` 导出完整审计包，供问题复盘。

## 12. 测试和验收

### 12.1 测试集

准备固定金丝雀文档：中文多栏 PDF、带复杂表格的 DOCX、扫描件、混合中英文、密码 PDF、损坏文档、超大文件、含宏 DOCX 和恶意压缩包。所有模型测试使用固定 fixture 或模型替身，避免测试结果漂移。

### 12.2 自动化测试

- JSON Schema property/fuzz 测试：类型、边界、额外字段、递归字段和错误路径。
- 领域校验：DAG 无环、孤立节点、分支端口、截止时间、角色存在、表达式白名单和敏感策略。
- 解析器：页码、表格、坐标、文本哈希、OCR partial 和异常文档。
- 权限矩阵：上传者、owner、审核员、管理员、学生、名单外用户和撤销权限。
- 幂等并发：重复上传、重复分析、重复审核、并发 JSON Patch、并发发布和服务重启恢复。
- E2E：上传 → 解析 → 生成 → 修改 → 审核 → 保存草稿 → 预览 → 发布 → 学生实例。
- 视觉回归：证据点击后原文页码和流程字段定位准确。

### 12.3 v1 验收指标

1. 普通文本/表格 DOCX/PDF 解析成功率 ≥95%。
2. 首次 Schema 校验通过率 ≥85%；修复后可审核候选 ≥95%。
3. 审批人、截止时间、条件、金额和敏感字段人工确认率 100%。
4. 发布事务无半成品；重复发布请求最多产生一个版本。
5. 学生端只能看到已发布流程，不能通过接口读取原文证据和候选草稿。
6. 任一候选字段能在审核工作台定位到原文页码或明确标记“无证据”。

## 13. 分阶段实施计划

| 阶段 | 周期 | 交付 |
|---|---:|---|
| P0 契约和样本 | 1 周 | 本 Schema、节点映射、错误码、金丝雀文档集、API OpenAPI 草案 |
| P1 上传和解析 | 2–3 周 | `DocumentAsset`、扫描、DOCX/PDF 解析、OCR 接口、证据预览、任务重试 |
| P2 生成和校验 | 2–3 周 | 规则抽取、LLM JSON 生成、模型卡、Schema/领域校验、候选版本和 diff |
| P3 审核工作台 | 2 周 | 原文/证据/画布三栏界面、字段确认、JSON Patch、审核记录、权限 |
| P4 接入发布 | 1–2 周 | 写入 `flows.draft_config`、复用现有 validate/preview/publish、冲突处理、审计 |
| P5 稳定化 | 持续 | 压测、指标告警、模板库、领域词典、主动学习、批量导入、独立 approval kind 评估 |

建议先在一个教师租户开启灰度；单人审核并发布能力在 v1 即可使用，也可以通过租户开关暂时限制为“只保存草稿”。扫描件 OCR、跨文档合并和独立审批节点都应在普通 DOCX/PDF 链路稳定后再加入。

## 14. 已确认决策与“独立审批节点”说明

### 14.1 已确认决策

1. **单人审核并发布**：一名有权限的流程 owner 或受委派审核员完成候选审核、人工微调、保存草稿、真实预览和发布确认。审核记录中的 `reviewers` 在 v1 只允许一人；系统仍记录完整操作日志，后续可以扩展为多人会签。
2. **允许发送敏感文档给模型**：允许将含敏感信息的原文发送给已批准的模型供应商。系统记录供应商、区域、留存策略、模型卡、输入输出哈希和调用 ID；脱敏作为可选的风险降低措施。

### 14.2 “现有节点映射”与“独立 approval 节点”的区别

文档里的“审批”有两层含义：

- **业务动作**：例如“部门负责人确认申请”“老师审核材料”。这是文档解析后要落到 OA 流程里的一个步骤。
- **流程节点类型**：系统如何在运行时表示这一步，以及学生提交后由谁处理、产生什么状态。

当前 Moyin 已有 `confirmation` 和 `fileReviewSteps(kind=manual)`，已经能表达大多数人工审批：

```text
学生提交表单/文件
        ↓
confirmation 或 file 节点
        ↓
manual 审核步骤（指定教师/角色）
        ↓
通过：开放下游节点
退回：学生修改后重新提交
```

因此 v1 可以直接复用现有运行时，不需要新增数据库状态和学生端交互。文档中的“审批人”“审批意见”“通过/退回”会分别映射到现有节点的审核配置和审核记录。

**独立 `approval` 节点**则是一个新的流程节点类型，通常需要额外定义：审批人规则、多人会签/或签、审批动作、审批意见字段、超时处理、转交、抄送、撤回和审批历史页面，并同步修改后端节点校验、前端画布、学生运行页、节点状态机、数据库迁移和发布兼容逻辑。它适合需要通用行政审批能力的场景，但开发和测试范围明显更大。

本方案建议：v1 先把“审批”映射为现有 `confirmation` 或 `fileReviewSteps(kind=manual)`，保证文档导入可以尽快闭环；当实际文档样本证明需要会签、转交、抄送或复杂超时策略时，再设计独立 `approval` 节点。这个选择不影响 JSON Schema：Schema 仍可标注 `approvalRole`、`decision`、`evidenceRefs` 和 `confidence`，适配层负责转换为当前节点配置。

