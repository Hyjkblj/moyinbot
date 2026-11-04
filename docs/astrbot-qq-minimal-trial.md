# Moyin / QQ 官方 WebSocket 最小试验

本轮目标：一个测试学生通过官方 QQ 消息列表单聊绑定 Moyin、查询流程、打开 H5。代码版本为插件 0.6.0；无新增依赖、无数据库结构迁移。读取了本地 AstrBot 4.29.3 的 QQ 官方 / OneBot 实现，本轮使用 `qq_official`，不使用 NapCat、Webhook、群内业务查询或频道私信。

**企业主体是本轮的硬性前置条件。** 按当前 QQ 开放平台的创建和权限页面，只有完成企业主体认证（或被平台授予同等资格）的账号，才能为官方机器人开启“加好友”和“消息列表单聊”等用户入口。个人 QQ 身份不能用来完成本试验；没有企业主体时，不应把“机器人暂不支持加好友”当成 Moyin 或 AstrBot 代码故障，也不能进入后续真机验收。

离线验证包含真实 QQ SDK `C2CMessage` 经 AstrBot 解析后的命令处理、HTTP 客户端到真实 ASGI 后端的绑定/SSO、签名篡改拒绝和跨平台隔离。命令处理测试模拟 Moyin 响应，ASGI 测试不连接 QQ；这些结果不代表已经完成 QQ 官方登录或手机收发。

2026-11-03 本地结果：插件侧 58 项、后端侧 67 项通过，相关 Python 静态检查通过。

## 1. 使用企业主体创建 QQ 官方机器人

在本机 PowerShell 保持 SSH 隧道打开：

```powershell
ssh -N -o ExitOnForwardFailure=yes -o ServerAliveInterval=30 -L 127.0.0.1:16185:127.0.0.1:16185 root@103.24.219.125
```

打开 `http://127.0.0.1:16185/`，使用已有 AstrBot 管理员账号。

0. 先确认 QQ 开放平台当前登录账号属于已认证企业主体，并且该主体有权使用机器人“加好友”和消息列表单聊。若页面没有这两个开关，停止本轮，不要继续上传插件或修改服务器配置。
1. 机器人 → 创建机器人 → **QQ 官方机器人（WebSocket）**。
2. 实例 ID 使用 `moyin-qq-01`，启用，选择“扫码一键创建”，管理员用手机 QQ 扫码确认；若该入口不可用，在 QQ 开放平台手动创建并将 AppID/Secret 填入 AstrBot。
3. 开启“消息列表单聊”（`enable_group_c2c=true`），关闭“频道私聊”（`enable_guild_direct_message=false`）。首轮关闭 Markdown（若面板提供该项），使用普通文本。
4. 保存，在 QQ 开放平台 `https://q.qq.com/` 对应机器人查看“扫码聊天”入口；测试学生用手机 QQ 扫码进入消息列表单聊。管理员创建用二维码与学生聊天二维码是不同入口。这里的“加好友”是 QQ 官方机器人允许的用户会话入口，不等同于个人 QQ 号的普通好友关系；插件最终收到的是 C2C `user_openid`。
5. 若机器人处于沙箱状态，先把测试 QQ 账号加入允许私聊的测试成员；IP 白名单按平台要求填写服务器出站 IP。人数和发布资格以当前开放平台为准。

如果当前只有个人身份，QQ 真机验证到此结束。可以继续运行本地测试和服务器预检，但预检只验证配置与 HMAC，不能替代企业主体开通后的扫码、收发和绑定验收。此时继续改 `adapter_id`、`channel_id` 或重启 AstrBot 都不会获得 QQ 单聊权限。

WebSocket 由服务器主动连 QQ，不增加公网监听端口。此时 Moyin 插件尚未切换 QQ，可先发一条普通文本确认 AstrBot 日志能收到 QQ 消息。

## 2. 上传最小源码更新

本地已准备 `D:\Develop\Project\MoyinBot\outputs\qq-minimal\moyin-qq-minimal-0.6.0.tar.gz`，只含本轮后端认证/提示、Moyin 插件、预检脚本和本指南，不含配置、密钥、数据库或缓存。

在本机 PowerShell 上传：

```powershell
scp 'D:\Develop\Project\MoyinBot\outputs\qq-minimal\moyin-qq-minimal-0.6.0.tar.gz' root@103.24.219.125:/root/moyin-qq-minimal-0.6.0.tar.gz
```

