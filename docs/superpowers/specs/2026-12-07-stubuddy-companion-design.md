# StuBuddy 学生学伴统一设计

日期：2026-12-07

状态：方案 B 已本地实现，待真实学生与模型联调

## 1. 设计目标

将学生端现有的 Chat 和伙伴合并为一个 StuBuddy 学伴入口。学生在同一条对话时间线中获得普通问答、当前任务帮助、陪伴式交流和已授权的个人记忆问答。

对话可以成为 MemoryAgent 的可靠来源，但原始对话、记忆提取任务和长期记忆必须保持不同的数据层级。学生界面隐藏个人记忆依据，服务端继续保留来源校验、权限判断和恢复信息。

## 2. 改造前的状态

- 学生助手栏目目前为「通知 / Chat / 伙伴」。伙伴页面仍是占位内容。
- `AssistantChat` 在浏览器组件状态中维护对话轮次，刷新页面后聊天内容消失。
- `/api/ai/assist` 已支持学生个人记忆按需检索。回复中包含业务事实和记忆引用，前端目前显示「查看本次依据」及引用摘要。
- `student_companion` 已有单写入 JSON 状态、伙伴轮次、记忆、情绪状态和反思接口。
- AstrBot 已有企微私聊 Memory Session。该 Session 位于 AstrBot 的 `memory-sessions/chat`，由 AstrBot 负责平台消息采集和分段，Moyin 负责授权复核和后台抽取。

## 3. 方案比较

### 方案 A：只合并前端入口

Chat 和伙伴显示在同一个栏目，后端仍保留两套会话和两套来源。

优点是改动范围小。缺点是对话上下文会断裂，记忆来源无法统一，清空和删除的语义也不一致。该方案不采用。

### 方案 B：StuBuddy 统一入口，Moyin 保存独立网页会话

StuBuddy 使用一个学生活跃会话。Moyin 复用 AstrBot 会话的事件格式、无活动分段、幂等写入和来源水位，但在自己的 JSON owner 中保存 `stubuddy_chat` Session。MemoryAgent 通过统一读取适配器读取 StuBuddy 和 AstrBot 两类来源。

优点是网页身份、账号代次、新建、清空、删除和私人擦除都由 Moyin 控制，同时保留既有 Memory Session 的可靠性设计。AstrBot 的服务状态不会成为网页学伴的前置依赖。该方案为推荐方案。

### 方案 C：网页 StuBuddy 直接复用 AstrBot 的 Session 目录

网页聊天直接写入 AstrBot 的 `memory-sessions/chat`，使用 AstrBot 的 Session ID 和文件目录。

这样可以减少一套写入逻辑，但会把网页会话绑定到 AstrBot 服务、平台会话标识和 AstrBot 的生命周期。网页账号代次、教师预览、私人擦除和清空操作也会与平台消息 Session 混合。该方案不采用。

### 方案 D：保存完整永久聊天档案

所有 StuBuddy 对话永久保存，并提供历史搜索。

该方案追溯能力最强，但会扩大隐私、删除、容量和误提取风险。当前只保留有界的活跃会话和待处理来源，不建设永久无限档案。

## 4. 统一产品形态

学生助手栏目调整为以下结构。

```text
助手
├── 通知
└── StuBuddy
    ├── StuBuddy 名称和记忆采集状态
    ├── 连续对话时间线
    ├── 当前任务或通用交流的上下文提示
    ├── 新对话
    ├── 清空当前对话
    └── 输入框
```

Chat 和伙伴不再作为两个可切换栏目。StuBuddy 可以保留学伴的语气、头像和状态表达。当前任务事实、状态卡片和安全导航动作按上下文继续显示。个人记忆来源、引用编号和依据摘要不在学生界面展开。

## 5. 三层数据模型

StuBuddy 使用三层数据模型，避免把聊天记录直接当成长久记忆。

### 5.1 对话展示层

这是学生看到的连续时间线。它包含用户消息、学伴回复、业务状态卡片和安全操作入口。刷新页面时可以恢复当前活跃会话。新对话会创建新的会话标识，清空会结束当前展示会话。

### 5.2 原始来源 Session

这是 MemoryAgent 可以读取的受控来源，保存经过身份和用途授权的学生原话事件。学伴回复正文保存在活跃会话，来源 Session 只登记回复生成回执。

StuBuddy Session 使用 `stubuddy_chat` 类型，由 Moyin JSON owner 保存至 `subjects/<subject>/stubuddy/sessions/`。每段来源记录以下信息。

- 学生主体和账号代次
- StuBuddy 会话标识
- 来源用途和水位
- 分段边界以及前一段 Session
- 事件去重键和来源版本

### 5.3 长期记忆层

MemoryAgent 从有界来源 Session 中提取候选记忆。候选默认进入 `proposed` 状态，只有现有确认或授权流程允许时才进入 `active`。长期记忆拥有独立版本、有效期、用途授权和来源引用。

清空对话只影响当前对话展示和未处理原始来源。已经确认的长期记忆继续由现有记忆删除和更正入口管理。

## 6. AstrBot Session 逻辑的复用边界

### 可以复用

- Session 元数据和事件封装方式
- 用户消息与助手回复的事件类型
- 30 分钟无活动切分新的 episode
- `previousEpisodeId` 连接相邻 episode
- 以来源消息、请求编号和会话标识实现幂等写入
- `accountGeneration`、`bindingGeneration` 和 `allowedUses` 的授权字段
- 水位、来源版本和事件撤回检查

### 保持独立

