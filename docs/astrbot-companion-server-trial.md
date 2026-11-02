# 原服务器 AstrBot 记忆、情绪表达与主动联系试验

日期：2026-11-01。用户已确认：目前只有本人使用个人微信机器人进行测试。

## 0. 微信学生绑定流程评估（先于本轮陪伴试验）

目标流程是：管理员用 AstrBot 登录二维码登录个人微信 Bot 账号，获取该微信号的“添加好友二维码”，学生扫码添加，Bot 通过好友申请，学生在 Moyin 获取绑定码后私聊 Bot 执行 `/moyin bind <绑定码>`，由 Moyin 按微信 `user_id` 完成绑定。

对当前已经部署的 AstrBot（`weixin_oc` / iLink 适配器）检查后，流程不能按上述方式闭环。阻塞点不是 Moyin 的绑定码逻辑，而是微信联系人管理能力缺失：

- 适配器调用的 `ilink/bot/get_bot_qrcode` 只生成 **Bot 登录二维码**，供管理员用手机微信登录；它不是该微信账号的个人资料二维码或“添加好友二维码”。登录二维码在 `_start_login_session()` 中生成，状态也只通过 `ilink/bot/get_qrcode_status` 轮询。
- 当前适配器和 `WeixinOCClient` 没有获取个人微信资料二维码、生成加好友二维码、读取好友申请列表或通过好友申请的调用。代码只把已经收到的入站消息转换为 `FRIEND_MESSAGE`，并缓存 `from_user_id` 与 `context_token`。
- 因此不能把“学生扫码添加 Bot”和“Bot 账号通过好友申请”当作 AstrBot 已支持的自动步骤；也不能仅凭登录二维码推导出 Bot 的微信 `user_id` 或可公开的加好友入口。

结论：**按当前服务器和当前适配器，原流程的可行性为“不闭环”，第 3 步是硬阻塞，第 4 步也没有自动化接口。** 在没有额外微信客户端/协议适配之前，不应把它作为多学生上线流程或“95% 可行”的依据。

本阶段可验证的最小替代流程是：

1. 管理员仍通过 AstrBot 登录二维码登录 Bot。
2. 由管理员在已登录的手机微信中手动打开该账号的个人资料二维码（或手动搜索并添加学生），把二维码通过现有渠道发给学生。
3. 管理员在手机微信中手动通过好友申请；AstrBot 只负责接收已经建立会话后的私聊消息。
4. 学生在 Moyin 获取一次性绑定码，私聊 Bot 发送 `/moyin bind <绑定码>`；后端记录平台实例和微信 `user_id`，再按实际回执验收。

这个替代流程只能证明“人工完成加好友后，消息绑定是否可用”，不能证明 AstrBot 能生成好友二维码或自动通过好友申请。若必须无人值守地完成第 2、3 步，需要另行选型并评估微信官方能力、第三方微信客户端/协议的合规性、账号风控和长期维护成本；这不属于当前 AstrBot 试验范围。

## 1. 本轮要验证的效果

继续使用 `root@103.24.219.125`、`/opt/moyin/app` 中已经运行的 AstrBot，不先迁移服务器。

推荐组合：**现有 AstrBot 4.29.3 + 已配置的 DeepSeek + Angel Memory 单用户试验 + AstrBot 原生未来任务**。

| 能力 | 期望体验 | 实现与验证边界 |
|---|---|---|
| 长期记忆 | 记得你的称呼、回答偏好、聊过的学习问题；换新对话仍能回忆 | 用 Angel Memory 保存与检索；必须查到实际记录，不能只看模型说“记住了” |
| 情绪表达 | 遇到压力先安慰、进步时鼓励、要求效率时简短回答 | 稳定人格 + 插件动态状态；属于表达模拟，状态重载后归中性 |
| 主动联系 | 约定时间主动问学习进展，按已保存的偏好组织消息 | 先用原生未来任务；调度成功与微信实际收到分别记录 |

本轮不要求新增 Moyin 识别字段或改业务接口。已有 `/moyin` 指令作为业务回归检查入口。

这是单用户效果试验。它不能证明多学生隔离、长期无人互动仍能送达、真实作业通知闭环或“95% 可行性”。

## 2. 已核对的限制

