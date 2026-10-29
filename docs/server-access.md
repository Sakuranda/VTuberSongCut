# 拾歌服务器访问与录播设置

这份文档说明本次服务器访问功能如何部署和维护。目前只完成代码、配置与本地验证；**还没有连接或部署到 OCI 实例**，因为尚未确认目标服务器、部署目录和域名。下文的域名都是示例，请替换为自己的域名。

文档留在本地 `docs/local-application-overview` 分支，不推送远端。部署时请使用包含本次功能实现的版本；当前实现位于 `feat/server-auth-recorder-settings`，不能直接拿这个本地文档分支部署。

## 用户打开网站后会看到什么

访问 `https://自己的域名`，先输入账号、密码和身份验证器里的六位验证码，再进入工作台。验证码由身份验证器产生，每 30 秒更换，不需要短信或邮件服务。服务器和手机都应开启自动校时。

每个人使用自己的账号和身份验证器。管理员、编辑者、查看者可有不同权限；不要几个人共用管理员账号。登录保护同样覆盖项目、预览、下载等接口，不只是遮住首页。

普通本地模式不受这套服务器登录流程影响。通过 Docker 部署的服务器模式默认启用验证码。

## 第一次部署

准备好 Docker Engine、Docker Compose v2 和域名，将域名解析到服务器。OCI 的安全列表或网络安全组以及实例防火墙需要允许网站使用的 80、443 端口。拾歌的 8765 端口保持只绑定本机，录播姬的 2356 端口只在容器网络内部使用。

在包含本次功能实现的项目目录运行：

```sh
./scripts/deploy.sh --domain songs.example.com --recorder
```

脚本会启动拾歌、Caddy 和录播姬，等待拾歌可用，再配置录播回调。Caddy 负责 HTTPS；证书能否签发取决于域名解析、端口连通和证书服务。部署后仍需实际打开网站确认，没有看到有效 HTTPS 之前不能视为外网部署完成。

首次生成的管理员账号和密码保存在服务器项目目录的 `.env.server`，文件权限为 `0600`。初始密码只在首次部署结束时显示。重复运行脚本会保留现有密码。

检查 `.env.server` 中的访问配置应为：

```dotenv
SONGCUT_AUTH_MODE=totp
SONGCUT_PUBLIC_ORIGIN=https://songs.example.com
SONGCUT_BIND=127.0.0.1
```

旧配置如果显式写了 `SONGCUT_AUTH_MODE=basic`，脚本会保留它，需要自己改为 `totp` 后重新运行部署脚本。对外地址必须使用 HTTPS；HTTP 只允许本机测试地址。不要把绑定地址改为 `0.0.0.0` 来绕过域名访问。

## 给管理员绑定身份验证器

首次部署会调用离线管理命令，给默认管理员创建绑定文件：

```text
/data/admin-authenticator.json
```

这是**拾歌容器里的路径**，文件权限为 `0600`。其中的 `secret` 和 `otpauth_uri` 都属于登录凭据，不要提交到 Git、贴进聊天或公开截图。它不通过网页接口提供。

下面定义一个简短的管理命令。它适用于上面的“域名 + 录播姬”部署，只用于查看、进入已有容器和停止服务；启动或更新仍使用 `deploy.sh`，这样额外账号文件也会自动加载。

```sh
songcut_compose() {
  docker compose --env-file .env.server \
    -f compose.yaml \
    -f deploy/compose.domain.yaml \
    -f deploy/compose.recorder.yaml "$@"
}
```

在自己可信的服务器终端查看绑定文件：

```sh
songcut_compose exec -T songcut cat /data/admin-authenticator.json
```

用身份验证器的“手动添加”功能填写其中的 `secret`，选择基于时间、六位验证码；若验证器支持导入 `otpauth_uri`，也可以使用它。当前命令输出的是私密 JSON 文件，不是网页二维码。绑定后用账号、密码和新产生的六位码登录。

重复运行部署脚本使用 `--if-missing`：已有有效绑定时不会重置密钥，也不会重新导出绑定文件。应妥善保管验证器及私密备份；绑定文件丢失不能靠重复部署找回。

## 添加其他使用者

在服务器项目目录复制账号示例，分别设置账号、角色和至少 16 位的独立密码：

```sh
cp deploy/accounts.example.json server-accounts.json
chmod 600 server-accounts.json
```

编辑 `server-accounts.json`，不要保留示例密码。可使用 `admin`、`editor`、`viewer` 角色。这个文件只留在服务器，不提交 Git。保存后重新运行：

```sh
./scripts/deploy.sh --domain songs.example.com --recorder
```

部署脚本会读取这个私密账号文件；每个新账号还必须单独绑定身份验证器，例如：

```sh
songcut_compose exec -T songcut python -m studio.authentication \
  enroll --username editor-a --output /data/editor-a-authenticator.json
```

由管理员通过可信方式把该账号的绑定信息交给本人。不能把管理员的绑定文件交给所有人。没有完成绑定的账号不能仅凭密码进入网站。

