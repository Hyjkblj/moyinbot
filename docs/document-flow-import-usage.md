# 文档生成流程：实现与使用说明

更新：2026-12-04。本文描述文档生成的新 CoreAgent 链路及旧工作区兼容行为。

[CoreAgent 文档生成设计](superpowers/specs/2026-12-04-teacher-document-flow-coreagent-design.md)

本次将进入设计器前的导入界面改为教师主内容区工作区，并在新保存的草稿首个通知节点提供所有输入原文下载。设计器、名单、预览、审核、发布保持原有方式；不会改写已存在的流程或自动发布。

## 1. 当前实现

教师上传 DOCX/PDF 后，原文通过已有对象存储服务保存到 OSS 临时前缀。浏览器持有签名工作区 JSON。Moyin 解析器生成证据块，TypeScript CoreAgent 用只读工具读取已授权证据并提出带出处的 RequirementPlan。Core 的纯校验工具检查要求结构与引用；Moyin 宿主独立复核，再由确定性编译器构造最少的原生 OA 节点及依赖。原文解析、RequirementPlan、候选流程和工作区仍由现有 JSON 工作区承载，未新增 SQL 表。点击“暂存并进入设计器”后，服务器重新校验并在现有事务中创建 OA 草稿及原文附件，后续沿用设计器、名单、预览、审核和发布。此前已签发且没有 pipelineVersion 的工作区继续走旧版两阶段模型路径。

```mermaid
flowchart LR
  A[DOCX / PDF] --> O[OSS 临时原文]
  O --> B[前端 JSON 与解析证据块]
  B --> C[TS CoreAgent inspect_document / read_evidence]
  C --> D[RequirementPlan 与只读验证工具]
  D --> E[Moyin 确定性编译与原生覆盖校验]
  E --> S[点击暂存后事务落库]
  S --> F[现有设计器微调]
  F --> G[所属教师审核当前草稿]
  G --> H[现有发布事务]
  H --> I[不可变流程版本]
```

模型只负责理解原文并提出 RequirementPlan。它不能写 OA 节点、保存草稿、批准审核或发布。附件读取由 `inspect_document` 和 `read_evidence` 只读工具完成，`validate_requirement_plan` 是无副作用的结构与业务关系校验。确定性宿主负责合并相同提交机会的兼容要求、保留所有来源、编译节点、校验依赖和覆盖，并在保存、审核和发布前再次复核。CoreAgent 没有持久聊天 Session，也没有 SQL 写入工具。

## 2. 运行准备

1. 在已有 Python 环境中安装更新后的 `backend/pyproject.toml` 依赖，新增 `jsonschema>=4.23.0,<5`。解析复用已有 `python-docx` 和 `PyMuPDF`。
2. 按 `backend/.env.example` 配置真实的 `SUPER_ADMINS`、OSS 和 `AUDIT_CONFIG_ENCRYPTION_KEY`。密钥和真实账号不要提交到 Git。
3. 以教师身份登录，通过 `/admin/models` 创建自己的模型卡，填写 API 地址、API Key 和模型名。生成任务只能使用本人拥有的模型卡。
4. 使用支持 OpenAI 兼容 Chat Completions 且能返回 JSON 对象的模型。API 地址填写现有模型卡所需的基础地址，后端会追加 `/chat/completions`。
5. 在项目根目录执行 `bash deploy/run_dev.sh`。开发地址为 `http://localhost:6173`，后端为 `127.0.0.1:9000`。

Windows 的同一入口会转到 `deploy/run_dev_windows.ps1`，使用 `deploy/run_isolated.ps1` 中的 Moyin Conda 环境；Node 使用项目 `.local/node/bin`。依赖、临时文件和缓存遵守 D 盘隔离约束。启动器遇到已占用端口会退出，不会结束其他进程。

