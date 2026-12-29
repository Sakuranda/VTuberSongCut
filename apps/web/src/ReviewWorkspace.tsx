import { useEffect, useState, useRef, type RefObject } from "react";
import { api, type Draft, type Publishing } from "./api";
import {
  matchesCharacterFilter,
  matchesDraft,
  songStatus,
  songState,
} from "./recordings";
import {
  inQueue,
  queues,
  decisionLabel,
  coverFailed,
  nextDraft,
  type Queue,
} from "./review";
import { DraftReview } from "./DraftReview";

function Cooldown({ cooldown }: { cooldown: Publishing["song_cooldown"] }) {
  const [now, setNow] = useState(Date.now);
  useEffect(() => {
    if (!cooldown?.active) return;
    setNow(Date.now());
    const timer = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(timer);
  }, [cooldown]);
  const remaining = Math.ceil((cooldown?.retry_after ?? 0) - now / 1000);
  return remaining > 0 ? (
    <p className="banner">
      Shazam 限流 · {Math.floor(remaining / 60)}:
      {String(remaining % 60).padStart(2, "0")} 后恢复，可继续手填歌名。
    </p>
  ) : null;
}
export function ReviewWorkspace({
  data,
  character,
  initialId,
  session,
  onSession,
  onSelect,
  onEdit,
  refresh,
  guard,
}: {
  data: Publishing;
  character: string;
  initialId: string;
  session: string;
  onSession: (id: string) => void;
  onSelect: (id: string) => void;
  onEdit: (draft: Draft) => Promise<boolean | undefined>;
  refresh: () => void;
  guard: RefObject<() => boolean>;
}) {
  const scoped = data.items.filter((item) =>
    matchesCharacterFilter(
      item.character_id,
      item.source_name,
      character,
      data.characters,
    ),
  );
  const sessions = new Map(
    scoped.map((item) => [item.project_id, item.source_name]),
  );
  const [updates, setUpdates] = useState<Record<string, Draft>>({});
  const source = scoped
    .filter((item) => !session || item.project_id === session)
    .map((item) =>
      updates[item.id]?.revision > item.revision ? updates[item.id] : item,
    );
  const keys = Object.keys(queues) as Queue[];
  const [tab, setTab] = useState<Queue>(
    () =>
      keys.find((key) =>
        source.some(
          (item) => (!initialId || item.id === initialId) && inQueue(item, key),
        ),
      ) ?? "pending",
  );
  const [query, setQuery] = useState("");
  const [status, setStatus] = useState("");
  const [checked, setChecked] = useState<string[]>([]);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState("");
  const rows = source.filter(
    (item) =>
      inQueue(item, tab) &&
      matchesDraft(item, query.trim().toLowerCase(), status),
  );
  const [current, setCurrent] = useState<Draft | undefined>(
    () => rows.find((item) => item.id === initialId) ?? rows[0],
  );
  const index = rows.findIndex((item) => item.id === current?.id);
  const queue = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const list = queue.current;
    const row = list?.querySelector<HTMLElement>("[aria-current=true]");
    if (!list || !row) return;
    const bounds = list.getBoundingClientRect();
    const active = row.getBoundingClientRect();
    if (active.top < bounds.top) list.scrollTop += active.top - bounds.top;
    else if (active.bottom > bounds.bottom)
      list.scrollTop += active.bottom - bounds.bottom;
  }, [current?.id, index]);
  const selected = rows
    .filter((item) => checked.includes(item.id))
    .map((item) => item.id);
  useEffect(() => {
    onSelect(current?.id ?? "");
  }, [current, onSelect]);
  useEffect(() => {
    if (!current && rows.length) setCurrent(rows[0]);
  }, [current, rows]);
  function choose(item?: Draft) {
    if (guard.current()) setCurrent(item);
  }
  function filter(update: () => void) {
    if (!guard.current()) return;
    setCurrent(undefined);
    setChecked([]);
    setNotice("");
    update();
  }
  function advance(step: number, decided?: Draft) {
    const next = nextDraft(rows, current?.id ?? "", step);
    if (decided) {
      setUpdates((prev) => ({ ...prev, [decided.id]: decided }));
      setCurrent(next?.id === current?.id ? undefined : next);
      setChecked(checked.filter((id) => id !== current?.id));
    } else if (next) choose(next);
  }
  async function batch(action: "approved" | "skipped" | "retry" | "frame") {
    if (busy || !selected.length || !guard.current()) return;
    setBusy(true);
    setNotice("");
    try {
      if (action === "retry") {
        const response = await api.retrySongs(selected);
        setNotice(`已排队识曲 ${response.queued} 首`);
        setChecked([]);
      } else {
        const response = await (action === "frame"
          ? api.batchFrames(selected)
          : api.batchDecide(selected, action));
        const errors = response.errors.map((item) => item.draft_id);
        if (action === "frame")
          errors.push(
            ...response.items
              .filter((item) => item.status === "failed")
              .map((item) => item.id),
          );
        setNotice(
          `已处理 ${selected.length - errors.length} 首，失败 ${errors.length} 首`,
        );
        setChecked(errors);
        setUpdates((prev) => ({
          ...prev,
          ...Object.fromEntries(response.items.map((item) => [item.id, item])),
        }));
        if (
          current &&
          selected.includes(current.id) &&
          !errors.includes(current.id)
        )
          setCurrent(undefined);
      }
      refresh();
    } catch (err) {
      setNotice(String(err));
    } finally {
      setBusy(false);
    }
  }
  const failures = source.filter(
    (item) => coverFailed(item) && inQueue(item, "exceptions"),
  );
  return (
    <section className="review-station">
      <div className="station-tabs">
        {keys.map((key) => (
          <button
            key={key}
            aria-pressed={key === tab}
            onClick={() => filter(() => setTab(key))}
          >
            {queues[key]}{" "}
            <b>{source.filter((item) => inQueue(item, key)).length}</b>
          </button>
        ))}
      </div>
      <Cooldown cooldown={data.song_cooldown} />
      {!!failures.length && (
        <div className="banner">
          {failures.length} 首封面生成失败 · 可改用视频截图{" "}
          <button
            onClick={() =>
              filter(() => {
                setTab("exceptions");
                setQuery("");
                setStatus("");
                setChecked(
                  failures
                    .filter((item) => inQueue(item, "exceptions"))
                    .map((item) => item.id),
                );
              })
            }
          >
            勾选失败项
          </button>{" "}
          <button
            disabled={busy || !selected.length}
            onClick={() => batch("frame")}
          >
            选中改用视频截图（{selected.length}）
          </button>
        </div>
      )}
      {notice && (
        <p role="status" className="banner">
          {notice}
        </p>
      )}
      <div className="review-grid">
        <aside className="panel song-queue">
          <div className="section-head">
            <strong>歌曲队列</strong>
            <span>
              {index + 1} / {rows.length}
            </span>
          </div>
          <select
            aria-label="按场次筛选"
            value={session}
            onChange={(event) => filter(() => onSession(event.target.value))}
          >
            <option value="">所有场次</option>
            {Array.from(sessions, ([id, name]) => (
              <option value={id} key={id}>
                {name}
              </option>
            ))}
          </select>
          <input
            type="search"
            placeholder="搜索歌名、歌手或标题"
            aria-label="搜索歌曲"
            value={query}
            onChange={(event) => filter(() => setQuery(event.target.value))}
          />
          <select
            aria-label="识曲状态"
            value={status}
            onChange={(event) => filter(() => setStatus(event.target.value))}
          >
            <option value="">全部识曲状态</option>
            {Object.entries(songStatus).map(([value, label]) => (
              <option value={value} key={value}>
                {label}
              </option>
            ))}
          </select>
          <details open={!!selected.length}>
            <summary>批量操作 · 已选 {selected.length}</summary>
            <div className="batch">
              <button
                onClick={() =>
                  setChecked(selected.length ? [] : rows.map((row) => row.id))
                }
              >
                {selected.length ? "清空" : "全选当前列表"}
              </button>
              <button
                disabled={!selected.length || busy}
                onClick={() => batch("approved")}
              >
                批量保留
              </button>
              <button
                disabled={!selected.length || busy}
                onClick={() => batch("skipped")}
              >
                批量跳过
              </button>
              <button
                disabled={!selected.length || busy}
                onClick={() => batch("retry")}
              >
                批量重试选中识曲
              </button>
              <button
                disabled={!selected.length || busy}
                onClick={() => batch("frame")}
              >
                批量改用截图
              </button>
            </div>
          </details>
          <div className="queue-scroll" ref={queue}>
            {rows.map((item) => (
              <div
                key={item.id}
                className="queue-row"
                aria-current={current?.id === item.id}
              >
                <input
                  type="checkbox"
                  aria-label={`选择 ${item.title}`}
                  checked={checked.includes(item.id)}
                  onChange={(event) =>
                    setChecked(
                      event.target.checked
                        ? [...checked, item.id]
                        : checked.filter((id) => id !== item.id),
                    )
                  }
                />
                <button onClick={() => choose(item)}>
                  <strong>
                    {item.song?.title || item.clip_title || item.title}
                  </strong>
                  <small>
                    {item.character_name || "未归类"} ·{" "}
                    {songStatus[songState(item)]} ·{" "}
                    {item.status === "review"
                      ? decisionLabel[item.review_decision ?? "pending"]
                      : queues[tab]}
                  </small>
                </button>
              </div>
            ))}
          </div>
        </aside>
        {current ? (
          <DraftReview
            key={current.id}
            initial={current}
            data={data}
            onEdit={onEdit}
            refresh={refresh}
            guard={guard}
            advance={advance}
            batching={busy}
          />
        ) : (
          <p className="panel">当前队列没有歌曲。</p>
        )}
      </div>
    </section>
  );
}
