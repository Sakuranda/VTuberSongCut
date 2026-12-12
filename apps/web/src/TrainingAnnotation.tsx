import { useEffect, useRef, useState } from "react";
import {
  Check,
  Headphones,
  Keyboard,
  ListMusic,
  Pause,
  Plus,
  Trash2,
  Undo2,
  X,
} from "lucide-react";
import { api } from "./api";
import type { TrainingDataset, TrainingRegion, TrainingSample } from "./api";
import { formatTimecode as format } from "./editing";
import { TimecodeInput } from "./TimecodeInput";
import { RangeTimeline } from "./RangeTimeline";
import { TrainingPlayer } from "./TrainingPlayer";
import {
  annotationIssue,
  categories,
  categoryKeys,
  durationText,
  replaceRegion,
} from "./training";
import type { TrainingMode } from "./training";

type Category = TrainingRegion["label"];

export function TrainingAnnotation({
  active,
  dataset,
  sample,
  mode,
  disabled,
  onChange,
  onPending,
}: {
  active: boolean;
  dataset: TrainingDataset;
  sample: TrainingSample;
  mode: TrainingMode;
  disabled: boolean;
  onChange: (sample: TrainingSample) => void;
  onPending: (pending: boolean) => void;
}) {
  const video = useRef<HTMLVideoElement>(null);
  const list = useRef<HTMLDivElement>(null);
  const [now, setNow] = useState(0);
  const [start, setStart] = useState(0);
  const [end, setEnd] = useState(0);
  const [label, setLabel] = useState<Category>("target");
  const [editing, setEditing] = useState<number | null>(null);
  const [history, setHistory] = useState<TrainingRegion[][]>([]);
  const [invalid, setInvalid] = useState<Record<string, boolean>>({});
  const [inputVersion, setInputVersion] = useState(0);
  const [error, setError] = useState("");
  const [listening, setListening] = useState(false);
  const previous = editing === null ? undefined : sample.regions[editing];
  const draft = { start_ms: start, end_ms: end, label };
  const invalidTime = Object.values(invalid).some(Boolean);
  const pending =
    invalidTime ||
    (previous
      ? previous.start_ms !== start ||
        previous.end_ms !== end ||
        previous.label !== label
      : start !== end);
  const issue = invalidTime
    ? "请修正时间格式后再标注。"
    : annotationIssue(sample, draft, editing, mode);
  const focusPlayer = () => video.current?.focus({ preventScroll: true });

  useEffect(() => {
    onPending(pending);
  }, [pending, onPending]);
  useEffect(() => {
    if (!active) video.current?.pause();
  }, [active]);

  function seek(ms: number) {
    const next = Math.max(0, Math.min(sample.duration_ms, Math.round(ms)));
    const player = video.current;
    if (player) {
      player.pause();
      player.currentTime = next / 1000;
    }
    setListening(false);
    setNow(next);
  }
  function play() {
    void video.current?.play().catch((reason) => {
      if (reason?.name === "AbortError") return;
      setListening(false);
      setError("无法播放，请检查录播或生成兼容预览。");
    });
  }
  function listen() {
    if (listening) {
      video.current?.pause();
      setListening(false);
    } else if (!invalidTime && start < end) {
      seek(start);
      setListening(true);
      play();
    } else {
      setError("请先在时间轴上拖出要试听的片段。");
    }
  }
  // timeupdate events can be hundreds of milliseconds apart.
  useEffect(() => {
    const player = video.current;
    if (!listening || !player) return;
    let frame: number;
    function tick() {
      if (!player) return;
      if (player.currentTime * 1000 >= end) {
        player.pause();
        player.currentTime = end / 1000;
        setNow(end);
        setListening(false);
      } else frame = requestAnimationFrame(tick);
    }
    frame = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(frame);
  }, [listening, end]);

  function setRange(from: number, to: number) {
    setStart(from);
    setEnd(to);
    setError("");
    if (invalidTime) {
      setInvalid({});
      setInputVersion((value) => value + 1);
    }
  }
  function clear(at = now) {
    setEditing(null);
    setRange(at, at);
  }
  function select(index: number) {
    const region = sample.regions[index];
    if (!region) return;
    setEditing(index);
    setRange(region.start_ms, region.end_ms);
    setLabel(region.label);
    seek(region.start_ms);
    reveal(index);
    focusPlayer();
  }
  function reveal(index: number) {
    requestAnimationFrame(() => {
      const parent = list.current;
      const row = parent?.children[index] as HTMLElement | undefined;
      if (!parent || !row) return;
      if (
        row.offsetTop < parent.scrollTop ||
        row.offsetTop + row.offsetHeight >
          parent.scrollTop + parent.clientHeight
      )
        parent.scrollTop = row.offsetTop;
    });
  }
  function change(index: number | null, region?: TrainingRegion) {
    const next = replaceRegion(sample, index, region);
    setHistory((items) => [...items.slice(-39), sample.regions]);
    onChange(next);
    clear(region?.end_ms ?? now);
    if (region) reveal(next.regions.indexOf(region));
    focusPlayer();
  }
  function apply(category: Category = label) {
    if (issue) {
      setError(issue);
      return;
    }
    setLabel(category);
    change(editing, { ...draft, label: category });
  }
  function undo() {
    const regions = history.at(-1);
    if (!regions) return;
    onChange({ ...sample, regions, reviewed: false });
    setHistory(history.slice(0, -1));
    clear();
    focusPlayer();
  }
  function mark(edge: "start" | "end") {
    const ms = Math.min(
      sample.duration_ms,
      Math.round((video.current?.currentTime ?? now / 1000) * 1000),
    );
    if (edge === "start") setRange(ms, start === end ? ms : end);
    else setRange(start, ms);
    focusPlayer();
  }

  useEffect(() => {
    function shortcuts(event: KeyboardEvent) {
      const target = event.target instanceof Element ? event.target : null;
      const player = video.current;
      if (
        !active ||
        disabled ||
        !player ||
        player.readyState < 1 ||
        player.error ||
        event.defaultPrevented ||
        event.isComposing ||
        event.keyCode === 229 ||
        event.altKey ||
        target?.closest(
          'input, textarea, select, button, a, summary, [role="textbox"], [role="combobox"], [contenteditable]:not([contenteditable="false"])',
        ) ||
        document.querySelector(
          'dialog[open], [aria-modal="true"], [role="dialog"]',
        )
      )
        return;
      const key = event.key.toLowerCase();
      if (event.ctrlKey || event.metaKey) {
        if (!event.shiftKey && key === "z" && history.length) {
          event.preventDefault();
          undo();
        }
        return;
      }
      const arrow = event.key === "ArrowLeft" || event.key === "ArrowRight";
      const toggle = event.code === "Space" || key === " " || key === "k";
      const category = /^Digit[1-4]$/.test(event.code)
        ? categoryKeys[Number(event.code.at(-1)) - 1]
        : undefined;
      if (
        !arrow &&
        !toggle &&
        !category &&
        !["i", "o", "a", "p", "escape"].includes(key)
      )
        return;
      event.preventDefault();
      if (event.repeat && !arrow) return;
      if (arrow) {
        seek(
          player.currentTime * 1000 +
            (event.key === "ArrowLeft" ? -1 : 1) *
              (event.shiftKey ? 10000 : 1000),
        );
      } else if (toggle) {
        if (player.paused) play();
        else player.pause();
      } else if (key === "i" || key === "o")
        mark(key === "i" ? "start" : "end");
      else if (key === "p") listen();
      else if (key === "a") apply();
      else if (key === "escape") clear();
      else if (category) {
        if (event.shiftKey) apply(category);
        else setLabel(category);
      }
    }
    window.addEventListener("keydown", shortcuts, { capture: true });
    return () =>
      window.removeEventListener("keydown", shortcuts, { capture: true });
  });

  return (
    <div className="train-editor">
      <TrainingPlayer
        active={active}
        dataset={dataset}
        sample={sample}
        disabled={disabled}
        video={video}
        now={now}
        onTime={setNow}
        onStop={() => setListening(false)}
      />
      <div className="train-region-list">
        <div className="train-row">
          <strong>已标片段 · {sample.regions.length}</strong>
          <button
            className="train-quiet"
            disabled={disabled || !history.length}
            onClick={undo}
            aria-keyshortcuts="Control+Z Meta+Z"
            title="撤销上次修改 (Ctrl / ⌘ + Z)"
          >
            <Undo2 size={15} /> 撤销
          </button>
        </div>
        {!sample.regions.length && (
          <div className="train-region-empty">
            <ListMusic size={24} />
            <strong>在时间轴上拖选片段</strong>
            <span>选择声音类别，再点「添加标注」。</span>
            <span>也可以边听边按 I 和 O 标记起止。</span>
          </div>
        )}
        <div className="train-region-scroll" aria-label="已标注区间" ref={list}>
          {sample.regions.map((region, index) => (
            <div
              className={
                editing === index ? "train-region selected" : "train-region"
              }
              key={region.start_ms}
            >
              <button
                disabled={disabled}
                onClick={() => select(index)}
                title="定位并修改标注"
              >
                <strong>
                  <span
                    className="train-dot"
                    style={{ background: categories[region.label].color }}
                  />
                  {categories[region.label].name}
                </strong>
                <code>
                  {format(region.start_ms)} – {format(region.end_ms)}
                </code>
              </button>
              <button
                className="train-quiet train-remove"
                disabled={disabled}
                aria-label={`删除第${index + 1}段标注`}
                onClick={() => change(index)}
                title="删除这段标注"
              >
                <Trash2 size={15} />
              </button>
            </div>
          ))}
        </div>
      </div>
      <div className="train-tools">
        <RangeTimeline
          duration={sample.duration_ms}
          now={now}
          start={start}
          end={end}
          ranges={sample.regions.map((region, index) => ({
            id: String(index),
            start_ms: region.start_ms,
            end_ms: region.end_ms,
            label: categories[region.label].name,
            color: categories[region.label].color,
          }))}
          color={categories[label].color}
          selectedId={editing === null ? undefined : String(editing)}
          disabled={disabled}
          waveformUrl={api.trainingWaveform(dataset.id, sample.id)}
          onSelect={(id) => select(Number(id))}
          onSeek={seek}
          onRange={(from, to, kind) => {
            if (kind === "draw") setEditing(null);
            if (listening) video.current?.pause();
            setRange(from, to);
          }}
        />
        <div className="train-boundaries" aria-label="标注区间">
          {(["start", "end"] as const).map((edge) => {
            const isStart = edge === "start";
            const title = isStart ? "开始" : "结束";
            const hotkey = isStart ? "I" : "O";
            return (
              <div key={edge} className="train-boundary">
                <button
                  disabled={disabled}
                  onClick={() => mark(edge)}
                  aria-keyshortcuts={hotkey}
                  title={`将当前播放位置设为${title}时间`}
                  aria-label={`将当前播放位置设为${title}时间`}
                >
                  {title} <kbd>{hotkey}</kbd>
                </button>
                <label className="train-time">
                  <span>{title}时间</span>
                  <TimecodeInput
                    key={inputVersion}
                    id={`train-${edge}-${sample.id}`}
                    value={isStart ? start : end}
                    min={0}
                    max={sample.duration_ms}
                    disabled={disabled}
                    onChange={(ms) => {
                      setError("");
                      if (isStart) setStart(ms);
                      else setEnd(ms);
                    }}
                    onValidity={(value) =>
                      setInvalid((old) => ({ ...old, [edge]: value }))
                    }
                  />
                </label>
              </div>
            );
          })}
          <button
            disabled={disabled || invalidTime || end <= start}
            aria-keyshortcuts="P"
            onClick={() => {
              listen();
              focusPlayer();
            }}
            title="只播放当前选区 (P)"
          >
            {listening ? <Pause size={16} /> : <Headphones size={16} />}
            {listening ? "停止试听" : "试听选段"}
          </button>
          {(pending || editing !== null) && (
            <button
              className="train-quiet"
              disabled={disabled}
              onClick={() => {
                clear();
                focusPlayer();
              }}
              title="取消选区 (Esc)"
            >
              <X size={14} />
              {editing !== null ? "取消修改" : "清空选区"}
            </button>
          )}
        </div>
        <div className="train-labels" aria-label="声音类别">
          {categoryKeys.map((key, index) => (
            <button
              key={key}
              aria-pressed={label === key}
              aria-keyshortcuts={String(index + 1)}
              disabled={disabled}
              style={
                label === key
                  ? {
                      color: categories[key].color,
                      borderColor: categories[key].color,
                    }
                  : {}
              }
              onClick={() => {
                setLabel(key);
                focusPlayer();
              }}
              title={`选择${categories[key].name}，Shift + ${index + 1} 直接标注`}
            >
              <span
                className="train-dot"
                style={{ background: categories[key].color }}
              />
              {categories[key].name}
              <kbd>{index + 1}</kbd>
            </button>
          ))}
          <button
            className="primary"
            aria-keyshortcuts="A"
            disabled={disabled || !pending || !!issue}
            onClick={() => apply()}
          >
            {editing !== null ? <Check size={16} /> : <Plus size={16} />}
            {editing !== null ? "更新标注" : "添加标注"}
            <kbd>A</kbd>
          </button>
        </div>
        <div className="train-editor-note">
          {error || (pending && issue) ? (
            <span className="training-inline-error" role="alert">
              {error || issue}
            </span>
          ) : (
            <span>
              {editing !== null ? `修改第 ${editing + 1} 段 · ` : ""}
              {end > start
                ? `选中 ${durationText(end - start)} · `
                : "拖选或按 I / O 标记起止 · "}
              只有「主播唱歌」会被当作{dataset.target_name}的演唱。
            </span>
          )}
          <details>
            <summary>
              <Keyboard size={16} />
              快捷键
            </summary>
            <div>
              <p>点击视频或时间轴后使用</p>
              <p>空格 / K 播放或暂停，P 试听选段</p>
              <p>← / → 前后 1 秒，加 Shift 前后 10 秒</p>
              <p>I 开始，O 结束，1–4 选类别，A 添加或更新</p>
              <p>Shift + 1–4 直接标注，Esc 取消选区</p>
              <p>Ctrl / ⌘ + Z 撤销上一次标注操作</p>
            </div>
          </details>
        </div>
      </div>
    </div>
  );
}
