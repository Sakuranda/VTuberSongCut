import { useEffect, useRef, useState } from "react";
import type { ReactNode } from "react";
import {
  ArrowRight,
  Check,
  CircleHelp,
  CloudUpload,
  FileVideo,
  FolderOpen,
  Library,
  MicVocal,
  Plus,
  Save,
  Trash2,
  Upload,
  X,
} from "lucide-react";
import { api } from "./api";
import { RecordingPicker } from "./RecordingPicker";
import type { Recording, Project } from "./api";
import type {
  CharacterProfile,
  ModelCatalog,
  ModelInfo,
  TrainingDataset,
  TrainingJob,
  TrainingSample,
  TrainingSettings,
} from "./api";
import { characterDisplayLabel } from "./recordings";
import { TrainingAnnotation } from "./TrainingAnnotation";
import { TrainingRun, TrainingProgress } from "./TrainingRun";
import { usePolling } from "./usePolling";
import { UploadFeedback } from "./UploadFeedback";
import type { FileUploadState } from "./UploadFeedback";
import { durationText } from "./training";
import type { TrainingMode } from "./training";

const messageOf = (error: unknown) =>
  error instanceof Error ? error.message : "操作未完成，请重试";
const modeKey = (id: string) => `songcut.training.mode.${id}`;
function preferredMode(dataset: TrainingDataset): TrainingMode {
  try {
    const mode = localStorage.getItem(modeKey(dataset.id));
    if (mode === "full" || mode === "segments") return mode;
  } catch {
    /* Browser storage is optional. */
  }
  return dataset.samples.some(
    (item) => item.reviewed || item.split === "validation",
  )
    ? "full"
    : "segments";
}

