// Chromium changes ASCII pipes to underscores. Match the download attribute
// and Content-Disposition without changing the NAS file or the posting title.
export function downloadLink(
  href: string,
  name?: string,
  agent = navigator.userAgent,
) {
  if (name?.includes("|") && /Chrome\/|Chromium\/|Windows NT/.test(agent)) {
    return {
      href: href + (href.includes("?") ? "&" : "?") + "portable=true",
      download: name.replaceAll("|", "｜"),
    };
  }
  return { href, download: name || true };
}

export interface Lyric {
  start_ms: number;
  end_ms: number;
  text: string;
  words: unknown[];
}
export type SubtitlePosition =
  | "bottom_center"
  | "bottom_left"
  | "bottom_right"
  | "top_center"
  | "top_left"
  | "top_right"
  | "middle_center";
export interface SubtitleDefaults {
  layout: "single" | "double" | "ktv";
  position: SubtitlePosition;
  font_size: number;
  margin_bottom: number;
  margin_x: number;
  color: string;
  highlight: string;
  outline_color: string;
  outline: number;
  shadow: number;
  bold: boolean;
}
export interface Subtitle extends Partial<SubtitleDefaults> {
  enabled: boolean;
  customized?: boolean;
  layout: "single" | "double" | "ktv";
  font_size: number;
  color: string;
  highlight: string;
  margin_bottom: number;
}
export interface ExportSettings {
  video_format: "mp4" | "mov" | "mkv";
  filename_template: string;
  video: boolean;
  audio: boolean;
  video_codec: "h264" | "hevc";
  resolution: "source" | "720p" | "1080p" | "2160p";
  fps: null | 24 | 25 | 30 | 50 | 60;
  rate_control: "quality" | "bitrate";
  crf: number;
  video_bitrate_kbps: number;
  audio_bitrate_kbps: 64 | 96 | 128 | 160 | 192 | 256 | 320;
}
export interface Clip {
  id: string;
  start_ms: number;
  end_ms: number;
  title: string;
  original_artist: string;
  performer: string;
  detection: "manual" | "autoslicer";
  candidates: unknown[];
  lyrics: Lyric[];
  subtitle: Subtitle;
  export_settings: ExportSettings;
}
export type DetectorDevice = "auto" | "cpu" | "mps" | "cuda";
export interface ModelInfo {
  id: string;
  name: string;
  filename: string;
  sha256: string;
  size_bytes: number;
  architecture: string;
  classes: number;
  origin: "preconfigured" | "imported" | "trained";
  available: boolean;
  unavailable_reason: string | null;
}
export interface ModelCatalog {
  models: ModelInfo[];
  default_model_id?: string | null;
  devices: { id: DetectorDevice; label: string; available: boolean }[];
  engine_ready: boolean;
  engine_error: string | null;
}
export interface TrainingRegion {
  start_ms: number;
  end_ms: number;
  label: "target" | "other" | "speech" | "background";
}
export interface TrainingSample {
  recording_id?: string;
  id: string;
  name: string;
  duration_ms: number;
  sha256: string;
  split: "train" | "validation";
  reviewed: boolean;
  regions: TrainingRegion[];
  preview_available?: boolean;
}
export interface TrainingDataset {
  character_id?: string | null;
  id: string;
  name: string;
  target_name: string;
  revision: number;
  samples: TrainingSample[];
}
export interface TrainingSettings {
  device: DetectorDevice;
  steps: number;
  batch_size: number;
  window_s: number;
  val_every: number;
  lr: number;
  seed: number;
  warmup: number;
}
export interface TrainingJob {
  mode?: "full" | "segments";
  id: string;
  dataset_id: string;
  dataset_revision: number;
  status:
    | "queued"
    | "running"
    | "succeeded"
    | "failed"
    | "cancelled"
    | "interrupted";
  stage: string;
  message: string;
  progress: number;
  step: number;
  total_steps: number;
  history: { step: number; [key: string]: unknown }[];
  log_tail: string;
  model: ModelInfo | null;
  error: string | null;
}
export interface Project {
  character_id?: string | null;
  id: string;
  revision: number;
  name: string;
  source_name: string;
  source_file: string;
  duration_ms: number;
  source_fps: number | null;
  has_video: boolean;
  preview_file: string | null;
  clips: Clip[];
  detector_model_id: string | null;
  detector_device: DetectorDevice;
}
export interface Job {
  id: string;
  project_id: string;
  kind: string;
  status: "queued" | "running" | "succeeded" | "failed" | "interrupted";
  message: string;
  progress?: number;
  artifacts: string[];
  model_name?: string;
  model_id?: string;
  device?: string;
}
export interface Capabilities {
  detector_ready: boolean;
  ffmpeg: boolean;
  ffprobe: boolean;
  subtitle_burn: boolean;
  recognition: boolean;
  alignment: boolean;
}
export interface Recording {
  reason_code?: string;
  duration_ms?: number;
  id: string;
  name: string;
  size_bytes: number;
  mtime: number;
  character_id?: string;
  character_name?: string;
  status:
    | "recording"
    | "ready"
    | "queued"
    | "detecting"
    | "exporting"
    | "review"
    | "empty"
    | "failed";
  message: string;
  project_id: string | null;
  clips: number;
}
export type CoverEngine = "codex" | "antigravity";
export type CoverProvider = "auto" | CoverEngine;

