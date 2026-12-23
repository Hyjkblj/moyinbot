# 文件上传节点支持 Word 记忆一致性审核：设计梳理与实施评估

日期：2026-12-21。状态：源码静态审查，尚未实施产品功能。

## 1. 结论与建议范围

支持 DOCX 可行，现有附件解析与 v3 一致性协议可以复用；工作量中等，核心风险在语义观测、覆盖完整性和版本兼容，不能按只改后缀白名单处理。

需求涉及三项能力：允许上传 Word、从已经通过的 Word 来源抽取历史记忆、把本次提交的 Word 与历史记忆核对。目前前两者已有相关能力，第三者仍限定 XLSX。支持附件抽取不等于本次附件审核已经可用。

建议先完成原生 DOCX 审核闭环；旧版 DOC 单列兼容阶段。若“Word 格式”包含 DOC，两阶段都属于需求范围，不能以 DOCX 完成替代全部完成。DOCM、DOT/DOTX/DOTM、RTF、WPS 不能默认归入 DOCX 能力，需分别定范围。带宏格式当前被解析器明确排除。

本轮只编写评估文档，不修改产品代码、配置、运行时规则、数据库、真实提交或记忆；不运行产品测试、真实模型、服务重启或部署。以下验证为后续验收要求。

## 2. 核心设计

### 2.1 流程与权威数据

Moyin 是 React + FastAPI 的教务流程平台。教师设计 DAG 并发布流程版本；学生按依赖在独立实例中提交表单或文件；后台审核与人工操作推进状态。

| 组件 | 职责 |
| --- | --- |
| SQLite | 流程版本、名单、实例、正式提交、审核作业和确认回执等业务状态的权威来源 |
| 对象存储 | 原始模板、学生附件及派生文件；审核读取校验大小和 SHA256 |
| Session JSONL | 追加任务事件，包括提交、通过、完成和附件登记 |
| 单写 JSON owner | 记忆、支持证据、队列和幂等回执；图谱/检索投影可重建 |
| Python 宿主 | 鉴权、证据与引用校验、审核聚合及状态提交 |
| TypeScript Core | 受限工具与模型编排，不能直接批准节点或改写权威业务状态 |
| React 学生端 | 本人来源、审核状态、修改、确认与下载 |

### 2.2 记忆和审核数据流

~~~text
已完成流程的合格正式来源
  → Session / 附件原文片段
  → MemoryAgent 提取 + 宿主验证
  → Memory + 支持证据
  → 按用途生成本人全局候选集合
                              ↘
本次正式提交 → 只读观测项 → 事实身份对齐 → 值比较
                              → 宿主聚合 → 回执 / 冲突确认
~~~

本次待审核文件直接读取当前提交，不应先入库再与自己比较。已有附件抽取网关只授权合格、当前有效且已批准的来源，不能直接用来读取待审核附件；应复用底层解析，继续沿用审核自身的授权和快照。

### 2.3 必须保留的业务规则

根据根目录 MEMORY.md 的 2026-12-11 定稿约束和现有 v3 实现：

1. 核对目标来自学生全局合格变量集合，不能只检查教师规则中少量变量。
2. 先判断同主体、同属性、同时间及业务限定，再比较值；同名不自动等于同一事实。
3. 匹配任一合格历史候选即可，新旧合格异值可以并存。
4. 输入完整但身份不明时跳过该配对；无可比记忆可通过。读取、解析、模型或批次覆盖不完整不能伪装成无可比记忆。
5. 冲突允许修改重提或学生确认本次正确；确认绑定具体提交、内容及冲突指纹。
6. 记忆抽取继续在整个流程完成后触发，不能扩展成单节点通过即入库。
7. 后台可按学生和审核用途跨教师核对合格来源，教师不因此获得受保护原文、附件和本人记忆明细权限。

2026-12-06 的历史记录确认 DOCX 附件抽取已接入，同时注明有界作业和 partial 覆盖限制；不能据此认定全部 Word 内容或完整业务链路已经验收。

