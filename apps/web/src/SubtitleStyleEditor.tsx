import { useState } from "react";
import type { CSSProperties } from "react";
import { RotateCcw, SlidersHorizontal } from "lucide-react";
import { api } from "./api";
import type { SubtitleDefaults, SubtitlePosition } from "./api";
import { Modal } from "./Output";
import { errorText } from "./RecordingLibrary";
import {
  DEFAULT_SUBTITLE_STYLE,
  SUBTITLE_LAYOUT_LABELS,
  SUBTITLE_POSITION_LABELS,
} from "./recordings";

function textOutlineShadow(style: SubtitleDefaults): string {
  const parts: string[] = [];
  if (style.outline > 0) {
    const px = Math.max(1, Math.round(style.outline * 0.75));
    const col = style.outline_color;
    for (const [dx, dy] of [
      [-px, -px],
      [0, -px],
      [px, -px],
      [-px, 0],
      [px, 0],
      [-px, px],
      [0, px],
      [px, px],
    ]) {
      parts.push(`${dx}px ${dy}px 0 ${col}`);
    }
  }
  if (style.shadow > 0) {
    const s = Math.max(1, Math.round(style.shadow));
    parts.push(`${s}px ${s}px ${s * 2}px rgba(0, 0, 0, 0.72)`);
  }
  return parts.join(", ") || "none";
}

function singleBoxPlacement(style: SubtitleDefaults): CSSProperties {
  const vPct = `${(style.margin_bottom / 1080) * 100}%`;
  const hPct = `${(style.margin_x / 1920) * 100}%`;
  const base: CSSProperties = {
    position: "absolute",
    left: hPct,
    right: hPct,
  };
  switch (style.position) {
    case "bottom_left":
      return { ...base, bottom: vPct, textAlign: "left" };
    case "bottom_right":
      return { ...base, bottom: vPct, textAlign: "right" };
    case "top_left":
      return { ...base, top: vPct, textAlign: "left" };
    case "top_center":
      return { ...base, top: vPct, textAlign: "center" };
    case "top_right":
      return { ...base, top: vPct, textAlign: "right" };
    case "middle_center":
      return {
        ...base,
        top: "50%",
        transform: "translateY(-50%)",
        textAlign: "center",
      };
    case "bottom_center":
    default:
      return { ...base, bottom: vPct, textAlign: "center" };
  }
}

export function SubtitleStylePreview({
  value,
  samplePrimary = "想和你住在一个房间 做你的猫",
  sampleSecondary = "慵懒过完整个夏天 做你的猫",
}: {
  value: SubtitleDefaults;
  samplePrimary?: string;
  sampleSecondary?: string;
}) {
  const fontCqw = `${(value.font_size / 19.2).toFixed(3)}cqw`;
  const commonText: CSSProperties = {
    fontSize: fontCqw,
    fontWeight: value.bold ? 700 : 500,
    color: value.color,
    textShadow: textOutlineShadow(value),
    lineHeight: 1.35,
    letterSpacing: "0.01em",
  };
  const hPct = `${(Math.min(860, value.margin_x) / 1920) * 100}%`;
  const vPct = `${(value.margin_bottom / 1080) * 100}%`;
  const stepPct = `${((value.font_size * 1.5) / 1080) * 100}%`;

  return (
    <div
      className="subtitle-preview-stage"
      aria-label="16:9 字幕画面实时预览"
    >
      <span className="subtitle-preview-badge">1920×1080 比例实时预览</span>
      {value.layout === "ktv" ? (
        <>
          <div
            style={{
              ...commonText,
              position: "absolute",
              left: hPct,
              ...(value.position.startsWith("top_")
                ? { top: vPct }
                : value.position === "middle_center"
                  ? { top: `calc(50% - ${stepPct})`, transform: "translateY(-50%)" }
                  : { bottom: `calc(${vPct} + ${stepPct})` }),
              textAlign: "left",
            }}
          >
            <span style={{ color: value.highlight }}>
              {samplePrimary.slice(0, Math.max(2, Math.ceil(samplePrimary.length / 2)))}
            </span>
            <span>
              {samplePrimary.slice(Math.max(2, Math.ceil(samplePrimary.length / 2)))}
            </span>
          </div>
          <div
            style={{
              ...commonText,
              position: "absolute",
              right: hPct,
              opacity: 0.62,
              ...(value.position.startsWith("top_")
                ? { top: `calc(${vPct} + ${stepPct})` }
                : value.position === "middle_center"
                  ? { top: `calc(50% + ${stepPct})`, transform: "translateY(-50%)" }
                  : { bottom: vPct }),
              textAlign: "right",
            }}
          >
            {sampleSecondary}
          </div>
        </>
      ) : (
        <div style={{ ...commonText, ...singleBoxPlacement(value) }}>
          <div>{samplePrimary}</div>
          {value.layout === "double" && (
            <div style={{ opacity: 0.56 }}>{sampleSecondary}</div>
          )}
        </div>
      )}
    </div>
  );
}

