# r9 Release Safeguards Implementation Plan

**Goal:** 对 e761ed8631ea5fcccfea97afb08125895fc63dee 完成最终迁移/恢复预演、隔离依赖核验和配套停写冷备，交付可执行切换与回退工具，暂不切换线上业务版本。

**Architecture:** 固定 r9 业务提交与制品摘要；独立发布目录、独立虚拟环境、隔离数据预演。维护工具独立提交；不修改另一会话 owner/conftest，不覆盖或降级现有环境。

**Tech Stack:** Python 3.11、SQLite backup、authenticated JSON-owner IPC、Git、uv lock、Node 24.18、用户级 systemd。

**Spec:** docs/code-baseline-alignment-2026-12-31.md 与本轮用户授权的三项发布保障。

## Global Constraints

- 业务发布 SHA 固定 e761ed8631ea5fcccfea97afb08125895fc63dee，不把新的维护提交混充业务目标。
- 普通用户统一身份/代次；绑定不提权；私人数据和删除账本配套。
- 不部署项目 ONNX 模型；不发送企微测试消息；不在生产数据上迁移；本轮只允许为冷备短暂停写后恢复旧服务。文档解析的传递依赖在新环境安装 ORT 不等于部署模型。
- 冷备和报告权限 0700/0600，配置可入私有备份但不得打印；不足空间主动拒绝；保留旧环境和目录。
- 安装/回退工具默认 dry-run。迁移后发生新业务写入时拒绝恢复旧库；必须先校验删除账本。

## Review Focus

- 活跃 owner/额外写入者：备份前确认进程与目录锁停止，备份后摘要稳定。
- 归档越界/链接/篡改：精确允许清单、路径与 checksum 门禁。
- 迁移失败：新数据只在预演副本/待切换副本变化，旧数据与旧服务可恢复。
- 中途异常：记录阶段；原本 active 的服务必须恢复并核验健康。
- 旧 runtime 根入口：按精确摘要移入回退目录，不让旧 .js 抢先加载。

## Tasks

1. 建立维护前检查点；实现单独的发布保障工具与有意义的拒绝/恢复测试，不依赖未提交 owner helper。
2. 建立最终 SHA Git 发布目录，在新环境按 backend/uv.lock 安装；核对 JS/plugin 依赖，不更改旧环境。
3. 用真实旧库新快照在严格隔离配置内执行最终提交迁移两次、canonical apply/verify、HTTP无lifespan检查；对账业务数据及隐私账本。
4. 演练失败/回退：旧代码和旧库副本可恢复，拒绝迁移后新增写入情况下的盲目数据回滚。
5. 预检空间与写入者；短暂停三项已 active 服务及 owner，完整冷备 storage/账本/配置/插件/前端/旧代码/服务定义，并核验摘要；finally恢复旧服务。
6. 用实际冷备再做迁移/恢复验证，产出报告和切换/回退命令；提交仅本轮维护文件和文档，不推送、不切换业务版本。

## 完成证据

1—6 已执行：固定最终业务 SHA，独立锁定环境及配置校验；真实冷备迁移、旧代码恢复、写入/删除拒绝回退；冷备停写 24.18 秒后原三服务 active，双健康接口 200。工具 16 项故障校验通过。详细证据与后续命令见 `docs/r9-release-safeguards-2026-12-31.md`。

Ruling：不启动 reviewer subagent，遵守当前不委派约束；采用本轮独立逐项自审与故障注入。纯维护工具不重启本地产品服务；远端只为已授权冷备停止并恢复旧服务。归档中的 Python/Node 环境原地保留，AstrBot 独立源码另存稳定副本；不下载 OSS 对象。

Ruling：初始依赖报告用 Python 可执行文件 realpath 判断 venv 隔离，会把共享解释器的独立 venv 误判为同环境；改为子进程实际 `sys.prefix` 核对，两个前缀不同，锁定检查及 pip check 通过。
