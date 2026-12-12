# MemoryAgent 一体化更新实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. 若执行方式变更为 subagent-driven-development，仍须遵守项目最多一个 subagent 的约束。步骤以 checkbox 追踪。

**Goal:** 按已确认设计完成表单/Excel 默认一致性、跨流程授权候选、学生确认、完成后入库、历史补建、统一预填和候选生命周期。

**Architecture:** 继续使用 Python 业务宿主 + TypeScript Core + SQLite 业务回执 + JSON owner/Session JSONL。记忆侧提供授权候选与语义组，当前提交提供观测；宿主在完整覆盖和最终版本复核后决定阶段结果。新逻辑使用独立 v3 协议，旧任务按冻结版本分流。

**Tech Stack:** Python 3.11+、FastAPI、SQLite、现有认证 JSON owner、openpyxl/OOXML、项目 Node 24.18.0/npm 11.16.0、TypeScript、React/Vite。

**Spec:** [一体化设计 v3](memory-agent-unified-consistency-design-2026-12-11.md)，B01—B16 为业务约束。本计划的参数、接口和组件拆分是工程取舍，待计划评审；不反过来改变 Spec。

**Status:** 实施计划评审稿。用户本次仅授权进入计划阶段；尚未开始本计划的代码修改、建表、历史补建执行或部署。本轮只读源码并编写文档，没有运行产品测试。

## Global Constraints

- 核对目标来自记忆侧全局变量集合；提交字段是当前观测，不能继续用 _derived_variables(fields) 定义默认目标。
- 无可比记忆放行；正常处理后无法确认同一事实跳过配对；技术失败、缺项和覆盖不足保持 reviewing 重试。
- 命中任一同范围合格候选不反复退回；只有与全部明确可比候选不兼容的新值才二次确认。
- 确认绑定当前提交/内容/冲突；其他审核继续，整个流程完成并归档后才抽取入库。
- 新旧候选并存；频率不裁定真伪；低频仅归档，开放冲突不得靠归档伪装消除。
- 跨教师后台审核用途授权不扩大教师、浏览器或私人助手的原文和明细读取权限；私聊不成为 OA 审核证据。
- 首期原生 form 与已准入 .xlsx；answer_sheet、.xls/.xlsm、非 Excel 和 OCR 暂不纳入新增审核，沿原业务审核，不因排除扩大教师可见性。
- 正常完成/归档/停收不自动撤销历史资格；删除、撤回、重置、代次变化、明确撤权须即时复核。
- 纳入历史补建；不清空全局首次启用水位、不伪造旧记忆在过去已经存在，不重新推进旧业务或发送通知。
- 不新增平行 Entity/Assertion 权威库；沿 RawEvent/Memory/MemoryRelation/WorkingContext 四模型和现有 owner 存储。
- 当前分支继续，保留既有脏工作区。实施前后各一次检查点，中间不提交；兄弟 Core 源码另保存精确清单/哈希，不假装已包含在主仓库提交里。
- 按 AGENTS：修改期间不运行测试/浏览器，只做逻辑审计；写好回归，全部改动完成后统一运行必要定向与集成验证。该流程不宣称 TDD RED→GREEN。
- 本计划不授权服务器部署、真实学生历史处理或真实模型付费调用；本地使用合成学生、隔离 DB/owner 和模型替身。真实模型/OSS 专用流程另记验收。

## 0. 核验基线与现有缺口

主仓库：moyin，feat/visual-redesign，HEAD bd83fd4b9fff79c534ae73bbb7f6059ba2b3f32b；另有大量预填、文档生成、前端与运行产物改动，不可整树覆盖或整体 git add。

| 已读路径/接口 | 源码事实 | 本计划处理 |
|---|---|---|
| domain/memory_consistency.py compile_consistency/private_submission | 默认 form/file/answer_sheet；隐私与审核开关复用；显式规则最多 8 个变量 | 审核 capability 与内容保护拆开；只启用 form/xlsx，旧政策分流 |
| repositories/memory_consistency.py project/evaluate/complete | 当前标签推导目标、空变量直通；inconclusive→audit_error；恢复补丁已补返回值 | 保留旧协议路径，新 v3 不复用上述默认目标和终态 |
| repositories/memory_consistency_sources.py | 256 records/96 candidates/48 Sessions；同教师且来源当前 published | 分页、支持证据集、历史资格服务和后台用途授权 |
| repositories/memory_agent_operations.py _evaluate/_apply | 同键异值直接拒绝；同值 duplicate 跳过来源合并 | OA 合格异值接受为并存候选，同值合并支持，保留历史 |
| repositories/memory_agent_queries.py load_session | 依赖当前名单/来源路由；旧 Session 的用途仅 memory_extraction | 专用宿主授权转换，不借普通聊天工具扩大权限 |
| services/excel_memory_layout.py | writable 模板定位上限20字段/20,000格；可静默 fallback；relocate 会略过部分格 | 独立只读审核投影，完整性显式；不改写模板写入器准入 |
| services/memory_agent_worker.py + job-runner.mts | .js 不存在时 fallback .mts；Core 仅完成/回执，不证明材料全部处理 | 增加 coverage/checkpoint 与确切入库回执；不把任意 no_change 当已完成 |
| repositories/memory_agent_jobs.py | 整流程完成 + flow.completed；首次启用水位；队列恢复句柄 | 保留实时触发，新建独立历史队列和范围台账 |
| flow_instances.py/file_reviews.py/audit_jobs.py | consistency 会压制其他审核；终态由多入口直接推进 | 独立阶段聚合，教师审核不得越过待确认/未完成一致性 |
| frontend runtimeTypes/StudentRuntimePage | 仅旧 outcome 与 audit_error 重试，无事实冲突确认入口 | 添加 v3 运行视图、确认与 reviewing 暂停重试 |

Core 源码在 ../agent-harness-core；该目录没有独立 Git 元数据。当前发布副本 core/plugins/memory/semantic-parts.js 及 run-memory-job.js 有额外拆分/ruleId 逻辑，源码目录缺 semantic-parts.ts。**任何全量 tsc+复制前先做 Task 1 的源码回收与等价性保护。**

## 1. 工程决定及参数

### 1.1 首期能力与兼容

- 新审核 protocolVersion=3、purpose=oa_consistency；内部旧 purpose='audit' 仅适配为同一用途，不变成第二套事实定义。
- form 非预览提交默认入队；file 在正式绑定附件后，至少一份 .xlsx 才创建新一致性 job；逐份检查 XLSX，非 Excel 附件明确 excludedFormats 并沿原审核。coverage 分开列出 capabilityScope 与 admittedFiles，不能宣称整个混合附件包都已语义审核。
- .xlsx 压缩文件上限沿用25 MiB，复用现有 ZIP 展开100 MiB/4096条目等防护；宏/加密/外链等拒绝解析，不用扩展名绕过。已准入 .xlsx 超结构/解析限制时 paused_error + reviewing，不能标 not_applicable；.xls/.xlsm 不新增承诺。
- 无可信模板的 .xlsx 也使用只读表格标题/位置观测，不要求老师先登记单元格；模板存在时作为语义和定位依据，不把可写空格集合当已填材料全集。
- private_submission 保留为兼容入口；新 should_run_consistency(node, files) 不承担隐私判断。导出/材料/教师详情保护沿既有受保护范围，不能因排除 answer_sheet/其他格式让已隐藏数据重新可见。原已有视觉/评分/人工步骤继续；无新教师证据权限。对于受保护节点原本无权查看内容的教师，不因阶段聚合新增人工审核权；人工阶段只处理其本就获准读取的当前材料，其他审核的内部服务输入也不得带跨流程audit bundle。

