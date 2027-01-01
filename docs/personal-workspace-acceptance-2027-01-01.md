# 个人工作台与记忆扩展验收（2027-01-01）

接续 `same-schema-release-2027-01-01.md` 的四项工作；普通用户之间发布、接收和办理任务的业务规则保持现有设计。本批跳过手机端，不安装 ONNX。

## 本批结果与去重

| 原清单 | 本批实现及证据 | 剩余边界 |
|---|---|---|
| C01/B02 个人观察统一主体 | 观察接口、可见任务 SQL、学习分析、评估 worker、活动和时间线使用服务端统一用户及代次；覆盖两类旧凭据来源、同数字 ID、预览拒绝、撤权和代次过期。新增 `/api/workspace/observations`，旧地址作兼容。 | 不代表所有私人业务组合都已覆盖。 |
| C04/A03 桌面 | 我的记忆新增图谱/任务表现/学习表现/个人时间线入口；修复文本字段可访问名称。真实 Chromium 完成登录、填写采集、暂存、刷新恢复、正式提交、观察展示及同浏览器切换账号隔离。 | 手机、真实系统输入法及多浏览器矩阵未验收。 |
| C01/C03 MemoryAgent 扩展 | 在 111 独立空库运行真实生命周期 worker、队列、Node runner、模型、validate/commit；新增无实体、Emoji/Unicode、重复词歧义三种场景，均验证撤权拒绝。 | 使用模拟业务数据；图谱仍为 partial；上传/预填/一致性审核的所有组合及质量/负载基准未全量覆盖。 |
| C02/B03 正式企微通知 | 修复旧配对缺少规范用户仍可供规范调用方使用、重复确认未写入规范身份两处问题；插件、CLI 与 worker 定向回归通过。 | 111 当前签名 `/api/bot/me` 返回 403，原因指向账号代次变化并要求重新绑定。外置配对库有一条历史映射，缺规范用户对；本批未修改映射、未外发消息，正式业务通知实收尚未关闭。 |

## 可复核验证

- 后端个人观察与既有统计回归：42 passed，`outputs/observations-final-backend.log`。新专项覆盖两种凭据来源真实任务提交计数、学习设置、私密正文不泄露、撤权及 worker 保存围栏。
- 将本批代码覆盖到独立 Git 源码副本，保留已提交 owner/conftest，并用显式 PYTHONPATH 复核统一用户专项：4 passed，`outputs/personal-clean-canonical-final.log`；证明结果不依赖另一会话未提交的进程清理改动。首次过长临时目录触发 AF_UNIX 路径上限，改用 `/tmp` 短目录后通过，未改产品代码。
- 插件配对、CLI 和通知 worker：85 passed，`outputs/pairing-canonical-green.log`；仅既有 audioop 弃用警告。
- MemoryAgent Node 定向回归：17 passed，`outputs/memory-extension-node-tests.log`。
- 发布工具与既有发布/回退工具组合：36 passed，`outputs/personal-release-green.log`；新增故障用例先复现后通过，覆盖后端/Bot/外置配对库新写入阻止回退、目录重命名失败恢复、第二次交换失败恢复、制品篡改/缺构建来源/插件额外文件/未保留数据/路径重叠/范围变化拒绝。
- 最终前端生产构建通过，`outputs/personal-desktop-final-build.log`；保留既有大 chunk 提示。Ruff 仍有三个基线诊断（PIE804/TRY004/FLY002），本批新文件检查通过。
- 桌面脱敏原始结果：`docs/evidence/desktop-observations-2027-01-01.json`，12 个步骤通过，无页面错误和 API 5xx。流程与名单使用隔离合成夹具，填写、暂存、提交和展示通过真实浏览器执行；不把夹具建立称为 UI 发布验收。
- 真实模型扩展结果：`docs/evidence/memory-extension-matrix-2027-01-01.json`。模型调用 3 次；无实体/重复词各 0 候选，Unicode 样本 1 候选。候选为待确认建议，不代表分类质量基准。远端隔离源码 overlay 固定受保护 owner 为已提交版本，最终接口代次/前端调整不在该次 overlay 中，Memory runner 未改动。

## 发布与回退

本文件在切换前保存。运行状态以 **111 `/ai/users/huangwy/moyin-release-tools/20270101/personal-release-operation.json`** 为准，本地回读副本 `outputs/personal-release-operation-20270101.json`。不要把本文的准备步骤当作已部署证据。

发布基线为完整 `2a6710b339286cbfd9032a047a4992965ce38e1c`，目标是包含本文及本批代码的完整 Git 提交。GitHub、111 独立 Git 源码目录与运行服务按同一 SHA 核对。仅纳入 18 个已审查的产品文件，排除另一会话的 owner、conftest、AGENTS、备份及旧 D 组工具。

`deploy/personal_workspace_release.py` 默认预检；检查源码 diff、配置、依赖锁、前端全部受控输入 blob 与构建制品哈希、插件完整目录、写入者及隐私账本。复用相同锁声明的 Python/JS 环境，不复制环境、不迁移数据库。切换前停止三服务，创建新鲜冷备并回读，恢复 SQLite 副本验证 integrity/FK，再交换前端/插件目录并切换后端 override；先等后端健康，再启动 Web 和 Bot。

新鲜备份目标 `/ai/users/huangwy/moyin-backups/personal-20270101`，包含 backend runtime、AstrBot data/state、**外置 `.local/wecom-pairings` 配对库目录**、配置、旧前端及服务定义；旧前端/插件目录另行原样保留。回退只恢复代码和 override，从不覆盖运行库。启动失败后先确认写入者已停止；任何后端、Bot 或配对库新持久写入都会拒绝自动回退，停服保留现场待核对。旧源码和依赖链接目标均须保留。

## 后续按优先级

1. **P1 企微实际身份及正式收件**：由当前用户在网页为目标账号重新发绑定码、在机器人私聊绑定，再以挑战码或独立已认证管理员确认通知配对，检查订阅，最后用模拟任务触发正式 outbox→worker→企微收件。不能直接把旧配对库补成当前账号，也不使用旧直接 CLI 收件结果关闭此项。
2. **P2 MemoryAgent 质量与业务矩阵**：长文本、提供方故障真实恢复、上传/预填/一致性审核/删除恢复组合与负载测量；保留模型波动和语义索引未部署的边界。已有三种真实扩展场景与普通表单全链路不重列为待开发。
3. **用户暂缓**：手机和真实输入法验收；可选 ONNX 另按既有评估文档决定，不阻塞统一用户工作台。