export interface Connections {
  codex: {
    installed: boolean;
    connected: boolean;
    pending: boolean;
    url: string;
    code: string;
    message: string;
  };
  antigravity?: {
    installed: boolean;
    connected: boolean;
    pending: boolean;
    url: string;
    message: string;
  };
  proxy?: string;
  biliup: {
    configured: boolean;
    connected: boolean;
    message: string;
    gateway_port?: number;
    manage_url?: string;
  };
}
export interface RecordingLibrary {
  error?: string;
  enabled: boolean;
  auto: boolean;
  items: Recording[];
}
export interface PublishFields {
  copyright: number;
  source: string;
  description: string;
  tags: string[];
  tid: number;
  account: string;
  cover_prompt: string;
}
export interface PublishDefaults extends PublishFields {
  title_template: string;
  cover_pre_prompt?: string;
  auto_cover: boolean;
  cover_provider?: CoverProvider;
  auto_identify?: boolean;
  include_lyrics?: boolean;
  subtitle_defaults?: SubtitleDefaults;
}
export interface SongEdits {
  title: string;
  artist: string;
  lyric: string;
}
export interface SongIdentification extends SongEdits {
  error_code?: string | null;
  status:
    | "pending"
    | "recognizing"
    | "matched"
    | "uncertain"
    | "unknown"
    | "error"
    | "manual";
  message: string;
  lyric_source: string;
  candidates: {
    title: string;
    artist: string;
    provider: string;
    evidence: string;
  }[];
}
export interface PublishEdits extends PublishFields {
  title: string;
  scheduled_at: number | null;
  revision: number;
}
export type Decision = "pending" | "approved" | "skipped" | "needs_trim";
export interface Assignment {
  project_id: string;
  character_id: string;
}
export interface Evidence {
  project_id: string;
  character_id: string | null;
  status: "matched" | "conflict" | "unknown";
  evidence: string[];
  unassigned_drafts: number;
  draft_ids: string[];
}
interface BatchResult {
  items: Draft[];
  errors: { draft_id: string; message: string }[];
}
export interface Draft extends PublishEdits {
  machine_busy?: boolean;
  review_decision?: Decision;
  needs_render?: boolean;
  render_reason?: string;
  lyrics?: Lyric[];
  subtitle?: Subtitle;
  id: string;
  song?: SongIdentification;
  filename?: string;
  project_id: string;
  clip_id: string;
  character_id?: string;
  character_name?: string;
  status:
    | "preparing"
    | "identifying"
    | "queued_upstream"
    | "review"
    | "covering"
    | "submitting"
    | "submitted"
    | "failed"
    | "uncertain";
  message: string;
  project_revision: number;
  has_cover: boolean;
  in_progress?: boolean;
  updated_at?: number;
  cover_review_required?: boolean;
  cover_feedback?: string;
  subtitle_enabled?: boolean;
  subtitle_lines?: number;
  subtitle_customized?: boolean;
  subtitle_stale?: boolean;
  has_video: boolean;
  source_name: string;
  clip_title: string;
  start_ms: number;
  end_ms: number;
}
export interface PresetImageItem {
  id: string;
  label: string;
  v: number;
}
export interface PresetImagesInfo {
  preset_images: PresetImageItem[];
  has_character_image: boolean;
  character_image_v: number;
}
export interface CharacterProfile {
  id: string;
  name: string;
  performer: string;
  prefix: string;
  room_url: string;
  biliup_streamer_id?: number | null;
  detector_model_id: string | null;
  auto_detect: boolean;
  use_scene_filter: boolean;
  auto_identify: boolean;
  include_lyrics: boolean;
  title_template: string;
  description: string;
  tags: string[];
  tid: number;
  account: string;
  copyright: number;
  source: string;
  cover_prompt: string;
  cover_pre_prompt: string;
  auto_cover: boolean;
  preset_images?: PresetImageItem[];
}
export interface Publishing {
  song_cooldown?: {
    active: boolean;
    remaining_s: number;
    retry_after: number | null;
  };
  ready: boolean;
  song_available?: boolean;
  message: string;
  accounts: { id: string; name: string }[];
  codex: boolean;
  antigravity?: boolean;
  preset_images?: PresetImageItem[];
  has_character_image?: boolean;
  character_image_v?: number;
  characters?: CharacterProfile[];
  settings: PublishDefaults;
  items: Draft[];
}
export interface Suggestions {
  items: { start_ms: number; end_ms: number; listen_ms: number }[];
  message: string;
}
export class ApiError extends Error {
  status: number;
  constructor(message: string, status: number) {
    super(message);
    this.status = status;
  }
}
let session: Promise<string> | undefined;
async function token() {
  session ??= fetch("/api/session")
    .then(async (r) => {
      if (!r.ok) throw new Error("无法连接本地服务");
      return (await r.json()).token as string;
    })
    .catch((e) => {
      session = undefined;
      throw e;
    });
  return session;
}
async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  const headers = new Headers(init.headers);
  if (init.method && init.method !== "GET")
    headers.set("X-Studio-Token", await token());
  const response = await fetch(`/api${path}`, { ...init, headers });
  if (!response.ok) {
    let message = `请求失败（${response.status}）`;
    try {
      const body = await response.json();
      message =
        typeof body.detail === "string"
          ? body.detail
          : typeof body.message === "string"
            ? body.message
            : message;
    } catch {
      /* retain status */
    }
    if (response.status === 401 || response.status === 403) {
      session = undefined;
      message += " · 请重新登录后重试，本页修改已保留。";
    }
    throw new ApiError(message, response.status);
  }
  return response.json() as Promise<T>;
}