### 1.2 业务状态与存储

- 不扩 audit_jobs CHECK 枚举。SQL pending/running/succeeded/failed/cancelled 继续；snapshot_json.v3.phase 表达 queued/enumerating/comparing/waiting_sources/retry_wait/paused_error/awaiting_confirmation/complete。v3阶段完成的安全结果在audit_jobs.result_json持久保存（仅临时引用、定位、结果与fingerprint，不含跨教师原文），resultRef=digest(jobId,claimAttempt,resultHash)。consistency comparison checkpoint和源详细引用在owner，双方引用不允许客户端制造。
- 技术耗尽：job failed + v3.phase=paused_error，但 node/submission 仍 reviewing；本人可经现有 /audit/retry 恢复。新冲突：job succeeded、结果 conflict、node/submission rejected（表示待本人确认）。
- 新增一张业务表 memory_consistency_confirmations，任务7定义；其他候选、支持、分页、backfill、使用与归档记录在 owner 命名空间，不另建事实 SQL 表。
- 活动 Memory 仍用当前 active/proposed；是否可用于 OA 由 hostVerified、来源批准、流程完成、scope/用途和当前证据决定。archive 用独立 lifecycleScopes，不把兼容 enum 广泛改成 archived；所有读入口须统一过滤。

### 1.3 初始预算（配置项，非新的业务规则）

| 项 | 初始值/行为 |
|---|---|
| 候选/支持记录分页 | 每次64条且 JSON≤28 KiB，游标绑定subject/purpose/epoch/filter |
| 当前观测页 | 每页32项且≤24 KiB；超长文本按源位置拆分，编号/数值不可截断后比较 |
| 模型批次 | 请求≤64 KiB；输出≤32 KiB；有显式 pair/target 覆盖集合，动态按字节/响应预算拆批 |
| 比较单次租约 | 最多8个模型批次或120秒，先到者 checkpoint 后 pending 续跑；不是总历史上限 |
| 来源读取/Excel结构 | 单次20,000非空格或现有包防护上限；无法证明完整则 paused_error，不静默截断 |
| 审核技术重试 | 同一游标失败后10/30/120秒退避，初始尝试+3次；第四次失败 paused_error，reviewing 不变 |
| 进度等待 | waiting_sources 每30秒检查自己的范围水位，不消耗模型失败次数；服务正常时由补建/入库事件提前唤醒 |
| 快照 | 活跃 scope lease 15分钟；超时按新epoch重建，不永久保存学生模型输入；任务总时间无静默放行门槛 |
| 历史发现 | 每次100个流程实例（SQL稳定键顺序），每学生最多1个活动backfill租约；与实时抽取按4:1加权调度，恢复pendingCommit优先 |
| 归档 | 默认 dry-run；候选需≥180天无观察/采用且无任何保护条件；自动执行默认关闭，只有显式运维命令可启用 |

保留同一 operationId 的未知写入恢复；合法分页续跑不增加失败次数。不得为了满足参数把剩余项改成 missing/ambiguous。

## 2. 统一接口契约

以下定义放入 Task 1 的 Python/TS 类型文件；后续任务引用，不各自发明名字。

~~~text
Subject = {userId: str, accountGeneration: str}
MemoryRevision = {memoryRef: str, revision: int}
Coverage = {status: complete|partial, reasonCodes: str[], nextCursor: str|null}
SemanticDescriptor = {predicate: str, label: str, entityRole: str,
  qualifiers: object, validTime: object, valueType: str, unitPolicy: str,
  identityStatus: verified|unresolved, dictionaryVersion: str}
SupportEvidence = {sessionRef: str, watermark: int, sourceVersion: str,
  eventRef: str, eventHash: str, locator: object}
Support = {supportId: str, memoryRef: str, submissionId: str,
  evidence: SupportEvidence[], valueHash: str, provenanceRoots: str[],
  independence: independent|derived|unknown, confirmationRefs: str[], acceptedAt: str}
Candidate = {candidateRef: str, memory: MemoryRevision, value: typed,
  descriptor: SemanticDescriptor, supportRefs: str[], conflictState: str}
CandidateGroup = {targetRef: str, descriptor: SemanticDescriptor,
  candidates: Candidate[], groupHash: str, membersComplete: bool}
Observation = {observationRef: str, locator: object, label: str, value: typed,
  context: object, sourceHash: str}
ProjectionScope = {scopeRef: str, subject: Subject, purpose: str,
  epoch: str, sourceCutoff: object, directoryComplete: bool,
  sourceCoverage: Coverage, targetFingerprint: str, accessPolicyVersion: str}
AlignmentDecision = {targetRefs: str[], observationRef: str,
  identity: same_fact|unrelated|identity_unconfirmed, applicableScope: object}
PairDecision = {targetRef: str, observationRef: str, candidateRef: str,
  status: match|incompatible|value_unresolved, valueSpans?: object[]}
ComparisonPage = {protocolVersion: 3, snapshotRef: str, batchRef: str,
  phase: align|compare, alignments: AlignmentDecision[], decisions: PairDecision[],
  coveredPairs: str[], remainingPairs: str[]}
AuditEvaluation = {outcome: passed|conflict|incomplete,
  reasonCodes: str[], conflicts: object[], matchedRefs: str[],
  skippedPairs: str[], coverage: Coverage, snapshotFingerprint: str}
~~~

比较组来自记忆；对无法规范化的原字段，不臆造全局 predicate：先以来源命名空间保存 unresolved descriptor，仍作为记忆侧目标供模型语义对齐。模型若发现多个来源组实际同义，返回带完整引用的 equivalence 建议；宿主校验角色/限定并在本次比较中取同义组候选并集，不能因本地分组粗糙只比一个旧值。持久化全局语义映射需有 owner 可回放依据，不能把模型自由文本当自动字典发布。

**比较规则：**某 observation 的每个已确定属性，先求同事实/同范围候选并集。任一 match 则该属性通过；全部明确 incompatible 且集合完整才新冲突；AlignmentDecision 的 identity_unconfirmed/unrelated 跳过，不触发失败重试；确定同一事实后的 value_unresolved 或缺项仍 incomplete，不能伪装成身份不明。align 阶段 decisions=[]，compare 阶段 alignments=[]；coveredPairs 由宿主下发的 pairRef 唯一标识（snapshot+group+observation+candidate，align则用group+observation）校验。模型不能仅输出 group 的整体 conflict 代替逐候选覆盖。

