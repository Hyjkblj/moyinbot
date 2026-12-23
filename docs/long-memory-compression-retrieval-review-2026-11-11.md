# 长期记忆、上下文压缩与检索实现审查

日期：2026-11-11。墨印本地源码基线 `b993819`，相邻 AstrBot 源码基线 `bf95022e9`。

本次仅审查源码和已有运行记录，未修改运行逻辑、数据库或配置，未运行测试、浏览器、模型推断，未读取真实学生聊天或密钥，也未重新检查服务器进程配置。因此，下文“已实现”表示存在实际调用链，不等于生产环境已开启或质量验收通过。

## 确定结论

目前实现的是：**会话内摘要/截断 + 自动抽取的个人事实记忆 + 默认关闭的可选混合检索 + 独立的完整事件归档**。

普通聊天自动形成长期记忆已经接入；会话压缩也有实际代码。但完整归档尚未接入记忆召回，默认回复使用最近记忆，并没有默认进行全历史语义搜索。可选检索还存在旧记忆覆盖、回填、清理及异常降级缺口，不能将当前版本验收为“全历史可追溯的长期记忆压缩检索系统”。

## 先列审查发现

### R1 / P1：超过最近100条的长期记忆无法参与回复召回和纠错

- 主存允许每学生1000条、约2 MB未删除/未退休的记忆，但 `list_memories` 最多返回100条，并按更新时间倒序。
- `get_companion_context` 读取最近100条，且其中包括 proposed 候选；实际 active 的覆盖范围可能更小。
- 回复侧向量召回只把命中ID与这100条形成的字典比较。第101条以后的有效事实即使向量命中，也会被丢弃，没有按ID回主存读取的路径。
- 反思模型也只看到这100条。学生纠正更早的旧事实时，模型无法定位旧ID进行 update/retire，可能创建互相矛盾的新旧记忆。

触发条件：同一学生的有效记忆/候选超过100条，问题涉及较久未更新的事实。该问题由读取与复核逻辑决定，不依赖模型准确率。

