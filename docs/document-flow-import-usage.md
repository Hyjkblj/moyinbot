# 文档生成流程：实现与使用说明

日期：2026-11-04。本文描述当前代码已经实现的 v1；早期架构方案中的扩展能力不代表本版已经提供。

## 1. 当前实现

教师上传 DOCX/PDF 后，FastAPI 内的持久化任务依次完成解析、LLM 业务分析、LLM 流程组装和确定性校验。校验通过的候选可以保存为现有 Moyin 草稿，在原有设计器中调整、添加名单、预览、单人审核并手动发布。

```mermaid
flowchart LR
  A[DOCX / PDF] --> B[文档解析与证据块]
  B --> C[LLM 业务分析]
  C --> D[LLM 组装候选 JSON]
  D --> E[JSON Schema 与原生 DAG 校验]
  E --> F[现有设计器微调]
  F --> G[所属教师审核当前草稿]
  G --> H[现有发布事务]
  H --> I[不可变流程版本]
```

“纯 LLM”用于业务语义理解和候选组装。文件解析、Schema 校验、节点转换、权限、状态、版本和发布均由代码执行；模型没有发布、执行脚本或访问业务接口的工具权限。没有增加独立审批引擎。

## 2. 运行准备

1. 在已有 Python 环境中安装更新后的 `backend/pyproject.toml` 依赖，新增 `jsonschema>=4.23.0,<5`。解析复用已有 `python-docx` 和 `PyMuPDF`。
2. 按 `backend/.env.example` 配置真实的 `SUPER_ADMINS`、OSS 和 `AUDIT_CONFIG_ENCRYPTION_KEY`。密钥和真实账号不要提交到 Git。
3. 以教师身份登录，通过 `/admin/models` 创建自己的模型卡，填写 API 地址、API Key 和模型名。生成任务只能使用本人拥有的模型卡。
4. 使用支持 OpenAI 兼容 Chat Completions 且能返回 JSON 对象的模型。API 地址填写现有模型卡所需的基础地址，后端会追加 `/chat/completions`。
5. 在项目根目录执行 `bash deploy/run_dev.sh`。开发地址为 `http://localhost:6173`，后端为 `127.0.0.1:9000`。

Windows 的同一入口会转到 `deploy/run_dev_windows.ps1`，使用 `deploy/run_isolated.ps1` 中的 Moyin Conda 环境；Node 使用项目 `.local/node/bin`。依赖、临时文件和缓存遵守 D 盘隔离约束。启动器遇到已占用端口会退出，不会结束其他进程。

PowerShell 中的 `bash` 可能是 WSL 入口。若 WSL 检测到本仓库的 Windows Node，将自动转交 Windows 启动器；Git Bash 也使用同一个启动器。仓库通过 `.gitattributes` 固定 Shell 脚本使用 LF 换行，避免 CRLF 引起 `set: invalid option`。WSL 提示 localhost 代理未镜像属于其网络提示；此处最终运行的是 Windows 服务。

后端启动时自动创建 `flow_imports` 和 `flow_import_events`，无需另起任务服务。当前只支持一个 FastAPI 应用进程；不要使用多个 Uvicorn worker 或多个后端实例共享该队列。单个导入 worker 顺序处理任务，解析、存储和同步模型请求通过 `asyncio.to_thread` 执行。

## 3. 教师操作

1. 在流程首页点击“从文档创建”，选择 1–3 份 DOCX/PDF 以及模型卡，点击“上传并开始分析”。文档正文会提交到所选模型服务。
2. 窗口显示四个模块的进度。可以关闭窗口，之后从相同入口的任务列表继续最近 50 条任务。
3. 查看原文、业务分析、节点与字段来源、置信度和待确认问题。点击“查看原文”定位对应证据块；也可下载原始文档核对版式。
4. 校验失败时可以重试当前阶段或编辑候选 JSON。人工编辑后仅做校验，系统不会再自动让模型覆盖人工内容。
5. 点击“进入设计器微调与审核”，将候选原子保存为一个现有流程草稿；重复点击会打开同一个草稿。同名冲突时先修改候选标题。
6. 在原有设计器检查节点、字段、连线、文件限制、时间和审核方式，补充实际学生名单，使用原有学生预览核对效果。
7. 点击“文档审核”。系统先保存最新草稿，读取其审核哈希。核对原文和当前设计器配置，完成三项确认后审核通过；驳回时填写原因。
8. 返回设计器，使用原有发布操作。审核通过不会自动发布。发布失败时修复名单或配置等问题后再发布；配置改变时必须重新审核。

