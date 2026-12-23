# 学生评估 P0/P1：服务器更新与实测（2026-11-12）

> 结构预检续作：服务器回传的 37 表/31 索引与本地差异仅为 `flows` 列排列及索引物理列编号，字段、默认值、CHECK、外键与索引语义一致。已准备独立修正版 `deploy_assessment_reviewed.py`，只增加精确服务器指纹 `47099aefc6bf3c13f0f51b7087abdabe46c55d430d9b3d0901beb896acdea6fc`；原 tar 不变。当前继续部署请使用 [修正版完整命令](../../outputs/student-assessment-20261112/README-reviewed-schema.md)，不再运行旧部署器。更新后 `--verify`/`--rollback` 同样使用修正版。

## 结论和上线范围

可以准备受控上线，但还不能把本地实现认定为服务器业务已经验收。

- 功能提交为 `b993819`，实际部署版本为其后继 `06d41a0`，包含 P0、P1 和两处本次审查修复。
- 学生入口在学生账号页 `/student`，展示任务表现、情绪观察、学习表现分析、个人时间线。
- 本轮验收四部分展示、本人任务事实和学习分析；个人学习评估默认关闭，由学生本人在网页开启。情绪模型保持 `candidate`，情绪不可开启，训练授权固定关闭。
- 不上传模型、不安装 ONNX/tokenizers 等可选依赖、不拟合或发布模型。情绪区显示未开放是本轮正确结果。
- 服务器此前已通过教师直接配对及两条发布通知真实收件。保持唯一 AstrBot、已有配对、订阅、CLI 和 Worker=true；更新时短暂停现有服务，再恢复同一服务。
- SQLite 保持 37 表、68 对象。不覆盖 `.env`、storage、插件 data/config、配对库和隐私删除账本；按此前要求跳过业务数据备份，仅保留源码回退副本。

## 本次审查修复和验证证据

1. 任务表现成绩只展示当前有效必需节点，排除跳过分支、重置前和取消/失效提交。
2. 主动通知归档复用 CLI 原有身份查询，保留原 80 秒总边界及订阅/绑定核验；归档异常不改变投递成功结果，避免由归档失败触发重复重试。

已完成：173 个 Python 文件 AST/TOML 检查、前端 TypeScript/Vite 生产构建；合成分支成绩、无效提交、归档故障与旧绑定拒发检查通过；本地统一入口重启后后端健康、前端 HTTP 200、匿名观察接口 401。更新器离线验证了已知基线、未知版本拒绝、替换中断恢复、正常应用/重复应用跳过、无 owner 回退和损坏回退副本拒绝。使用项目 Node 24.18.0/npm 11.16.0。Vite 仍提示主包较大，本次不做额外拆包。

服务器实际更新、新旧进程切换和部署后运行检查已于 2026-11-12 通过。尚未完成：学生浏览器交互、学生 A/B 与教师隔离、真实任务统计、关闭授权与删除恢复、容量和真实平台归档验收。不能据健康检查推断这些业务均通过。

## 第一步：本机 PowerShell 上传

SSH 仍采用你在终端执行的方式。无需向聊天提供密码。

```powershell
scp "D:\Develop\Project\MoyinBot\outputs\student-assessment-20261112\moyin-student-assessment-20261112-06d41a0.tar.gz" "D:\Develop\Project\MoyinBot\outputs\student-assessment-20261112\moyin-student-assessment-20261112-06d41a0.tar.gz.sha256" "huangwy@111.14.140.133:~/moyin-private-config/"
```

## 第二步：服务器仅检查，不更新、不停服务

```bash
(
  set -euo pipefail
  cd "$HOME/moyin-private-config"
  tr -d '\r' < moyin-student-assessment-20261112-06d41a0.tar.gz.sha256 | sha256sum -c -
  MOYIN_ASSESS_DIR="$HOME/moyin-private-config/student-assessment-20261112-06d41a0"
  test ! -L "$MOYIN_ASSESS_DIR"
  install -d -m 700 "$MOYIN_ASSESS_DIR"
  tar -xzf moyin-student-assessment-20261112-06d41a0.tar.gz -C "$MOYIN_ASSESS_DIR" --no-same-owner
  PYTHONNOUSERSITE=1 "$HOME/moyin/envs/moyin-backend/bin/python" -B \
    "$MOYIN_ASSESS_DIR/deploy_assessment_reviewed.py" --root "$HOME/moyin" --check
)
```

预期 `SOURCE_HASHES_OK`、`SQLITE_SCHEMA_OK=37_TABLES_68_OBJECTS`、`JSON_FAILED=False`、`WORKER_ENABLED=True`、`TEST_STUDENT_FOUND=True`，最后 `MODE=CHECK; FILES_CHANGED=0`。首次部署预计替换 39 个源码/插件文件和 5 个前端文件，共 44 个；已存在的同哈希资源会跳过。另核对 163 个源码依赖和 160 个既有前端资源。压缩包约 0.84 MiB，不重复上传原字体资源。