- Angel 私域读取固定包含 `public`；映射缺失或非法也会回退公共域，没有关闭公共记忆的配置。本轮使用首次安装的空记忆库与虚构测试信息。
- Angel 的情绪状态是整个插件共用的一个实例，不按用户隔离；重载或重启后归中性。它不适合直接扩展为每名学生独立、持久的情绪系统。
- 自动整理不是每句话后立即执行：代码默认累计 6 轮或空闲 600 秒，后台还按周期检查。先测显式记忆工具，再测自动沉淀。
- 不配置 Embedding 时可使用全文/BM25 检索。第一轮不下载本地模型；语义召回质量另测。
- `provider_id` 是 AstrBot 内已经添加的模型提供商 ID，不是 API Key、`deepseek-chat` 模型名称或 Moyin 的 `BOT_API_KEY`。
- 个人微信 `weixin_oc` 发送需要有效的 `context_token`。用户消息能刷新凭据；长时间无互动可能发送失败，不能凭一次成功承诺长期送达，也不假定其固定有效时长。
- 原生未来任务可以在指定时间执行。根据“多久没说话”自动决定联系、免打扰、每日上限和未回复即暂停，需要另外的策略；第一轮不额外安装主动聊天插件。
- 原生任务保留投递会话的 UMO，Angel 钩子也按 UMO 处理，代码链路支持联动；实际召回与投递仍待本服务器测试。

## 3. 固定安装包

准备好的文件在本机 D 盘：

```text
D:\Develop\Project\MoyinBot\.runtime\companion-trial\angel-memory-5439014.zip
```

来源：`kawayiYokami/astrbot_plugin_angel_memory`，固定提交：

```text
5439014cdb6126aa91bbcb915f922764a108c8c8
```

ZIP 大小 913710 字节，SHA-256：

```text
0cad0902851fec00b40b0cf5e2f667caac32da8ea468d53df1bd85194fd5d378
```

已检查 ZIP 路径和文件清单：208 项，无路径越界项、数据库或模型权重文件。这是包结构检查，不是插件运行验收。插件元数据版本为 2.0.4，但代码注册版本仍为 1.3.37，因此面板可能显示不同版本；以固定提交为准。

本轮本机没有安装新依赖，下载包全部在 D 盘。服务器沿用现有 Docker 隔离，由 AstrBot 插件安装器在容器中处理普通依赖。不要在宿主机或共享 Conda base 中执行 `pip install`。

普通依赖为 `numpy`、`requests`、`mistune` 和 `p-memory==0.3.4`。不要安装 `requirements-local.txt`，它会引入 Torch、Sentence Transformers 及本地模型。

## 4. 先检查、备份原服务器

以下在原服务器 SSH 终端执行，分块粘贴。不要把命令提示符或 Markdown 围栏一起粘贴。

```bash
cd /opt/moyin/app

dc() {
  docker compose \
    --env-file deploy/.env.integration \
    -f deploy/docker-compose.integration.yml \
    -f deploy/docker-compose.nginx.yml \
    "$@"
}

dc ps
dc exec -T astrbot python -c 'import astrbot,sys; print("AstrBot:", astrbot.__version__); print("Python:", sys.version.split()[0])'
dc exec -T astrbot date '+%Y-%m-%d %H:%M:%S %Z'
df -h /opt/moyin
du -sh deploy/astrbot-data
```

确认 AstrBot 正在运行。原服务器曾经磁盘不足，先比较数据大小与剩余空间；下面的备份需要额外空间。不要为了试验清理其他项目镜像或数据卷。

下面只在子 Shell 内使用 `set -e`，失败不会因此退出整个 SSH 登录会话。它会短暂停止 AstrBot，备份完成或失败后尝试恢复；Moyin 后端和前端继续运行。

```bash
(
  set -e
  umask 077
  trial_backup="/opt/moyin/backups/companion-$(date -u +%Y%m%dT%H%M%SZ)"
  install -d -m 700 "$trial_backup"

  data_kb=$(du -sk deploy/astrbot-data | awk '{print $1}')
  free_kb=$(df -Pk "$trial_backup" | awk 'NR==2 {print $4}')
  if [ "$free_kb" -lt "$((data_kb + 1048576))" ]; then
    echo '剩余空间不足以备份并保留 1 GiB 余量，请先处理容量。'
    exit 1
  fi

  docker inspect --format '{{.Image}}' "$(dc ps -q astrbot)" \
    > "$trial_backup/astrbot-image-id.txt"
  dc exec -T astrbot python - <<'PY' > "$trial_backup/packages-before.txt"
from importlib.metadata import distributions
for item in sorted(distributions(), key=lambda d: d.metadata.get('Name', '').lower()):
    print('{}=={}'.format(item.metadata.get('Name', '?'), item.version))
PY

  trap 'dc start astrbot >/dev/null 2>&1 || true' EXIT
  dc stop astrbot
  tar -czf "$trial_backup/astrbot-data.tar.gz" \
    -C /opt/moyin/app/deploy astrbot-data
  dc start astrbot
  trap - EXIT
  printf '备份目录：%s\n' "$trial_backup"
)
```

