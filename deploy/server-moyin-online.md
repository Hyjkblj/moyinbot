# 103.24.219.125 / moyin.online 部署命令

本方案假设服务器已有 Docker、Docker Compose 和 Nginx，使用 Nginx 终止 HTTPS，Docker 只启动 `backend`、`frontend`、`astrbot`。不要同时启动 `caddy` 服务。默认入口为 AstrBot 的个人微信 `weixin_oc` 长轮询，不需要公网微信回调；Moyin 使用 `https://moyin.online` 提供 H5 和 API。旧企业微信回调仍可按兼容配置启用。

## 0. 变量与 DNS

在域名服务商添加：

```text
moyin.online.  A  103.24.219.125
```

删除指向其他服务器的旧 A/AAAA 记录。本服务器 SSH 用户记录为 `root`；不要把密码、API Key、Secret 写入命令历史。

## 1. 连接并确认系统

```bash
ssh root@103.24.219.125
set -Eeuo pipefail
export APP_ROOT=/opt/moyin
export DEPLOY_USER="$(id -un)"
export MOYIN_DOMAIN=moyin.online

uname -a
docker version
docker compose version
sudo nginx -t
df -hT / /var /var/lib/docker /var/lib/containerd 2>/dev/null || true
docker system df
```

如果 Docker daemon 没有运行：

```bash
sudo systemctl enable --now docker
docker info
```

Debian/Ubuntu 服务器先补齐上传和安装 Miniconda 所需工具：

```bash
sudo apt-get update
sudo apt-get install -y curl ca-certificates rsync
```

首次构建镜像前建议保留至少 10 GB 可用空间。空间不足时，只清理 Docker 构建缓存和悬空镜像；不要直接执行带 `--volumes` 的全量 prune，也不要删除其他项目的停止容器或数据卷。

## 2. 安装独立 Conda 环境

生产服务由 Docker 运行，Conda 用于服务器上的 Python 诊断、迁移和回归命令；不要把依赖装进系统 Python 或 `base`。

```bash
sudo install -d -o "$DEPLOY_USER" -g "$DEPLOY_USER" "$APP_ROOT"
if [ ! -x "$APP_ROOT/miniconda3/bin/conda" ]; then
  sudo -u "$DEPLOY_USER" curl -fL --retry 3 \
    -o "$APP_ROOT/Miniconda3.sh" \
    https://repo.anaconda.com/miniconda/Miniconda3-latest-Linux-x86_64.sh
  sudo -u "$DEPLOY_USER" bash "$APP_ROOT/Miniconda3.sh" -b -p "$APP_ROOT/miniconda3"
  rm -f "$APP_ROOT/Miniconda3.sh"
fi

if ! "$APP_ROOT/miniconda3/bin/conda" env list | grep -Eq '^[[:space:]]*moyin-server-check[[:space:]]'; then
  "$APP_ROOT/miniconda3/bin/conda" create \
    -n moyin-server-check \
    --override-channels -c conda-forge \
    python=3.11 -y
fi
"$APP_ROOT/miniconda3/bin/conda" run -n moyin-server-check python --version
"$APP_ROOT/miniconda3/bin/conda" run -n moyin-server-check python -m pip --version
```

如果服务器是 ARM64，不要使用上面的 x86_64 安装器；先用 `uname -m` 确认架构并选择对应 Miniconda 包。

## 3. 上传当前本地代码

当前集成代码包含本地未提交改动，不能只在服务器执行远端仓库的 `git clone`。先把代码上传到 SSH 用户的家目录，避免直接写入通常由 root 管理的 `/opt`：

```powershell
ssh root@103.24.219.125 'rm -rf "$HOME/moyin-source"'
scp -r D:\Develop\Project\MoyinBot\moyin root@103.24.219.125:~/moyin-source
```

回到服务器：

```bash
sudo rsync -a --exclude 'backend/.env' --exclude 'deploy/.env.integration' \
  --exclude 'backend/storage/*' --exclude 'backend/scripts/*' --exclude 'deploy/astrbot-data/*' \
  "$HOME/moyin-source/" "$APP_ROOT/app/"
rm -rf "$HOME/moyin-source"
cd "$APP_ROOT/app"
```

