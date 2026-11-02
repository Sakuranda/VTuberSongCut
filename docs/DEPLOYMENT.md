# 服务器部署（Docker）

拾歌提供独立的浏览器服务器模式。服务器安装 Docker Engine 与 Docker Compose v2 后，在项目源码目录执行一条命令即可构建并启动；宿主机无需安装 Python、Node.js、FFmpeg 或 PyTorch。桌面安装包另见项目首页的 Releases 入口。

```sh
./scripts/deploy.sh
```

首次构建需要联网下载基础镜像、前端依赖、固定版本的 AutoSlicer 源码及 CPU 版 PyTorch，可能耗时数分钟。服务启动并通过健康检查后，命令显示 `http://localhost:8765` 和随机生成的初始账户。默认登录需要账号、密码和身份验证器的六位动态码。

首次部署会在容器内生成私密绑定文件 `/data/admin-authenticator.json`。在可信的服务器终端读取，将其中的密钥添加到自己的身份验证器，然后登录；不要上传或分享这个文件。完整绑定、重绑和多账号流程见[服务器访问与录播设置](server-access.md)。默认无域名部署可用以下命令读取：

```sh
docker compose --env-file .env.server exec -T songcut cat /data/admin-authenticator.json
```

默认仅映射服务器的 `127.0.0.1:8765`。远程试用可使用 SSH 转发，然后在自己电脑打开同一网址：

```sh
ssh -L 8765:127.0.0.1:8765 user@your-server
```

## 域名与自动 HTTPS

将域名的 A/AAAA 记录指向服务器，允许外部访问 80/443 端口，然后执行：

```sh
./scripts/deploy.sh --domain songs.example.com
```

也可设置环境变量 `SONGCUT_DOMAIN=songs.example.com` 后运行脚本。脚本会启动 Caddy 反向代理，自动申请和续期 HTTPS 证书，工作台地址为 `https://songs.example.com`。应用的 8765 端口仍仅映射本机。域名需要支持公开的证书验证；内网域名请自行配置已有反向代理及证书。

已经启动过的安装也可以运行上述命令添加或更换域名，现有账户与项目继续使用。Caddy 的配置位于 [`deploy/Caddyfile`](../deploy/Caddyfile)，域名服务的 Compose 配置位于 [`deploy/compose.domain.yaml`](../deploy/compose.domain.yaml)。

## 账户、访问边界与运行设备

默认使用一个管理员账号；配置 `server-accounts.json` 后可启用独立的管理员、编辑者和浏览者。共享录播供查看与克隆，个人剪辑和导出按账户隔离；旧项目仍由管理员访问。配置方法见[低配与多人使用](LOW-RESOURCE-SERVER.md)。

服务器模式默认使用账号、密码和 TOTP 动态码登录。登录页面及其静态资源公开，项目、媒体、下载、模型、训练和录制管理接口要求有效会话。浏览器通过 HttpOnly Cookie 携带会话，HTTPS 下使用 Secure Cookie；修改操作还需要绑定该会话的令牌。请求来源和 Host 必须位于明确的允许列表中。`/api/health` 公开用于健康检查，录播姬事件使用独立密钥验证。旧 HTTP Basic 模式只在显式配置 `SONGCUT_AUTH_MODE=basic` 时保留，不作为动态码登录的回退方式。

脚本将账户和域名配置保存在被 Git 忽略的 `.env.server`，文件权限为 `0600`。首次成功启动会显示初始密码，请保存在自己的密码管理器中。重新运行脚本会保留现有账户和验证器绑定；修改密码请编辑该文件并重新运行部署命令。不要提交私密配置、绑定文件或带密钥的网址。对外地址必须使用 HTTPS；HTTP 仅允许本机地址或上述 SSH 隧道的回环入口。

