# 企业微信智能机器人主动私聊通知

插件 0.8.0 适用于 AstrBot 的 `wecom_ai_bot`。入站消息和企业微信后台的统一 Webhook 仍由 AstrBot 处理；Moyin 的 Outbox 事件由固定版本 `wecom-cli` 发到已经配对的单聊。固定群消息推送 Webhook 不能识别学生，也不能替代单聊。

当前实现要求学生先在企业微信中私聊过机器人，使 CLI 的会话列表中出现唯一的 `single` 会话。管理员在服务器上选择本次会话列表中的序号，工具向该会话发一次性配对码；学生完成 Moyin 账号绑定后，在同一个私聊发送 `/moyin notify <配对码>`。配对码十分钟有效，仅保存摘要，一次性使用，并核对指定的学生内部账号。配对 SQLite 只支持一台主机上的共享本地磁盘，不支持多主机副本。

## 服务器安装

以下命令在原 Ubuntu x86_64 服务器 `/opt/moyin/app` 执行。先同步本轮插件和部署文件，保留运行数据及密钥。下载地址固定为官方 npm 的 `@wecom/cli-linux-x64@1.3.4`，摘要来自该版本发布元数据；直接执行原生二进制，不要求在 AstrBot 镜像里安装 Node.js。

```bash
cd /opt/moyin/app
mkdir -p .local/wecom-cli .local/wecom-config .local/wecom-pairings
tmp_dir="$(mktemp -d /tmp/wecom-cli.XXXXXX)"
curl -fsSL https://registry.npmjs.org/@wecom/cli-linux-x64/-/cli-linux-x64-1.3.4.tgz \
  -o "$tmp_dir/cli.tgz"
printf '%s  %s\n' \
  '320bb06bc02ac1333986a2995c1b3b970309ec064b089a6efaeb2e1dd40b415f5bcc5de033d7bbd2484a1c04024bb7e8720307bd3ffe996fbe4bb26f5ca74be9' \
  "$tmp_dir/cli.tgz" | sha512sum --check
tar -xzf "$tmp_dir/cli.tgz" -C "$tmp_dir" package/bin/wecom-cli package/LICENSE
install -m 0755 "$tmp_dir/package/bin/wecom-cli" .local/wecom-cli/wecom-cli
install -m 0644 "$tmp_dir/package/LICENSE" .local/wecom-cli/LICENSE
rm -rf "$tmp_dir"
chmod 700 .local/wecom-config .local/wecom-pairings
```

先保持插件 `notification_worker_enabled=false`。安装命令如有失败请停止，不继续激活。CLI 的实际运行兼容性由后面的容器内 `--version` 检查确认。

## AstrBot 配置

在 `deploy/astrbot-data/config/astrbot_plugin_moyin_config.json` 中合并下列字段，保留已有的 `moyin_base_url`、`bot_api_key` 和其他业务设置。沿用已绑定学生的真实 `adapter_id`、`channel_id`，不要照抄示例改名。路径在宿主机和容器中保持一致；Bot ID 在授权后填入：

```json
{
  "platform": "wecom_ai_bot",
  "adapter_id": "Moyin1qx",
  "channel_id": "wecom-main-01",
  "notification_worker_enabled": false,
  "notification_transport": "wecom_cli",
  "wecom_cli_path": "/opt/moyin/app/.local/wecom-cli/wecom-cli",
  "wecom_cli_config_dir": "/opt/moyin/app/.local/wecom-config",
  "wecom_cli_bot_id": "替换为 auth show 输出的 Bot ID",
  "wecom_cli_pairing_db": "/opt/moyin/app/.local/wecom-pairings/wecom_pairings.db",
  "notification_poll_seconds": 15
}
```

启用额外挂载后重建 AstrBot 容器。覆盖文件增加二进制、凭据、配对数据库和管理员工具挂载；不构建新镜像。凭据目录必须可写，以保存刷新后的 token。后续重建容器的 Compose 命令也要带上此覆盖文件：

