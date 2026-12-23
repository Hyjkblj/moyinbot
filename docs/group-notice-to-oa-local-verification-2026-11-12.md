# 企业微信群通知与文件自动 OA：本地业务链路验证

日期：2026-11-12（Asia/Shanghai）。源码基线：墨印 `4adb69d`，AstrBot `bf95022e9`。

## 1. 验证结论

**本地全链路未通过，目前不具备把“群通知＋文件自动创建 OA、定时提醒、发布者仅看汇总”交给服务器整体验收的条件。**

现有 OA 子链路可以复用；这次已用同一份合成 DOCX、同一个 OA 流程、两个合成学生连续验证到填写、执行进度和 JSON Outbox。群文件接入、群任务后台编排、任务级提醒、发布者受限汇总及任务反馈仍存在未实现部分，不能靠换到服务器测试来补齐。

本轮只验证和保存证据，没有修改产品源码、数据库结构、业务数据、运行配置或服务；没有连接服务器、调用真实 OSS/模型或发送消息。临时数据库与 JSON 状态写在独立 D 盘 sandbox，未使用真实业务库。没有继续读取群聊或打开群内业务文件。

## 2. 链路逐段判断

| 环节 | 本地观察 | 判断 |
| --- | --- | --- |
| 企业微信群/发送者识别 | 群类型、群 ID、发送人和原始 payload 能保留 | 已有基础能力 |
| HTTP 文件回调 | 合成 `file` 入队 0；对照 `text` 入队 1 | 阻断：文件被过滤 |
| 长连接文件回调 | `file` 入队 1，转换后只有 `Plain("[file消息]")`；混合消息中的文件也未成为附件 | 阻断：无 File、下载、解密和文件字节 |
| 群通知触发墨印 | 个人自然语言入口拒绝群聊，独立群任务处理器、授权群/发布者及材料关联未实现 | 阻断；原个人业务私聊门禁应保留 |
| 文档解析及 OA 草稿 | 合成 DOCX 的标题、正文、表格解析；固定模型输出校验、幂等保存、审核、名单、发布通过 | 原有子链路可复用 |
| 无网页后台生成 | 现有前端循环逐阶段调用，关闭网页停止后续分析 | 阻断：后台编排、恢复及群来源调用缺失 |
| 学生填写 | 学生甲经真实本地 ASGI 登录、进入同一生成流程并提交完成；重复提交不重复保存 | 合成样例通过 |
| 学生隔离 | 学生乙读取/提交甲的实例均 404；学生不可访问教师进度 | 本次路径通过 |
| 执行统计基础 | 名单分母 2；甲完成，乙从未进入仍计入结果 | 已有基础能力，但响应为个人明细 |
| 发布与截止通知 | 两学生各 1 条发布 Outbox；截止扫描只给已进入的甲生成提醒，重复扫描新增 0 | 原有事件可复用，未进入者定时提醒缺失 |
| Worker/CLI 传输 | 本地模拟确认回执、校验、重试、渠道隔离与单聊检查通过 | 模拟通过，不代表实际投递；现有封装不发群通知 |
| 发布者仅看统计 | 现有教师 owner 接口实际返回姓名、学号、节点、活跃时间等；没有专用受限汇总授权/API | 阻断：不能直接复用该响应 |
| 任务体验/意见 | 无独立的自愿任务反馈与聚合汇总实现 | 未实现；私人情绪或长期记忆不能代替 |

此外，适配器标准 `message_id` 是重新生成的 UUID，平台原始 ID 仅在原始 payload 中。群任务后续实现去重时必须选稳定的平台事件标识，并结合机器人、群和来源账号，不能直接依赖当前随机 ID。

## 3. 同一个 OA 流程的连续验证

不是把若干不相关模块的通过结果拼成全链路。此次单独运行连续脚本，使用同一份 DOCX 和同一 `flowId`，顺序调用真实解析/校验/存储服务，并通过 ASGI 请求执行学生和教师接口：