PowerShell 中的 `bash` 可能是 WSL 入口。若 WSL 检测到本仓库的 Windows Node，将自动转交 Windows 启动器；Git Bash 也使用同一个启动器。仓库通过 `.gitattributes` 固定 Shell 脚本使用 LF 换行，避免 CRLF 引起 `set: invalid option`。WSL 提示 localhost 代理未镜像属于其网络提示；此处最终运行的是 Windows 服务。

阶段接口在线程池内处理浏览器持有的工作区 JSON。保存前只在 OSS 存放原文，保存时复用 `flows` 和 `audit_logs`。暂存与 OSS 清理共用同进程锁，工作区需要由同一 FastAPI 应用进程处理。

生产反向代理需允许工作区请求上传至少 50 MiB，并为同步 CoreAgent 作业预留足够等待时间。Agent 最多执行 8 个模型步骤，文档工具每次执行最多 15 秒、每个任务最多 20 次调用、5 份文件引用、每次响应 32 KiB、合计 96 KiB。Core 进程最长运行 550 秒；所选模型卡仍受现有模型调用超时设置约束。仓库的三份 Nginx 配置已为 `/api/flow-imports/workspace` 单独设置 `proxy_read_timeout 600s`；其他网关也需采用匹配配置。此值是代理等待上游数据的超时，不是整个生成链路的总时限。本地 Vite 代理没有额外的请求超时。

OSS 凭据需允许临时前缀的上传、读取、删除和分页列举。无需新增密钥，临时凭据的 HMAC 使用现有 `AUDIT_CONFIG_ENCRYPTION_KEY` 派生；轮换该密钥会使未暂存工作区失效，已保存流程不受影响。

## 3. 教师操作

1. 在流程首页点击“从文档创建流程”，选择 1–3 份 DOCX/PDF 和支持工具调用的模型卡，点击“开始生成草稿”。CoreAgent 按需将解析出的原文片段提交到所选模型服务。
2. 工作区显示上传、生成、核对、进入设计器四步；生成中显示实际处理阶段与已用时间。未暂存 JSON 按教师账号隔离保存在 IndexedDB，每个账号最多 5 份、保留 48 小时。退出或点击“停止分析”会中止当前 CoreAgent 进程；已发出的模型请求可能仍由服务商计费，重新打开后可从“创建记录”继续。浏览器清理存储或更换设备不能恢复本机草稿。
3. 核对学生操作、节点字段、实际截止时间、依赖和手动分支去向。展开“查看业务要求”可对照原文截止要求。可以按文件筛选正文、搜索并定位依据，或打开原始文档核对版式。读取预算和未识别图片出现在“待人工核对”，未落实的执行要求出现在“发布阻断”。
4. 校验失败时可以重试当前阶段或编辑候选 JSON。工作区提示业务要求缺少签名时，点击“重新分析原文”，在有效期内复用已上传的文件和解析结果，生成新的候选草稿。手工编辑候选只触发校验。
5. 点击“保存草稿并进入设计器”，首次将候选、解析证据和审核来源写入数据库，并原子创建现有 OA 草稿及原文公告资产。首节点统一为“阅读通知与下载原文”，提供全部输入文件；候选已有唯一入口通知时复用，否则新增唯一通知入口后连接原业务入口。重复提交相同工作区和内容返回同一草稿，不覆盖后续人工修改；同一工作区已保存不同内容时返回冲突。同名冲突时先修改候选标题。保存过程中失联应保留原记录并用相同内容重试或查看已保存记录，不要重新上传生成重复流程。
6. 在原有设计器检查节点、字段、连线、文件限制、时间和审核方式，补充实际学生名单，使用原有学生预览核对效果。
7. 点击“文档审核”。系统先保存最新草稿，读取其审核哈希，并将当前 OA 配置重新与 RequirementPlan 覆核。核对原文和当前设计器配置，完成三项确认后审核通过；驳回时填写原因。字段必填性、文件格式、截止时间、明确依赖、分支路由、教师人工审核及要求覆盖不符时，后端会阻止审核通过。
8. 返回设计器，使用原有发布操作。审核通过不会自动发布。发布失败时修复名单或配置等问题后再发布；配置改变时必须重新审核。

