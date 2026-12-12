# 一致性审核交接文档（2026-12-11）

## 交接目的

本文档让接手者完整理解 MemoryAgent 全局一致性审核这条工作线的**当前状态、失败根因、以及为什么前几次修复都失败了**。

---

## 一、需求原意（用户原话）

> 老师下发了一个 excel 格式的模板文件，学生需要根据自己的个人信息进行填写并提交；提交后系统根据学生的个人记忆判断一次这份 excel 内的内容与记忆内容是否有冲突，有冲突打回给学生进行二次确认。

补充约束：

- **一致性审核是系统默认且后台异步的，无需老师确认**
- 其他节点的一致性审核也走同一套规则，**但保留视觉审核的节点**
- 学生提交后状态为已提交，提交后进行校验审核，审核不通过后打回
- 默认老师不再配置规则
- 核对应与**全局变量集合**比对，名字不一致时走**语义匹配**
- 沿用现有的 `reviewing` 状态模型（与视觉审核一致）

---

## 二、服务器当前状态

**服务器运行 v20**，一致性审核**只对老师显式配置了规则的节点生效**，学生提交不会因审核而卡住。

已回滚的内容（v21/v22 引入的问题全部撤掉）：

| 文件 | 服务器 SHA256（v20 原值） |
|---|---|
| `backend/app/domain/memory_consistency.py` | `8b179afa0bdd8fb64ad09798142ea540455d11bb80c1a17c3cf06d245231dfc7` |
| `backend/app/repositories/memory_consistency.py` | `26802d1535ee8bc39d1f7501c8d38d438ffebc41097579fa2e71ea79f58ae6f1` |
| `backend/app/repositories/memory_consistency_sources.py` | `d4651d8bf2b30822cd8cab1cae4492771f170d7825174df12de1b45028b3b88c` |

**本地工作区仍有未提交的 v21/v22 改动**（见第八节），部署前必须先决定如何处理。

---

## 三、审核链路完整路径

```
学生提交
  → flow_instances.py:909  if consistency: submission_status = "reviewing"
  → memory_consistency.enqueue()  写入 audit_jobs（snapshot_json 冻结当时的 policy）
  → audit_job_worker.py  worker 池（4 个并发）取 job
  → memory_consistency_runner.run(job)
       read_audit_input     → memory_consistency.snapshot()
       project(data)        → task, fields, complete
       _compare(task)       → 调 Node 子进程
       evaluate(...)        → 判定结果
       _finish(...)         → finish_audit()
  → apply_outcome  approved / rejected
```

---

## 四、失败根因（已确认）

### 4.1 直接原因

`audit-job-runner.mts` 的 `parseDecisions`（第 65-70 行）要求：

```typescript
|| value.decisions.length !== input.variables.length
```

**模型返回的决策条数必须严格等于请求里的变量数。**

v21/v22 从提交字段推导出全部字段作为比对目标，模型只对有意义的字段返回决策，条数对不上 → 抛错 → 子进程退出码非 0 → Python 端 `raise ValueError("Audit runner result unavailable")`。

### 4.2 为什么错误信息查不到

错误被吞了**两次**：

1. `audit-job-runner.mts:296` 的 `main().catch(() => stderr.write("Memory consistency audit failed."))` —— 不打印真实异常
2. `audit_job_worker.py` 的 `logger.error("Audit job %s failed: %s", job.id, type(exc).__name__)` —— 只打类型名

结果：服务器日志只有 `failed: ValueError`，`result_json` 为空。**这是排查困难的直接原因，接手者第一件事应该修这个可观测性缺陷。**

### 4.3 更深层的问题：核对目标选错了方向

原设计中，`variables` 来自老师规则里的 `{{}}`：

```
核对{{专业名}}是否与提交历史一致
  → variables: [{"ref": "v1", "expression": "专业名"}]
```

`{{专业名}}` 是**老师指定的核对目标**。

需求改成"老师不配置"后，v22 的实现是**从学生提交的字段名推导核对目标**。这个做法被用户指出方向错了：