审核弹窗的来源标注对应生成时的候选，人工新增或修改的内容以设计器当前草稿为准。审核绑定实际已保存草稿，而非原始候选；每次审核保存当时的配置和意见。置信度是模型自报的提示值，不是正确性保证。

## 4. 文件与运行能力边界

| 项目 | 当前限制或含义 |
|---|---|
| 上传 | 每次 1–3 份 DOCX/PDF，文件总大小不超过 50 MiB |
| 正文 | 多文档合计最多 100000 字符，超限明确失败，不截断后生成 |
| PDF | 每份最多 500 页；需要可提取文本层，低文本扫描页要求先 OCR |
| Word | 提取正文段落、标题和表格行；以正文块定位，不推测 Word 页码 |
| 图片 | 不识别图片中的文字或流程图；检测到图片时提示人工核对 |
| Word 复杂内容 | 不保证页眉页脚、脚注、文本框、嵌入对象及复杂排版的完整提取，需核对原文 |
| DOCX 安全边界 | 拒绝宏、加密条目、危险路径、DTD/实体；包内最多 10000 条目、500 MiB 声明解包大小 |
| 流程规模 | 最多 60 节点、150 连线，必须为连通 DAG；单节点流程允许 |
| 自动生成节点 | `form`、`file`、`confirmation`、`announcement`、`branch`、`or_gate` |
| 表单 | 单行、多行、单选、多选；与当前运行时一致，所有字段必填 |
| 人工材料审核 | 使用现有 `fileReviewSteps(kind=manual)`，审核人是所属流程教师 |
| confirmation | 现有视觉/扫描材料节点，不是动态负责人审批节点 |
| branch | 学生手动选择分支，不会执行金额、部门等自动条件表达式 |
| announcement | 显示流程内说明，不代表向外部系统发送通知 |
| 缺失要求 | 缺失日期、动态审批、选填等未支持要求写入待确认问题，不虚构人员或能力 |
| 文件默认值 | 原文未指定时采用 PDF/DOCX、5 MiB，并提示人工确认 |
| 不自动生成 | 答题卡、私有答案、审核脚本、模板文件、学生名单、外部系统调用 |

已有流程编辑能力仍可用于人工补充模板、审核规则等配置；补充后的整个草稿需要重新确认审核。

## 5. JSON 与 Schema 合同

JSON 是数据载体，JSON Schema 是校验合同，两者分开保存。实际合同以 `GET /api/flow-imports/schema` 返回值及以下导出文件为准：

- `docs/schemas/flow-import-analysis.schema.json`：LLM 业务分析。
- `docs/schemas/flow-import-candidate.schema.json`：候选流程和来源标注。
- `backend/app/domain/flow_import.py`：合同唯一代码源及原生节点转换。

早期 `document-to-oa-v1.schema.json` 属于完整架构方案，包含扩展设计，不是当前候选上传接口的合同。本版不要求模型输出整个原生运行时对象；先生成受限候选，再由代码加入布局、状态和原生审核配置，降低模型编造字段的风险。

候选示例：

```json
{
  "schemaVersion": "1.0",
  "title": "材料提交",
  "description": "学生提交申请材料，由教师审核",
  "config": {
    "nodes": [{
      "id": "submit",
      "kind": "file",
      "title": "提交申请材料",
      "requirement": "上传申请材料，等待教师审核",
      "infoFields": [],
      "manualReview": true,
      "fileExtensions": "pdf, docx",
      "fileLimitMb": "5"
    }],
    "edges": []
  },
  "annotations": [{
    "nodeId": "submit",
    "fieldId": null,
    "confidence": 0.9,
    "evidenceRefs": ["实际上传文档ID-b1"],
    "note": "材料类型和大小采用系统默认值，需人工确认"
  }],
  "questions": ["请确认材料格式和大小限制"]
}
```

示例证据 ID 必须替换为真实解析产生的 `blockId`。每个节点必须有 `fieldId=null` 的来源标注，每个表单字段还需要独立标注；推断项允许空证据，但必须解释原因。系统检查引用存在性，不能据此证明原文与候选在语义上完全一致，最终由人工核对。

表单数据 Schema 由候选字段确定性派生，保存在任务详情的 `validation.formSchemas`。单选/多选遵循现有学生提交结构，即 `{selectedOptionId,otherText}` / `{selectedOptionIds,otherText}`，而非另起一套答案格式。该 Schema 是生成候选的快照；后续手工修改按现有运行时表单校验执行。

模型请求使用 JSON 对象模式，并在提示词中传入 Schema；最终使用本地 Draft 2020-12 校验器校验，不依赖提供商一定支持原生严格结构化输出。校验还涵盖原生节点规则、字段/选项、时间窗、DAG、分支端口、连通性、证据引用和禁止执行字段。

