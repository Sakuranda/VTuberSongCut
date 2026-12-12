import { StrictMode, useEffect, useRef, useState } from "react";
import { createRoot } from "react-dom/client";
import {
  ArrowUpFromLine,
  AudioLines,
  Check,
  CircleHelp,
  CloudUpload,
  Download,
  FileVideo,
  History,
  MicVocal,
  Scissors,
  X,
} from "lucide-react";
import { api } from "./api";
import type { Clip, ExportSettings, ModelCatalog, ModelInfo } from "./api";
import { RecordingEditor } from "./RecordingEditor";
import { UploadFeedback } from "./UploadFeedback";
import { ModelSelector, ModelManager } from "./ModelControls";
import { TrainingWorkspace } from "./TrainingWorkspace";
import { ExportDialog, JobInfo, Modal } from "./Output";
import { useRecording } from "./useRecording";
import "./styles.css";
import "./training.css";

function App() {
  const [workspace, setWorkspace] = useState<"cut" | "training">("cut");
  const cutting = workspace === "cut";
  const studio = useRecording(cutting);
  const { project, locked, busy, jobs, runningJob, capabilities } = studio;
  const [catalog, setCatalog] = useState<ModelCatalog | null>(null);
  const [catalogError, setCatalogError] = useState("");
  const [selected, setSelected] = useState("");
  const [dialog, setDialog] = useState<"export" | "jobs" | null>(null);
  const [dragging, setDragging] = useState(false);
  const [dismissed, setDismissed] = useState("");
  const upload = useRef<HTMLInputElement>(null);
  const clip =
    project?.clips.find((c) => c.id === selected) ?? project?.clips[0];
  const job = runningJob || jobs[0];
  async function refreshCatalog() {
    try {
      setCatalog(await api.models());
      setCatalogError("");
    } catch (e) {
      setCatalogError(e instanceof Error ? e.message : "无法读取模型库");
    }
  }
  useEffect(() => {
    function refresh() {
      if (!document.hidden) void refreshCatalog();
    }
    refresh();
    document.addEventListener("visibilitychange", refresh);
    return () => document.removeEventListener("visibilitychange", refresh);
  }, [workspace]);
  function change(next: "cut" | "training") {
    setWorkspace(next);
    window.scrollTo({ top: 0 });
  }
  function library() {
    change("training");
    requestAnimationFrame(() => {
      const section = document.getElementById("model-library");
      section?.focus();
      section?.scrollIntoView({ block: "start" });
    });
  }
  function useModel(model: ModelInfo) {
    studio.chooseModel(model.id);
    void refreshCatalog();
    change("cut");
  }
  const picker = (
    <ModelSelector
      catalog={catalog}
      modelId={project ? project.detector_model_id : studio.preferred}
      device={project?.detector_device ?? studio.device}
      disabled={locked || studio.conflict || studio.invalidTime || !!runningJob}
      onModel={studio.chooseModel}
      onDevice={studio.chooseDevice}
      onTrain={() => change("training")}
      onImport={library}
      onDetect={project ? () => void studio.run("detect") : undefined}
    />
  );
  function importFile(file?: File) {
    if (!file || locked) return;
    void studio.upload(file);
  }
  function update(clips: Clip[]) {
    studio.edit({ clips });
  }
  function setOutput(clips: Clip[], settings: ExportSettings) {
    if (!project) return;
    update(
      project.clips.map((item) =>
        clips.includes(item) ? { ...item, export_settings: settings } : item,
      ),
    );
  }
  function showDialog(next: "export" | "jobs") {
    document.querySelector<HTMLVideoElement>(".cut-stage video")?.pause();
    setDialog(next);
  }
  return (
    <>
      <header className="app-top">
        <div className="top-content">
          <div className="brand">
            <span>
              <AudioLines size={23} />
            </span>
            拾歌 <small>VTuber SongCut</small>
          </div>
          <nav aria-label="工作区">
            <button
              aria-current={cutting ? "page" : undefined}
              onClick={() => change("cut")}
            >
              <Scissors size={17} />
              录播切歌
            </button>
            <button
              aria-current={!cutting ? "page" : undefined}
              onClick={() => change("training")}
            >
              <MicVocal size={17} />
              模型训练
            </button>
          </nav>
          <div className="app-info">
            <span className="connection" data-online={!!capabilities}>
              {capabilities ? "服务已连接" : busy ? "连接中" : "服务未连接"}
            </span>
            <a href="/help/faq" target="_blank" rel="noreferrer">
              <CircleHelp size={16} />
              使用帮助
            </a>
          </div>
        </div>
      </header>
      <main className="app-main">
        {catalogError && (
          <div className="banner error" role="alert">
            {catalogError}
            <button onClick={refreshCatalog}>重试</button>
          </div>
        )}
        <section
          className={project ? "cut-workspace" : "cut-workspace welcome"}
          hidden={!cutting}
          aria-label="录播切歌工作区"
          onDragOver={(e) => {
            if (e.dataTransfer.types.includes("Files")) {
              e.preventDefault();
              if (!locked) setDragging(true);
            }
          }}
          onDragLeave={(e) => {
            if (!e.currentTarget.contains(e.relatedTarget as Node | null))
              setDragging(false);
          }}
          onDrop={(e) => {
            e.preventDefault();
            setDragging(false);
            importFile(e.dataTransfer.files[0]);
          }}
        >
          <input
            ref={upload}
            hidden
            type="file"
            accept=".mp4,.flv,.mkv,.mov,.webm,.avi,.ts,.m4v,.mp3,.wav,.m4a,.flac,.aac,.ogg,.opus,video/*,audio/*"
            onChange={(e) => {
              importFile(e.target.files?.[0]);
              e.target.value = "";
            }}
          />
          {studio.error && !studio.conflict && (
            <div className="banner error" role="alert">
              {studio.error}
              {!capabilities && (
                <button onClick={() => location.reload()}>重新连接</button>
              )}
              <button
                aria-label="关闭错误提示"
                className="icon-button"
                onClick={() => studio.setError("")}
              >
                <X size={16} />
              </button>
            </div>
          )}
          {studio.conflict && project && (
            <div className="banner error" role="alert">
              其他窗口更新了工程，本窗口的修改尚未写入。
              <button onClick={() => void studio.open(project.id)}>
                放弃修改，重新载入
              </button>
            </div>
          )}
          {studio.pollError && (
            <div className="banner">暂时无法读取任务进度，正在重试。</div>
          )}
          <UploadFeedback
            state={studio.uploadState}
            onRetry={() => upload.current?.click()}
            disabled={locked}
          />
          {!project ? (
            <div className="start-page">
              <h1>录播切歌</h1>
              <div className="start-grid">
                <button
                  className={
                    "import-card panel" + (dragging ? " dragging" : "")
                  }
                  disabled={locked}
                  onClick={() => upload.current?.click()}
                >
                  <span className="upload-emblem">
                    <CloudUpload size={29} />
                  </span>
                  <strong>拖放录播到这里</strong>
                  <span>
                    支持 MP4、FLV、MKV、MOV、WebM
                    <br />
                    及常见音频格式
                  </span>
                  <b className="primary">
                    <ArrowUpFromLine size={17} />
                    {busy || "导入录播"}
                  </b>
                </button>
                <div className="panel start-model">{picker}</div>
              </div>
              <div className="guide-row">
                <div>
                  <AudioLines />
                  <span>
                    <b>检测演唱</b>用主播模型找出歌声出现的时间
                  </span>
                </div>
                <div>
                  <Scissors />
                  <span>
                    <b>试听与微调</b>在波形上拖选，逐帧调整切点
                  </span>
                </div>
                <div>
                  <Download />
                  <span>
                    <b>导出成片</b>合并或分开保存，自定义格式和文件名
                  </span>
                </div>
              </div>
            </div>
          ) : (
            <>
              <div className="project-tools">
                <div className="project-title">
                  <FileVideo size={20} />
                  <select
                    aria-label="切换录播"
                    title={project.source_name}
                    value={project.id}
                    disabled={!!busy}
                    onChange={(e) => void studio.open(e.target.value)}
                  >
                    {studio.projects.map((p) => (
                      <option key={p.id} value={p.id}>
                        {p.source_name}
                      </option>
                    ))}
                  </select>
                  <button
                    disabled={locked}
                    onClick={() => upload.current?.click()}
                  >
                    <ArrowUpFromLine size={15} />
                    导入录播
                  </button>
                </div>
                {studio.dirty || studio.invalidTime ? (
                  <button
                    className="save text-action"
                    disabled={locked || studio.conflict || studio.invalidTime}
                    onClick={studio.save}
                  >
                    {studio.saving
                      ? "保存中…"
                      : studio.invalidTime
                        ? "时间待修正"
                        : "保存修改"}
                  </button>
                ) : (
                  <span className="saved">
                    <Check size={14} />
                    已保存
                  </span>
                )}
                <button onClick={() => showDialog("jobs")}>
                  <History size={16} />
                  任务记录
                </button>
                <button
                  className="primary"
                  disabled={!clip || studio.blocked || !capabilities?.ffmpeg}
                  onClick={() => showDialog("export")}
                >
                  <Download size={16} />
                  导出
                </button>
              </div>
              {!capabilities?.ffmpeg && (
                <p className="banner error">
                  找不到 FFmpeg，暂时无法生成波形、预览或导出。
                </p>
              )}
              {job && (runningJob || dismissed !== job.id) && (
                <div className="recent-job">
                  <JobInfo job={job} compact />
                  {!runningJob && (
                    <button
                      className="icon-button"
                      aria-label="收起最近任务"
                      onClick={() => setDismissed(job.id)}
                    >
                      <X size={16} />
                    </button>
                  )}
                </div>
              )}
              <RecordingEditor
                key={project.id}
                active={cutting}
                project={project}
                clip={clip}
                picker={picker}
                studio={studio}
                onSelect={setSelected}
                onEdit={update}
              />
              {dragging && <div className="drop-overlay">松开以导入新录播</div>}
              {dialog === "export" && clip && (
                <ExportDialog
                  project={project}
                  clip={clip}
                  onClose={() => setDialog(null)}
                  onSave={(clips, settings) => {
                    setOutput(clips, settings);
                    setDialog(null);
                    void studio.save();
                  }}
                  onExport={(clips, mode, settings, remember) => {
                    if (remember) setOutput(clips, settings);
                    setDialog(null);
                    void studio.run("export", { clips, mode, settings });
                  }}
                />
              )}
              {dialog === "jobs" && (
                <Modal title="任务记录" onClose={() => setDialog(null)}>
                  <div className="dialog-body history-list">
                    {jobs.length ? (
                      jobs.map((j) => <JobInfo key={j.id} job={j} />)
                    ) : (
                      <p className="hint">
                        检测、兼容预览和导出的记录会显示在这里。
                      </p>
                    )}
                  </div>
                </Modal>
              )}
            </>
          )}
        </section>
        <TrainingWorkspace
          active={!cutting}
          catalog={catalog}
          onModelsChanged={refreshCatalog}
          onUseModel={useModel}
          modelManager={
            <ModelManager
              catalog={catalog}
              onImported={refreshCatalog}
              onUse={useModel}
            />
          }
        />
      </main>
    </>
  );
}
createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <App />
  </StrictMode>,
);
