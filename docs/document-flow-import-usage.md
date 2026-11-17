# 文档生成流程：实现与使用说明

更新：2026-11-17。本文描述当前前端 JSON 工作区链路；早期架构方案中的扩展能力不代表本版已经提供。

本次将进入设计器前的导入界面改为教师主内容区工作区，并在新保存的草稿首个通知节点提供所有输入原文下载。设计器、名单、预览、审核、发布保持原有方式；不会改写已存在的流程或自动发布。

## 1. 当前实现

教师上传 DOCX/PDF 后，原文通过已有对象存储服务保存到 OSS 临时前缀。浏览器持有完整 JSON，依次请求解析、LLM 业务分析、LLM 流程组装和确定性校验；这些步骤不写入导入业务表。点击“暂存并进入设计器”时，服务器重新校验并在单个事务中创建导入记录、事件和现有墨印 OA 草稿。之后沿用原有设计器、名单、预览、审核和发布。

```mermaid
flowchart LR
  A[DOCX / PDF] --> O[OSS 临时原文]
  O --> B[前端 JSON 与解析证据块]
  B --> C[LLM 业务分析]
  C --> D[LLM 组装候选 JSON]
  D --> E[JSON Schema 与原生 DAG 校验]
  E --> S[点击暂存后事务落库]
  S --> F[现有设计器微调]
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

后端保留 `flow_imports` 和 `flow_import_events` 的既有结构。新工作区不进入数据库 Worker，阶段接口在线程池处理请求并返回 JSON；旧持久化任务仍由既有 Worker 兼容处理。当前只支持一个 FastAPI 应用进程，暂存与 OSS 清理使用同进程锁保护，不支持多个后端进程共同处理同一工作区。

生产反向代理需允许工作区请求上传至少 50 MiB，并为同步阶段预留足够等待时间：单次模型调用的网络超时为 180 秒，校验阶段最多连续两次修复。仓库的三份 Nginx 配置已为 `/api/flow-imports/workspace` 单独设置 `proxy_read_timeout 600s`；其他网关也需采用匹配配置。此值是代理等待上游数据的超时，不是整个生成链路的总时限。本地 Vite 代理没有额外的请求超时。

OSS 凭据需允许临时前缀的上传、读取、删除和分页列举。无需新增密钥，临时凭据的 HMAC 使用现有 `AUDIT_CONFIG_ENCRYPTION_KEY` 派生；轮换该密钥会使未暂存工作区失效，已保存流程不受影响。

## 3. 教师操作

1. 在流程首页点击“从文档创建”，选择 1–3 份 DOCX/PDF 以及模型卡，点击“上传并开始分析”。文档正文会提交到所选模型服务。
2. 工作区显示上传、生成、核对、进入设计器四步；生成中显示真实处理阶段与已用时间。未暂存 JSON 按教师账号隔离保存在 IndexedDB，每个账号最多 5 份、保留 48 小时。退出或点击“停止分析”中断前端请求链；重新打开后从“创建记录”中的本机记录继续。已发出的模型请求可能仍由服务商计费，但晚到响应不会覆盖当前草稿。浏览器清理存储或更换设备不能恢复本机草稿。
3. 查看流程结果与原文依据，按文件筛选、搜索并定位来源，区分阻断问题与待确认事项；也可打开原始文档核对版式。宽屏双栏，窄屏切换结果与原文。原文附件区明确区分保存前的待关联文件和已保存附件。
4. 校验失败时可以重试当前阶段或编辑候选 JSON。人工编辑后仅做校验，系统不会再自动让模型覆盖人工内容。
5. 点击“保存草稿并进入设计器”，首次将候选、解析证据和审核来源写入数据库，并原子创建现有 OA 草稿及原文公告资产。首节点统一为“阅读通知与下载原文”，提供全部输入文件；候选已有唯一入口通知时复用，否则新增唯一通知入口后连接原业务入口。重复提交相同工作区和内容返回同一草稿，不覆盖后续人工修改；同一工作区已保存不同内容时返回冲突。同名冲突时先修改候选标题。保存过程中失联应保留原记录并用相同内容重试或查看已保存记录，不要重新上传生成重复流程。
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

原文附件沿用既有私有通知附件格式和学生下载权限：只有具有相应流程、节点访问权的学生可下载。文件原名和字节不变，不将教师原文接口暴露给学生，不使用永久公开链接；通知确认沿用现有行为，不要求必须下载。该首节点是新草稿的生成约定，设计器不额外锁定节点。原文附件不是学生上传结果，也不是自动生成的填写模板。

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
- 新工作区的阶段状态只在前端 JSON 中流转；中断后沿用成功阶段产物显式继续。旧持久化 Worker 任务仍在重启后标为可重试失败状态。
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
| `POST /api/flow-imports/workspace` | multipart 上传 `files`、`modelCardId`、`draftId`，仅写 OSS，返回 201 及签名工作区 JSON；根 POST 路径为兼容别名 |
| `POST /api/flow-imports/workspace/stage/{stage}` | `{draft}`，stage 为 parse/analyze/generate/validate，返回更新后的 JSON；不创建数据库任务 |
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

暂存前 JSON 包含 schemaVersion、ownerId、id、modelCardId、documents、workspaceToken、expiresAt、extraction、analysis、candidate、validation 和有上限的事件摘要。原文位于 `OSS_PREFIX/flow-import-workspaces/{owner}/{draftId}/{expiresEpoch}-{documentId}`，JSON 中只保存对象引用与元数据，不保存文件二进制、永久签名 URL 或模型密钥。工作区凭据绑定教师、模型、文档引用、大小、SHA-256、有效期；解析后重新签名 extraction 哈希，阻止伪造证据。JSON 请求最大 4 MB，事件摘要最多 100 条；本版不为中间 JSON 另建 OSS 快照。

暂存时 `flow_imports` 保存文档、解析产物、分析、候选、重新计算的校验结果、关联草稿和审核/发布引用；`flow_import_events` 记录服务端暂存及关联操作，前端历史作为不可信的客户端摘要。来源文档保持原 OSS key，由数据库引用接管。暂存先检查原文仍存在且大小/哈希未改变，再提交数据库事务；失败时回滚，工作区仍可在有效期内重试。

模型凭据由后端读取本人模型卡并解密，浏览器只提交模型卡 ID。新链路的调用元数据在前端事件摘要中流转，保存后仅作为客户端历史，不作为可信的模型调用审计。原文、分析和审核快照仅所属教师访问。手工编辑候选只做确定性校验，不自动调用模型覆盖修改。

未暂存工作区固定 48 小时过期，活动不会无限续期。后台每 10 分钟分页扫描临时前缀，每次最多 1000 个对象，并保留分页游标；过期后再宽限 10 分钟，仅删除未被流程来源或 `flow_assets` 引用的原文。检查引用失败时保留对象，下轮重试。不要对该前缀配置无条件的 OSS 过期删除规则，因为已保存原文仍使用相同 key。显式放弃时尽力删除，无需写数据库清理队列；失败由过期扫描兜底。

已保存的导入记录只有在关联 OA 流程删除、解除关联后才能删除，避免丢失原文和绕过人工审核。原文进入既有持久化清理队列并检查共享引用。删除 OA 流程只解除关联，导入记录继续保留；账号删除已纳入导入记录、事件和原文对象的清理。

## 8. 验证边界

静态核查覆盖 Python 语法、代码规范、OpenAPI 和前端编译；按仓库约束不运行自动化测试或浏览器插件。真实 OSS、LLM 生成、刷新恢复、暂存幂等、人工审核和发布需要使用教师账号进行业务验收；静态检查不代表这些外部服务已经实测通过。