export interface UploadProgress {
  phase: "uploading" | "processing";
  loaded: number;
  total: number | null;
}

// fetch does not expose upload byte progress. Keep the same session protection
// while distinguishing bytes sent from the server's import/probe response.
export async function uploadForm<T>(
  path: string,
  body: FormData,
  onProgress?: (progress: UploadProgress) => void,
): Promise<T> {
  const sessionToken = await token();
  return new Promise<T>((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    let transferred: UploadProgress = {
      phase: "uploading",
      loaded: 0,
      total: null,
    };
    xhr.open("POST", `/api${path}`);
    xhr.setRequestHeader("X-Studio-Token", sessionToken);
    xhr.upload.onprogress = (event) => {
      transferred = {
        phase: "uploading",
        loaded: event.loaded,
        total: event.lengthComputable ? event.total : null,
      };
      onProgress?.(transferred);
    };
    xhr.upload.onload = () =>
      onProgress?.({ ...transferred, phase: "processing" });
    xhr.onerror = () =>
      reject(new Error("上传连接中断，请检查网络或本地服务后重新选择文件。"));
    xhr.onabort = () => reject(new Error("上传已取消，请重新选择文件。"));
    xhr.ontimeout = () =>
      reject(new Error("上传超时，请检查连接后重新选择文件。"));
    xhr.onload = () => {
      let result: { detail?: unknown; message?: unknown };
      try {
        const parsed: unknown = JSON.parse(xhr.responseText);
        result =
          parsed !== null &&
          typeof parsed === "object" &&
          !Array.isArray(parsed)
            ? parsed
            : {};
      } catch {
        result = {};
      }
      if (xhr.status < 200 || xhr.status >= 300) {
        if (xhr.status === 401 || xhr.status === 403) session = undefined;
        const fallback =
          xhr.status === 413
            ? "文件超过服务器允许的上传大小，请调整服务器限制或选择较小的文件。"
            : `导入失败（${xhr.status}），请检查素材并重试。`;
        const message =
          typeof result.detail === "string"
            ? result.detail
            : typeof result.message === "string"
              ? result.message
              : fallback;
        reject(new ApiError(message, xhr.status));
      } else if (!xhr.responseText || !Object.keys(result).length) {
        reject(new Error("服务器响应异常，请重新载入项目确认素材是否已导入。"));
      } else {
        resolve(result as T);
      }
    };
    xhr.send(body);
  });
}
const post = <T>(path: string, body?: unknown) =>
  request<T>(path, {
    method: "POST",
    ...(body === undefined
      ? {}
      : {
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(body),
        }),
  });