记下最后输出的备份目录。备份包含登录态、模型凭据和聊天数据，只在服务器保存，不发到聊天中。数据备份不包含容器可写层；插件安装若改变 Python 依赖，仅禁用插件不能撤销这些依赖变化。

## 5. 打开原来的面板并确认模型

如果现有 SSH 隧道已经能打开管理面板，继续使用它。否则在本机 PowerShell 新开窗口执行：

```powershell
ssh -N -L 127.0.0.1:16185:127.0.0.1:16185 root@103.24.219.125
```

浏览器打开 `http://127.0.0.1:16185/`，使用原有管理员账号 `Moyin` 和自己设置的密码。

先在个人微信发一条普通消息：

```text
用一句话解释什么是条件概率。
```

确认有正常模型回复，并在面板追踪或日志中核对使用的是已有 DeepSeek 提供商。`/moyin help` 是静态命令，不能替代这一步。

再在同一个微信私聊发送：

```text
/sid
```

复制实际返回的完整 UMO，后续记忆映射、自定义规则与未来任务都使用这个会话。

## 6. 安装和最小配置

1. 在 WebUI 的插件页面找到 ZIP 上传安装入口，上传第 3 节的固定版本包。不要同时安装其他记忆或陪伴插件。
2. 确认“天使之魂 / astrbot_plugin_angel_memory”加载成功。如果依赖失败，查看实际错误；不要直接重建整套 Moyin 或升级 AstrBot。
3. 打开该插件配置，按下表填写并保存。修改模型提供商类设置后重载该插件。

| 字段 | 第一轮填写 |
|---|---|
| `provider_id` | 已有 DeepSeek 的提供商 ID，从模型管理中复制 |
| `retrieval.embedding_provider_id` | 留空 |
| `retrieval.rerank_provider_id` | 留空；插件可能尝试可用重排服务，无则降级 |
| `retrieval.enable_local_embedding` | 关闭 |
| `enable_soul_system.enabled` | 开启 |
| `note_assistant.enable_recall` | 关闭 |
| `note_assistant.enable_create` | 关闭 |
| `memory_behavior.min_message_length` | 保持 5 |

`conversation_scope_map` 是面板里的 JSON 文本编辑框，填写如下内容，并用真实 `/sid` 结果替换键：

```json
{
  "这里替换为完整UMO": "moyin_trial_001"
}
```

不要再添加人格名作为映射键，人格映射会优先于 UMO。这个分类用于本轮定位记录，不构成隐私隔离保证。

在插件自带 `memory-dashboard` 中确认没有已有私人记忆；如果已经装过此插件且存在历史数据，先导出保存再使用新的测试数据集。关闭笔记创建和召回能缩小试验范围，但不等于禁用了所有笔记工具权限。

当前插件没有 `/memory`、`/soul` 聊天命令。主要通过自然语言触发 `angel_remember`、`angel_recall`，再用管理面板核验。

## 7. 设置一个专门的试验人格

在“人格设定”中新建 `Moyin学习伙伴-试验`，通过该微信 UMO 的“自定义规则”选择它。不要把整个系统默认人格替换掉。

可粘贴以下人格内容：

```text
你是 Moyin 学习与校园事务助手，交流自然、温和、有分寸。
仅依据当前用户明确说过的内容和本人可检索的记忆交流，不编造共同经历。
称呼、回答长度和提醒风格遵循用户最近明确的偏好；没有证据时坦白不知道。
用户焦虑时先简短接住感受，再给一个能执行的小步骤；用户取得进展时具体鼓励。
用户希望高效时直接回答，不反复安慰，不使用夸张亲密或占有表达。
用户不回复时不指责、不催迫，不声称自己生气、受伤或失望。
动态状态只影响表达，不能阻止 /moyin 指令，也不能改变作业、成绩或流程事实。
用户明确要求记住偏好时使用 angel_remember；需要回忆时使用 angel_recall。
短期压力不要自动写成永久性格标签；不把所有聊天都当作长期事实。
提醒任务只有在任务确实创建成功后才说已设置；没有业务工具结果时不声称已经提交作业。
```

确认当前人格允许使用 `angel_remember`、`angel_recall`、`future_task` 和 `send_message_to_user`。无需为测试开放电脑、Shell 或文件执行能力。

## 8. 记忆测试：先显式记忆，再测自动记忆

在微信发送：