- 学生提交了什么（如"家庭住址"）≠ 应该核对什么
- 核对目标的定义权应当在**记忆侧（全局变量集合）**，而不是提交侧
- 正确语义：先取学生已有事实，再用提交内容去对照；而不是反过来

**接手者必须先和用户确认这一点，再动手实现。** 见第九节。
---

## 五、关键代码位置

| 位置 | 作用 |
|---|---|
| `app/domain/memory_consistency.py` `compile_consistency(node)` | 编译老师配置的规则；无配置时返回默认规则（v21 加的） |
| 同文件 `private_submission(node)` | 判断节点是否受一致性审核（v21 改成 `kind in {form,file,answer_sheet}`） |
| 同文件 `DEFAULT_RULE_TEXT` | v21 加的默认规则文案（**问题：文案里没有任何 `{{}}`**） |
| `app/repositories/memory_consistency.py` `enqueue()` | 建 audit_jobs，`snapshot_json = {"policy": policy}` |
| 同文件 `snapshot(connection, job_id)` | 读回 policy、node、files；v1 policy 会迁移成 v2 |
| 同文件 `project(data)` | 产出 task / fields / complete（**v21/v22 的改动都在这里**） |
| 同文件 `evaluate(task, fields, decisions, *, complete)` | 逐变量判定；v21 加了 `coverage` 字段与空变量直通 |
| 同文件 `finish_audit()` | 落库；`inconclusive` + enforce → 任务 failed + 节点 audit_error |
| 同文件 `apply_outcome()` | approved / rejected；approved 会 `advance_downstream` |
| `app/services/memory_consistency_runner.py` `run()` | 串起 project → _compare → evaluate → _finish |
| 同文件 `_run_matching()` | 起 Node 子进程，超时 = `timeoutSeconds + 3` |
| `runtime/memory-agent/audit-job-runner.mts` `parseDecisions()` | **硬校验：decisions.length 必须等于 variables.length** |
| 同文件 `SYSTEM_PROMPT` | 一致性判定纪律（"Resolve each variable to the intended current field and the best comparable memories."） |
| `app/services/audit_job_worker.py` | 4 worker 池；`logger.error` 只打异常类型名 |
| `app/repositories/flow_instances.py:909-910` | `if consistency: submission_status = "reviewing"` |

**参考：视觉审核（confirmation/file）流程**

```
学生上传 → reviewing → 按 fileReviewSteps 顺序执行
   ai    → image-visual-audit 脚本
   score → image-visual-score-audit 脚本（0-100 阈值）
   manual → 老师人工审核
→ 全部通过 approved，任一不通过 rejected
```

`review_stage()` 会返回当前进行到哪一步，前端据此显示"AI 审核中/老师审核中"。一致性审核沿用了同一套 `reviewing` 状态语义。

---

## 六、已部署版本历史

| 版本 | 内容 | 状态 |
|---|---|---|
| v20 | 语义拆分 ruleId 打标（2 文件） | **线上就是这一版** |
| v21 | 一致性审核改为系统默认；cells 20→50；候选 48→96；coverage 标记 | 已上线，**提交必然审核失败**，已回滚 |
| v22 | 空变量直通 + 从提交字段推导核对目标 | 已上线，**仍然失败**，已回滚 |
| v23-rollback | 三个一致性文件恢复 v20（已构建，**未部署**） | 见下 |

**回滚包**：`moyin-excel-stubuddy-20261209-390f689-v23-rollback.tar.gz`
**SHA256**：`8e6a6147d5b4d64329210b6246f64dfb8f90e211938db6bc25d67f9ad831707b`
位置：`outputs/excel-memory-diagnostics-20261210-v12/`

---

## 七、服务器与部署

