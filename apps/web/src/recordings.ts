import type {
  Draft,
  Recording,
  Publishing,
  Project,
  SongIdentification,
} from "./api";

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
  ["preparing", "covering", "submitting"].includes(d.status);
export const finalDraft = (d: Draft) =>
  ["submitting", "submitted", "uncertain"].includes(d.status);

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
    return (
      !d.has_video ||
      d.start_ms !== clip.start_ms ||
      d.end_ms !== clip.end_ms ||
      d.clip_title !== clip.title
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
    d.project_revision !== project.revision ||
    clip.start_ms !== d.start_ms ||
    clip.end_ms !== d.end_ms
  )
    return "剪辑工程已更新，请重新准备成片。";
  if (!d.has_video) return "请先准备成片。";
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
