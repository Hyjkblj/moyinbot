# 学生聊天只读记忆接入计划

依据 [学生聊天设计](../../memory-agent-student-chat-integration-design-2026-12-06.md)，通过现有学生聊天入口按需读取本人有效记忆。

1. 在 JSON owner 增加只读查询和复核，验证主体代次、用途、有效期及证据。学生确认 MemoryAgent 候选为 active 时授予 student_assistant 用途。本人主动保存且已生效的个人记忆以保存记录作为来源。
2. 通过固定 Node TypeScript 入口运行 CoreAgent，工具仅有 `search_memories` 和 `get_memory_details`。Python 持有请求级引用与授权，Node 通过受限管道请求工具。模型结果只选择本轮读取所得的短引用。
3. 接入 `POST /api/ai/assist`，保留确定性流程回答。返回前复核所有向模型披露的记录，附带安全来源，并在前端后续请求中压缩旧的个人记忆回答。
4. 核对运行入口与协议、类型和授权失效路径。真实学生端和模型联调由用户验收。