审核弹窗把当前草稿的节点和截止时间与原文要求同时展示。来源标注来自生成时的候选。审核记录绑定当前草稿哈希和教师意见，置信度来自模型判断。

## 4. 文件与运行能力边界

| 项目 | 当前限制或含义 |
|---|---|
| 上传 | 每次 1–3 份 DOCX/PDF，文件总大小不超过 50 MiB |
| 正文 | 多文档合计最多 100000 字符，超限明确失败，不截断后生成 |
| PDF | 每份最多 500 页；读取可提取文字，并对满足现有识别条件的扫描区域使用本地 OCR。OCR 不可用或识别失败时明确报错，不静默跳过页面 |
| Word | 提取正文段落、标题和表格行；以正文块定位，不推测 Word 页码 |
| 图片 | 不识别图片中的文字或流程图；检测到图片时提示人工核对 |
| Word 复杂内容 | 不保证页眉页脚、脚注、文本框、嵌入对象及复杂排版的完整提取，需核对原文 |
| DOCX 安全边界 | 拒绝宏、加密条目、危险路径、DTD/实体；包内最多 10000 条目、500 MiB 声明解包大小 |
| 流程规模 | 最多 60 节点、150 连线，必须为连通 DAG；单节点流程允许 |
| CoreAgent 生成节点 | `announcement`、`form`、`file`、`branch` |
| 表单 | 单行、多行、单选、多选；明确选填的字段保持选填，原文未说明必填性的字段列为待确认 |
| 人工材料审核 | 使用现有 `fileReviewSteps(kind=manual)`，审核人是所属流程教师 |
| confirmation | 现有视觉/扫描材料节点，不是动态负责人审批节点 |
| branch | 学生按选项进入对应任务，共同后续操作按明确依赖连接。审核会检查选错分支时能否从其他连线进入专属任务 |
| 截止时间 | 有明确时区的提交日期可直接配置。相对日期或缺少时区时由教师填写具体时间。原生节点无法执行的独立分支截止或教师审核截止会阻断发布 |
| announcement | 显示流程内说明，不代表向外部系统发送通知 |
| 未支持要求 | 未支持的动态审批、自动路由或关键歧义显示为带原文依据的阻断问题。保存草稿可用于检查，但有未映射或未支持要求时不能通过文档审核 |
| 文件默认值 | 原文未指定时采用 PDF/DOCX、5 MiB，并提示人工确认 |
| 不自动生成 | 答题卡、私有答案、审核脚本、模板文件、学生名单、外部系统调用 |

已有流程编辑能力仍可用于人工补充模板、审核规则等配置；补充后的整个草稿需要重新确认审核。

原文附件沿用既有私有通知附件格式和学生下载权限：只有具有相应流程、节点访问权的学生可下载。文件原名和字节不变，不将教师原文接口暴露给学生，不使用永久公开链接；通知确认沿用现有行为，不要求必须下载。该首节点是新草稿的生成约定，设计器不额外锁定节点。原文附件不是学生上传结果，也不是自动生成的填写模板。

## 5. JSON 与 Schema 合同

JSON 是数据载体，JSON Schema 是校验合同，两者分开保存。实际合同以 `GET /api/flow-imports/schema` 返回值及以下导出文件为准：

- `docs/schemas/flow-import-analysis.schema.json`：LLM 业务分析。
- `docs/schemas/flow-import-candidate.schema.json`：候选流程和来源标注。
- `backend/app/domain/flow_import.py`：合同唯一代码源及原生节点转换。
- `backend/app/domain/flow_import_requirements.py` 与同名 API 契约：新 CoreAgent RequirementPlan、宿主复核及确定性节点编译。