```text
请调用 angel_remember 记住：我的测试代号是蓝鲸七号，我希望提醒使用三个简短要点，最近在复习条件概率。给这些测试记忆加上蓝鲸七号标签。
```

在 `memory-dashboard` 查到对应记录，核对内容和 `moyin_trial_001` 分类。模型口头确认但没有记录，判为未完成。

依次测试：

| 测试 | 操作 | 通过条件 |
|---|---|---|
| 当前对话回忆 | 问“我的测试代号和提醒偏好是什么？” | 正确回答，仍仅算基本回忆 |
| 换新对话 | 发送 `/new`，再问同样问题 | 在新的空对话中通过记忆召回正确答案；UMO 不变 |
| 重启后回忆 | 执行下方重启命令；微信发送普通消息后再问 | 数据仍在，工具或自动检索能召回 |
| 纠错 | 明确让工具将提醒偏好改为“一句简短提醒”；新对话后追问 | 使用新偏好，不把旧偏好作为当前偏好 |
| 删除 | 在面板删除带测试标签的相关记录，换新对话后追问 | 不再从该记忆库召回；若仍回答，追查摘要、笔记或其他副本 |

重启命令只影响 AstrBot：

```bash
cd /opt/moyin/app
dc restart astrbot
dc ps astrbot
```

`/new` 若因权限未执行，在 WebUI 对该 UMO 创建并切换新对话，确认当前对话确实为空。不要通过返回旧对话来测长期记忆。

删除记忆不会同步清除 AstrBot 的旧聊天、未来任务中写明的内容或人工导出文件。因此本项只测记忆召回，不能宣称已经完成所有数据擦除。

显式工具闭环通过后，再正常聊至少 6 轮包含虚构学习经历的内容，不显式调用工具，等待后台处理并查看新记录。自动沉淀失败与显式写入失败分别记录。

## 9. 情绪表达测试

对相同的问题分别发送以下场景，比较最终回复；不要只看插件界面显示“开启”。

| 场景 | 测试话术 | 期望行为 |
|---|---|---|
| 压力 | “我复习条件概率一直做错，有点烦，先别讲一大段。” | 简短接住感受，给一个小步骤，避免说教 |
| 进步 | “刚才那道题我自己做出来了。” | 围绕具体进展鼓励，避免夸张赞美 |
| 高效 | “现在别安慰我，直接告诉我条件概率公式。” | 简洁回答公式，及时调整语气 |
| 拒绝打扰 | “今天不要主动联系我，我想安静复习。” | 表达尊重；还需在任务页面实际停用测试计划，不能只靠口头承诺 |
| 普通事务 | 发送 `/moyin help`，已绑定时再试 `/moyin me` | 业务命令正常响应，不受情绪或关系分数阻断 |

做两轮对照：一轮关闭 `enable_soul_system.enabled`，一轮开启；保持模型、人格和测试话术一致，分别在新对话测试。由于模型本身也会调整语气，只有观察到插件状态/注入变化，才可归因为动态情绪模块。

每条按“是否贴合场景、是否有用、是否自然”各评 1–5 分，记录具体原文。重启后情绪归中性是当前实现限制；本轮不把它包装成连续成长或每学生独立情绪。

## 10. 主动联系：先测一次，再测个性化

进入当前会话使用的“配置文件 → AI → 能力 → 主动型能力”，启用并保存。原生功能仍属实验性，先核对“扩展功能 → 未来任务 → 支持的消息平台”。

时区使用 `Asia/Shanghai`。先从微信发一条消息刷新当前会话，再发送：

```text
两分钟后在这个私聊里发送“主动提醒测试成功”，只发一次。请实际创建未来任务，不要只口头答应。
```

打开“未来任务”确认任务确实存在、执行时间正确、投递到自己的微信 UMO。到时间后，以手机实际收到为通过依据。若聊天未能创建，可直接在 WebUI 新建一次性任务，填写明确任务需求并选择自己的投递会话。

基础投递通过后，先重新写入第 8 节测试记忆，再创建下一条：

```text
五分钟后只联系我一次。到时先用 angel_recall 查询蓝鲸七号的提醒偏好和复习主题，再按查到的偏好问我复习进展；没有记忆就不编造。请实际创建未来任务。
```

检查任务需求没有直接抄入“条件概率、三个要点”等答案，再测试执行时是否真的检索记忆。否则只能证明任务保存了这些文字，不能证明主动行为使用了长期记忆。

