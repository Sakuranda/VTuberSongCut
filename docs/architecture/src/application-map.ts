import type { ArchitectureRepository, SourceRef } from "./model";

export type ApplicationModuleId =
  | "workbench"
  | "recording"
  | "library"
  | "detection"
  | "export"
  | "training"
  | "management";

export interface ApplicationModule {
  id: ApplicationModuleId;
  title: string;
  subtitle: string;
  description: string;
  connection: string;
  capabilities: string[];
  implementation: string;
  code: { node: string; symbol?: string }[];
}

/** Application-level descriptions, independent from the HTML renderer. */
export class ApplicationCatalog {
  readonly flow: ApplicationModuleId[] = [
    "recording",
    "library",
    "detection",
    "export",
  ];
  readonly modules: readonly ApplicationModule[] = [
    {
      id: "workbench",
      title: "交互工作台",
      subtitle: "你直接操作的地方",
      description:
        "在浏览器或桌面程序中查看录播、调整歌曲片段、修改字幕和提交导出。",
      connection:
        "工作台把下面各个模块连在一起；拖动时间轴时先修改草稿，保存或导出时才交给后台处理。",
      capabilities: [
        "鼠标拖动、快捷键和时间戳调整边界",
        "切换预览清晰度，设置歌词与字幕样式",
        "查看处理进度，保存自己的剪辑",
      ],
      implementation:
        "网页负责交互，独立的时间计算和预览规则负责复用，后台负责保存与处理。",
      code: [
        { node: "fe-app", symbol: "App" },
        { node: "fe-timeline", symbol: "Timeline" },
        { node: "fe-editing", symbol: "validateProject" },
      ],
    },
    {
      id: "recording",
      title: "直播录制",
      subtitle: "把直播保存下来",
      description:
        "连接录播姬，管理 B 站直播间，并把录制完成的文件自动加入素材库。",
      connection:
        "录制器保存原片；一段文件录好后通知拾歌，再交给素材与预览模块。",
      capabilities: [
        "添加房间，开关自动录制或手动开始／停止",
        "完成文件自动入库，重复通知不重复导入",
        "磁盘空间不足时暂停自动录制并提示",
      ],
      implementation:
        "独立录播姬负责实际录制，拾歌负责控制、检查完成事件和登记素材。",
      code: [
        { node: "fe-recordings", symbol: "RecordingsWorkspace" },
        { node: "be-recorder", symbol: "RecorderService.accept" },
        { node: "be-recorder-api", symbol: "recording_router" },
      ],
    },
    {
      id: "library",
      title: "素材与预览",
      subtitle: "原片存好，预览省流",
      description:
        "接收录播或手动上传的视频，保留原始文件，并准备适合网页观看的播放版本。",
      connection:
        "录制文件和手动上传都从这里进入；预览交给工作台播放，原片留给检测和导出使用。",
      capabilities: [
        "导入 MP4、FLV 等录播文件",
        "默认共享 320p 预览，需要时切到最高 1080p",
        "个人剪辑副本共用原片，不重复复制大文件",
      ],
      implementation:
        "媒体工具读取素材信息和生成预览，项目记录保存素材与预览之间的对应关系。",
      code: [
        { node: "be-studio", symbol: "Studio.preview" },
        { node: "be-media", symbol: "FFmpegMedia.preview" },
        { node: "fe-playback", symbol: "previewReady" },
      ],
    },
    {
      id: "detection",
      title: "智能切歌",
      subtitle: "找出主播演唱片段",
      description:
        "使用选定的主播模型，从录播中找出正在唱歌的部分，交给你确认和细调。",
      connection:
        "它读取素材库的原始音频，使用模型训练模块提供的模型，把候选片段送回工作台。",
      capabilities: [
        "按目标主播模型检测演唱区间",
        "支持 CPU 分块检测，控制长录播的内存使用",
        "保留已经手工调整的片段，复用相同检测结果",
      ],
      implementation: "检测服务调用模型进程，再把检测到的时间区间加入项目。",
      code: [
        { node: "be-studio", symbol: "Studio.detect" },
        { node: "be-detector", symbol: "AutoSlicerDetector.detect" },
        { node: "be-inference", symbol: "predict_stream" },
      ],
    },
    {
      id: "export",
      title: "成品导出",
      subtitle: "得到视频和音频",
      description: "确认片段后，从高清原片生成 MP4、MP3，并根据需要加入字幕。",
      connection:
        "工作台提供片段边界和设置，导出模块按队列处理，然后把下载结果返回工作台。",
      capabilities: [
        "视频与音频可同时或单独导出",
        "精确导出支持字幕和规格调整",
        "快速导出减少编码，但切点受关键帧影响",
      ],
      implementation:
        "保存提交时的剪辑快照，交给媒体工具处理；相同结果可以复用。",
      code: [
        { node: "fe-export-controls", symbol: "ExportControls" },
        { node: "be-studio", symbol: "Studio.export" },
        { node: "be-media", symbol: "FFmpegMedia.render" },
      ],
    },
    {
      id: "training",
      title: "模型训练",
      subtitle: "让系统认识目标主播的演唱",
      description:
        "在本地准备录播、标注演唱区间，训练自己的模型；也可以导入兼容模型。",
      connection:
        "训练好的模型进入模型库，再由智能切歌选择使用。低配服务器主要使用模型，本地电脑负责训练。",
      capabilities: [
        "训练与切歌分开操作",
        "标注目标主播／其他演唱，区分训练和验证素材",
        "训练成功后登记模型，切歌时选择使用",
      ],
      implementation:
        "训练工作台准备数据，独立训练任务生成模型；模型库负责校验和保管。",
      code: [
        { node: "fe-training", symbol: "TrainingWorkspace" },
        { node: "be-training", symbol: "TrainingService.start" },
        { node: "be-models", symbol: "ModelLibrary.register_file" },
      ],
    },
    {
      id: "management",
      title: "运行管理",
      subtitle: "让多人使用更稳定",
      description: "在所有模块背后处理账号权限、任务排队、资源限制和缓存回收。",
      connection:
        "它为整个流程提供保护：谁能操作、任务何时执行、文件怎样保存和清理。",
      capabilities: [
        "共享素材与个人剪辑分开，限制越权访问",
        "限制同时处理的重任务、上传和播放负担",
        "支持任务取消、状态恢复和缓存清理",
      ],
      implementation:
        "访问规则、队列和缓存各有独立实现，不放在页面按钮中判断。",
      code: [
        { node: "be-access", symbol: "Access" },
        { node: "be-jobs", symbol: "JobRunner" },
        { node: "be-cache", symbol: "RuntimeCache" },
      ],
    },
  ];
  constructor(private readonly repository: ArchitectureRepository) {}
  get(id: string): ApplicationModule {
    return this.modules.find((module) => module.id === id) || this.modules[0];
  }
  sources(module: ApplicationModule): SourceRef[] {
    return module.code.flatMap(({ node, symbol }) => {
      const refs = this.repository.node(node)?.sources || [];
      const selected = refs.find((ref) => ref.symbol === symbol) || refs[0];
      return selected ? [selected] : [];
    });
  }
}