检查会逐文件核对原 11/10 服务器包加 11/11 直接配对更新的基线；前端会核对现有 Nginx root 和旧 index。若出现 unknown server version/dependency differs/schema differs，停止并把输出发回，不能强制覆盖。它不会重新绑定学生或发送测试消息。

## 第三步：检查通过后应用

此步会短暂停止网页、AstrBot 和后端。正常 Worker 恢复后仍按原有订阅处理业务通知；脚本本身不发布任务、不生成测试通知。

```bash
PYTHONNOUSERSITE=1 "$HOME/moyin/envs/moyin-backend/bin/python" -B \
  "$HOME/moyin-private-config/student-assessment-20261112-06d41a0/deploy_assessment_reviewed.py" \
  --root "$HOME/moyin" --apply
```

脚本顺序：只读预检 → 保存旧源码 → 停原三服务 → 认证 IPC 关闭旧 JSON owner 并确认 PID 退出 → 原子替换后端/插件和前端（最后切 index）→ 启后端 → 新解释器检查新 owner/新模块、序号不回退、SQL 结构和配置未变 → 启原 AstrBot/网页 → HTTP 检查。

保留旧前端哈希资源，避免旧页面标签加载资源 404。不会新建 AstrBot 实例。不会复制、恢复或清空业务 JSON/SQLite。更新成功看：

```text
PREVIOUS_JSON_OWNER_STOPPED
ASSESSMENT_VERIFY_OK; COMMIT=06d41a04d1a8e631b05b2972dab3fb2b355e8182
MODEL_STATUS=candidate; TRAINING_ALLOWED=False; ANONYMOUS_OBSERVATIONS=401
DEPLOYMENT_APPLIED; CONFIG_CHANGED=0; DATA_BACKUPS=0; TEST_MESSAGES_SENT=0
```

`TEST_STUDENT_AGGREGATES` 仅输出固定学号 202408764315 的开关、事件计数与覆盖状态，不输出聊天原文、身份令牌或内部平台 ID。初次计数可能还在后台对账，不能据零计数认定历史聊天已归档。

可重复执行的更新后只读检查：

```bash
PYTHONNOUSERSITE=1 "$HOME/moyin/envs/moyin-backend/bin/python" -B \
  "$HOME/moyin-private-config/student-assessment-20261112-06d41a0/deploy_assessment_reviewed.py" \
  --root "$HOME/moyin" --verify
```

## 第四步：实际学生业务验收

沿用你现在能登录的墨印网址，学生账号页是该网址加 `/student`。不要把未确认的公网连通性当作新功能问题。

| 顺序 | 操作 | 通过标准 |
|---|---|---|
| A1 | 学号 202408764315 本人登录学生网页，打开账号页并硬刷新 | 出现四部分；无聊天原文、记忆、反思或内部证据 |
| A2 | 首次读取，暂不开启个人学习评估 | 学习分析显示未开启；情绪未开放；训练不启用 |
| A3 | 学生本人勾选“开启个人学习评估”，刷新 | 设置保持；学习分析返回本人记录，有数据按数据展示，无适用题型可为空 |
| A4 | 对照“使用须知”“test1”等当前可见流程及实际提交 | 任务名、节点进度、提交覆盖与成绩和原作业页一致；累计提交/通过率是累计口径，学习分析仅近30天最近至多300条有效提交，两者不强求计数一致 |
| A5 | 已有受控答题任务提交并得到可见评分后刷新 | 学习分类显示得分/满分；无标准答案或内部审核报告泄出；无可靠知识映射时掌握概率为空 |
| A6 | 查看时间线及“查看更多” | 只有本人任务事件；无私聊；翻页不重复、不混入其他学生 |
| A7 | 学生本人关闭个人学习评估，再刷新/重新登录 | 开关保持关闭，学习分析撤下、情绪关闭，不返回旧推断；任务表现仍可看 |
| A8 | 在本人已绑定机器人私聊发送一条不含敏感内容的测试话并正常收到回复；随后运行 --verify | 业务正常；后台事件计数可增加，页面时间线仍不显示私聊；计数只能证明摄取链路，不证明所有阶段完整或情绪准确 |

不需要重新 `/moyin bind`、重新 CLI 配对、重发此前两条通知或重置 Outbox。若为 A5 另建任务，限测试学生且不设截止；发布可能按既有 Worker 产生真实通知，待需要时单独验证。

浏览器控制台可运行包内 `browser-check.js`（本地同目录也有），输出结构、状态和计数；不打印成绩或私聊。该字段扫描只是冒烟检查，不能替代隔离验收。

## 第五步：权限和退出验收（正式扩大使用前）

