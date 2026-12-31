# MemoryAgent r9 隔离真实数据验收（2026-12-31）

本轮使用 111 冷备恢复的隔离副本和正式 r9 代码，未写线上库。测试数据来自服务器已有已授权业务来源；所有写入只落在 `/ai/users/huangwy/moyin-memory-r9-acceptance2`。

- 统一用户 structured-form 闭环：来源读取 `ok/complete`，提交 `committed`，读取 2 次、校验 1 次、提交 1 次，模型调用 0 次（来源事件已具备结构化证据）。
- 精确回放两次均返回相同回执和记忆引用；篡改校验句柄返回 `conflict`；修改用户代次返回 `forbidden`；越权来源返回 `forbidden`。
- 记忆详情返回 2 条，证据均 `evidenceVerified=true`；详情整体为 `ambiguous/partial`，原因是当前仍未部署语义索引，不能把两条事实宣称为全局无歧义搜索完成。
- 图谱状态 `ready`，当前副本会话投影覆盖 `31` 个会话，但全局覆盖为 `partial`，候选实体 5、关系 0；符合当前 `partial + deterministic` 策略。
- 当前 r9 非结构化 fallback 真实调用 DeepSeek 10 次、读取 12 次，返回 `incomplete`，没有 validate/commit，不误报 `no_change`；失效代次和越权来源仍 `forbidden`。
- 线上库验收前后保持 `memory_fill_operations=5`、`integrity=ok`、外键错误 0；隔离副本中所有新增提交和 fallback 结果未进入线上。

脱敏证据：

- [structured commit](evidence/r9-memoryagent-actual-2026-12-31.json)
- [replay and graph](evidence/r9-memoryagent-replay-2026-12-31.json)
- [fallback model path](evidence/r9-memoryagent-fallback-2026-12-31.json)