服务器 SSH 中执行（子 Shell 失败不会退出整个连接）：

```bash
(
  set -Eeuo pipefail
  umask 077
  cd /opt/moyin/app
  dcomp() {
    docker compose --env-file deploy/.env.integration \
      -f deploy/docker-compose.integration.yml \
      -f deploy/docker-compose.nginx.yml "$@"
  }

  df -h /opt/moyin
  qq_stage=$(mktemp -d /opt/moyin/stage-qq-minimal.XXXXXX)
  qq_backup=$(mktemp -d /opt/moyin/backups/pre-qq-minimal.XXXXXX)
  tar -xzf /root/moyin-qq-minimal-0.6.0.tar.gz -C "$qq_stage"
  tar -czf "$qq_backup/code-config.tgz" \
    backend/app/services/bot_request_auth.py \
    backend/app/services/bot_integration.py \
    backend/app/api/routes/bot.py \
    backend/app/repositories/bot_outbox.py \
    integrations/astrbot_plugin_moyin \
    deploy/astrbot-data/config/astrbot_plugin_moyin_config.json
  docker inspect --format '{{.Image}}' "$(dcomp ps -q backend)" > "$qq_backup/backend-image.txt"
  printf '回滚备份：%s\n' "$qq_backup"

  # Compare secrets without printing them. Stop if recreating would change it.
  dcomp config --format json | dcomp exec -T backend python -c '
import json, os, sys
value = json.load(sys.stdin)["services"]["backend"]["environment"]["BOT_API_KEY"]
if value.strip() != os.environ.get("BOT_API_KEY", "").strip():
    raise SystemExit("STOP: Compose 与运行中后端的 BOT_API_KEY 不一致，请先同步配置")
print("BOT_KEY_UNCHANGED")
'

  install -m 0644 "$qq_stage/backend/app/services/bot_request_auth.py" backend/app/services/bot_request_auth.py
  install -m 0644 "$qq_stage/backend/app/services/bot_integration.py" backend/app/services/bot_integration.py
  install -m 0644 "$qq_stage/backend/app/api/routes/bot.py" backend/app/api/routes/bot.py
  install -m 0644 "$qq_stage/backend/app/repositories/bot_outbox.py" backend/app/repositories/bot_outbox.py
  rsync -a --exclude '__pycache__/' "$qq_stage/integrations/astrbot_plugin_moyin/" integrations/astrbot_plugin_moyin/
  install -m 0644 "$qq_stage/deploy/check_qq_trial.py" deploy/check_qq_trial.py
  install -m 0644 "$qq_stage/docs/astrbot-qq-minimal-trial.md" docs/astrbot-qq-minimal-trial.md

  dcomp build backend
  dcomp up -d --no-deps --no-build --pull never --force-recreate --wait --wait-timeout 60 backend
  curl --max-time 10 -fsS https://moyin.online/api/health
  printf '\n备份：%s\n' "$qq_backup"
)
```

只构建后端，不构建前端、不拉取 AstrBot 新镜像；原服务器曾只有约 1.8 GB 可用空间，构建失败时先保留日志和回滚记录。服务密钥保持原值，不轮换。

## 3. 配置 Moyin 插件

在 AstrBot 的 Moyin 插件页面重载插件以读取新增配置，再填写：

| 字段 | 值 |
| --- | --- |
| `platform` | `qq_official` |
| `adapter_id` | `moyin-qq-01`，必须与第 1 步实例 ID 完全一致 |
| `channel_id` | `qq-main-01`，必须与原微信渠道不同 |
| `moyin_base_url` | `http://backend:8000` |
| `bot_api_key` | 保留现有、与后端相同的值 |
| `notification_worker_enabled` | 首轮 `false` |

保存并重载 Moyin 插件。若新增选项未显示，可重启 AstrBot 容器使面板重新读取 schema；这会短暂影响当前会话。

一份插件配置只处理所选平台/实例，切换到 QQ 后不再处理微信命令；微信绑定记录保留，恢复原配置即可切回。QQ 账号需新的绑定码，不复用微信已消费的码。Moyin 数据库里的 `wecom_identity_bindings` 是沿用的表名，QQ 行的 `platform` 会正确记录为 `qq_official`。

在服务器运行不发送 QQ 消息的预检：

```bash
cd /opt/moyin/app
dcomp() {
  docker compose --env-file deploy/.env.integration \
    -f deploy/docker-compose.integration.yml \
    -f deploy/docker-compose.nginx.yml "$@"
}
dcomp exec -T astrbot python - < deploy/check_qq_trial.py
```