镜像包含 FFmpeg、FFprobe、中日韩字体、AutoSlicer 检测引擎与训练所需的 CPU 依赖。默认不下载或附带任何声线权重：由管理员导入在本地训练得到的兼容 `.pt/.pth` 模型。上游官方模型的来源与适用范围见[模型说明](MODELS.md)。首次检测前必须在界面中选择声线模型。

默认构建使用 CPU 版 PyTorch 并启用低配预算，服务器关闭训练，检测使用分块音频推理；长录播耗时仍需按主机实测。服务器镜像不包含 CUDA，不能通过选择界面中的 CUDA 直接获得 GPU 加速。此部署的自动验收目标为 Linux x86_64 Docker；其他架构需要检查对应 PyTorch CPU wheel 的可用性。

## 数据、维护与自建反向代理

项目数据库、素材、预览、导出、模型和训练数据均保存于 Compose 命名卷 `songcut_songcut-data`，挂载到容器 `/data`。替换镜像或重启服务保留这些数据。Caddy 的证书保存在独立命名卷中。

更新源码后再次运行同一条 `./scripts/deploy.sh` 即可重新构建并替换服务。从旧版升级到固定容器网段时需先重建网络，具体步骤见[网络迁移说明](server-access.md#从旧-docker-部署升级)，保留原有数据卷。停止服务：

```sh
# 默认部署
docker compose --env-file .env.server down
# 含域名代理的部署
docker compose --env-file .env.server -f compose.yaml -f deploy/compose.domain.yaml down
```

不要在上述命令后添加 `--volumes`，除非明确需要删除全部数据。备份时先停服务，再备份 `songcut_songcut-data` 命名卷和 `.env.server`；恢复至同一卷后启动即可。素材和训练缓存可能占用较多磁盘空间，应为该卷预留容量。

推荐使用随项目提供的 Caddy 配置，它与容器内可信代理地址匹配。若自行使用 Nginx/Caddy，需设置 `SONGCUT_PUBLIC_ORIGIN=https://你的域名`，并在自定义 Compose 覆盖文件中把应用的 `SONGCUT_TRUSTED_PROXY_IPS` 环境变量设为实际连接到应用的代理 IP（容器中看到的地址可能不同于宿主机回环地址）。转发原始 `Host`、`Cookie`、`X-Forwarded-Proto` 和媒体 Range；应用仅接受明确可信代理传来的协议标记。不得使用 `*` 放宽可信代理或来源，也不要把无 HTTPS 的登录暴露到公网。

需要修改本机映射端口时，同时修改 `.env.server` 中的 `SONGCUT_HTTP_PORT` 和 `SONGCUT_PUBLIC_ORIGIN`。应用内部端口固定为 `8765`。`SONGCUT_BIND` 默认 `127.0.0.1`，通常无需更改。

查看容器状态与日志：

```sh
docker compose --env-file .env.server ps
docker compose --env-file .env.server logs --tail 100 songcut
```

域名模式下的完整管理命令需附带 `-f compose.yaml -f deploy/compose.domain.yaml`。如果 Caddy 证书申请失败，检查域名解析、防火墙和 80/443 占用，再查看 Caddy 日志。应用服务拒绝启动时，检查账户是否为空、密码是否少于 16 字符，以及 `SONGCUT_PUBLIC_ORIGIN` 是否为一个明确的 HTTP(S) 来源。

GitHub 的 **Server Docker** 工作流会实际构建并启动容器，验证登录保护、会话与写入保护、前端页面、CPU 模型环境、FFmpeg、媒体上传与 Range 读取，以及重启后的项目持久化。它不发布服务器镜像；服务器通过源码构建使用。


## 录制、低配与独立账户

使用 `./scripts/deploy.sh --recorder` 自动启用录播姬及回调。默认服务器使用低配预算，并支持配置独立管理员、编辑者和浏览者；旧共享管理员账号保持兼容。完整规则见[低配与多人使用](LOW-RESOURCE-SERVER.md)及[录制接入](RECORDING.md)。