`GET /api/flow-imports/schema` 同时返回历史分析/候选 Schema、RequirementPlan Schema 和支持的 pipelineVersion。新签发工作区绑定 `coreagent-requirements-v2`，CoreAgent 只返回需求 JSON；Moyin 负责候选 OA 图。缺少 pipelineVersion 的旧签名工作区继续使用旧候选契约。早期 `document-to-oa-v1.schema.json` 是扩展架构方案，不代表当前运行时支持全部能力。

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

示例证据 ID 必须替换为真实解析产生的 `blockId`。新 RequirementPlan 的业务要求及表单字段、文件材料、分支选项都必须引用真实 blockId；验证工具还要求这些 block 已由 `read_evidence` 返回。候选节点和表单字段保留来源标注。若工具预算或图片内容造成证据未完整读取，工作区列出待核对项。引用校验只能证明位置存在，最终仍由教师核对业务含义。

表单数据 Schema 由候选字段确定性派生，保存在任务详情的 `validation.formSchemas`。单选/多选遵循现有学生提交结构，即 `{selectedOptionId,otherText}` / `{selectedOptionIds,otherText}`，而非另起一套答案格式。该 Schema 是生成候选的快照；后续手工修改按现有运行时表单校验执行。

模型请求使用 JSON 对象模式，并在提示词中传入 Schema；最终使用本地 Draft 2020-12 校验器校验，不依赖提供商一定支持原生严格结构化输出。校验还涵盖原生节点规则、字段/选项、时间窗、DAG、分支端口、连通性、证据引用和禁止执行字段。

## 6. 状态、重试与审核约束

主链路：

```text
UPLOADED → PARSING → ANALYZING → GENERATING → VALIDATING
→ PENDING_REVIEW → APPROVED → PUBLISHING → PUBLISHED
```

- 审核可进入 `REJECTED`，微调后可重新审核。
- 各处理阶段分别进入 `PARSING_FAILED`、`ANALYZING_FAILED`、`GENERATING_FAILED`、`VALIDATING_FAILED`，重试沿用已成功阶段的产物。已解析的 CoreAgent 工作区缺少有效方案签名时回到 `ANALYZING_FAILED`。
- 新 CoreAgent 路径的 `GENERATING` 是确定性 RequirementPlan 编译，不追加模型修复；原生候选校验失败时可重试生成或编辑候选 JSON，人工编辑内容不会被模型覆盖。旧工作区继续按旧路径执行最多两次模型修复。
- 发布失败进入 `PUBLISHING_FAILED`，通过现有发布接口重试，不能直接跳过人工审核。
- 授权的临时工作区阶段状态在前端 JSON 中流转；中断后从创建记录继续。
- `version` 用于候选编辑和审核的乐观并发检查；草稿审核还绑定当前哈希，避免审核期间草稿被其他窗口修改。
- 审核哈希包含规范化后的草稿、私有答案、流程名称和说明。修改后旧审核不再满足发布条件。
- 发布校验在原有发布事务内执行，直接调用原有发布 API 同样受约束。未审核候选不能被复制或发布为模板。
- `PUBLISHING` 与最终 `PUBLISHED` 同事务提交；轮询通常看到从 `APPROVED` 直接变为 `PUBLISHED`，事件保留发布流转。失败回滚后另行记录失败状态。

新 CoreAgent 作业最多 8 个模型步骤，其中文档工具最多 20 次调用，单工具结果不超过 32 KiB，累计结果不超过 96 KiB。人工重试会产生额外调用和费用。系统在核对页提示未完整读取的证据块数量，教师可以打开原文补充核对。

## 7. 接口与持久化

以下接口均要求教师会话，仅任务 owner 可以读取或修改自己的任务及原文：

