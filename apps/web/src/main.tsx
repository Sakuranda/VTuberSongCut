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
import { scopedModel } from "./editing";
import { RecordingLibrary, useLibrary, errorText } from "./RecordingLibrary";
import {
  characterDisplayLabel,
  matchCharacterForSource,
  matchesCharacterFilter,
  unsyncedClips,
  DEFAULT_SUBTITLE_STYLE,
} from "./recordings";
import { ReviewWorkspace } from "./ReviewWorkspace";
import { ConnectionPanel } from "./ConnectionPanel";
import { inQueue } from "./review";
import { PublishSettings } from "./PublishDialog";
import { GlobalSubtitleModal } from "./SubtitleStyleEditor";
import "./styles.css";
import "./training.css";

import "./recordings.css";

import "./workspace.css";
const views = ["library", "review", "cut", "training", "settings"] as const;
type Workspace = (typeof views)[number];
const params = new URLSearchParams(location.search);
const initialView = views.find((view) => view === params.get("view")) ?? null;
function App() {
  const [selectedWorkspace, setWorkspace] = useState<Workspace | null>(
    initialView,
  );
  const [character, setCharacter] = useState(params.get("character") ?? "");
  const [session, setSession] = useState(params.get("session") ?? "");
  const [draftId, setDraftId] = useState(params.get("draft") ?? "");
  const guard = useRef(() => true);
  const [publish, setPublish] = useState(false);
  const [characterList, setCharacterList] = useState<CharacterProfile[]>([]);
  const [preparing, setPreparing] = useState(false);
  const [syncing, setSyncing] = useState(false);
  const [focusClip, setFocusClip] = useState<
    { project: string; id: string } | undefined
  >(() =>
    params.get("clip")
      ? { project: params.get("project") ?? "", id: params.get("clip")! }
      : undefined,
  );
  const recordings = useLibrary(
    !selectedWorkspace ||
      selectedWorkspace === "review" ||
      selectedWorkspace === "library" ||
      selectedWorkspace === "settings" ||
      preparing,
  );
  const characters = recordings.publishing?.characters ?? characterList;
  const nas = recordings.catalog?.enabled;
  const workspace = selectedWorkspace ?? (nas ? "library" : "cut");
  const opening =
    !selectedWorkspace && !recordings.catalog && !recordings.error;
  const cutting = workspace === "cut" && !opening;
  const [visitedCut, setVisitedCut] = useState(false);
  useEffect(() => {
    if (cutting) setVisitedCut(true);
  }, [cutting]);
  const studio = useRecording(
    cutting,
    recordings.publishing?.items,
    recordings.refresh,
    characters,
    params.get("project") ?? undefined,
    character,
  );
  const { project, locked, busy, jobs, runningJob, capabilities } = studio;
  const [catalog, setCatalog] = useState<ModelCatalog | null>(null);
  const [catalogError, setCatalogError] = useState("");
  const [selected, setSelected] = useState(params.get("clip") ?? "");
  useEffect(() => {
    if (opening) return;
    const url = new URL(location.href);
    for (const [key, value] of Object.entries({
      view: workspace,
      character,
      project: project?.id ?? params.get("project"),
      clip: selected,
      draft: draftId,
      session,
    })) {
      if (value) url.searchParams.set(key, value);
      else url.searchParams.delete(key);
    }
    history.replaceState(null, "", url);
  }, [workspace, opening, character, project?.id, selected, draftId, session]);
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
      void api
        .characters()
        .then((result) => setCharacterList(result.items))
        .catch(() => {});
      const modelsRes = await api.models();
      setCatalog(modelsRes);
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
  const activeCharacter = project?.character_id
    ? characters.find((item) => item.id === project.character_id)
    : project
      ? matchCharacterForSource(project.source_name, characters)
      : characters.find((item) => item.id === character);
  const pendingCount =
    recordings.publishing?.items.filter(
      (item) =>
        inQueue(item, "pending") &&
        matchesCharacterFilter(
          item.character_id,
          item.source_name,
          character,
          characters,
        ),
    ).length ?? 0;
  async function bindCharacterModel(
    charId: string,
    patch: Partial<CharacterProfile>,
  ) {
    try {
      const updated = await api.updateCharacter(charId, patch);
      setCharacterList((prev) =>
        prev.map((c) => (c.id === charId ? { ...c, ...updated } : c)),
      );
      recordings.refresh();
    } catch (err) {
      studio.setError(errorText(err));
    }
  }
  const pendingSync =
    nas && recordings.publishing
      ? unsyncedClips(project, recordings.publishing?.items)
      : [];
  async function syncToLibrary() {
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
      studio.setError(errorText(err));
    } finally {
      setSyncing(false);
    }
  }
  async function enterLibrary() {
    if (cutting) {
      try {
        await studio.saveCurrent();
      } catch (err) {
        studio.setError(errorText(err));
        return;
      }
    }
    change("library");
    recordings.refresh();
  }
  async function openRecording(id: string, clipId = "", model?: string) {
    if (await studio.open(id, true, model)) {
      setSelected(clipId);
      setFocusClip(clipId ? { project: id, id: clipId } : undefined);
      change("cut");
    } else if (model) throw new Error("未能打开试切录播，请检查剪辑台提示。");
  }
  function review(sessionId: string, id = "") {
    setSession(sessionId);
    setDraftId(id);
    change("review");
  }
  function train(id: string) {
    setCharacter(id || "__unassigned__");
    setSession("");
    setDraftId("");
    change("training");
  }
  async function editDraft(draft: Draft) {
    const row = recordings.catalog?.items.find(
      (i) => i.project_id === draft.project_id,
    );
    const opened = await studio.open(row?.id ?? draft.project_id, !!row);
    if (opened) {
      setSelected(draft.clip_id);
      setFocusClip({ project: draft.project_id, id: draft.clip_id });
      setWorkspace("cut");
      window.scrollTo({ top: 0 });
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
      const target = draft ?? (await api.prepareDraft(current, clip.id));
      if (!draft)
        recordings.setPublishing({ ...data, items: [target, ...data.items] });
      if (
        !matchesCharacterFilter(
          target.character_id,
          target.source_name,
          character,
          characters,
        )
      )
        setCharacter("");
      review(current.id, target.id);
      recordings.refresh();
    } catch (err) {
      studio.setError(errorText(err));
    } finally {
      setPreparing(false);
    }
  }
  function closePublish() {
    setPublish(false);
    recordings.refresh();
  }
  function change(next: Workspace) {
    if (workspace === "review" && next !== workspace && !guard.current())
      return;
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
    if (
      project &&
      !window.confirm(
        `将「${model.name}」用于当前剪辑工程「${project.source_name}」？不会更改人物默认模型。`,
      )
    )
      return;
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
          : scopedModel(
              studio.preferred,
              character,
              activeCharacter?.detector_model_id,
              catalog,
            )
      }
      device={project?.detector_device ?? studio.device}
      disabled={locked || studio.conflict || studio.invalidTime || !!runningJob}
      onModel={studio.chooseModel}
      onDevice={studio.chooseDevice}
      onTrain={() => train(activeCharacter?.id ?? character)}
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
          <select
            className="global-character"
            aria-label="全局人物"
            value={character}
            onChange={(event) => {
              if (!guard.current()) return;
              setCharacter(event.target.value);
              setSession("");
              setDraftId("");
            }}
          >
            <option value="">全部人物</option>
            {characters.map((item) => (
              <option value={item.id} key={item.id}>
                {characterDisplayLabel(item)}
              </option>
            ))}
            <option value="__unassigned__">未归类</option>
          </select>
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
            {nas && (
              <button
                aria-current={workspace === "review" ? "page" : undefined}
                onClick={() => change("review")}
              >
                复核工作站 <b>{pendingCount}</b>
              </button>
            )}
            <button
              aria-current={cutting ? "page" : undefined}
              onClick={() => change("cut")}
            >
              <Scissors size={17} />
              剪辑台
            </button>
            <button
              aria-current={workspace === "training" ? "page" : undefined}
              onClick={() => change("training")}
            >
              <MicVocal size={17} />
              模型训练
            </button>
            <button
              aria-current={workspace === "settings" ? "page" : undefined}
              onClick={() => change("settings")}
            >
              账号与设置
            </button>
          </nav>
          <div className="app-info">
            {(recordings.error ||
              (!busy && !capabilities) ||
              recordings.publishing?.ready === false) && (
              <button
                className="health-alert"
                onClick={() => change("settings")}
              >
                连接异常
              </button>
            )}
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
        {(!recordings.catalog || workspace !== "library") &&
          recordings.error && (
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
            {pendingSync.length > 0 && (
              <p className="banner">
                {project?.source_name} · 有 {pendingSync.length}{" "}
                首片段需要重新生成成片{" "}
                <button
                  disabled={syncing || studio.blocked}
                  onClick={() => syncToLibrary()}
                >
                  重新生成成片
                </button>
              </p>
            )}
            <RecordingLibrary
              library={recordings}
              blocked={!!busy || preparing}
              onOpen={openRecording}
              onReview={review}
              onTrain={train}
              characters={characters}
              filter={character}
              projects={studio.projects}
              models={catalog}
              openError={studio.error}
            />
          </div>
        )}
        {workspace === "review" &&
          (recordings.publishing ? (
            <ReviewWorkspace
              key={character}
              guard={guard}
              data={recordings.publishing}
              character={character}
              session={session}
              initialId={draftId}
              onSession={setSession}
              onSelect={setDraftId}
              onEdit={editDraft}
              refresh={recordings.refresh}
            />
          ) : (
            <p>{recordings.error || "正在加载复核队列…"}</p>
          ))}
        {workspace === "settings" && (
          <section className="nas-workspace">
            <h1>账号与设置</h1>
            <div className="nas-actions">
              <button onClick={() => setDialog("subtitle")}>
                <SlidersHorizontal size={15} />
                全局字幕样式
              </button>
              {nas && (
                <button
                  disabled={!recordings.publishing}
                  onClick={() => setPublish(true)}
                >
                  人物、投稿模板与封面预设
                </button>
              )}
            </div>
            {nas && <ConnectionPanel onChange={recordings.refresh} />}
          </section>
        )}
        {publish && recordings.publishing && (
          <PublishSettings
            data={recordings.publishing}
            initialCharacterId={character}
            catalog={catalog}
            onClose={closePublish}
            refresh={recordings.refresh}
          />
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
                <button
                  onClick={() => {
                    recordings.refresh();
                    void studio.reconnect();
                  }}
                >
                  重新连接
                </button>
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
              {studio.keepSongEdits ? (
                <>
                  歌曲信息已更新，本窗口也有手动修改。可以保留手填的歌曲信息和切点，合并其余更新。
                  <button onClick={studio.keepSongEdits}>
                    保留手填歌曲并合并
                  </button>
                </>
              ) : (
                "其他窗口更新了工程，本窗口的修改尚未写入。"
              )}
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
                      : `有 ${pendingSync.length} 首片段需要重新生成成片 · 立即生成`}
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
              {(cutting || visitedCut) && (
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
          character={character}
          recordings={recordings.catalog?.items}
          projects={studio.projects}
          onTrial={(id, model) => openRecording(id, "", model)}
          onBound={recordings.refresh}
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