```bash
docker compose \
  --env-file deploy/.env.integration \
  -f deploy/docker-compose.integration.yml \
  -f deploy/docker-compose.nginx.yml \
  -f deploy/docker-compose.wecom-cli.yml \
  up -d --no-deps --no-build --pull never --force-recreate astrbot
docker exec moyin-integration-astrbot-1 \
  /opt/moyin/app/.local/wecom-cli/wecom-cli --version
```

## 授权同一个机器人

在容器内完成授权和所有管理员操作，保持凭据解密环境一致。优先手动接入现有机器人的 **Bot ID 和 Secret**，不要填群消息推送 Webhook 的 key、回调 Token 或 EncodingAESKey。Secret 通过交互提示输入，不写入命令：

```bash
docker exec -it \
  -e WECOM_CLI_CONFIG_DIR=/opt/moyin/app/.local/wecom-config \
  moyin-integration-astrbot-1 \
  /opt/moyin/app/.local/wecom-cli/wecom-cli auth init --manual
docker exec \
  -e WECOM_CLI_CONFIG_DIR=/opt/moyin/app/.local/wecom-config \
  moyin-integration-astrbot-1 \
  /opt/moyin/app/.local/wecom-cli/wecom-cli auth show
```

预期版本为 `wecom-cli 1.3.4`，授权状态为 `Status: authorized`。把输出的 `Bot ID` 写入 `wecom_cli_bot_id`，并在企业微信后台确认它与 AstrBot `Moyin1qx` 接收消息的真实机器人是同一个。CLI Bot ID、企业 ID、AstrBot 实例 ID 是不同的字段。扫码授权可能创建或绑定另一个机器人；若选择扫码，须同步配置它的 AstrBot 入站，不能默认两者相同。若当前机器人后台没有可用于 CLI 的 Bot ID/Secret 或对应能力，需要先在企业微信后台开通，群 Webhook 无法补足。

## 预检和配对

先做不发消息的容器内预检。工具不会输出 Token 或测试正文；会话名称和时间只给管理员查看，默认隐藏 `chat_id`。

```bash
docker exec moyin-integration-astrbot-1 python /opt/moyin/app/deploy/wecom_cli_pair.py preflight
docker exec moyin-integration-astrbot-1 python /opt/moyin/app/deploy/wecom_cli_pair.py sessions
```

`pair` 会用当前通知 Worker 的签名身份从 Moyin 读取指定学生的学号和姓名，再与企业微信当前可见的单聊名称做保守的精确匹配。匹配只用于生成候选，不把企业微信昵称当作身份凭证：唯一匹配时会预选该单聊但仍要求管理员确认；没有匹配或存在同名时必须手动选择并确认。最终保存和发送的仍是当前会话的 `chat_id`，发送前还会重新校验它仍是唯一单聊。企业微信名称可以是昵称或备注；非交互地显式指定名称不匹配的 `--chat-id --yes` 时，必须追加 `--allow-name-mismatch`。

使用 Moyin 数据库中的学生内部 `student_accounts.id` 发起配对。下面的 `12` 仅为内部账号示例，不能填学号。工具在同一次交互中查询、展示单聊、选择序号并确认名称和账号，避免跨命令复用会话序号时因排序变化发错人；发送前再核对当次列表。不要按姓名自动猜测账号，也不要把企微 `from.userid` 当作 CLI 的 `chat_id`：

可按学生真实学号只读查询内部账号和已有企微绑定。修改下面 `student_no` 和 `channel_id` 为当前配置值；输出的 `account_id` 用于配对，`user_id` 用于测试/撤销，不是 CLI `chat_id`：

