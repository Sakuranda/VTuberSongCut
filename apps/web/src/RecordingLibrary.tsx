import { useState } from "react";
import { ConnectionPanel } from "./ConnectionPanel";
import {
  AudioLines,
  CircleCheck,
  Clapperboard,
  Download,
  FolderOpen,
  RefreshCw,
  Search,
  Settings2,
  Video,
} from "lucide-react";
import { api, ApiError } from "./api";
import type { Draft, Publishing, RecordingLibrary as Library } from "./api";
import {
  activeDraft,
  activeRecording,
  draftBadge,
  inProgressDraft,
  matchesDraft,
  retryableSong,
  rowStatus,
  songState,
  songStatus,
} from "./recordings";
import { usePolling } from "./usePolling";
import { formatTimecode } from "./editing";

const date = new Intl.DateTimeFormat("zh-CN", {
  year: "numeric",
  month: "2-digit",
  day: "2-digit",
  hour: "2-digit",
  minute: "2-digit",
  hour12: false,
});
export const errorText = (err: unknown) =>
  err instanceof Error ? err.message : "无法完成操作，请重试。";

export function useLibrary(active: boolean) {
  const [catalog, setCatalog] = useState<Library | null>(null);
  const [publishing, setPublishing] = useState<Publishing | null>(null);
  const [count, setCount] = useState(0);
  const [refreshing, setRefreshing] = useState(false);
  const [error, setError] = useState("");
  function refresh() {
    setRefreshing(true);
    setCount((n) => n + 1);
  }
  // Closing a review while detection or cover generation is running must not drop its result.
  const identifying = publishing?.items.some(
    (d) => songState(d) === "recognizing" || activeDraft(d),
  );
  usePolling(
    async (signal) => {
      let received = false;
      try {
        const library = await api.recordings(signal);
        if (signal.aborted) return;
        received = true;
        setCatalog(library);
        if (!library.enabled) return false;
        const data = await api.publishing(signal);
        if (signal.aborted) return;
        setPublishing(data);
        setError("");
      } catch (err) {
        if (signal.aborted) return;
        if (
          err instanceof ApiError &&
          err.status === 404 &&
          !catalog &&
          !received
        ) {
          setCatalog({ enabled: false, auto: false, items: [] });
          return false;
        }
        setError(errorText(err));
      } finally {
        if (!signal.aborted) setRefreshing(false);
      }
    },
    !catalog || (!!(active || refreshing || identifying) && catalog.enabled),
    5000,
    String(count),
  );
  return { catalog, publishing, error, refresh, setPublishing };
}