预期输出 `QQ_V3_AUTH_OK` 和 `PREFLIGHT_OK`。这只证明配置和服务认证；若 401，核对后端是否更新、两端密钥是否一致，不要临时关闭签名校验。若插件加载报错，查看 AstrBot 面板日志中的完整异常，不输出 `.env` 或 AppSecret。

## 4. 单学生真机验收

学生用官方“扫码聊天”进入 **QQ 消息列表私聊**，依次发送：

```text
/moyin help
/moyin bind <新绑定码>
/moyin me
/moyin flows
/moyin login
```

生成绑定码：超级管理员登录 `https://moyin.online` 后在同源浏览器 Console 运行。名单导入不等于已经注册，先确认测试学生已有正常、有效的学生账号。

```javascript
const response = await fetch('/api/bot/bind-codes', {
  method: 'POST',
  credentials: 'same-origin',
  headers: {'Content-Type': 'application/json'},
  body: JSON.stringify({role: 'student', account: '202408764301', name: '何维安'})
});
console.log(response.status, await response.json());
```

新码未使用前长期有效且只能使用一次；重发会使该账号旧的未使用码失效，历史短期码保留原有效期。复制刚返回的码到本人 QQ 私聊。`/moyin me` 应确认已绑定。`/moyin flows` 若为空，仅证明查询成功；不算流程打开完成。账号安全设置仍按原有网页逻辑执行。

有已发布且学生有权限的流程时，使用 `flows` 返回的真实 ID：

```text
/moyin open <流程ID>
```

链接必须以 `https://moyin.online/` 开头，5 分钟内打开确认页并点击“确认登录”，进入本人的流程填写页。首次绑定、返回消息、H5 链接能发送以及链接能打开分别记录；QQ 平台可能对链接域名/消息权限有额外要求，文本消息通过不能证明链接投递通过。

| 验收项 | 通过条件 | 当前结果 |
| --- | --- | --- |
| 官方入口 | 测试学生成功扫码进入该 Bot 的 C2C | 待真机 |
| 命令 | help 有回复、bind 成功、me 身份正确 | 待真机 |
| 流程 | flows 返回名单允许的流程 | 待真机 |
| H5 | login/open 链接实际收到，确认后进入本人页面 | 待真机 |
| 群隔离 | 群内命令只提示私聊，不返回身份/作业/SSO | 待真机 |
| 一次性 | 使用过的 SSO 再提交被拒绝 | 待真机 |

首轮通过后再启用 Worker，在 QQ 绑定后新发布测试流程并核对手机收到通知。通知领取同时校验签名中的平台，插件也拒绝错平台/渠道的通知。既有 Outbox 是账号级单事件，不是向每个平台各投一份；旧 `sent` 事件不会因为切换 QQ 自动补发。`sent` 只表示发送调用/确认链路，不代表已读或永久可送达；QQ 官方主动消息权限、额度、频率和可用会话以真实接口结果为准。当前适配不包含文件直接提交、自动好友审核或多平台并行配置。

## 5. 本地复验与源码依据

在 Moyin 根目录运行：

```powershell
& .\deploy\run_isolated.ps1 -Project astrbot -PythonArguments @('-m','pytest','-q','integrations/tests','--basetemp=D:\conda\envs\moyin-astrbot-poc\.cache\pytest-qq-minimal','-p','no:cacheprovider')
& .\deploy\run_isolated.ps1 -Project moyin -PythonArguments @('-m','pytest','-q','backend/tests/test_bot_client_roundtrip.py','backend/tests/test_bot_request_auth.py','backend/tests/test_bot_integration.py','backend/tests/test_bot_outbox.py','--basetemp=D:\conda\envs\moyin-astrbot-prd\.cache\pytest-qq-minimal','-p','no:cacheprovider')
```

- AstrBot：`docs/zh/platform/qqofficial/websockets.md`（创建和聊天入口）、`astrbot/core/platform/sources/qqofficial/qqofficial_platform_adapter.py`（C2C user_openid 与 session）、`astrbot/core/platform/message_session.py`（UMO 实例 ID）。
- Moyin：`integrations/astrbot_plugin_moyin/main.py`（平台/实例/C2C 检查）、`client.py`（v3 签名）、`backend/app/services/bot_request_auth.py`（认证兼容）、`backend/tests/test_bot_client_roundtrip.py`（绑定、隔离与 SSO）。