- 主机：`huangwy@111.14.140.133`，应用目录 `/ai/users/huangwy/moyin`，上传目录 `/ai/users/huangwy/moyin-private-config/`
- Python：`$HOME/moyin/envs/moyin-backend/bin/python`
- Node：`$HOME/moyin/.local/node/bin/node`（v24.18.0），**必须 export PATH 与 `MEMORY_AGENT_NODE_EXECUTABLE`**
- 打包脚本：`outputs/excel-memory-diagnostics-20261210-v12/`（`build_v21.py` / `build_v22.py` / `build_v23_rollback.py`）
- **每一轮打包前必须先索取服务器对应文件的完整 64 位 SHA256 作为基线**（曾因误用 16 位截断值导致 `installed backend baseline differs`）
- 安装器复用 v18 起的 `deploy_combined.py`，已支持 `mayCreate`
- 完整部署命令模板见 `deploy/release-update.md`

---

## 八、本地工作区状态（未提交）

```
M backend/app/repositories/memory_consistency.py   (v22: _derived_variables + 空变量直通 + 诊断日志)
M backend/app/services/memory_consistency_runner.py
?? backend/tests/test_memory_consistency_variables.py  (7 项测试，通过)
```

已提交的部分（commit `bd83fd4`）：v21 的 domain 层改动、answer_sheet condition 支持、expression.ts evaluateCondition、answer_sheet_render 缓存模块、skills 体系等。

**当前本地测试状态**：

```
tests/test_memory_consistency_variables.py   7 passed
tests/test_memory_consistency_default.py     9 passed
tests/test_memory_consistency_coverage.py    3 passed
```

**注意**：`pytest tests/` 全量有 28 个 collection error，是本地缺 `alibabacloud_dypnsapi20170525` 包导致的**环境问题**，与本工作线无关。

---

## 九、接手者必须先确认的问题

### 9.1 核对目标由谁定义（最关键）

用户明确说：**核对应与全局变量集合比对，名字不一致走语义匹配**。

但"老师不配置"之后，`variables`（比对目标清单）从哪来？三个候选：

| 方案 | 做法 | 风险 |
|---|---|---|
| A | 从提交字段名推导（v22 已试，**方向被用户质疑**） | 提交字段 ≠ 应核对项 |
| B | 从学生全局变量集合列出全部事实，逐项与提交对照 | 变量数可能很大 |
| C | 提交字段 + 全局变量集合都发给模型，让它自己建立对应关系 | 需要改 `parseDecisions` 条数硬校验 |

**必须先和用户敲定方案，再写代码。**前三次失败都源于没有先确认这个设计前提。

### 9.2 是否放宽 parseDecisions 的条数校验

`value.decisions.length !== input.variables.length` 这条硬校验，在"目标由系统推导"的场景下过于严格。

若模型有正当理由少返回（例如某些目标确实无可比记忆），应当允许，缺失的记为 `unresolved`。

但这会降低防护能力，需要用户确认。

---

## 十、建议的推进顺序

1. **先修可观测性**（风险最低、收益最直接）
   - `audit-job-runner.mts` 的 catch 打印真实错误信息到 stderr
   - `audit_job_worker.py` 的 logger.error 打印完整异常
   - `_run_matching` 在子进程失败时把 stderr 带进 ValueError
2. **和用户敲定 9.1 / 9.2**
3. **在测试流程上验证**：建一个只发给自己账号的测试流程，真实提交一次，确认审核跑通
4. 验证通过后再应用到真实流程

**强烈建议不要跳过第 3 步。** v21、v22 都是本地单元测试通过后直接上生产，两次都失败。

---

## 十一、经验教训

1. **不要在线上试错。**一致性审核在提交主流程上，一旦失败学生直接卡住。
2. **先确认设计前提，再写代码。**"老师不配置"这句话背后，核对目标的来源必须明确定义。
3. **错误信息必须能查。**前几次排查都在猜，因为没有 traceback。
4. **改大文件不要用字符串切片。**曾因切片边界算错，误删 `answer_sheet.py` 后半部分 240 行（已从 git HEAD 恢复，无永久损失）。
5. **部署前必须索取服务器完整哈希基线。**

---

## 十二、本次工作线已完成的其它内容（独立于一致性审核）