如果已有生产数据，先做备份并人工核对；尤其不要覆盖 `backend/storage`、`backend/scripts`、`backend/.env`、`deploy/.env.integration` 和 `deploy/astrbot-data`。

## 4. 创建配置与密钥

```bash
cd "$APP_ROOT/app"
cp -n backend/.env.example backend/.env
cp -n deploy/integration.env.example deploy/.env.integration
chmod 600 backend/.env deploy/.env.integration
nano backend/.env
```

在 `backend/.env` 至少填写：

```dotenv
APP_ENV=production
SESSION_COOKIE_SECURE=true
BOT_PUBLIC_BASE_URL=https://moyin.online
BOT_API_KEY=<至少32字节的随机值>
SUPER_ADMINS='[{"name":"管理员姓名","account":"00001","password":"首次管理员密码"}]'
AUDIT_CONFIG_ENCRYPTION_KEY=<Fernet密钥>
OSS_ENDPOINT=<私有OSS的HTTPS Endpoint>
OSS_BUCKET=<Bucket名称>
OSS_ACCESS_KEY_ID=<最小权限RAM账号>
OSS_ACCESS_KEY_SECRET=<RAM Secret>
```

生成随机值后通过安全渠道填入文件，不要把真实值粘贴进工单：

```bash
openssl rand -hex 32
openssl rand -base64 32
```

编辑 `deploy/.env.integration`：

```dotenv
MOYIN_DOMAIN=moyin.online
ASTRBOT_DOMAIN=moyin.online
BOT_API_KEY=<与backend/.env完全相同的值>
BOT_SSO_TTL_SECONDS=300
# 兼容旧部署字段；新绑定码未使用前长期有效，此值不控制新码。
BOT_BIND_CODE_TTL_SECONDS=900
ASTRBOT_IMAGE=soulter/astrbot:<已验收的固定tag或digest>
```

不要使用 `latest` 作为正式版本。`BOT_API_KEY` 两边只用于 HMAC 签名，插件请求不发送明文密钥。

配置项说明：

- 数据库不需要单独购买或配置 MySQL。Compose 会把 SQLite 数据库放在 `backend/storage/app.db`，并通过容器内的 `/app/storage` 使用；首次启动前只需确保 `backend/storage` 可写。
- OSS 的四项 `OSS_ENDPOINT`、`OSS_BUCKET`、`OSS_ACCESS_KEY_ID`、`OSS_ACCESS_KEY_SECRET` 是文件上传、作业附件和下载链接的必要配置。Bucket 建议设为私有，AccessKey 使用只允许目标 Bucket 和 `coze/files/*` 的 RAM 用户。
- `SUPER_ADMINS` 中的 `account` 必须是 5 位工号，首次密码长度为 8 至 128 位。已有管理员不会因修改环境变量而重置密码。
- `AUDIT_CONFIG_ENCRYPTION_KEY` 必须是有效的 Fernet 密钥；可用 `python3 -c "import base64,os; print(base64.urlsafe_b64encode(os.urandom(32)).decode())"` 生成。配置模型卡后不要更换，否则无法解密已保存的模型凭据。
- `ALIYUN_PNVS_*` 只有启用阿里云号码认证、短信绑定或找回密码时才填写；不启用短信功能可以留空。
- `BOT_API_KEY` 是 Moyin 后端与 AstrBot 插件之间的 HMAC 服务密钥，不是 DeepSeek API Key；它必须在后端 `.env` 和 AstrBot 插件配置中保持一致。
- DeepSeek 对话模型和个人微信扫码登录在 AstrBot 管理后台配置，不写入 `deploy/.env.integration`。AstrBot 插件中的 `moyin_base_url` 填 `http://backend:8000`，`bot_api_key` 填与后端相同的 `BOT_API_KEY`，并填写约定的 `channel_id`。
- 如果还要让 Moyin 的文档审核使用 DeepSeek，可在 `backend/.env` 另行填写 `DEEPSEEK_API_URL`、`DEEPSEEK_API_KEY`、`DEEPSEEK_MODEL`；这与 AstrBot 的对话模型配置相互独立。

## 5. Docker 只启动三个服务

