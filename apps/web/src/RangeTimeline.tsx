import { useEffect, useRef, useState } from "react";
import type { PointerEvent, KeyboardEvent } from "react";
import { LocateFixed, ZoomIn, ZoomOut } from "lucide-react";
import { formatTimecode, snapToFrame, stepFrames } from "./editing";
import "./timeline.css";

type Band = {
  id: string;
  start_ms: number;
  end_ms: number;
  label: string;
  color?: string;
};
type Drag = {
  kind: "start" | "end" | "draw";
  from: number;
  x: number;
  moved: boolean;
};
interface Props {
  duration: number;
  now: number;
  start: number;
  end: number;
  ranges: Band[];
  selectedId?: string;
  onSelect: (id: string) => void;
  onSeek: (ms: number) => void;
  onRange: (start: number, end: number, kind: "draw" | "trim") => void;
  onCancel?: () => void;
  onCommit?: (start: number, end: number, kind: "draw" | "trim") => void;
  disabled?: boolean;
  waveformUrl?: string;
  color?: string;
  fps?: number;
}
const clamp = (n: number, min: number, max: number) =>
  Math.max(min, Math.min(max, n));

function Wave({
  url,
  left,
  right,
}: {
  url?: string;
  left: number;
  right: number;
}) {
  const canvas = useRef<HTMLCanvasElement>(null);
  const [peaks, setPeaks] = useState<number[]>();
  useEffect(() => {
    setPeaks(undefined);
    if (!url) return;
    const controller = new AbortController();
    fetch(url, { signal: controller.signal })
      .then(async (r) => {
        if (!r.ok) throw new Error();
        const data = await r.json();
        if (!controller.signal.aborted) setPeaks(data);
      })
      .catch(() => {
        if (!controller.signal.aborted) setPeaks([]);
      });
    return () => controller.abort();
  }, [url]);
  useEffect(() => {
    const node = canvas.current;
    if (!node || !peaks?.length) return;
    function draw() {
      if (!node || !peaks) return;
      const ctx = node.getContext("2d");
      if (!ctx) return;
      const dpr = window.devicePixelRatio || 1;
      const width = node.clientWidth,
        height = node.clientHeight;
      node.width = width * dpr;
      node.height = height * dpr;
      ctx.scale(dpr, dpr);
      ctx.fillStyle = "#7996c8";
      const step = ((right - left) * peaks.length) / width;
      for (let x = 0; x < width; x += 2) {
        let amp = 0;
        const from = Math.floor(left * peaks.length + x * step);
        const to = Math.ceil(left * peaks.length + (x + 2) * step);
        for (let j = from; j < to; j++) amp = Math.max(amp, peaks[j] || 0);
        const h = Math.max(1, Math.sqrt(amp / 128) * (height - 4));
        ctx.fillRect(x, (height - h) / 2, 1.5, h);
      }
    }
    draw();
    const resize = new ResizeObserver(draw);
    resize.observe(node);
    return () => resize.disconnect();
  }, [peaks, left, right]);
  return peaks?.length ? (
    <canvas ref={canvas} aria-hidden="true" />
  ) : (
    <span className="wave-note">
      {!url || peaks ? "可直接拖选时间范围" : "正在读取波形，可以先选段"}
    </span>
  );
}

