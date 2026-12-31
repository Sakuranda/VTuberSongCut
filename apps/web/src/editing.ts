import type { Clip, ExportSettings, Job, ModelCatalog, Project } from "./api";

// Preview and export read the source without replacing the user's clip list.
export const locksEditor = (runningJob?: Job) =>
  !!runningJob && !["preview", "export"].includes(runningJob.kind);

/** Rebase a local trim only over preview or song updates. Two changes to the
 * same song require an explicit user choice before keeping local metadata. */
export function mergeBackgroundChanges(
  base: Project,
  local: Project,
  fresh: Project,
  overlap: "reject" | "keep-local-song" = "reject",
): Project | null {
  const same = (a: unknown, b: unknown) =>
    JSON.stringify(a) === JSON.stringify(b);
  const { revision, preview_file, clips } = fresh;
  if (
    local.id !== base.id ||
    local.revision !== base.revision ||
    revision <= base.revision ||
    clips.length !== base.clips.length ||
    !same(
      { ...base, revision, preview_file, clips: [] },
      { ...fresh, clips: [] },
    )
  )
    return null;
  const splitSong = ({
    title,
    original_artist,
    performer,
    candidates,
    ...media
  }: Clip) => ({
    song: { title, original_artist, performer, candidates },
    media,
  });
  const edits = new Map(local.clips.map((clip) => [clip.id, clip]));
  if (edits.size !== local.clips.length) return null;
  for (const [index, clip] of clips.entries()) {
    const old = splitSong(base.clips[index]);
    const next = splitSong(clip);
    if (!same(old.media, next.media)) return null;
    if (same(old.song, next.song)) continue;
    const edit = edits.get(clip.id);
    if (!edit) return null;
    if (!same(old.song, splitSong(edit).song)) {
      if (overlap === "reject") return null;
      continue;
    }
    edits.set(clip.id, { ...edit, ...next.song });
  }
  return { ...local, revision, preview_file, clips: Array.from(edits.values()) };
}

// randomUUID is unavailable over a LAN HTTP connection. getRandomValues also
// works on a self-hosted workbench without HTTPS.
export function newClipId() {
  return Array.from(crypto.getRandomValues(new Uint8Array(16)), (byte) =>
    byte.toString(16).padStart(2, "0"),
  ).join("");
}

export function trimShortcut(
  key: string,
  shift: boolean,
  clip: Pick<Clip, "start_ms" | "end_ms">,
  duration: number,
) {
  if (!["a", "s", "d", "f"].includes(key)) return null;
  const edge = key === "a" || key === "s" ? "start_ms" : "end_ms";
  const delta = (key === "a" || key === "d" ? -1 : 1) * (shift ? 5000 : 1000);
  const min = edge === "start_ms" ? 0 : clip.start_ms + 1;
  const max = edge === "start_ms" ? clip.end_ms - 1 : duration;
  return {
    edge,
    at: Math.max(min, Math.min(max, clip[edge] + delta)),
  } as const;
}

export const modelKey = (characterId?: string | null) =>
  `songcut-model:${characterId || "__unassigned__"}`;
export function scopedModel(
  preferred: string | null,
  characterId: string,
  defaultId: string | null | undefined,
  catalog: ModelCatalog | null,
) {
  return modelForUpload(
    preferred ?? (characterId ? (defaultId ?? "") : null),
    null,
    catalog,
  );
}
export function modelForUpload(
  preferred: string | null,
  previous: Project | null,
  catalog: ModelCatalog | null,
): string | null {
  // An explicit selection or opt-out takes priority over the deployment default.
  const configured = catalog?.models.find(
    (model) => model.id === catalog.default_model_id && model.available,
  );
  const id = preferred ?? configured?.id ?? previous?.detector_model_id;
  return id &&
    catalog?.models.some((model) => model.id === id && model.available)
    ? id
    : null;
}

export const DEFAULT_EXPORT_SETTINGS: ExportSettings = {
  video: true,
  video_format: "mp4",
  filename_template: "{index} - {title}",
  audio: true,
  video_codec: "h264",
  resolution: "source",
  fps: null,
  rate_control: "quality",
  crf: 20,
  video_bitrate_kbps: 8000,
  audio_bitrate_kbps: 192,
};
export function normalizeProject(project: Project): Project {
  return {
    ...project,
    source_fps: project.source_fps ?? null,
    detector_model_id: project.detector_model_id ?? null,
    detector_device: project.detector_device ?? "auto",
    clips: project.clips.map((clip) => ({
      ...clip,
      export_settings: { ...DEFAULT_EXPORT_SETTINGS, ...clip.export_settings },
    })),
  };
}
export function formatTimecode(ms: number) {
  const n = Math.max(0, Math.round(ms));
  return `${String(Math.floor(n / 3600000)).padStart(2, "0")}:${String(Math.floor(n / 60000) % 60).padStart(2, "0")}:${String(Math.floor(n / 1000) % 60).padStart(2, "0")}.${String(n % 1000).padStart(3, "0")}`;
}
export function parseTimecode(text: string): number | null {
  const match = /^(\d{2,}):([0-5]\d):([0-5]\d)(?:\.(\d{1,3}))?$/.exec(
    text.trim(),
  );
  if (!match) return null;
  const ms =
    Number(match[1]) * 3600000 +
    Number(match[2]) * 60000 +
    Number(match[3]) * 1000 +
    Number((match[4] || "").padEnd(3, "0"));
  return Number.isSafeInteger(ms) ? ms : null;
}
export const editingFps = (fps: number | null | undefined) =>
  Number.isFinite(fps) && fps! > 0 ? fps! : 25;
