import { useState, useEffect } from "react";
import { Camera, Check, Sparkles, UserRound } from "lucide-react";
import { api, type Draft, type Publishing, type PresetImageItem } from "./api";
import { finalDraft, matchCharacterForSource } from "./recordings";
import { CoverCharacterPresetFields } from "./PublishDialog";
import { errorText } from "./RecordingLibrary";

export function useCoverEditor(initial: Draft, data: Publishing) {
  const [coverFeedback, setCoverFeedback] = useState(
    initial.cover_feedback ?? "",
  );
  const draftChar = initial.character_id
    ? data.characters?.find((profile) => profile.id === initial.character_id)
    : matchCharacterForSource(initial.source_name, data.characters ?? []);
  const draftCharId = initial.character_id || draftChar?.id || "";
  const draftCharName = draftChar?.name ?? initial.character_name ?? "";
  const effectivePrePrompt =
    (draftChar ? draftChar.cover_pre_prompt : data.settings.cover_pre_prompt) ??
    "";
  const effectivePresetImgs =
    (draftChar ? draftChar.preset_images : data.preset_images) ?? [];

  const [prePromptDraft, setPrePromptDraft] = useState(effectivePrePrompt);
  const [prePromptDirty, setPrePromptDirty] = useState(false);
  const [savingPrePrompt, setSavingPrePrompt] = useState(false);
  const [prePromptNotice, setPrePromptNotice] = useState("");
  const [presetImgs, setPresetImgs] =
    useState<PresetImageItem[]>(effectivePresetImgs);
  useEffect(() => {
    if (!prePromptDirty) {
      setPrePromptDraft(effectivePrePrompt);
    }
  }, [effectivePrePrompt]);
  useEffect(() => {
    setPresetImgs(effectivePresetImgs);
  }, [draftCharId, data.characters, data.preset_images]);

  const [feedbackDirty, setFeedbackDirty] = useState(false);
  async function savePrompt() {
    if (!prePromptDirty) return;
    const saved = await api.saveCoverPreset(prePromptDraft, draftCharId);
    setPrePromptDraft(saved.cover_pre_prompt);
    setPrePromptDirty(false);
  }
  return {
    savePrompt,
    coverFeedback,
    setCoverFeedback,
    draftCharId,
    draftCharName,
    effectivePrePrompt,
    prePromptDraft,
    setPrePromptDraft,
    prePromptDirty,
    setPrePromptDirty,
    savingPrePrompt,
    setSavingPrePrompt,
    prePromptNotice,
    setPrePromptNotice,
    presetImgs,
    setPresetImgs,
    feedbackDirty,
    setFeedbackDirty,
  };
}
export type CoverAction =
  | "cover"
  | "frame"
  | "cover-approve"
  | "cover-antigravity"
  | "cover-codex";