数值字段使用十进制字符串与单位、日期用带精度/时区的源字符串、标识符保留原文。JSON 示例和 Python/TS schema 同步；SemanticDescriptor 的 identityStatus unresolved 时不自动拼接出确定组。旧来源实体若是“某次表单提交”而非学生本人，宿主/语义层需区分 source-container 与 semantic-subject；不能跨表单直接比较 source submissionId，也不能把文档第三人强行归为 student_self。

## Review Focus

1. 超过96候选、12个来源Session、同一字段重复出现、同义组分散时仍完整核对；覆盖测试见任务2/4/5。
2. 归档停收与真正撤权/删除并发，跨教师后台读取与教师视图隔离；覆盖测试见任务3/6/10。
3. 确认时附件改变、确认响应丢失、视觉审核尚未结束，不能重复提交或越过审核；覆盖测试见任务6/7。
4. 预填副本重传、重复抽取与未知写入结果不能伪增支持或使用计数；覆盖测试见任务2/8/9。
5. 老任务协议、Core运行副本独有逻辑、暂停异常节点和历史补建断点的升级/回退；覆盖测试见任务1/8/11。

## 3. 文件职责及依赖

新模块集中在既有 domain/repositories/services 下，不把逻辑继续堆入 flow_instances.py 或 student_flows.py。

| 新模块/文件 | 职责 |
|---|---|
| domain/memory_consistency_protocol.py | v3结构、比较聚合、能力判断、常量 |
| domain/memory_fact_semantics.py | 有限定的语义键/类型规范化，衔接 memory_semantic_parts |
| repositories/memory_candidate_supports.py | 同值支持合并、独立根、候选关系、内容epoch |
| repositories/memory_source_access.py | 宿主用途scope、正式历史资格、来源校验 |
| repositories/memory_variable_projection.py | candidate/group分页、快照、scope与覆盖 |
| repositories/memory_consistency_progress.py | owner checkpoint/模型批次回执，不在SQL存完整模型payload |
| services/memory_submission_projection.py | form/xlsx只读观测与完整性 |
| repositories/memory_consistency_confirmations.py | SQLite确认回执、版本核验、Session待归档对账 |
| services/memory_consistency_service.py | owner→SQL最终定稿、确认/重试编排 |
| repositories/memory_history_backfill.py + services/memory_history_backfill_worker.py | 历史范围发现、补档、分批抽取、完成水位 |
| repositories/memory_lifecycle.py | 幂等统计、dry-run归档/恢复、用途失效 |
| runtime/memory-agent/consistency-protocol.mts | 可独立Node测试的v3输入输出严格校验 |
| frontend/.../memoryConsistencyProtocol.ts | 本人运行视图/确认请求校验及按钮可用性 |

依赖：1→2→3；1+3→4；1+3+4→5；3+4+5→6；6→7；2+3+4+7→8；2+3+5+8→9；2+3+9→10；1—10→11。默认按1至11串行执行；本计划没有要求现在并行启动实现。

## 4. 执行和验证约定

本计划按项目规则在当前分支内串行实现；可选唯一 subagent 用于全部改动后的整体验证审阅，不逐任务开多个 agent。计划编写阶段无 subagent、无测试、无检查点。

- [ ] 实施开始前读 MEMORY/本稿/Spec，列出当前脏文件和各文件哈希；对预存修改做可恢复检查点，明确哪些不是本任务。兄弟 Core 记录源码包/哈希并保留原运行产物。路径约定：文中domain/repositories/services/core/api均以moyin/backend/app为根，tests以moyin/backend为根；frontend/...固定为moyin/frontend/src/features/academic-flow；兄弟Core以agent-harness-core为根。
- [ ] 每任务先写有意义的用例/夹具和生产改动，修改期间只审计；任务状态先标 code_done，等所有实现完成统一测试通过后才标 verified，不在中途提交。
- [ ] 全部改动结束按下列命令做验证；任何未过项记录真实失败，不用历史数字宣称通过。必要修复后再跑受影响检查。
- [ ] 最后审阅整个任务 diff、保存结束检查点；未部署/真实模型未验收单独说明。

命令简写（执行时展开；不是本轮已执行）：