账号也支持 `password_hash` 替代明文 `password`；两者不能同时填写。可用 `python -m studio.authentication hash-password --output <私密文件路径>` 交互生成密码哈希，再将结果填入账号文件。执行此命令时保留交互终端，不用 `exec -T`，密码不要写进命令参数。

## 丢失验证器或需要退出所有会话

只退出某个账号的全部登录：

```sh
songcut_compose exec -T songcut python -m studio.authentication \
  revoke --username editor-a
```

验证器丢失时，管理员通过服务器终端明确重绑，使用一个尚不存在的输出文件名：

```sh
songcut_compose exec -T songcut python -m studio.authentication \
  enroll --username editor-a --replace \
  --output /data/editor-a-authenticator-reset-20261029.json
```

这会更换验证码密钥，并让该账号已有会话失效。旧验证码和旧绑定文件随后不再有效。若先要停用验证码及全部会话，可以用 `revoke --username editor-a --factor`；该账号会保持无法登录，直到完成新的离线绑定。

绑定文件不可放在 `/data/auth/` 里面，也不会覆盖同名文件。不要删除整个认证目录来处理单个账号的问题。

## 从旧 Docker 部署升级

这次为可信代理配置了固定的容器地址。**旧 Docker 网络的地址规划不能原地修改，需要重建容器网络**。安排短暂停机，先结束正在录制或处理的任务，并备份 `.env.server`、`server-accounts.json`（若有）及数据卷。

在原部署项目目录，使用与原部署一致的项目名及 Compose 配置停止服务。对本文的域名和录播部署：

```sh
songcut_compose down
./scripts/deploy.sh --domain songs.example.com --recorder
```

`down` 不带 `--volumes`，会保留项目数据、录播文件和证书所在的命名数据卷。**不要加 `-v` 或 `--volumes`**，不要为升级执行 Docker 全局清理。如果自己的部署还有额外服务或改过 Compose 项目名，停止时要使用原来的完整配置，不能直接套用上面的示例。

默认地址如下：

| 用途 | 配置项 | 默认值 |
| --- | --- | --- |
| 整个内部网络 | `SONGCUT_NETWORK_SUBNET` | `172.29.77.0/28` |
| 临时容器地址池 | `SONGCUT_NETWORK_DYNAMIC_RANGE` | `172.29.77.8/29` |
| Caddy | `SONGCUT_PROXY_IP` | `172.29.77.2` |
| 拾歌 | `SONGCUT_APP_IP` | `172.29.77.3` |
| 录播姬 | `SONGCUT_RECORDER_IP` | `172.29.77.4` |

若该网段与服务器已有网络冲突，把这些配置一起写入 `.env.server`，改成同一新子网内互不冲突的地址；动态池不能包含三个固定地址。拾歌只信任 Caddy 的代理地址，不使用 `*` 放宽可信代理范围。更改网络后同样需要重建网络，保留数据卷。

## 在拾歌里面设置录播姬

管理员可以在录播库的设置中管理常用录播选项，包括画质优先级、按时间或大小分段、标题变化时分段、弹幕及礼物记录、封面保存、重试和开播检查间隔。不需要对公网开放录播姬后台。

这些是录播姬的全局设置；房间单独设置会优先，部分修改在下次录制时生效。录制画质控制源文件，网页预览仍默认使用 320p。B 站 Cookie 可以替换或清除，读取时只显示是否已配置，不回显原值。

适配版本是 BililiveRecorder `2.20.0`。不是完整后台的任意配置转发：存储路径、外部地址、脚本、管理凭据和回调等由服务器配置负责。如果录播姬版本不兼容或读取失败，页面不应拿假默认值覆盖原配置。多人同时编辑时，后保存的人需要重新读取，避免直接覆盖别人刚保存的内容。

## 部署后检查

1. 浏览器打开真实域名，确认 HTTPS 证书有效。
2. 未登录时只能看到登录入口，不能直接打开项目、预览和下载资源。
3. 账号、密码、六位验证码都正确时可以进入；错误验证码不能进入。刚用过的验证码不可重复使用，等待下一次刷新后再试。
4. 退出后重新访问需要登录；普通查看者不能修改管理员的录播设置。
5. 录播库能读取录播姬状态，实际添加房间、录制和回调导入还需在目标服务器验证。

登录失败过多会临时限流。若验证码一直失败，先检查服务器和手机的时间，再检查是否使用了对应账号最新的绑定；不要关掉验证码来解决。

## 实现位置

- 登录、会话、验证码和离线管理：`services/studio/studio/authentication.py`、`auth_api.py`、`access.py`、`server_config.py`。
- HTTPS 与内部网络：`compose.yaml`、`deploy/compose.domain.yaml`、`deploy/Caddyfile`。
- 一键部署与首次绑定：`scripts/deploy.sh`。
- 录播姬设置白名单与版本检查：`services/studio/studio/recorder_settings.py`。
- 额外账号：`deploy/accounts.example.json`、`deploy/compose.accounts.yaml`。

这些路径指向功能实现版本；本地文档分支不会复制业务代码。准备实际部署时，还需要明确 OCI 主机、SSH 入口、项目目录和正式域名，然后执行上述步骤并记录真实结果。