const put = <T>(path: string, body: unknown) =>
  request<T>(path, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
export function projectEdits(project: Project) {
  return {
    clips: project.clips,
    detector_model_id: project.detector_model_id ?? null,
    detector_device: project.detector_device ?? "auto",
  };
}
export const api = {
  connections: (signal?: AbortSignal) =>
    request<Connections>("/connections", { signal }),
  codexLogin: (action: "start" | "cancel") =>
    post<Connections>(`/connections/codex/${action}`),
  antigravityLogin: (action: "start" | "cancel" | "logout") =>
    post<Connections>(`/connections/antigravity/${action}`),
  antigravitySubmit: (code: string) =>
    post<Connections>("/connections/antigravity/submit", { code }),
  saveAiProxy: (proxy: string) =>
    put<Connections>("/connections/proxy", { proxy }),
  biliupLogin: (username: string, password: string) =>
    put<Connections>("/connections/biliup", { username, password }),
  characters: (signal?: AbortSignal) =>
    request<{ items: CharacterProfile[] }>("/characters", { signal }),
  createCharacter: (
    body: Partial<CharacterProfile> & { name: string; prefix: string },
  ) => post<CharacterProfile>("/characters", body),
  updateCharacter: (id: string, body: Partial<CharacterProfile>) =>
    put<CharacterProfile>(`/characters/${encodeURIComponent(id)}`, body),
  deleteCharacter: (id: string) =>
    request<{ deleted: string; items: CharacterProfile[] }>(
      `/characters/${encodeURIComponent(id)}`,
      { method: "DELETE" },
    ),
  recordings: (signal?: AbortSignal) =>
    request<RecordingLibrary>("/recordings", { signal }),
  openRecording: (id: string) =>
    post<Project>(`/recordings/${encodeURIComponent(id)}/open`),
  processRecording: (id: string) =>
    post<unknown>(`/recordings/${encodeURIComponent(id)}/process`),
  publishing: (signal?: AbortSignal) =>
    request<Publishing>("/publishing", { signal }),
  savePublishDefaults: (defaults: PublishDefaults, characterId = "") =>
    put<PublishDefaults>(
      `/publishing/settings${characterId ? `?character_id=${encodeURIComponent(characterId)}` : ""}`,
      defaults,
    ),
  saveCoverPreset: (cover_pre_prompt: string, characterId = "") =>
    put<{ cover_pre_prompt: string; character_id?: string }>(
      `/publishing/cover-preset${characterId ? `?character_id=${encodeURIComponent(characterId)}` : ""}`,
      {
        cover_pre_prompt,
      },
    ),
  uploadPresetImage: (file: File, label = "", characterId = "") => {
    const body = new FormData();
    body.append("file", file);
    if (label.trim()) body.append("label", label.trim());
    return request<PresetImagesInfo>(
      `/publishing/preset-images${characterId ? `?character_id=${encodeURIComponent(characterId)}` : ""}`,
      {
        method: "POST",
        body,
      },
    );
  },
  updatePresetImageLabel: (id: string, label: string, characterId = "") =>
    put<PresetImagesInfo>(
      `/publishing/preset-images/${encodeURIComponent(id)}${characterId ? `?character_id=${encodeURIComponent(characterId)}` : ""}`,
      { label },
    ),
  deletePresetImage: (id: string, characterId = "") =>
    request<PresetImagesInfo>(
      `/publishing/preset-images/${encodeURIComponent(id)}${characterId ? `?character_id=${encodeURIComponent(characterId)}` : ""}`,
      { method: "DELETE" },
    ),
  presetImage: (id: string, v = 0, characterId = "") =>
    `/api/publishing/preset-images/${encodeURIComponent(id)}?v=${v}${characterId ? `&character_id=${encodeURIComponent(characterId)}` : ""}`,
  uploadCharacterImage: (file: File) => {
    const body = new FormData();
    body.append("file", file);
    return request<PresetImagesInfo>("/publishing/character-image", {
      method: "POST",
      body,
    });
  },
  deleteCharacterImage: () =>
    request<PresetImagesInfo>("/publishing/character-image", {
      method: "DELETE",
    }),
  characterImage: (v = 0) => `/api/publishing/character-image?v=${v}`,
  prepareDraft: (project: Project, clip: string) =>
    post<Draft>(
      `/projects/${encodeURIComponent(project.id)}/clips/${encodeURIComponent(clip)}/prepare`,
      { revision: project.revision },
    ),
  syncProject: (project: Project) =>
    post<Publishing & { queued: number }>(
      `/projects/${encodeURIComponent(project.id)}/sync`,
      { revision: project.revision },
    ),
  saveDraft: (id: string, edits: PublishEdits) =>
    put<Draft>(`/publishing/${encodeURIComponent(id)}`, edits),
  identifySong: (draft: Draft) =>
    post<Draft>(`/publishing/${encodeURIComponent(draft.id)}/identify`, {
      revision: draft.revision,
    }),
  archiveRecording: (id: string, archived = true) =>
    post<{ archived: boolean }>(
      `/recordings/${encodeURIComponent(id)}/archive`,
      { archived },
    ),
  sessionDetails: (id: string, signal?: AbortSignal) =>
    request<{
      clips: (Clip & { needs_render: boolean; render_reason: string })[];
      drafts: Draft[];
    }>(`/publishing/sessions/${encodeURIComponent(id)}`, { signal }),
  previewAssignments: () =>
    post<{ items: Evidence[] }>("/characters/backfill-preview"),
  applyAssignments: (assignments: Assignment[]) =>
    post<{ projects: number; drafts: number }>("/characters/backfill-apply", {
      assignments,
    }),
  decide: (draft: Draft, decision: Decision) =>
    request<Draft>(
      `/publishing/drafts/${encodeURIComponent(draft.id)}/decision`,
      {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ revision: draft.revision, decision }),
      },
    ),
  batchDecide: (draft_ids: string[], decision: Decision) =>
    post<BatchResult>("/publishing/drafts/batch-decision", {
      draft_ids,
      decision,
    }),
  batchFrames: (draft_ids: string[]) =>
    post<BatchResult>("/publishing/drafts/batch-use-frame-cover", {
      draft_ids,
    }),
  resolveSubmission: (
    draft: Draft,
    action: "confirm_submitted" | "reopen_review",
  ) =>
    post<Draft>(
      `/publishing/drafts/${encodeURIComponent(draft.id)}/resolve-uncertain`,
      { revision: draft.revision, action },
    ),
  retrySongs: (scope: string[] | "__unassigned__") =>
    post<Publishing & { queued: number }>(
      "/publishing/retry-songs",
      Array.isArray(scope) ? { draft_ids: scope } : { character_id: scope },
    ),
  retryFailedSongs: (characterId = "") =>
    post<Publishing & { queued: number }>(
      `/publishing/identify-retry${characterId ? `?character_id=${encodeURIComponent(characterId)}` : ""}`,
    ),
  saveSong: (draft: Draft, song: SongEdits) =>
    put<Draft>(`/publishing/${encodeURIComponent(draft.id)}/song`, {
      revision: draft.revision,
      title: song.title.trim(),
      artist: song.artist.trim(),
      lyric: song.lyric.trim(),
    }),
  generateCover: (
    draft: Draft,
    action: "frame" | "cover",
    provider?: CoverEngine,
    feedback?: string,
  ) =>
    post<Draft>(`/publishing/${encodeURIComponent(draft.id)}/${action}`, {
      revision: draft.revision,
      ...(action === "cover" && provider ? { provider } : {}),
      ...(action === "cover" && feedback?.trim()
        ? { feedback: feedback.trim() }
        : {}),
    }),
  approveCover: (draft: Draft) =>
    post<Draft>(`/publishing/${encodeURIComponent(draft.id)}/cover-approve`, {
      revision: draft.revision,
    }),
  deferDraft: (draft: Draft) =>
    post<Draft>(`/publishing/${encodeURIComponent(draft.id)}/defer`, {
      revision: draft.revision,
    }),
  subtitleDefaults: (signal?: AbortSignal) =>
    request<SubtitleDefaults>("/subtitle-defaults", { signal }),
  saveSubtitleDefaults: (defaults: SubtitleDefaults) =>
    put<SubtitleDefaults>("/subtitle-defaults", defaults),
  clipLrc: (projectId: string, clipId: string, signal?: AbortSignal) =>
    request<{
      lrc: string;
      lines: number;
      subtitle: Subtitle;
      global_subtitle?: SubtitleDefaults;
    }>(
      `/projects/${encodeURIComponent(projectId)}/clips/${encodeURIComponent(clipId)}/lyrics/lrc`,
      { signal },
    ),
  fetchClipLrc: (projectId: string, clipId: string, title = "", artist = "") =>
    post<{ lrc: string; source: string }>(
      `/projects/${encodeURIComponent(projectId)}/clips/${encodeURIComponent(clipId)}/lyrics/fetch`,
      { title, artist },
    ),
  saveClipSubtitles: (
    project: Project,
    clipId: string,
    payload: {
      lrc: string;
      offset_ms: number;
      enabled: boolean;
      customized?: boolean;
      layout: Subtitle["layout"];
      position?: SubtitlePosition;
      font_size: number;
      margin_bottom: number;
      margin_x?: number;
      color: string;
      highlight: string;
      outline_color?: string;
      outline?: number;
      shadow?: number;
      bold?: boolean;
    },
  ) =>
    put<Project>(
      `/projects/${encodeURIComponent(project.id)}/clips/${encodeURIComponent(clipId)}/subtitles`,
      { revision: project.revision, ...payload },
    ),
  submitDraft: (draft: Draft) =>
    post<Draft>(`/publishing/${encodeURIComponent(draft.id)}/submit`, {
      revision: draft.revision,
      confirmed: true,
    }),
  draftAsset: (draft: Draft, asset: "cover" | "video") =>
    `/api/publishing/${encodeURIComponent(draft.id)}/${asset}?v=${draft.revision}`,
  trainingDatasets: () => request<TrainingDataset[]>("/training/datasets"),
  trainingDataset: (id: string) =>
    request<TrainingDataset>(`/training/datasets/${id}`),
  createTrainingDataset: (
    name: string,
    target_name: string,
    character_id?: string,
  ) =>
    post<TrainingDataset>("/training/datasets", {
      name,
      target_name,
      character_id,
    }),
  referenceRecording: (
    dataset: TrainingDataset,
    recording_id: string,
    import_project_clips: boolean,
    split: TrainingSample["split"] = "train",
  ) =>
    post<TrainingDataset>(
      `/training/datasets/${encodeURIComponent(dataset.id)}/samples/from-recording`,
      { recording_id, revision: dataset.revision, split, import_project_clips },
    ),
  uploadTrainingSample: (
    dataset: TrainingDataset,
    file: File,
    onProgress?: (progress: UploadProgress) => void,
  ) => {
    const body = new FormData();
    body.append("file", file);
    body.append("revision", String(dataset.revision));
    return uploadForm<TrainingDataset>(
      `/training/datasets/${dataset.id}/samples`,
      body,
      onProgress,
    );
  },
  saveTrainingSample: (dataset: TrainingDataset, sample: TrainingSample) =>
    request<TrainingDataset>(
      `/training/datasets/${dataset.id}/samples/${sample.id}`,
      {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          revision: dataset.revision,
          split: sample.split,
          reviewed: sample.reviewed,
          regions: sample.regions,
        }),
      },
    ),
  deleteTrainingSample: (dataset: TrainingDataset, sample: TrainingSample) =>
    request<TrainingDataset>(
      `/training/datasets/${dataset.id}/samples/${sample.id}`,
      {
        method: "DELETE",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ revision: dataset.revision }),
      },
    ),
  trainingMedia: (dataset: string, sample: string) =>
    `/api/training/datasets/${dataset}/samples/${sample}/media`,
  trainingWaveform: (dataset: string, sample: string) =>
    `/api/training/datasets/${dataset}/samples/${sample}/waveform`,
  waveform: (id: string) => `/api/projects/${id}/waveform`,
  trainingPreview: (dataset: string, sample: string) =>
    post<Job>(`/training/datasets/${dataset}/samples/${sample}/preview`),
  startTraining: (
    dataset: TrainingDataset,
    settings: TrainingSettings,
    mode: "full" | "segments" = "full",
  ) =>
    post<TrainingJob>(`/training/datasets/${dataset.id}/train`, {
      revision: dataset.revision,
      mode,
      settings,
    }),
  trainingJobs: (signal?: AbortSignal) =>
    request<TrainingJob[]>("/training/jobs", { signal }),
  cancelTraining: (id: string) =>
    post<TrainingJob>(`/training/jobs/${id}/cancel`),
  models: () => request<ModelCatalog>("/models"),
  uploadModel: (file: File, name?: string) => {
    const body = new FormData();
    body.append("file", file);
    if (name?.trim()) body.append("name", name.trim());
    return request<ModelInfo>("/models/upload", { method: "POST", body });
  },
  projects: () => request<Project[]>("/projects"),
  project: (id: string, signal?: AbortSignal) =>
    request<Project>(`/projects/${id}`, { signal }),
  capabilities: () => request<Capabilities>("/capabilities"),
  jobs: (projectId?: string, signal?: AbortSignal) =>
    request<Job[]>(
      `/jobs${projectId ? `?project_id=${encodeURIComponent(projectId)}` : ""}`,
      { signal },
    ),
  upload: (file: File, onProgress?: (progress: UploadProgress) => void) => {
    const body = new FormData();
    body.append("file", file);
    return uploadForm<Project>("/projects/upload", body, onProgress);
  },
  save: (project: Project) =>
    request<Project>(`/projects/${project.id}`, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        revision: project.revision,
        ...projectEdits(project),
      }),
    }),
  detect: (id: string) => post<Job>(`/projects/${id}/detect`),
  suggestions: (id: string, signal?: AbortSignal) =>
    request<Suggestions>(`/projects/${encodeURIComponent(id)}/suggestions`, {
      method: "POST",
      signal,
    }),
  preview: (id: string, force = false) =>
    post<Job>(`/projects/${id}/preview${force ? "?force=true" : ""}`),
  exportSelection: (
    project: Project,
    clips: Clip[],
    mode: "separate" | "merge",
    settings: ExportSettings,
  ) =>
    post<Job>(`/projects/${project.id}/export`, {
      revision: project.revision,
      clip_ids: clips.map((c) => c.id),
      mode,
      settings,
    }),
  export: (id: string, clip: string) =>
    post<Job>(`/projects/${id}/clips/${clip}/export`),
  lyrics: (id: string, clip: string, text: string, offset_ms: number) =>
    post<Project>(`/projects/${id}/clips/${clip}/lyrics`, { text, offset_ms }),
  media: (project: Project) =>
    `/api/projects/${project.id}/media?v=${encodeURIComponent(project.preview_file || "source")}`,
  artifact: (job: Job, name: string) =>
    `/api/artifacts/${job.id}/${encodeURIComponent(name)}`,
};
