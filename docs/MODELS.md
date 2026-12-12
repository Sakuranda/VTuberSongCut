# 模型、原项目与训练

## 原项目与文件位置

运行 `scripts/setup_model.py` 后，AutoSlicer 原项目位于拾歌仓库下的 `upstream/AutoSlicer-v2/`。这是独立 Git 仓库，安装脚本基于固定提交创建 `feat/apple-silicon` 分支并应用兼容补丁。训练入口是 `src/train.py`，推理入口是 `src/infer.py`；更多参数见 [原项目 README](https://github.com/anAtheist987/AutoSlicer-v2#readme)。

训练界面、通用数据准备与模型库由拾歌主仓库提供；独立上游仓库只承载 Apple Silicon 兼容修改。

默认共用拾歌根目录的 Python 环境 `.venv`，官方阿梓检查点位于 `var/models/best.pt`。主仓库保存 [固定来源与 SHA-256](../packages/contracts/model-source.json) 和 [兼容补丁](../patches/0001-apple-silicon.patch)；原项目克隆、模型、录播及训练产物均被 Git 忽略。安装与配置参见 [开发指南](https://github.com/Sakuranda/VTuberSongCut/blob/main/docs/DEVELOPMENT.md)。

## 在拾歌里选择或导入模型

先确认要找哪位主播的歌声。桌面安装包不附带主播权重。如果已经准备了官方阿梓模型，它会列为预置模型，仅供处理阿梓的录播。拾歌不会在未选择模型时自动用阿梓模型检测其他主播。

1. 已有模型文件时，在模型库选取文件并导入。没有现成模型时，可以先[训练自己的检测器](#train)。
2. 在**录播切歌**选择对应的主播模型，或从训练结果点**用此模型去切歌**。可以拖入新的录播，也可以打开已有项目并检查此前保存的模型。
3. 运行设备可保留 `auto`，让程序自动选择。Apple Silicon 环境支持时可用 `mps`，也可用 `cpu`。
4. 点**检测演唱**。拾歌会先保存项目中的模型、设备和片段编辑，再追加与现有片段不重叠的检测结果。试听和[微调后再导出](FAQ.md#cut)。

### 连唱和长间奏

部分模型在检查点的 `songcut_postprocess` 中保存起止阈值、短段过滤、合并间隔和前后预留秒数。拾歌会自动采用这些参数。未提供参数的模型沿用 AutoSlicer 的默认切分方式。

模型还可以设置 `split_long_s`（120–1800 秒）。例如设置为 350 时，拾歌只对达到 5 分 50 秒的候选段额外分析立体声音轨，在人声和伴奏同时明显减弱的位置尝试分歌。单声道或没有明显停顿的连唱可能仍在同一个片段里。长间奏也可能被识别成换歌，导出前请试听切点。直接运行上游 `infer.py` 时不会读取这些拾歌专用参数。

导入接受 `.pt` / `.pth`，但扩展名相同并不代表模型兼容。必须是 AutoSlicer 格式的检查点，包含模型参数和建模配置；目前支持 log-mel 输入的 CRNN / TCN，输出为二分类，或多分类中第 1 类代表“目标主播唱歌”。不支持 PANNs / embedding 输入、任意 PyTorch 模型或 RVC 音色模型。声线名称是人工说明，程序不会从权重可靠推断主播身份。

导入时，服务在独立模型 Python 进程中以 `weights_only=True` 读取检查点，检查配置、参数及模型是否可加载；失败会显示原因。可通过 `SONGCUT_MODEL_PYTHON` 指向另一个已安装模型依赖的 Python 环境，默认使用当前环境。每次检测任务记录模型名称、文件 SHA-256 与运行设备，便于追溯结果。

**导入只会加载已有的检测器。** 如果要让模型学习另一位主播的歌声，请用该主播的录播进行标注和训练。拾歌检测的是目标主播唱歌的时间范围，歌名和原唱由用户填写，歌词从本地文件导入。声音不会被替换。

## 直接使用原项目检测

下面命令从拾歌根目录运行，使用已准备好的环境、模型和本地录播。把输入路径改成自己的真实文件：

```sh
.venv/bin/python upstream/AutoSlicer-v2/src/infer.py \
  --device auto \
  --input "var/media/recording.flv" \
  --checkpoint var/models/best.pt \
  --out-dir var/manual-inference
```

输出包括 `recording.segments.json` 的时间区间和 `recording.probs.npy` 的逐帧概率。输入是阿梓以外的主播时，应换用针对该主播训练的兼容检查点；官方阿梓检测器不代表通用主播模型。

末尾加 `--cut-video` 可让原项目同时切视频。它调用 FFmpeg 流复制，切点受关键帧影响，不能保证逐帧精确；需要校正边界、字幕和重新编码导出时，使用拾歌工作台。`--device mps` 可在受支持的 Apple Silicon 环境使用 MPS，`--device cpu` 可改为 CPU；明确请求不可用设备会报错。原项目还支持 B 站链接，参数与下载说明见其 README。

<a id="train"></a>
## 在拾歌训练自己的主播检测器

拾歌提供图形界面和数据准备，调用 AutoSlicer 的原版 CRNN 训练程序。原项目本身没有训练 GUI。首次使用可先看[标注步骤与快捷键](FAQ.md#training)。

**模型训练**中可标四种声音。两种训练方式都执行二分类检测，只有“主播唱歌”标为 1，“说话聊天”“伴奏与背景声”“他人或原唱”都标为 0。四种标注方便复听和补充不同类型的样本，模型不会分别识别其他歌手的身份。

| 训练方式 | 素材与标注要求 | 空白区间 | 验证方式 |
| --- | --- | --- | --- |
| **仅用选段** | 一场或多场录播，至少一段主播唱歌和一段其他声音，每段至少 2 秒 | 忽略 | 主播演唱与其他声音各留最后约 20% 的完整帧 |
| **整场复核** | 各场都要完整复核，训练集和验证集各至少一场，两组都要有主播演唱和其他声音 | 全部当作其他声音 | 用与训练集不同的整场录播独立验证 |

选段模式按原录播的 320 毫秒时间网格取完全落在标注内的帧。训练与验证使用不同的时间帧。程序只解码所选区间，按块提取特征。若训练部分短于设置的采样窗口，窗口会缩短到可用时长。2 秒是每段的最低长度，想提高效果还需收集不同歌曲、音量、说话声和背景音乐。由于同场录播的收音环境和内容相近，验证分数可能偏高。

整场模式按帧中心是否落在主播演唱区间内生成标签。要验证新录播上的表现，请按整场分组，避免把同一场录播剪开或转码后分到两组。漏标的歌会作为负例，请仔细复核。

点**开始训练模型**后，拾歌准备特征、逐帧标签和训练清单。可查看进度、日志和验证结果，或取消任务。权重通过检查后会登记到模型库，和预配置、导入的模型一起管理。完成后请另外找一场未参与训练或验证的真实录播检查误切、漏歌与切点。合成音频只能验证程序能否运行。

源码模式的训练数据和任务产物保存在 `var/training/`，桌面发行版使用[系统用户数据目录](https://github.com/Sakuranda/VTuberSongCut/blob/main/docs/RELEASING.md#data-and-signatures)，Docker 使用持久化的 `/data`。每次任务会保存训练方式、数据集与设置快照。服务重启后，运行中的任务会标为中断，需要重新发起。

## 高级：直接使用原项目训练

不通过拾歌界面时，需要自行准备特征、标签与训练/验证清单。原项目 `scripts/cache_fullband.py`、`scripts/gold_azusa.py` 和 `scripts/build_v2_labels.py` 是参考脚本，包含写死的主播目录、录播编号和既有缓存假设，直接运行不会生成自己的可用数据集。`gold_azusa.py` 读取带 `Name` / `Start` / `Duration` 列的制表符分隔标注，并依赖已有负例清单。拾歌训练工作区已经在主仓库完成通用数据准备，无需修改这些原项目脚本。

准备好四类标签及 `data/processed/v2_train.json`、`data/processed/v2_val.json` 后，下面给出 MPS 训练与验证示例；需要受支持的 Apple Silicon 环境。其他设备可按实际环境将 `mps` 改为 `cpu` 或 `cuda`。从拾歌根目录进入原项目，使用根目录的共享环境：

```sh
cd upstream/AutoSlicer-v2
../../.venv/bin/python src/train.py \
  --device mps --model crnn --run-name my_streamer_mps \
  --classes 4 --batch-size 2 --num-workers 0 \
  --manifest data/processed/v2_train.json \
  --val-manifest data/processed/v2_val.json \
  --steps 8000 --val-every 1000

../../.venv/bin/python scripts/eval_dump.py \
  --device mps --checkpoint runs/my_streamer_mps/best.pt \
  --val-manifest data/processed/v2_val.json \
  --out-dir runs/my_streamer_mps/val_probs
```

该示例要求第 1 类为目标主播唱歌，其他类别沿用原项目四类定义；只有二分类标签时应采用相应二分类配置，不能仅把 `--classes` 改成 4。训练完成后，将 `upstream/AutoSlicer-v2/runs/my_streamer_mps/best.pt` 导入拾歌，再用未参与训练的真实录播检查。

MPS 训练的神经网络使用 FP32；频谱特征在 CPU 计算后传入 MPS。先用小 batch 检查内存和训练行为，再按素材增加规模。原项目的 Demucs 自监督数据工厂与 PANNs 实验路径尚未完成 MPS 适配，不属于当前支持的 MPS 训练流程。
