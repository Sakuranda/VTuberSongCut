# TrueNAS 上的录播剪辑台

适用于有持久用户目录、`flock`、`setsid` 和用户定时任务的 Linux 环境。biliup 继续负责录制。拾歌读取同一目录，检测演唱、导出 MP4 并建立待审稿件。**只有人在网页点「确认投稿到 B 站」才会把稿件交给 biliup。**

## 准备用户目录

用运行工作台的普通账户操作，确保 `$HOME` 位于持久存储，允许执行文件。安装布局如下。

| 路径（相对 `$HOME/songcut`） | 用途 |
| --- | --- |
| `app/` | 项目源码、已构建的 `apps/web/dist/` 和 `upstream/AutoSlicer-v2/` |
| `bin/`、`.venv/` | FFmpeg、FFprobe、可选的 Codex CLI / Antigravity CLI（`agy`）和 Python 虚拟环境 |
| `data/` | 数据库、模型、预览、导出、投稿草稿和登录资料 |
| `cache/`、`run/` | 缓存、服务日志、PID 和进程锁 |
| `service.env`、`start.sh` | 用户配置和定时任务入口 |

将本仓库放在 `$HOME/songcut/app`。可先在开发机的项目根目录构建前端并准备检测引擎，再将这两个产物目录随源码复制到 NAS。它们通常被 Git 忽略。不要把开发机的虚拟环境、凭据或整个 `var/` 复制过去。

```sh
(cd apps/web && npm ci && npm run build)
# 仅在还没有 upstream/AutoSlicer-v2 时运行
python3 scripts/setup_model.py --skip-checkpoint
```

NAS 上准备 Python 3.11 或 3.12、FFmpeg 和 FFprobe。可将适配该机器的工具放到 `bin/`，也可使用系统已有的可执行文件。以下 CPU 依赖与仓库 Docker 构建使用相同的版本范围。

```sh
cd "$HOME/songcut"
umask 077
mkdir -p bin cache run data/models
python3 -m venv .venv
.venv/bin/python -m pip install --index-url https://download.pytorch.org/whl/cpu torch==2.5.1 torchaudio==2.5.1
.venv/bin/python -m pip install ./app/services/studio 'numpy>=1.26,<3' 'scipy>=1.12,<2' 'requests>=2.32,<3' 'tensorboard>=2.18,<3'
install -m 700 app/deploy/truenas/start.sh ./start.sh
if [ ! -e service.env ]; then
  install -m 600 app/deploy/truenas/service.env.example ./service.env
fi
export PATH="$HOME/songcut/.venv/bin:$HOME/songcut/bin:$PATH"
command -v flock setsid nohup ffmpeg ffprobe
test -f app/apps/web/dist/index.html && test -f app/upstream/AutoSlicer-v2/src/infer.py
```

## 注册主播模型，连接录播目录

[配置示例](../deploy/truenas/service.env.example) 使用 POSIX shell 的 `export` 语法。文件由部署账户自行维护，权限设为 `0600`。更新时保留已有配置。初次部署可先只配置 `SONGCUT_RECORDINGS`，检查历史录播是否完整。

1. 将 `SONGCUT_RECORDINGS` 设为 NAS 上 biliup 的实际录播目录，例如 `/mnt/pool/recordings/biliup`，给拾歌只读挂载。该目录与 `SONGCUT_DATA`、投稿暂存目录不得重叠。不得移动、改名、修改或删除原始录播。归档只改变 SQLite 元数据，网关拒绝 `delete_files=1/true`。默认只对稳定且至少 4 MiB 的新自动录播启动检测（`SONGCUT_MIN_AUTO_BYTES=4194304`），更小的片段仍可手动打开。
2. 把训练好的兼容 `.pt` 或 `.pth` 文件放在当前账户能读取的位置。可通过工作台导入模型，也可使用下面的注册命令。命令会验证模型、复制到模型库并输出完整的 SHA-256 模型 ID。重复注册相同内容会复用模型。
3. 将输出的 64 位 ID 填入 `SONGCUT_AUTO_MODEL_ID`。用 `SONGCUT_AUTO_PATTERN='ii7*'` 选择自动处理的文件名，保留引号。清空模型 ID 可关闭自动处理。
4. 有配套的游戏画面模板时，复制到 `data/models/scene.npz` 并启用 `SONGCUT_SCENE_MODEL`。该模板需与主播及其游戏界面匹配。模板和主播权重均需自行提供。

