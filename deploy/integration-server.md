# Moyin × AstrBot 企业微信服务器部署（v1 兼容方案）

> 企业微信智能机器人 `wecom_ai_bot` 现已支持 Moyin 私聊命令，使用 v1 HMAC 和统一 Webhook；个人微信 `weixin_oc` 仍使用精简的 v2 协议和长轮询。本文记录企业微信部署，个人微信部署请参考 `server-moyin-online.md`。

本文给出一期试点的部署模板，尚不代表已在真实服务器或企业微信环境完成验收。原有 `docker-compose.yml` 只部署 Moyin 的 HTTP 入口；这里使用独立文件，不覆盖现有部署。

## 选定方案与域名

采用 Ubuntu 24.04 LTS、Docker Engine / Compose v2、Caddy 自动 HTTPS、Moyin 与 AstrBot 两个独立服务。试点建议 4 核、8 GB 内存、至少 100 GB SSD。审核文档较多时，按实测增加内存和磁盘；模型通过外部 API 调用，不在本机部署模型权重。

配置两个域名的 A 记录指向服务器固定公网 IP：

| 地址 | 用途 |
|---|---|
| `moyin.example.com` | Moyin H5 和 `/api/*`，同源 Cookie 登录 |
| `astrbot.example.com/callback/command` | 企业微信自建应用回调，转发到 AstrBot 的 `6195` |
| `astrbot.example.com/api/platform/webhook/<platform-id>` | 企业微信智能机器人统一 Webhook，转发到 AstrBot 的 `6185` |
| `127.0.0.1:6185` | AstrBot 管理后台，仅服务器本地，使用 SSH 隧道访问 |

一期支持两种企业微信入口，必须按 AstrBot 日志显示的模式填写回调地址：自建应用 `wecom` 使用 `/callback/command` 转发到 `6195`；企业微信智能机器人统一 Webhook 使用 `/api/platform/webhook/<platform-id>` 转发到 `6185`。统一 Webhook 的 `<platform-id>` 是 AstrBot 日志生成的实际 ID，例如 `45851948ae114b4c`，不能保留尖括号占位符。公网 URL 应使用 HTTPS 域名；`http://公网IP:6185` 不可用，因为 `6185/16185` 只绑定服务器回环地址。域名也用于 H5 链接及企业微信后台可信域名配置。若使用中国大陆服务器，先确认域名备案、云厂商和企业微信域名校验要求；证书签发不等于备案或平台校验完成。

公网仅开放 `80/443` 和限制来源的 SSH 端口。`8000`、`6195` 不映射宿主机公网，`6185` 只绑定服务器回环。不要把 WebUI 端口当成企业微信回调端口。

Caddy 会对公网的 `/api/bot/bind/consume`、`/api/bot/me`、`/api/bot/student/*`、`/api/bot/unbind`、`/api/bot/sso-url` 返回 404，仅允许 AstrBot 通过容器网络调用这些服务接口。浏览器需要的 `/api/bot/sso/consume`、登录教师使用的 `/api/bot/bind-codes` 和管理撤销接口仍由后端权限保护。所有公开 `/api/bot/*` 请求还受到 Caddy 的 `64KB` 请求体限额，在 FastAPI 解析 JSON 前拦截过大内容；后端签名、账号和角色校验仍不可省略。

## 部署前提

- 已安装 Docker Engine 和 Compose v2，Docker daemon 正常运行。
- 两个域名 DNS 生效，80/443 可到达服务器；关闭无效 AAAA 记录，避免证书验证失败。
- 已取得企业微信智能机器人的 Token、EncodingAESKey 和管理员配置权限。该模式不要求提供企业 Corpid；企业微信后台仍按实际机器人类型要求完成凭据配置。
- Moyin / AstrBot 当前代码已通过 PRD 上线门槛中的安全和业务测试。
- 不并行运行旧 Moyin 实例写同一份 SQLite；使用单后端进程，不增加 Uvicorn worker。

服务器使用容器隔离应用依赖，无需把 Python 包装进系统 Python。本地开发与测试使用 D 盘的两个独立 Miniconda 环境；不要在 `base` 环境执行 `pip install`，也不要使用 C 盘下载/临时缓存。运行 `deploy/run_isolated.ps1` 会禁用用户 site，并将缓存和 TEMP/TMP 固定到 D 盘，操作示例见 [PRD](../docs/astrbot-moyin-wecom-prd.md)。本文未替部署者执行系统安装、镜像下载或启动。