先准备宿主机数据目录及权限：

```bash
cd "$APP_ROOT/app"
mkdir -p backend/storage backend/scripts deploy/astrbot-data
sudo chown -R 10001:10001 backend/storage backend/scripts
sudo chmod -R u+rwX backend/storage backend/scripts
```

创建 Nginx 专用 Compose 覆盖文件：

```bash
cat > deploy/docker-compose.nginx.yml <<'YAML'
services:
  backend:
    ports:
      - "127.0.0.1:18000:8000"
  frontend:
    ports:
      - "127.0.0.1:18080:80"
  astrbot:
    ports:
      - "127.0.0.1:16185:6185"
      - "127.0.0.1:16195:6195"
  caddy:
    profiles: [caddy]
YAML

docker compose --env-file deploy/.env.integration \
  -f deploy/docker-compose.integration.yml \
  -f deploy/docker-compose.nginx.yml config --quiet
```

首次启动选择下面两种方式之一，不要同时执行。已有 `deploy/astrbot-data` 时直接使用普通启动方式；一次性密码变量不会替换已经存在的 AstrBot 密码。

普通启动：

```bash
docker compose --env-file deploy/.env.integration \
  -f deploy/docker-compose.integration.yml \
  -f deploy/docker-compose.nginx.yml \
  up -d --build backend frontend astrbot
```

如果希望首次初始化时自定义 AstrBot 管理密码，在第一次启动时使用下面命令：

```bash
read -rsp 'AstrBot dashboard password: ' ASTRBOT_DASHBOARD_INITIAL_PASSWORD; echo
cat > deploy/astrbot-password.once.yml <<'YAML'
services:
  astrbot:
    environment:
      ASTRBOT_DASHBOARD_INITIAL_PASSWORD: ${ASTRBOT_DASHBOARD_INITIAL_PASSWORD:?set password}
YAML
export ASTRBOT_DASHBOARD_INITIAL_PASSWORD
docker compose --env-file deploy/.env.integration \
  -f deploy/docker-compose.integration.yml \
  -f deploy/docker-compose.nginx.yml \
  -f deploy/astrbot-password.once.yml \
  up -d --build backend frontend astrbot
unset ASTRBOT_DASHBOARD_INITIAL_PASSWORD
rm -f deploy/astrbot-password.once.yml
```

统一检查：

```bash
docker compose --env-file deploy/.env.integration \
  -f deploy/docker-compose.integration.yml \
  -f deploy/docker-compose.nginx.yml ps
```

确认 `backend` 健康后再继续；不要执行不带服务名的 `up -d`，否则可能启动 Caddy 并与宿主 Nginx 抢端口。

## 6. Nginx 与 HTTPS

先安装 Certbot（已有 Nginx 不要重复安装）：

```bash
sudo apt-get update
sudo apt-get install -y certbot python3-certbot-nginx
sudo mkdir -p /var/www/certbot /var/www/moyin-wecom-verify
sudo chown -R www-data:www-data /var/www/certbot /var/www/moyin-wecom-verify
```

第一次先写 HTTP 校验站点：

```bash
sudo tee /etc/nginx/sites-available/moyin.online >/dev/null <<'NGINX'
server {
    listen 80;
    listen [::]:80;
    server_name moyin.online;
    location /.well-known/acme-challenge/ { root /var/www/certbot; }
    location / { return 301 https://$host$request_uri; }
}
NGINX
sudo ln -sfn /etc/nginx/sites-available/moyin.online /etc/nginx/sites-enabled/moyin.online
sudo nginx -t && sudo systemctl reload nginx
```

申请证书：

```bash
sudo certbot certonly --webroot -w /var/www/certbot \
  -d moyin.online --agree-tos --no-eff-email \
  --email <你的运维邮箱>
```

将本地模板上传后替换域名模板内容，或在服务器执行：

```bash
scp D:\Develop\Project\MoyinBot\moyin\deploy\nginx-moyin.online.conf.template \
  root@103.24.219.125:/tmp/moyin.online.nginx
```

服务器执行：

```bash
sudo install -m 644 /tmp/moyin.online.nginx /etc/nginx/sites-available/moyin.online
sudo nginx -t && sudo systemctl reload nginx
```

