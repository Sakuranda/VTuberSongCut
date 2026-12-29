import { useEffect, useState } from "react";
import { api, type Recording, type Draft, type Project } from "./api";
import { formatTimecode } from "./editing";
import { isSubmitted, decisionLabel, machineBusy } from "./review";
import { draftStatus } from "./recordings";

export function mediaInfo(item: Recording, project?: Project) {
  const duration = item.duration_ms ?? project?.duration_ms;
  return `${duration ? formatTimecode(duration).split(".")[0] : "时长待探测"} · ${(item.size_bytes / 1048576).toFixed(1)} MB`;
}
export function breakdown(total: number, drafts: Draft[]) {
  const counts = {
    pending: Math.max(0, total - drafts.length),
    approved: 0,
    skipped: 0,
    needs_trim: 0,
    submitted: 0,
    busy: 0,
    uncertain: 0,
  };
  for (const draft of drafts)
    counts[
      isSubmitted(draft)
        ? "submitted"
        : machineBusy(draft)
          ? "busy"
          : draft.status === "uncertain"
            ? "uncertain"
            : (draft.review_decision ?? "pending")
    ]++;
  return (
    `共 ${total} 首 · 待复核 ${counts.pending} · 已保留 ${counts.approved} · 已跳过 ${counts.skipped} · 需精剪 ${counts.needs_trim} · 已提交 ${counts.submitted}` +
    (counts.busy ? ` · 处理中 ${counts.busy}` : "") +
    (counts.uncertain ? ` · 待核对 ${counts.uncertain}` : "")
  );
}
export function SessionDetail({
  item,
  drafts,
  blocked,
  onOpen,
  onReview,
  onArchive,
}: {
  item: Recording;
  drafts: Draft[];
  blocked: boolean;
  onOpen: (id: string, clip?: string) => void;
  onReview: (session: string, draft?: string) => void;
  onArchive: () => void;
}) {
  const [details, setDetails] =
    useState<Awaited<ReturnType<typeof api.sessionDetails>>>();
  const [error, setError] = useState("");
  const id = item.project_id;
  const version = drafts
    .map((draft) => `${draft.id}:${draft.project_revision}:${draft.revision}`)
    .join();
  useEffect(() => {
    if (!id) return;
    const ctrl = new AbortController();
    api
      .sessionDetails(id, ctrl.signal)
      .then((data) => {
        if (!ctrl.signal.aborted) {
          setDetails(data);
          setError("");
        }
      })
      .catch((err) => {
        if (!ctrl.signal.aborted) setError(err.message);
      });
    return () => ctrl.abort();
  }, [id, item.clips, version]);
  return (
    <div className="session-details">
      <div className="nas-actions">
        {id && drafts.length > 0 && (
          <button className="primary" onClick={() => onReview(id)}>
            继续复核本场
          </button>
        )}
        <button
          disabled={blocked || item.status === "recording"}
          onClick={() => onOpen(item.id)}
        >
          打开剪辑台
        </button>
        <button disabled={blocked} onClick={onArchive}>
          归档隐藏场次
        </button>
        <small>仅隐藏列表记录，不改动原片</small>
      </div>
      {error && <p role="alert">{error}</p>}
      {id && !details && !error && <p role="status">读取场次歌曲…</p>}
      {details?.clips.map((clip) => {
        const draft = details.drafts.find((entry) => entry.clip_id === clip.id);
        return (
          <div className="song-line" key={clip.id}>
            <small>
              {formatTimecode(clip.start_ms)} – {formatTimecode(clip.end_ms)}
            </small>
            <strong>{draft?.song?.title || clip.title || "未命名"}</strong>
            {clip.needs_render && "需生成成片"}
            {draft && id ? (
              <button onClick={() => onReview(id, draft.id)}>
                {draft.status === "review"
                  ? decisionLabel[draft.review_decision ?? "pending"]
                  : draftStatus[draft.status]}{" "}
                · 查看
              </button>
            ) : (
              <button
                disabled={blocked}
                onClick={() => onOpen(item.id, clip.id)}
              >
                去剪辑台
              </button>
            )}
          </div>
        );
      })}
      {id &&
        details &&
        drafts
          .filter(
            (draft) => !details.clips.some((clip) => clip.id === draft.clip_id),
          )
          .map((draft) => (
            <div key={draft.id} className="song-line">
              <strong>{draft.title}</strong>
              <button onClick={() => onReview(id, draft.id)}>
                {draftStatus[draft.status]} · 查看历史稿件
              </button>
            </div>
          ))}
    </div>
  );
}
