import {
  useEffect,
  useMemo,
  useState,
  useImperativeHandle,
  type RefObject,
} from "react";
import { Captions, DownloadCloud, Film, SlidersHorizontal } from "lucide-react";
import { api } from "./api";
import type { Clip, Draft, Project, SubtitleDefaults } from "./api";
import { SubtitleStyleEditor } from "./SubtitleStyleEditor";
import { errorText } from "./RecordingLibrary";
import {
  DEFAULT_SUBTITLE_STYLE,
  resolveSubtitleStyle,
  subtitleStyleSummary,
} from "./recordings";

function extractSampleLines(lrc: string): [string, string] | undefined {
  const lines = lrc
    .split(/\r?\n/)
    .map((row) => row.replace(/\[\d+:\d{2}(?:[.:]\d{1,3})?\]/g, "").trim())
    .filter((row) => row && !row.startsWith("["));
  if (!lines.length) return undefined;
  return [lines[0], lines[1] || lines[0]];
}

export function SubtitleReview({
  onDirty,
  saveRef,
  onSaved,
  allowRender,
  project,
  clip,
  draft,
  globalSubtitle,
  disabled,
  onGlobalSaved,
  onApplyAndRender,
}: {
  project: Project | null;
  onDirty: (value: boolean) => void;
  saveRef: RefObject<
    ((project: Project) => Promise<Project | undefined>) | null
  >;
  onSaved: (value: Project) => void;
  allowRender: boolean;
  clip: Clip | undefined;
  draft: Draft;
  globalSubtitle?: SubtitleDefaults;
  disabled: boolean;
  onGlobalSaved?: () => void;
  onApplyAndRender: (updatedProject: Project) => Promise<void>;
}) {
  const [lrc, setLrc] = useState("");
  const [offsetSec, setOffsetSec] = useState(0);
  const [enabled, setEnabled] = useState(false);
  const [customized, setCustomized] = useState(false);
  const [globalStyle, setGlobalStyle] = useState<SubtitleDefaults>(() => ({
    ...DEFAULT_SUBTITLE_STYLE,
    ...(globalSubtitle ?? {}),
  }));
  const [customStyle, setCustomStyle] = useState<SubtitleDefaults>(() =>
    resolveSubtitleStyle(clip?.subtitle, globalSubtitle),
  );
  const [editingGlobal, setEditingGlobal] = useState(false);
  const [globalDirty, setGlobalDirty] = useState(false);
  const [loading, setLoading] = useState(false);
  const [fetching, setFetching] = useState(false);
  const [saving, setSaving] = useState(false);
  const [notice, setNotice] = useState("");
  const [error, setError] = useState("");
  const [dirty, setDirty] = useState(false);
  useEffect(
    () => onDirty(dirty || globalDirty || saving || fetching),
    [onDirty, dirty, globalDirty, saving, fetching],
  );
  useImperativeHandle(
    saveRef,
    () => (current) => saveSubtitles(false, current),
  );

  useEffect(() => {
    if (globalSubtitle && !globalDirty) {
      setGlobalStyle({ ...DEFAULT_SUBTITLE_STYLE, ...globalSubtitle });
    }
  }, [globalSubtitle, globalDirty]);

  useEffect(() => {
    if (!project || !clip || dirty || globalDirty || fetching || saving) {
      setLoading(false);
      return;
    }
    const ctrl = new AbortController();
    setLoading(true);
    setError("");
    api
      .clipLrc(project.id, clip.id, ctrl.signal)
      .then((res) => {
        if (ctrl.signal.aborted) return;
        const nextGlobal = {
          ...DEFAULT_SUBTITLE_STYLE,
          ...(globalSubtitle ?? {}),
          ...(res.global_subtitle ?? {}),
        };
        setGlobalStyle(nextGlobal);
        setGlobalDirty(false);
        setLrc(res.lrc);
        setOffsetSec(0);
        setEnabled(res.subtitle.enabled);
        setCustomized(Boolean(res.subtitle.customized));
        setCustomStyle(resolveSubtitleStyle(res.subtitle, nextGlobal));
        setDirty(false);
      })
      .catch((err) => {
        if (!ctrl.signal.aborted) setError(errorText(err));
      })
      .finally(() => {
        if (!ctrl.signal.aborted) setLoading(false);
      });
    return () => ctrl.abort();
  }, [
    project?.id,
    project?.revision,
    clip?.id,
    dirty,
    globalDirty,
    fetching,
    saving,
  ]);

  const songTitle = (draft.song?.title || clip?.title || "").trim();
  const songArtist = (draft.song?.artist || clip?.original_artist || "").trim();
  const sampleLines = useMemo(() => extractSampleLines(lrc), [lrc]);
  const activeStyle = customized ? customStyle : globalStyle;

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
        `已从 ${res.source} 拉取时间轴歌词草稿，请核对下方歌词与时间偏移后点「保存字幕并重压 MP4 预览」。`,
      );
    } catch (err) {
      setError(errorText(err));
    } finally {
      setFetching(false);
    }
  }

  async function saveGlobalOnly() {
    if (saving || fetching) return;
    setSaving(true);
    setError("");
    setNotice("");
    try {
      const saved = await api.saveSubtitleDefaults(globalStyle);
      setGlobalStyle(saved);
      setGlobalDirty(false);
      setEditingGlobal(false);
      onGlobalSaved?.();
      setNotice(
        enabled
          ? "全局字幕样式已保存。请点击下方「保存字幕并重压 MP4 预览」将最新样式压入当前成片。"
          : "全局字幕样式已保存，所有开启硬字幕的 MP4 将默认使用此设计。",
      );
    } catch (err) {
      setError(errorText(err));
    } finally {
      setSaving(false);
    }
  }

  async function saveSubtitles(renderNow: boolean, current = project) {
    if (!current || !clip || saving || fetching) return;
    setSaving(true);
    setError("");
    setNotice("");
    try {
      let latestGlobal = globalStyle;
      if (globalDirty) {
        latestGlobal = await api.saveSubtitleDefaults(globalStyle);
        setGlobalStyle(latestGlobal);
        setGlobalDirty(false);
        setEditingGlobal(false);
        onGlobalSaved?.();
      }
      const chosen = customized ? customStyle : latestGlobal;
      const updated = await api.saveClipSubtitles(current, clip.id, {
        lrc,
        offset_ms: Math.round(offsetSec * 1000),
        enabled,
        customized,
        ...chosen,
      });
      setOffsetSec(0);
      setDirty(false);
      onSaved(updated);
      if (renderNow) {
        await onApplyAndRender(updated);
        setNotice(
          "已提交重压带字幕成片，完成后可在左侧播放器直接预览画面字幕。",
        );
      } else {
        setNotice("字幕配置已保存，投稿前请重新导出 MP4 以压入画面。");
      }
      return updated;
    } catch (err) {
      setError(errorText(err));
    } finally {
      setSaving(false);
    }
  }

  const burned = Boolean(draft.subtitle_enabled);
  const burnedLines = draft.subtitle_lines ?? 0;
  const staleStyle = Boolean(draft.subtitle_stale);
  const busy = disabled || loading || fetching || saving || !project || !clip;
  const badgeState =
    dirty || globalDirty || staleStyle
      ? "uncertain"
      : burned
        ? "matched"
        : "pending";
  const badgeLabel =
    dirty || globalDirty
      ? "待保存并重压"
      : staleStyle
        ? "全局样式已更新 · 待重压"
        : burned
          ? `已压入视频（${burnedLines} 行）`
          : "未嵌入硬字幕";

  return (
    <details className="song-editor subtitle-review" open>
      <summary className="section-head">
        <strong>
          <Captions size={15} />
          视频内嵌歌词字幕 · 人工复核
        </strong>
        <span data-song={badgeState}>{badgeLabel}</span>
      </summary>
      <p className="hint">
        标题中的「代表歌词」不会自动烧录进视频。如需在画面压制硬字幕，可在此拉取或导入
        LRC 时间轴歌词，人工校对错字与时间偏移后重压成片并在左侧播放器复核。
      </p>
      <div className="subtitle-global-bar">
        <div>
          <strong>
            {customized ? "当前片段单独样式：" : "当前使用全局字幕样式："}
          </strong>
          <span>{subtitleStyleSummary(activeStyle)}</span>
        </div>
        <button
          type="button"
          className="text-action"
          disabled={busy}
          onClick={() => setEditingGlobal((v) => !v)}
        >
          <SlidersHorizontal size={14} />
          {editingGlobal ? "收起全局样式设计" : "调整全局字幕样式"}
        </button>
      </div>
      {editingGlobal && (
        <div className="subtitle-global-panel">
          <div className="section-head">
            <strong>全局字幕样式（作用于所有未单独覆盖的 MP4）</strong>
            {globalDirty && (
              <button
                type="button"
                disabled={busy}
                onClick={() => void saveGlobalOnly()}
              >
                仅保存全局样式
              </button>
            )}
          </div>
          <SubtitleStyleEditor
            value={globalStyle}
            disabled={busy}
            sampleLines={sampleLines}
            onChange={(next) => {
              setGlobalStyle(next);
              setGlobalDirty(true);
            }}
          />
        </div>
      )}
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
          <small>
            相对片段开头：正数延后，负数提前（如从副歌切入可填负数）
          </small>
        </label>
      </div>
      <label className="publish-check">
        <input
          type="checkbox"
          checked={customized}
          disabled={busy}
          onChange={(e) => {
            const next = e.target.checked;
            setCustomized(next);
            if (next) setCustomStyle({ ...globalStyle });
            setDirty(true);
          }}
        />
        仅对当前稿件单独微调样式（不勾选则始终跟随全局字幕样式）
      </label>
      {customized && (
        <SubtitleStyleEditor
          value={customStyle}
          disabled={busy}
          sampleLines={sampleLines}
          onChange={(next) => {
            setCustomStyle(next);
            setDirty(true);
          }}
        />
      )}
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
        {!allowRender && (
          <p className="hint">请先保存稿件的其他修改，再单独重压成片。</p>
        )}
        <button
          type="button"
          className="primary"
          disabled={
            busy ||
            !allowRender ||
            (!dirty && !globalDirty && !staleStyle && enabled === burned)
          }
          onClick={() => void saveSubtitles(true)}
        >
          <Film size={15} />
          {saving
            ? "保存并重压中…"
            : staleStyle && !dirty && !globalDirty
              ? "按最新全局样式重压 MP4 预览"
              : "保存字幕并重压 MP4 预览"}
        </button>
      </div>
    </details>
  );
}
