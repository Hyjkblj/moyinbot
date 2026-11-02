# 本机只运行 AstrBot：启动、配置与验收流程

更新日期：2026-10-31。本流程使用已经安装好的 D 盘 Miniconda 环境，不下载整套 Docker 镜像、不启动 Moyin，不修改 AstrBot 源码。

```text
启动 AstrBot
    → 登录管理后台
    → 配置 DeepSeek 等对话模型
    → 网页聊天测试
    → 接个人微信 Bot
    → 个人微信私聊验收
    → 后续再接 Moyin 作业业务
```

## 1. 现有环境与准备事项

| 项目 | 路径 / 要求 |
|---|---|
| AstrBot 源码 | `D:\Develop\Project\MoyinBot\AstrBot` |
| 独立 Python 环境 | `D:\conda\envs\moyin-astrbot-poc`，Python 3.12 |
| 隔离运行脚本 | `D:\Develop\Project\MoyinBot\moyin\deploy\run_isolated.ps1` |
| 本流程运行数据 | `D:\conda\envs\moyin-astrbot-poc\.runtime\astrbot-local` |
| 管理后台 | `http://127.0.0.1:6186`，仅本机访问 |

运行脚本禁用 Python 用户 site，并将下载、临时文件和通用/模型缓存固定在 D 盘；无需激活 base，也无需重新安装现有依赖。不要使用此前的 `astrbot_smoke.py` 当常驻启动器：它是验证脚本，会在检查后自动停止进程。

开始模型聊天前，在模型服务商后台准备有效 API Key 和可用额度。开始个人微信测试前，需要准备一台可扫码确认登录的手机微信。个人微信 Bot 的登录态由 AstrBot 保存，不需要企业微信 BotID、Secret 或公网回调凭据。

## 2. 启动 Bot

在 PowerShell 执行以下整段命令。首次只为新的 `astrbot-local` 数据目录创建最小配置；已有配置不会被覆盖，也不会复制之前 smoke 测试中的假企业身份或插件密钥。

```powershell
Set-Location 'D:\Develop\Project\MoyinBot\AstrBot'
$env:ASTRBOT_ROOT='D:\conda\envs\moyin-astrbot-poc\.runtime\astrbot-local'
$botConfigPath=Join-Path $env:ASTRBOT_ROOT 'data\cmd_config.json'
if (-not (Test-Path -LiteralPath $botConfigPath)) {
    New-Item -ItemType Directory -Force (Split-Path -Parent $botConfigPath) | Out-Null
    '{"dashboard":{"host":"127.0.0.1","port":6186}}' |
        Set-Content -LiteralPath $botConfigPath -Encoding utf8
}
& 'D:\Develop\Project\MoyinBot\moyin\deploy\run_isolated.ps1' `
    -Project astrbot `
    -PythonArguments @('main.py','--webui-dir','D:\Develop\Project\MoyinBot\AstrBot\data\dist')
```

AstrBot 会补全缺失的默认配置，数据和配置保存在上述 D 盘目录。启动后保留终端窗口；按 `Ctrl+C` 停止。之后重复本节命令即可使用同一份配置启动。

浏览器打开 `http://127.0.0.1:6186`。默认用户名为 `astrbot`，首次密码使用启动终端中显示的随机初始密码，不能照旧教程使用 `astrbot/astrbot`；登录后按页面要求修改密码。

本机曾有 base 环境旧实例占用 6185，现已停止，只保留 D 盘隔离环境的 6186 实例。当前服务已在后台运行，直接打开上述地址即可，不要重复启动。该次启动的初始密码在 `D:\conda\envs\moyin-astrbot-poc\.runtime\astrbot-local\startup-current.log` 中。若今后启动前发现已有实例，请复用它，或先停止旧实例再启动，避免同时运行两份。

通过标准：后台能登录、日志无持续启动错误。如果端口已被占用，先确认进程用途；不要直接结束其他进程，可以在本流程专用配置中换一个空闲端口再启动。若 PowerShell 阻止执行脚本，先查看报错并按本机策略处理，不需要修改系统级执行策略。

## 3. 配置对话模型

在后台“模型提供商”中新增 DeepSeek，或者选择 OpenAI 兼容服务商：