## 3. 已定位的限制

| 环节 | 源码事实 | 实施影响 |
| --- | --- | --- |
| 上传许可 | workflow_runtime.py 的 validate_file_metadata 按节点 fileExtensions 校验；固定模板名校验已支持 DOCX/XLSX | 复用上传系统，但上传许可与审核能力需要联合校验 |
| 教师启用入口 | AcademicFlowDesigner.tsx:3296 只认 XLSX；MemoryReviewSettings.tsx:39 仍检查固定 XLSX 模板 | 两处能力判断和提示必须一致 |
| 模板替换 | AcademicFlowDesigner.tsx:836、flow_templates.py:143 上传非 XLSX 模板会清除 consistencyReview | 放开按钮仍会丢配置，必须同步改保存与替换 |
| 审核配置 | compile_consistency 的 v2 文件规则要求固定 XLSX；v3 才允许更通用文件审核，配置仍含 Excel cells | Word 要明确新版准入；不能要求填写 Excel 单元格 |
| 当前文件准入 | domain/memory_consistency.py:26 的 should_run_consistency 仅接纳 .xlsx | 增加格式分派，并约束旧作业行为 |
| 提交投影 | memory_submission_projection.py:143 对所有准入附件调用 workbook_observations | 仅增加 DOCX 后缀，后台仍会按 Excel 读取并失败 |
| DOCX 解析 | memory_document_parser.py 已有标题、正文、表格和合并单元格定位；依赖已有 python-docx | 可复用底层读取与包校验，新增审核观测适配 |
| 内容覆盖 | 页眉页脚、脚注尾注/嵌入、图片对象、嵌套表格等产生 unread；分页也可能是 partial | 必须区分“还有下一页”和“实际读不到的内容” |
| v3 协议 | 使用通用 observationRef/locator；值比较已有可选 valueSpan | 通常无需重写比较协议，但需补 Word 上下文和位置 |
| 学生反馈 | runtimeTypes.ts:65 主要定义表单/Excel 位置；StudentRuntimePage.tsx:990 将文件结果交给工作簿展示/下载 | 增加 Word 定位与片段展示，按格式分流，不能误用 Excel 下载 |
| 版本 | config.py 默认 memory_consistency_v3_enabled=False；runner 按作业 policyVersion 分派 | 不可只上线 UI 或直接切换全部旧任务 |

额外注意：compile_consistency 在未显式配置 consistencyReview 时仍生成默认 enforce 策略，正式提交也会调用它。UI 开关存在与否不能作为唯一运行能力依据，需覆盖默认策略场景。

## 4. 推荐实施设计

### 4.1 格式能力和版本

统一定义上传格式、审核支持格式、所需协议、解析与反馈方式，供前后端共享或由后端输出能力。

首期目标为 XLSX + DOCX；Word 仅进入明确支持该能力的新作业。建议在新作业策略快照冻结支持格式、观测适配版本及审核范围。旧作业缺省保持原 XLSX 范围，不因代码升级静默扩大输入。

保留已排队 v2/v3 作业自己的协议。关闭新版能力时，在配置发布/提交准入阶段给出提示，不能创建明知无法完成的 Word 审核任务，也不能无条件升级全部旧流程。

审计模板上传、替换、删除和已发布材料修订。支持的 DOCX 模板应保留规则；格式不兼容时显式提示配置失效，不静默丢弃。格式切换后的 Excel cells 需要显式处理，不能被解释为 Word 坐标。

### 4.2 DOCX 观测适配

沿用审核自身的权限、正式提交及字节校验，按真实格式分派到 XLSX / DOCX 适配器。复用 observationRef、locator、label、value、context、sourceHash。

建议定位包含 fileId、format=docx、block；表格增加 row/column 和合并范围；原文片段增加 textStart/textEnd。引用由宿主按来源内容、适配版本与位置产生，跨度用 Unicode code point 半开区间。