如果服务器已有同名站点，先备份 `/etc/nginx/sites-available/moyin.online`，不要覆盖未知业务。

## 7. AstrBot 配置

打开服务器管理后台的 SSH 隧道：

```bash
ssh -N -L 16185:127.0.0.1:16185 root@103.24.219.125
```

浏览器访问 `http://127.0.0.1:16185`。在 AstrBot 中安装/启用 `astrbot_plugin_moyin`，配置：

```text
moyin_base_url = http://backend:8000
bot_api_key = 与 backend/.env 相同
channel_id = 管理员为个人微信 Bot 设置的唯一渠道 ID，例如 weixin-main-01
adapter_id = （可选，多个人微信 Bot 时填写 AstrBot 适配器实例 ID）
platform = weixin_oc
notification_worker_enabled = false  # 企业微信使用 wecom_cli 并完成配对后才开启；个人微信/QQ 按需开启
notification_transport = "astrbot_session"  # 企业微信主动私聊填 wecom_cli
notification_worker_id = worker-1（每个 AstrBot 实例必须唯一）
notification_poll_seconds = 15
notification_claim_limit = 20
```

启用通知 Worker 后，Moyin 会把发布、截止和审核事件放入 Outbox，插件通过受保护 API 领取并使用个人微信适配器发送。若个人微信没有该学生最近互动产生的 `context_token`，事件会按后端退避重试，超过上限进入死信；这不等于手机必达。

在 AstrBot 中新建 `weixin_oc` 个人微信平台，使用手机微信扫码登录。个人微信适配器通过长轮询收发消息，不需要公网 Webhook 回调。

Moyin 插件支持 `weixin_oc`、`qq_official` 和 `wecom_ai_bot` 三种平台，一份配置只启用其中一种。企业微信智能机器人使用统一 Webhook 和 v1 HMAC 请求头；需在插件配置中填写 `platform=wecom_ai_bot`、AstrBot 实例 `adapter_id` 和独立 `channel_id`（例如 `wecom-main-01`）。不需要真实企业 ID；后端兼容字段 `X-WeCom-Corp-Id` 会承载这个内部 `channel_id`。群聊只提示转私聊。

企业微信主动私聊使用插件 0.8.0 的独立官方 CLI 发送器，需授权同一个 Bot 并完成学生收件人配对。安装、容器挂载、预检和真机验收命令见 [企业微信主动私聊通知](../docs/wecom-cli-notifications.md)。

升级旧版本时，如果插件配置仍有 `corp_id`，请将它迁移到 `channel_id` 后再重载插件。若同时改用了新的渠道 ID，已有企业微信绑定会留在旧命名空间，学生需要重新获取绑定码并绑定。

Moyin H5 仍使用公网 HTTPS 地址：

```text
https://moyin.online
```

此地址用于网页登录和 SSO，不是个人微信消息回调地址。

## 8. 验收

```bash
curl -fsS https://moyin.online/api/health
curl -I https://moyin.online/
curl -i https://moyin.online/api/bot/me
docker compose --env-file deploy/.env.integration \
  -f deploy/docker-compose.integration.yml \
  -f deploy/docker-compose.nginx.yml logs --tail=100 backend frontend astrbot
```

预期：health 和首页为 200；公网直接访问 `/api/bot/me` 为 404；容器内 AstrBot 才能通过 HMAC 调用服务接口。然后使用一个管理员、一个教师和两个测试学生验证绑定、查询、H5、提交和审核。

## 9. 停止、回滚与备份

```bash
cd "$APP_ROOT/app"
docker compose --env-file deploy/.env.integration \
  -f deploy/docker-compose.integration.yml \
  -f deploy/docker-compose.nginx.yml stop backend frontend astrbot

sudo tar -czf "$APP_ROOT/moyin-backup-$(date -u +%Y%m%dT%H%M%SZ).tgz" \
  backend/storage backend/scripts deploy/astrbot-data backend/.env deploy/.env.integration
```

备份前先停写；OSS 附件需要单独备份。当前 SQLite 与进程内审核 Worker 只适合单机试点，不要直接启动多个后端副本。