前后端构建统一使用 Node `24.18.0`、npm `11.16.0` 和 `npm ci`。2026-10-31 已从 [Docker Hub Node 标签元数据](https://hub.docker.com/v2/repositories/library/node/tags/24.18.0-bookworm-slim) 核实 `24.18.0-bookworm-slim` 存在，默认固定其清单 digest `sha256:6f7b03f7c2c8e2e784dcf9295400527b9b1270fd37b7e9a7285cf83b6951452d`。这只验证标签元数据，不代表已拉取或构建镜像。Dockerfile 仍会校验实际 Node/npm 版本，覆盖 `NODE_IMAGE` 时也必须保持版本一致；升级需要同步两份 Dockerfile 与项目安装脚本后重新验收。

## 配置和启动

以下命令在 **Moyin 仓库根目录**执行，部署用户应具有 Docker 使用权限。

```bash
cp backend/.env.example backend/.env
cp deploy/integration.env.example deploy/.env.integration
chmod 600 backend/.env deploy/.env.integration
```

已有配置时先保留和核对，不覆盖现有 `backend/.env`。在 `backend/.env` 配置真实的管理员初始化、`AUDIT_CONFIG_ENCRYPTION_KEY`、OSS 等业务参数。容器使用 `env_file` 读取它；`APP_ENV`、Cookie、数据库路径和 Bot 参数由 Compose 统一覆盖。

后端以 UID/GID `10001:10001` 运行。首次启动前，确认命令所在目录和目标路径均是本项目；为挂载的数据和可编辑审核脚本目录设置该账号的写权限：

```bash
sudo chown -R 10001:10001 backend/storage backend/scripts
sudo chmod -R u+rwX backend/storage backend/scripts
```

迁移旧数据时先停止旧实例、备份，再执行权限调整；不要对整个仓库递归更改权限，也不要以 `chmod 777` 绕过问题。Dockerfile 中的所有权无法覆盖宿主机 bind mount 的权限，所以挂载目录不可省略此检查。应用源码和已安装依赖保持只读；审核配置会写入 `backend/scripts`，因此该目录持久挂载并纳入备份。LibreOffice 使用非 root 用户的 home 和系统临时目录，实际转换仍需运行验收；不要对整个容器启用只读文件系统而不配置相应可写目录。

在 `deploy/.env.integration` 填写真实域名，生成高强度 `BOT_API_KEY`，仅配置在该文件与 AstrBot 插件中。示例命令：

```bash
python -c 'import secrets; print(secrets.token_urlsafe(32))'
```

生产应使用已验收 AstrBot 镜像的固定 digest。首次测试可手动拉取候选镜像，记录实际 digest 后将 `ASTRBOT_IMAGE` 改为 `soulter/astrbot@sha256:...`。示例中的 `latest` 仅方便准备，不作为生产版本锁定依据。

```bash
docker compose --env-file deploy/.env.integration -f deploy/docker-compose.integration.yml config --quiet
docker compose --env-file deploy/.env.integration -f deploy/docker-compose.integration.yml up -d --build
docker compose --env-file deploy/.env.integration -f deploy/docker-compose.integration.yml ps
docker compose --env-file deploy/.env.integration -f deploy/docker-compose.integration.yml logs --tail=100 backend astrbot caddy
```

不要将 `config` 的完整输出粘贴到公开日志或工单，它会展开环境变量中的密钥。Caddy 使用域名自动申请证书并存储在 `deploy/caddy-data`；签发前提是 DNS 和网络条件正确。

SSO Token 位于 URL 查询参数中。后端镜像已用 `--no-access-log` 关闭 Uvicorn 访问日志，Caddy 模板未启用访问日志，避免默认记录完整 SSO URL。业务审计仅保留非敏感标识；如需另加网关、监控或 APM，必须先过滤查询参数、绑定码和签名。AstrBot 自身的消息日志、模型会话和长期记忆可能保存含绑定码或 SSO 链接的原始命令/回复，需按所部署版本实际设置关闭或脱敏这些命令记录和记忆入库，再做检查；当前没有真实 AstrBot 端到端证据，不能声称该层泄露风险已消除。

## 配置 AstrBot 与企业微信

在自己的电脑打开 SSH 隧道，再访问 `http://127.0.0.1:6185`：

```bash
ssh -L 6185:127.0.0.1:6185 deploy-user@your-server
```

首次后台密码按容器启动日志取得并修改。插件以只读挂载方式提供给 AstrBot，不通过插件商店覆盖该目录；更新插件后重启 AstrBot。

插件配置：

| 字段 | 值 |
|---|---|
| `moyin_base_url` | `http://backend:8000`，容器内服务地址 |
| `bot_api_key` | 与 `deploy/.env.integration` 中 `BOT_API_KEY` 一致，至少 32 字节 |
| `channel_id` | 管理员为该机器人设置的稳定唯一渠道 ID，例如 `wecom-main-01`；不需要真实企业 ID |
| `platform` | `wecom_ai_bot`（企业微信智能机器人） |
| `adapter_id` | AstrBot 中所选企业微信适配器实例的 ID，必须完全一致 |

旧版本配置若包含 `corp_id`，升级前请把它迁移到 `channel_id`，或为该机器人设置新的唯一渠道 ID；后端已有绑定记录仍按旧命名空间保存，切换渠道 ID 后需要重新发绑定码并绑定。

插件先校验消息来自配置的 `platform` 与 `adapter_id`，再使用企业微信智能机器人消息中的 `from.userid` 作为用户身份，并用固定 `channel_id` 完成 Moyin 内部隔离；群聊只提示私聊，不返回账号、作业和 SSO 链接。为兼容现有后端，签名请求仍带有名为 `X-WeCom-Corp-Id` 的请求头，但其值是 `channel_id`，不是企业 Corpid。企业微信智能机器人入站仍使用统一 Webhook；学生级主动通知必须另行安装固定版本 `wecom-cli`，配置独立凭据和 `notification_transport=wecom_cli`，不能把群推送 Webhook 当作个人投递。不要在 AstrBot 容器中把 Moyin 地址填成 `localhost:8000`。

服务协议使用 HMAC-SHA256，对 HTTP 方法、原始请求路径/查询、请求体摘要、企业/用户/渠道身份、时间戳和随机 nonce 签名，通过 `X-Moyin-Bot-Signature`、`X-Moyin-Bot-Timestamp`、`X-Moyin-Bot-Nonce` 等请求头发送；**不发送原始 `BOT_API_KEY`，不再使用 `X-Moyin-Bot-Key`**。两端共用的秘密只用于本地计算签名，服务器拒绝过期和重放请求。请保持主机时间同步，密钥轮换时同步更新后端与插件；HMAC 不加密请求内容，因此服务仍仅通过容器私网调用，跨主机部署时改用受控私网 HTTPS/mTLS。

在 AstrBot 新建 `wecom_ai_bot` 平台，填写企业微信智能机器人名称、Token 和 EncodingAESKey，连接模式选择 `webhook`，回调监听地址设为 `0.0.0.0`。保持统一 Webhook 开启，并使用 AstrBot 日志给出的 `/api/platform/webhook/<platform-id>` 路径。在企业微信后台填写：

```text
https://astrbot.example.com/callback/command
```

统一 Webhook 模式填写下面的地址，保留实际平台 ID：

```text
https://astrbot.example.com/api/platform/webhook/45851948ae114b4c
```

按平台要求配置可信 IP 为实际出网 IP，并完成可信域名验证。回调域名仅公开 `/callback/command`、`/api/platform/webhook/<platform-id>` 和下文的官方校验文件，其余路径返回 404，管理后台通过 SSH 隧道访问。上述验证需要真实凭据，离线 `docker compose config` 不能替代。

插件配置示例：

```text
platform = wecom_ai_bot
adapter_id = Moyin1qx（AstrBot 企业微信智能机器人实例 ID）
channel_id = wecom-main-01
notification_worker_enabled = false
notification_transport = "astrbot_session"
```

企业微信智能机器人需要学生级主动私聊时，使用独立的 `wecom-cli` 发送器；固定群消息推送 Webhook 不能替代学生单聊。安装 CLI、授权、挂载和配对命令见 [企业微信主动私聊通知指南](../docs/wecom-cli-notifications.md)。生产环境先保持 `notification_worker_enabled = false`，完成 CLI `preflight` 和一名学生的真实配对测试后再开启；更换凭据前先停止 Worker。

服务器更新后，可在 AstrBot 容器内运行 `python - < deploy/check_wecom_ai_trial.py`。预期输出 `WECOM_AI_V1_AUTH_OK` 和 `PREFLIGHT_OK`。这只验证签名和配置，不代替企业微信前台私聊验收。

## 企业微信可信域名文件

企业微信后台若要求下载 `WW_verify_*.txt`，保留原始文件名和文件内容，按被校验的域名分别放置：

| 校验域名 | 宿主机目录 |
|---|---|
| `moyin.example.com` | `deploy/wecom-verify/moyin/` |
| `astrbot.example.com` | `deploy/wecom-verify/astrbot/` |

例如后台给出的真实文件名为 `WW_verify_Abc123.txt`，上传后检查 `https://moyin.example.com/WW_verify_Abc123.txt` 是否返回原始文本，再点击平台验证。示例文件名不能用于代替后台生成的文件；需要校验哪个域名，就使用该域名后台要求的文件。

两个目录独立、只读挂载到 Caddy，不经过 Moyin SPA 或 AstrBot。只匹配根路径下 `WW_verify_` 前缀、字母/数字/下划线/短横线后缀的 `.txt` 文件；`file_server` 未启用目录浏览，其他目录文件不会通过此入口公开。文件仅需 Web 服务可读，禁止将密钥、配置或数据库放入这两个目录。若企业微信为 HTTP 与 HTTPS 指定特殊校验条件，按平台实际要求验证，不能把自动 HTTPS 跳转当作平台已通过。

## 数据持久化与备份

| 目录 | 内容 |
|---|---|
| `backend/storage` | SQLite、作业本地文件及其他 Moyin 持久数据 |
| `backend/scripts` | 审核脚本与可编辑审核配置，按版本和数据一起备份 |
| `deploy/astrbot-data` | AstrBot 用户配置、平台凭据、记忆和运行数据 |
| `deploy/caddy-data` | HTTPS 证书和私钥 |
| `deploy/caddy-config` | Caddy 运行配置 |
| `deploy/wecom-verify` | 企业微信官方域名验证文本 |

运行目录已加入 `.gitignore`。`.env` 和 AstrBot 数据含敏感信息，应限制文件权限，备份加密保存。OSS 对象需要独立备份/版本管理，数据库备份不能替代附件备份。

试点采用停写备份保证 SQLite 与本地文件一致。停 `backend` 和 `astrbot` 后打包上述数据及 `.env`，完成后重新启动；备份失败也需恢复服务。迁移时恢复同一代码/镜像版本与数据，再切换 DNS，避免新旧服务器同时写入。应至少完成一次恢复演练，验证作业附件、审核记录和账号映射。

## 验证与已知限制

```bash
curl -fsS https://moyin.example.com/api/health
curl -I https://moyin.example.com/student
curl -I https://astrbot.example.com/
curl -i https://astrbot.example.com/api/platform/webhook/45851948ae114b4c
```

预期健康检查 200、H5 页面 200、回调域名根路径 404；统一 Webhook URL 不应再由 Nginx/Caddy 返回 404，具体状态码和正文由 AstrBot 的签名校验决定。真实回调应通过企业微信后台签名验证，不用不带签名的 GET 结果判定接入成功。最终按 PRD 使用两个学生完成绑定、H5 提交、审核和通知闭环。

- Compose 语法校验不等于镜像构建/运行通过；当前本机没有可用 Docker daemon 时不能声称完成容器验收。
- 本轮已使用官方 Caddy v2.11.7 二进制完成 `adapt --validate` 与 `validate`，摘要经官方清单核对；二进制、日志与临时文件均在 D 盘。该检查不签发真实域名证书，也不代表线上反向代理已运行。
- 当前后端镜像补齐 `scripts`、LibreOffice Writer 和中文字体，仍需真实 DOCX 渲染回归。
- 前后端 `.dockerignore` 排除了 `.env`、数据库、`node_modules` 等本机文件，Python 虚拟环境和运行存储不会进入后端构建上下文。不要用含真实密钥的新目录替换构建上下文。
- 后端非 root、宿主目录权限、企业微信校验文件和 Caddy 请求体限制需要服务器实际验证；静态检查不能证明运行权限正确。
- HTTPS 入口并不自动解决服务签名、教师权限、绑定撤销或通知幂等，这些由应用实现与测试保证。
- SQLite 与进程内 Worker 继续按单机试点使用。规模化前再评估 PostgreSQL、外部任务队列和对象存储，不能直接复制多个后端实例。