- 表格保留可靠标签、表头和行上下文，避免串主体或串行比较。
- 正文保留标题层次和原文。一个段落多个事实时，需要可回到原文的片段，不能整段当单字段却宣称逐事实审核完成。
- 确定性标签拆分和模型建议均须复核原文跨度；不能编造标签或学生事实。
- 流程标题和教师规则只作语境，模板示例、占位与说明不得当作学生陈述。
- 全量整合分页，保存全程 issues。不能只读第一页或只看最后一页 coverage；nextOffset 引起的 partial 与 unread 引起的 partial 处理不同。

已有 memory_document_evidence 的抽取权限不能直接放宽，避免让未批准材料被当作历史证据读取。

### 4.3 可兑现的内容覆盖

DOCX 解析不是完整 Word 内容解析。带页眉页脚、文本框、签章图片或嵌套表格的常见材料可能无法满足当前 complete 条件。

建议先明确原生可读正文/表格的支持范围，并逐项补齐常见文本结构。若选择限定正文审核，必须在策略和界面明确范围，不能把局部读取当作整份完整审核，也不能任意指定 locator 绕开 unread 检测。

图片、扫描内容和不可读对象不能靠推断补齐。确定性不支持应尽早提示学生提供可读版本；审核中发现时保持未完成并说明原因。暂时故障沿用重试，永久结构缺口不能靠无限重试解决，也不能伪装成语义跳过或一致。

### 4.4 审核、确认与展示

继续复用 v3 align → compare → 宿主聚合及学生确认闭环，不新建平行记忆库或审核 Agent。

学生端按“文件名 → 章节/正文块或表格行列 → 字段/片段 → 审核状态”展示。Word 不使用工作簿表头组件、sheet/cell 文案或 Excel 标注下载。首期网页位置和片段反馈即可形成闭环；Word 内批注/高亮副本是额外能力。

确认继续绑定提交、文件内容与冲突指纹。重提、来源变化、审核范围或适配版本变化时重验，不能复用旧文件确认。

### 4.5 长文成本

当前 v3 对齐枚举历史候选组与观测项的组合，BATCH_PAIRS=1，每个 claim 最多推进 8 批，时间预算 120 秒。G 个候选组、O 个观测可能产生 G×O 个对齐配对，另有值比较；不能直接承诺固定完成时间。

project_submission 当前每页重新读取并完整枚举附件后切页，_observation_pages 会循环调用。Word 适配至少应在单次 claim 内复用已经校验的解析结果，避免逐页重复下载。跨 claim 缓存必须绑定内容、解析版本和审核范围。

不能用前 N 段或 Top K 历史替代覆盖完整性；可用有依据的确定性排除和有界队列，超预算明确保持未完成。

## 5. DOC 与其他扩展

现有解析测试明确把 .doc 判为 unsupported_format。已核对的 LibreOffice 脚本用于 DOCX 转 PDF 的版式审核，不构成 DOC 转为有定位审核证据的现成链路。

若要求 DOC，应独立设计受控转换、超时/失败分类、原文件与派生文件哈希关联、转换工具版本冻结、转换后定位和原始证据追溯。还需让流程完成后的附件抽取理解相同来源，否则会出现“当次能审，后续不能稳定入库”。

DOC 属于中高复杂度兼容扩展。DOCM、模板格式、RTF/WPS 不应通过重命名接纳，需逐项提供原生解析或转换方案。

## 6. 实施顺序

| 阶段 | 交付 | 放行条件 |
| --- | --- | --- |
| 1 | 格式集合、内容范围、v3 准入、快照版本与旧任务规则 | 无“界面可配、后台不可执行”的格式 |
| 2 | 教师入口、cells 分流、模板保存/替换/发布校验 | DOCX 配置可保存回读，不静默丢规则 |
| 3 | DOCX 观测、定位、上下文、分页覆盖与预算 | 支持范围完整读取，真实缺失不能通过 |
| 4 | v3 审核、学生片段展示、确认重提和下载分流 | 相同值、新冲突、确认、重提闭环 |
| 5 | Excel/旧任务/权限回归、真实模型与长文验收 | 技术验证与真实业务验收分别有证据 |
| 6（若要求） | DOC 转换和同等闭环 | DOCX 用例不能代替 DOC 验收 |