```bash
docker exec -i moyin-integration-backend-1 python - <<'PY'
import sqlite3
student_no = "202408764301"
channel_id = "wecom-main-01"
with sqlite3.connect("file:/app/storage/app.db?mode=ro", uri=True) as db:
    rows = db.execute("""
        SELECT a.id, a.student_no, b.wecom_user_id
        FROM student_accounts a
        LEFT JOIN wecom_identity_bindings b
          ON b.account_id = a.id AND b.account_role = 'student'
         AND b.platform = 'wecom_ai_bot' AND b.corp_id = ? AND b.status = 'active'
        WHERE a.student_no = ? AND a.status = 'active' AND a.account_kind = 'normal'
    """, (channel_id, student_no)).fetchall()
    for account_id, account, user_id in rows:
        print({"account_id": account_id, "student_no": account, "user_id": user_id})
    if not rows:
        print("未找到已注册且启用的学生账号")
PY
```

```bash
docker exec -it moyin-integration-astrbot-1 \
  python /opt/moyin/app/deploy/wecom_cli_pair.py pair --account-id 12
```

也可以直接指定当前会话 ID。非交互指定的会话姓名匹配失败时，管理员必须显式允许名称差异：

```bash
docker exec -it moyin-integration-astrbot-1 \
  python /opt/moyin/app/deploy/wecom_cli_pair.py pair \
  --account-id 12 \
  --chat-id '<sessions 中的单聊 chat_id>' \
  --allow-name-mismatch \
  --yes
```

配对消息发出后，学生先完成 `/moyin bind <绑定码>`，再在同一个企业微信私聊中发送（两种码用途不同）：

```text
/moyin notify <管理员消息中的24位配对码>
```

管理员可发送一条真实测试消息验证配对。此操作需要显式 `--yes`：

```bash
docker exec moyin-integration-astrbot-1 python /opt/moyin/app/deploy/wecom_cli_pair.py \
  test --user-id '<Moyin 绑定返回的企业微信 from.userid>' --account-id 12 --yes
```

撤销时只删除本地通知配对，不会删除 Moyin 账号：

```bash
docker exec moyin-integration-astrbot-1 python /opt/moyin/app/deploy/wecom_cli_pair.py revoke --user-id '<from.userid>'
```

预检和单人测试通过后，把插件 `notification_worker_enabled` 改为 `true` 并重载插件或重启 AstrBot。CLI 模式强制一次只领取一条事件，`notification_claim_limit` 在此模式下不生效；它不影响其他平台原有的批量设置。

## 验收边界

预检和离线测试不能证明企业微信后台真实可达。端到端验收必须由同一个已授权 Bot 完成：学生私聊机器人、管理员配对、学生消费配对码、Moyin 发布一个流程并观察单聊通知。通知只在 CLI 当次会话列表中能重新核对到唯一单聊时发送；会话不在列表、授权失效或限流时进入 Moyin 现有重试和死信流程。发送成功但确认响应丢失仍可能重复，这是 Outbox 的 at-least-once 语义。

Worker 一次领取一条事件并串行限频，默认每轮成功或失败后等待 15 秒，同一发送器两次发送至少间隔 3 秒，包含身份查询的生产投递至多 80 秒。后端使用默认 120 秒租约，不要缩短到投递预算以下。三十名学生在默认设置下约需 7.5 分钟加网络耗时。未配对或当前会话缺失会退避重试，默认最多 8 次后进入死信；不会无限等待，也不会自动回退到群 Webhook。试点每个 Bot 只启一个 Worker，管理员配对/测试时先关闭 Worker，避免多个进程各自限频造成并发发送。更换 CLI 凭据或 Bot ID 前也先停止 Worker，完成授权和 `preflight` 后再启动。

配对数据库包含学生与收件人的映射，应与 AstrBot 数据一并受控备份。插件解绑/重新绑定会撤销该用户的本地通知配对；后台撤销或换绑后，生产投递还会重新核对 Moyin 当前的 `accountId` 和 `bindingId`。单人 `test` 是管理员确认后发送的固定测试消息，不会改变 Outbox 状态。已有 `sent` 事件不会因切换传输自动补发，验收请发布一条新任务。