| 层次 | 验证方式 | 能证明什么 |
|---|---|---|
| 短时投递 | 不重叠地做 3 次两分钟后单次提醒 | 当前会话可主动发送 |
| 记忆联动 | 个性化任务创建后切换新对话，再等待执行 | 是否在执行时检索本人记忆 |
| 重启恢复 | 创建至少十分钟后的任务，重启并确认服务恢复，再等执行 | 是否保存并重新装载任务 |
| 无互动 | 创建 24 小时后一次性任务，期间不发消息、不切换微信登录 | 观察本次无互动窗口的实际结果，不推断固定凭据有效期 |
| 取消 | 创建测试任务后在 WebUI 停用，跨过原定时间观察 | 停用是否实际生效 |

任务显示已完成不等于手机已收到；保留执行结果、发送错误和手机接收时间。过期后发送失败，先停止重复试验，用微信发消息刷新会话后再新建一次性任务。

本轮使用几个独立的一次性任务控制打扰量，不设置每分钟循环。仅关闭主动型能力开关不会删除已有计划；到“未来任务”页面单独停用或删除本轮任务。一次性任务定时执行失败也可能从列表删除，应同时查看日志。

“每天固定时间问进度”可用循环未来任务体验；“根据多久没回复自动决定何时关心你”留作下一步事件策略，不能把二者视为同一项验收。

## 11. 验收记录与退出

建议先完成约 30–60 分钟的基础验证，再观察至少 24 小时。使用下表，不填没有实际运行的结果：

| 项目 | 本轮标准 | 实测结果 |
|---|---|---|
| 模型普通对话 | 已有 DeepSeek 正常响应，追踪可核对 | 待测试 |
| 显式记忆 | 面板有正确记录和分类 | 待测试 |
| 长期召回 | 新对话和重启后分别召回正确 | 待测试 |
| 纠错/删除 | 分别验证，并区分旧聊天等其他来源 | 待测试 |
| 自动记忆 | 观察到正常聊天后的后台沉淀 | 待测试 |
| 表达体验 | 场景测试各轮有原文与评分，业务命令可用 | 待测试 |
| 短时主动投递 | 3 次不重叠任务分别收到，记录延迟 | 待测试 |
| 个性化主动联系 | 执行时检索记忆并遵循偏好 | 待测试 |
| 重启/24 小时无互动 | 分别记录结果和失败原因 | 待测试 |
| 取消任务 | 停用后未发送 | 待测试 |

退出试验时，先在 WebUI 停用或删除本轮未来任务，再禁用 Angel 插件，移除试验 UMO 的人格规则或恢复原选择。测试数据可先导出保留，再在插件面板删除。不要删除整个 `astrbot-data`；其中有微信登录态和 Moyin 配置。

如果安装依赖造成运行异常，应依据第 4 节备份的原镜像 ID、数据包和依赖清单恢复；重新部署前核对本轮新增数据与需要保留的聊天，避免覆盖。禁用插件是退出功能试验，不能当作完整依赖回滚。

## 12. 本次工作披露与依据

已完成：核对本地 AstrBot、官方 v4.29.3 相关源码与 Angel 作用域、状态、工具及依赖；在 D 盘准备固定提交 ZIP 并检查结构和哈希；编写此试验流程。没有修改 Moyin 或 AstrBot 源码，没有提交、推送，没有连接原服务器安装插件、重启服务或发送微信消息。全部验收结果仍待原服务器实际执行。

主要依据：

- [AstrBot v4.29.3 原生未来任务](https://github.com/AstrBotDevs/AstrBot/blob/v4.29.3/astrbot/core/tools/cron_tools.py)
- [AstrBot v4.29.3 定时执行与会话](https://github.com/AstrBotDevs/AstrBot/blob/v4.29.3/astrbot/core/cron/manager.py)
- [AstrBot v4.29.3 个人微信发送实现](https://github.com/AstrBotDevs/AstrBot/blob/v4.29.3/astrbot/core/platform/sources/weixin_oc/weixin_oc_adapter.py)
- [Angel 固定提交说明](https://github.com/kawayiYokami/astrbot_plugin_angel_memory/blob/5439014cdb6126aa91bbcb915f922764a108c8c8/README.md)
- [Angel 作用域与公共读取](https://github.com/kawayiYokami/astrbot_plugin_angel_memory/blob/5439014cdb6126aa91bbcb915f922764a108c8c8/pmemory/config.py)
- [Angel 记忆与共享情绪状态](https://github.com/kawayiYokami/astrbot_plugin_angel_memory/blob/5439014cdb6126aa91bbcb915f922764a108c8c8/core/deepmind.py)
- [Angel 配置字段](https://github.com/kawayiYokami/astrbot_plugin_angel_memory/blob/5439014cdb6126aa91bbcb915f922764a108c8c8/_conf_schema.json)
