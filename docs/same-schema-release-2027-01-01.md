# 111 增量发布与后续工作（2027-01-01）

本次用户已授权将当前完成的更新同步到 111。发布范围是 `fc12c67` 的业务修复，加后续发布工具与文档；不包含另一会话未提交的 `extension_state.py`、`conftest.py`、AGENTS 和备份，也不把旧 staging 包作为安装器。

本文件在执行切换前提交。**实际完成状态以操作报告为准**：111 `/ai/users/huangwy/moyin-release-tools/20270101/release-operation.json`，本地副本 `outputs/release-operation-20270101.json`。此前验收记录中的“未部署”是该批结束时的历史状态，不能据此替代本轮报告。

发布流程：固定完整 Git SHA→GitHub 与远端 Git 目录对齐→确认依赖锁及数据库结构无变更→停止 Web/AstrBot/后端全部写入者→新鲜冷备并回读校验、从含 WAL 副本检查 SQLite/FK→切换后端目录→恢复三服务→核验健康、运行 SHA、业务表计数和 schema、隐私账本、前端和插件基线。

- 新源码目录为 `/ai/users/huangwy/moyin-releases/<本提交 SHA>`；包含本轮业务、测试、验收与跟进文档、ONNX 再评估文档。
- runtime 数据继续使用 `/ai/users/huangwy/moyin-r9-live/runtime/backend/storage`。没有数据库迁移或旧数据恢复。
- 依赖声明、锁文件、前端和插件源码均与 r9 一致。新目录显式链接 r9 的锁定 Python venv 与 JS node_modules；不安装包、不拷贝整个环境。原目录须保留，不能单独删除。
- 新鲜备份：`/ai/users/huangwy/moyin-backups/code-20270101`；内含全部 runtime 本地数据、JSON owner/两份隐私账本、AstrBot data/state、前后端配置和服务定义，归档回读校验，并实际恢复 SQLite 副本检查 integrity/FK。OSS 对象未更改，未重新下载。
- 发布使用 `deploy/same_schema_release.py`，默认只预检，显式 `--execute` 才切换。固定 r9 baseline 与限定 runtime diff；结构/依赖/前端/插件变化必须用新的发布计划。旧 r9_transition 不重复运行。
- 失败时先停写；没有新持久写入可恢复旧后端 override 并启动。发现数据变化则停在 `data-review-required-services-stopped`，保留现场；工具从不把旧数据库盖回 runtime。成功后的旧代码目录和新鲜备份保留，但不承诺任何新写入下任意版本均可无损降级。

## 后续工作（去除重叠）

1. **P1 浏览器验收（C04/A03）**：新版本实际填写、输入法、刷新、跨页签与身份切换；采集提示消失。本轮 API/授权已验证，不能替代浏览器行为。
2. **P1 统一私人能力审计（C01/B02）**：个人观察、时间线、学习评估等其余旧 CurrentStudent/旧 FK 处理器，先按有效主体和真实数据复现再修复。不得按旧账号来源决定功能资格。
3. **P1 正式任务通知的企微末端收件（C02/B03）**：Outbox、签名 API 和真实 Worker 已验收，末端使用模拟收件器；此前 CLI 直接消息收件成功不替代正式业务通知。仅发给身份和订阅已核实的收件人，不对历史缺 canonical pair 的配对静默升级。
4. **P2 记忆质量与业务矩阵（C01/C03）**：模型实体候选数量存在波动；增加自然文本基准、失败补充恢复策略、上传/预填/一致性审核/删除恢复组合证据及负载测量。已有普通表单的完整自动链路不重做成新开发任务。
5. **可选 ONNX**：按 `onnx-minilm-reassessment-2026-12-31.md` 独立评估；当前保持 partial + deterministic，不下载或批准模型，不阻塞本次更新。

普通用户互相发布和办理任务继续保留，管理员不要求参与；绑定码不提权。未经实际证据，不把所有 C01–C06 标为关闭。