依据：[主存容量与读取](../backend/app/repositories/student_companion.py#L81)、[反思上下文](../backend/app/repositories/student_reflection.py#L128)、[召回复核](../integrations/astrbot_plugin_moyin/main.py#L611)。

建议：回复与反思分别选择候选；索引命中后按本人、ID、当前状态、有效期、账号代次读取权威记录，不把“最近100条列表”作为所有旧记忆的白名单。反思应能检索待更正事实，而不是只读最近记忆。

### R2 / P1：可选索引的清理最多处理100条，可能报告完成但留下原文

`forget_canonical` 和 `purge_scope` 都调用 `list_memories(limit=10000)`，但底层实现将 limit 硬限为100。它还先读取全索引前10000行，再按scope过滤。

触发条件：某学生索引超过100条，或索引全局数据量超过10000行。解绑/换绑清理只删除本次取得的最多100条；较旧 canonical ID 的更新清理也可能完全找不到旧索引行。重复更新可能进一步累积陈旧行。

这会产生索引副本残留和检索候选污染；**不能据此直接断言已泄漏给其他学生**，因为回复侧仍按当前学生主存复核ID，并使用主存当前内容。

依据：[适配器清理](../integrations/astrbot_plugin_moyin/third_party/persistent_memory_adapter.py#L188)、[底层列表截断](../integrations/astrbot_plugin_moyin/third_party/persistent_memory_lancedb.py#L839)。

建议：在存储查询中先限制scope，再按 canonical ID 或scope直接删除并校验剩余数量；不要通过一个有展示上限的列表接口实现完整清理。

### R3 / P1：可选索引的运行异常不能可靠降级

`recall`、`remember`、`purge_scope` 没有统一把底层异常转换为 `PersistentMemoryUnavailable`。Embedding 请求、返回格式或LanceDB访问可能直接抛出网络异常、`RuntimeError` 等。

- 回复入口只捕获 `PersistentMemoryUnavailable`。其他异常会让本次上下文装饰提前退出，后面的主存上下文注入可能未执行。
- 绑定/解绑已在后端完成后才清索引；清理异常若未被接住，会跳过后面的本地通知配对撤销和成功回复，造成动作结果不完整或提示与实际状态不一致。
- 反思已提交后的索引同步也只捕获部分异常；主存不会因此回滚，但同步失败没有可靠补偿。

依据：[适配器调用](../integrations/astrbot_plugin_moyin/third_party/persistent_memory_adapter.py#L131)、[底层异常原样抛出](../integrations/astrbot_plugin_moyin/third_party/persistent_memory_lancedb.py#L519)、[回复异常边界](../integrations/astrbot_plugin_moyin/main.py#L619)、[解绑后续步骤](../integrations/astrbot_plugin_moyin/main.py#L1243)、[同步异常边界](../integrations/astrbot_plugin_moyin/automatic_companion.py#L118)。

建议：在适配器边界统一分类异常；检索失败仍注入主存候选；绑定/解绑的必要后续步骤独立完成；清理或同步失败记录为待补偿，不能当成全部成功。

### R4 / P2：首次开启索引没有回填，失败同步没有持久重试

实际索引写入仅发生在反思成功后的 `_sync_index`，只处理此次 `changedMemories`。适配器初始化仅创建store/retriever。

触发条件：关闭索引期间已经形成记忆，后来才开启；或某次提交后Embedding/索引写入失败。只要这些事实没有再次发生修改，就没有后续索引写入机会。删除索引目录后也不会自动从主存重建。

默认主存注入仍可工作，但不能把“索引可丢弃”理解为“已实现可自动重建”。

依据：[初始化](../integrations/astrbot_plugin_moyin/third_party/persistent_memory_adapter.py#L95)、[唯一反思同步入口](../integrations/astrbot_plugin_moyin/automatic_companion.py#L99)、[按变化写入](../integrations/astrbot_plugin_moyin/automatic_companion.py#L116)。

建议：补本人范围的分页回填、主存版本/索引版本校验、持久同步任务、幂等重试与删除补偿；均可沿用现有JSON扩展状态，无需增加SQL表。

### R5 / P2：回复记忆预算采用字符硬截断，可能截掉否定和时效

默认未启用索引时，回复直接使用按更新时间排序的记忆，最终取前8条，每条 `str(item)[:240]`。这不是按当前问题选择，也不是语义压缩或token预算。自动提取允许单条内容长达500字符，因此合法记忆也可能被截断。

触发条件：重要但较旧的偏好排在第9条以后，或一条记忆的限制条件、否定、截止时间出现在240字符以后。模型可能收不到偏好，或收到不完整、改变含义的事实。

依据：[自动内容长度](../integrations/astrbot_plugin_moyin/companion_reflection.py#L132)、[回复裁切](../integrations/astrbot_plugin_moyin/main.py#L471)。

建议：为稳定偏好保留少量固定席位，其他记忆按相关性选取；按实际token预算保留完整短事实，超长事实应重新提炼或整条舍弃，保留否定和时间条件。

### R6 / P2：AstrBot压缩判定使用上一轮用量，可能漏算本轮增长

当前runner把会话已保存的 `token_usage` 传给ContextManager；计数器发现其大于0就直接返回，不再计数当前消息。本轮新增的大段输入、记忆注入或工具结果没有因此被加入该用量。

触发条件：上一轮输入较短且提供商返回非零usage，下一轮突然增加大量内容；或一次工具循环继续扩大上下文。82%阈值检查可能仍依据旧用量而跳过压缩。

OpenAI提供商另有“收到超长错误后弹出旧记录重试”的处理，但这是事后删记录，不等于提前进行LLM摘要。

依据：[runner传入旧用量](../../AstrBot/astrbot/core/agent/runners/tool_loop_agent_runner.py#L827)、[计数器提前返回](../../AstrBot/astrbot/core/agent/context/token_counter.py#L56)、[历史用量保存](../../AstrBot/astrbot/core/pipeline/process_stage/method/agent_sub_stages/internal.py#L581)、[超限后重试](../../AstrBot/astrbot/core/provider/sources/openai_source.py#L1112)。

建议：计算当前实际消息预算，或仅将旧usage用于校准估算系数，并计入新增输入、工具结果和输出预留；不能直接用旧usage代替当前请求大小。

## 实际设计与调用链

| 层 | 实际输入与处理 | 保存位置/生命周期 | 是否用于当前回复 |
| --- | --- | --- | --- |
| AstrBot会话上下文 | 当前会话历史、消息和工具结果；超限摘要或删旧轮次 | AstrBot自己的conversation history | 是，限当前会话 |
| 墨印近期反思缓冲 | 正常私聊完成后的用户文本和助手文本 | 扩展JSON；最近30天且最多100轮；单次最近24轮 | 只用于后台整理，不直接当全历史搜索库 |
| 墨印长期事实记忆 | 模型从本人原话提取事实/偏好/目标/学习事件，创建、更正、合并、退休 | 扩展JSON；support_signal默认48小时，其他自动记忆未设置统一到期时间 | 是，默认最近记忆；可选索引命中优先 |
| 可选派生索引 | 对已提交active记忆进行Embedding及全文索引 | 插件配置的LanceDB目录 | 开启后参与排序，但受R1限制 |
| P0认知序列归档 | 入站、模型、工具、发送及业务事件的可观测内容与元信息 | 扩展JSON元数据及cognitive-archive分段文件；默认365天 | 未接入长期记忆召回 |

### 1. 自动形成长期记忆

1. `on_llm_response` 只对符合条件的学生普通私聊安排后台任务。需要真实绑定学生身份；不根据昵称或模型自报认人。命令、已由自然语言业务处理的消息、工具调用响应等会跳过。
2. 插件先过滤敏感文本；每次交给反思缓冲的用户/助手文字最多各4000字符。队列最多64项、并发最多4，同一绑定串行；本轮回复无需等待。
3. 后端校验绑定及代次，保存近期turn；模型整理时只接收用户原话、已有记忆、profile/affect和待处理ID，**并未把助手文本放进反思prompt**。
4. 反思模型可独立配置，留空复用当前会话模型；单次等待最多45秒。captureHint/categoryHint只是提示，没有关键词也会调用模型。
5. 模型输出最多6个create/update/merge/retire动作；插件检查结构、逐字引用和目标ID，后端再核对本人原话、绑定代次、版本及容量，并原子提交。
6. 模型给出的confidence达到0.85时进入active，否则进入proposed；这是未经统计校准的门槛，不是85%准确率证明。proposed参与整理，但不直接注入回复。
7. 后台失败后，已经入主存的pending轮次可在学生下次聊天时再次整理；尚在插件内存队列中的任务并未持久化，重载/队列满时不能保证补提取。窗口外未处理轮次会标记丢弃。P0完整归档与这条恢复路径独立。

依据：[触发](../integrations/astrbot_plugin_moyin/main.py#L666)、[队列与裁切](../integrations/astrbot_plugin_moyin/automatic_companion.py#L32)、[整理协议](../integrations/astrbot_plugin_moyin/companion_reflection.py#L17)、[prompt](../integrations/astrbot_plugin_moyin/companion_reflection.py#L50)、[事务校验](../backend/app/repositories/student_reflection.py#L292)。

这是一种有损的事实提炼与按需合并，不是逐字压缩；当前没有小时/天/周的多级摘要树，也没有定期扫描完整归档补提取的任务。助手表达状态和互动风格是相邻能力，不能作为学生情绪/人格判定真值。

### 2. 存储的权威来源

权威记忆现在是 `backend/storage/extensions-json/` 对应的认证本机单写入者JSON状态（根目录实际随database_path变化），不是新建的SQL记忆表。subject包含学生账号ID及创建时间派生代次，避免账号ID复用直接继承旧记忆。写入采用事务及fsync日志后确认。

LanceDB只是派生副本。回复索引命中后读取主存当前内容，不直接信任索引文本，这一方向正确，但当前复核范围存在R1缺陷。

旧的 `docs/automatic-student-companion.md`、适配器注释和配置说明仍有“SQLite主库/新增三表”的历史表述，已落后于2026-11-08的JSON迁移。应以当前仓库实现和JSON存储运维文档为准，不能按旧文档再建表。

依据：[JSON主存根目录](../backend/app/core/extension_state.py#L62)、[学生代次](../backend/app/core/extension_state.py#L170)、[提交确认](../backend/app/core/extension_state.py#L400)。

### 3. 实际检索算法

默认 `persistent_memory_enabled=false`。未开启时没有按问题做语义检索或关键词检索，而是主存最近记忆注入。

开启后需要依赖包、绝对索引路径及Embedding配置；缺依赖或配置会拒绝初始化。适配器实际使用固定版本Persistent Memory的store/retriever，**没有启用整个上游插件的自动钩子和memory工具**。

实际算法：

- 当前问题先生成query向量；向量检索与LanceDB全文/BM25各取候选。全文索引不可用时降为仅向量；Embedding仍是前置，未实现Embedding失败时仅走BM25。
- 候选池默认20；双路同时命中按向量分0.7、BM25分0.3加权，单路命中使用该路分数。**不是RRF倒数排名融合**。
- 后处理包含近期增益、重要性权重、长度归一、时间衰减、噪声过滤、去重等；适配器重要性默认固定0.7，没有传入记忆confidence。
- 适配器明确 `enable_rerank=False`；不能因为上游存在rerank代码就称当前已启用。
- 上游访问强化方法存在，但适配器没有调用 `register_access`，不能称已实现基于使用次数的记忆强化。
- 回复入口请求最多3个命中ID，再前置到主存其余最近记忆前；最终仍受8条×240字符限制。
- scope由channel、adapter、account构成；严格scope查询已覆盖上游NULL/public回退。权威主存另有学生代次围栏。索引scope本身不包含账号代次，因此旧副本的彻底清理仍需R2/R4补全。
- 全文索引未显式设置中文分词，也没有中文预分词环节；源码只能证明有BM25链路，不能证明中文召回效果合格。
- 开启索引后，记忆正文和查询文本会发往配置的Embedding服务；默认指向OpenAI接口，不是默认本地向量化。
- 索引只核对向量维度，没有保存Embedding模型/服务指纹。同维度更换模型后沿用旧目录，会混用不同向量空间；应重建并校验覆盖情况。

依据：[真实适配器参数](../integrations/astrbot_plugin_moyin/third_party/persistent_memory_adapter.py#L95)、[实际检索入口](../integrations/astrbot_plugin_moyin/third_party/persistent_memory_lancedb.py#L940)、[加权融合](../integrations/astrbot_plugin_moyin/third_party/persistent_memory_lancedb.py#L1025)、[后处理](../integrations/astrbot_plugin_moyin/third_party/persistent_memory_lancedb.py#L1138)。

### 4. AstrBot会话压缩

- 当前源码的新配置默认 `llm_compress`、max_turns=-1、不额外按轮次截断，近期原文预算比例0.15，未知模型窗口兜底128000。旧配置和实际运行配置可能不同。
- 模型请求前检查上下文；使用量超过配置窗口约82%时，调用压缩模型总结旧轮次，保留最近完整轮次，最新用户请求保留原样。0.15是预算比例，不是严格保留15%条数。
- 压缩模型留空复用当前会话模型；生成摘要失败或摘要后仍过长，回退逐轮移除旧内容，至少保留最新轮。
- 摘要以一组user/assistant消息进入当前会话历史，后续继续使用和再次压缩；并不会自动转成墨印长期事实记忆，也没有原始段落检索回链。
- 正数max_turns会先截断旧轮次，再判断是否需要LLM摘要；因此可能先删掉本应总结的内容。

依据：[默认值](../../AstrBot/astrbot/core/config/agent_runner.py#L21)、[处理顺序](../../AstrBot/astrbot/core/agent/context/manager.py#L60)、[摘要生成及失败处理](../../AstrBot/astrbot/core/agent/context/compressor.py#L206)、[压缩后历史保存](../../AstrBot/astrbot/core/pipeline/process_stage/method/agent_sub_stages/internal.py#L504)。

### 5. 与完整聊天归档的关系

P0归档保留可观测聊天和meta，默认365天，既不等于模型记住全部内容，也不自动扩大24轮反思窗口。记忆、profile、affect及反思的变化会被归档，方向是“记忆变化进入认知序列”，当前没有“按问题从认知序列召回原始聊天”的反向链路。

这解释了为什么“工程上采集完整”与“机器人能回忆所有历史”可以同时不成立。归档导出接口也不能当作面向聊天的检索接口使用。

依据：[完整归档钩子](../integrations/astrbot_plugin_moyin/main.py#L181)、[记忆变化归档](../backend/app/core/extension_state.py#L141)、[保留期](../backend/app/core/config.py#L29)。

## 配置与验收状态

| 能力 | 源码状态 | 已有运行证据边界 |
| --- | --- | --- |
| 普通私聊自动提取、主存保存、查询 | 已接入，默认开启 | 2026-11-11已有用户实机回传 |
| 跨新会话沿用偏好、纠正旧偏好 | 已接入 | 已有初步实机回传；不是长期召回全面验收 |
| 混合向量/BM25检索 | 可选接入，默认关闭 | 2026-11-10最后明确服务器检查为关闭且Embedding key缺失；本轮未重新核对 |
| AstrBot会话压缩 | 内置链路存在 | 本轮未核实生产会话使用的具体策略、窗口和压缩效果 |
| 完整归档参与历史检索 | 未接入 | 不得由P0采集完成推定已实现 |
| 跨重启、两学生完整隔离、长期检索质量 | 有部分工程围栏 | 尚不能记为全项验收通过 |

## 修复与验证顺序建议

1. 先修R1的全量有效记忆按ID复核、R2的彻底清理、R3的异常降级，保证旧记忆能查、安全动作能完成。
2. 再补R4的JSON持久同步/回填，并修R5的候选选择和完整事实预算；核对R6的本轮上下文计数。
3. 在此基础上，再决定是否增加完整归档的受控事件检索和多级摘要。它们是新增能力，不应包装为现有功能已完成；不需要为此改变现有SQL结构。
4. 最小验证集应覆盖：第101条旧事实召回及纠错；首次开启索引后回填；索引写入失败后补偿；超过100条索引解绑清空；全库超过10000条仍能按学生清理；Embedding超时仍正常回复及完成解绑；240字符后否定不丢；突然长输入和大工具结果触发压缩；两学生隔离及已删除/过期记忆拒绝注入。
5. 召回质量独立统计Recall@3、误召回、矛盾记忆率、有效覆盖率和延迟，不用“回复像记得”代替验证。中文BM25、真实模型提炼和压缩保真需单独验证。

以上为后续建议，本次没有执行修复或验收，也没有启用可选索引。