默认打开原始录播时不会自动生成整场预览。浏览器无法直接播放 FLV 时，可点击「生成兼容预览」。请为整场 MP4 预留空间，剪辑预览写入 `data/jobs/<job_id>/preview.mp4`，训练预览写入 `data/training/previews/<sample_id>.mp4`，原片保持只读。

`SONGCUT_ALLOW_FULL_PREVIEW_COPY` 留空或不设置时仅允许手动生成。设为 `0` 会连同手动生成一起禁用，设为 `1` 则打开 FLV 等录播时也会自动生成。若旧版 `service.env` 中已有 `0`，可注释该行并重启服务以启用手动预览。

```sh
cd "$HOME/songcut"
sh app/deploy/truenas/register-model.sh "$HOME/models/voice.pt" "主播演唱模型"
```

`SONGCUT_STREAM_INFER=1` 启用分段解码和有上下文的 CPU 推理，适合内存紧张的 NAS。大规模训练可在开发机完成再注册新权重。新上传的录播会优先使用手动选择的模型，未指定时默认使用已配置的自动检测模型。切换模型后，历史稿件仍保留原有切点。

### 增加游戏界面模板

如果换游戏后又切出了对局哼唱，可在有项目源码、FFmpeg 和 NumPy 的机器上用 `scripts/extend_scene_model.py` 增加一组界面模板。挑选同一布局下至少三个不同的对局画面，在缩放至 352 × 198 的画面上找两块不重叠的游戏界面元素，例如计分区和回合指示。避开主播头像、时钟和弹幕。每个 `--box` 依次填写左上角横坐标、纵坐标、宽、高。下列数字仅供示例。

```sh
python3 scripts/extend_scene_model.py scene.npz game.flv scene-updated.npz \
  --seconds 20 50 80 110 140 --box 125 69 39 31 --box 19 30 40 18
```

新文件保留已有模板。将 `SONGCUT_SCENE_MODEL` 指向它并重启工作台。在每段的 5 张抽帧里，至少 3 张同时出现同一组的两块界面元素，才按该布局排除。先复核几段游戏和正常演唱，必要时可切回原文件。更新模板不会自动变更已保存的切点。

## 启动、访问与自动恢复

在部署账户的 `crontab -e` 中新增一行，保留已有任务。也可以在 NAS 定时任务中选择同一用户，每分钟执行同一条命令。确保任务环境中的 `HOME` 指向该用户目录。

```cron
* * * * * "$HOME/songcut/start.sh"
```

首次可手动运行一次。脚本在后台启动 API，几秒后检查日志与健康接口。

```sh
"$HOME/songcut/start.sh"
tail -n 50 "$HOME/songcut/run/studio.log"
curl -fsS http://127.0.0.1:8765/api/health
```

[启动脚本](../deploy/truenas/start.sh) 用 `flock` 非阻塞检查 `run/studio.lock`。已有实例时立即退出。后台监督进程脱离终端，独占锁并把实际 API 进程号写入 `run/studio.pid`。API 和后续任务不会继承锁。服务退出后，下一次定时任务会恢复启动。若进程还在但服务无响应，需检查日志并人工重启。

