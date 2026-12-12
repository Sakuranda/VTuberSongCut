import type { Draft, Recording, Publishing, Project } from "./api";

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

export function deviceLink(value: string) {
  try {
    const url = new URL(value);
    if (
      url.protocol === "https:" &&
      !url.port &&
      !url.username &&
      !url.password &&
      ["auth.openai.com", "openai.com", "platform.openai.com"].includes(
        url.hostname,
      )
    )
      return url.href;
  } catch {
    /* Invalid or missing device URL. */
  }
  return "";
}
