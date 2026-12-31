# 拾歌 · VTuber SongCut 架构

VTuber直播自动歌切工具。当前优先支持 macOS Apple Silicon，本地处理录播；浏览器控制台与桌面控制台共享业务服务。Windows、Linux 与可分发安装包按路线图验证后再宣布支持。

## 架构选择

采用模块化单体：一个 FastAPI 服务管理工程、任务和文件。`JobRunner` 串行执行检测、渲染等工程任务；训练使用独立进程，发布模块另有识曲和封面线程池。模型 Python、FFmpeg 和可选 Rust CLI 通过进程边界接入，不是独立部署的网络服务。

```mermaid
flowchart TB
    Web[浏览器控制台 · React / Vite] --> API[本地 FastAPI]
    Desktop[桌面控制台 · Tauri 壳] --> Web
    API --> Domain[工程领域模型与用例]
    Domain --> Store[SQLite · 工程版本与任务记录]
    Domain --> Worker[串行工作器]
    Worker --> Detector[SingingDetector 适配器]
    Worker --> Renderer[ClipRenderer 适配器]
    Detector --> Process[独立 Python 进程 · AutoSlicer]
    Renderer --> FFmpeg[FFmpeg / FFprobe]
    API --> Audio[波形与电平 · Rust CLI 或 Python]
    Process --> Audio
    Audio --> FFmpeg
    API --> Library[录播库与角色配置]
    Library --> Training[引用训练与模型库]
    Library --> Publish[识曲、封面与投稿草稿]
    Publish --> Bili[人工确认后交给 biliup]
    Store --> Files[本地源文件、临时文件、输出文件]
```

`create_app()` 注册角色和录播路由；设置 `SONGCUT_RECORDINGS` 后还注册投稿与连接管理。仓库的 [OpenAPI](../packages/contracts/openapi.json) 是启用录播目录时的完整契约，不代表每个实例都启用了外部服务。

## 仓库边界

| 路径 | 职责 |
| --- | --- |
| `apps/web` | React/Vite 控制台；上传、预览、片段与字幕编辑、任务状态 |
| `apps/desktop` | Tauri 启动与桌面集成；复用 Web 界面 |
| `crates/songcut-audio` | FFmpeg 解码后的原生音频分析 CLI |
| `services/studio/studio/domain.py` | Pydantic 工程、片段、歌词、任务记录及不变量 |
| `services/studio/studio/ports.py` | 可替换能力的 Python Protocol |
| `services/studio/studio/adapters` | 检测器、媒体工具等具体接入 |
| `services/studio/studio/store.py` | SQLite 持久化与乐观并发控制 |
| `services/studio/studio/jobs.py` | 串行任务执行与状态管理 |
| `upstream/AutoSlicer-v2` | 独立 Git 仓库，保留上游历史与 `feat/apple-silicon` 分支 |
| `patches/0001-apple-silicon.patch` | Apple Silicon 兼容修改的可审阅补丁 |
| `var` | 默认本地运行数据；不提交素材、模型或凭据 |

接口层不得成为模型能力的依赖；适配器不导入 HTTP 层或 UI。将来更换检测模型、歌词源或发布目标，应实现相应端口，不重写时间轴与工程模型。

## 录播、角色与投稿边界

`recordings.py` 索引 `SONGCUT_RECORDINGS` 下的原始录播，归档只改 SQLite 标记。`media_ownership.py` 按解析后的路径隔离工作目录与原片目录，默认仅允许手动生成整场预览。`SONGCUT_ALLOW_FULL_PREVIEW_COPY=0` 禁止生成，设为 `1` 则允许打开录播时自动生成。预览始终写入工作目录，部署时仍应只读挂载原片。

`characters.py` 按文件名前缀匹配角色，可从 biliup 同步主播信息。角色配置分别保存演唱者、检测模型、自动处理选项、标题模板、投稿账号和封面提示词。工程与草稿通过角色 ID 关联；历史数据可先预览再回填。

`publishing.py` 管理草稿、复核和提交。投稿只接受受管的 `exports` MP4、旧版同一稿件的 `publishing/<稿件 ID>/video.mp4` 和 `publishing` 封面，检查路径、链接与文件状态；`named` 可保留受管成片的命名硬链接。`SONGCUT_PUBLISH_STAGING` 必须独立于原片和上述目录。仅对不支持单独挂载的旧版 biliup，可在未设置暂存目录时显式启用 [只新建投稿副本的兼容模式](TRUENAS.md)，不覆盖或清理共享目录中的文件。提交前核对版本、片段、字幕样式和封面复核状态，用户确认后才交给 biliup。`submitted` 表示收到任务回执，不表示平台已发布；回执不明或提交中重启转为 `uncertain`，人工核对后再处理。