| 方法与路径 | 用途 |
|---|---|
| `GET /api/flow-imports/schema` | 获取历史分析/候选 Schema、RequirementPlan Schema 和支持的 pipelineVersion |
| `POST /api/flow-imports/workspace` | multipart 上传 `files`、`modelCardId`、`draftId`，仅写 OSS，返回 201 及签名工作区 JSON；根 POST 路径为兼容别名 |
| `POST /api/flow-imports/workspace/stage/{stage}` | `{draft}`，stage 为 parse/analyze/generate/validate，返回更新后的 JSON；CoreAgent 作业仅可被取消，不创建数据库任务 |
| `POST /api/flow-imports/workspace/documents/{documentId}` | `{draft}`，验证临时凭据后生成原文下载地址 |
| `DELETE /api/flow-imports/workspace` | `{draft}`，放弃未保存原文；已被数据库接管的对象保留 |
| `POST /api/flow-imports/workspace/save-draft` | `{draft}`，重新校验并事务创建导入记录及 OA 草稿，返回 `{task, flow}` |
| `GET /api/flow-imports` | 最近 50 条任务摘要 |
| `GET /api/flow-imports/{id}` | 任务详情、产物、校验问题与事件摘要 |
| `GET /api/flow-imports/by-flow/{flowId}` | 获取导入关系、当前草稿哈希和审核有效性 |
| `GET /api/flow-imports/{id}/documents/{documentId}` | 鉴权后获取原文短期签名下载地址 |
| `POST /api/flow-imports/{id}/retry` | `expectedVersion`，重试失败阶段 |
| `PUT /api/flow-imports/{id}/candidate` | `expectedVersion`、`candidate`，保存并异步重新校验 |
| `POST /api/flow-imports/{id}/save-draft` | `expectedVersion`，保存或打开现有草稿 |
| `POST /api/flow-imports/{id}/review` | `expectedVersion`、`expectedDraftHash`、`decision`、`comment`、`confirmed` |

发布继续使用原有 `/api/workflows/{flowId}/publish`，未增加独立的发布路径。接口会以 409 报告版本冲突，422 报告输入/配置问题，413 报告输入过大。

暂存前，浏览器 JSON 持有工作区凭据、原文引用、解析证据、`requirementPlan`、候选流程及校验投影。原文位于 `OSS_PREFIX/flow-import-workspaces/{owner}/{draftId}/{expiresEpoch}-{documentId}`。工作区凭据绑定教师、模型、原文摘要及有效期。服务端解析后签入 `extractionHash`，核对 CoreAgent 回执及引用后签入 `requirementPlanHash`。编译、候选校验和首次保存时复核签名，允许编辑候选节点。JSON 请求最大 4 MiB，事件摘要最多 100 条。

暂存时 `flows.source_documents_json` 保存原文引用，`flows.authoring_meta_json` 保存解析证据、业务要求和服务端重算的覆盖结果。原生候选保存为流程草稿，服务端暂存及关联操作写入 `audit_logs`。保存前核对 OSS 原文大小和哈希，再由事务接管原 OSS key。保存请求摘要取工作区、原文、证据、业务要求和候选流程。校验投影可以重算，重复提交相同内容仍会定位到同一份草稿。

模型凭据由后端读取本人模型卡并解密，浏览器只提交模型卡 ID。调用进度记录在浏览器工作区事件摘要中。导入原文、分析和审核详情仅向所属教师开放。

未暂存工作区固定 48 小时过期，活动不会无限续期。后台每 10 分钟分页扫描临时前缀，每次最多 1000 个对象，并保留分页游标；过期后再宽限 10 分钟，仅删除未被流程来源或 `flow_assets` 引用的原文。检查引用失败时保留对象，下轮重试。不要对该前缀配置无条件的 OSS 过期删除规则，因为已保存原文仍使用相同 key。显式放弃时尽力删除，无需写数据库清理队列；失败由过期扫描兜底。

已保存的导入记录属于 OA 流程，通过流程管理删除。后续原文清理沿用流程文件的引用检查。

## 8. 验证边界

本轮按代码收尾执行静态审阅。教师端的真实模型生成、OSS、工作区恢复、草稿保存、人工审核和发布由用户进行端到端验收。
