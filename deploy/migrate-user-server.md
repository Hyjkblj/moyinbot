# 从旧 Docker 服务器迁移到无 sudo 的用户服务器

## 已确认环境

- 旧服务器：`root@103.24.219.125`，应用 `/opt/moyin/app`，Docker Compose 后端、前端与 AstrBot。
- 新服务器：`huangwy@111.14.140.133`，SSH 22，无 sudo，可写目录 `/ai/users/huangwy/moyin`。
- 新服务器使用现有 Conda：`/ai/python/miniconda3`。不修改共享 base 和机器人训练环境。
- 已创建 `/ai/users/huangwy/moyin/envs/moyin-backend`（Python 3.11.18）、`/ai/users/huangwy/moyin/envs/moyin-astrbot`（Python 3.12.16）。
- 新服务器 6185 已有其他待确认归属的 AstrBot；新的项目实例拟使用回环地址上的 16185，启动前再次核查端口。
- Nginx 由 root 管理；正式域名入口及 HTTPS 需要管理员配置。

本文先完成迁移预演包的生成与传输，尚不执行正式切换。旧服务恢复后继续产生的数据不在本次快照内，正式迁移前需要最终停写同步。

## 1. 上传导出脚本

在本机 Windows PowerShell 执行：

```powershell
scp "D:\Develop\Project\MoyinBot\moyin\deploy\prepare-user-migration.sh" root@103.24.219.125:/opt/moyin/prepare-user-migration.sh
```

## 2. 在旧服务器生成预演包

在旧服务器 root 终端执行：

```bash
bash /opt/moyin/prepare-user-migration.sh
```

这是独立子脚本，不要使用 `source` 执行，也不需要在交互式 SSH 会话里设置 `set -e`。

脚本先检查空间和容器状态，再完成在线导出。随后短暂停止旧后端和 AstrBot，将完整数据目录打为未压缩快照后立即恢复原服务。压缩与传输在服务恢复后进行。期间前端仍运行，但 API 和微信回复会暂时不可用；暂停时间取决于数据量和磁盘速度。

脚本遇到常规错误或退出信号时会尝试恢复服务；断电、强制杀进程等情况仍需人工检查。若恢复失败，在旧服务器执行：

```bash
cd /opt/moyin/app
docker compose --env-file deploy/.env.integration \
  -f deploy/docker-compose.integration.yml \
  -f deploy/docker-compose.nginx.yml \
  start backend astrbot
```

完成后备份目录写入 `/opt/moyin/backups/user-migration-latest.txt`，并打印容器状态。

包内包括：

| 文件 | 内容 |
|---|---|
| `app-source.tar.gz` | Moyin 源码、原环境文件、插件及配置模板，排除依赖和运行数据 |
| `astrbot-source.tar.gz` | 当前 AstrBot 容器实际代码及打包的 WebUI，排除容器内虚拟环境和数据 |
| `astrbot-version.txt` | 原运行版本，迁移时不自动升级 |
| `backend-effective-env.json` | 后端容器实际环境，包含 Compose 覆盖值，仅保存到私有文件 |
| `frontend-dist.tar` | 从当前前端容器导出的线上静态成品 |
| `state.tar.gz` | 完整 `backend/storage`、`backend/scripts`、`deploy/astrbot-data`，包括数据库 WAL 文件 |
| `SHA256SUMS` | 完整性校验清单 |

备份包含密钥和登录态，目录使用权限 700；不要打印环境 JSON，不要把它作为 shell 脚本执行，也不要放到网站目录。

## 3. 传输到新服务器

先在新服务器 `huangwy` 终端确认接收目录：

```bash
install -d -m 700 /ai/users/huangwy/moyin/backups
```

仍在旧服务器 root 终端执行：

```bash
MIGRATION_DIR="$(cat /opt/moyin/backups/user-migration-latest.txt)"
scp -rp "$MIGRATION_DIR" /opt/moyin/backups/user-migration-latest.txt \
  huangwy@111.14.140.133:/ai/users/huangwy/moyin/backups/
```

输入新服务器 `huangwy` 的登录密码。如果首次连接出现主机指纹提示，需要与可信连接记录核对后接受。

若旧服务器不能直连新服务器，可以使用本机作为中转，文件放 D 盘：

```powershell
New-Item -ItemType Directory -Force -Path D:\Develop\Project\MoyinBot\migration-transfer
```

将下列 `migration-实际目录名` 替换为导出脚本打印的目录名：

```powershell
scp -rp root@103.24.219.125:/opt/moyin/backups/migration-实际目录名 D:\Develop\Project\MoyinBot\migration-transfer\
scp -rp D:\Develop\Project\MoyinBot\migration-transfer\migration-实际目录名 huangwy@111.14.140.133:/ai/users/huangwy/moyin/backups/
```

## 4. 在新服务器校验

使用 `huangwy` 在新服务器执行，目录名从传入的路径记录中读取：

```bash
export MOYIN_ROOT=/ai/users/huangwy/moyin
MIGRATION_NAME="$(basename -- "$(cat "$MOYIN_ROOT/backups/user-migration-latest.txt")")"
cd "$MOYIN_ROOT/backups/$MIGRATION_NAME"
sha256sum -c SHA256SUMS
```

若使用本机中转且未传输 `user-migration-latest.txt`，直接进入传入的实际迁移目录再校验即可。

清单内每项应显示 `OK`。验证通过后再进行解包和原生配置转换。

## 5. 解包和启动前必须处理的差异

1. 使用用户权限解包并加 `--no-same-owner`；不要保留旧 root 文件所有者。先解到独立预演目录，避免覆盖既有文件。
2. 后端实际配置以容器环境覆盖 `.env` 的结果为准。将 `/app/storage`、数据库路径、脚本路径及 Node 依赖路径转换为新服务器实际位置。保留原 `BOT_API_KEY`、`AUDIT_CONFIG_ENCRYPTION_KEY` 和现有业务密钥。
3. 插件的 `moyin_base_url` 从 `http://backend:8000` 改为新服务器回环地址，例如 `http://127.0.0.1:18000`；保留 `channel_id`、绑定关系和签名密钥。
4. 预演副本第一次启动前禁用消息平台；同一微信登录态不能在两台服务器同时长轮询。先验证 WebUI 和后端，正式切换时停止旧 Bot 后才启用新端。
5. Docker 提供的 Node、LibreOffice、字体和 JS 审核依赖不会随 Python 环境迁移，需要单独核查。前端静态成品可复用，但不能据此认为审核、文档转换等能力已经验证。
6. AstrBot 备份中的 `data/site-packages` 等容器内依赖不要直接放进新环境使用，特别是原生扩展。安装项目与插件依赖后再验证。
7. 新服务器的已有 6185 服务不属于本次迁移操作范围。新应用先绑定回环地址，通过 SSH 隧道验收；域名解析在管理员完成入口并通过验收后切换。
8. 原域名的 SSO 链接当前仍指向旧服务器，不能用它证明新服务器的 SSO 已通过。需要通过实际入口路由或正式切换后的链路单独验证。

## 本轮验证范围

导出脚本仅在本机完成语法和打包逻辑检查，尚未在旧服务器执行。未修改远程服务、未生成真实迁移包、未传输生产数据、未安装新端业务依赖，未执行域名切换。