export function SubtitleStyleEditor({
  value,
  onChange,
  disabled = false,
  sampleLines,
}: {
  value: SubtitleDefaults;
  onChange: (next: SubtitleDefaults) => void;
  disabled?: boolean;
  sampleLines?: [string, string];
}) {
  function patch(partial: Partial<SubtitleDefaults>) {
    onChange({ ...value, ...partial });
  }
  const clamp = (n: number, min: number, max: number, fallback: number) =>
    Number.isFinite(n) ? Math.min(max, Math.max(min, Math.round(n))) : fallback;

  return (
    <div className="subtitle-style-editor">
      <SubtitleStylePreview
        value={value}
        samplePrimary={sampleLines?.[0] || "想和你住在一个房间 做你的猫"}
        sampleSecondary={sampleLines?.[1] || "慵懒过完整个夏天 做你的猫"}
      />
      <div className="field-row">
        <label className="field">
          字幕样式
          <select
            value={value.layout}
            disabled={disabled}
            onChange={(e) =>
              patch({ layout: e.target.value as SubtitleDefaults["layout"] })
            }
          >
            {(
              Object.entries(SUBTITLE_LAYOUT_LABELS) as [
                SubtitleDefaults["layout"],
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
            value={value.position}
            disabled={disabled}
            onChange={(e) =>
              patch({ position: e.target.value as SubtitlePosition })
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
        <label className="field">
          字体大小（16–120）
          <input
            type="number"
            min={16}
            max={120}
            value={value.font_size}
            disabled={disabled}
            onChange={(e) =>
              patch({
                font_size: clamp(Number(e.target.value), 16, 120, 52),
              })
            }
          />
        </label>
      </div>
      <div className="field-row">
        <label className="field">
          上下边距（0–500 px）
          <input
            type="number"
            min={0}
            max={500}
            value={value.margin_bottom}
            disabled={disabled}
            onChange={(e) =>
              patch({
                margin_bottom: clamp(Number(e.target.value), 0, 500, 64),
              })
            }
          />
        </label>
        <label className="field">
          左右边距（0–600 px）
          <input
            type="number"
            min={0}
            max={600}
            value={value.margin_x}
            disabled={disabled}
            onChange={(e) =>
              patch({
                margin_x: clamp(Number(e.target.value), 0, 600, 120),
              })
            }
          />
        </label>
        <label className="field">
          描边粗细（0–8）
          <input
            type="number"
            min={0}
            max={8}
            value={value.outline}
            disabled={disabled}
            onChange={(e) =>
              patch({ outline: clamp(Number(e.target.value), 0, 8, 2) })
            }
          />
        </label>
        <label className="field">
          阴影深度（0–6）
          <input
            type="number"
            min={0}
            max={6}
            value={value.shadow}
            disabled={disabled}
            onChange={(e) =>
              patch({ shadow: clamp(Number(e.target.value), 0, 6, 1) })
            }
          />
        </label>
      </div>
      <div className="field-row subtitle-color-bar">
        <label className="field">
          文字颜色
          <input
            type="color"
            value={value.color}
            disabled={disabled}
            onChange={(e) => patch({ color: e.target.value })}
          />
        </label>
        <label className="field">
          高亮颜色
          <input
            type="color"
            value={value.highlight}
            disabled={disabled}
            onChange={(e) => patch({ highlight: e.target.value })}
          />
        </label>
        <label className="field">
          描边颜色
          <input
            type="color"
            value={value.outline_color}
            disabled={disabled}
            onChange={(e) => patch({ outline_color: e.target.value })}
          />
        </label>
        <label className="publish-check">
          <input
            type="checkbox"
            checked={value.bold}
            disabled={disabled}
            onChange={(e) => patch({ bold: e.target.checked })}
          />
          粗体字
        </label>
        <button
          type="button"
          className="text-action"
          disabled={disabled}
          onClick={() => onChange({ ...DEFAULT_SUBTITLE_STYLE })}
        >
          <RotateCcw size={13} />
          恢复默认样式
        </button>
      </div>
    </div>
  );
}

export function GlobalSubtitleModal({
  initial,
  onSaved,
  onClose,
}: {
  initial: SubtitleDefaults;
  onSaved: (saved: SubtitleDefaults) => void;
  onClose: () => void;
}) {
  const [style, setStyle] = useState<SubtitleDefaults>(initial);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");

  async function save() {
    if (saving) return;
    setSaving(true);
    setError("");
    try {
      const saved = await api.saveSubtitleDefaults(style);
      onSaved(saved);
      onClose();
    } catch (err) {
      setError(errorText(err));
    } finally {
      setSaving(false);
    }
  }

  return (
    <Modal title="全局视频歌词字幕样式" onClose={() => !saving && onClose()}>
      <div className="dialog-body publish-settings">
        <p className="hint">
          <SlidersHorizontal size={14} style={{ verticalAlign: "-2px", marginRight: 5 }} />
          此处调整的样式、字体大小、位置、边距和描边将作为<strong>全局默认设计</strong>应用于所有导出或重压带歌词的
          MP4 视频（单个片段若未开启「单独覆盖样式」，都会自动跟随此处设置）。
        </p>
        <SubtitleStyleEditor
          value={style}
          onChange={setStyle}
          disabled={saving}
        />
      </div>
      <footer>
        <span role="alert" className="publish-error">
          {error}
        </span>
        <button disabled={saving} onClick={onClose}>
          取消
        </button>
        <button
          className="primary"
          disabled={saving}
          onClick={() => void save()}
        >
          {saving ? "保存中…" : "保存全局字幕样式"}
        </button>
      </footer>
    </Modal>
  );
}
