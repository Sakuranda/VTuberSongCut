import { useState } from "react";
import { api, ApiError } from "./api";
import type {
  CharacterProfile,
  ModelCatalog,
  Project,
  Publishing,
  RecordingLibrary as Library,
} from "./api";
import {
  activeDraft,
  activeRecording,
  matchesCharacterFilter,
  rowStatus,
  songState,
  resolveItemCharacterId,
} from "./recordings";
import { usePolling } from "./usePolling";
import { CharacterBackfillPanel } from "./CharacterBackfillPanel";
import { SessionDetail, mediaInfo, breakdown } from "./SessionDetail";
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
  // Keep background song results live even after the user enters the cutter.
  const processing = publishing?.items.some(
    (d) => songState(d) === "recognizing" || activeDraft(d),
  );
  usePolling(
    async (signal) => {
      let libraryError = "";
      try {
        const library = await api.recordings(signal);
        if (signal.aborted) return;
        setCatalog(library);
        if (!library.enabled) return false;
      } catch (err) {
        if (signal.aborted) return;
        if (err instanceof ApiError && err.status === 404 && !catalog) {
          setCatalog({ enabled: false, auto: false, items: [] });
          return false;
        }
        libraryError = errorText(err);
      }
      try {
        const data = await api.publishing(signal);
        if (signal.aborted) return;
        setPublishing(data);
        setError(libraryError);
      } catch (err) {
        if (!signal.aborted) setError(libraryError || errorText(err));
      } finally {
        if (!signal.aborted) setRefreshing(false);
      }
    },
    !catalog ||
      ((!publishing || active || refreshing || !!processing) &&
        catalog.enabled),
    processing ? 2000 : 5000,
    String(count),
  );
  return { catalog, publishing, error, refresh, setPublishing };
}

export function RecordingLibrary({
  library,
  characters,
  filter,
  projects,
  models,
  blocked,
  onOpen,
  onReview,
  onTrain,
  openError,
}: {
  library: ReturnType<typeof useLibrary>;
  characters: CharacterProfile[];
  filter: string;
  projects: Project[];
  models: ModelCatalog | null;
  blocked: boolean;
  onOpen: (id: string, clip?: string) => Promise<void>;
  onReview: (session: string, draft?: string) => void;
  onTrain: (id: string) => void;
  openError: string;
}) {
  const { catalog, publishing, refresh, error } = library;
  const [query, setQuery] = useState("");
  const [expanded, setExpanded] = useState("");
  const [pending, setPending] = useState("");
  const [notice, setNotice] = useState("");
  const [archived, setArchived] = useState("");
  if (!catalog) return null;
  const rows = catalog.items.filter(
    (item) =>
      matchesCharacterFilter(
        item.character_id,
        item.name,
        filter,
        characters,
      ) && item.name.toLowerCase().includes(query.trim().toLowerCase()),
  );
  const byId = new Map(projects.map((project) => [project.id, project]));
  async function run(id: string, action: () => Promise<unknown>) {
    setPending(id);
    setNotice("");
    try {
      await action();
      refresh();
    } catch (err) {
      setNotice(errorText(err));
    } finally {
      setPending("");
    }
  }
  return (
    <section className="nas-workspace" aria-label="录播库">
      <div className="nas-top">
        <div>
          <h1>直播场次 · {rows.length}</h1>
          <p>原片只读 · 归档仅隐藏列表记录</p>
        </div>
        <div className="nas-actions">
          <input
            type="search"
            aria-label="搜索场次"
            placeholder="搜索场次"
            value={query}
            onChange={(event) => setQuery(event.target.value)}
          />
          <button onClick={refresh}>刷新</button>
          <CharacterBackfillPanel projects={projects} refresh={refresh} />
        </div>
      </div>
      {(notice || openError || catalog.error || error) && (
        <p className="banner error" role="alert">
          {notice || openError || catalog.error || error}
        </p>
      )}
      {archived && (
        <p className="banner">
          已隐藏场次，原片未变动。
          <button
            onClick={() =>
              run(archived, async () => {
                await api.archiveRecording(archived, false);
                setArchived("");
              })
            }
          >
            撤销归档
          </button>
        </p>
      )}
      <div className="panel">
        {!rows.length && <p className="hint">没有符合条件的场次。</p>}
        {rows.map((item) => {
          const project = byId.get(item.project_id ?? item.id);
          const owner = resolveItemCharacterId(
            item.character_id,
            item.name,
            characters,
          );
          const profile = characters.find((char) => char.id === owner);
          const model =
            project?.detector_model_id || profile?.detector_model_id;
          const available =
            model &&
            (!models ||
              models.models.some(
                (entry) => entry.id === model && entry.available,
              ));
          const drafts =
            publishing?.items.filter(
              (draft) => draft.project_id === item.project_id,
            ) ?? [];
          const open = expanded === item.id;
          const busy = blocked || !!pending;
          return (
            <article className="broadcast" key={item.id}>
              <div className="broadcast-row">
                <button
                  className="session-title"
                  aria-expanded={open}
                  onClick={() => setExpanded(open ? "" : item.id)}
                >
                  <span>
                    <span className="char-badge" data-char={owner}>
                      {owner
                        ? (profile?.name || owner) +
                          (project?.character_id ? " ✓" : " · 自动匹配")
                        : "未归类"}
                    </span>{" "}
                    {project?.duration_ms ? "约开播" : "文件更新"}{" "}
                    {date.format(
                      item.mtime * 1000 - (project?.duration_ms ?? 0),
                    )}{" "}
                    · {mediaInfo(item, project)} · {rowStatus[item.status]}
                  </span>
                  <strong>{item.name}</strong>
                  <span>{breakdown(item.clips, drafts)}</span>
                  {item.message && <small>{item.message}</small>}
                </button>
                <div className="nas-actions">
                  {item.clips || drafts.length ? (
                    <button
                      className="primary"
                      onClick={() => setExpanded(open ? "" : item.id)}
                    >
                      {open ? "收起" : "场次详情"}
                    </button>
                  ) : (
                    !activeRecording(item) && (
                      <>
                        {" "}
                        {available ? (
                          <button
                            className="primary"
                            disabled={busy}
                            onClick={() =>
                              run(item.id, () => api.processRecording(item.id))
                            }
                          >
                            检测并导出
                          </button>
                        ) : (
                          <button
                            className="primary"
                            onClick={() => onTrain(owner)}
                          >
                            从录播训练模型
                          </button>
                        )}
                        <button disabled={busy} onClick={() => onOpen(item.id)}>
                          手动剪辑
                        </button>
                      </>
                    )
                  )}
                </div>
              </div>
              {open && (
                <SessionDetail
                  item={item}
                  drafts={drafts}
                  blocked={busy}
                  onOpen={onOpen}
                  onReview={onReview}
                  onArchive={() =>
                    run(item.id, async () => {
                      await api.archiveRecording(item.id);
                      setArchived(item.id);
                      setExpanded("");
                    })
                  }
                />
              )}
            </article>
          );
        })}
      </div>
    </section>
  );
}