## 6. 状态、重试与审核约束

主链路：

```text
UPLOADED → PARSING → ANALYZING → GENERATING → VALIDATING
→ PENDING_REVIEW → APPROVED → PUBLISHING → PUBLISHED
```

- 审核可进入 `REJECTED`，微调后可重新审核。
- 各处理阶段分别进入 `PARSING_FAILED`、`ANALYZING_FAILED`、`GENERATING_FAILED`、`VALIDATING_FAILED`，重试沿用已成功阶段产物。
- 系统生成的候选校验不通过时最多执行两次模型修复；人工编辑的候选不自动改写。
- 发布失败进入 `PUBLISHING_FAILED`，通过现有发布接口重试，不能直接跳过人工审核。
- 服务启动发现未完成的 worker 任务时，将其标为对应失败状态，保留产物并允许教师重试。
- `version` 用于候选编辑和审核的乐观并发检查；草稿审核还绑定当前哈希，避免审核期间草稿被其他窗口修改。
- 审核哈希包含规范化后的草稿、私有答案、流程名称和说明。修改后旧审核不再满足发布条件。
- 发布校验在原有发布事务内执行，直接调用原有发布 API 同样受约束。未审核候选不能被复制或发布为模板。
- `PUBLISHING` 与最终 `PUBLISHED` 同事务提交；轮询通常看到从 `APPROVED` 直接变为 `PUBLISHED`，事件保留发布流转。失败回滚后另行记录失败状态。

通常每次任务调用模型两次，候选修复最多再调用两次；人工重试会产生额外调用和费用。大文档仍可能超过所选模型上下文窗口，需按业务拆分；本版没有模型计费预算器或自动长文分段汇总。

## 7. 接口与持久化

以下接口均要求教师会话，仅任务 owner 可以读取或修改自己的任务及原文：

| 方法与路径 | 用途 |
|---|---|
| `GET /api/flow-imports/schema` | 获取实际分析和候选 Schema |
| `POST /api/flow-imports` | multipart 上传 `files`、`modelCardId`，请求头带 `Idempotency-Key`；返回 202 |
| `GET /api/flow-imports` | 最近 50 条任务摘要 |
| `GET /api/flow-imports/{id}` | 任务详情、产物、校验问题与事件摘要 |
| `GET /api/flow-imports/by-flow/{flowId}` | 获取导入关系、当前草稿哈希和审核有效性 |
| `GET /api/flow-imports/{id}/documents/{documentId}` | 鉴权后获取原文短期签名下载地址 |
| `POST /api/flow-imports/{id}/retry` | `expectedVersion`，重试失败阶段 |
| `PUT /api/flow-imports/{id}/candidate` | `expectedVersion`、`candidate`，保存并异步重新校验 |
| `POST /api/flow-imports/{id}/save-draft` | `expectedVersion`，保存或打开现有草稿 |
| `POST /api/flow-imports/{id}/review` | `expectedVersion`、`expectedDraftHash`、`decision`、`comment`、`confirmed` |

发布继续使用原有 `/api/workflows/{flowId}/publish`，未增加独立的发布路径。接口会以 409 报告版本冲突，422 报告输入/配置问题，413 报告输入过大。

`flow_imports` 保存当前状态、文档元数据、解析产物、业务分析、候选、校验结果、关联草稿和审核/发布引用；`flow_import_events` 保存阶段产物快照、人工编辑、审核和模型调用元数据。原文存入现有私有 OSS 前缀下的 `flow-imports/`，API 不返回对象密钥或模型凭据。

模型凭据由后端读取本人模型卡并解密，浏览器只提交模型卡 ID。模型调用审计记录提示词版本、模型卡、模型、提供商主机、输入/输出哈希和耗时，不记录 API Key。原文、分析和审核快照属于业务数据，仅所属教师访问。

本版未提供单任务删除或自动到期清理；删除流程只解除关联，导入记录继续保留。账号删除已纳入导入记录、事件和原文对象的清理；上传失败产生的对象进入既有持久化清理队列。

## 8. 本次验证与待验收项

已完成 Python 语法/静态检查、JSON Schema 元模式校验、FastAPI OpenAPI 生成和前端生产构建。按照仓库要求未运行自动化测试或浏览器验收。

已尝试通过规定的开发入口启动前后端。当前工作区没有配置 `backend/.env`，后端因缺少 `SUPER_ADMINS` 中止，前端由启动器随之停止；尚未完成真实 OSS 上传、实际模型调用、示例文档生成、审核与发布的全链路验收。配置就绪后应按第 3 节验证这些业务步骤，并核对失败重试与审核后修改再发布。