type Filter = "all" | "review" | "busy" | "history";
export function RecordingLibrary({
  library,
  blocked,
  onOpen,
  onReview,
  onSettings,
  openError,
}: {
  library: ReturnType<typeof useLibrary>;
  blocked: boolean;
  onOpen: (id: string) => Promise<void>;
  onReview: (d: Draft) => void;
  onSettings: () => void;
  openError: string;
}) {
  const { catalog, publishing, error, refresh, setPublishing } = library;
  const [filter, setFilter] = useState<Filter>("all");
  const [songFilter, setSongFilter] = useState("");
  const [query, setQuery] = useState("");
  const [pending, setPending] = useState("");
  const [retryingSongs, setRetryingSongs] = useState(false);
  const [deferringId, setDeferringId] = useState("");
  const [actionError, setActionError] = useState("");
  if (!catalog?.enabled) return null;
  const drafts = publishing?.items ?? [];
  const review = drafts.filter(
    (d) => !inProgressDraft(d) && d.status !== "submitted",
  );
  const processing = catalog.items.filter(activeRecording);
  const preparing = drafts
    .filter(inProgressDraft)
    .slice()
    .sort((a, b) => {
      const aRunning = Number(activeDraft(a) || songState(a) === "recognizing");
      const bRunning = Number(activeDraft(b) || songState(b) === "recognizing");
      if (aRunning !== bRunning) return bRunning - aRunning;
      return (b.updated_at ?? 0) - (a.updated_at ?? 0);
    });
  const history = drafts.filter((d) => d.status === "submitted");
  const showSongs = publishing?.song_available !== undefined;
  const retryableCount = review.filter(retryableSong).length;
  async function retrySongs() {
    setRetryingSongs(true);
    setActionError("");
    try {
      const updated = await api.retryFailedSongs();
      setPublishing(updated);
      refresh();
    } catch (err) {
      setActionError(errorText(err));
    } finally {
      setRetryingSongs(false);
    }
  }
  const tabs: [Filter, string, number][] = [
    ["all", "全部录播", catalog.items.length],
    ["review", "待复核", review.length],
    ["busy", "处理中", processing.length + preparing.length],
    ["history", "已提交", history.length],
  ];
  const q = query.toLocaleLowerCase().trim();
  const rows = (
    filter === "all" ? catalog.items : filter === "busy" ? processing : []
  ).filter((i) => i.name.toLocaleLowerCase().includes(q));
  const cards = (
    filter === "review"
      ? review
      : filter === "busy"
        ? preparing
        : filter === "history"
          ? history
          : []
  ).filter((i) => matchesDraft(i, q, filter === "review" ? songFilter : ""));
  async function action(id: string, open: boolean) {
    setPending(id);
    setActionError("");
    try {
      if (open) await onOpen(id);
      else await api.processRecording(id);
      refresh();
    } catch (err) {
      setActionError(errorText(err));
    } finally {
      setPending("");
    }
  }
  return (
    <section className="nas-workspace" aria-label="录播库">
      <div className="nas-top">
        <div>
          <h1>录播库</h1>
          <p>
            <span className="connection" data-online={catalog.auto}>
              {catalog.auto ? "自动切片已开启" : "手动处理"}
            </span>{" "}
            · {catalog.auto ? "匹配的录播完成后自动检测并导出 MP4。" : ""}
            每次投稿都需人工确认。
          </p>
        </div>
        <div className="nas-actions">
          <button onClick={refresh}>
            <RefreshCw size={15} />
            刷新
          </button>
          <button disabled={!publishing} onClick={onSettings}>
            <Settings2 size={15} />
            投稿设置
          </button>
        </div>
      </div>
      <ConnectionPanel onChange={refresh} />
      {(actionError || openError || catalog.error || error) && (
        <div className="banner error" role="alert">
          {actionError || openError || catalog.error || error}
          <button
            onClick={() => {
              setActionError("");
              refresh();
            }}
          >
            刷新
          </button>
        </div>
      )}
      <div className="panel nas-list">
        <div className="nas-tools">
          <div className="segments">
            {tabs.map(([key, label, total]) => (
              <button
                key={key}
                aria-pressed={filter === key}
                onClick={() => setFilter(key)}
              >
                {label}
                <span>{total}</span>
              </button>
            ))}
          </div>
          <div className="nas-filters">
            {showSongs &&
              publishing?.song_available &&
              filter === "review" &&
              retryableCount > 0 && (
                <button
                  type="button"
                  disabled={retryingSongs || blocked}
                  onClick={() => void retrySongs()}
                  title="将限流、网络异常或繁忙中断的稿件重新加入识曲队列"
                >
                  <AudioLines size={15} />
                  {retryingSongs
                    ? "排队中…"
                    : `重试失败识曲（${retryableCount}）`}
                </button>
              )}
            {showSongs && filter === "review" && (
              <select
                aria-label="按识曲状态筛选"
                value={songFilter}
                onChange={(e) => setSongFilter(e.target.value)}
              >
                <option value="">全部识曲状态</option>
                {Object.entries(songStatus).map(([key, label]) => (
                  <option value={key} key={key}>
                    {label}（{review.filter((d) => songState(d) === key).length}
                    ）
                  </option>
                ))}
              </select>
            )}
            <label className="nas-search">
              <Search size={16} />
              <input
                type="search"
                aria-label="搜索录播或稿件"
                value={query}
                placeholder={
                  filter === "all"
                    ? "搜索录播文件名"
                    : "搜索歌名、歌手、标题或录播"
                }
                onChange={(e) => setQuery(e.target.value)}
              />
            </label>
          </div>
        </div>
        {cards.map((d) => {
          const badge = draftBadge(d);
          const canDefer =
            filter === "busy" &&
            !activeDraft(d) &&
            songState(d) !== "recognizing" &&
            Boolean(d.in_progress);
          return (
            <div className="nas-row" key={d.id}>
              <div className="nas-file">
                {d.has_cover ? (
                  <img src={api.draftAsset(d, "cover")} loading="lazy" alt="" />
                ) : (
                  <Clapperboard size={22} />
                )}
                <div>
                  <strong>{d.title || d.clip_title}</strong>
                  <small>
                    {d.source_name} · {formatTimecode(d.start_ms).slice(0, -4)}{" "}
                    – {formatTimecode(d.end_ms).slice(0, -4)}
                  </small>
                </div>
              </div>
              <div className="nas-state">
                <span data-state={badge.state}>{badge.label}</span>
                {showSongs && (filter === "review" || filter === "busy") && (
                  <span data-song={songState(d)}>
                    {songStatus[songState(d)]}
                  </span>
                )}
                <small>
                  {d.status === "review" && !d.cover_review_required && d.song
                    ? d.song.title
                      ? [d.song.title, d.song.artist]
                          .filter(Boolean)
                          .join(" · ")
                      : d.song.message || "可在复核时填写歌名"
                    : d.message}
                </small>
              </div>
              <div className="nas-actions">
                {canDefer && (
                  <button
                    type="button"
                    disabled={blocked || deferringId === d.id}
                    title="暂不投稿，移回待复核列表"
                    onClick={async () => {
                      setDeferringId(d.id);
                      setActionError("");
                      try {
                        await api.deferDraft(d);
                        refresh();
                      } catch (err) {
                        setActionError(errorText(err));
                      } finally {
                        setDeferringId("");
                      }
                    }}
                  >
                    {deferringId === d.id ? "移回中…" : "移回待复核"}
                  </button>
                )}
                {d.has_video && (
                  <a
                    href={api.draftAsset(d, "video")}
                    className="draft-download"
                    download={d.filename || true}
                    title={d.filename}
                    aria-label={`下载 MP4 · ${d.filename || d.title}`}
                  >
                    <Download size={15} />
                    MP4
                  </a>
                )}
                <button
                  className={d.status === "review" ? "primary" : ""}
                  disabled={blocked}
                  onClick={() => onReview(d)}
                >
                  <CircleCheck size={15} />
                  {d.status === "review" ? "复核投稿" : "查看稿件"}
                </button>
              </div>
            </div>
          );
        })}
        {rows.map((r) => {
          const busy = !!pending || blocked || activeRecording(r);
          const draft = review.find((d) => d.project_id === r.project_id);
          return (
            <div className="nas-row" key={r.id}>
              <div className="nas-file">
                <Video size={22} />
                <div>
                  <strong>{r.name}</strong>
                  <small>
                    {date.format(r.mtime * 1000)} ·{" "}
                    {r.size_bytes < 1024 ** 3
                      ? (r.size_bytes / 1024 ** 2).toFixed(1) + " MB"
                      : (r.size_bytes / 1024 ** 3).toFixed(2) + " GB"}
                    {r.clips > 0 ? " · " + r.clips + " 个片段" : ""}
                  </small>
                </div>
              </div>
              <div className="nas-state">
                <span data-state={r.status}>{rowStatus[r.status]}</span>
                <small>{r.message}</small>
              </div>
              <div className="nas-actions">
                <button disabled={busy} onClick={() => void action(r.id, true)}>
                  <FolderOpen size={15} />
                  {pending === r.id ? "请稍候…" : "打开剪辑"}
                </button>
                {draft ? (
                  <button
                    className="primary"
                    onClick={() => onReview(draft)}
                    disabled={busy}
                  >
                    复核投稿
                  </button>
                ) : !activeRecording(r) && r.status !== "review" ? (
                  <button
                    disabled={busy}
                    title="检测演唱并将片段导出为 MP4，不会直接投稿"
                    onClick={() => void action(r.id, false)}
                  >
                    {r.status === "failed" ? "重试处理" : "检测并导出"}
                  </button>
                ) : null}
              </div>
            </div>
          );
        })}
        {!rows.length && !cards.length && (
          <div className="nas-empty">
            <FolderOpen size={30} />
            <p>
              {q || (filter === "review" && songFilter)
                ? "未找到匹配的内容"
                : filter === "review"
                  ? "暂无待复核的稿件"
                  : filter === "all"
                    ? "录播目录里还没有视频。"
                    : filter === "history"
                      ? "暂无已提交的稿件"
                      : "暂无处理任务"}
            </p>
          </div>
        )}
      </div>
    </section>
  );
}
