import { useEffect, useRef, useState } from "react";
import type { ReactNode } from "react";
import {
  ChevronLeft,
  ChevronRight,
  Headphones,
  Keyboard,
  ListMusic,
  Music2,
  Pause,
  Play,
  Plus,
  Scissors,
  Undo2,
} from "lucide-react";
import { api } from "./api";
import type { Clip, Project, SubtitleDefaults } from "./api";
import { resolveSubtitleStyle } from "./recordings";
import {
  DEFAULT_EXPORT_SETTINGS,
  editingFps,
  formatTimecode as fmt,
  newClipId,
  stepFrames,
  trimShortcut,
} from "./editing";
import { ReviewGaps } from "./ReviewGaps";
import { RangeTimeline } from "./RangeTimeline";
import { TimecodeInput } from "./TimecodeInput";
import { Inspector } from "./Inspector";
import type { useRecording } from "./useRecording";

type Props = {
  active: boolean;
  focusClip?: { project: string; id: string };
  project: Project;
  clip?: Clip;
  picker: ReactNode;
  studio: ReturnType<typeof useRecording>;
  defaultPerformer?: string;
  globalSubtitle?: SubtitleDefaults;
  onOpenGlobalSubtitle?: () => void;
  onSelect: (id: string) => void;
  onEdit: (clips: Clip[]) => void;
};
const short = (n: number) => fmt(n).slice(0, -4);