export function CoverReview({
  editor,
  hidden,
  draft,
  data,
  act,
  readOnly,
  canCover,
  refresh,
  setError,
}: {
  editor: ReturnType<typeof useCoverEditor>;
  hidden: boolean;
  draft: Draft;
  data: Publishing;
  act: (action: CoverAction) => Promise<void>;
  readOnly: boolean;
  canCover: boolean;
  refresh: () => void;
  setError: (message: string) => void;
}) {
  const {
    coverFeedback,
    setCoverFeedback,
    draftCharId,
    draftCharName,
    effectivePrePrompt,
    prePromptDraft,
    setPrePromptDraft,
    prePromptDirty,
    setPrePromptDirty,
    savingPrePrompt,
    setSavingPrePrompt,
    prePromptNotice,
    setPrePromptNotice,
    presetImgs,
    setPresetImgs,
    setFeedbackDirty,
  } = editor;
  return (
    <div hidden={hidden} className="publish-cover">
      <div className="section-head">
        <h3>投稿封面</h3>
        {draft.has_cover && (
          <span
            data-song={draft.cover_review_required ? "uncertain" : "matched"}
          >
            {draft.cover_review_required ? "待人工确认" : "封面已确认"}
          </span>
        )}
      </div>
      {draft.has_cover ? (
        <a
          href={api.draftAsset(draft, "cover")}
          target="_blank"
          rel="noreferrer"
        >
          <img alt="投稿封面预览" src={api.draftAsset(draft, "cover")} />
        </a>
      ) : (
        <div className="publish-poster">
          {draft.status === "covering" ? "正在生成封面…" : "尚未选择封面"}
        </div>
      )}
      {(data.codex || data.antigravity) && !finalDraft(draft) && (
        <>
          <details
            className="song-editor subtitle-review"
            open={!effectivePrePrompt.trim() && presetImgs.length === 0}
          >
            <summary className="section-head">
              <strong>
                <UserRound size={15} />
                {draftCharName
                  ? `${draftCharName} · 主人物 & 封面前置预提示词`
                  : "主人物 & 封面前置预提示词"}
              </strong>
              <span
                data-song={
                  prePromptDirty
                    ? "uncertain"
                    : prePromptDraft.trim() || presetImgs.length > 0
                      ? "matched"
                      : "pending"
                }
              >
                {prePromptDirty
                  ? "文字待保存"
                  : prePromptDraft.trim() && presetImgs.length > 0
                    ? `已生效（含 ${presetImgs.length} 张图）`
                    : prePromptDraft.trim() || presetImgs.length > 0
                      ? "已生效"
                      : "点此配置该人物立绘与提示词"}
              </span>
            </summary>
            <CoverCharacterPresetFields
              characterId={draftCharId}
              characterName={draftCharName}
              prePrompt={prePromptDraft}
              onPrePromptChange={(next) => {
                setPrePromptDraft(next);
                setPrePromptDirty(true);
                setPrePromptNotice("");
              }}
              images={presetImgs}
              disabled={readOnly || savingPrePrompt}
              onImagesChanged={(info) => {
                setPresetImgs(info.preset_images);
                refresh();
              }}
              onError={setError}
            />
            {prePromptNotice && <p className="hint">{prePromptNotice}</p>}
            <div className="nas-actions">
              <button
                type="button"
                className="primary"
                disabled={readOnly || savingPrePrompt || !prePromptDirty}
                onClick={async () => {
                  setSavingPrePrompt(true);
                  setError("");
                  try {
                    await editor.savePrompt();
                    setPrePromptNotice(
                      draftCharName
                        ? `「${draftCharName}」专属前置预提示词已保存，点击下方生成封面即可按该人物设定出图。`
                        : "前置预提示词已保存，现在点击下方生成封面即可按最新人物设定出图。",
                    );
                    refresh();
                  } catch (err) {
                    setError(errorText(err));
                  } finally {
                    setSavingPrePrompt(false);
                  }
                }}
              >
                {savingPrePrompt
                  ? "保存中…"
                  : draftCharName
                    ? `保存「${draftCharName}」前置预提示词`
                    : "保存前置预提示词"}
              </button>
            </div>
          </details>
          <label className="field">
            修改意见（选填，不满意当前封面时可描述修改点后点击重新生成）
            <textarea
              rows={2}
              value={coverFeedback}
              disabled={!canCover}
              onChange={(e) => {
                setCoverFeedback(e.target.value);
                setFeedbackDirty(
                  !!e.target.value && e.target.value !== draft.cover_feedback,
                );
              }}
              placeholder="例如：把歌名文字放大放中间、背景换成暖色星空舞台、去掉多余小字…"
            />
          </label>
        </>
      )}
      <div className="nas-actions">
        {draft.cover_review_required && draft.has_cover && (
          <button
            className="primary"
            disabled={!canCover}
            onClick={() => void act("cover-approve")}
          >
            <Check size={15} />
            确认使用此封面
          </button>
        )}
        <button disabled={!canCover} onClick={() => void act("frame")}>
          <Camera size={15} />
          使用视频截图
        </button>
        {data.codex && data.antigravity ? (
          <>
            <button
              disabled={!canCover}
              onClick={() => void act("cover-antigravity")}
            >
              <Sparkles size={15} />
              {coverFeedback.trim()
                ? "Antigravity 按意见重生成"
                : "Antigravity 生成"}
            </button>
            <button
              disabled={!canCover}
              onClick={() => void act("cover-codex")}
            >
              <Sparkles size={15} />
              {coverFeedback.trim() ? "Codex 按意见重生成" : "Codex 生成"}
            </button>
          </>
        ) : data.antigravity ? (
          <button
            disabled={!canCover}
            onClick={() => void act("cover-antigravity")}
          >
            <Sparkles size={15} />
            {coverFeedback.trim()
              ? "Antigravity 按意见重生成"
              : draft.has_cover
                ? "Antigravity 重新生成"
                : "Antigravity 生成封面"}
          </button>
        ) : (
          <button
            disabled={!data.codex || !canCover}
            onClick={() => void act(data.codex ? "cover-codex" : "cover")}
          >
            <Sparkles size={15} />
            {coverFeedback.trim()
              ? "按意见重新生成"
              : draft.has_cover
                ? data.codex
                  ? "Codex 重新生成"
                  : "重新生成"
                : data.codex
                  ? "Codex 生成封面"
                  : "生成封面"}
          </button>
        )}
      </div>
      {draft.cover_review_required && (
        <p className="hint">
          点击封面可查看高清原图。满意请点「确认使用此封面」解锁投稿，不满意可填写修改意见继续迭代。
        </p>
      )}
      {!data.codex && !data.antigravity && (
        <p className="hint">
          Codex 与 Antigravity 暂不可用，可用视频截图作为封面。
        </p>
      )}
    </div>
  );
}
