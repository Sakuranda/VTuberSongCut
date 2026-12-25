import { useEffect, useState } from "react";
import {
  Captions,
  DownloadCloud,
  Music2,
  SlidersHorizontal,
  Trash2,
} from "lucide-react";
import { api } from "./api";
import type { Clip, SubtitleDefaults, SubtitlePosition } from "./api";
import { formatTimecode as format } from "./editing";
import {
  DEFAULT_SUBTITLE_STYLE,
  SUBTITLE_LAYOUT_LABELS,
  SUBTITLE_POSITION_LABELS,
  resolveSubtitleStyle,
  subtitleStyleSummary,
} from "./recordings";
import type { useRecording } from "./useRecording";

export function Inspector({
  clip,
  updateClip,
  remove,
  seek,
  studio,
  defaultPerformer,
  globalSubtitle,
  onOpenGlobalSubtitle,
}: {
  clip: Clip;
  updateClip: (values: Partial<Clip>) => void;
  remove: () => void;
  seek: (ms: number) => void;
  studio: ReturnType<typeof useRecording>;
  defaultPerformer?: string;
  globalSubtitle?: SubtitleDefaults;
  onOpenGlobalSubtitle?: () => void;
}) {
  const [lrc, setLrc] = useState("");
  const [offset, setOffset] = useState(0);
  const [lyricsTab, setLyricsTab] = useState(false);
  const [fetchingLrc, setFetchingLrc] = useState(false);
  const { project, blocked, locked: busy, capabilities: caps } = studio;
  useEffect(() => {
    if (!project || !lyricsTab) return;
    const ctrl = new AbortController();
    api
      .clipLrc(project.id, clip.id, ctrl.signal)
      .then((res) => {
        if (!ctrl.signal.aborted && res.lrc) {
          setLrc(res.lrc);
          setOffset(0);
        }
      })
      .catch(() => {});
    return () => ctrl.abort();
  }, [project?.id, clip.id, clip.lyrics.length, lyricsTab]);
  async function fetchOnlineLrc() {
    if (!project || fetchingLrc) return;
    setFetchingLrc(true);
    studio.setError("");
    try {
      const res = await api.fetchClipLrc(
        project.id,
        clip.id,
        clip.title,
        clip.original_artist,
      );
      setLrc(res.lrc);
      setOffset(0);
    } catch (err) {
      studio.setError(
        err instanceof Error ? err.message : "未能在线获取到 LRC 歌词。",
      );
    } finally {
      setFetchingLrc(false);
    }
  }
  const fail = () => studio.setError("读取歌词失败，请选择本地 LRC 文本文件。");
  const importLyrics = () =>
    studio.lyrics(clip, lrc, Math.round(offset * 1000));
  return (
    <>
      <div className="segments">
        <button aria-pressed={!lyricsTab} onClick={() => setLyricsTab(false)}>
          <Music2 size={15} />
          片段信息
        </button>
        <button aria-pressed={lyricsTab} onClick={() => setLyricsTab(true)}>
          <Captions size={16} />
          歌词字幕
        </button>
      </div>
      {!lyricsTab ? (
        <div className="inspector-content">
          <label className="field">
            歌名
            <input
              value={clip.title}
              disabled={busy}
              placeholder="填写歌名"
              onChange={(e) => updateClip({ title: e.target.value })}
            />
          </label>
          <label className="field">
            本场演唱者
            <input
              value={clip.performer}
              disabled={busy}
              placeholder={
                defaultPerformer
                  ? `默认：${defaultPerformer}`
                  : "主播名称"
              }
              onChange={(e) => updateClip({ performer: e.target.value })}
            />
          </label>
          <label className="field">
            原唱
            <input
              value={clip.original_artist}
              disabled={busy}
              placeholder="原唱歌手（选填）"
              onChange={(e) => updateClip({ original_artist: e.target.value })}
            />
          </label>
          <dl>
            <div>
              <dt>来源</dt>
              <dd>{clip.detection === "manual" ? "手动添加" : "演唱检测"}</dd>
            </div>
            <div>
              <dt>时长</dt>
              <dd>{format(clip.end_ms - clip.start_ms)}</dd>
            </div>
            <div>
              <dt>歌词</dt>
              <dd>{clip.lyrics.length} 行</dd>
            </div>
          </dl>
          <button className="danger" disabled={busy} onClick={remove}>
            <Trash2 size={15} />
            移除片段
          </button>
        </div>
      ) : (
        <div className="inspector-content">
          <button
            type="button"
            className="button full"
            disabled={blocked || fetchingLrc || !clip.title.trim()}
            onClick={() => void fetchOnlineLrc()}
          >
            <DownloadCloud size={15} />
            {fetchingLrc ? "在线拉取中…" : "按歌名在线拉取 LRC 歌词"}
          </button>
          <label className="field file-pick">
            导入 .lrc 文件
            <input
              type="file"
              accept=".lrc,text/plain"
              onChange={async (e) => {
                const file = e.target.files?.[0];
                if (file) {
                  try {
                    setLrc(await file.text());
                  } catch {
                    fail();
                  }
                }
                e.target.value = "";
              }}
            />
          </label>
          <label className="field">
            LRC 歌词
            <textarea
              rows={5}
              value={lrc}
              onChange={(e) => setLrc(e.target.value)}
              placeholder={"[00:12.50]第一句歌词\n[00:18.20]第二句歌词"}
            />
          </label>
          <label className="field">
            歌词偏移（秒）
            <input
              type="number"
              step="0.1"
              value={offset}
              onChange={(e) => setOffset(Number(e.target.value))}
            />
            <small>歌词时间相对片段入点，正值延后显示。</small>
          </label>
          <button
            className="button full"
            disabled={blocked || !lrc.trim()}
            onClick={() => void importLyrics()}
          >
            导入歌词到此片段
          </button>
          <div className="section-rule" />
          <label className="toggle-row">
            <span>将字幕嵌入导出视频</span>
            <input
              type="checkbox"
              checked={clip.subtitle.enabled}
              disabled={!!busy || !caps?.subtitle_burn}
              onChange={(e) =>
                updateClip({
                  subtitle: {
                    ...clip.subtitle,
                    enabled: e.target.checked,
                  },
                })
              }
            />
          </label>
          {!caps?.subtitle_burn && (
            <p className="small muted">当前环境尚不支持字幕烧录。</p>
          )}
          <div className="subtitle-global-bar">
            <div>
              <strong>
                {clip.subtitle.customized ? "当前片段样式：" : "全局字幕样式："}
              </strong>
              <span>
                {subtitleStyleSummary(
                  resolveSubtitleStyle(clip.subtitle, globalSubtitle),
                )}
              </span>
            </div>
            {onOpenGlobalSubtitle && (
              <button
                type="button"
                className="button full"
                onClick={onOpenGlobalSubtitle}
              >
                <SlidersHorizontal size={14} />
                调整全局字幕样式（字号 / 位置 / 颜色）
              </button>
            )}
          </div>
          <label className="toggle-row">
            <span>仅此片段单独覆盖样式</span>
            <input
              type="checkbox"
              checked={Boolean(clip.subtitle.customized)}
              disabled={!!busy}
              onChange={(e) => {
                const base = {
                  ...DEFAULT_SUBTITLE_STYLE,
                  ...(globalSubtitle ?? {}),
                };
                updateClip({
                  subtitle: {
                    ...base,
                    ...clip.subtitle,
                    ...(e.target.checked ? base : {}),
                    customized: e.target.checked,
                  },
                });
              }}
            />
          </label>
          {clip.subtitle.customized && (
            <>
              <label className="field">
                字幕样式
                <select
                  value={clip.subtitle.layout}
                  disabled={!!busy}
                  onChange={(e) =>
                    updateClip({
                      subtitle: {
                        ...clip.subtitle,
                        layout: e.target.value as Clip["subtitle"]["layout"],
                      },
                    })
                  }
                >
                  {(
                    Object.entries(SUBTITLE_LAYOUT_LABELS) as [
                      Clip["subtitle"]["layout"],
                      string,
                    ][]
                  ).map(([k, label]) => (
                    <option key={k} value={k}>
                      {label}
                    </option>
                  ))}
                </select>
              </label>
              <label className="field">
                画面位置
                <select
                  value={clip.subtitle.position ?? "bottom_center"}
                  disabled={!!busy}
                  onChange={(e) =>
                    updateClip({
                      subtitle: {
                        ...clip.subtitle,
                        position: e.target.value as SubtitlePosition,
                      },
                    })
                  }
                >
                  {(
                    Object.entries(SUBTITLE_POSITION_LABELS) as [
                      SubtitlePosition,
                      string,
                    ][]
                  ).map(([k, label]) => (
                    <option key={k} value={k}>
                      {label}
                    </option>
                  ))}
                </select>
              </label>
              <div className="field-row">
                <label className="field">
                  字号
                  <input
                    type="number"
                    min={16}
                    max={120}
                    value={clip.subtitle.font_size}
                    disabled={!!busy}
                    onChange={(e) =>
                      updateClip({
                        subtitle: {
                          ...clip.subtitle,
                          font_size: Number(e.target.value),
                        },
                      })
                    }
                  />
                </label>
                <label className="field">
                  上下边距
                  <input
                    type="number"
                    min={0}
                    max={500}
                    value={clip.subtitle.margin_bottom}
                    disabled={!!busy}
                    onChange={(e) =>
                      updateClip({
                        subtitle: {
                          ...clip.subtitle,
                          margin_bottom: Number(e.target.value),
                        },
                      })
                    }
                  />
                </label>
              </div>
              <div className="field-row color-fields">
                <label className="field">
                  文字颜色
                  <input
                    type="color"
                    value={clip.subtitle.color}
                    disabled={!!busy}
                    onChange={(e) =>
                      updateClip({
                        subtitle: {
                          ...clip.subtitle,
                          color: e.target.value,
                        },
                      })
                    }
                  />
                </label>
                <label className="field">
                  高亮颜色
                  <input
                    type="color"
                    value={clip.subtitle.highlight}
                    disabled={!!busy}
                    onChange={(e) =>
                      updateClip({
                        subtitle: {
                          ...clip.subtitle,
                          highlight: e.target.value,
                        },
                      })
                    }
                  />
                </label>
              </div>
            </>
          )}
          <p className="small muted">
            预览显示当前歌词行，最终字幕样式以导出视频为准。
          </p>
          <p className="inspector-note">
            KTV 逐字高亮需要词级时间；普通 LRC 按行显示。
          </p>
          {clip.lyrics.length > 0 && (
            <details className="lyrics-list">
              <summary>已导入 {clip.lyrics.length} 行歌词</summary>
              {clip.lyrics.map((l, i) => (
                <button key={i} onClick={() => seek(l.start_ms)}>
                  <code>{format(l.start_ms).slice(0, -4)}</code>
                  {l.text}
                </button>
              ))}
            </details>
          )}
        </div>
      )}
    </>
  );
}
