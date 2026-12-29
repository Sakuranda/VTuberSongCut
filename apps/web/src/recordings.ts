import type {
  CharacterProfile,
  Draft,
  Recording,
  Publishing,
  Project,
  SongIdentification,
  Subtitle,
  SubtitleDefaults,
  SubtitlePosition,
} from "./api";

export function characterDisplayLabel(
  char: Pick<CharacterProfile, "name" | "prefix">,
): string {
  const n = char.name.trim();
  const p = char.prefix.trim();
  if (!p || n.toLocaleLowerCase() === p.toLocaleLowerCase()) return n || p;
  return `${n} · ${p}`;
}

export function matchCharacterForSource(
  sourceName: string,
  characters: CharacterProfile[] = [],
): CharacterProfile | undefined {
  if (!sourceName || !characters.length) return undefined;
  const base = sourceName.split(/[\\/]/).pop() ?? sourceName;
  const lower = base.toLocaleLowerCase();
  const sorted = [...characters].sort(
    (a, b) => b.prefix.length - a.prefix.length,
  );
  for (const profile of sorted) {
    const pref = profile.prefix.trim().toLocaleLowerCase();
    if (!pref || !lower.startsWith(pref)) continue;
    const rest = base.slice(pref.length);
    if (!rest || /^[\d_\-. Tt]/.test(rest)) return profile;
  }
  return undefined;
}

export function resolveItemCharacterId(
  explicitId: string | undefined,
  sourceName: string,
  characters: CharacterProfile[] = [],
): string {
  if (explicitId?.trim()) return explicitId.trim().toLocaleLowerCase();
  return matchCharacterForSource(sourceName, characters)?.id ?? "";
}

export function matchesCharacterFilter(
  explicitId: string | undefined,
  sourceName: string,
  characterFilter: string,
  characters: CharacterProfile[] = [],
): boolean {
  if (!characterFilter) return true;
  const resolved = resolveItemCharacterId(explicitId, sourceName, characters);
  if (characterFilter === "__unassigned__") return !resolved;
  return resolved === characterFilter.toLocaleLowerCase();
}

export const DEFAULT_SUBTITLE_STYLE: SubtitleDefaults = {
  layout: "single",
  position: "bottom_center",
  font_size: 52,
  margin_bottom: 64,
  margin_x: 120,
  color: "#FFFFFF",
  highlight: "#FFE066",
  outline_color: "#181B29",
  outline: 2,
  shadow: 1,
  bold: false,
};

export const SUBTITLE_LAYOUT_LABELS: Record<
  SubtitleDefaults["layout"],
  string
> = {
  single: "单行字幕",
  double: "双行预告",
  ktv: "左右双行（KTV）",
};

export const SUBTITLE_POSITION_LABELS: Record<SubtitlePosition, string> = {
  bottom_center: "底部居中",
  bottom_left: "左下角",
  bottom_right: "右下角",
  top_center: "顶部居中",
  top_left: "左上角",
  top_right: "右上角",
  middle_center: "画面正中",
};

export function resolveSubtitleStyle(
  subtitle?: Subtitle | null,
  globalDefaults?: SubtitleDefaults | null,
): SubtitleDefaults {
  const base = { ...DEFAULT_SUBTITLE_STYLE, ...(globalDefaults ?? {}) };
  if (!subtitle || !subtitle.customized) return base;
  return {
    layout: subtitle.layout ?? base.layout,
    position: subtitle.position ?? base.position,
    font_size: subtitle.font_size ?? base.font_size,
    margin_bottom: subtitle.margin_bottom ?? base.margin_bottom,
    margin_x: subtitle.margin_x ?? base.margin_x,
    color: subtitle.color ?? base.color,
    highlight: subtitle.highlight ?? base.highlight,
    outline_color: subtitle.outline_color ?? base.outline_color,
    outline: subtitle.outline ?? base.outline,
    shadow: subtitle.shadow ?? base.shadow,
    bold: subtitle.bold ?? base.bold,
  };
}