1. 未登录窗口访问 `/api/student/observations` 和 `/api/student/observations/timeline`：均 401。
2. 单独浏览器配置/无痕窗口仅登录教师（包括超管），不得残留学生 Cookie，再访问同接口：应 401，无本人学生评估内容。教师完整备份下载因含私聊已被拒绝；本机运维入口保留。
3. 使用第二名普通测试学生 B 的独立会话。B 看不到 A 的流程成绩、时间线或个人偏好；附加 `accountId=A` 不能切换主体。学生 B 未准备时，此项只能记待验收，不能伪称已通过。
4. A 关闭授权后新请求不返回旧学习推断；原页面已显示内容须刷新。使用受控测试账号另验私有资料删除、账号删除/重建和旧副本重放，不能对当前真实学生直接做破坏性验收。
5. 删除/恢复与容量验收前，不把本轮四块页面试点宣布为 P0/P1 全量通过。最新 `extension-deletions.json` 和 `cognitive-privacy-erasures.json` 不能被旧备份覆盖。

## 失败处理与源码回退

任何 STOP 都先保留输出；不要重复发送消息、改数据库/JSON、删除存储目录或强行再次 apply。脚本会输出 `CODE_ROLLBACK_DIRECTORY=...`。预检失败不会停服务；停机后的失败可能保持服务停止，不能据旧页面缓存判断版本。

若全部替换完成但启动/验证失败，需要回退时，使用输出的精确源码副本目录：

```bash
# 将下行的路径替换为本次输出的 CODE_ROLLBACK_DIRECTORY，勿用旧的直接配对副本。
MOYIN_CODE_ROLLBACK_DIR='/ai/users/huangwy/moyin/backups/student-assessment-code-实际时间-实际标识'
systemctl --user stop moyin-web.service astrbot.service moyin-backend.service
PYTHONNOUSERSITE=1 "$HOME/moyin/envs/moyin-backend/bin/python" -B \
  "$HOME/moyin-private-config/student-assessment-20261112-06d41a0/deploy_assessment_reviewed.py" \
  --root "$HOME/moyin" --rollback "$MOYIN_CODE_ROLLBACK_DIR"
```

只在明确返回 `CODE_ROLLBACK_OK` 后再启动后端、核对健康和 JSON 状态，最后启动原 AstrBot/网页。回退只还原源码/index，保留新状态、两份删除账本及新哈希资源。回退前验证原副本及当前目标哈希；发现并发改动或副本损坏会拒绝覆盖。文件替换中途异常会自动恢复本次已替换文件；这种情况不盲目再运行全量 rollback，先核对输出。

## 当前状态记录

- 2026-11-12 实际部署通过：修正版 check44 成功，原服务及旧 JSON owner 停止后应用成功；版本 `06d41a0`，新 owner PID3159803/seq23985→23986/failed=false，原三服务、后端、Nginx 新 index/资源、匿名接口401及前后schema不变检查通过。最终 `DEPLOYMENT_APPLIED; CONFIG_CHANGED=0; DATA_BACKUPS=0; TEST_MESSAGES_SENT=0`；源码副本 `/ai/users/huangwy/moyin/backups/student-assessment-code-20261112T094459-1d50dbf6`。
- 固定学生当前个人评估/情绪/训练 false，偏好 version0；已摄取任务审计6、名单快照3，coverage=partial、保留365天。此结果不证明历史私聊已完整归档，部署工具也未主动发送测试消息。Worker 配置保持 true。
- 入口更正：实际学生首页为 `/student`，学生登录为 `/login`。此前写的 `/student/account` 不是应用路由；Nginx fallback 返回 index 不能证明浏览器路由正确。无需重新 apply 或重启，下一步仅开展学生浏览器实测。

- 2026-11-12 结构对照复核：服务器 SQLite 3.54.1、quick_check=ok、外键错误0；无缺/多对象，只有 `flows` 及两个索引物理顺序差异。空库复现两个精确指纹、默认值差异的未知结构仍拒绝；修正版已准备并校验。服务器继续上传、check/apply 与业务实测尚待回传。

- 2026-11-12 实际预检：归档校验通过，更新器因 `SQLite schema differs` 停止；尚未应用更新或停服务。已准备独立 `outputs/student-assessment-20261112/diagnose-sqlite-schema.py`，先对比服务器与本地历史库的列、外键、索引和原始 DDL，不直接跳过检查或替换哈希。此诊断脚本不在原压缩包中，需要单独上传；原包不变。

- 本地审查、两处修复、静态检查、合成检查、生产构建及本地健康验证：已完成。
- 服务器上传、check/apply 与运行核验：已完成。学生浏览器、教师/第二学生隔离及真实数据对照：待验收。
- 情绪准确性、人格、无事件主动关心不属于本次已验收结论；本轮不自动开放模型。