原则上无需新增业务数据库表，但可能扩展策略快照、观测定位与回执字段，要保持旧数据缺省兼容。主要改动覆盖教师配置、模板保存、审核策略、提交投影、学生类型/展示及定向验证，不宜预先承诺固定文件数或工期。

后续实施遵循 AGENTS.md：当前分支、前后检查点、修改过程中只做逻辑审计，完成后集中必要验证，并使用统一 run_dev 启动方式。服务器发布另行按授权执行。本轮不进入实现流程。

## 7. 必要验收

- 普通正文、标签值、普通/合并表格、同名字段、多主体、不同时间及一段多事实。
- 超过 20 个片段的分页、后续页冲突、长文本、Unicode 跨度、空文档与不可读结构。
- 无历史通过、匹配任一候选通过、新异值冲突、身份不明跳过、模型未完成及来源不全不通过。
- 确认绑定当前提交；新文件、旧确认回放、来源失效与快照变化均重验。
- 损坏、加密、伪装格式及大小/展开预算超限，不能当成业务事实冲突。
- XLSX 单元格与标注下载、表单、冻结 v2 与已有 v3 作业保持原行为。
- 另一学生不可读，教师不新增受保护内容权限。
- Word 节点通过且整个流程完成后，真实记忆提交回执可核对，后续任务确实能复用。
- 代表性长文测量观测数、候选组数、模型调用、claim 数、读取次数和耗时。

memory-agent-design-2026-12-20.md 已记录实习链路中实际记忆写入回执、后续预填尚未完整通过。不能以解析用例或预置记忆代替这条真实链路，也不应暗中把全部既有修复并入本次格式扩展。宣称“Word 记忆全链路”前，必须补齐实际入库与后续复用证据。

## 8. 依据

- [项目规则](../AGENTS.md)、本机根目录 MEMORY.md 中 2026-12-06 / 2026-12-11 相关记录。
- [项目说明](../README.md)、[MemoryAgent 设计与业务验收](memory-agent-design-2026-12-20.md)、[统一一致性设计](memory-agent-unified-consistency-design-2026-12-11.md)、[附件抽取设计](memory-agent-attachment-extraction-design-2026-12-06.md)。
- [格式与配置](../backend/app/domain/memory_consistency.py)、[提交投影](../backend/app/services/memory_submission_projection.py)、[附件解析](../backend/app/services/memory_document_parser.py)、[抽取证据授权](../backend/app/services/memory_document_evidence.py)。
- [v3 编排](../backend/app/services/memory_consistency_v3.py)、[聚合协议](../backend/app/domain/memory_consistency_protocol.py)、[运行版本分派](../backend/app/services/memory_consistency_runner.py)。
- [教师设计器](../frontend/src/features/academic-flow/AcademicFlowDesigner.tsx)、[审核配置](../frontend/src/features/academic-flow/MemoryReviewSettings.tsx)、[审核卡片](../frontend/src/features/academic-flow/FileReviewStepsEditor.tsx)、[模板保存](../backend/app/repositories/flow_templates.py)。
- [正式提交](../backend/app/repositories/flow_instances.py)、[学生展示](../frontend/src/features/academic-flow/StudentRuntimePage.tsx)、[学生审核类型](../frontend/src/features/academic-flow/runtimeTypes.ts)。
- [观测用例](../backend/tests/test_memory_submission_projection.py)、[解析用例](../backend/tests/test_memory_document_parser.py)、[版本兼容用例](../backend/tests/test_memory_consistency_v3_upgrade.py)。

行号仅用于本次审查定位；本文建议尚未实施。