- StuBuddy 的存储根和 JSON owner
- 网页学生账号、Cookie、账号代次和教师预览拒绝
- StuBuddy 的新建、清空、删除和私人擦除
- Web 会话 ID 与 AstrBot 的 UMO、企微平台 Session ID
- 网页对话的生命周期和服务恢复

Moyin 通过统一 Session reader 消费 `stubuddy_chat` 和 `astrbot_chat`。两类来源可以共用 MemoryAgent 的读取、授权和水位校验，不共用物理目录，也不把一种 Session 的 ID 当成另一种 Session 的身份凭据。

## 7. 事件写入合同

### Session 元数据

```json
{
  "sessionType": "stubuddy_chat",
  "subject": {"userId": "student-opaque-id", "accountGeneration": "generation"},
  "chat": {
    "boundary": "initial",
    "boundaryAt": "2026-12-07T04:00:00Z",
    "previousEpisodeId": null
  },
  "allowedUses": ["memory_extraction"]
}
```

### 用户消息事件

```json
{
  "eventType": "chat.user_message",
  "sourceRef": {
    "conversationId": "stubuddy-conversation-id",
    "requestId": "request-id",
    "turnId": "turn-id"
  },
  "payload": {"text": "学生原话"},
  "occurredAt": "2026-12-07T04:01:00Z"
}
```

### 学伴回复事件

```json
{
  "eventType": "chat.assistant_reply",
  "sourceRef": {"turnId": "turn-id"},
  "payload": {"replyToEventId": "user-event-id", "deliveryStatus": "generated"}
}
```

MemoryAgent 读取学生原话事件，候选记忆的证据引用指向这些事件。

## 8. 记忆提取流程

```text
学生发送 StuBuddy 消息
  ↓
Moyin 重新验证学生身份和账号代次
  ↓
写入 stubuddy_chat 用户事件，使用 requestId/turnId 去重
  ↓
生成学伴回复并写入 assistant_reply 事件
  ↓
新对话、连续 30 分钟无活动或满 32 轮时关闭该段，由后台扫描创建提取任务
  ↓
MemoryAgent 读取仍有效的用户事件
  ↓
生成 proposed 记忆和原话证据
  ↓
通过既有确认或授权流程后变为 active
```

提取任务不阻塞学生当前回答。模型不可用、来源版本变化或作业中断时，保留未处理来源并安全重试。相同来源重复提交时返回已有结果，不创建重复记忆。

活跃会话最多保留最近 24 轮。每名学生最多保存 64 段来源，达到上限时仍可继续对话。网页使用 Moyin 学生身份，无需先绑定企微。来源随对话在 JSON owner 内原子落盘，每次 StuBuddy 抽取只读取该次封存的来源段。

## 9. 权限与隐私

- 只有正常学生登录态可以创建 StuBuddy 来源 Session。
- 教师学生预览不能创建或读取该学生的 StuBuddy 记忆来源。
- 记忆采集默认开启，学生可关闭。关闭时撤销所有网页未确认来源和在途作业。关闭个人化期间暂停网页采集与个人记忆召回。
- 敏感消息和不适合记忆的内容按现有 companion 过滤规则处理。
- 对话来源使用 `memory_extraction` 用途时，不自动获得 `student_assistant` 读取用途。
- 学生清空对话时删除该对话的未确认来源，撤销候选与在途作业。已确认记忆所需的原始证据单独保留，禁止再抽取。
- 学生账号删除或私人擦除时，删除 StuBuddy 来源 Session、待处理作业、反思回执和可重建的原始副本。
- 前端不显示依据入口、引用摘要、记忆编号、Session ID、来源路径或账号代次。
- 后端继续保存来源版本和引用校验，以阻止撤回、过期、跨账号和旧绑定内容进入新回答。

## 10. 失败恢复与一致性

- 写入使用单一 JSON owner，避免浏览器和 AstrBot 同时修改同一份 StuBuddy 来源。
- `requestId`、`conversationId` 和 `turnId` 共同构成网页来源的幂等边界。
- Session 发现和提取任务只保存来源引用、水位、租约和恢复句柄，不在队列中复制整段正文。
- Worker 重启后优先恢复未完成作业，不重新生成不同的 operationId。
- 应用回退只回退代码，不回退业务 JSON、长期记忆或已确认的删除记录。
- 读取时再次检查学生主体、账号代次、用途和来源版本。企微来源同时校验绑定代次。

## 11. 不在本次范围

- 教师端 StuBuddy
- 永久聊天档案和历史搜索
- 把所有聊天自动变成 active 记忆
- 直接把网页 Session 写入 AstrBot 的 `memory-sessions/chat`
- 把企微 Session、流程 Session 和 StuBuddy Session 合并成同一个 ID
- 修改流程提交、审核、填表和通知业务
- 在学生界面恢复依据展示

## 12. 验收标准

- 学生端只显示「通知」和「StuBuddy」，不再出现独立 Chat 与伙伴栏目。
- StuBuddy 可以完成通用问答、当前任务问答和个人记忆问答。
- 刷新页面可以恢复当前活跃会话。新对话和清空会创建或结束明确的会话边界。
- StuBuddy 来源 Session 与 AstrBot 企微 Session 使用统一读取合同，但物理存储、身份边界和生命周期独立。
- 同一个 requestId 或 turnId 重试不会产生重复来源或重复记忆。
- 学生界面不显示依据入口、引用摘要和个人记忆来源展开内容。
- 后端仍能拒绝未授权、失效、撤回、跨账号或来源版本变化的记忆。
- 对话清空不会删除已经确认的长期记忆。
- Worker 重启、模型失败和回退操作不会破坏原始来源、长期记忆和删除墓碑。
- 教师端和既有流程业务保持原有行为。