| 内容 | 状态 |
|---|---|
| 答题卡题目 `condition` 字段校验 | 已实现，6 项测试通过 |
| `expression.ts` 导出 `evaluateCondition` | 已实现，5 项 TS 测试通过 |
| `answer_sheet_render` JSON 缓存模块 | 已实现（读写封装），**尚未接入 worker/路由** |
| 答题卡条件出题的 worker + 路由 + 提交校验 | **未做**，需三方联动改动且无法本地验证 |

---

## 十三、2026-12-11 接续进展（本地）

> 本节以下描述的是本地恢复修复当时的状态。此后用户已确认无可比放行、未完成 reviewing 重试、跨教师后台用途授权、学生可确认当前值、新旧候选并存及命中任一合格候选不重复退回；完整规则见[一体化设计](memory-agent-unified-consistency-design-2026-12-11.md)。该设计尚待评审，未据此修改产品运行行为，下文“待定”不再代表业务问题未讨论。

本轮按交接建议先完成可观测性与本地执行契约恢复，未连接服务器、未部署、未调用真实模型：

- 修复 memory_consistency.project() 缺失 (task, fields, complete) 返回值；恢复原有字段数、记忆覆盖和请求字节预算判定。该缺陷会在 Node 子进程启动前导致 runner 解包失败，是当前本地树独立可确认的失败原因。
- memory_consistency_runner._run_matching() 同时排空 stdout/stderr，保留有界诊断，失败带退出码与脱敏 stderr；超时/取消先保持 reader 活跃，再 kill/reap 子进程，避免饱和管道等待；无效 JSON 不回显子进程内容。
- Node runner catch 保留错误类别和 stack frames，屏蔽 JSON 解析原文并脱敏已知 endpoint/key；worker 使用 logger.exception 保留 traceback，但继续向数据库写入现有通用错误文本。
- 对齐过期测试预期：未配置的 form 已按当前 bd83fd4 默认审核语义视为一致性审核目标。
- 新增恢复与协议回归：投影 completeness、真实项目 Node 子进程异常/输出上限/超时/取消/管道饱和/截断脱敏、worker traceback、strict decision/reference 校验；既有预填语义测试保持通过。
- 验证结果：Python 定向集成与恢复集合 66 passed, 1 warning；TypeScript 审核协议与预填集合 11 passed；warning 为既有 Starlette/httpx 弃用提示。
- 本地 bash deploy/run_dev.sh 已按项目标准启动并确认 backend 127.0.0.1:9000、frontend 127.0.0.1:6173，随后停止验证进程；没有重启线上服务。

### 仍不可标记为完成的默认审核事项

恢复执行和诊断不等于默认一致性审核已可上线。以下设计/实现仍需单独确认与实现：

1. 核对目标仍由提交字段推导（最多 8 项），尚未改为用户要求的“全局变量集合定义事实侧、提交字段作为待比对内容”；全局集合当前是同一学生、同一教师、当前已授权 OA 事实的受限投影，不包含任意私聊/私人记忆。
2. partial 覆盖或无记忆时，非空目标可能得到 inconclusive 并在 enforce 下进入 audit_error；空目标在当前实现中可能直接 step_passed。缺失信息是否通过、重试还是进入人工/学生确认，尚未定案。
3. 默认启用的 answer_sheet 与通用非 XLSX file 缺少当前提交内容的专用投影；不可把空投影的通过当作已审核。
4. Node parseDecisions 仍要求每个声明变量恰好一条决策；unresolved 可显式返回，但“允许省略并由宿主归一”为后续协议决策，当前未放宽。
5. 全局变量集合的分页/候选上限、语义拆分后的覆盖、目标标识与来源引用绑定仍需设计；private_submission() 默认开启同时影响教师隐藏/导出边界，需产品确认。

下一步必须先确认上述目标 authority、无匹配/partial 终态、支持节点类型和教师可见性，再为专用测试学生/流程实现与验证；不能因为本轮本地通过就部署真实流程。