1. 生成包含 `DEMO-4821` 的 DOCX，读取标题、正文和表格；拒绝伪 DOCX、旧 `.doc` 格式。
2. 在内存假 OSS 中保存原文；校验 SHA-256 与受签名的证据。
3. 用固定合成模型响应执行分析、生成和候选校验。**此步骤不评估真实模型理解能力。**
4. 保存原生 OA 草稿；重复保存得到同一个流程；相同工作区内容变化冲突。
5. 未审核不能发布；失效的审核哈希被拒绝；审核通过但缺名单仍不能发布。
6. 加入两个合成学生的名单后发布；产生两个学生各一条 `published` JSON Outbox。
7. 学生甲登录、找到该流程并进入；乙保持未进入。进度结果仍包括两人。
8. 截止约 30 分钟时扫描：甲产生一条截止提醒；再次扫描新增 0；乙没有截止提醒。
9. 甲提交表单并完成；重复提交只保留一次提交。完成后扫描不新增截止提醒，旧提醒的当前有效性判断为 false。
10. 乙登录后仍可看到自己的未开始任务；读取或提交甲的实例均返回 404。
11. 学生读取教师进度被拒绝；教师登录后读取到甲完成、乙未进入的实际结果，同时确认该教师响应含个人明细。

连续脚本 **47 项断言通过**，其中包含“确认现有缺口确实存在”的断言。因此这里的 passed 是当前行为符合验证预期，**不是新业务 47 项验收全通过**。此前 23 项 OA 验证被连续脚本覆盖，不重复累计。

| 对象 | 最终状态 | 已通过节点 | 发布 Outbox | 截止提醒 |
| --- | --- | --- | --- | --- |
| 合成学生甲 | `completed` | 1/1 | 1 | 进入后生成 1；完成后失效 |
| 合成学生乙 | `not_entered`，无实例 | 0/0 | 1 | 0：确认未进入者缺口 |

连续验证只摄取和读取 Outbox，没有领取、投递或 ACK 这些实际合成事件；Worker/CLI 的投递行为另由 fake 测试覆盖，不能把两者表述为真实端到端送达。

## 4. 其他测试结果与未通过项

| 测试组 | 结果 | 说明 |
| --- | --- | --- |
| AstrBot 企微群/长连接既有测试 | 3 passed | 群 ID、HTTP 回复收尾、长连接 ACK；没有文件正文支持 |
| 墨印自然语言与命令入口 | 57 passed、2 failed | 两项初始化夹具缺少 `sequence_archive`，尚未全绿 |
| 机器人请求鉴权 | 23 passed | 签名篡改、时间窗、重放、并发 nonce、平台身份、体积限制等 |
| 通知 Worker 与企微 CLI | 39 passed、1 skipped | fake 投递；Windows 跳过 POSIX 权限位检查 |
| 旧运行时测试选择 | 5 failed | 注册夹具没有准备当前所需白名单，403，未到运行时断言 |
| 旧 Outbox 测试 | 6 failed | 夹具仍 INSERT 已迁 JSON 的 `wecom_identity_bindings` SQL 表 |

上述旧夹具失败不能直接认定产品对应功能失效，也不能忽略并宣称测试全绿。连续合成验证已绕开陈旧夹具，实际验证学生登录、填写、隔离与发布/截止事件；但没有完成旧测试的维护，不能把这些旧用例标成通过。

初始化失败的两例为 `test_wecom_preflight_failure_keeps_worker_stopped`、`test_wecom_ai_notification_worker_fails_closed`。夹具通过 `Main.__new__` 跳过正常构造器，而正常构造器会创建 `sequence_archive`。这是夹具漂移的直接证据，不据此断言正常生产初始化出错。

原先误用墨印 Python 3.11 而出现的 AstrBot 缺依赖结论已更正：此次企微、插件和 Worker 测试使用专用 AstrBot Python 3.12 环境；墨印业务和鉴权测试使用专用 Python 3.11 环境，未混装依赖。

## 5. 复现方式与证据

均通过 `deploy/run_isolated.ps1` 设置 `PYTHONNOUSERSITE=1` 和 D 盘临时/缓存目录。外部网络被阻断；Windows asyncio 内部 socketpair 不属于外部通信。临时 JSON 单写入进程已关闭，原开发服务未重启。

在工作区根目录 `D:\Develop\Project\MoyinBot` 执行入口验证：

```powershell
& .\outputs\group-oa-local-verification-20261112\run-ingress-verification.ps1 -Mode synthetic
& .\outputs\group-oa-local-verification-20261112\run-ingress-verification.ps1 -Mode adapter-tests
& .\outputs\group-oa-local-verification-20261112\run-ingress-verification.ps1 -Mode plugin-tests
```

在 `D:\Develop\Project\MoyinBot\moyin` 执行其余验证：