export function RangeTimeline({
  duration,
  now,
  start,
  end,
  ranges,
  selectedId,
  onSelect,
  onSeek,
  onRange,
  onCommit,
  onCancel,
  disabled,
  waveformUrl,
  color = "#2664e8",
  fps,
}: Props) {
  const drag = useRef<Drag | null>(null);
  const track = useRef<HTMLDivElement>(null);
  const [view, setView] = useState({ left: 0, size: duration });
  const [hover, setHover] = useState<number | null>(null);
  const size = Math.max(1, Math.min(duration, view.size || duration)),
    left = clamp(view.left, 0, duration - size),
    right = left + size;
  const pct = (ms: number) => (100 * (ms - left)) / size + "%";
  const minSize = Math.min(2000, duration);
  const visible = (ms: number) => ms >= left && ms <= right;
  function center(ms: number, width = size) {
    const next = clamp(Math.round(width), minSize, duration);
    setView({
      left: clamp(Math.round(ms - next / 2), 0, duration - next),
      size: next,
    });
  }
  useEffect(() => {
    setView({ left: 0, size: duration });
    drag.current = null;
  }, [duration, waveformUrl]);
  useEffect(() => {
    if (!drag.current && !visible(now)) center(now);
  }, [now]);
  function time(ev: PointerEvent) {
    const rect = track.current!.getBoundingClientRect();
    const d = drag.current;
    // Keep the grab offset inside the handle. On a long recording even a
    // six-pixel jump can move a cut by several minutes.
    const value =
      d && d.kind !== "draw"
        ? d.from + ((ev.clientX - d.x) * size) / rect.width
        : left + ((ev.clientX - rect.left) * size) / rect.width;
    if (value >= duration) return duration;
    return clamp(
      fps ? snapToFrame(value, fps) : Math.round(value),
      0,
      duration,
    );
  }
  function trim(edge: "start" | "end", ms: number, commit: boolean) {
    const a = edge === "start" ? clamp(ms, 0, end - 1) : start;
    const b = edge === "end" ? clamp(ms, start + 1, duration) : end;
    onRange(a, b, "trim");
    onSeek(edge === "start" ? a : b);
    if (commit) onCommit?.(a, b, "trim");
  }
  function move(ev: PointerEvent, commit = false) {
    const d = drag.current,
      ms = time(ev);
    setHover(ms);
    if (!d || disabled) return;
    if (d.kind !== "draw") {
      if (!d.moved && ev.clientX === d.x) {
        if (commit) onSeek(d.from);
        return;
      }
      d.moved = true;
      trim(d.kind, ms, commit);
      return;
    }
    if (Math.abs(ev.clientX - d.x) > 3) d.moved = true;
    if (!d.moved || ms === d.from) {
      if (commit) {
        onCancel?.();
        onSeek(ms);
      }
      return;
    }
    const a = Math.min(ms, d.from),
      b = Math.max(ms, d.from);
    onRange(a, b, "draw");
    if (commit) {
      onCommit?.(a, b, "draw");
      onSeek(a);
    }
  }
  function arrows(event: KeyboardEvent, edge?: "start" | "end") {
    if (
      event.defaultPrevented ||
      !["ArrowLeft", "ArrowRight"].includes(event.key) ||
      event.altKey ||
      event.ctrlKey ||
      event.metaKey
    )
      return;
    event.stopPropagation();
    event.preventDefault();
    const position = edge === "start" ? start : edge === "end" ? end : now;
    const direction = event.key === "ArrowLeft" ? -1 : 1;
    const count = event.shiftKey ? 10 : 1;
    const target = fps
      ? stepFrames(position, direction, count, fps)
      : position + direction * count * (edge ? 100 : 1000);
    if (edge && !disabled) trim(edge, target, true);
    else onSeek(clamp(target, 0, duration));
  }
  return (
    <div className="range-timeline">
      <div className="range-actions">
        <span>点击定位 · 拖选片段</span>
        <button
          aria-label="定位到播放位置"
          title="定位到播放位置"
          onClick={() => center(now)}
        >
          <LocateFixed size={15} />
        </button>
        <button
          aria-label="缩小时间轴"
          disabled={size >= duration}
          onClick={() => center(now, size * 2)}
        >
          <ZoomOut size={15} />
        </button>
        <button title="显示整个录播" onClick={() => center(now, duration)}>
          {size === duration ? "全程" : (duration / size).toFixed(1) + "×"}
        </button>
        <button
          aria-label="放大时间轴"
          disabled={size <= minSize}
          onClick={() => center(now, size / 2)}
        >
          <ZoomIn size={15} />
        </button>
        <button
          disabled={end <= start}
          onClick={() => center((start + end) / 2, (end - start) * 1.3)}
        >
          聚焦选区
        </button>
      </div>
      <div className="range-scale">
        {[0, 1, 2, 3, 4].map((i) => (
          <span key={i}>
            {formatTimecode(left + (i * size) / 4).slice(
              0,
              size < 8000 ? -2 : -4,
            )}
          </span>
        ))}
      </div>
      <div
        className="range-track"
        ref={track}
        tabIndex={0}
        role="slider"
        aria-label="播放位置时间轴"
        aria-valuemin={0}
        aria-valuemax={duration}
        aria-valuenow={Math.min(now, duration)}
        aria-valuetext={formatTimecode(now)}
        onKeyDown={(e) => arrows(e)}
        onPointerDown={(e) => {
          if (e.button !== 0 || !e.isPrimary) return;
          e.preventDefault();
          const edge = (e.target as HTMLElement).closest<HTMLElement>(
            "[data-edge]",
          )?.dataset.edge;
          (edge ? (e.target as HTMLElement) : e.currentTarget).focus({
            preventScroll: true,
          });
          if (disabled) {
            onSeek(time(e));
            return;
          }
          e.currentTarget.setPointerCapture(e.pointerId);
          drag.current = {
            kind: edge === "start" || edge === "end" ? edge : "draw",
            from: edge === "start" ? start : edge === "end" ? end : time(e),
            x: e.clientX,
            moved: false,
          };
        }}
        onPointerMove={(e) => move(e)}
        onPointerUp={(e) => {
          if (!drag.current || !e.isPrimary) return;
          move(e, true);
          drag.current = null;
          setHover(null);
        }}
        onLostPointerCapture={() => {
          if (drag.current) onCancel?.();
          drag.current = null;
        }}
        onPointerLeave={() => setHover(null)}
      >
        <Wave
          url={waveformUrl}
          left={left / duration}
          right={right / duration}
        />
        {end > start && (
          <>
            <div
              className="range-tint"
              style={{
                left: pct(start),
                width: (100 * (end - start)) / size + "%",
                background: color,
              }}
            />
            {(["start", "end"] as const).map((edge, i) => {
              const at = i ? end : start;
              return (
                visible(at) && (
                  <button
                    key={edge}
                    className={"range-grip " + edge}
                    data-edge={edge}
                    aria-label={i ? "拖动调整出点" : "拖动调整入点"}
                    role="slider"
                    disabled={disabled}
                    aria-valuemin={i ? start + 1 : 0}
                    aria-valuemax={i ? duration : end - 1}
                    aria-valuenow={at}
                    aria-valuetext={formatTimecode(at)}
                    style={{
                      left: pct(at),
                      background: color,
                      ...((end - start) / size < 0.06 && {
                        height: "50%",
                        top: i ? "50%" : "0",
                      }),
                    }}
                    onKeyDown={(e) => arrows(e, edge)}
                  >
                    {i ? "O" : "I"}
                  </button>
                )
              );
            })}
          </>
        )}
        {visible(now) && (
          <b className="range-cursor" style={{ left: pct(now) }} />
        )}
        {hover !== null && (
          <code style={{ left: `clamp(50px, ${pct(hover)}, 100% - 50px)` }}>
            {formatTimecode(hover)}
          </code>
        )}
      </div>
      <div className="range-bands">
        {ranges
          .filter((r) => r.end_ms > left && r.start_ms < right)
          .map((r) => (
            <button
              key={r.id}
              title={
                r.label +
                " · " +
                formatTimecode(r.start_ms) +
                " – " +
                formatTimecode(r.end_ms)
              }
              aria-label={r.label + " " + formatTimecode(r.start_ms)}
              onClick={() => {
                onSelect(r.id);
                track.current?.focus({ preventScroll: true });
              }}
              style={{
                left: pct(Math.max(left, r.start_ms)),
                width:
                  ((Math.min(right, r.end_ms) - Math.max(left, r.start_ms)) *
                    100) /
                    size +
                  "%",
                background: r.color || color,
                opacity: selectedId === r.id ? 1 : 0.68,
              }}
            >
              {r.label}
            </button>
          ))}
      </div>
      {size < duration && (
        <input
          className="range-scroll"
          aria-label="移动时间轴视窗"
          type="range"
          min={0}
          max={duration - size}
          step={1}
          value={left}
          onChange={(e) => setView({ left: +e.target.value, size })}
        />
      )}
    </div>
  );
}