// Use source frame indices so repeated steps at 29.97/59.94 fps do not accumulate rounding drift.
export const snapToFrame = (ms: number, fps: number) =>
  Math.round((Math.round((ms * fps) / 1000) * 1000) / fps);
export const stepFrames = (
  ms: number,
  direction: number,
  count: number,
  fps: number,
) =>
  Math.round(
    ((Math.round((ms * fps) / 1000) + direction * count) * 1000) / fps,
  );
export function validateProject(project: Project): string | null {
  for (const [index, clip] of project.clips.entries()) {
    const label = `第 ${index + 1} 个片段`;
    if (
      ![clip.start_ms, clip.end_ms].every(Number.isSafeInteger) ||
      clip.start_ms < 0 ||
      clip.end_ms > project.duration_ms ||
      clip.start_ms >= clip.end_ms
    )
      return `${label}的入点、出点无效，请确保片段在素材范围内且出点晚于入点。`;
    if (
      !Number.isInteger(clip.subtitle.font_size) ||
      clip.subtitle.font_size < 16 ||
      clip.subtitle.font_size > 120 ||
      !Number.isInteger(clip.subtitle.margin_bottom) ||
      clip.subtitle.margin_bottom < 0 ||
      clip.subtitle.margin_bottom > 500
    )
      return `${label}的字幕字号须为 16–120，底部边距须为 0–500 的整数。`;
    const settings = clip.export_settings;
    if (
      !settings ||
      typeof settings.video !== "boolean" ||
      typeof settings.audio !== "boolean" ||
      (!settings.video && !settings.audio)
    )
      return `${label}请至少选择视频或 MP3 音频中的一种。`;
    if (
      !["mp4", "mov", "mkv"].includes(settings.video_format) ||
      !["h264", "hevc"].includes(settings.video_codec) ||
      !["source", "720p", "1080p", "2160p"].includes(settings.resolution) ||
      ![null, 24, 25, 30, 50, 60].includes(settings.fps) ||
      !["quality", "bitrate"].includes(settings.rate_control)
    )
      return `${label}的导出规格无效，请重新选择编码、分辨率与帧率。`;
    if (
      !Number.isInteger(settings.crf) ||
      settings.crf < 0 ||
      settings.crf > 40
    )
      return `${label}的画质值须为 0–40 的整数，数值越小画质越高。`;
    if (
      !Number.isInteger(settings.video_bitrate_kbps) ||
      settings.video_bitrate_kbps < 250 ||
      settings.video_bitrate_kbps > 100000
    )
      return `${label}的视频码率须为 250–100000 kbps 的整数。`;
    if (
      ![64, 96, 128, 160, 192, 256, 320].includes(settings.audio_bitrate_kbps)
    )
      return `${label}的音频码率无效，请重新选择。`;
  }
  return null;
}

// Mirror export_stem in adapters/media.py, including Unicode byte truncation.
export function outputNames(source: string, clips: Clip[], template: string) {
  const used = new Set<string>();
  return clips.map((clip, i) => {
    const values: Record<string, string> = {
      title: clip.title.trim() || "未命名歌曲",
      performer: clip.performer.trim() || "未填写主播",
      artist: clip.original_artist.trim() || "未填写原唱",
      source: source.replace(/\.[^.]+$/, "").trim() || "录播",
      index: String(i + 1).padStart(2, "0"),
      start: formatTimecode(clip.start_ms).slice(0, -4).replaceAll(":", "-"),
    };
    const raw = template
      .trim()
      .replace(
        /\{(title|performer|artist|source|index|start)\}/g,
        (_, key) => values[key],
      )
      .replace(/[<>:"/\\?*\x00-\x1f]+/g, "_")
      .normalize("NFC");
    let stem =
      new TextDecoder()
        .decode(new TextEncoder().encode(raw).slice(0, 200), { stream: true })
        .replace(/^[ .]+|[ .]+$/g, "") || "clip";
    if (/^(con|prn|aux|nul|com[1-9]|lpt[1-9])(\.|$)/i.test(stem))
      stem = "_" + stem;
    let name = stem;
    for (let n = 2; used.has(name.toLowerCase()); n++)
      name = stem + " (" + n + ")";
    used.add(name.toLowerCase());
    return name;
  });
}
