# r9 发布保障完成记录（2026-12-31）

三项发布保障已完成，r9 已于 2026-12-31 11:52—11:53（服务器时间）完成受控切换。固定最终业务提交的迁移/恢复预演、隔离依赖、现场冷备和切换后验收均通过。

业务 SHA 固定为 `e761ed8631ea5fcccfea97afb08125895fc63dee`；r9 包 SHA-256 为 `aff41e98fc46ebf09423b7e28d21a625afdec7672e3a5cdbb8466a1efd8a17a6`。本轮维护工具单独提交，不重打业务包，不混入另一会话的 owner/conftest 修改。

| 保障 | 已实际完成的工作 | 结果 |
| --- | --- | --- |
| 最终版本迁移 | 最终 Git 源码、新锁定环境、真实旧数据副本；初始化两次、canonical apply/verify、业务摘要、隐私账本、HTTP 无 lifespan 检查 | 通过 |
| 恢复与回退 | 从真实冷备恢复旧代码、旧库、JSON 与配置，旧代码初始化及健康接口；副本注入新增业务写入和删除 | 恢复通过；两类新写入均阻止盲目回退 |
| 依赖与工具 | 新后端独立 venv 按 uv.lock 安装、uv sync --check、pip check；JS npm ci/npm ls；AstrBot 4.29.3/httpx 0.28.1；完整新配置校验；旁路 prepare 实跑 | 通过；旧环境未修改 |
| 停写冷备 | Web、AstrBot、后端及 owner 全部停止，独占 writer lock；逐文件摘要、归档回读、含 WAL 的 SQLite 检查 | 2,345 个文件，完整性 ok，恢复原服务 |
| 服务恢复 | 三项服务 active，8000 与 18080 两处 /api/health 均 200；Web 根 200 | 正式切换停写约 58.59 秒 |
| 工具故障校验 | WAL-only 数据、篡改/越界/链接拒绝、额外写入者拒绝、停服异常恢复、部分替换失败、启动失败恢复、新写入/删除围栏、回退状态来源校验 | 16 passed |

冷备恢复后，35 个流程、31 个发布版本、31 个名单条目、31 个实例、64 个节点实例、26 个提交、16 个流程附件、5 个接收文件及两个历史凭据来源账号的既有业务摘要均保持一致；外键错误 0。两份隐私账本原有 subjects 条目保持。空的一致性确认表仅证明空表迁移兼容，不能作为真实记忆任务证据；MemoryAgent 已有真实来源闭环记录仍按主跟进表追踪。

新后端使用 httpx 0.27.2，与插件宿主的 httpx 0.28.1 分环境保留。新环境中 ORT 1.20.1 由文档解析依赖传递安装，旧环境仍是 ORT 1.31.1；**没有下载或批准项目 ONNX 模型**。语义检索维持已决定的 `partial + deterministic`。

## 已保留的材料

以下均在 111，业务数据和配置备份目录 0700、归档/报告 0600：

- 最终 Git 发布目录：`/ai/users/huangwy/moyin-releases/e761ed8631ea5fcccfea97afb08125895fc63dee`。
- 核心冷备：`/ai/users/huangwy/moyin-backups/r9-cold-20261231/backup.tar.gz`，SHA-256 `43c5d359e56054aa392c93870b347d2368c1b1b834b5851e66458adec3bc0930`；同目录 manifest 保存精确允许清单、权限和摘要。
- 冷备包含旧后端代码/脚本/runtime、storage/本地附件、JSON owner、两份删除账本、`.env`、插件与 AstrBot data、前端静态资源、Nginx 配置、三份 systemd 定义。现有 Python/Node/JS 环境在原位置保留，不覆盖降级。云端 OSS 对象未另行下载，保留本地引用及元数据；本轮未修改云端对象。
- AstrBot 实际代码位于独立 `AstrBot-source-bf95022e9`，已另做稳定摘要备份并逐文件恢复校验，2,185 个文件。制品在冷备目录下 `host-source-supplement/host-source.tar.gz`，摘要 `ae307a588b42c8586ff5a6e3fff300d508fbb3846992a0a9fd920cf72a493911`。这一步没有再次停服；后续工具冷备也自动纳入此类源码目录。
- 新版迁移副本：`/ai/users/huangwy/moyin-r9-final-check`。
- 旧版恢复及围栏副本：`/ai/users/huangwy/moyin-r9-rollback-check`。里面的合成探针只用于验证拒绝回退，不能作为正式恢复源。
- 完整旁路准备：`/ai/users/huangwy/moyin-r9-transition-check`；包括已迁移数据、校验过的前端、插件及私有 release.env，**未应用到运行服务**。
- 工具与脱敏汇总：`/ai/users/huangwy/moyin-release-tools/20261231`。本地证据见 [r9-release-safeguards-2026-12-31.json](evidence/r9-release-safeguards-2026-12-31.json)。

