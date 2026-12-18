import { useEffect, useState } from "react";
import { Captions, DownloadCloud, Film } from "lucide-react";
import { api } from "./api";
import type { Clip, Draft, Project, Subtitle } from "./api";
import { errorText } from "./RecordingLibrary";

export function SubtitleReview({
  project,
  clip,
  draft,
  disabled,
  onApplyAndRender,
}: {
  project: Project | null;
  clip: Clip | undefined;
  draft: Draft;
  disabled: boolean;
  onApplyAndRender: (updatedProject: Project) => Promise<void>;
}) {
  const [lrc, setLrc] = useState("");
  const [offsetSec, setOffsetSec] = useState(0);
  const [enabled, setEnabled] = useState(false);
  const [layout, setLayout] = useState<Subtitle["layout"]>("single");
  const [fontSize, setFontSize] = useState(52);
  const [marginBottom, setMarginBottom] = useState(64);
  const [loading, setLoading] = useState(false);
  const [fetching, setFetching] = useState(false);
  const [saving, setSaving] = useState(false);
  const [notice, setNotice] = useState("");
  const [error, setError] = useState("");
  const [dirty, setDirty] = useState(false);

  useEffect(() => {
    if (!project || !clip) return;
    const ctrl = new AbortController();
    setLoading(true);
    setError("");
    api
      .clipLrc(project.id, clip.id, ctrl.signal)
      .then((res) => {
        if (ctrl.signal.aborted) return;
        setLrc(res.lrc);
        setOffsetSec(0);
        setEnabled(res.subtitle.enabled);
        setLayout(res.subtitle.layout);
        setFontSize(res.subtitle.font_size);
        setMarginBottom(res.subtitle.margin_bottom);
        setDirty(false);
      })
      .catch((err) => {
        if (!ctrl.signal.aborted) setError(errorText(err));
      })
      .finally(() => {
        if (!ctrl.signal.aborted) setLoading(false);
      });
    return () => ctrl.abort();
  }, [project?.id, project?.revision, clip?.id]);

  const songTitle = (draft.song?.title || clip?.title || "").trim();
  const songArtist = (draft.song?.artist || clip?.original_artist || "").trim();

  async function fetchOnlineLrc() {
    if (!project || !clip || fetching || saving) return;
    setFetching(true);
    setError("");
    setNotice("");
    try {
      const res = await api.fetchClipLrc(
        project.id,
        clip.id,
        songTitle,
        songArtist,
      );
      setLrc(res.lrc);
      setOffsetSec(0);
      setEnabled(true);
      setDirty(true);
      setNotice(
        `已从 ${res.source} 拉取时间轴歌词草稿，请核对下方歌词与时间偏移后点「保存字幕并重压成片预览」。`,
      );
    } catch (err) {
      setError(errorText(err));
    } finally {
      setFetching(false);
    }
  }

  async function saveSubtitles(renderNow: boolean) {
    if (!project || !clip || saving || fetching) return;
    setSaving(true);
    setError("");
    setNotice("");
    try {
      const updated = await api.saveClipSubtitles(project.id ? project : project, clip.id, {
        lrc,
        offset_ms: Math.round(offsetSec * 1000),
        enabled,
        layout,
        font_size: fontSize,
        margin_bottom: marginBottom,
        color: clip.subtitle.color || "#FFFFFF",
        highlight: clip.subtitle.highlight || "#FFE066",
      });
      setOffsetSec(0);
      setDirty(false);
      if (renderNow) {
        await onApplyAndRender(updated);
        setNotice("已提交重压带字幕成片，完成后可在左侧播放器直接预览画面字幕。");
      } else {
        setNotice("字幕配置已保存，投稿前请重新导出 MP4 以压入画面。");
      }
    } catch (err) {
      setError(errorText(err));
    } finally {
      setSaving(false);
    }
  }

  const burned = Boolean(draft.subtitle_enabled);
  const burnedLines = draft.subtitle_lines ?? 0;
  const busy = disabled || loading || fetching || saving || !project || !clip;

  return (
    <details
      className="song-editor subtitle-review"
      open={burned || Boolean(clip?.subtitle.enabled) || Boolean(clip?.lyrics.length)}
    >
      <summary className="section-head">
        <strong>
          <Captions size={15} />
          视频内嵌歌词字幕 · 人工复核
        </strong>
        <span data-song={dirty ? "uncertain" : burned ? "matched" : "pending"}>
          {dirty
            ? "待保存并重压"
            : burned
              ? `已压入视频（${burnedLines} 行）`
              : "未嵌入硬字幕"}
        </span>
      </summary>
      <p className="hint">
        标题中的「代表歌词」不会自动烧录进视频。如需在画面底部压制硬字幕，可在此在线拉取或导入
        LRC 时间轴歌词，人工校对错别字与时间偏移后重压成片并在左侧播放器复核。
      </p>
      <div className="nas-actions">
        <button
          type="button"
          disabled={busy || !songTitle}
          onClick={() => void fetchOnlineLrc()}
        >
          <DownloadCloud size={15} />
          {fetching ? "拉取中…" : "按歌名在线拉取 LRC"}
        </button>
        <label className="file-btn">
          导入本地 .lrc
          <input
            type="file"
            accept=".lrc,text/plain"
            hidden
            disabled={busy}
            onChange={async (e) => {
              const file = e.target.files?.[0];
              e.target.value = "";
              if (!file) return;
              try {
                setLrc(await file.text());
                setOffsetSec(0);
                setEnabled(true);
                setDirty(true);
                setNotice("已载入本地 LRC 文件，请核对内容后保存并重压成片。");
              } catch {
                setError("无法读取该 LRC 文件，请检查文本编码。");
              }
            }}
          />
        </label>
      </div>
      <label className="field">
        LRC 时间轴歌词（可直接逐行修改错字、增删行或调整 [分:秒.毫秒]）
        <textarea
          rows={5}
          value={lrc}
          disabled={busy}
          placeholder={"[00:05.20]第一句歌词\n[00:10.80]第二句歌词"}
          onChange={(e) => {
            setLrc(e.target.value);
            setDirty(true);
          }}
        />
      </label>
      <div className="field-row">
        <label className="field">
          整体时间偏移（秒）
          <input
            type="number"
            step="0.1"
            value={offsetSec}
            disabled={busy}
            onChange={(e) => {
              setOffsetSec(Number(e.target.value));
              setDirty(true);
            }}
          />
          <small>相对片段开头：正数延后，负数提前（如从副歌切入可填负数）</small>
        </label>
        <label className="field">
          字幕样式
          <select
            value={layout}
            disabled={busy}
            onChange={(e) => {
              setLayout(e.target.value as Subtitle["layout"]);
              setDirty(true);
            }}
          >
            <option value="single">单行字幕</option>
            <option value="double">双行预告字幕</option>
            <option value="ktv">左右双行（KTV）</option>
          </select>
        </label>
        <label className="field">
          字号
          <input
            type="number"
            min={16}
            max={100}
            value={fontSize}
            disabled={busy}
            onChange={(e) => {
              setFontSize(Number(e.target.value));
              setDirty(true);
            }}
          />
        </label>
      </div>
      <label className="publish-check">
        <input
          type="checkbox"
          checked={enabled}
          disabled={busy}
          onChange={(e) => {
            setEnabled(e.target.checked);
            setDirty(true);
          }}
        />
        将以上校对后的歌词硬字幕烧录进投稿 MP4 视频
      </label>
      {notice && <p className="hint">{notice}</p>}
      {error && (
        <p className="publish-error" role="alert">
          {error}
        </p>
      )}
      <div className="nas-actions">
        <button
          type="button"
          className="primary"
          disabled={busy || (!dirty && enabled === burned)}
          onClick={() => void saveSubtitles(true)}
        >
          <Film size={15} />
          {saving ? "保存并重压中…" : "保存字幕并重压 MP4 预览"}
        </button>
      </div>
    </details>
  );
}