1. 从服务商官方控制台获取 API 地址与 API Key。
2. 填写后保存，获取/选择账号实际可用的模型；不要照抄过期模型名。
3. 在当前配置的 AI 设置中，将该模型选为对话模型并保存。
4. 在网页聊天中发送“你好，请用两句话介绍自己”。

通过标准：网页收到模型正常回复，日志没有鉴权、余额或模型不存在错误。此过程走外部 API，不下载 DeepSeek 模型权重。

## 4. 先做网页聊天验收

| 测试 | 操作 | 判定 |
|---|---|---|
| 普通回复 | 提问一个简单问题 | 回复正常，不循环报错 |
| 当前会话上下文 | 先说“我这次的测试代号是蓝鲸”，再问测试代号 | 在同一会话能根据上下文回答 |
| 重启持久化 | 停止并重启 Bot，重新打开原会话追问 | 记录实际会话是否恢复，不凭印象判定 |
| 新会话记忆 | 建立新的独立会话再追问 | 单独记录；未配置记忆机制时不要求记得 |

当前会话上下文、持久化聊天历史、知识库与跨会话长期记忆是不同能力。若需要后者，必须先确认并配置所选版本支持的记忆机制，再验收跨会话召回、用户隔离和删除，不能只凭一次对话认定长期记忆通过。

此阶段不要用 `/moyin` 测普通聊天。Moyin 插件只处理 `weixin_oc` 私聊，而且需要 Moyin 后端；网页聊天不满足这些条件。本流程的新数据目录默认不复制 Moyin 插件，避免产生无法连接业务后端的假错误。

## 5. 接入个人微信

在 AstrBot 的消息平台管理中新增“个人微信”平台。个人微信适配器使用官方扫码登录和长轮询收发消息，当前源码已实现该模式。

创建平台后，AstrBot 会显示登录二维码。使用手机微信扫码并在手机上确认，登录成功后保存平台配置。二维码只用于让一个个人微信账号登录为 Bot，不是学生绑定二维码。

在 AstrBot 的消息平台管理中新增该平台，填写：

| 字段 | 填写内容 |
|---|---|
| 平台类型 | 个人微信，`weixin_oc` |
| 平台实例 ID | 自定义唯一值；只有部署多个个人微信 Bot 时才需要在 Moyin 插件中填写 `adapter_id` |
| 启用 | 开启 |

保存并启用，确认该平台使用已配置的对话模型。个人微信长轮询不需要填写回调域名、Token、EncodingAESKey 或公网入站端口；本机需要能访问微信服务和模型 API。

Bot 回复依赖本机进程持续运行，关机或关闭终端后会离线。学生必须先向 Bot 发过消息，AstrBot 才能保存上下文令牌并支持后续主动回复。

## 6. 个人微信私聊验收

先确认测试微信可以与 Bot 私聊，再完成：

1. 发送“你好”，能收到模型回复。
2. 连续追问，能保持当前私聊上下文。
3. 停止 Bot，确认不再由本机继续回复；重新启动后恢复连接与回复。
4. 用第二个测试账号重复提问，确认双方上下文不会串号。
5. 若配置长期记忆，分别验证跨会话召回、用户隔离及删除。

通过前四项，才可记录“本地 Bot + 个人微信基础对话链路通过”。网页能聊天但没有真实个人微信回复，只能记录网页聊天通过。

## 7. 本次范围与后续顺序

这套流程验证独立 Bot，不验收作业业务。后续按以下顺序增加 Moyin：

1. 启动 Moyin 后端，让插件能查询与绑定。
2. 安装插件，配置 `moyin_base_url`、签名服务密钥和 Moyin 分配的 `channel_id`；AstrBot 平台使用 `weixin_oc`。
3. 启动 Moyin 前端，验证 H5 登录、填写、提交和审核。
4. 配置 OSS、真实文件和短信；通知 Outbox、发布/截止/审核事件和 AstrBot 投递 Worker 已有本地实现，真实个人微信送达仍需按本文件的个人微信私聊验收步骤验证。

如果用手机打开 H5，链接必须指向手机能访问的地址；手机上的 `localhost` 不指向这台电脑。首次验证阶段不必把管理后台公开到局域网或互联网。

本文件是操作流程，不代表已使用真实 DeepSeek 或个人微信账号完成验收。代码与文档均只保留本地，不提交、不推送。
