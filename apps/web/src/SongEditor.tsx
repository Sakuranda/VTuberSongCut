import { AudioLines, Music2 } from "lucide-react";
import type { Draft, SongEdits } from "./api";
import { finalDraft, songState, songStatus } from "./recordings";

export function SongEditor({
  draft,
  available,
  disabled,
  edits,
  onChange,
  onIdentify,
}: {
  draft: Draft;
  available: boolean;
  disabled: boolean;
  edits: SongEdits | null;
  onChange: (fields: SongEdits | null) => void;
  onIdentify: () => void;
}) {
  const song = draft.song;
  const status = songState(draft);
  const recognizing = status === "recognizing";
  const candidates = song?.candidates ?? [];
  const { title, artist, lyric } = edits ?? {
    title: song?.title ?? "",
    artist: song?.artist ?? "",
    lyric: song?.lyric ?? "",
  };
  return (
    <fieldset className="song-editor" disabled={disabled}>
      <div className="section-head">
        <h3>
          <Music2 size={16} />
          歌曲信息
          <span data-song={status}>{songStatus[status]}</span>
        </h3>
        {!finalDraft(draft) && (available || recognizing) && (
          <button
            type="button"
            onClick={onIdentify}
            disabled={!draft.has_video || !!edits || recognizing}
          >
            <AudioLines size={15} />
            {recognizing
              ? "识曲中…"
              : status === "pending"
                ? "识别歌曲"
                : "重新识别"}
          </button>
        )}
      </div>
      <div className="hint" role="status">
        {recognizing ? (
          "正在后台识曲，可随时手动填写歌名或调整切点，手填内容优先。"
        ) : (
          <>
            {song?.message && <p>{song.message}</p>}
            {!finalDraft(draft) &&
              (available
                ? "可用本地听写比对歌词，或联网查询音频指纹。"
                : "自动识曲暂不可用，可以手动填写。")}
          </>
        )}
      </div>
      {candidates.length > 0 && (
        <details open={status === "uncertain"} className="song-options">
          <summary>候选歌名（{candidates.length}）</summary>
          {candidates.map((c, i) => (
            <button
              type="button"
              key={i}
              onClick={() =>
                onChange({
                  title: c.title,
                  artist: c.artist,
                  lyric: c.title === title ? lyric : "",
                })
              }
            >
              <span>
                <strong>
                  {[c.title, c.artist].filter(Boolean).join(" · ")}
                </strong>
                <small>
                  {[c.provider, c.evidence].filter(Boolean).join(" · ")}
                </small>
              </span>
              <span>采用</span>
            </button>
          ))}
        </details>
      )}
      <div className="field-row">
        <label className="field">
          原曲歌名
          <input
            placeholder="输入歌名或采用候选"
            maxLength={120}
            value={title}
            onChange={(e) =>
              onChange({
                title: e.target.value,
                artist,
                lyric:
                  song?.title && title === song.title && lyric === song.lyric
                    ? ""
                    : lyric,
              })
            }
          />
        </label>
        <label className="field">
          歌手
          <input
            placeholder="选填"
            maxLength={120}
            value={artist}
            onChange={(e) => onChange({ title, artist: e.target.value, lyric })}
          />
        </label>
      </div>
      <label className="field">
        中文代表歌词
        <input
          placeholder="选填，留空时省略歌词和分隔符"
          maxLength={60}
          value={lyric}
          onChange={(e) => onChange({ title, artist, lyric: e.target.value })}
        />
        {!edits && song?.lyric_source && lyric && (
          <small>歌词来源　{song.lyric_source} · 无热度排名</small>
        )}
      </label>
      {edits && (
        <div className="section-head">
          <p className="hint">
            {title.trim()
              ? "保存稿件时按模板更新标题。本次手填的标题优先。"
              : "请填写歌名，或撤销歌曲修改。"}
          </p>
          <button
            type="button"
            className="text-action"
            onClick={() => onChange(null)}
          >
            撤销歌曲修改
          </button>
        </div>
      )}
    </fieldset>
  );
}