export function TrainingWorkspace({
  character,
  recordings,
  projects,
  onTrial,
  onBound,
  active,
  catalog,
  characters = [],
  modelManager,
  onUseModel,
  onModelsChanged,
}: {
  active: boolean;
  character: string;
  recordings?: Recording[];
  projects: Project[];
  onTrial: (id: string, model: string) => Promise<void>;
  onBound: () => void;
  catalog: ModelCatalog | null;
  characters?: CharacterProfile[];
  modelManager: ReactNode;
  onUseModel: (model: ModelInfo) => void;
  onModelsChanged: () => void;
}) {
  const [datasets, setDatasets] = useState<TrainingDataset[]>([]);
  const [dataset, setDataset] = useState<TrainingDataset | null>(null);
  const [sample, setSample] = useState<TrainingSample | null>(null);
  const [mode, setMode] = useState<TrainingMode>("segments");
  const [jobs, setJobs] = useState<TrainingJob[]>([]);
  const [name, setName] = useState("");
  const [target, setTarget] = useState("");
  const [owner, setOwner] = useState("");
  const [picker, setPicker] = useState<"reference" | ModelInfo | null>(null);
  const [bound, setBound] = useState("");
  const context = useRef<string | undefined>(undefined);
  const [creating, setCreating] = useState(false);
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);
  const [pollError, setPollError] = useState("");
  const [pending, setPending] = useState(false);
  const [editorVersion, setEditorVersion] = useState(0);
  const [dragging, setDragging] = useState(false);
  const [uploadState, setUploadState] = useState<FileUploadState | null>(null);
  const upload = useRef<HTMLInputElement>(null);
  const loaded = useRef(false);
  const working = useRef(false);
  const progress = useRef<HTMLElement>(null);
  const knownModels = useRef(new Set<string>());
  const dirty =
    !!sample &&
    JSON.stringify(sample) !==
      JSON.stringify(dataset?.samples.find((item) => item.id === sample.id));
  // Readiness must include the current sample, even during the autosave delay.
  const draft =
    dataset && sample && dirty
      ? {
          ...dataset,
          samples: dataset.samples.map((item) =>
            item.id === sample.id ? sample : item,
          ),
        }
      : dataset;
  const currentJobs = jobs.filter((job) => job.dataset_id === dataset?.id);
  const trained = currentJobs.find(
    (job) => job.status === "succeeded" && job.model?.available,
  )?.model;
  const profile = characters.find((item) => item.id === dataset?.character_id);
  const matches = (item: TrainingDataset) =>
    !character || (item.character_id || "__unassigned__") === character;
  useEffect(() => {
    if (
      !active ||
      loading ||
      busy ||
      dirty ||
      pending ||
      context.current === character
    )
      return;
    const selected = characters.find((item) => item.id === character);
    if (character && character !== "__unassigned__" && !selected) return;
    context.current = character;
    setOwner(selected?.id ?? "");
    setTarget(selected?.performer || selected?.name || "");
    setName("");
    setPicker(null);
    const found = datasets.find(matches);
    if (found && found.id !== dataset?.id) accept(found);
    setCreating(!found);
  }, [active, loading, busy, dirty, pending, character, characters, datasets]);
  const running = jobs.some((job) =>
    ["queued", "running"].includes(job.status),
  );

  function accept(
    next: TrainingDataset,
    selectedId = sample?.id,
    submitted?: TrainingSample,
  ) {
    if (dataset?.id !== next.id) {
      setUploadState(null);
      setMode(preferredMode(next));
    }
    setDataset(next);
    setDatasets((items) => [
      next,
      ...items.filter((item) => item.id !== next.id),
    ]);
    const nextSample =
      next.samples.find((item) => item.id === selectedId) ||
      next.samples[0] ||
      null;
    if (sample?.id !== nextSample?.id) setPending(false);
    // The editor stays interactive during autosave. An edit made while the
    // request was in flight belongs to the next revision, not this response.
    setSample((current) =>
      submitted && current !== submitted ? current : nextSample,
    );
  }
  useEffect(() => {
    if (!active || loaded.current) return;
    loaded.current = true;
    setLoading(true);
    let stopped = false;
    let settled = false;
    api
      .trainingDatasets()
      .then((items) => {
        if (stopped) return;
        setDatasets(items);
        const initial = items.find(matches);
        if (initial) accept(initial);
      })
      .catch((err) => {
        if (!stopped) {
          setError(messageOf(err));
          loaded.current = false;
        }
      })
      .finally(() => {
        settled = true;
        if (!stopped) setLoading(false);
      });
    return () => {
      stopped = true;
      if (!settled) loaded.current = false;
    };
  }, [active]);
  usePolling(
    async (signal) => {
      try {
        const items = await api.trainingJobs(signal);
        if (!signal.aborted) {
          setJobs(items);
          setPollError("");
        }
      } catch {
        if (!signal.aborted) setPollError("无法更新训练进度，正在重试。");
      }
    },
    active,
    running ? 2500 : 10000,
  );
  useEffect(() => {
    let changed = false;
    for (const job of jobs) {
      if (
        job.status === "succeeded" &&
        job.model &&
        !knownModels.current.has(job.model.id)
      ) {
        knownModels.current.add(job.model.id);
        changed = true;
      }
    }
    if (changed) onModelsChanged();
  }, [jobs]);
  useEffect(() => {
    if (!dirty && !pending && busy !== "导入录播") return;
    const warn = (event: BeforeUnloadEvent) => event.preventDefault();
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [dirty, pending, busy]);

  async function operation(label: string, action: () => Promise<void>) {
    if (working.current) return;
    working.current = true;
    setBusy(label);
    setError("");
    try {
      await action();
    } catch (err) {
      setError(messageOf(err));
    } finally {
      setBusy("");
      working.current = false;
    }
  }

  async function saveChanges(current: TrainingDataset) {
    if (!sample || !dirty) return current;
    const saved = await api.saveTrainingSample(current, sample);
    accept(saved, sample.id, sample);
    return saved;
  }
  function save() {
    if (dataset && dirty)
      void operation("保存标注", async () => {
        await saveChanges(dataset);
      });
  }
  useEffect(() => {
    if (!dirty || busy || error) return;
    const timer = window.setTimeout(save, 800);
    return () => window.clearTimeout(timer);
  }, [dataset, sample, dirty, busy, error]);

  function canSwitch() {
    return (
      !pending ||
      window.confirm("当前选区尚未添加或更新。放弃这个选区并切换吗？")
    );
  }
  function create() {
    if (!target.trim()) return;
    void operation("创建训练项目", async () => {
      const next = await api.createTrainingDataset(
        name.trim() || target.trim(),
        target.trim(),
        owner || undefined,
      );
      accept(next);
      setName("");
      setTarget("");
      setCreating(false);
    });
  }
  function switchDataset(id: string) {
    if (!dataset || !canSwitch()) return;
    void operation("打开训练项目", async () => {
      await saveChanges(dataset);
      accept(await api.trainingDataset(id));
    });
  }
  function switchSample(id: string) {
    if (!dataset || id === sample?.id || !canSwitch()) return;
    void operation("切换录播", async () => {
      accept(await saveChanges(dataset), id);
      setUploadState(null);
    });
  }
  function importFiles(files: FileList | null) {
    if (!files?.length || !dataset || busy || !canSwitch()) return;
    const queue = Array.from(files);
    void operation("导入录播", async () => {
      let current = await saveChanges(dataset);
      for (const file of queue) {
        setUploadState({
          phase: "uploading",
          filename: file.name,
          loaded: 0,
          total: file.size,
        });
        try {
          current = await api.uploadTrainingSample(current, file, (progress) =>
            setUploadState({ ...progress, filename: file.name }),
          );
          accept(current, current.samples.at(-1)?.id);
          setUploadState({
            phase: "succeeded",
            filename: file.name,
            loaded: file.size,
            total: file.size,
          });
        } catch (err) {
          setUploadState(
            (state) =>
              state && { ...state, phase: "failed", error: messageOf(err) },
          );
          break;
        }
      }
    });
  }
  function train(settings: TrainingSettings) {
    if (!dataset || pending) return;
    void operation("开始训练", async () => {
      const saved = await saveChanges(dataset);
      const job = await api.startTraining(saved, settings, mode);
      setJobs((list) => [job, ...list.filter((item) => item.id !== job.id)]);
      requestAnimationFrame(() =>
        progress.current?.scrollIntoView({ block: "nearest" }),
      );
    });
  }
  function cancel(id: string) {
    void operation("取消训练", async () => {
      const updated = await api.cancelTraining(id);
      setJobs((list) => list.map((job) => (job.id === id ? updated : job)));
    });
  }
  function reload() {
    if (
      (dirty || pending) &&
      !window.confirm("重新载入会放弃这份录播尚未保存的修改，确定继续吗？")
    )
      return;
    void operation("重新载入训练项目", async () => {
      if (dataset) accept(await api.trainingDataset(dataset.id));
      else {
        const items = await api.trainingDatasets();
        setDatasets(items);
        if (items.length) accept(items[0]);
        loaded.current = true;
      }
      setEditorVersion((n) => n + 1);
      setPending(false);
    });
  }
  const newProject = !loading && (!draft || creating);
  return (
    <section
      className="training-workspace"
      hidden={!active}
      aria-label="模型训练工作区"
    >
      {error && (
        <div className="train-alert" role="alert">
          <span>{error}</span>
          <button disabled={!!busy} onClick={reload}>
            重新载入
          </button>
          <button
            className="train-quiet"
            onClick={() => setError("")}
            aria-label="关闭错误"
          >
            <X size={16} />
          </button>
        </div>
      )}
      {loading && <p className="train-muted">正在读取训练项目…</p>}
      {newProject && (
        <div className="panel train-create">
          <div className="train-intro">
            <span>
              <MicVocal size={26} />
            </span>
            <h2>训练自己的主播模型</h2>
            <p>
              从一场录播开始，标出主播唱歌和其他声音。训练完成后，就能用这个模型从新录播里找歌。
            </p>
            <div className="train-links">
              <button className="train-quiet" onClick={openLibrary}>
                <Library size={16} /> 导入已有模型
              </button>
              <a href="/help/faq#training" target="_blank" rel="noreferrer">
                <CircleHelp size={15} /> 训练帮助
              </a>
            </div>
          </div>
          <form
            onSubmit={(event) => {
              event.preventDefault();
              create();
            }}
          >
            <label>
              主播名称
              <input
                required
                maxLength={200}
                value={target}
                placeholder="输入要识别的主播名"
                disabled={!!busy}
                onChange={(event) => setTarget(event.target.value)}
              />
            </label>
            {characters.length > 0 && (
              <div className="character-pills" style={{ marginBottom: 8 }}>
                <small>训练项目归属：</small>
                <button
                  type="button"
                  aria-pressed={!owner}
                  disabled={!!busy}
                  onClick={() => setOwner("")}
                >
                  未归类
                </button>
                {characters.map((c) => (
                  <button
                    key={c.id}
                    type="button"
                    className="character-pill"
                    aria-pressed={owner === c.id}
                    disabled={!!busy}
                    onClick={() => {
                      setOwner(c.id);
                      setTarget(c.performer || c.name);
                    }}
                  >
                    {characterDisplayLabel(c)}
                  </button>
                ))}
              </div>
            )}
            <label>
              项目名称（选填）
              <input
                maxLength={200}
                value={name}
                placeholder="默认与主播名称相同"
                disabled={!!busy}
                onChange={(event) => setName(event.target.value)}
              />
            </label>
            <div className="train-row">
              {creating && draft && matches(draft) && (
                <button
                  type="button"
                  className="secondary"
                  disabled={!!busy}
                  onClick={() => setCreating(false)}
                >
                  取消
                </button>
              )}
              <button className="primary" disabled={!!busy || !target.trim()}>
                创建训练项目 <ArrowRight size={16} />
              </button>
            </div>
          </form>
        </div>
      )}
      {draft && !creating && (
        <div className="train-grid">
          <aside className="train-sidebar">
            <section
              className="panel train-library"
              aria-label="训练项目与录播素材"
            >
              <div className="train-row">
                <h3>
                  <FolderOpen size={17} />
                  训练项目
                </h3>
                <button
                  className="train-quiet"
                  disabled={!!busy}
                  onClick={() => {
                    if (!canSwitch()) return;
                    void operation("新建项目", async () => {
                      if (dataset) await saveChanges(dataset);
                      setPending(false);
                      const selected = characters.find(
                        (item) => item.id === character,
                      );
                      setOwner(selected?.id ?? "");
                      setTarget(selected?.performer || selected?.name || "");
                      setCreating(true);
                    });
                  }}
                >
                  <Plus size={15} />
                  新建
                </button>
              </div>
              <select
                aria-label="训练项目"
                disabled={!!busy}
                value={draft.id}
                onChange={(event) => switchDataset(event.target.value)}
              >
                {datasets
                  .filter((item) => matches(item) || item.id === draft.id)
                  .map((item) => (
                    <option key={item.id} value={item.id}>
                      {item.name}
                    </option>
                  ))}
              </select>
              <div className="train-row">
                <strong className="train-target" title={draft.target_name}>
                  <MicVocal size={14} /> {draft.target_name}
                </strong>
                <span className="train-muted">
                  {draft.samples.length} 份录播
                </span>
              </div>
              {recordings && (
                <>
                  <button
                    className="primary"
                    disabled={!!busy}
                    onClick={() => {
                      if (canSwitch()) setPicker("reference");
                    }}
                  >
                    从录播库选择已有录播
                  </button>
                  {picker && dataset && (
                    <RecordingPicker
                      items={recordings}
                      dataset={dataset}
                      projects={projects}
                      trial={picker !== "reference"}
                      busy={!!busy}
                      error={error}
                      onClose={() => setPicker(null)}
                      onPick={(id, clips) =>
                        void operation("选择录播", async () => {
                          const saved = await saveChanges(dataset);
                          if (picker !== "reference") {
                            await onTrial(id, picker.id);
                          } else {
                            const next = await api.referenceRecording(
                              saved,
                              id,
                              clips,
                            );
                            accept(next, next.samples.at(-1)?.id);
                          }
                          setPicker(null);
                        })
                      }
                    />
                  )}
                </>
              )}
              {trained && profile && (
                <button
                  disabled={!!busy || profile.detector_model_id === trained.id}
                  onClick={() =>
                    void operation("设置默认模型", async () => {
                      await api.updateCharacter(profile.id, {
                        detector_model_id: trained.id,
                      });
                      setBound(`${profile.id}:${trained.id}`);
                      onBound();
                      onModelsChanged();
                    })
                  }
                >
                  {bound === `${profile.id}:${trained.id}` ||
                  profile.detector_model_id === trained.id
                    ? `已设为 ${profile.name} 默认模型`
                    : `设为 ${profile.name} 默认模型`}
                </button>
              )}
              <input
                hidden
                type="file"
                multiple
                ref={upload}
                aria-label="选择训练素材"
                accept=".mp4,.flv,.mkv,.mov,.webm,.avi,.ts,.m4v,.mp3,.wav,.m4a,.flac,.aac,.ogg,.opus,video/*,audio/*"
                onChange={(event) => {
                  importFiles(event.target.files);
                  event.target.value = "";
                }}
              />
              {!!draft.samples.length && (
                <>
                  <div className="train-files">
                    {draft.samples.map((item) => (
                      <button
                        key={item.id}
                        disabled={!!busy}
                        title={item.name}
                        aria-pressed={sample?.id === item.id}
                        onClick={() => switchSample(item.id)}
                      >
                        <FileVideo size={17} />
                        <span>
                          <strong>{item.name}</strong>
                          <small>
                            {durationText(item.duration_ms)} ·{" "}
                            {item.regions.length} 段标注
                            {mode === "full" &&
                              ` · ${item.split === "train" ? "训练" : "验证"}${item.reviewed ? "已复核" : "待复核"}`}
                          </small>
                        </span>
                      </button>
                    ))}
                  </div>
                  <button
                    disabled={!!busy}
                    className="secondary"
                    onClick={() => upload.current?.click()}
                  >
                    <Upload size={15} />
                    上传本地文件
                  </button>
                </>
              )}
              <UploadFeedback
                state={uploadState}
                onRetry={() => upload.current?.click()}
                disabled={!!busy}
              />
              <div className="train-links">
                <button className="train-quiet" onClick={openLibrary}>
                  <Library size={15} /> 模型库
                </button>
                <a href="/help/faq#training" target="_blank" rel="noreferrer">
                  <CircleHelp size={15} /> 训练帮助
                </a>
              </div>
            </section>
            {pollError && (
              <p className="training-inline-error" role="status">
                {pollError}
              </p>
            )}
            {currentJobs.length > 0 && (
              <section className="panel train-jobs" ref={progress}>
                <TrainingProgress
                  job={currentJobs[0]}
                  disabled={!!busy}
                  onCancel={cancel}
                  trial={!!recordings}
                  onUseModel={recordings ? setPicker : onUseModel}
                />
                {currentJobs.length > 1 && (
                  <details>
                    <summary>历史训练 · {currentJobs.length - 1} 次</summary>
                    {currentJobs.slice(1).map((job) => (
                      <TrainingProgress
                        key={job.id}
                        job={job}
                        disabled={!!busy}
                        onCancel={cancel}
                        trial={!!recordings}
                        onUseModel={recordings ? setPicker : onUseModel}
                      />
                    ))}
                  </details>
                )}
              </section>
            )}
            {sample && (
              <TrainingRun
                dataset={draft}
                mode={mode}
                onMode={(next) => {
                  setMode(next);
                  try {
                    localStorage.setItem(modeKey(draft.id), next);
                  } catch {
                    /* Browser storage is optional. */
                  }
                }}
                disabled={!!busy}
                pending={pending}
                running={running}
                catalog={catalog}
                onStart={train}
              />
            )}
          </aside>
          <section className="panel train-annotation" aria-label="预览与标注">
            {sample && dataset ? (
              <>
                <div className="train-toolbar">
                  <h3 title={sample.name}>{sample.name}</h3>
                  {mode === "full" && (
                    <select
                      aria-label="录播用途"
                      disabled={!!busy}
                      value={sample.split}
                      onChange={(event) =>
                        setSample({
                          ...sample,
                          split: event.target.value as TrainingSample["split"],
                        })
                      }
                    >
                      <option value="train">训练集</option>
                      <option value="validation">验证集</option>
                    </select>
                  )}
                  {dirty ? (
                    <button
                      disabled={!!busy}
                      className="train-quiet"
                      onClick={save}
                    >
                      <Save size={15} />
                      {busy === "保存标注" ? "保存中…" : "保存标注"}
                    </button>
                  ) : (
                    <span className="train-ready">
                      <Check size={15} />
                      已保存
                    </span>
                  )}
                  <button
                    disabled={!!busy}
                    className="train-quiet train-remove"
                    title="从训练集移除样本与标注，不改动 NAS 原片"
                    aria-label="移除训练样本和标注"
                    onClick={() => {
                      if (
                        window.confirm(
                          `从训练集移除「${sample.name}」的样本与标注？不改动 NAS 原片。`,
                        )
                      )
                        void operation("移除训练样本", async () => {
                          accept(
                            await api.deleteTrainingSample(dataset, sample),
                          );
                          setUploadState(null);
                        });
                    }}
                  >
                    <Trash2 size={16} />
                  </button>
                </div>
                <TrainingAnnotation
                  active={active}
                  key={`${sample.id}-${editorVersion}`}
                  dataset={draft}
                  sample={sample}
                  mode={mode}
                  disabled={!!busy && busy !== "保存标注"}
                  onChange={setSample}
                  onPending={setPending}
                />
                {mode === "full" && (
                  <label className="train-confirm">
                    <input
                      type="checkbox"
                      checked={sample.reviewed}
                      disabled={!!busy || pending}
                      onChange={(event) =>
                        setSample({ ...sample, reviewed: event.target.checked })
                      }
                    />
                    已完整复核这份录播，确认没有漏标主播演唱。空白处将作为其他声音。
                  </label>
                )}
              </>
            ) : (
              <button
                className={dragging ? "train-upload dragging" : "train-upload"}
                disabled={!!busy}
                onClick={() => upload.current?.click()}
                onDragOver={(event) => {
                  event.preventDefault();
                  setDragging(true);
                }}
                onDragLeave={() => setDragging(false)}
                onDrop={(event) => {
                  event.preventDefault();
                  setDragging(false);
                  importFiles(event.dataTransfer.files);
                }}
              >
                <CloudUpload size={38} />
                <strong>
                  {busy === "导入录播"
                    ? "正在导入录播…"
                    : "本地素材 · 拖放或点击上传"}
                </strong>
                <span>一份录播即可开始，也可以一次选择多份视频或音频。</span>
                <span>MP4、FLV、MKV、MOV、WebM、MP3、WAV 等</span>
                <b>
                  导入训练录播 <ArrowRight size={15} />
                </b>
              </button>
            )}
          </section>
        </div>
      )}
      {modelManager}
    </section>
  );
}

function openLibrary() {
  const library = document.getElementById("model-library");
  library?.focus();
  library?.scrollIntoView({ block: "start" });
}