## 原生音频分析

工程和训练时间轴共用 `adapters.waveform.waveform`，模型边界分析使用 `model_probe.stereo_levels`。两者优先调用 `adapters/rust_audio.py`，可用 `SONGCUT_AUDIO_BIN` 指定程序。设置 `SONGCUT_DISABLE_RUST_AUDIO=1` 直接走 Python；程序缺失或适配器返回 `None` 时回退到原 FFmpeg + Python/NumPy 路径。波形为整数峰值列表；电平为每 100 ms 一行的 mid/side dB，类型为 float32，形状 `[窗口数, 2]`。不足一窗的 `[0, 2]` 是有效结果。

原生结果按源文件身份、程序版本时间和命令参数缓存在数据目录 `cache/audio`，共用 256 MiB 预算；写缓存失败不丢弃计算结果。`analyze` 和 `logmel` 是 CLI 的额外能力，当前两个入口分别调用 `waveform` 和 `levels`，未替换训练特征提取。

在仓库根运行 `scripts/build_rust_audio.sh` 构建本机 release，或运行 `scripts/build_rust_audio.sh linux/amd64` 用 Docker 为 TrueNAS N100 构建通用 x86-64 GNU 二进制。两者打印 SHA-256，产物分别位于 `crates/songcut-audio/target/release/` 和 `crates/songcut-audio/target/x86_64-unknown-linux-gnu/release/`。目标机仍需兼容的 glibc 和 FFmpeg。

## 时间轴与工程数据

所有领域时间统一为**源录播绝对时间、整数毫秒**。`Clip.start_ms/end_ms`、`LyricCue` 和 `LyricWord` 均遵守此规则。渲染时才减去片段起点转换为字幕相对时间；转换 LRC、模型秒值时集中进行舍入。不得把片段相对歌词写回为源绝对时间。

`Project` 带有 `schema_version` 和 `revision`。编辑携带已有 revision，SQLite 只接受版本匹配的更新，冲突交由客户端重新读取并处理。片段 ID 唯一，起点小于终点，终点不得超过源长度。歌词词级区间有序并位于所属行内。手动微调保存元数据，不破坏源文件。`Project.source_fps` 保存探测所得真实帧率（允许未知），控制台逐帧微调用 `1000 / source_fps` 毫秒作为一步；例如 29.97 fps 不应硬编码成 25/30 fps。领域时间最终仍取整数毫秒，未知帧率须明确使用回退步长。

`Clip.original_artist` 是原唱/歌曲署名信息，`Clip.performer` 是本次直播演唱者，两者分开保存。识曲返回 `SongCandidate` 列表，包含来源、证据、可选置信度和链接；候选被人工确认前不能冒充确定答案。当前候选结构的 `artist` 仍由具体提供方解释，后续需保留提供方原始字段以免错误归一。

## 能力端口与处理链

| 端口 | 输入/输出与责任 |
| --- | --- |
| `SingingDetector` | 源文件 → 候选唱歌区间；当前接入 AutoSlicer |
| `SongIdentifier` | 音频样本 → 歌曲候选；实际流程由 `song_search` 编排 |
| `LyricsProvider` | 歌曲候选 → 歌词行；只解决歌词来源 |
| `LyricsAligner` | 音频、已知文本、源偏移 → 带时间歌词；只解决对齐 |
| `ClipRenderer` | 工程与片段 → MP4、MP3 等输出 |
| `CoverGenerator` | 工程与片段 → 封面图片；独立扩展 |
| `TitleGenerator` | 片段 → 标题候选；独立扩展 |
| `Publisher` | 文件、元数据、幂等键 → 远端结果；B 站和音乐网站分别适配 |

表中是 `ports.py` 的职责约定，不代表每个协议都有独立实现。主链路为导入素材 → 媒体探测/预览 → 唱歌检测 → 人工校正 → 歌曲与歌词校正 → 字幕渲染 → 导出。`song_search` 可先尝试本地听写，未命中再查指纹。`song_titles` 核对切点和版本后更新片段及待审稿。标题引用的代表歌词不提供字幕时间；字幕可导入 LRC 或检索同步歌词并校正偏移，不等于对直播音频做强制对齐。

