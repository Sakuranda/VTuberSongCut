<p align="center">
  <img src="assets/readme-banner.png" alt="拾歌 · VTuber SongCut — 蓝白色猫娘主题横幅" width="100%" />
</p>

<h1 align="center">拾歌 · VTuber SongCut</h1>

<p align="center">
  <strong>简体中文</strong> · <a href="README.en.md">English</a>
</p>

<p align="center">从一场直播，拾起一首歌。</p>

<p align="center">
  <a href="https://github.com/Sakuranda/VTuberSongCut/releases">下载</a> ·
  <a href="#quick-start">快速开始</a> ·
  <a href="docs/FAQ.md">常见问题</a> ·
  <a href="CONTRIBUTING.md">参与贡献</a> ·
  <a href="LICENSE">MIT License</a>
</p>

## 项目介绍

拾歌是一款面向 VTuber 录播的歌切工作台：找到目标主播的演唱片段，调整切点、添加歌词，再导出视频与音频。默认进入**录播切歌**，**模型训练**拥有独立工作区，支持用自己的素材训练主播模型。

**模型训练与演唱检测基于 [AutoSlicer-v2](https://github.com/anAtheist987/AutoSlicer-v2)。** 拾歌在其基础上提供可视化标注、训练管理、剪辑与导出流程，并维护独立的 Apple Silicon 兼容补丁。

> 本页介绍当前源码。现有桌面下载为 **v0.1.0 预览版**，早于本页所述的服务器登录、录播姬设置等更新；使用最新功能请按下文从源码部署或开发，安装包功能以对应 Release 说明为准。

## 项目特性

| 特性 | 说明 |
| --- | --- |
| 自动寻找演唱片段 | 选择对应主播的模型，从录播中检测演唱区间 |
| 独立模型训练 | 上传训练与验证素材、标注、复核、训练，再将模型用于切歌 |
| 精细调整切点 | 时间轴拖动、时间戳输入、I/O 快捷键与方向键微调 |
| 多种歌词样式 | 导入 LRC，使用单行、经典双行或左右双行 KTV 布局 |
| 灵活导出 | MP4 / MP3、H.264 / HEVC、分辨率、帧率、画质和码率设置 |
| B 站录制接入 | 连接 BililiveRecorder（BREC／录播姬），管理房间、录制设置与已完成分段的自动入库 |
| 省流预览与低配模式 | 默认最高 320p 预览、按需最高 1080p 播放，CPU 分块检测与受限任务队列 |
| 服务器账户 | HTTPS 域名入口、密码＋TOTP 动态验证码登录，管理员／编辑者／浏览者权限与个人剪辑副本 |
| 外观与皮肤 | 猫娘相伴或简洁工作台、四种配色、浅色／深色／跟随系统 |
| 两种使用方式 | 个人电脑桌面应用，或通过浏览器访问自托管服务器 |

支持 MP4、FLV、MKV、MOV、WebM 及常见音频格式。素材、模型与处理结果保存在运行拾歌的设备上。

> 歌名与歌手目前支持手动编辑，歌词支持本地 LRC 导入。自动识曲、在线歌词检索和自动逐字对齐仍在[路线图](docs/ROADMAP.md)中；KTV 逐字高亮需要已有词级时间信息。

## Quick Start

### 个人电脑

前往 **[Releases](https://github.com/Sakuranda/VTuberSongCut/releases)**，下载适合系统的安装包：

| 系统 | 安装包 |
| --- | --- |
| macOS 15+ · Apple Silicon | [下载 DMG](https://github.com/Sakuranda/VTuberSongCut/releases/download/v0.1.0/VTuber.SongCut_0.1.0_aarch64.dmg) |
| Windows · x64 | [下载 EXE](https://github.com/Sakuranda/VTuberSongCut/releases/download/v0.1.0/VTuber.SongCut_0.1.0_x64-setup.exe) |
| Linux · x64 | [下载 AppImage](https://github.com/Sakuranda/VTuberSongCut/releases/download/v0.1.0/VTuber.SongCut_0.1.0_amd64.AppImage) / [下载 DEB](https://github.com/Sakuranda/VTuberSongCut/releases/download/v0.1.0/VTuber.SongCut_0.1.0_amd64.deb) |

预览包的可用平台、校验文件和签名状态以对应 Release 说明为准；安装前请核对 `SHA256SUMS`。桌面包由 GitHub Actions 构建。

#### 首次安装

- **macOS**：将应用拖入“应用程序”。预览包尚未公证；核对来源和校验值后，可到“系统设置 → 隐私与安全性 → 仍要打开”，或只对拾歌执行：

  ```sh
  xattr -dr com.apple.quarantine "/Applications/VTuber SongCut.app"
  ```

- **Windows**：运行 EXE；未签名预览包触发 SmartScreen 时，核对下载来源后选择“更多信息 → 仍要运行”。如被组织策略阻止，请联系管理员，不要关闭全局安全保护。
- **Linux**：给 AppImage 添加执行权限后打开，或使用系统包管理器安装 DEB。

#### 开始使用

安装后打开拾歌，导入录播，在左侧选择主播模型即可开始。第一次使用时，可到**模型训练**工作区训练自己的模型，或导入已有兼容模型。安装包不附带主播模型权重；详见[模型使用说明](docs/MODELS.md)。

### 自托管服务器

服务器准备好 Docker、Docker Compose 和 Git 后，运行：

```sh
git clone https://github.com/Sakuranda/VTuberSongCut.git && cd VTuberSongCut
./scripts/deploy.sh
```

脚本会构建并启动服务，生成初始账户并保存数据。默认只监听服务器本机；远程试用、密码管理和身份验证器初始化见[服务器部署指南](docs/DEPLOYMENT.md)。需要通过域名访问时，先将域名解析到服务器，再运行：

```sh
./scripts/deploy.sh --domain songs.example.com
```

域名模式使用 Caddy 提供 HTTPS，默认登录需要密码和身份验证器的六位 TOTP 动态验证码。账户配置、验证器绑定、备份和升级方法见[服务器部署指南](docs/DEPLOYMENT.md)。服务器版适用于个人或可信团队共享工作区。

### B 站录制与低配服务器

```sh
./scripts/deploy.sh --recorder
```

在录播库添加房间，通过独立的 **BililiveRecorder（BREC／录播姬）** 录制；已关闭的录制分段自动入库。管理员可在拾歌中调整录制画质、文件分段、弹幕保存与连接设置，并更新 B 站 Cookie。Cookie 只由服务端交给录播姬，不回显已有值。

网页默认使用最高 **320p** 的共享省流预览，按需准备最高 **1080p** 播放；预览不会替换录制原片，精确导出读取原始素材。实际录制画质取决于直播流与账号条件。

服务器默认启用低配预算：CPU 分块检测、受限计算队列和导出参数，训练关闭；先在本地训练，再由管理员导入兼容模型。编辑者可基于共享录播创建个人剪辑副本。参见[录制接入](docs/RECORDING.md)与[低配／多人配置](docs/LOW-RESOURCE-SERVER.md)。真实长录播的速度、内存和并发容量仍需在目标服务器验收。

### 从源码开发

开发环境、桌面调试和测试命令见[开发指南](docs/DEVELOPMENT.md)。

## 模块地图

| 路径 | 职责 |
| --- | --- |
| [`apps/web`](apps/web) | React / Vite 界面：录播库、切歌、独立训练工作区、登录与外观 |
| [`apps/desktop`](apps/desktop) | Tauri 桌面壳与本机服务生命周期 |
| [`services/studio`](services/studio) | FastAPI、SQLite 项目存储、任务队列、账户、录制与训练服务 |
| [`services/studio/studio/adapters`](services/studio/studio/adapters) | AutoSlicer、FFmpeg 和歌词适配 |
| [`packages/contracts`](packages/contracts) · [`patches`](patches) | 模型来源清单与可审阅的 Apple Silicon 补丁 |
| [`scripts`](scripts) · [`deploy`](deploy) · [`packaging`](packaging) | 开发、部署、Docker / Caddy 配置和桌面打包 |
| [`docs`](docs) | 使用、开发、部署与设计文档 |

## 文档

- [常见问题](docs/FAQ.md) — 模型选择、标注与训练入门
- [模型使用说明](docs/MODELS.md) — 模型来源、格式及 AutoSlicer 使用方法
- [服务器部署](docs/DEPLOYMENT.md) — Docker、HTTPS、账户与数据持久化
- [录制接入](docs/RECORDING.md) · [低配与多人配置](docs/LOW-RESOURCE-SERVER.md)
- [外观与皮肤](docs/APPEARANCE.md) · [运行缓存](docs/RUNTIME-CACHE.md)
- [开发指南](docs/DEVELOPMENT.md) — 源码运行、桌面调试与验证
- [发行维护](docs/RELEASING.md) — 自动构建与发布流程
- [架构设计](docs/ARCHITECTURE.md) · [交互代码地图](docs/architecture/README.md) · [路线图](docs/ROADMAP.md)

## Contributing

欢迎提交问题、改进界面、完善模型适配与文档。开始前请阅读 [Contributing Guide](CONTRIBUTING.md)，并尽量让每个 Pull Request 聚焦一个清晰的改动。

遇到问题时，可在 [Issues](https://github.com/Sakuranda/VTuberSongCut/issues) 中附上系统信息、操作步骤和相关日志。

## License

本项目代码采用 [MIT License](LICENSE)。

感谢 [AutoSlicer-v2](https://github.com/anAtheist987/AutoSlicer-v2) 提供模型训练与演唱检测基础。第三方项目保留各自的版权与许可证；模型权重、字体和录播素材遵循其各自的使用条款。详见 [Third-party Notices](THIRD_PARTY_NOTICES.md)。
