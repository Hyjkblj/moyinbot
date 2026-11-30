# Memory 工具第一阶段实施记录

日期：2026-11-29。依据 `../agent-harness-core/docs/superpowers/plans/2026-11-28-coreagent-memory-foundation-tools.md`。

## 交付

Core 提供六个按作业注册的工具：`get_session_events`、`search_sessions`、`search_memories`、`get_memory_details`、`validate_memory_patch`、`commit_memory_patch`。固定 Python 模块经本地认证 IPC 进入 `extension_state`，所有写入沿用既有 JSON 单写入者，没有新增 SQL 表或 Entity 权威主存。

`runMemoryExtractionJob` 是异步静默执行入口，使用临时 SessionStore，没有学生消息输出。结果以匹配的持久提交回执判定。取消、模型失败或结果未知时保留精确提交恢复句柄。2026-11-30 已将该入口接到 Moyin 的 owner-backed JSON durable queue 和现有 `extension_worker`；详细接入、首次启动水位和服务器更新边界见 [后台宿主设计](./superpowers/specs/2026-11-30-memory-agent-background-host.md)。

读取与写入重新检查学生、账号代次、名单、正式发布版本、绑定代次、来源水位、用途和擦除状态。证据在发放时固定 hash 和来源版本；模型看到的证据如果被编辑或撤回，不能在校验阶段换成同 ID 的新内容。Memory 正文内出现 `memoryRef` 等字段不构成授权。

变更先保存为 `proposed`。后台不能覆盖已生效 Memory；相同持久目标不能在一个补丁里更新两次；不同有效期的相同内容保留歧义。来源与 Memory revision 在提交前复核，提交回执和 Memory/Relation 在同一个 owner 事务中写入。私有擦除会清理旧校验正文和引用记录，恢复旧检查点时继续遵循独立擦除账本。

完整参数、限制和宿主调用示例见 `../agent-harness-core/docs/memory-foundation-tools.md`。

## 验证

| 验证范围 | 结果 |
| --- | --- |
| Core 全量 Vitest | 133 / 133，其中本阶段新增 58 项 |
| Core TypeScript / build | 通过 |
| Python 新增 gateway / operations / integration | 53 / 53 |
| 既有 flow Session 与 Memory 隔离用例 | 11 / 11 |
| 本轮最终 Python 合并运行 | 64 / 64 |
| Ruff E4/E7/E9/F、Git diff whitespace | 通过 |

真实集成用确定性 provider 执行 Node Core→Python `-m`→JSON owner IPC。覆盖两个学生不同内容、跨学生拒绝、撤销名单、账号墓碑、企微真实 UMO 身份、聊天擦除、丢失提交响应、owner 进程重启后按原 handle 恢复，且 Memory 与关系只新增一次。额外验证公开删除后清理未提交补丁明文；恢复旧检查点并保留独立擦除账本后，启动时再次清理同一明文。

旧 `test_student_companion.py` / `test_student_reflection.py` 扩展运行仍有 2 项失败、11 项初始化错误，涉及已废弃 SQL 表 `student_affect_state`、`wecom_identity_bindings` 和已移除迁移函数。本轮在修改前 Git `3a74821` 导出的独立源码副本复现两个失败和一个代表性初始化错误。证据：工作区 `.runtime/memory-foundation-baseline/pytest-result.txt`。不宣称全仓回归通过。

## 实施选择与限制

- `object` 输入别名归一化为 `entity`，沿用 Memory 内的 typed content；不建立新 Entity 主存。
- 校验固定完整 Memory 集合 hash，保守拒绝并发变动；代价是无关记忆变化也需要重新校验。
- 检索使用确定性匹配并标明 `partial`，尚无语义排序；不会据空结果推断全历史无相关内容。
- `continue_same_thread` 仅保存同一绑定下相邻 idle 分段的续接提案，不合并原 Session 或自动确认关系。
- 过期校验在启动和工具访问时清理；没有额外周期维护线程。成功提交后即删除校验正文。
- 保留一个低优先级边界：水位为 0 的空 Session 默认读取当前返回 `invalid_request`；等待首个事件后可读。
- 未执行真实模型、OSS、企微网络或生产部署。自动任务队列、填写、Excel 写入和审核工具仍属后续接入。

按项目统一入口执行了 `bash deploy/run_dev.sh`，因本机 9000 端口已有 `.openmotion` 管理的 API 服务而退出，提示没有停止既有进程。未接管该服务，也未验证该服务是否加载本轮 owner 命令。切换到本轮实现时需要按原开发入口重启。

Moyin 在当前分支保留实施前检查点 `3a74821`，仅提交本任务代码及本记录；没有推送。Core 目录没有 Git 元数据，源码、测试、构建产物和文档已落盘，不能把它声称为已有仓库的独立提交。