export function subtitleStyleSummary(style: SubtitleDefaults): string {
  const pos =
    style.layout === "ktv"
      ? style.position.startsWith("top_")
        ? "顶部左右交替"
        : style.position === "middle_center"
          ? "中部左右交替"
          : "底部左右交替"
      : SUBTITLE_POSITION_LABELS[style.position];
  return `${SUBTITLE_LAYOUT_LABELS[style.layout]} · ${pos} · 字号 ${style.font_size} · 上下边距 ${style.margin_bottom}${style.bold ? " · 粗体" : ""}`;
}

export const songTemplate = "【{performer}】{title}{lyric}（{short_date}）";
export const songStatus: Record<SongIdentification["status"], string> = {
  pending: "尚未识别",
  recognizing: "识曲中",
  uncertain: "待选歌名",
  unknown: "未匹配",
  error: "识曲失败",
  matched: "已匹配",
  manual: "人工确认",
};
export const songState = (d: Draft) => d.song?.status ?? "pending";

const permanentSongErrors = [
  "片段过短",
  "未安装识曲组件",
  "未配置可用的识曲服务",
  "无法提取音频",
  "片段有新的修改",
  "找不到原录播项目",
];
const transientSongMarkers = [
  "限流",
  "连接识曲服务失败",
  "暂不可用",
  "请求失败",
  "返回异常",
  "仍在忙",
  "服务已重启",
  "正在关闭",
];
export function retryableSong(d: Draft) {
  if (d.status !== "review" || !d.has_video) return false;
  const s = d.song;
  if (!s) return false;
  const msg = s.message ?? "";
  if (permanentSongErrors.some((m) => msg.includes(m))) return false;
  if (s.status === "error") return true;
  if (s.status === "uncertain" && !s.title?.trim()) {
    return transientSongMarkers.some((m) => msg.includes(m));
  }
  return false;
}

export function matchesDraft(draft: Draft, query: string, status = "") {
  if (status && songState(draft) !== status) return false;
  if (!query) return true;
  const song = draft.song;
  return [
    draft.source_name,
    draft.character_name,
    draft.clip_title,
    draft.title,
    song?.title,
    song?.artist,
    song?.lyric,
    ...(song?.candidates ?? []).flatMap((c) => [c.title, c.artist]),
  ].some((s) => s?.toLocaleLowerCase().includes(query));
}

export const rowStatus: Record<Recording["status"], string> = {
  recording: "录制中",
  ready: "可剪辑",
  queued: "排队中",
  detecting: "检测演唱",
  exporting: "导出 MP4",
  review: "已切片",
  empty: "未检出",
  failed: "处理失败",
};
export const draftStatus: Record<Draft["status"], string> = {
  identifying: "识曲中",
  queued_upstream: "已提交",
  preparing: "准备成片",
  covering: "生成封面",
  review: "待复核",
  submitting: "投稿中",
  submitted: "已提交",
  failed: "处理失败",
  uncertain: "需核对投稿结果",
};
export const activeRecording = (item: Recording) =>
  ["recording", "queued", "detecting", "exporting"].includes(item.status);
export const activeDraft = (d: Draft) =>
  d.machine_busy ??
  ["preparing", "identifying", "covering", "submitting"].includes(d.status);
export const finalDraft = (d: Draft) =>
  ["submitting", "submitted", "queued_upstream", "uncertain"].includes(
    d.status,
  );
export const inProgressDraft = (d: Draft) =>
  !["submitted", "queued_upstream"].includes(d.status) &&
  (d.machine_busy ??
    (activeDraft(d) ||
      songState(d) === "recognizing" ||
      Boolean(d.in_progress)));

export function draftBadge(d: Draft): { state: string; label: string } {
  if (d.status === "review" && d.cover_review_required) {
    return { state: "pending-confirm", label: "封面待确认" };
  }
  if (d.status === "review" && d.in_progress) {
    return { state: "review", label: "待确认投稿" };
  }
  return { state: d.status, label: draftStatus[d.status] };
}

