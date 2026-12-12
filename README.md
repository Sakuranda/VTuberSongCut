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

拾歌可以从 VTuber 录播里找出指定主播的演唱片段。你可以在**模型训练**中用自己的录播训练检测模型，再到**录播切歌**试听、微调切点和添加歌词，最后导出单曲或合辑。

**模型训练与演唱检测基于 [AutoSlicer-v2](https://github.com/anAtheist987/AutoSlicer-v2)。** 拾歌在其基础上提供可视化标注、训练管理、剪辑与导出流程，并维护独立的 Apple Silicon 兼容补丁。

## 项目特性

| 特性 | 说明 |
| --- | --- |
| 自动寻找演唱片段 | 选择对应主播的模型，从录播中检测演唱区间 |
| 模型训练 | 从一场录播挑选片段训练，或用多场录播完整标注、独立验证 |
| 精细调整切点 | 放大波形、拖选并试听，使用时间戳、I/O 快捷键和方向键微调 |
| 多种歌词样式 | 导入 LRC，使用单行、经典双行或左右双行 KTV 布局 |
| 灵活导出 | 多段分别保存或合并，自定义文件名，支持 MP4、MOV、MKV 和 MP3 |
| TrueNAS 录播库 | 自动检测 biliup 的新录播并导出 MP4，支持在线剪辑、封面生成、人工复核和定时投稿 |
| 视频和音频参数 | 可选 H.264 / HEVC、分辨率、帧率、画质和码率 |
| 两种使用方式 | 个人电脑桌面应用，或通过浏览器访问自托管服务器 |

支持 MP4、FLV、MKV、MOV、WebM 及常见音频格式。素材、模型与处理结果保存在运行拾歌的设备上。

> [录播库识曲](docs/TRUENAS.md#识别歌名和命名-mp4) 可用本地听写和歌词索引、在线指纹识别、中文副歌推荐和人工改名。剪辑台仍支持本地 LRC 导入。KTV 逐字高亮需要已有词级时间信息。

## Quick Start

以下操作对应当前仓库的界面。若下载的安装包界面不同，可按[开发指南](docs/DEVELOPMENT.md)从源码启动本地工作台。

### 个人电脑

前往 **[Releases](https://github.com/Sakuranda/VTuberSongCut/releases)**，下载适合系统的安装包：

| 系统 | 安装包 |
| --- | --- |
| macOS 15+ · Apple Silicon | [下载 DMG](https://github.com/Sakuranda/VTuberSongCut/releases/download/v0.1.0/VTuber.SongCut_0.1.0_aarch64.dmg) |
| Windows · x64 | [下载 EXE](https://github.com/Sakuranda/VTuberSongCut/releases/download/v0.1.0/VTuber.SongCut_0.1.0_x64-setup.exe) |
| Linux · x64 | [下载 AppImage](https://github.com/Sakuranda/VTuberSongCut/releases/download/v0.1.0/VTuber.SongCut_0.1.0_amd64.AppImage) / [下载 DEB](https://github.com/Sakuranda/VTuberSongCut/releases/download/v0.1.0/VTuber.SongCut_0.1.0_amd64.deb) |

当前预览版尚未完成 Apple 公证或 Windows 发行者签名，首次打开可能出现系统提示。以下操作仅用于从**本仓库 Releases** 下载、并已核对对应 `SHA256SUMS` 的安装包。

#### macOS 首次安装

1. 打开 DMG，把 **VTuber SongCut.app** 拖入“应用程序”（Applications）文件夹，再打开应用。
2. 如果提示“无法验证开发者”或“Apple 无法检查是否包含恶意软件”，到 **系统设置 → 隐私与安全性 → 仍要打开**，按提示确认。参见 [Apple 官方说明](https://support.apple.com/zh-cn/102445)。

也可以在确认安装包来源后，打开“终端”，执行这一行，再重新打开拾歌：

```sh
xattr -dr com.apple.quarantine "/Applications/VTuber SongCut.app"
```

这条命令只移除**拾歌应用及其内部文件**的下载隔离标记，不会为应用签名或公证。如果安装在其他位置，请替换引号内的路径；遇到权限不足可使用上面的系统设置方式。

#### Windows 首次安装

1. 双击下载的 `.exe` 安装程序。
2. 如果出现 SmartScreen 的“Windows 已保护你的电脑”，点击 **更多信息 → 仍要运行**，再按安装向导完成安装。参见 [Microsoft 官方说明](https://github.com/MicrosoftDocs/windows-dev-docs/blob/docs/hub/apps/package-and-deploy/smartscreen-reputation.md)。
3. 如果安装器提示缺少 **Microsoft Edge WebView2 Runtime**，保持联网并按提示完成安装。

如果没有“仍要运行”，或提示由“智能应用控制”（Smart App Control）或组织策略阻止，上述 SmartScreen 步骤不适用；请联系设备管理员，或使用[服务器版](#自托管服务器)通过浏览器访问。Smart App Control 与 SmartScreen 的区别见 [Microsoft 常见问题](https://support.microsoft.com/en-us/windows/security/threat-malware-protection/smart-app-control-frequently-asked-questions)。

> 遇到明确的恶意软件告警，或下载文件的校验值不一致时，请停止安装并反馈问题。无需全局关闭 Gatekeeper、SmartScreen 或杀毒软件。

#### 从一场录播训练主播模型

安装包不附带主播模型权重。已有兼容模型时，可以直接[导入模型](docs/MODELS.md#在拾歌里选择或导入模型)，跳到下一节。

1. 在**模型训练**中填写主播名称，点**创建训练项目**。拖入一场录播后，选择**仅用选段**。
2. 在波形上拖出主播唱歌的部分，按 `P` 试听，选**主播唱歌**并点**添加标注**。再标几段说话、伴奏或他人演唱，每段至少 2 秒，彼此不要重叠。
3. 点**开始训练模型**。选段模式只使用已标内容，分别留出约 20% 的主播演唱和其他声音做验证。完成后选**用此模型去切歌**。

同一场录播的验证分数可能偏高。建议用另一场录播试剪，检查漏歌和误切。也可以按[整场复核流程](docs/FAQ.md#training)分开准备训练与验证录播。

#### 从录播导出单曲或合辑

1. 在**录播切歌**确认主播模型，拖入要处理的录播，点**检测演唱**。检测前会自动保存项目，已有片段会保留。
2. 逐段试听，拖动边界或输入时间微调。点**查漏**可试听上次检测中未成段的疑似演唱，确认后再添加。也可以直接在波形上拖选。按需填写歌名、原唱和演唱者，导入 LRC 歌词。
3. 点右上角的**导出**。默认导出当前片段，也能勾选多段，分别导出或按录播时间合并。选择格式、画质和[文件命名模板](docs/FAQ.md#export)，完成后在**任务记录**中下载。

桌面发行包由 GitHub Actions 构建。发行版本、校验文件及签名状态以对应 Release 说明为准。

### 自托管服务器

服务器准备好 Docker、Docker Compose 和 Git 后，运行：

```sh
git clone https://github.com/Sakuranda/VTuberSongCut.git && cd VTuberSongCut
./scripts/deploy.sh
```

脚本会构建并启动服务，生成访问凭据并保存数据。需要通过域名访问时，先将域名解析到服务器，再运行：

```sh
./scripts/deploy.sh --domain songs.example.com
```

域名模式使用 Caddy 提供 HTTPS。配置、备份和升级方法见[服务器部署指南](docs/DEPLOYMENT.md)。服务器版适用于个人或可信团队共享工作区。

### 从源码开发

开发环境、桌面调试和测试命令见[开发指南](docs/DEVELOPMENT.md)。

## 文档

- [常见问题](docs/FAQ.md) — 模型选择、标注快捷键、剪辑和导出命名
- [模型使用说明](docs/MODELS.md) — 模型来源、格式及 AutoSlicer 使用方法
- [服务器部署](docs/DEPLOYMENT.md) — Docker、域名与数据持久化
- [TrueNAS 与 biliup](docs/TRUENAS.md) — 自动切片、账号连接、复核和投稿
- [发行维护](docs/RELEASING.md) — 自动构建与发布流程
- [架构设计](docs/ARCHITECTURE.md) · [路线图](docs/ROADMAP.md)

## Contributing

欢迎提交问题、改进界面、完善模型适配与文档。开始前请阅读 [Contributing Guide](CONTRIBUTING.md)，并尽量让每个 Pull Request 聚焦一个清晰的改动。

遇到问题时，可在 [Issues](https://github.com/Sakuranda/VTuberSongCut/issues) 中附上系统信息、操作步骤和相关日志。

## License

本项目代码采用 [MIT License](LICENSE)。

感谢 [AutoSlicer-v2](https://github.com/anAtheist987/AutoSlicer-v2) 提供模型训练与演唱检测基础。第三方项目保留各自的版权与许可证；模型权重、字体和录播素材遵循其各自的使用条款。详见 [Third-party Notices](THIRD_PARTY_NOTICES.md)。
