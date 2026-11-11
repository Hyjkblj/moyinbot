# 企微单机器人主动通知与管理员直接配对

适用于当前单台服务器、单 AstrBot 和单企微 Bot。入站仍由原适配器处理，通知复用固定 `wecom-cli 1.3.4`、原本地配对库与业务 Outbox。保持现有 AstrBot 版本及凭据。

## 当前增量

- `pair-direct`：管理员登录后选择并独立核实精确单聊，直接保存映射；不发送消息、不改变订阅，学生免发第二次配对码。
- `status`：管理员查看该学生当前绑定与通知映射是否一致。
- `pair`：保留原发挑战码语义，学生 `/moyin notify <code>` 确认，十分钟有效。
- `revoke/test`：需要管理员交互登录；测试固定文案，不再接受任意 `--text`。

配对库在原 `pairings` 增加 `binding_id/bound_at/confirmed_by/confirmed_at`，不增加表。旧映射保留，但缺绑定快照时拒发，需管理员重新核对或学生重新消费挑战。

## 执行前

在面板关闭通知 Worker 并重载墨印插件，让关闭状态生效；配对、撤销和测试期间保持关闭。工具检查配置开关，无法证明旧插件进程已加载该配置，因此不能只改文件不重载。

使用当前插件配置及同一服务器账号。原生部署命令：

```bash
MOYIN_ABPY="$HOME/moyin/envs/moyin-astrbot/bin/python"
MOYIN_PLUGIN_CFG="$HOME/moyin/astrbot/data/config/astrbot_plugin_moyin_config.json"
MOYIN_PAIR_TOOL="$HOME/moyin/deploy/wecom_cli_pair.py"
read -r -p '学生内部 account_id（不是学号）：' MOYIN_TEST_ACCOUNT_ID
PYTHONNOUSERSITE=1 "$MOYIN_ABPY" -B "$MOYIN_PAIR_TOOL" \
  --config "$MOYIN_PLUGIN_CFG" preflight
```

预检不发消息，但会初始化/升级配对库、可能刷新凭据。已有正确 CLI 授权不重复初始化。教师登录复用现有姓名、五位工号和密码，密码隐藏输入、Cookie 仅在进程内，结束时退出会话；仅当前有效且已改初始密码的 `super_admin` 可办理。

教师接口使用插件配置的后端地址；仅允许 HTTPS 或 IP 字面量的服务器本机 loopback。生产 Secure Cookie 在 HTTP loopback 下由工具只向同一固定地址传递，不修改全局 Cookie 设置、不跟随重定向、不使用系统代理。

## 直接配对

```bash
PYTHONNOUSERSITE=1 "$MOYIN_ABPY" -B "$MOYIN_PAIR_TOOL" \
  --config "$MOYIN_PLUGIN_CFG" pair-direct --account-id "$MOYIN_TEST_ACCOUNT_ID"
```

工具显示学生和当前 single 会话，选择后显示精确 `chat_id`。管理员须填写独立核验依据并输入 `yes`，确认后再次核对当前账号绑定和单聊，才提交本地事务。昵称相同、学号相同或教师认识学生都不足以证明该不透明 `chat_id` 对应本人。

如果不能独立辨认精确会话，请取消并使用下节挑战方式。当前尚未核实官方稳定 `userId ↔ chatId` 字段；工具不会自动同名绑定，也不会假定两种 ID 相等。人工依据是可信管理员的声明，不是程序完成的官方身份验证。

成功输出 `PAIRING_CONFIRMED` 和 `MESSAGES_SENT=0`。查状态：

```bash
PYTHONNOUSERSITE=1 "$MOYIN_ABPY" -B "$MOYIN_PAIR_TOOL" \
  --config "$MOYIN_PLUGIN_CFG" status --account-id "$MOYIN_TEST_ACCOUNT_ID"
```

状态只说明当前映射，不等于 Worker 已开启或实际送达。工具是可信本机运维入口；能够修改配对库的服务器操作者可绕过工具，日志不是防篡改审计。

## 原挑战路径

```bash
PYTHONNOUSERSITE=1 "$MOYIN_ABPY" -B "$MOYIN_PAIR_TOOL" \
  --config "$MOYIN_PLUGIN_CFG" pair --account-id "$MOYIN_TEST_ACCOUNT_ID"
```

此命令会发送真实挑战码。学生在已完成账号绑定的同 Bot 私聊执行 `/moyin notify <code>`。两条路径写入同一配对库并核对当前绑定快照。直接配对和撤销会清理关联旧挑战，避免旧码恢复已撤销关系。

## 订阅、测试与撤销

配对不自动打开订阅。当前企微 CLI 投递要求明确开启记录；缺记录、已退订、日额度配置为零或免打扰时不发送。学生可用已有自然语言“开启这个机器人的作业通知”开启，保留现有偏好；显式 `/moyin notifications on` 则沿用现有命令默认设置。

已核对本人入站 `userId` 后，管理员可显式测试：

```bash
read -r -p '该学生当前企微入站 userId：' MOYIN_TEST_USER_ID
PYTHONNOUSERSITE=1 "$MOYIN_ABPY" -B "$MOYIN_PAIR_TOOL" \
  --config "$MOYIN_PLUGIN_CFG" test --account-id "$MOYIN_TEST_ACCOUNT_ID" \
  --user-id "$MOYIN_TEST_USER_ID" --yes
```

测试重新登录管理员、核对当前学生绑定与配对快照，检查订阅、免打扰和非零额度，只发送固定非敏感文案。测试不领取业务 Outbox，不占用业务事件日额度记录；管理员控制测试次数。正式业务仍通过后端日额度、实时来源检查和租约规则。

撤销时使用现有参数，并交互登录及确认：

```bash
PYTHONNOUSERSITE=1 "$MOYIN_ABPY" -B "$MOYIN_PAIR_TOOL" \
  --config "$MOYIN_PLUGIN_CFG" revoke --user-id "$MOYIN_TEST_USER_ID"
```

没有已保存映射时，按 userId 无法定位未消费挑战；工具会拒绝并要求改用 `revoke --chat-id <精确会话ID>`，后者可清理该单聊未消费挑战。撤销不能召回已提交企微的消息。

## 真实业务验收与恢复

开启唯一 Worker 前盘点整个渠道历史 pending/leased 和未摄取事件，一次领取一条不限制收件人为当前学生。创建仅学生 A 可访问、无截止日期的独立测试流程，正常发布，核对 A 实际私聊收件、B/群未收与相同事件的 Outbox `sent/sentAt/attempts`、租约清除及 ack。

发送前重查当前账号、入站绑定快照和当前唯一 single 会话。重绑或旧空快照拒绝发送；CLI 限流/授权/会话失败遵循现有重试，外部发送后确认丢失仍可能重复，不承诺恰好一次。

运维日志为配对库同目录 `wecom_pairings.operations.jsonl`，包含操作者、时间、内部学生 ID、动作及人工依据；不写密钥和原始企微标识。若日志落盘失败，会明确提示；已完成映射不因此回滚，请查询状态。

应用备份仍需 SQLite＋扩展 JSON 配套；独立配对库另用 SQLite 在线备份或停止写入后备份，不只复制活跃 WAL 主文件。恢复旧库可能带回已撤销映射，因此恢复期间必须关闭 Worker 并逐条重验后再开放。最新删除账本不得被旧备份覆盖。

详细范围见[单机器人方案](./student-transparent-notification-binding-plan-2026-11-11.md)。