最终核验时磁盘可用约 15.31 GiB、内存可用约 58.88 GiB。没有清理旧版本、环境、备份或其他会话文件。

## 升级与回退命令

以下是本次使用并保留的切换命令记录。计划文件和现场工作目录仍在服务器，不能重复执行 `switch --execute`。

```bash
cd /ai/users/huangwy/moyin-release-tools/20261231
PYTHON=/ai/users/huangwy/moyin/envs/moyin-backend/bin/python

# 只读核对完整 SHA、包摘要、源码与线上替换前基线。
"$PYTHON" -B r9_transition.py preflight --plan r9-upgrade-plan.json

# 只显示计划，不停服。
"$PYTHON" -B r9_transition.py switch --plan r9-upgrade-plan.json

# 正式切换：本次已执行完成。
systemd-run --user --unit=moyin-r9-upgrade \
  --property=Type=exec \
  --working-directory=/ai/users/huangwy/moyin-release-tools/20261231 \
  "$PYTHON" -B /ai/users/huangwy/moyin-release-tools/20261231/r9_transition.py \
  switch --plan /ai/users/huangwy/moyin-release-tools/20261231/r9-upgrade-plan.json --execute
```

切换工具会在停服前重新核对依赖，停服后**重新备份当时的数据**，恢复到新的 runtime 后迁移和对账，验证完整配置，再切换后端 drop-in、前端和插件。旧后端目录和旧库保留。最终 Git 发布目录没有三个已退役的 MemoryAgent 根入口，避免旧 `.js` 抢先加载；旧目录无需删除入口。

无新增数据时可执行下列带围栏的回退。工具同时检查新后端 storage、两份删除账本及 AstrBot data，不只比较 SQLite：

```bash
"$PYTHON" -B r9_transition.py rollback \
  --plan r9-upgrade-plan.json \
  --state /ai/users/huangwy/moyin-r9-live-transition.json

# 实际回退必须显式 --execute。
"$PYTHON" -B r9_transition.py rollback \
  --plan r9-upgrade-plan.json \
  --state /ai/users/huangwy/moyin-r9-live-transition.json --execute
```

替换过程失败会恢复旧布局和原服务；新服务启动失败时先停止新服务，无新增数据才自动恢复旧布局。**如果启动 worker 或用户操作已经产生任何持久写入，可能会拒绝自动回退**；失败启动会停在 `data-review-required-services-stopped`，保留新旧数据，需审查后恢复，不能强行覆盖旧库。这是保护新增业务及删除事实的边界，不是已经完成迁移后写入的无损降级。

切换后已启动新版 lifespan/worker，完成迁移摘要、健康接口、匿名权限边界、前端、插件加载核验。AstrBot 4.29.3 加载 `astrbot_plugin_moyin` 0.17.2；企业微信长连接已建立。主动通知使用的独立 `wecom-cli` 仍未通过授权/会话预检，因此通知 Worker 没有领取投递任务，私聊命令继续可用；这需要后续完成 CLI 授权后重载插件。未发送真实企微测试消息，正式管理员登录、文件上传和群发布仍需业务人员使用真实账号验收。

切换后运行写入已改变新版 runtime 和 AstrBot data 的回退指纹，工具现在会拒绝直接回退旧库。这是预期的数据保护行为；如需回退，应先停止写入、核对新增事件/通知/删除记录，再按审查结果处理。原旧库和现场冷备仍保留。

切换后脱敏证据见 [r9-post-upgrade-2026-12-31.json](evidence/r9-post-upgrade-2026-12-31.json)。