媒体适配器默认使用 imageio-ffmpeg 随包 FFmpeg（当前构建含 libass），允许通过 `SONGCUT_FFMPEG` 覆盖；FFprobe 仍默认从 PATH 查找，可用 `SONGCUT_FFPROBE` 指定。实际字幕烧录能力仍通过运行时能力探测确认。

字幕支持单行、经典双行与左右 KTV 布局。只有 `LyricCue.words` 有真实词级时间时才生成逐词推进；只有 LRC 行时间时只能行级显示/高亮，不通过平均分配字符时长伪装精确卡拉 OK。渲染产物可以重新生成，工程数据是编辑事实来源。

编码参数属于每个 `Clip.export_settings`，随工程保存；包括视频/音频输出开关、H.264/HEVC、源尺寸/720p/1080p/2160p、保留或指定帧率、CRF 质量模式或目标视频码率、MP3 音频码率。至少启用一种输出。导出任务使用提交时的工程快照与输入 revision，后续编辑不会悄悄改变已排队任务的编码设置。所选码率是编码器目标值，不能据此承诺最终文件精确大小。

## 任务与失败处理

`Job` 持久化 `queued/running/succeeded/failed/interrupted` 状态、输入工程版本 `input_revision`、消息和产物路径。单工作器限制同时运行的重任务，降低统一内存争用。子进程退出、无效检测输出、缺失 FFmpeg/检查点均应转为可见错误，不能返回空结果伪装成功。

**任务记录持久化不等于可靠队列。** 启动时 `Store.recover()` 将未完成的工程任务标为中断，需重新发起；不保证自动重派、断点续跑或恰好一次执行。

检测与渲染需记录其输入工程版本；后台任务完成时若工程已变化，必须避免覆盖新编辑。该行为是验收项目，完成情况以实际实现和测试为准。

## 设备、桌面与部署边界

设备选择应显式支持 `auto/mps/cpu/cuda`，先探测可用性再启动；MPS 不支持的操作应有清楚报错或经验证的回退路径。HTTP 服务与模型 Python 可分别配置，减少 PyTorch 环境冲突。Apple Silicon 优先走原生 arm64 Python，训练、推理、评估与特征缓存分别验证。

Tauri 负责服务生命周期、端口冲突、退出清理和桌面权限。Python、模型、FFmpeg、字体的打包、签名与更新需独立验收。浏览器模式默认面向本机；跨设备使用[带认证的服务器模式](DEPLOYMENT.md)。

## 切歌与主播训练

训练样本可上传，也可通过 `samples/from-recording` 引用录播库文件。后者保存 `recording_id`、路径、SHA-256 和 `source_kind=recording_reference`，不复制原片。可选导入工程片段作为待复核的目标区间；删除引用不删除录播。训练时原片必须仍可读且哈希匹配。

`training.py` 持久化训练数据集、素材、标注、用途、复核状态和训练任务。训练集与验证集按独立录播划分；完全相同的素材不允许重复导入，重编码或切分后的同场素材仍需用户自行避免泄漏。确认完整复核后，未标注区间成为非目标演唱；目标演唱标为 1，其余为 0。初版使用原模型的二分类 CRNN 路线，避免沿用旧脚本中写死的阿梓目录与标注假设。

`training_worker.py` 在独立模型 Python 中校验素材哈希，生成 log-mel 缓存、标签和绝对路径清单，调用原 `src/train.py`。任务使用数据集/训练设置快照；之后修改标注不会改变已提交任务。进度来自实际准备阶段、训练输出与验证历史。成功需要真正生成有限值权重；取消会清理所拥有的训练进程组。重启只标记中断并清理能够核实归属的训练进程，不声称自动续训。既有检测子进程在强制杀死服务后尚无同等级进程恢复清理。

`model_library.py` 将兼容检查点校验后复制到按 SHA-256 命名的受管模型目录。校验在模型解释器的独立进程运行，使用 weights-only 加载，检查结构、有限值、输出类别与时间降采样比例。来源区分预配置、导入和自行训练；不从权重猜测演唱者身份。模型不会随项目训练素材或原始检查点删除而消失。

切歌项目保存 `detector_model_id` 和 `detector_device`，没有模型选择时不能自动检测。训练成功的模型可一键带回切歌；尚未导入录播时保留待使用模型。检测任务记录实际模型 ID、名称、哈希及解析后的设备。API 对训练与检测做互斥检查，避免正常请求同时占用同一计算设备；视频导出仍使用独立媒体处理路径。