export function unsyncedClips(project: Project | null, drafts: Draft[] = []) {
  if (!project || !project.has_video) return [];
  const byClip = new Map(
    drafts
      .filter((d) => d.project_id === project.id)
      .map((d) => [d.clip_id, d]),
  );
  return project.clips.filter((clip) => {
    const d = byClip.get(clip.id);
    if (!d) return true;
    if (activeDraft(d) || finalDraft(d) || songState(d) === "recognizing")
      return false;
    if (d.needs_render !== undefined) return d.needs_render;
    if (d.render_reason !== undefined) return !!d.render_reason;
    return (
      !d.has_video ||
      d.subtitle_stale ||
      d.start_ms !== clip.start_ms ||
      d.end_ms !== clip.end_ms ||
      (d.lyrics !== undefined &&
        JSON.stringify(d.lyrics) !== JSON.stringify(clip.lyrics)) ||
      (d.subtitle !== undefined &&
        JSON.stringify(d.subtitle) !== JSON.stringify(clip.subtitle))
    );
  });
}

export function splitTags(tags: string) {
  return [
    ...new Set(
      tags
        .split(/[，,、\n]/)
        .map((t) => t.trim())
        .filter(Boolean),
    ),
  ];
}
export function localSchedule(seconds: number | null) {
  if (seconds === null) return "";
  const d = new Date(seconds * 1000);
  return new Date(d.getTime() - d.getTimezoneOffset() * 60000)
    .toISOString()
    .slice(0, 16);
}
export function reviewIssue(
  d: Draft,
  data: Publishing,
  project: Project | null,
) {
  if (finalDraft(d) || activeDraft(d)) return draftStatus[d.status];
  if (songState(d) === "recognizing") return "正在识别歌曲，完成后会自动刷新。";
  if (!project || project.id !== d.project_id) return "正在核对原始片段";
  const clip = project.clips.find((c) => c.id === d.clip_id);
  if (!clip) return "原片段已移除，请返回剪辑台检查。";
  if (
    (d.needs_render ?? d.project_revision !== project.revision) ||
    clip.start_ms !== d.start_ms ||
    clip.end_ms !== d.end_ms
  )
    return "剪辑工程已更新，请重新准备成片。";
  if (!d.has_video) return "请先准备成片。";
  if (d.subtitle_stale)
    return "全局字幕样式已更新，请先在下方字幕区重压 MP4 预览确认。";
  if (!d.has_cover) return "请生成封面或使用视频截图。";
  if (d.cover_review_required)
    return "请先复核并确认当前生成的封面，或输入修改意见重新生成。";
  if (d.status !== "review") return "当前稿件尚未就绪。";
  if (!data.ready) return data.message || "投稿服务尚未就绪。";
  if (!data.accounts.some((a) => a.id === d.account))
    return "请选择可用的投稿账号。";
  if (
    !d.title.trim() ||
    !d.tags.length ||
    !Number.isInteger(d.tid) ||
    d.tid < 1
  )
    return "请填写完整的标题、标签和分区。";
  if (d.copyright === 2 && !d.source.trim()) return "请填写转载来源网址。";
  if (Array.from(d.title).length > 80) return "标题不能超过 80 个字。";
  if (d.scheduled_at !== null) {
    const delay = d.scheduled_at - Date.now() / 1000;
    if (delay < 7200 || delay > 15 * 86400)
      return "请选择 2 小时至 15 天后的发布时间。";
  }
  return "";
}

export function deviceLink(
  value: string,
  provider: "codex" | "antigravity" = "codex",
) {
  const hosts =
    provider === "antigravity"
      ? ["accounts.google.com", "antigravity.google"]
      : ["auth.openai.com", "chatgpt.com"];
  try {
    const url = new URL(value);
    if (
      url.protocol === "https:" &&
      !url.port &&
      !url.username &&
      !url.password &&
      hosts.includes(url.hostname)
    )
      return url.href;
  } catch {
    /* Invalid or missing device URL. */
  }
  return "";
}