export function RecordingEditor({
  active,
  focusClip,
  project,
  clip,
  picker,
  studio,
  defaultPerformer,
  globalSubtitle,
  onOpenGlobalSubtitle,
  onSelect,
  onEdit,
}: Props) {
  const media = useRef<HTMLVideoElement>(null);
  const endAt = useRef<number | null>(null);
  const [now, setNow] = useState(0);
  const [mediaError, setMediaError] = useState(false);
  const [playing, setPlaying] = useState(false);
  const [audition, setAudition] = useState(false);
  const [draft, setDraft] = useState<[number, number] | null>(null);
  const [removed, setRemoved] = useState<Clip | null>(null);
  const [invalid, setInvalid] = useState<Record<string, boolean>>({});
  const { locked, blocked } = studio;
  const duration = project.duration_ms;
  const fps = editingFps(project.source_fps);
  const clips = project.clips.slice().sort((a, b) => a.start_ms - b.start_ms);
  const lyric = clip?.lyrics.find((l) => l.start_ms <= now && now < l.end_ms);
  const effectiveSub = resolveSubtitleStyle(clip?.subtitle, globalSubtitle);
  const file = project.preview_file || project.source_file;
  const invalidTime = Object.values(invalid).some(Boolean);
  const title = (c: Clip) => c.title || "未命名歌曲";
  const playingTime = () =>
    Math.round((media.current?.currentTime ?? now / 1000) * 1000);
  useEffect(() => {
    studio.setInvalidTime(invalidTime);
  }, [invalidTime, studio.setInvalidTime]);
  useEffect(() => {
    if (!active) media.current?.pause();
  }, [active]);
  useEffect(() => {
    setInvalid({});
    setDraft(null);
  }, [clip?.id]);
  useEffect(() => {
    if (!playing) return;
    let raf = 0;
    const tick = () => {
      if (endAt.current !== null && playingTime() >= endAt.current) {
        seek(endAt.current);
        return;
      }
      raf = requestAnimationFrame(tick);
    };
    raf = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(raf);
  }, [playing]);
  function seek(ms: number) {
    const player = media.current;
    const bounded = Math.round(Math.min(duration, Math.max(0, ms)));
    endAt.current = null;
    if (player) {
      player.pause();
      if (!player.error) player.currentTime = bounded / 1000;
    }
    setNow(bounded);
  }
  useEffect(() => {
    if (focusClip?.project === project.id && clip?.id === focusClip.id)
      seek(clip.start_ms);
  }, [focusClip, file]);
  function play(selected = false) {
    const player = media.current;
    if (!player || mediaError) return;
    if (!player.paused && (!selected || endAt.current !== null)) {
      player.pause();
      endAt.current = null;
      return;
    }
    if (selected && clip) {
      player.currentTime = clip.start_ms / 1000;
      endAt.current = clip.end_ms;
      setAudition(true);
    } else endAt.current = null;
    void player.play().catch((e) => {
      if (e.name !== "AbortError")
        studio.setError("请使用播放器的播放按钮重试。");
    });
  }
  function listenToCue(start: number, end: number) {
    const player = media.current;
    if (!player || mediaError) return;
    player.currentTime = start / 1000;
    endAt.current = end;
    setAudition(true);
    void player.play().catch((e) => {
      if (e.name !== "AbortError") {
        endAt.current = null;
        setAudition(false);
        studio.setError("无法试听，请先确认录播可以正常播放。");
      }
    });
  }
  function choose(id: string) {
    const item = clips.find((c) => c.id === id);
    if (!item) return;
    onSelect(id);
    seek(item.start_ms);
    media.current?.focus({ preventScroll: true });
  }
  function patch(values: Partial<Clip>) {
    if (!clip || locked) return;
    onEdit(
      project.clips.map((c) => (c.id === clip.id ? { ...c, ...values } : c)),
    );
  }
  function add(
    start = Math.min(playingTime(), duration - 1),
    end = Math.min(duration, start + 60000),
  ) {
    if (locked || invalidTime || end <= start) return;
    const item: Clip = {
      id: newClipId(),
      start_ms: start,
      end_ms: end,
      title: "",
      performer: clip?.performer || defaultPerformer || "",
      original_artist: "",
      lyrics: [],
      detection: "manual",
      candidates: [],
      export_settings: {
        ...DEFAULT_EXPORT_SETTINGS,
        video: project.has_video,
        audio: !project.has_video,
      },
      subtitle: {
        enabled: false,
        layout: "single",
        font_size: 42,
        color: "#FFFFFF",
        highlight: "#FFCF70",
        margin_bottom: 48,
      },
    };
    onEdit([...project.clips, item]);
    onSelect(item.id);
    seek(start);
  }
  function boundary(edge: "start_ms" | "end_ms", ms: number) {
    if (!clip) return;
    const next =
      edge === "start_ms"
        ? Math.max(0, Math.min(clip.end_ms - 1, ms))
        : Math.min(duration, Math.max(clip.start_ms + 1, ms));
    patch({ [edge]: next });
  }
  function remove() {
    if (!clip || locked || invalidTime) return;
    const index = clips.findIndex((item) => item.id === clip.id);
    const next = clips[index + 1] ?? clips[index - 1];
    setRemoved(clip);
    onEdit(project.clips.filter((item) => item.id !== clip.id));
    onSelect(next?.id ?? "");
    seek(next?.start_ms ?? clip.start_ms);
    media.current?.focus({ preventScroll: true });
  }
  useEffect(() => {
    function shortcut(e: KeyboardEvent) {
      if (
        !active ||
        e.isComposing ||
        e.defaultPrevented ||
        e.altKey ||
        e.ctrlKey ||
        e.metaKey ||
        document.querySelector("dialog[open]") ||
        (e.target instanceof Element &&
          e.target.closest(
            "input,textarea,select,button,a,summary,[contenteditable=true]",
          ))
      )
        return;
      const key = e.key.toLowerCase();
      if (clip && !locked && !invalidTime && !draft) {
        if (key === "delete" || key === "backspace") {
          e.preventDefault();
          if (!e.repeat) remove();
          return;
        }
        const trim = trimShortcut(key, e.shiftKey, clip, duration);
        if (trim) {
          e.preventDefault();
          boundary(trim.edge, trim.at);
          seek(trim.at);
          return;
        }
        if (key === "arrowup" || key === "arrowdown") {
          e.preventDefault();
          const index = clips.findIndex((item) => item.id === clip.id);
          const next = clips[index + (key === "arrowup" ? -1 : 1)];
          if (next) choose(next.id);
          return;
        }
      }
      if (!["arrowleft", "arrowright", "i", "o", " ", "k", "p"].includes(key))
        return;
      e.preventDefault();
      if (key.startsWith("arrow"))
        seek(
          stepFrames(
            playingTime(),
            key === "arrowleft" ? -1 : 1,
            e.shiftKey ? 10 : 1,
            fps,
          ),
        );
      else if (e.repeat) return;
      else if (key === "i" || key === "o") {
        if (!locked && !invalidTime)
          boundary(key === "i" ? "start_ms" : "end_ms", playingTime());
      } else play(key === "p");
    }
    window.addEventListener("keydown", shortcut, true);
    return () => window.removeEventListener("keydown", shortcut, true);
  });
  return (
    <div className="editor-grid">
      <aside className="cut-library panel">
        {picker}
        <div className="clip-heading section-head">
          <h3>
            <ListMusic size={17} />
            演唱片段 <small>{clips.length}</small>
          </h3>
          <button
            disabled={locked || invalidTime}
            aria-label="在播放位置添加片段"
            title="在播放位置添加片段"
            className="icon-button"
            onClick={() => add()}
          >
            <Plus size={17} />
          </button>
        </div>
        {active && (
          <ReviewGaps
            key={project.detector_model_id + ":" + studio.jobs.find((j) =>
              j.kind === "detect" && j.status === "succeeded")?.id}
            project={project}
            disabled={blocked || invalidTime || studio.dirty || studio.saving}
            canPlay={!mediaError}
            onListen={listenToCue}
            onAdd={add}
          />
        )}
        {removed && (
          <button
            className="text-action undo"
            disabled={locked || invalidTime}
            onClick={() => {
              onEdit([...project.clips, removed]);
              onSelect(removed.id);
              setRemoved(null);
              seek(removed.start_ms);
              media.current?.focus({ preventScroll: true });
            }}
          >
            <Undo2 size={14} />
            撤销移除「{title(removed)}」
          </button>
        )}
        <div className="clip-list">
          {clips.map((c, i) => (
            <button
              className={"clip-row" + (clip?.id === c.id ? " chosen" : "")}
              key={c.id}
              onClick={() => choose(c.id)}
            >
              <span>{String(i + 1).padStart(2, "0")}</span>
              <div title={fmt(c.start_ms) + " – " + fmt(c.end_ms)}>
                <strong>{title(c)}</strong>
                <code>
                  {fmt(c.start_ms).slice(0, -2)} – {fmt(c.end_ms).slice(0, -2)}
                </code>
              </div>
            </button>
          ))}
          {!clips.length && (
            <p className="empty-list">
              检测后，演唱片段会出现在这里。也可以直接拖选波形添加片段。
            </p>
          )}
        </div>
      </aside>
      <section className="cut-center panel">
        <div className="cut-stage">
          <video
            key={file}
            ref={media}
            src={api.media(project)}
            controls
            preload="metadata"
            tabIndex={0}
            onPlay={() => setPlaying(true)}
            onPause={() => {
              setPlaying(false);
              setAudition(false);
              endAt.current = null;
            }}
            onTimeUpdate={(e) =>
              setNow(Math.round(e.currentTarget.currentTime * 1000))
            }
            onError={() => setMediaError(true)}
            onLoadedMetadata={() => setMediaError(false)}
          />
          {!project.has_video && (
            <div className="sound-only">
              <Music2 size={43} />
              音频素材
            </div>
          )}
          {clip?.subtitle.enabled &&
            lyric &&
            now >= clip.start_ms &&
            now < clip.end_ms && (
              <div
                className="lyrics-preview"
                style={{
                  color: effectiveSub.color,
                  fontWeight: effectiveSub.bold ? 700 : 500,
                  fontSize: Math.min(34, Math.max(14, effectiveSub.font_size / 2)),
                  textShadow:
                    effectiveSub.outline > 0
                      ? `0 0 ${Math.max(2, effectiveSub.outline * 2)}px ${effectiveSub.outline_color}, 1px 1px 2px ${effectiveSub.outline_color}`
                      : undefined,
                  left: Math.max(16, effectiveSub.margin_x / 3),
                  right: Math.max(16, effectiveSub.margin_x / 3),
                  ...(effectiveSub.position.startsWith("top_")
                    ? {
                        top: Math.max(18, effectiveSub.margin_bottom / 2),
                        bottom: "auto",
                      }
                    : effectiveSub.position === "middle_center"
                      ? {
                          top: "50%",
                          bottom: "auto",
                          transform: "translateY(-50%)",
                        }
                      : {
                          bottom: Math.max(52, effectiveSub.margin_bottom / 2),
                        }),
                  textAlign: effectiveSub.position.endsWith("_left")
                    ? "left"
                    : effectiveSub.position.endsWith("_right")
                      ? "right"
                      : "center",
                }}
              >
                {lyric.text}
              </div>
            )}
          {mediaError && (
            <div className="media-error">
              <strong>这份录播暂时无法直接播放</strong>
              <p>生成预览副本后即可剪辑，导出仍使用原始素材。</p>
              <button
                className="primary"
                disabled={blocked || !studio.capabilities?.ffmpeg}
                onClick={() => studio.run("preview")}
              >
                {studio.runningJob?.kind === "preview"
                  ? "正在生成预览…"
                  : "生成兼容预览"}
              </button>
            </div>
          )}
        </div>
        <div className="playback">
          <button
            aria-label={playing ? "暂停" : "播放"}
            className="icon-button"
            disabled={mediaError}
            onClick={() => play()}
          >
            {playing ? <Pause size={16} /> : <Play size={16} />}
          </button>
          <code>
            {fmt(now)} <span>/ {short(duration)}</span>
          </code>
          <button disabled={mediaError || !clip} onClick={() => play(true)}>
            <Headphones size={15} />
            {audition ? "停止试听" : "试听片段"}
          </button>
          <button disabled={locked || invalidTime} onClick={() => add()}>
            <Plus size={15} />
            添加片段
          </button>
        </div>
        <RangeTimeline
          now={now}
          duration={duration}
          fps={fps}
          ranges={clips.map((c) => ({ ...c, label: title(c) }))}
          start={draft?.[0] ?? clip?.start_ms ?? 0}
          end={draft?.[1] ?? clip?.end_ms ?? 0}
          waveformUrl={api.waveform(project.id)}
          selectedId={clip?.id}
          disabled={locked || invalidTime}
          onSelect={choose}
          onSeek={seek}
          onRange={(a, b) => {
            setDraft([a, b]);
            media.current?.pause();
          }}
          onCancel={() => setDraft(null)}
          onCommit={(a, b, kind) => {
            setDraft(null);
            if (kind === "draw") add(a, b);
            else patch({ start_ms: a, end_ms: b });
          }}
        />
        {clip && (
          <div className="trim-row">
            {(["start_ms", "end_ms"] as const).map((edge, i) => {
              const text = i ? "出点" : "入点";
              const value = draft?.[i] ?? clip[edge];
              const nudge = (dir: number) => {
                const at = stepFrames(clip[edge], dir, 1, fps);
                boundary(edge, at);
                seek(
                  Math.min(
                    i ? duration : clip.end_ms - 1,
                    Math.max(i ? clip.start_ms + 1 : 0, at),
                  ),
                );
              };
              return (
                <div className="trim-edge" key={clip.id + edge}>
                  <div className="section-head">
                    <label htmlFor={edge}>
                      {text} <kbd>{i ? "O" : "I"}</kbd>
                    </label>
                    <button
                      className="text-action"
                      disabled={locked || invalidTime}
                      onClick={() => boundary(edge, playingTime())}
                    >
                      使用播放位置
                    </button>
                  </div>
                  <div className="edge-input">
                    <button
                      aria-label={text + "前移一帧"}
                      title="前移一帧"
                      disabled={locked || invalidTime}
                      onClick={() => nudge(-1)}
                    >
                      <ChevronLeft size={15} />
                    </button>
                    <TimecodeInput
                      id={edge}
                      value={value}
                      min={i ? clip.start_ms + 1 : 0}
                      max={i ? duration : clip.end_ms - 1}
                      disabled={locked}
                      onChange={(ms) => boundary(edge, ms)}
                      onValidity={(v) =>
                        setInvalid((prev) =>
                          prev[edge] === v ? prev : { ...prev, [edge]: v },
                        )
                      }
                    />
                    <button
                      aria-label={text + "后移一帧"}
                      title="后移一帧"
                      disabled={locked || invalidTime}
                      onClick={() => nudge(1)}
                    >
                      <ChevronRight size={15} />
                    </button>
                    <button
                      aria-label={"跳转到" + text}
                      title={"跳转到" + text}
                      onClick={() => seek(clip[edge])}
                    >
                      <Play size={13} />
                    </button>
                  </div>
                </div>
              );
            })}
          </div>
        )}
        <div className="shortcuts">
          <Keyboard size={16} />
          <span>空格 播放 · P 试听</span>
          <span>← → 逐帧 · Shift 每次 10 帧</span>
          <span>↑ ↓ 切换片段 · Delete 移除</span>
          <span>A / S 移动入点 · D / F 移动出点</span>
          <span>每次前移 / 后移 1 秒 · Shift 每次 5 秒</span>
          <span>
            {project.preview_file ? "兼容预览" : "原始素材"} · {+fps.toFixed(3)}{" "}
            fps
          </span>
        </div>
      </section>
      <aside className="inspector panel">
        {clip ? (
          <Inspector
            key={clip.id}
            clip={clip}
            studio={studio}
            defaultPerformer={defaultPerformer}
            globalSubtitle={globalSubtitle}
            onOpenGlobalSubtitle={onOpenGlobalSubtitle}
            remove={remove}
            updateClip={patch}
            seek={seek}
          />
        ) : (
          <>
            <h3>
              <Scissors size={17} />
              剪辑片段
            </h3>
            <div className="cut-tips">
              <h4>自动找歌</h4>
              <p>
                选择这场直播的主播模型，点击「检测演唱」。已剪好的片段会保留。
              </p>
              <h4>手动选段</h4>
              <p>
                在波形上拖出一段，松开即可添加。也可以先定位，再点「添加片段」。
              </p>
              <h4>调整和导出</h4>
              <p>
                试听选中的片段，用 <kbd>I</kbd> 标记开始、<kbd>O</kbd>{" "}
                标记结束。导出时可勾选多段合并成片。
              </p>
            </div>
          </>
        )}
      </aside>
    </div>
  );
}
