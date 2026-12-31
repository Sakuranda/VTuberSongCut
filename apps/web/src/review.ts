import type { Draft, Decision } from "./api";
export const decisionLabel: Record<Decision, string> = {
  pending: "待复核",
  approved: "已保留",
  skipped: "已跳过",
  needs_trim: "需精剪",
};
export const queues = {
  pending: "待我处理",
  busy: "机器处理中",
  ready: "可投稿",
  exceptions: "异常待处理",
  skipped: "已跳过",
  submitted: "已提交",
  trim: "需精剪",
  assets: "待补素材",
};
export type Queue = keyof typeof queues;
export const isSubmitted = (draft: Draft) =>
  ["submitted", "queued_upstream"].includes(draft.status);
export const machineBusy = (draft: Draft) =>
  draft.machine_busy ||
  ["preparing", "covering", "submitting"].includes(draft.status);

// Only a new draft revision needs to remount the uncontrolled metadata form.
// A sibling song can advance the project while this draft stays unchanged.
export function reviewRefresh(draft: Draft, latest: Draft, unsaved: boolean) {
  if (latest.revision > draft.revision) return unsaved ? "merge" : "replace";
  if (
    unsaved ||
    latest.revision < draft.revision ||
    latest.project_revision < draft.project_revision
  )
    return "keep";
  return latest.project_revision > draft.project_revision ||
    latest.needs_render !== draft.needs_render
    ? "project"
    : "keep";
}

export const coverFailed = (draft: Draft) =>
  !machineBusy(draft) &&
  !isSubmitted(draft) &&
  draft.status !== "uncertain" &&
  draft.has_video &&
  (/未生成新图|封面.*失败|Antigravity.*失败/i.test(draft.message) ||
    (!draft.has_cover && draft.status === "failed"));
export function inQueue(draft: Draft, queue: Queue) {
  if (isSubmitted(draft)) return queue === "submitted";
  if (machineBusy(draft)) return queue === "busy";
  if (draft.status === "uncertain") return queue === "exceptions";
  const decision = draft.review_decision ?? "pending";
  if (decision === "skipped") return queue === "skipped";
  const ready =
    draft.status === "review" &&
    draft.has_video &&
    draft.has_cover &&
    !draft.cover_review_required &&
    !draft.needs_render &&
    !draft.subtitle_stale;
  switch (queue) {
    case "exceptions":
      return (
        draft.status === "failed" ||
        coverFailed(draft) ||
        draft.song?.error_code === "rate_limited" ||
        ["error", "unknown", "uncertain"].includes(draft.song?.status ?? "") ||
        /限流|429/.test(draft.song?.message ?? "")
      );
    case "pending":
      return decision === "pending";
    case "trim":
      return decision === "needs_trim";
    case "ready":
      return decision === "approved" && ready;
    case "assets":
      return decision === "approved" && !ready;
    default:
      return false;
  }
}
export function reviewShortcut(
  event: Pick<
    KeyboardEvent,
    | "key"
    | "isComposing"
    | "keyCode"
    | "repeat"
    | "ctrlKey"
    | "metaKey"
    | "altKey"
    | "shiftKey"
  >,
  editing: boolean,
) {
  if (
    event.isComposing ||
    event.keyCode === 229 ||
    event.repeat ||
    event.altKey ||
    event.shiftKey
  )
    return;
  const key = event.key.toLowerCase();
  if (event.ctrlKey || event.metaKey) return key === "s" ? "save" : undefined;
  if (editing) return;
  const actions: Record<string, string> = {
    " ": "play",
    j: "next",
    k: "prev",
    "1": "start",
    "2": "middle",
    "3": "end",
    enter: "approved",
    x: "skipped",
    r: "needs_trim",
    e: "edit",
  };
  return actions[key];
}
export function auditionRange(duration: number, part: string) {
  const start = Math.max(
    0,
    part === "end" ? duration - 8 : part === "middle" ? duration / 2 - 4 : 0,
  );
  return { start, end: Math.min(duration, start + 8) };
}
export function nextDraft(rows: Draft[], id: string, step: number) {
  const index = rows.findIndex((row) => row.id === id);
  return rows[index + step] ?? (step > 0 ? rows[0] : rows.at(-1));
}