```powershell
& .\deploy\run_isolated.ps1 -Project moyin -PythonArguments @('-B','D:\Develop\Project\MoyinBot\outputs\group-oa-local-verification-20261112\verify_oa_pipeline_continuous.py')
& .\deploy\run_isolated.ps1 -Project moyin -PythonArguments @('-B','D:\Develop\Project\MoyinBot\.runtime\local-business-chain-20261112\root\run_auth_checks.py')
& .\deploy\run_isolated.ps1 -Project astrbot -PythonArguments @('-B','D:\Develop\Project\MoyinBot\.runtime\group-chain-downstream-20261112\run_worker_check.py')
```

证据文件：

- [连续验证脚本](../../outputs/group-oa-local-verification-20261112/verify_oa_pipeline_continuous.py)、[47 项结果及合成业务字段](../../outputs/group-oa-local-verification-20261112/oa-pipeline-continuous-result.json)。
- [入口验证说明](../../outputs/group-oa-local-verification-20261112/README-ingress-verification.md)、[入口结果记录](../../outputs/group-oa-local-verification-20261112/ingress-results-recorded.json)。入口脚本由原执行命令整理，结果文件明确标记为执行后追记。
- [鉴权测试 JUnit 结果](../../.runtime/local-business-chain-20261112/root/auth-results.xml)。
- [通知验证与旧测试失败说明](../../outputs/group-oa-local-verification-20261112/downstream-verification.md)。

验证脚本只处理合成数据。它们会在各自 sandbox 建立测试数据库与 JSON 状态，不能把脚本里的临时数据路径改成真实业务库。

## 6. 服务器实测前的必要完成项

1. **文件接入**：先依据实际企微机器人协议确认文件事件和官方取回方式；接通受控下载、必要解密、类型/大小/哈希校验及标准附件接口。合成 payload 里的字段不能当作官方协议证明。`.doc` 首版明确拒绝或要求转成 DOCX，不伪装为已支持。
2. **群任务接入**：独立于个人私聊门禁，实现指定群/发布者授权、通知材料关联、稳定事件去重，以及明确的失败/待补充状态。
3. **后台自动草稿**：复用现有阶段服务与保存接口，增加 JSON 任务编排、断点恢复和同任务幂等；经办人继续核对后发布。
4. **任务级提醒**：覆盖全部授权名单内且符合投递条件的学生，包括从未进入者；完成、撤回、退订、静默、换绑后发送前重查。首版私聊提醒与现有规划一致；群定时推送是另一个尚未实现的增量。
5. **发布者权限及反馈**：新增后端仅汇总授权和白名单响应，不返回个人明细；任务体验来自自愿反馈并执行最小人数限制，不接私人聊天或个人情绪画像。
6. **验证闭环**：补齐陈旧测试夹具；新增真正连接群来源与 OA 后台编排的本地连续用例，并验证重复回调、重启、失败恢复和仅汇总越权。全部门槛通过后再安排用户服务器实测真实回调、文件下载、OSS、模型输出与消息送达。

## 7. 代码依据

- [HTTP 消息类型分支](../../AstrBot/astrbot/core/platform/sources/wecom_ai_bot/wecomai_adapter.py#L205)、[文件转换及消息组装](../../AstrBot/astrbot/core/platform/sources/wecom_ai_bot/wecomai_adapter.py#L482)。
- [群私聊业务边界](../integrations/astrbot_plugin_moyin/main.py#L264)、[File 元数据提取](../integrations/astrbot_plugin_moyin/nl_entry.py#L181)、[有限群公开帮助](../integrations/astrbot_plugin_moyin/nl_entry.py#L305)。
- [浏览器逐阶段编排](../frontend/src/features/academic-flow/DocumentFlowImport.tsx#L101)、[单阶段服务](../backend/app/services/flow_import_workspace.py#L375)、[草稿保存](../backend/app/api/routes/flow_imports.py#L146)。
- [实例级截止扫描](../backend/app/services/notification_events.py#L186)、[教师进度个人明细](../backend/app/repositories/flow_instances.py#L1017)、[CLI 单聊限制](../integrations/astrbot_plugin_moyin/wecom_cli.py#L193)。
- [总体 Demo 规划](./group-notice-to-oa-demo-plan-2026-11-12.md)、[此前文件接入评估](./wecom-group-file-ingestion-local-review-2026-11-12.md)。