~~~bash
# PY：moyin/backend，项目依赖完整的隔离Python，禁止生成共享缓存
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=. /d/conda/envs/moyin-astrbot-prd/python.exe -B -m pytest -p no:cacheprovider <files> -q
# NODE：先在moyin根设置项目Node
export PATH="$PWD/.local/node/bin:$PATH"
node --test <files.mts 或 frontend/tests/*.ts>
# CORE：仍从moyin根设置PATH后
npm --prefix ../agent-harness-core run typecheck
npm --prefix ../agent-harness-core run build
npm --prefix ../agent-harness-core test -- <指定测试>
# WEB：不重写既有frontend-dist时先只类型检查
./.local/node/bin/node.exe frontend/node_modules/typescript/bin/tsc -b frontend/tsconfig.json --pretty false
~~~

每项 Expected 均为退出码0、指定断言全部满足；没有依赖、fixture或原有失败时记录阻碍范围，不更改原真实业务数据凑通过。新增测试使用本地 synthetic teacher A/B、student A/B、独立 SQLite 与 IsolatedOwner，复用 test_memory_consistency_audit.py / test_memory_agent_integration.py 夹具。

## Task 1: 协议、能力及 Core 可重复构建基线

**依赖：**无。**Files：**创建 domain/memory_consistency_protocol.py、domain/memory_fact_semantics.py、runtime/memory-agent/consistency-protocol.mts；创建 tests/test_memory_consistency_v3_protocol.py、tests/test_memory_consistency_v3_protocol.mts。修改 domain/memory_consistency.py；兄弟 Core src/plugins/memory/run-memory-job.ts，补 semantic-parts.ts 及 tests/plugins/semantic-parts.test.ts；后续只同步验证过的编译产物到 backend/runtime/memory-agent/core。

**Interfaces：**should_run_consistency(node: dict, files: list[dict]) -> dict（applicable、admittedFileIds、excludedFormats）；semantic_descriptor(content: dict, source_context: dict) -> dict；evaluate_pairs(groups, observations, pages, confirmations, coverage) -> AuditEvaluation；validate_comparison_page(input, output) -> ComparisonPage（Python/TS对照同一JSON夹具）。不在此任务启用生产v3。

- [ ] 写纯协议用例：空集合完整→passed/no_comparable；A/B+当前B→passed；A/B+C→conflict；identity_unconfirmed→跳过；partial/缺项/伪造/重复引用→incomplete或拒绝；前导零保持。
- [ ] 写 capability 用例：form适用，纯.xlsx适用，混合附件列明admitted/excluded，confirmation/answer_sheet/.xls/.xlsm不新增审核；损坏.xlsx不被当not_applicable。业务隐私predicate不随此开关减少保护。
- [ ] 将生成副本独有 semantic-parts/ruleId 逻辑回收为可构建TS源码，逐函数列行为对照；复制前保存模块hash/fixture。新增源版和运行版等价测试，模型输出片段/缓存/标签行为一致。
- [ ] 实现v3类型和聚合的纯逻辑；旧 SEMANTIC_VERSION=2 暂不改，新增 PROTOCOL_VERSION=3 与 feature flag 后续任务接入。
- [ ] 最终验证：PY tests/test_memory_consistency_v3_protocol.py；NODE tests/test_memory_consistency_v3_protocol.mts；CORE semantic-parts 与 memory-job-runner；Expected：协议断言通过且重建不丢旧拆分/ruleId能力。

## Task 2: 多候选写入、支持证据与去重

**依赖：**1。**Files：**创建 repositories/memory_candidate_supports.py；修改 repositories/memory_agent_operations.py、memory_agent_queries.py；测试 tests/test_memory_candidate_supports.py、test_memory_agent_operations.py。

**Interfaces：**prepare_candidate_supports(subject, candidate, evidence, context) -> list[Support]；merge_supports(subject, memory_ref, supports, operation_id) -> dict；candidate_epoch(subject) -> str。owner keys：subjects/{subject}/candidateSupports/{memoryRef}/{supportId}、candidateGroups/...、candidateUsage/...；元数据为现有Memory的证据/关系投影，不独立真值。

- [ ] 写用例：同组A/B均可写入并建立可重建contradicts；不因异值_validate抛conflict；同值新来源不增重复Memory但增加支持；同一来源/operation重复无增量；两来源撤一条仍保留另一支持。
- [ ] 限定放宽范围：仅owner校验的OA semantic fact（当前外层 memoryType='fact'、content.category='fact'）进入候选并存；模型不能自由更新active事实或任意confirmed状态。旧聊天/偏好写入规则不得顺带放宽。
- [ ] 按group/value key聚合，保留原Memory revision历史与源Session；supportId = digest(subject, root source版本, locator, typed value hash)，支持上限通过分页处理，不把多来源打包突破旧12-session/64-evidence限制。一个Support可含多个必要Evidence，不丢失内部联合证明；supportId按稳定业务源记录版本/原文件hash/locator和值生成，不按每次重读的Session整体hash生成，避免Session追加无关事件后重复计数。
- [ ] 修改duplicate路径，使其合并支持/观察来源；原记录的legacy evidenceRefs作为一个支持集导入。一个支持集内部全部必要引用有效才成立；多个独立支持集至少一个成立可用，不能随意“删一个必要片段”保留不完整主张。
- [ ] 内容/支持/授权变化推进projection epoch；usedCount/matchCount更新不推进语义epoch，避免审核每次命中都自我失效。元数据进独立candidateUsage命名空间。使用已有 contentRendering/memoryRevision 作为Memory改删保守epoch，再组合支持/关系/用途epoch；SQL来源状态仍在最终gate逐个核验。不得漏掉student_companion更新、隐私删除、source reconcile、支持合并等旁路；扩展owner对candidateSupports/relations/lifecycleScopes的版本更新。
- [ ] 最终验证：PY tests/test_memory_candidate_supports.py tests/test_memory_agent_operations.py；Expected：异值并存、duplicate支持合并和断点重试幂等，legacy限制无扩大。

## Task 3: 历史资格、后台用途授权与候选分页

**依赖：**1、2。**Files：**创建 repositories/memory_source_access.py、memory_variable_projection.py；修改 memory_consistency_sources.py、memory_agent_queries.py、memory_document_sources.py、memory_flow_sessions.py；测试 test_memory_source_access.py、test_memory_variable_projection.py。

**Interfaces：**authorize_audit_scope(job_context: dict) -> ProjectionScope（仅宿主调用）；source_eligibility(connection, source_ref, subject, purpose, access_policy) -> dict；open_projection(subject, purpose, target, access_policy, cutoff) -> ProjectionScope；read_candidate_page(scope_ref, cursor=None, limit=64) -> dict（groups/nextCursor/coverage）；validate_projection(scope_ref, expected_epoch) -> bool。

- [ ] 写同学生跨教师来源、另学生拒绝、私聊排除、归档/停收仍可用、撤回/删除/重置拒绝、非法服务scope拒绝、12+Sessions/97+候选分页用例。
- [ ] 将_source资格从 f.status/v.status='published' 和目标owner硬限制中分离：核验正式版本链、原提交/当前有效尝试、完成依据、源所属学生与用途；不会把“停收”映射成撤权。若项目没有archive枚举，以实际disabled/业务停收状态建立明确映射，不发明数据库枚举。
- [ ] audit服务scope由已领取job的学生/目标生成，不接受HTTP/模型传subject、purpose或任意文件路径。保留普通chat/fill的现行权限；不能只给load_session加一个模型可传的historical=true参数绕过名单。
- [ ] 给旧allowedUses=['memory_extraction']记录加入版本化宿主资格证明 eligibilityVersion=1：只对完成/批准OA来源签发oa_consistency资格，不重写旧事件hash。校验原允许抽取、来源完整性和新审核服务授权；私聊无该映射。
- [ ] owner逐页读取候选，稳定游标绑定subject/purpose/epoch/cutoff；组成员分页带membersComplete。source unauthorized/deleted是排除；未知授权/IO错误/未验hash是partial，不能continue后标complete。不可见来源不进入返回的值/标题/计数。
- [ ] 最终验证：PY tests/test_memory_source_access.py tests/test_memory_variable_projection.py tests/test_memory_attachment_extraction.py；Expected：权限及历史行为符合B05/B15，所有游标/失效反例通过。

## Task 4: 表单/Excel 完整观测投影

**依赖：**1、3。**Files：**创建 services/memory_submission_projection.py；修改 services/excel_memory_layout.py（仅抽出共用layout primitives，不更改写入限制）、repositories/memory_consistency.py snapshot；测试 test_memory_submission_projection.py、test_excel_consistency_projection.py。

**Interfaces：**project_submission(data, cursor=None, limit=32) -> dict（observations、nextCursor、coverage、capabilityScope、admittedFileIds、excludedFormats、sourceHash）；read_workbook_observations(file_ref, template_ref=None, cursor=None) -> dict。IO在owner/SQLite短事务之外执行，最终用hash绑定。

- [ ] 写form重复标签、多值选项、0/false/空值、>100字段、复合字段用例；observationRef来自来源位置，绝不能label去重。
- [ ] 写xlsx第21/51字段、第2Sheet、多上传文件、移动标题、无模板表格、重复表头、公式/error/隐藏含值/损坏包/超防护与编号00123用例。
- [ ] 只读审核不限可写格：模板为空输入定义仅作为辅助；上传已填单元格必须读取。分离标题识别失败、识别不明（可跳过身份配对）与读取不完整（partial）。不能复用 fallback返回一小部分规则字段作为全量结论。
- [ ] .xlsx同结构已准入但超20,000格或公式无法比较时显式processing_incomplete，保留错误位置/原因，job可暂停；不因文件无模板就自动pass。混合附件范围显式声明，不让非xlsx阻塞原有流程。
- [ ] 最终验证：PY tests/test_memory_submission_projection.py tests/test_excel_consistency_projection.py tests/test_memory_fill_workbook.py tests/test_excel_header_fields.py；Expected：无截断漏审且原Excel写入保真回归无改变。

## Task 5: 记忆侧目标语义批次与宿主判定

**依赖：**1、3、4。**Files：**创建 repositories/memory_consistency_progress.py；修改 runtime/memory-agent/audit-job-runner.mts、services/memory_consistency_runner.py；新 tests/test_memory_consistency_v3_runner.py、tests/test_memory_consistency_v3_semantic.mts。

**Interfaces：**open_comparison(job_id, attempt, target_hash) -> dict；next_batch(job_id, expected_checkpoint) -> dict；save_comparison_page(job_id, attempt, checkpoint_hash, page) -> dict；aggregate_comparison(job_id) -> AuditEvaluation。TS导出 reviewConsistencyBatch(input, config, request=fetch) -> ComparisonPage；旧reviewSubmission/matchFormFields保持可调用兼容。

- [ ] 写目标来自groups而非label列表的断言；memory有专业而current只有地址→不制造必填；候选A/B+当前B→通过；C与全集不兼容→冲突；semantic身份不明→skip；模型缺项/finish_reason截断/伪造引用→incomplete。
- [ ] 两阶段：先将观测匹配记忆目标语义/角色/限定，返回AlignmentDecision多对多映射；再对确定同范围候选全集逐候选返回PairDecision。Task1 schema已规定每candidateRef覆盖；同义组并集、范围未定和组完整性由宿主检查，支持同一语义组跨批次、跨候选页续跑。若完整目录中还有未确定同义映射的目标，不允许提前判“与全部候选不兼容”；不能以单标签覆盖所有候选。
- [ ] value规范化仅用Task1字典类型政策；字符串/代码精确保留，数值比较用Decimal及确定单位表；连续片段span复核。语义等价仍可由模型提议，但有源证据/角色/范围和引用验证；把无法比较值记incomplete，不能谎称不是同一事实。
- [ ] 每批保存coveredPairs/remainingPairs；预算到点合法续跑，stale_epoch丢弃旧映射/结果重建。所有必要pair结束才aggregate；没有Memory时可以不调模型直接产生完整no_comparable结果。
- [ ] 沿用已修的bounded stdout/stderr、shield取消和redaction；新协议独立输出，prefill旧模式不回归。模型prompt、schema及测试一起更新。
- [ ] 最终验证：PY tests/test_memory_consistency_v3_runner.py tests/test_memory_consistency_recovery.py；NODE tests/test_memory_consistency_v3_semantic.mts tests/test_memory_audit_protocol.mts tests/test_memory_prefill_semantic.mts；Expected：缺响应不误放行、97+候选命中、重复locator不丢、无真实网络调用。

## Task 6: 独立审核阶段、reviewing 重试与最终定稿

**依赖：**3—5。**Files：**创建 services/memory_consistency_service.py；修改 repositories/memory_consistency.py、audit_jobs.py、flow_instances.py、file_reviews.py、manual_reviews.py、services/audit_job_worker.py；测试 test_memory_consistency_stages.py、test_memory_consistency_retry_v3.py。

**Interfaces：**finish_consistency(job_id, attempt, scope_ref, evaluation) -> dict；wait_consistency(job_id, attempt, reason_code, checkpoint_ref, *, retryable) -> None；prepare_finalization(submission_id, transition_kind, result_ref) -> dict；finalize_review_transition(permit_ref, transition_kind, result_ref) -> dict；refresh_consistency_finalization(connection, submission_id, permit_context) -> dict；resume_reviews(connection, submission_id, now) -> dict。transition_kind仅固定枚举consistency/ai/score/manual/confirmation，宿主从业务结果引用复取payload，不接受模型/客户端传任意SQL或callable；聚合只推进一次。

- [ ] 写no_memory/skip通过、partial/IO失败reviewing、重试耗尽仍reviewing+canRetry、epoch变化重排、确认前其他审核不能越过、视觉未完成不批准用例。
- [ ] 提交时保留原fileReviewSteps/auditScriptId，不再if consistency就清空；创建独立consistency job+原review run，原步骤在一致性满足后可领取。非适用节点不创建v3一致性任务。
- [ ] v3新冲突标awaiting_confirmation，不取消/抹掉其他审核run和已完成步骤；恢复后接同一attempt。原视觉自身reject依旧按原业务拒绝，不视为记忆故障。
- [ ] 原audit_jobs status不变；失败按1.3退避，待来源只检查watermark不刷模型；v3失败/暂停不得调用旧audit_error写入分支。旧v1/2依原逻辑，重试恢复要分协议。
- [ ] 最终批准先在普通SQLite事务外调用prepare_finalization；finalize_review_transition进入owner受控串行命令后重验scope epoch、support资格和目标hash，再开短SQLite事务合并状态。refresh_consistency_finalization只使用该命令内已验证的permit_context与同连接查询，绝不在已有SQLite写锁中等待owner IPC。所有审批入口先持久保存阶段结果引用，再走该service，包括AI/score/manual与本人确认；重试读取已有阶段结果，不重复调用模型或执行视觉脚本。owner/SQL任一侧丢响应时按原resultRef恢复；最终事务内再次查询来源SQL状态以覆盖不经过owner的撤回/重置，并用目标state CAS确保单次推进。后续来源失效写recheck标记和失效事件，不静默改写历史回执或随意重置完成流程。
- [ ] 最终验证：PY tests/test_memory_consistency_stages.py tests/test_memory_consistency_retry_v3.py tests/test_memory_consistency_audit.py tests/test_flow_runtime.py tests/test_audit_scripts_api.py；Expected：stage幂等、原视觉路径保留、最终并发不提交旧证据。

## Task 7: 学生确认的业务回执、Session 事件与本人 UI

**依赖：**6。**Files：**创建 core/memory_consistency_migration.py、repositories/memory_consistency_confirmations.py、api/routes/student_memory_consistency.py、frontend/.../MemoryConsistencyConfirmation.tsx、memoryConsistencyProtocol.ts；修改 core/database.py、api/router.py（在现有/student路由旁注册student_memory_consistency.router）、repositories/memory_flow_sessions.py、services/extension_worker.py（加入确认对账drain）、frontend/src/features/academic-flow/StudentRuntimePage.tsx、runtimeTypes.ts、api.ts。新 tests/test_memory_consistency_confirmations.py、frontend/tests/memoryConsistencyProtocol.test.ts。

**SQL：**新增 memory_consistency_confirmations(id PK, student_account_id FK, subject_generation, node_instance_id FK, submission_id FK, attempt_no, operation_id, request_hash, target_fingerprint, conflict_fingerprint, items_json, receipt_json, session_captured_at NULL, created_at)，UNIQUE(student_account_id,node_instance_id,operation_id)。幂等迁移id=20261211_memory_consistency_v3；不保存跨教师原文，items只含locator/摘要/内部引用。

**Interfaces：**confirm_current_submission(node_id: str, account_id: int, payload: dict) -> dict；drain_consistency_confirmations(limit=50) -> dict；POST /api/student/node-instances/{node_id}/memory-consistency/confirm。

请求：operationId、submissionId、targetFingerprint、conflictFingerprint、itemRefs[]。主体/attempt由登录与SQL取，不信任客户端旧值。返回：operationId、status=confirmed、submissionId、confirmedItems、instance；成功 HTTP200，异请求同operation或过期409，非本人403/404，no-store。

- [ ] 写确认同一提交成功、重复返回同回执、payload/file改变拒绝、其他学生拒绝、部分项不覆盖新项、落SQL后崩溃可补Session、视觉待审不提前批准测试。
- [ ] 同一SQL事务核验并写确认/receipt，与其他审核恢复分开可重放；幂等读旧receipt优先于“节点当前已经批准”判断，避免第二次确认误报。session_captured_at驱动对账，补node.consistency_confirmed事件和稳定eventId；不只用不持久的after_commit回调。
- [ ] 当前内容不变时维持同submissionId/attempt，写新确认事件并重新进入阶段聚合；新内容按普通重提生成新attempt、确认不继承。仅来源被撤回且冲突消失时重算通过，无需再让学生确认消失的问题。
- [ ] 扩展RuntimeNodeAudit：protocolVersion?、processingState?、confirmation?{submissionId,targetFingerprint,conflictFingerprint,items[]}、nextRetryAt?；旧outcome字段保留可读。学生界面列当前字段/位置和两个操作；同一表单本地未保存修改时禁用“确认旧内容”，先用已有保存/重提流程。
- [ ] reviewing暂停显示“暂时无法完成核对，可重新审核”；retry接现有/audit/retry。UI默认仅显示当前字段/位置和“与已有记录存在差异”，不暴露memoryRef、跨教师标题/值或后台错误。若本人另有来源读取授权才可经独立接口展示最小来源，不能直接展开后台audit bundle。成功确认与重新编辑后显示状态一致。
- [ ] 最终验证：PY tests/test_memory_consistency_confirmations.py；NODE frontend/tests/memoryConsistencyProtocol.test.ts；WEB类型检查；Expected：确认恢复/并发/权限/按钮策略断言通过，无浏览器插件。

## Task 8: 整流程完成抽取、正式候选入库及历史补建

**依赖：**2—4、7。**Files：**创建 repositories/memory_history_backfill.py、services/memory_history_backfill_worker.py、scripts/memory_history_backfill.py；修改 memory_agent_jobs.py、memory_agent_worker.py、memory_flow_sessions.py、extension_worker.py；兄弟 Core src/plugins/memory/types.ts、protocol.ts、job-runner.ts、approved-form-refresh.ts、run-memory-job.ts；同步runtime；新 tests/test_memory_history_backfill.py、test_memory_extraction_coverage.py、Core tests/plugins/approved-form-coverage.test.ts。

**Interfaces：**start_backfill(subjects: list[Subject], cutoff: str, operation_id: str, *, dry_run=True) -> dict；discover_backfill_page(backfill_id, cursor=None, limit=100) -> dict；ensure_history_coverage(subject, cutoff) -> dict；run_one_backfill(stop=None) -> bool；mark_source_processed(subject, session_ref, source_version, receipt, coverage) -> None。

owner keys：subjects/{subject}/memoryBackfill/{runId}/...、memoryCoverage/sourceVersions/...。任务分childOpId=digest(runId,subject,sourceVersion,pageRef)，不是每次重试生成随机新ID。CLI内部可信入口，默认dry-run；--apply仅合成测试可在本地验收，真实数据执行单独授权。

- [ ] 写未完成流程不抽取、整流程完成才入队、重提后再次完成增量、旧开始水位前历史可补、archived/disabled历史可读、删除不复活、两个学生各自范围、重复/崩溃续跑用例。
- [ ] 历史SQL按(completed_at,instance_id)排序分页，到cutoff固定；创建或核对同一Session，按原来源时间+当前recordedAt补正式提交/审核/完成引用。业务状态只读，不调用发布/提交/通知接口；缺原始证据标partial，不捏造approved事件。
- [ ] 实时队列保持memoryAgentStartAt不变；历史队列单独调度，共用来源资格、scope和pendingCommit恢复。实时/补建重叠按sourceVersion/locator去重；失败列表逐学生保留，不让另学生积压阻塞当前学生审核。
- [ ] 对完整正式表单，利用approved-form-refresh的精确读取/校验写入模式分批≤19字段+实体，覆盖非空合格字段/选项，保留源标签与scope。Excel按Task4只读观测/片段映射，不能因Agent自由no_change丢整份新信息。原始观察可持久保存，是否是可复用本人事实由有证据的语义解析标明；无法判定需记录未解析，不把题目/说明当本人事实。
- [ ] Core runner加可选sourceCoverage字段（源版本、当前page、nextCursor、processedObservationRefs、skippedReasonCodes）；Python _parse_response和finish_memory_agent_job同时识别新版本，默认legacy响应不冒充v3完整覆盖。no_change只有无未处理观测且宿主接受完整覆盖时才推进源水位；committed也仅表示本页patch已持久化，有nextCursor则继续同source计划后续child操作，不能提前把整个Session标done。未知commit结果仍优先原handle，不因coverage重置operationId。
- [ ] 正式确认记录以原事件引用进入Memory支持，不把点击确认直接当已入库；整个flow未completed时不得被backfill旁路。当前待审submission自身永远不成为审核scope依赖，避免循环等待。
- [ ] 最终验证：PY tests/test_memory_history_backfill.py tests/test_memory_extraction_coverage.py tests/test_memory_agent_jobs.py tests/test_memory_flow_sessions.py；CORE approved-form-coverage/memory-job.integration；Expected：所有覆盖/回执/恢复断言通过，旧业务状态、通知数量0变更。

## Task 9: 预填写接同一候选与版本协议

**依赖：**2、3、5、8。**Files：**修改 repositories/memory_agent_fill.py、excel_memory_jobs.py、services/memory_fill_artifacts.py、runtime/memory-agent/audit-job-runner.mts的prefill适配、Core fill gateway必要类型；新 tests/test_memory_prefill_candidate_groups.py；保留现有test_memory_agent_fill.py、test_memory_fill_workbook.py、test_memory_prefill_semantic.mts。

**Interfaces：**resolve_prefill_candidates(scope_ref, targets, semantic_matches) -> dict；record_adoption(subject, operation_id, target_ref, memory_revisions, provenance_roots) -> dict。resolutionRef绑定purpose/scope/epoch/target/Memory revisions，不把audit服务scope交浏览器。

- [ ] 写A/B冲突留空、单一可核验值预填、多来源同值可用、复合片段唯一且带span、跨教师后台audit可用但本人无fill权限时留空、归档来源不填、手改空白保留用例。
- [ ] 将按同标签 required_refs 分组替换为候选语义/限定组完整性；不能因label不同漏掉冲突，也不能把不同学期值合并。sourceForm显式绑定仍校验来源并按目标粒度抽取，不被全局重排覆盖。form_prefill与workbook_prefill根据本人当前访问权签发scope；审核跨教师scope不可复用，不能因来源是其他老师就一律排除本人有权读取且该用途允许的事实。
- [ ] 继承现有草稿revision、附件hash、template、application receipt校验；采用与源变更竞争需走服务最终gate。来源失效只使旧计划不能采用，不抹已保存学生手填内容。
- [ ] 成功采用写幂等MemoryUse/provenance事件，搜索不计usedCount，match不计星系U；Excel另存原根，生成文件重传不能增加独立支持。支持新的候选元数据不破坏旧草稿sidecar展示。
- [ ] 最终验证：PY tests/test_memory_prefill_candidate_groups.py tests/test_memory_agent_fill.py tests/test_memory_fill_workbook.py tests/test_excel_memory_jobs.py；NODE tests/test_memory_prefill_semantic.mts；Expected：实际值/来源回执正确、候选冲突留空、预填不成为独立自证。

## Task 10: 多维生命周期与安全归档

**依赖：**2、3、9。**Files：**创建 repositories/memory_lifecycle.py、scripts/memory_lifecycle.py；修改所有Memory查询投影、source reconcile、student_companion相关读取；新增 tests/test_memory_lifecycle_v3.py、test_memory_usage_provenance.py。

**Interfaces：**record_usage(subject, event_id, kind, refs, roots, target) -> dict；evaluate_archive(subject, as_of, policy) -> list[dict]；apply_archive(subject, candidate_ref, purpose, expected_revision, reason, operation_id) -> dict；restore_archive(subject, candidate_ref, purpose, expected_revision, operation_id) -> dict。

- [ ] 写低频近期新确认值不可被旧高频值淘汰、开放ConflictSet任一方不归档、真实撤权退出并保留原因、归档只退出用途、另用途仍可用、恢复要重验来源、180天无保护候选可dry-run列出测试。
- [ ] observed/independentSupport/used/match/confirmation分开计；按event/root去重。归档资格使用sources+validTime+保护窗口+确认+冲突，不能只usedCount。计数不反过来决定truth，旧计数无证据来源时记unknown，不回填为独立观察。
- [ ] archive状态用lifecycleScopes[purpose]，统一eligibility过滤用于audit/fill/助手允许范围；学生长期Memory历史可见但标归档，自动检索不当活动值。开放矛盾保护和待运行resolution保护在owner写入前再次复核。
- [ ] 默认只dry-run并输出引用/理由/策略版本，不输出真实值；apply需显式运维操作。低频不物理删除，隐私擦除流程仍移除缓存、支持和索引；原始修订恢复不能复活已删除内容。
- [ ] 最终验证：PY tests/test_memory_lifecycle_v3.py tests/test_memory_usage_provenance.py；Expected：多维保护、用途过滤、幂等统计和恢复反例通过。

## Task 11: 兼容迁移、构建与连续验收

**依赖：**1—10。**Files：**创建 scripts/verify_memory_consistency_v3.py、tests/test_memory_consistency_v3_e2e.py、tests/test_memory_consistency_v3_upgrade.py；调整现有相关测试预期；补本计划验证记录和运行README；生产启用配置集中 core/config.py。

**启动配置：**memory_consistency_v3_enabled 默认false（过验收后服务器部署显式启用；老师不逐节点配置）；memory_history_backfill_enabled默认false用于分阶段启动。记录启用/回退策略，不在计划阶段写真实.env。

- [ ] 补迁移测试：新确认表重复init幂等；旧policy v1/2任务走旧解析，v3仅新提交；旧audit_error读可用；新reviewing paused可重试；表/数据回退兼容，无用户提交覆盖。
- [ ] 明确旧任务排空门槛：真实启用前暂停新v3领单，统计legacy pending/running/failed；running完成或持久释放后再切。不能自动重写旧policy，不能把旧failed自动判通过。需要用户恢复的旧任务可显式按新任务重审，保留旧回执和transition关系。
- [ ] 运行完成后的统一验证：所有上述新测试+现有审核、Memory写入/抽取/预填、附件和visual相关回归；Core typecheck/build/测试；Node v3/旧协议/prefill；前端类型检查及本人操作协议测试。现有dependency/test失败分类记录。
- [ ] 构建Core到独立临时目录，按本任务清单同步产物；对照Task1源码/运行版fixture，不能全目录覆盖未相关workflow-authoring/skills改动。产物包含源hash和模块清单，确认.mts入口可加载。
- [ ] 合成连续流程：历史老师甲+乙/学生A+学生B→补建→A提交B命中→提交C冲突→本人确认→视觉待审→视觉通过→全流程完成→入库receipt→新流程C通过→冲突预填留空→撤回一支持→scope失效重算。断点处模拟丢响应/进程退出，验证单次提交/单次推进/无跨生数据。
- [ ] 标准本地启动只用bash deploy/run_dev.sh；健康/本人接口匿名拒绝和服务启动通过，与真实业务验收分开。按项目清理本轮产生的隔离缓存，保留共享历史数据；记录后台job并收集/停止已不需要者。
- [ ] 独立整体验阅/作者最终diff审计后，实施结束检查点仅纳入本任务确定范围。交付本地变更、迁移清单、coverage/回执证据、未验收项目与回退说明。
- [ ] 后续服务器发布单列：先读服务器完整64位SHA256，按release-update规范构造/校验包；专用测试学生/流程真实模型+OSS验证后再启用真实流程。不得在本计划执行中未经授权直接SSH、补建真实数据或部署。

**Expected：**本地隔离连续链路全部断言通过、无跨学生/教师新可见性、原业务数据与原审核能力保留；真实模型/服务器验证若未做必须明示“未验收”，不能记整体上线完成。

## 5. Spec 覆盖与执行完成合同

| Spec条目 | 归属任务 |
|---|---|
| B01默认/其他审核不丢 | 1、4、6、11 |
| B02记忆目标、语义多对多 | 1、3、4、5 |
| B03无可比通过 | 1、5、6 |
| B04未完成reviewing | 5、6、8 |
| B05跨教师服务授权/隐私 | 3、6、7、9、11 |
| B06确认或修改 | 6、7 |
| B07完成入库后复用 | 2、7、8、9 |
| B08/B11候选并存/任一命中 | 1、2、3、5 |
| B09/B10归档多维/不裁真伪 | 2、9、10 |
| B12身份歧义跳过/技术失败不跳过 | 1、4、5、6 |
| B13整流程触发 | 8 |
| B14历史补建 | 3、8、11 |
| B15归档停收历史保留 | 3、8、10 |
| B16首期form/xlsx | 1、4、8、11 |
| 原文证据/模板保真/Session与星系 | 2、4、7、8、9、10 |
| 快照/权限变化/并发/幂等/恢复 | 2、3、5、6、7、8、9、11 |

实施完成不等于仅删除一行_derived_variables或放宽decisions.length。每个任务须有实际代码、范围审计与完成后的验证证据；必须保留失败/跳过/未部署的真实边界。

本计划选用当前分支内串行执行以满足项目约束；参数建议和新增确认回执表列为评审重点。用户确认计划后再进入实现，不在此轮提交/部署。

## 6. 关键回归断言与共享夹具合同

这些是实施时必须新增的测试草案，不是本轮已执行代码。测试辅助文件新建 tests/memory_v3_fixtures.py，使用既有 IsolatedOwner 和隔离 SQLite；提供 v3_runtime 夹具，用真实 repository/service/ASGI 路由和本地对象存储组成，外部模型仅以固定协议响应替身。

夹具固定：学生A/B账号代次不同；教师甲/乙；A历史候选宿舍A/B均有独立已完成/已通过来源；当前提交C无自证资格；scope始终从宿主Job生成。辅助方法 history/create_submission/drain/backfill/confirm 只调用生产接口，不直接修改生产代码行为。测试数据构造可写隔离SQL/owner，运行断言以生产读取/服务结果为准。

### 6.1 Task 1 / 5：聚合必须区分候选匹配、身份不明和值未完成

在 test_memory_consistency_v3_protocol.py 中用同一 JSON fixture 构造 groups/observations/pages/coverage；Python和Node消费相同 tests/fixtures/memory_consistency_v3_cases.json：

~~~python
@pytest.mark.parametrize("case_name, expected_outcome, expected_code", [
    ("empty_complete", "passed", "no_comparable_memory"),
    ("A_B_current_B", "passed", "matched_existing"),
    ("A_B_current_C", "conflict", "new_incompatible_value"),
    ("identity_unconfirmed_complete", "passed", "identity_unconfirmed"),
    ("value_unresolved_same_fact", "incomplete", "comparison_unfinished"),
    ("missing_pair_result", "incomplete", "response_incomplete"),
    ("candidate_page_partial", "incomplete", "source_coverage_partial"),
])
def test_v3_outcome_matrix(protocol_case, case_name, expected_outcome, expected_code):
    case = protocol_case(case_name)
    result = evaluate_pairs(**case)
    assert result["outcome"] == expected_outcome
    assert expected_code in result["reasonCodes"]
~~~

JSON fixture工厂 protocol_case 由上述共享夹具模块导出；不得替换 evaluate_pairs。反例：删去B候选匹配或把identity_unconfirmed当failed，必须使对应断言不满足。same_fact后值未比较和网络失败不能变成semantic skip。

### 6.2 Task 2 / 3：新值入库且支持不丢

在 test_memory_candidate_supports.py / test_memory_variable_projection.py：

~~~python
def test_candidate_values_coexist_without_losing_support(v3_runtime):
    first = v3_runtime.history(student="A", teacher="甲", field="宿舍", value="A")
    second = v3_runtime.history(student="A", teacher="乙", field="宿舍", value="B")
    v3_runtime.backfill(student="A")
    candidates = v3_runtime.candidates(student="A", purpose="oa_consistency", field="宿舍")
    assert {item["value"] for item in candidates} == {"A", "B"}
    assert all(item["supportRefs"] for item in candidates)
    assert v3_runtime.memory_status(first) != "superseded"
    before = v3_runtime.support_count(student="A")
    v3_runtime.backfill(student="A")
    assert v3_runtime.support_count(student="A") == before
    assert v3_runtime.teacher_can_read_source(teacher="甲", source=second) is False
~~~

Task3另测97项/单组多页/另学生拒绝；分页收集必须推进到complete，不以返回的第一页长度作完整性依据。

### 6.3 Task 6 / 7：确认不越过其他审核，也不产生新提交

在 test_memory_consistency_confirmations.py：

~~~python
def test_confirm_current_is_idempotent_and_preserves_other_review(v3_runtime):
    submitted = v3_runtime.create_submission(student="A", value="C", other_review="pending")
    v3_runtime.drain()
    assert v3_runtime.node(submitted)["status"] == "rejected"
    payload = v3_runtime.confirmation_request(submitted, operation_id="confirm-demo-1")
    first = v3_runtime.confirm(submitted, student="A", payload=payload)
    second = v3_runtime.confirm(submitted, student="A", payload=payload)
    assert first["operationId"] == second["operationId"] == "confirm-demo-1"
    assert v3_runtime.submission_count(submitted) == 1
    assert v3_runtime.node(submitted)["status"] == "reviewing"
    assert v3_runtime.other_review(submitted)["status"] == "pending"
    assert v3_runtime.confirmation_event_count(submitted) == 1
~~~

other_review是原系统合法存在且有输入查看权限的独立阶段夹具；不得借测试为protected内容创建新教师查看权。对新请求复用operationId但换内容，assert HTTP409；对原请求丢响应后重试，assert同receipt。

### 6.4 Task 8 / 9：整流程完成和入库回执门槛

在 test_memory_consistency_v3_e2e.py：

~~~python
def test_new_candidate_requires_completed_flow_and_durable_receipt(v3_runtime):
    submitted = v3_runtime.confirmed_submission(student="A", value="C")
    v3_runtime.approve_node(submitted)
    v3_runtime.drain()
    assert "C" not in v3_runtime.candidate_values(student="A", field="宿舍")
    v3_runtime.complete_flow(submitted)
    v3_runtime.drain_until_memory_receipt(submitted)
    assert "C" in v3_runtime.candidate_values(student="A", field="宿舍")
    next_submission = v3_runtime.create_submission(student="A", value="C")
    v3_runtime.drain()
    assert v3_runtime.consistency(next_submission)["outcome"] == "passed"
    assert v3_runtime.prefill(student="A", field="宿舍")["status"] == "conflicted"
~~~

同值由预填而来时 independentSupportCount 不增；不同老师、另一个学生和来源归档/撤权在同一夹具分别断言，不能只测试“队列长度增加”。

### 6.5 Task 10：归档不能解决开放冲突

在 test_memory_lifecycle_v3.py：

~~~python
def test_archive_dry_run_preserves_conflicting_qualified_candidates(v3_runtime):
    v3_runtime.age_candidate("A", idle_days=365, used_count=0)
    v3_runtime.age_candidate("B", idle_days=1, used_count=20)
    preview = v3_runtime.archive_preview(student="A", purpose="oa_consistency")
    assert "A" not in {item["candidateRef"] for item in preview if item["eligible"]}
    assert v3_runtime.candidate_values(student="A", field="宿舍") == {"A", "B"}
    assert v3_runtime.conflict_state(student="A", field="宿舍") == "open"
~~~

这里A/B是夹具稳定别名，生产仍用宿主引用；错误地仅按usedCount归档A时该测试必须失败。

## 7. 计划自查记录

- B01—B16逐项映射到任务，首期Excel扩展名与能力边界已依据当前源码收敛到.xlsx；未扩大到XLS/OCR/答题卡。
- 冻结旧协议、新增v3、节点reviewing与job failed暂停分开；数据库CHECK枚举不扩张。
- Task7是唯一新增业务回执表；owner候选/支持/进度目录是原Memory派生与领域记录，不建立平行真值库。
- Task1处理生成副本独有语义拆分，Task11限制构建同步范围；兄弟源码不在Git仓库这一事实已显式记录。
- 任务间接口按同一Subject/Support/Scope/Decision/Evaluation类型；coveredPairs逐候选校验，不由模型自报完整性。
- 最终审批服务在SQLite写锁外调用owner；permit与源版本在owner内复核；HTTP重试、Session补档和正式入库分别有回执。
- 本轮仅完成文档自审。未启动subagent、未运行测试、未修改产品源代码、未创建检查点或部署。