默认仅监听 NAS 的回环地址。可在电脑上运行下方命令，然后打开 [本机工作台](http://127.0.0.1:8765)。

```sh
ssh -N -L 8765:127.0.0.1:8765 user@nas
```

如果由 Tailscale 或可信局域网控制访问，可以直接打开工作台，无需再输入工作台用户名和密码。在 `service.env` 中配置单个或多个逗号分隔的 NAS 私网地址（例如同时绑定 Tailscale 与局域网 IP），示例中的 IP 请换成自己的地址。移除原有的 `SONGCUT_SERVER_USERNAME` 和 `SONGCUT_SERVER_PASSWORD`。如果保留 `SONGCUT_PUBLIC_ORIGIN`，其地址和端口必须与监听地址一致（多地址同样用逗号分隔，省略时自动按 `SONGCUT_HOST` 生成）。

```sh
export SONGCUT_SERVER=1
export SONGCUT_TRUSTED_LAN=1
export SONGCUT_HOST=100.100.100.101,192.168.1.41
export SONGCUT_PORT=8765
```

重启后访问 `http://100.100.100.101:8765/`。所有可以访问该端口的人都能查看素材、修改剪辑、管理连接和确认投稿。请将访问范围限定到可信设备。biliup、B 站投稿与 Codex 仍使用各自的登录状态。

需要工作台登录或使用 HTTPS 反向代理时，关闭 `SONGCUT_TRUSTED_LAN`，设置 `SONGCUT_SERVER=1`、`SONGCUT_SERVER_USERNAME` 和至少 16 个字符的 `SONGCUT_SERVER_PASSWORD`。`SONGCUT_HOST` 填实际监听地址，`SONGCUT_PUBLIC_ORIGIN` 与浏览器地址的协议、主机和端口完全一致，例如 `https://songs.example.com`。反向代理保留原始 Host、Authorization 和媒体 Range 请求。凭据通过加密网络、HTTPS 或 SSH 隧道传输。

## 核对自动剪辑

- 首次索引只建立历史清单。旧录播可用「打开剪辑」手动编辑，或用「检测并导出」进入队列。索引会忽略隐藏文件、符号链接、尚未改名的 `.part` 文件和 `songcut-publish-` 投稿副本。
- 默认每 15 秒扫描一次。新增且匹配的非空文件在大小和修改时间稳定 90 秒后入队。长时间断流可能提前触发，可增大 `SONGCUT_STABLE_SECONDS`。新录播之间串行处理，避免与训练争用内存。
- 自动流程先检测演唱，再按需从每段分散取 5 帧检查游戏界面。过场隐藏游戏界面时，会检查前后是否都在游戏中。新游戏、模板缺失或解码失败都可能留待人工判断。复核时保留专唱和跟唱，删除游戏中的随口哼唱。
- 对带有切歌参数的模型，可开启 `SONGCUT_REFINE_BOUNDARIES=1`。它会利用立体声伴奏停顿和演唱概率延伸切点。若主播常播放背景视频，可配合场景模板设置 `SONGCUT_QUIET_PLAYBACK_DBFS`。它会过滤 30 至 120 秒且几乎听不到突出中置人声的低音量立体声片段。请按主播的实际混音校准，麦克风音量变化后应复查，以免漏掉轻声跟唱。
- 复核界面点「调整切点」会回到原录播。按 A / S 向前或向后移动入点，按 D / F 调整出点，每次 1 秒，按住 Shift 每次 5 秒。按 P 试听，按上下键换片段，Delete 移除。保存剪辑后重新准备 MP4，再次查看成片后才能投稿。
- 发现漏歌时，在剪辑台点「查漏」。它读取上次检测保存的演唱分数，在已有片段以外最多找出 5 个值得试听的时段，再按已配置的画面与音量条件过滤。查漏不会重新跑模型、修改切点或自动导出。先试听，确认后再添加。若这段属于下一首歌，可选中那首歌，定位到实际开始处，按 I 调整入点。
- 自动 MP4 位于 `data/exports/<项目 ID>/<片段 ID>.mp4`。中途重启会继续未完成任务。失败可在录播列表中「重试处理」，先检查 `data/jobs/<任务 ID>/detector.log` 和磁盘余量。不要移动仍需剪辑的原始录播。

## 配置投稿并人工复核

1. `SONGCUT_BILIUP_URL` 填 NAS 可访问的 biliup 网页根地址，不附登录信息和 `/v1`。`SONGCUT_BILIUP_MANAGE_URL` 填浏览器可访问的管理网关完整地址，留空时仅在 HTTP 工作台按当前主机和已启用的网关端口生成入口。`SONGCUT_PUBLISH_STAGING` 必须是独立可写目录，例如 `/mnt/pool/songcut-publish`；`SONGCUT_BILIUP_WORKDIR` 是同一目录在 biliup 容器内的绝对路径，例如 `/publish`。仅暂存受管成片和封面。必须确认 biliup 的 `/v1/videos` 可按文件名看到暂存成片；未配置暂存目录时默认拒绝投稿。

   仅当旧版 biliup 只能列出录播挂载根目录的文件时，可留空 `SONGCUT_PUBLISH_STAGING`，将 `SONGCUT_BILIUP_WORKDIR` 指向容器内该挂载点并显式设置 `SONGCUT_BILIUP_CREATE_ONLY=1`。此模式需要新建文件权限。人工确认后仅独占新建 `songcut-publish-<随机编号>` 成片与封面，不覆盖、重命名或清理任何文件。失败可能留下未写完的副本。确认两个文件已写完且成片可见后才提交。配置了独立暂存目录时始终按独立目录规则检查。

   旧版手工导出的 `publishing/<稿件 ID>/video.mp4` 仅供同一稿件复用。如果历史备份保留了命名成片硬链接，可将 `SONGCUT_NAMED_BACKUP` 指向数据目录和录播目录之外、可信备份中 `named` 目录的绝对路径。此设置只核对已有硬链接，不从备份投稿或写入备份。无法解释的额外链接仍会阻止使用。
2. 在工作台连接 biliup 网页账户。该账户需要文件查看、模板编辑、账号管理和投稿权限。B 站账号在 biliup 中添加并登录。网页连接资料保存在 `data/biliup-login.json`，限制该文件访问权限。
3. `SONGCUT_PERFORMER` 提供默认主播名。稿件类型默认为「自制」（`copyright=1`），完全保留填写的简介文本；若改为「转载」（`copyright=2`），B 站投稿接口会强制将填写的「稿件来源」（或 `SONGCUT_SOURCE_URL`）插入简介第一行。「投稿设置」可配置账号、稿件类型、分区、标签、来源、**封面主人物设定与第一轮前置预提示词**（及选填的主人物立绘参考图，确保直播截图未出现人物时仍能稳定绘出主角）、单稿补充提示词及标题模板，如 `【{performer}】{title} · {date}`。
4. 可选安装 Codex CLI（`codex`）或 Gemini Antigravity CLI（`agy`），放到 `bin/` 或设置 `SONGCUT_CODEX` / `SONGCUT_ANTIGRAVITY`，在工作台「账号连接」中完成 Codex 设备码授权或 Antigravity Google OAuth 无浏览器授权。若 NAS 直连 Google / OpenAI 受限，可在 `service.env` 配置 `SONGCUT_AI_PROXY`（或在「账号连接」面板填写并保存 AI 代理地址），该代理仅作用于 `codex` 与 `agy` 授权及封面生成，不影响 biliup 与国内接口。连接后可按「投稿设置」中的默认封面服务（自动选择 / Antigravity / Codex）调用对应引擎生成封面；每次 AI 生成封面后稿件均需人工确认（「确认使用此封面」），也可填写修改意见基于上一版封面与原始截图迭代重生成。如希望仅在本机处理素材，先在「投稿设置」关闭自动生成封面，复核时选「使用视频截图」。
5. 顶部导航栏「全局字幕样式」与「投稿设置 → 全局视频歌词字幕样式」共享同一份全局默认设计（带 1920×1080 比例 16:9 实时预览，可统一调整单行 / 双行预告 / KTV 排版、画面位置、字体大小、上下与左右边距、文字/高亮/描边颜色、描边粗细、阴影与粗体）。从「待复核」打开稿件，播放成片并检查切点，必要时调整后重新导出。在「视频内嵌歌词字幕」面板可在线拉取或导入 `.lrc` 时间轴歌词、逐行校对与调整整体偏移、一键展开调整全局字幕样式（或仅对当前稿件单独覆盖样式），点击「保存字幕并重压 MP4 预览」实时查看压制后的成片效果（注：标题栏中的「一句代表歌词」仅用于拼入视频标题，不会压入画面）。核对歌名、稿件类型、简介、封面确认状态、账号与标签。定时时间使用浏览器显示的时区，允许 2 小时至 15 天后，留空则即时提交。保存稿件并人工确认后才调用 biliup 投稿。
6. 「已提交」表示已交给 biliup 排队，最终结果从其上传队列查看。若请求超时或回执不明确，先按 `songcut-publish-` 文件名核对队列，避免重复投稿。排队和结果未明时保留共享目录中的投稿副本。

## 暂停、更新和备份

先等正在处理的导出和投稿结束。暂停自动启动，再检查进程号与命令行。

```sh
cd "$HOME/songcut"
touch run/disabled
ps -p "$(cat run/studio.pid)" -o pid,args
```

确认进程为本工作台的 `python -m studio.api` 后执行以下命令。若 PID 文件不存在且锁已释放，服务已停止。

```sh
kill -TERM "$(cat run/studio.pid)"
flock -w 120 run/studio.lock true
```

等锁释放后仅备份 `data/` 和 `service.env`，升级过程不要操作原始录播。记录当前应用的 Git 版本，以便恢复对应的前后端。更新 `app/`、前端产物和依赖时保留用户目录与数据路径。不要删除正在使用的锁文件。日志按需在停机期间归档。完成后恢复自动启动。

### 保留策略与历史人物

默认 `SONGCUT_BILIUP_LEGACY_MUTATE_GUARD=0`，拾歌只检查 biliup 的 `rm`、保留期限及待删除风险，不会阻止上游自行清理。请在 biliup 禁用自动删除。旧版数据库与空闲房间配置修正仅在显式设置 `1` 时尝试，不再创建、恢复或清理 `.songcut-protect` 链接。NAS 请保持默认值。

加载部署环境后运行 `python scripts/audit_studio_data.py --db "$SONGCUT_DATA/studio.sqlite3"` 只读检查。停服后用 `python scripts/backfill_draft_characters.py --db "$SONGCUT_DATA/studio.sqlite3"` 预览；核实后追加 `--apply --backup /安全目录/新文件.sqlite3`，仅写入无冲突的人物身份。已提交、回执不明和处理中的稿件不变。不要把数据库备份放在原片目录。

```sh
cd "$HOME/songcut"
rm -f run/disabled
./start.sh
```

## 识别歌名和命名 MP4

打开「录播库 → 投稿设置」，开启「导出 MP4 后自动识别歌名」。选择「使用歌名、歌词和短日期」，也可以直接把标题模板改成 `【ii7】{title}{lyric}（{short_date}）`。短日期取录播文件名中的年月日，缺失时优先使用源文件修改时间。稿件标题和 NAS 成片使用相同格式，例如 `【ii7】歌名 | 代表歌词（26.12.05）`。歌词为空时会一并去掉竖线和两边的空格，显示为 `【ii7】歌名（26.12.05）`。Chrome 下载时会自动将半角竖线替换为下划线。工作台对 Chromium 浏览器或 Windows 的下载使用全角 `｜`，保留网页投稿标题和 NAS 原有的半角 `|`。在 Windows 本机导出也会使用全角竖线。

**识曲期间可以直接复核和剪辑。** 新稿件留在「待我处理」，可以播放、填歌名、调整切点、选择封面或标记复核决定。保存歌曲信息会同步到原片段并更新标题。手填歌名或修改投稿标题后，当前识曲结果将作废。只改简介、标签或定时时间时，后台仍可补全歌名。识曲完成时若表单还有未保存的内容，可点「保留输入并核对新版本」。调整切点后须重新准备 MP4，旧成片的识曲结果不会写入新稿件。

遇到限流或网络波动时，工作台会尝试其他可用接口。Shazam 冷却期间会直接跳过该服务，没有其他可用接口时立即返回。暂时失败的任务按指数退避重试，默认最多 5 次，可通过 `SONGCUT_SONG_MAX_RETRIES` 与 `SONGCUT_SONG_RETRY_BASE_SECONDS` 调整。也可以点击「重试失败识曲」批量重试，或在单条稿件内点击「识别歌曲」。

- **识曲和封面相互独立**。识曲无需 Codex 登录。识别到的录音可能是伴奏、翻唱或背景音乐，歌手信息来自匹配版本。提交前仍要检查主播是否参与演唱、是否串歌、标题和切点。
- **中文代表歌词**来自匹配歌词中重复出现的短句。曲库没有逐行热度排名。无可靠结果、英文或日文歌曲可留空。推荐句不生成字幕，KTV 字幕仍需导入歌词和时间信息。
- **实体文件**可在 `service.env` 配置 `export SONGCUT_NAMED_EXPORTS=1`。工作台在 `data/named/` 为成片创建同一文件系统上的硬链接，重名时追加序号。历史文件保留，重新命名或重剪可能留下多个版本。硬链接共享文件内容，请通过工作台剪辑，避免直接在外部软件中原位覆盖。

### 安装可选组件

在工作台目录使用服务的 Python 环境。装好组件并更新配置后仅重启拾歌服务。

```sh
.venv/bin/python -m pip install './app/services/studio[songs]'
```

[ShazamIO](https://github.com/shazamio/ShazamIO) 在本机生成指纹，向 Shazam 的查询接口发送指纹及必要的请求元数据，并支持通过 `SONGCUT_SHAZAM_ENDPOINTS`（默认 `zh-CN/CN,zh-TW/TW,zh-HK/HK,ja-JP/JP,en-US/US`）在连接异常时切换区域路径。HTTP 429 会立即暂停同一主机，按 Retry-After 或指数退避等待；冷却记录保存在 `SONGCUT_DATA/song-cooldown.json`；同时可通过 `SONGCUT_SONG_PROVIDERS`、`SONGCUT_AUDD_TOKEN`、`SONGCUT_ACRCLOUD_ENDPOINTS`、`SONGCUT_CUSTOM_SONG_APIS` 配置多指纹服务轮换（支持配置多个逗号分隔的 Token 或节点）。开启本地 Whisper 听写时，离线歌词库未命中的片段还会按 `SONGCUT_LYRIC_SEARCH_APIS`（默认 `qqmusic,netease,lrclib,amll`）在多个在线歌词检索接口间自动切换并用相同的多片段五字特征校验歌名。不同时间位置匹配同一版本或歌词多处连续吻合后才自动采用。开启代表歌词时，可按歌名和歌手查询 [LRCLIB](https://lrclib.net/docs) 或 [AMLL](https://amll.dev/reference/http-api/native.html)。这些步骤都不发送视频或完整录音。

如需优先比对本地中文歌词，可准备 [faster-whisper](https://github.com/SYSTRAN/faster-whisper) 兼容的本地模型目录、支持 FTS5 trigram 的 SQLite 和获准使用的歌词。每份 JSON 是一个数组，每项含 `title`、`artist`、`lyrics` 三个字符串，歌词按行分隔。索引包含歌词文本，仅在本地保存。

```sh
.venv/bin/python -m pip install './app/services/studio[transcription]'
PYTHONPATH=app/services/studio .venv/bin/python -m studio.lyric_match --build data/lyrics.db songs.json
```

在 `service.env` 配置以下变量，按实际位置调整。多个索引在 Linux 下用冒号分隔。独立装入其他目录的转录依赖，可通过 `SONGCUT_SPEECH_PACKAGES` 仅传给听写子进程。

```sh
export SONGCUT_WHISPER_MODEL="$HOME/songcut/data/whisper-small"
export SONGCUT_LYRIC_INDEX="$HOME/songcut/data/lyrics.db"
export SONGCUT_SONG_IDLE_ONLY=1
```

不足 60 秒的成片只听写中间约 24 秒。较长的成片先在约 33% 处听写 22 秒，查到可靠的本地匹配就结束。否则再在约 70% 处听写 22 秒，合并两段文字重新检索。仍未匹配时，按配置尝试在线歌词检索和音频指纹。

- Linux 听写进程在系统支持时使用 `nice -n 19` 和 `ionice -c 3`。连续处理多个片段时复用 Whisper 模型、简繁转换表和只读歌词索引连接。空闲 `SONGCUT_WHISPER_IDLE_SECONDS` 秒后退出并释放内存，默认 120 秒。
- `SONGCUT_WHISPER_THREADS` 在 4 个或更多逻辑 CPU 上默认取 2，否则取 1。最少 1 个线程，最多 4 个，且多核时上限为逻辑 CPU 数量的一半（向下取整）。四核 N100 可保留默认值。
- `SONGCUT_SONG_IDLE_ONLY=1` 时，任务启动前检查 Linux `/proc/pressure` 中的 `some avg10`。I/O 超过 25%、内存超过 10% 或 CPU 超过 45% 时，每 3 秒复查一次，最多等 45 秒。持续繁忙时本次任务返回，后续按重试策略处理。
- 其他房间正在录播时默认仍可识曲。仅在显式设置 `SONGCUT_SONG_PAUSE_WHILE_RECORDING=1` 后，才会额外扫描录播目录，将最近 120 秒内的录播写入视为繁忙，等待时间同样有上限。

### 历史曲名批量应用

`scripts/apply_song_catalog.py` 读取已复核的 JSON 清单。顶层为 `template` 和 `rows`，每行包含录播库返回的 `id`、`revision`、`project_id`、`clip_id`、`source_name`、原稿件标题 `old_title`、未识别时的 `fallback` 和符合 `studio.song_titles.Song` 的 `song`。默认仅在事务内检查并回滚。指定 `--apply --backup <新备份文件>` 后，先备份 SQLite，再原子写入歌曲和标题，最后创建硬链接。任一稿件已修改、已手填标题、正在处理或源片段已变化时，整批元数据更新会取消。硬链接操作独立于数据库事务，失败时应检查命名目录和文件系统。脚本不执行投稿。
