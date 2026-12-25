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
  LibraryBig,
  MicVocal,
  RefreshCw,
  Send,
  Scissors,
  SlidersHorizontal,
  X,
} from "lucide-react";
import { api } from "./api";
import type {
  CharacterProfile,
  Draft,
  Clip,
  ExportSettings,
  ModelCatalog,
  ModelInfo,
  SubtitleDefaults,
} from "./api";
import { RecordingEditor } from "./RecordingEditor";
import { UploadFeedback } from "./UploadFeedback";
import { ModelSelector, ModelManager } from "./ModelControls";
import { TrainingWorkspace } from "./TrainingWorkspace";
import { ExportDialog, JobInfo, Modal } from "./Output";
import { useRecording } from "./useRecording";
import { modelForUpload } from "./editing";
import { RecordingLibrary, useLibrary, errorText } from "./RecordingLibrary";
import {
  characterDisplayLabel,
  matchCharacterForSource,
  unsyncedClips,
  DEFAULT_SUBTITLE_STYLE,
} from "./recordings";
import { DraftReview, PublishSettings } from "./PublishDialog";
import { GlobalSubtitleModal } from "./SubtitleStyleEditor";
import "./styles.css";
import "./training.css";

import "./recordings.css";

type Workspace = "library" | "cut" | "training";
function App() {
  const [selectedWorkspace, setWorkspace] = useState<Workspace | null>(null);
  const [publish, setPublish] = useState<Draft | "settings" | null>(null);
  const [settingsCharId, setSettingsCharId] = useState<string | undefined>();
  const [characterList, setCharacterList] = useState<CharacterProfile[]>([]);
  const [preparing, setPreparing] = useState(false);
  const [syncing, setSyncing] = useState(false);
  const [focusClip, setFocusClip] = useState<{ project: string; id: string }>();
  const recordings = useLibrary(
    !selectedWorkspace ||
      selectedWorkspace === "library" ||
      !!publish ||
      preparing,
  );
  const nas = recordings.catalog?.enabled;
  const workspace = selectedWorkspace ?? (nas ? "library" : "cut");
  const opening =
    !selectedWorkspace && !recordings.catalog && !recordings.error;
  const cutting = workspace === "cut" && !opening;
  const studio = useRecording(
    cutting,
    recordings.publishing?.items,
    recordings.refresh,
  );
  const { project, locked, busy, jobs, runningJob, capabilities } = studio;
  const [catalog, setCatalog] = useState<ModelCatalog | null>(null);
  const [catalogError, setCatalogError] = useState("");
  const [selected, setSelected] = useState("");
  const [dialog, setDialog] = useState<"export" | "jobs" | "subtitle" | null>(
    null,
  );
  const [globalSubtitle, setGlobalSubtitle] = useState<SubtitleDefaults>(
    DEFAULT_SUBTITLE_STYLE,
  );
  const [dragging, setDragging] = useState(false);
  const [dismissed, setDismissed] = useState("");
  const upload = useRef<HTMLInputElement>(null);
  const clip =
    project?.clips.find((c) => c.id === selected) ?? project?.clips[0];
  const job = runningJob || jobs[0];
  async function refreshCatalog() {
    try {
      const [modelsRes, charsRes] = await Promise.all([
        api.models(),
        api.characters().catch(() => ({ items: [] as CharacterProfile[] })),
      ]);
      setCatalog(modelsRes);
      if (charsRes.items.length) setCharacterList(charsRes.items);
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
  useEffect(() => {
    const ctrl = new AbortController();
    api
      .subtitleDefaults(ctrl.signal)
      .then((res) => {
        if (!ctrl.signal.aborted) setGlobalSubtitle(res);
      })
      .catch(() => {});
    return () => ctrl.abort();
  }, [publish]);
  useEffect(() => {
    if (recordings.publishing?.settings.subtitle_defaults) {
      setGlobalSubtitle(recordings.publishing.settings.subtitle_defaults);
    }
  }, [recordings.publishing?.settings.subtitle_defaults]);
  useEffect(() => {
    if (recordings.publishing?.characters?.length) {
      setCharacterList(recordings.publishing.characters);
    }
  }, [recordings.publishing?.characters]);
  const characters = recordings.publishing?.characters ?? characterList;
  const activeCharacter = project
    ? matchCharacterForSource(project.source_name, characters)
    : undefined;
  async function bindCharacterModel(
    charId: string,
    nextModelId: string | null,
    autoDetect: boolean,
  ) {
    try {
      const updated = await api.updateCharacter(charId, {
        detector_model_id: nextModelId,
        auto_detect: Boolean(nextModelId && autoDetect),
      });
      setCharacterList((prev) =>
        prev.map((c) => (c.id === charId ? { ...c, ...updated } : c)),
      );
      recordings.refresh();
    } catch (err) {
      studio.setError(errorText(err));
    }
  }
  const pendingSync = nas
    ? unsyncedClips(project, recordings.publishing?.items)
    : [];
  async function syncToLibrary(silentConflict = false) {
    if (!nas || syncing) return;
    setSyncing(true);
    studio.setError("");
    try {
      const current = await studio.saveCurrent();
      if (!current || !current.has_video) return;
      const synced = await api.syncProject(current);
      recordings.setPublishing(synced);
      recordings.refresh();
      if (synced.queued > 0) await studio.refreshJobs(current.id);
    } catch (err) {
      const isConflict =
        typeof err === "object" &&
        err !== null &&
        "status" in err &&
        (err as { status?: number }).status === 409;
      if (!(silentConflict && isConflict)) studio.setError(errorText(err));
    } finally {
      setSyncing(false);
    }
  }
  async function enterLibrary() {
    try {
      const current = await studio.saveCurrent();
      if (
        nas &&
        current &&
        unsyncedClips(current, recordings.publishing?.items).length > 0
      ) {
        await syncToLibrary(true);
      } else {
        recordings.refresh();
      }
      change("library");
    } catch (err) {
      studio.setError(errorText(err));
      change("cut");
    }
  }
  async function openRecording(id: string) {
    if (await studio.open(id, true)) {
      setFocusClip(undefined);
      setSelected("");
      change("cut");
    }
  }
  async function editDraft(draft: Draft) {
    const row = recordings.catalog?.items.find(
      (i) => i.project_id === draft.project_id,
    );
    const opened = await studio.open(row?.id ?? draft.project_id, !!row);
    if (opened) {
      setSelected(draft.clip_id);
      setFocusClip({ project: draft.project_id, id: draft.clip_id });
      change("cut");
    }
    return opened;
  }
  async function reviewClip() {
    if (!clip || preparing) return;
    document.querySelector<HTMLVideoElement>(".cut-stage video")?.pause();
    setPreparing(true);
    studio.setError("");
    try {
      const current = await studio.saveCurrent();
      if (!current) return;
      const data = await api.publishing();
      recordings.setPublishing(data);
      const draft = data.items.find(
        (d) => d.project_id === current.id && d.clip_id === clip.id,
      );
      setPublish(draft ?? (await api.prepareDraft(current, clip.id)));
      recordings.refresh();
    } catch (err) {
      studio.setError(errorText(err));
    } finally {
      setPreparing(false);
    }
  }
  function closePublish() {
    setPublish(null);
    recordings.refresh();
  }
  function change(next: Workspace) {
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
      character={activeCharacter}
      modelId={
        project
          ? project.detector_model_id
          : modelForUpload(studio.preferred, null, catalog)
      }
      device={project?.detector_device ?? studio.device}
      disabled={locked || studio.conflict || studio.invalidTime || !!runningJob}
      onModel={studio.chooseModel}
      onDevice={studio.chooseDevice}
      onTrain={() => change("training")}
      onImport={library}
      onDetect={project ? () => void studio.run("detect") : undefined}
      onBindCharacterModel={bindCharacterModel}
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
      <header className={nas ? "app-top is-nas" : "app-top"}>
        <div className="top-content">
          <div className="brand">
            <span>
              <AudioLines size={23} />
            </span>
            拾歌 <small>VTuber SongCut</small>
          </div>
          <nav aria-label="工作区">
            {nas && (
              <button
                aria-current={workspace === "library" ? "page" : undefined}
                onClick={() => void enterLibrary()}
              >
                <LibraryBig size={17} />
                录播库
              </button>
            )}
            <button
              aria-current={cutting ? "page" : undefined}
              onClick={() => change("cut")}
            >
              <Scissors size={17} />
              录播切歌
            </button>
            <button
              aria-current={workspace === "training" ? "page" : undefined}
              onClick={() => change("training")}
            >
              <MicVocal size={17} />
              模型训练
            </button>
          </nav>
          <div className="app-info">
            <button
              type="button"
              className="top-link-btn"
              onClick={() => setDialog("subtitle")}
            >
              <SlidersHorizontal size={15} />
              全局字幕样式
            </button>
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
        {opening && (
          <p role="status" className="hint">
            正在打开工作台…
          </p>
        )}
        {!recordings.catalog && recordings.error && (
          <div className="banner error" role="alert">
            {recordings.error}
            <button onClick={recordings.refresh}>重试连接录播库</button>
          </div>
        )}
        {catalogError && (
          <div className="banner error" role="alert">
            {catalogError}
            <button onClick={refreshCatalog}>重试</button>
          </div>
        )}
        {nas && (
          <div hidden={workspace !== "library"}>
            <RecordingLibrary
              library={recordings}
              blocked={!!busy || preparing}
              onOpen={openRecording}
              onReview={(d) => {
                setPublish(d);
                recordings.refresh();
              }}
              onSettings={(charId) => {
                setSettingsCharId(charId);
                setPublish("settings");
              }}
              openError={studio.error}
            />
          </div>
        )}
        {publish &&
          recordings.publishing &&
          (publish === "settings" ? (
            <PublishSettings
              data={recordings.publishing}
              initialCharacterId={settingsCharId}
              catalog={catalog}
              onClose={closePublish}
              refresh={recordings.refresh}
            />
          ) : (
            <DraftReview
              initial={publish}
              data={recordings.publishing}
              onEdit={editDraft}
              onClose={closePublish}
              refresh={recordings.refresh}
            />
          ))}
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
                  {activeCharacter && (
                    <span
                      className="char-badge"
                      data-char={activeCharacter.id}
                      title={`当前录播所属人物：${characterDisplayLabel(activeCharacter)}`}
                    >
                      {characterDisplayLabel(activeCharacter)}
                    </span>
                  )}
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
                {nas && pendingSync.length > 0 && (
                  <button
                    disabled={
                      studio.blocked ||
                      preparing ||
                      syncing ||
                      !capabilities?.ffmpeg
                    }
                    title="将调整了前后切点或新添加的片段重新切片并同步到录播库"
                    onClick={() => void syncToLibrary()}
                  >
                    <RefreshCw size={16} />
                    {syncing
                      ? "同步中…"
                      : `同步到录播库（${pendingSync.length}）`}
                  </button>
                )}
                {nas && (
                  <button
                    disabled={
                      !clip ||
                      studio.blocked ||
                      preparing ||
                      syncing ||
                      !capabilities?.ffmpeg
                    }
                    onClick={() => void reviewClip()}
                  >
                    <Send size={16} />
                    {preparing ? "准备中…" : "复核投稿"}
                  </button>
                )}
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
              {(cutting || selectedWorkspace !== null) && (
                <RecordingEditor
                  key={project.id}
                  active={cutting}
                  focusClip={focusClip}
                  project={project}
                  clip={clip}
                  picker={picker}
                  studio={studio}
                  defaultPerformer={activeCharacter?.performer}
                  globalSubtitle={globalSubtitle}
                  onOpenGlobalSubtitle={() => setDialog("subtitle")}
                  onSelect={setSelected}
                  onEdit={update}
                />
              )}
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
          active={workspace === "training"}
          catalog={catalog}
          characters={characters}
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
        {dialog === "subtitle" && (
          <GlobalSubtitleModal
            initial={globalSubtitle}
            onSaved={(saved) => {
              setGlobalSubtitle(saved);
              recordings.refresh();
            }}
            onClose={() => setDialog(null)}
          />
        )}
      </main>
    </>
  );
}
createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <App />
  </StrictMode>,
);
