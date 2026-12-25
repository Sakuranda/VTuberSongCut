import { useEffect, useMemo, useRef, useState } from "react";
import {
  Camera,
  Captions,
  Check,
  Download,
  ImagePlus,
  MicVocal,
  Plus,
  Scissors,
  Send,
  Sparkles,
  Trash2,
  UserRound,
} from "lucide-react";
import { api, downloadLink } from "./api";
import type {
  CharacterProfile,
  CoverProvider,
  Draft,
  ModelCatalog,
  PresetImageItem,
  PresetImagesInfo,
  Project,
  PublishFields,
  Publishing,
  SongEdits,
  SubtitleDefaults,
} from "./api";
import { Modal } from "./Output";
import { SongEditor } from "./SongEditor";
import { SubtitleReview } from "./SubtitleReview";
import { SubtitleStyleEditor } from "./SubtitleStyleEditor";
import { errorText } from "./RecordingLibrary";
import {
  DEFAULT_SUBTITLE_STYLE,
  activeDraft,
  characterDisplayLabel,
  draftStatus,
  finalDraft,
  localSchedule,
  matchCharacterForSource,
  reviewIssue,
  songState,
  songTemplate,
  splitTags,
  subtitleStyleSummary,
} from "./recordings";
import { formatTimecode } from "./editing";

function commonValues(form: FormData): PublishFields {
  return {
    description: String(form.get("description")),
    tags: splitTags(String(form.get("tags"))),
    tid: Number(form.get("tid")),
    account: String(form.get("account") ?? ""),
    cover_prompt: String(form.get("cover_prompt")),
    copyright: Number(form.get("copyright")),
    source: String(form.get("source") ?? "").trim(),
  };
}
function CommonFields({
  data,
  values,
  defaults = false,
}: {
  data: Publishing;
  values: PublishFields;
  defaults?: boolean;
}) {
  const [copy, setCopy] = useState(values.copyright);
  const [tags, setTags] = useState(values.tags.join("，"));
  const selected = splitTags(tags);
  const suggestions = [
    ...new Set([
      ...values.tags,
      ...data.settings.tags,
      ...data.items.slice(0, 20).flatMap((d) => d.tags),
    ]),
  ].slice(0, 10);
  return (
    <>
      <div className="field-row">
        <label className="field">
          投稿账号
          <select name="account" defaultValue={values.account}>
            <option value="">选择已登录的账号</option>
            {values.account &&
              !data.accounts.some((a) => a.id === values.account) && (
                <option value={values.account}>原账号不可用</option>
              )}
            {data.accounts.map((a) => (
              <option key={a.id} value={a.id}>
                {a.name}
              </option>
            ))}
          </select>
        </label>
        <label className="field">
          B 站分区 ID
          <input
            type="number"
            min="1"
            step="1"
            required
            name="tid"
            defaultValue={values.tid}
          />
        </label>
        <label className="field">
          投稿类型
          <select
            name="copyright"
            value={copy}
            onChange={(e) => setCopy(Number(e.target.value))}
          >
            <option value={1}>自制</option>
            <option value={2}>转载</option>
          </select>
        </label>
      </div>
      {copy === 2 && (
        <label className="field">
          转载来源网址
          <input
            type="url"
            name="source"
            defaultValue={values.source}
            placeholder={
              defaults
                ? "填写原直播间或原视频链接"
                : "粘贴直播间或原视频地址"
            }
          />
          <small>
            注：B 站官方会对「转载」稿件强制把此链接加到简介第一行；如需仅保留下方所填简介，请选择「自制」。
          </small>
        </label>
      )}
      <div>
        <label className="field">
          标签
          <input
            name="tags"
            value={tags}
            onChange={(e) => setTags(e.target.value)}
            placeholder="用逗号分隔多个标签"
          />
        </label>
        {suggestions.length > 0 && (
          <div className="tag-options" role="group" aria-label="常用标签">
            {suggestions.map((tag) => (
              <label key={tag}>
                <input
                  type="checkbox"
                  checked={selected.includes(tag)}
                  onChange={(e) =>
                    setTags(
                      (e.target.checked
                        ? [...selected, tag]
                        : selected.filter((t) => t !== tag)
                      ).join("，"),
                    )
                  }
                />
                {tag}
              </label>
            ))}
          </div>
        )}
      </div>
      <label className="field">
        简介
        <textarea
          name="description"
          rows={2}
          defaultValue={values.description}
        />
      </label>
      <label className="field">
        {defaults
          ? "单稿默认补充要求（可在每条稿件复核时单独调整）"
          : "本稿封面设计要求（补充在全局前置预提示词之后）"}
        <textarea
          name="cover_prompt"
          rows={3}
          defaultValue={values.cover_prompt}
        />
      </label>
    </>
  );
}

function prePromptPlaceholderFor(characterName?: string) {
  const who = characterName?.trim() || "当前主播";
  return (
    `【主人物外观设定】封面主角固定为虚拟主播 ${who}（外貌请严格结合下方【预设图 1】立绘）：请在此填写发色、发型、瞳色、服装等核心特征。即使直播截图未出现人物或仅是歌词/黑屏画面，也必须将该角色作为封面核心主角绘制。\n` +
    "【画风与排版预设】高清日系二次元插画质感（可结合【预设图 2】的配色与构图风格），16:9 横版演唱舞台光影氛围，中文歌名字体醒目干净，不添加多余英文乱码或水印。"
  );
}

function CoverCharacterPresetFields({
  characterId = "",
  characterName = "",
  prePrompt,
  onPrePromptChange,
  images,
  disabled,
  onImagesChanged,
  onError,
}: {
  characterId?: string;
  characterName?: string;
  prePrompt: string;
  onPrePromptChange: (value: string) => void;
  images: PresetImageItem[];
  disabled: boolean;
  onImagesChanged: (info: PresetImagesInfo) => void;
  onError: (msg: string) => void;
}) {
  const [imgBusy, setImgBusy] = useState(false);
  const [labels, setLabels] = useState<Record<string, string>>({});

  useEffect(() => {
    setLabels({});
  }, [characterId]);

  async function addFiles(fileList: File[]) {
    const valid = fileList.filter(
      (f) => /\.(png|jpe?g|webp)$/i.test(f.name) || f.type.startsWith("image/"),
    );
    if (!valid.length || disabled || imgBusy) return;
    setImgBusy(true);
    onError("");
    try {
      let latest: PresetImagesInfo | null = null;
      for (const rawFile of valid.slice(0, Math.max(0, 6 - images.length))) {
        const ext =
          /\.(png|jpe?g|webp)$/i.exec(rawFile.name)?.[0] ||
          (rawFile.type === "image/webp"
            ? ".webp"
            : rawFile.type === "image/jpeg"
              ? ".jpg"
              : ".png");
        const named = /\.(png|jpe?g|webp)$/i.test(rawFile.name)
          ? rawFile
          : new File([rawFile], `pasted-preset${ext}`, { type: rawFile.type });
        latest = await api.uploadPresetImage(named, "", characterId);
      }
      if (latest) onImagesChanged(latest);
    } catch (err) {
      onError(errorText(err));
    } finally {
      setImgBusy(false);
    }
  }

  return (
    <div
      className="cover-preset-box"
      onPaste={(e) => {
        const pastedFiles = Array.from(e.clipboardData?.items ?? [])
          .filter(
            (item) => item.kind === "file" && item.type.startsWith("image/"),
          )
          .map((item) => item.getAsFile())
          .filter((f): f is File => f !== null);
        if (pastedFiles.length > 0) {
          e.preventDefault();
          void addFiles(pastedFiles);
        }
      }}
    >
      <label className="field">
        {characterName
          ? `「${characterName}」专属第一轮前置预提示词（人物长相描述 & 封面预设，支持直接粘贴参考图）`
          : "第一轮对话前置预提示词（主人物长相描述 & 封面生成全局预设，支持在此直接粘贴图片）"}
        <textarea
          rows={6}
          value={prePrompt}
          disabled={disabled || imgBusy}
          placeholder={prePromptPlaceholderFor(characterName)}
          onChange={(e) => onPrePromptChange(e.target.value)}
        />
        <small>
          每次为{characterName ? `「${characterName}」` : "该稿件"}调用
          Antigravity 或 Codex 生图时，这段文字与下方参考图会一起固定放在第一轮对话最开头（与其他直播间人物完全独立）。可按编号写「参考【预设图 1】的主人物立绘」「参考【预设图 2】的歌衣/版式」。
        </small>
      </label>
      <div className="preset-gallery-box">
        <div className="section-head">
          <strong>
            {characterName ? `${characterName} · ` : ""}预设参考图（已添加{" "}
            {images.length}/6 张 · 支持多选上传或 Ctrl+V / ⌘+V 粘贴截图）
          </strong>
          <label
            className="file-btn"
            aria-disabled={disabled || imgBusy || images.length >= 6}
          >
            <ImagePlus size={14} />
            {imgBusy
              ? "上传处理中…"
              : images.length >= 6
                ? "已达 6 张上限"
                : "添加参考图（立绘 / 服装 / 风格图）"}
            <input
              type="file"
              accept=".png,.jpg,.jpeg,.webp,image/png,image/jpeg,image/webp"
              multiple
              hidden
              disabled={disabled || imgBusy || images.length >= 6}
              onChange={(e) => {
                const chosen = Array.from(e.target.files ?? []);
                e.target.value = "";
                void addFiles(chosen);
              }}
            />
          </label>
        </div>
        {images.length === 0 ? (
          <p className="hint" style={{ margin: 0 }}>
            可为{characterName ? `「${characterName}」` : "当前人物"}
            独立上传最多 6 张参考图（如正面立绘、头部特写、歌衣/常服、封面排版样图），不同直播间人物的参考图互不混用。
          </p>
        ) : (
          <div className="preset-image-grid">
            {images.map((item, idx) => {
              const currentLabel = labels[item.id] ?? item.label;
              const imgUrl = api.presetImage(item.id, item.v, characterId);
              return (
                <div key={item.id} className="preset-image-card">
                  <div className="preset-image-head">
                    <span>预设图 {idx + 1}</span>
                    <button
                      type="button"
                      className="text-action"
                      disabled={disabled || imgBusy}
                      title="删除此参考图"
                      onClick={async () => {
                        setImgBusy(true);
                        onError("");
                        try {
                          onImagesChanged(
                            await api.deletePresetImage(item.id, characterId),
                          );
                        } catch (err) {
                          onError(errorText(err));
                        } finally {
                          setImgBusy(false);
                        }
                      }}
                    >
                      <Trash2 size={13} />
                      删除
                    </button>
                  </div>
                  <a
                    href={imgUrl}
                    target="_blank"
                    rel="noreferrer"
                    className="preset-image-thumb"
                  >
                    <img alt={`预设图 ${idx + 1}`} src={imgUrl} />
                  </a>
                  <input
                    aria-label={`预设图 ${idx + 1} 用途备注`}
                    value={currentLabel}
                    disabled={disabled || imgBusy}
                    placeholder="用途说明（如：主人物立绘）"
                    onChange={(e) =>
                      setLabels((prev) => ({
                        ...prev,
                        [item.id]: e.target.value,
                      }))
                    }
                    onBlur={async () => {
                      const trimmed = (labels[item.id] ?? item.label).trim();
                      if (trimmed === item.label) return;
                      try {
                        onImagesChanged(
                          await api.updatePresetImageLabel(
                            item.id,
                            trimmed,
                            characterId,
                          ),
                        );
                      } catch (err) {
                        onError(errorText(err));
                      }
                    }}
                  />
                </div>
              );
            })}
          </div>
        )}
      </div>
    </div>
  );
}

function useChanges(onClose: () => void, extraChanges = false) {
  const [dirty, setDirty] = useState(false);
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  useEffect(() => {
    if (!dirty && !extraChanges) return;
    const warn = (e: BeforeUnloadEvent) => e.preventDefault();
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [dirty, extraChanges]);
  function close() {
    if (
      !busy &&
      (!(dirty || extraChanges) || window.confirm("放弃本次未保存的修改？"))
    )
      onClose();
  }
  return { dirty, setDirty, busy, setBusy, error, setError, close };
}
type Props = { data: Publishing; onClose: () => void };
export function PublishSettings({
  data,
  initialCharacterId,
  catalog,
  onClose,
  refresh,
}: Props & {
  initialCharacterId?: string;
  catalog?: ModelCatalog | null;
  refresh?: () => void;
}) {
  const { settings } = data;
  const [characters, setCharacters] = useState<CharacterProfile[]>(
    data.characters ?? [],
  );
  const [selectedCharId, setSelectedCharId] = useState<string>(
    () =>
      (initialCharacterId &&
      (data.characters ?? []).some((c) => c.id === initialCharacterId)
        ? initialCharacterId
        : (data.characters ?? [])[0]?.id) ?? "",
  );
  const [addingChar, setAddingChar] = useState(false);
  const [newCharName, setNewCharName] = useState("");
  const [newCharPrefix, setNewCharPrefix] = useState("");
  const [newCharUrl, setNewCharUrl] = useState("");

  const activeChar = characters.find((c) => c.id === selectedCharId);
  const effectiveValues: PublishFields = activeChar
    ? {
        description: activeChar.description,
        tags: activeChar.tags,
        tid: activeChar.tid,
        account: activeChar.account || settings.account,
        cover_prompt: activeChar.cover_prompt,
        copyright: activeChar.copyright,
        source: activeChar.source,
      }
    : settings;

  const [charName, setCharName] = useState(activeChar?.name ?? "");
  const [charPerformer, setCharPerformer] = useState(
    activeChar?.performer ?? "",
  );
  const [charPrefix, setCharPrefix] = useState(activeChar?.prefix ?? "");
  const [charRoomUrl, setCharRoomUrl] = useState(activeChar?.room_url ?? "");
  const [charModelId, setCharModelId] = useState(
    activeChar?.detector_model_id ?? "",
  );
  const [charAutoDetect, setCharAutoDetect] = useState(
    Boolean(activeChar?.auto_detect),
  );
  const [charSceneFilter, setCharSceneFilter] = useState(
    Boolean(activeChar?.use_scene_filter),
  );

  const [template, setTemplate] = useState(
    activeChar?.title_template ?? settings.title_template,
  );
  const [coverPrePrompt, setCoverPrePrompt] = useState(
    (activeChar ? activeChar.cover_pre_prompt : settings.cover_pre_prompt) ?? "",
  );
  const [presetImgs, setPresetImgs] = useState<PresetImageItem[]>(
    (activeChar ? activeChar.preset_images : data.preset_images) ?? [],
  );
  const [subtitleStyle, setSubtitleStyle] = useState<SubtitleDefaults>(() => ({
    ...DEFAULT_SUBTITLE_STYLE,
    ...(settings.subtitle_defaults ?? {}),
  }));
  const songSettings = data.song_available !== undefined;
  const { dirty, setDirty, busy, setBusy, error, setError, close } =
    useChanges(onClose);
  const form = useRef<HTMLFormElement>(null);

  function loadCharState(nextChar: CharacterProfile | undefined) {
    setCharName(nextChar?.name ?? "");
    setCharPerformer(nextChar?.performer ?? "");
    setCharPrefix(nextChar?.prefix ?? "");
    setCharRoomUrl(nextChar?.room_url ?? "");
    setCharModelId(nextChar?.detector_model_id ?? "");
    setCharAutoDetect(Boolean(nextChar?.auto_detect));
    setCharSceneFilter(Boolean(nextChar?.use_scene_filter));
    setTemplate(nextChar?.title_template ?? settings.title_template);
    setCoverPrePrompt(
      (nextChar ? nextChar.cover_pre_prompt : settings.cover_pre_prompt) ?? "",
    );
    setPresetImgs(
      (nextChar ? nextChar.preset_images : data.preset_images) ?? [],
    );
    setDirty(false);
    setError("");
  }

  function switchCharacter(nextId: string) {
    if (nextId === selectedCharId || busy) return;
    if (dirty && !window.confirm("切换人物前放弃当前人物未保存的修改？")) return;
    setSelectedCharId(nextId);
    loadCharState(characters.find((c) => c.id === nextId));
  }

  async function createNewCharacter() {
    if (!newCharName.trim() || !newCharPrefix.trim() || busy) return;
    setBusy("创建人物…");
    setError("");
    try {
      const created = await api.createCharacter({
        name: newCharName.trim(),
        performer: newCharName.trim(),
        prefix: newCharPrefix.trim(),
        room_url: newCharUrl.trim(),
        account: settings.account,
        tid: settings.tid,
      });
      const nextList = [...characters, { ...created, preset_images: [] }];
      setCharacters(nextList);
      setSelectedCharId(created.id);
      loadCharState({ ...created, preset_images: [] });
      setAddingChar(false);
      setNewCharName("");
      setNewCharPrefix("");
      setNewCharUrl("");
      refresh?.();
    } catch (err) {
      setError(errorText(err));
    } finally {
      setBusy("");
    }
  }

  async function save() {
    if (!form.current?.reportValidity() || busy) return;
    const fields = new FormData(form.current);
    setBusy("保存中…");
    setError("");
    try {
      const common = commonValues(fields);
      const nextAutoIdentify = fields.has("auto_identify");
      const nextIncludeLyrics = fields.has("include_lyrics");
      const nextAutoCover = fields.has("auto_cover");
      const nextProvider = String(
        fields.get("cover_provider") || "auto",
      ) as CoverProvider;

      if (activeChar) {
        const updatedChar = await api.updateCharacter(activeChar.id, {
          name: charName.trim() || activeChar.name,
          performer:
            charPerformer.trim() || charName.trim() || activeChar.performer,
          prefix: charPrefix.trim() || activeChar.prefix,
          room_url: charRoomUrl.trim(),
          detector_model_id: charModelId || null,
          auto_detect: Boolean(charModelId && charAutoDetect),
          use_scene_filter: charSceneFilter,
          auto_identify: songSettings
            ? nextAutoIdentify
            : activeChar.auto_identify,
          include_lyrics: songSettings
            ? nextIncludeLyrics
            : activeChar.include_lyrics,
          title_template: String(fields.get("title_template")),
          description: common.description,
          tags: common.tags,
          tid: common.tid,
          account: common.account,
          copyright: common.copyright,
          source: common.source,
          cover_prompt: common.cover_prompt,
          cover_pre_prompt: coverPrePrompt.trim(),
          auto_cover: nextAutoCover,
        });
        await api.savePublishDefaults(
          {
            ...common,
            title_template: String(fields.get("title_template")),
            cover_pre_prompt: coverPrePrompt.trim(),
            ...(songSettings && {
              auto_identify: nextAutoIdentify,
              include_lyrics: nextIncludeLyrics,
            }),
            auto_cover: nextAutoCover,
            cover_provider: nextProvider,
            subtitle_defaults: subtitleStyle,
          },
          activeChar.id,
        );
        const merged = { ...updatedChar, preset_images: presetImgs };
        setCharacters((prev) =>
          prev.map((c) => (c.id === activeChar.id ? merged : c)),
        );
        setDirty(false);
      } else {
        await api.savePublishDefaults({
          ...common,
          title_template: String(fields.get("title_template")),
          cover_pre_prompt: coverPrePrompt.trim(),
          ...(songSettings && {
            auto_identify: nextAutoIdentify,
            include_lyrics: nextIncludeLyrics,
          }),
          auto_cover: nextAutoCover,
          cover_provider: nextProvider,
          subtitle_defaults: subtitleStyle,
        });
      }
      refresh?.();
      onClose();
    } catch (err) {
      setError(errorText(err));
    } finally {
      setBusy("");
    }
  }
  return (
    <Modal title="人物档案与投稿设置" onClose={close}>
      <div className="dialog-body publish-settings">
        <p className="hint">
          每个直播间人物拥有独立的演唱检测模型、自动切歌/识曲开关、标题与简介标签模板以及 AI 封面立绘预设，互不串台。
        </p>
        {data.message && <p className="banner">{data.message}</p>}
        <div className="character-settings-tabs" role="tablist" aria-label="选择要配置的人物">
          {characters.map((c) => (
            <button
              key={c.id}
              type="button"
              className="character-pill"
              aria-pressed={selectedCharId === c.id}
              onClick={() => switchCharacter(c.id)}
            >
              {c.auto_detect && c.detector_model_id && (
                <span className="auto-dot" aria-hidden="true" />
              )}
              {characterDisplayLabel(c)}
            </button>
          ))}
          <button
            type="button"
            className="character-pill"
            aria-pressed={addingChar}
            onClick={() => setAddingChar((v) => !v)}
          >
            <Plus size={14} />
            新增人物
          </button>
        </div>
        {addingChar && (
          <div className="character-profile-card">
            <strong>新增直播间人物档案</strong>
            <div className="field-row">
              <label className="field">
                人物 / 主播名称
                <input
                  value={newCharName}
                  onChange={(e) => setNewCharName(e.target.value)}
                  placeholder="例如：刷刷堡QwQ"
                />
              </label>
              <label className="field">
                录播文件名前缀
                <input
                  value={newCharPrefix}
                  onChange={(e) => setNewCharPrefix(e.target.value)}
                  placeholder="例如：ssb（对应 ssb2026-...flv）"
                />
              </label>
              <label className="field">
                B 站直播间链接（选填）
                <input
                  value={newCharUrl}
                  onChange={(e) => setNewCharUrl(e.target.value)}
                  placeholder="https://live.bilibili.com/..."
                />
              </label>
            </div>
            <div className="nas-actions">
              <button type="button" onClick={() => setAddingChar(false)}>
                取消
              </button>
              <button
                type="button"
                className="primary"
                disabled={!newCharName.trim() || !newCharPrefix.trim() || !!busy}
                onClick={() => void createNewCharacter()}
              >
                确认添加人物
              </button>
            </div>
          </div>
        )}
        <form
          key={activeChar ? `char-form-${activeChar.id}` : "global-form"}
          ref={form}
          onChange={() => setDirty(true)}
          onSubmit={(e) => e.preventDefault()}
        >
          <fieldset disabled={!!busy} className="publish-fields">
            {activeChar && (
              <div className="character-profile-card">
                <div className="section-head">
                  <strong>
                    <MicVocal size={15} />「{activeChar.name}」身份与演唱自动识别配置
                  </strong>
                  <span
                    data-song={
                      charAutoDetect && charModelId ? "matched" : "pending"
                    }
                  >
                    {charAutoDetect && charModelId
                      ? "下播自动切歌已启用"
                      : "手动切歌模式"}
                  </span>
                </div>
                <div className="field-row">
                  <label className="field">
                    人物显示名
                    <input
                      required
                      value={charName}
                      onChange={(e) => {
                        setCharName(e.target.value);
                        setDirty(true);
                      }}
                    />
                  </label>
                  <label className="field">
                    标题演唱者名 {"{performer}"}
                    <input
                      required
                      value={charPerformer}
                      onChange={(e) => {
                        setCharPerformer(e.target.value);
                        setDirty(true);
                      }}
                      placeholder="用于【演唱者】标题和片段归属"
                    />
                  </label>
                  <label className="field">
                    录播文件名前缀
                    <input
                      required
                      value={charPrefix}
                      onChange={(e) => {
                        setCharPrefix(e.target.value);
                        setDirty(true);
                      }}
                    />
                  </label>
                </div>
                <div className="field-row">
                  <label className="field">
                    直播间网址
                    <input
                      value={charRoomUrl}
                      onChange={(e) => {
                        setCharRoomUrl(e.target.value);
                        setDirty(true);
                      }}
                      placeholder="https://live.bilibili.com/..."
                    />
                  </label>
                  <label className="field">
                    专属演唱检测模型
                    <select
                      value={charModelId}
                      onChange={(e) => {
                        const val = e.target.value;
                        setCharModelId(val);
                        if (!val) setCharAutoDetect(false);
                        setDirty(true);
                      }}
                    >
                      <option value="">暂不绑定（手动切歌 / 待训练模型）</option>
                      {charModelId &&
                        catalog &&
                        !catalog.models.some((m) => m.id === charModelId) && (
                          <option value={charModelId}>
                            当前绑定模型（{charModelId.slice(0, 12)}…）
                          </option>
                        )}
                      {(catalog?.models ?? []).map((m) => (
                        <option key={m.id} value={m.id} disabled={!m.available}>
                          {m.name}
                          {!m.available ? "（不可用）" : ""}
                        </option>
                      ))}
                    </select>
                  </label>
                </div>
                <div className="song-settings">
                  <label className="publish-check">
                    <input
                      type="checkbox"
                      checked={Boolean(charModelId && charAutoDetect)}
                      disabled={!charModelId}
                      onChange={(e) => {
                        setCharAutoDetect(e.target.checked);
                        setDirty(true);
                      }}
                    />
                    录播完成后自动用该人物模型检测演唱并导出 MP4
                  </label>
                  <label className="publish-check">
                    <input
                      type="checkbox"
                      checked={charSceneFilter}
                      onChange={(e) => {
                        setCharSceneFilter(e.target.checked);
                        setDirty(true);
                      }}
                    />
                    启用游戏画面与低音量混音过滤（仅建议已专门标定过 OBS 画面的 ii7 开启）
                  </label>
                </div>
              </div>
            )}
            <div className="section-head">
              <label htmlFor="title-template">
                {activeChar ? `「${activeChar.name}」投稿标题模板` : "标题模板"}
              </label>
              {songSettings && (
                <button
                  type="button"
                  className="text-action"
                  onClick={() => {
                    setTemplate(songTemplate);
                    setDirty(true);
                  }}
                >
                  使用【{"{performer}"}】歌名、歌词和短日期
                </button>
              )}
            </div>
            <div className="field">
              <input
                id="title-template"
                name="title_template"
                required
                value={template}
                onChange={(e) => setTemplate(e.target.value)}
              />
              <small>
                可用变量 {"{performer}"} 主播（当前为「
                {charPerformer || activeChar?.performer || "主播"}」）、
                {"{title}"} 歌名、{"{date}"} 日期、{"{source}"} 录播名、
                {"{start}"} 起点
                {songSettings &&
                  "、{short_date} 短日期（如 26.12.03）、{lyric} 代表歌词（自动加上竖线 |，没有歌词时一并省略）"}
              </small>
            </div>
            {songSettings && (
              <div className="song-settings">
                <label className="publish-check">
                  <input
                    type="checkbox"
                    name="auto_identify"
                    defaultChecked={
                      activeChar
                        ? activeChar.auto_identify
                        : settings.auto_identify
                    }
                  />
                  导出 MP4 后自动识别歌名
                </label>
                <label className="publish-check">
                  <input
                    type="checkbox"
                    name="include_lyrics"
                    defaultChecked={
                      activeChar
                        ? activeChar.include_lyrics
                        : settings.include_lyrics
                    }
                  />
                  为中文歌曲推荐一句代表歌词
                </label>
                <p className="hint">
                  优先使用已配置的本地歌词库，必要时发送音频指纹联网查询。英文、日文歌曲省略歌词。
                  {!template.includes("{lyric}") &&
                    "要在标题中显示歌词，请加入 {lyric}。"}
                  {!data.song_available && "当前识曲服务不可用。"}
                </p>
              </div>
            )}
            <CommonFields values={effectiveValues} data={data} defaults />
            <details className="song-editor subtitle-review" open>
              <summary className="section-head">
                <strong>
                  <UserRound size={15} />
                  {activeChar
                    ? `「${activeChar.name}」封面主人物设定 & 第一轮前置预提示词`
                    : "封面主人物设定 & 第一轮前置预提示词"}
                </strong>
                <span
                  data-song={
                    coverPrePrompt.trim() || presetImgs.length > 0
                      ? "matched"
                      : "pending"
                  }
                >
                  {coverPrePrompt.trim() && presetImgs.length > 0
                    ? `已配预提示词 + ${presetImgs.length} 张参考图`
                    : coverPrePrompt.trim()
                      ? "已配前置预提示词"
                      : presetImgs.length > 0
                        ? `已配 ${presetImgs.length} 张参考图`
                        : "待填写主人物设定"}
                </span>
              </summary>
              <CoverCharacterPresetFields
                characterId={activeChar?.id ?? ""}
                characterName={activeChar?.name ?? ""}
                prePrompt={coverPrePrompt}
                onPrePromptChange={(next) => {
                  setCoverPrePrompt(next);
                  setDirty(true);
                }}
                images={presetImgs}
                disabled={!!busy}
                onImagesChanged={(info) => {
                  setPresetImgs(info.preset_images);
                  if (activeChar) {
                    setCharacters((prev) =>
                      prev.map((c) =>
                        c.id === activeChar.id
                          ? { ...c, preset_images: info.preset_images }
                          : c,
                      ),
                    );
                  }
                  refresh?.();
                }}
                onError={setError}
              />
            </details>
            <label className="field">
              默认封面生成服务（全局共享）
              <select
                name="cover_provider"
                defaultValue={settings.cover_provider ?? "auto"}
              >
                <option value="auto">
                  自动选择（优先已登录服务，失败自动切换）
                </option>
                <option value="antigravity">Gemini Antigravity</option>
                <option value="codex">OpenAI Codex</option>
              </select>
            </label>
            <label className="publish-check">
              <input
                type="checkbox"
                name="auto_cover"
                defaultChecked={
                  activeChar ? activeChar.auto_cover : settings.auto_cover
                }
              />
              导出后自动为{activeChar ? `「${activeChar.name}」` : "稿件"}
              调用已连接的 AI 服务生成封面
            </label>
            {!data.codex && !data.antigravity && (
              <p className="hint">
                Codex 与 Antigravity 暂未连接。复核时可以使用视频截图。
              </p>
            )}
            <details className="song-editor subtitle-review" open>
              <summary className="section-head">
                <strong>
                  <Captions size={15} />
                  全局视频歌词字幕样式（MP4 硬字幕默认设计）
                </strong>
                <span data-song="matched">
                  {subtitleStyleSummary(subtitleStyle)}
                </span>
              </summary>
              <p className="hint">
                统一设置歌词烧录进 MP4 时的排版样式、字体大小、画面位置、边距、颜色与描边。所有开启硬字幕的稿件默认自动应用此全局设计。
              </p>
              <SubtitleStyleEditor
                value={subtitleStyle}
                disabled={!!busy}
                onChange={(next) => {
                  setSubtitleStyle(next);
                  setDirty(true);
                }}
              />
            </details>
          </fieldset>
        </form>
      </div>
      <footer>
        <span role="alert" className="publish-error">
          {error}
        </span>
        <button disabled={!!busy} onClick={close}>
          取消
        </button>
        <button
          disabled={!!busy}
          className="primary"
          onClick={() => void save()}
        >
          {busy ||
            (activeChar ? `保存「${activeChar.name}」设置` : "保存设置")}
        </button>
      </footer>
    </Modal>
  );
}

export function DraftReview({
  data,
  initial,
  onClose,
  onEdit,
  refresh,
}: Props & {
  initial: Draft;
  onEdit: (draft: Draft) => Promise<boolean | undefined>;
  refresh: () => void;
}) {
  const [songEdits, setSongEdits] = useState<SongEdits | null>(null);
  const [titleEdit, setTitleEdit] = useState<string | null>(null);
  const [coverFeedback, setCoverFeedback] = useState(
    initial.cover_feedback ?? "",
  );
  const draftChar =
    (initial.character_id
      ? (data.characters ?? []).find((c) => c.id === initial.character_id)
      : undefined) ??
    matchCharacterForSource(initial.source_name, data.characters ?? []);
  const draftCharId = draftChar?.id ?? "";
  const draftCharName =
    draftChar?.name ?? initial.character_name ?? "";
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
  }, [effectivePrePrompt, prePromptDirty]);
  useEffect(() => {
    setPresetImgs(effectivePresetImgs);
  }, [draftCharId, data.characters, data.preset_images]);
  const { dirty, setDirty, busy, setBusy, error, setError, close } = useChanges(
    onClose,
    !!songEdits,
  );
  const unsaved = dirty || !!songEdits;
  const invalidSong = !!songEdits && !songEdits.title.trim();
  const [draft, setDraft] = useState(initial);
  const download = downloadLink(api.draftAsset(draft, "video"), draft.filename);
  // Keep the other inputs mounted if the song saves but the metadata write fails.
  const [formRevision, setFormRevision] = useState(initial.revision);
  const [project, setProject] = useState<Project | null>(null);
  const [projectError, setProjectError] = useState("");
  const form = useRef<HTMLFormElement>(null);
  const latest = data.items.find((d) => d.id === draft.id);
  const changed = latest && latest.revision > draft.revision;
  useEffect(() => {
    if (busy) return;
    // Identification in a sibling clip advances the project without changing
    // this draft. Keep this form and its unsaved song edits mounted.
    if (
      latest &&
      latest.revision === draft.revision &&
      latest.project_revision > draft.project_revision
    ) {
      setDraft(latest);
      return;
    }
    if (!unsaved && changed) {
      setDraft(latest);
      setFormRevision(latest.revision);
    }
  }, [busy, unsaved, changed, latest, draft]);
  // Metadata revisions should not restart playback during a listening check.
  const video = useMemo(
    () => api.draftAsset(draft, "video"),
    [draft.id, draft.has_video, draft.start_ms, draft.end_ms],
  );
  useEffect(() => {
    const ctrl = new AbortController();
    api
      .project(draft.project_id, ctrl.signal)
      .then((p) => {
        if (!ctrl.signal.aborted) {
          setProject(p);
          setProjectError("");
        }
      })
      .catch((err) => {
        if (!ctrl.signal.aborted) setProjectError(errorText(err));
      });
    return () => ctrl.abort();
  }, [draft.project_id, draft.project_revision, draft.revision]);
  const clip = project?.clips.find((c) => c.id === draft.clip_id);
  const stale =
    !!project &&
    (project.revision !== draft.project_revision ||
      clip?.start_ms !== draft.start_ms ||
      clip?.end_ms !== draft.end_ms);
  const issue = reviewIssue(draft, data, project);
  const readOnly =
    !!busy ||
    activeDraft(draft) ||
    finalDraft(draft) ||
    !!changed ||
    songState(draft) === "recognizing";
  const account = data.accounts.find((a) => a.id === draft.account);
  async function act(
    action:
      | "save"
      | "prepare"
      | "frame"
      | "cover"
      | "cover-codex"
      | "cover-antigravity"
      | "cover-approve"
      | "submit"
      | "edit"
      | "identify",
  ) {
    if (busy || (readOnly && action !== "edit") || !form.current || invalidSong)
      return;
    if (action === "identify" && songEdits) return;
    if (action === "submit") {
      if (unsaved || issue) return;
      const when = draft.scheduled_at
        ? new Date(draft.scheduled_at * 1000).toLocaleString()
        : "立即投稿";
      if (
        !window.confirm(
          `确认将这份成片真实投递到 B 站？\n\n账号　${account?.name}\n标题　${draft.title}\n时间　${when}\n\n确认后会调用 biliup 上传视频。`,
        )
      )
        return;
    }
    if (dirty && !form.current.reportValidity()) return;
    const fields = dirty ? new FormData(form.current) : null;
    setError("");
    setBusy(
      {
        save: "保存中…",
        identify: "正在请求识曲…",
        prepare: "准备成片…",
        frame: "截取封面…",
        cover: "请求生成封面…",
        "cover-codex": "请求 Codex 生成封面…",
        "cover-antigravity": "请求 Antigravity 生成封面…",
        "cover-approve": "确认封面中…",
        submit: "提交中…",
        edit: "打开剪辑台…",
      }[action],
    );
    try {
      let current = draft;
      if (songEdits) {
        current = await api.saveSong(current, songEdits);
        setDraft(current);
        setSongEdits(null);
      }
      if (fields) {
        const time = String(fields.get("scheduled_at"));
        current = await api.saveDraft(draft.id, {
          ...commonValues(fields),
          revision: current.revision,
          title: titleEdit?.trim() ?? current.title,
          scheduled_at: time
            ? Math.floor(new Date(time).getTime() / 1000)
            : null,
        });
        setDraft(current);
        setDirty(false);
        setTitleEdit(null);
      }
      setFormRevision(current.revision);
      if (action === "edit") {
        if (await onEdit(current)) onClose();
        else setError("无法打开原始录播，请检查剪辑工作区的提示。");
        return;
      }
      if (action === "prepare" && project) {
        const revision = songEdits ? current.project_revision : project.revision;
        current = await api.prepareDraft({ ...project, revision }, draft.clip_id);
      }
      if (action === "identify") current = await api.identifySong(current);
      if (action === "frame") current = await api.generateCover(current, "frame");
      if (action === "cover")
        current = await api.generateCover(
          current,
          "cover",
          undefined,
          coverFeedback,
        );
      if (action === "cover-codex")
        current = await api.generateCover(
          current,
          "cover",
          "codex",
          coverFeedback,
        );
      if (action === "cover-antigravity")
        current = await api.generateCover(
          current,
          "cover",
          "antigravity",
          coverFeedback,
        );
      if (action === "cover-approve") current = await api.approveCover(current);
      if (action === "submit") current = await api.submitDraft(current);
      setDraft(current);
      setFormRevision(current.revision);
    } catch (err) {
      setError(errorText(err));
    } finally {
      setBusy("");
      refresh();
    }
  }
  const canPrepare =
    !!clip &&
    !readOnly &&
    !invalidSong &&
    (stale || !draft.has_video || draft.status === "failed");
  const canCover =
    !!clip && !readOnly && !invalidSong && draft.has_video && !stale;
  return (
    <Modal title="复核投稿" onClose={close}>
      <div className="dialog-body publish-review">
        <div className="publish-media">
          <div className="section-head">
            <h3>{draftStatus[draft.status]}</h3>
            {draft.has_video && (
              <a {...download} title={draft.filename}>
                <Download size={14} />
                下载 MP4
              </a>
            )}
          </div>
          {draft.has_video ? (
            <video controls preload="metadata" src={video} />
          ) : (
            <div className="publish-poster">等待导出成片</div>
          )}
          <div className="hint">
            {draftCharName && (
              <span
                className="char-badge"
                data-char={draftCharId || undefined}
              >
                {draftCharName}
              </span>
            )}
            {draft.source_name}
            <br />
            {formatTimecode(draft.start_ms)} – {formatTimecode(draft.end_ms)}
          </div>
          <div className="nas-actions">
            <button
              disabled={
                !clip ||
                !!busy ||
                !!changed ||
                activeDraft(draft) ||
                invalidSong ||
                songState(draft) === "recognizing"
              }
              onClick={() => void act("edit")}
            >
              <Scissors size={15} />
              调整切点
            </button>
            {canPrepare && (
              <button className="primary" onClick={() => void act("prepare")}>
                {draft.has_video ? "重新导出 MP4" : "准备成片"}
              </button>
            )}
          </div>
          {!finalDraft(draft) && (
            <p className="hint">
              保留专门演唱和跟唱翻唱的片段。遇到游戏时随口哼唱，可返回剪辑台按
              Delete 移除。
            </p>
          )}
          <div className="publish-cover">
            <div className="section-head">
              <h3>投稿封面</h3>
              {draft.has_cover && (
                <span
                  data-song={
                    draft.cover_review_required ? "uncertain" : "matched"
                  }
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
                          const res = await api.saveCoverPreset(
                            prePromptDraft,
                            draftCharId,
                          );
                          setPrePromptDraft(res.cover_pre_prompt);
                          setPrePromptDirty(false);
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
                  onChange={(e) => setCoverFeedback(e.target.value)}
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
                  onClick={() =>
                    void act(data.codex ? "cover-codex" : "cover")
                  }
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
        </div>
        <div className="publish-details">
          {data.song_available !== undefined && (
            <SongEditor
              draft={draft}
              available={data.song_available}
              disabled={readOnly || stale || !clip}
              edits={songEdits}
              onChange={setSongEdits}
              onIdentify={() => void act("identify")}
            />
          )}
          {!finalDraft(draft) && (
            <SubtitleReview
              project={project}
              clip={clip}
              draft={draft}
              globalSubtitle={data.settings.subtitle_defaults}
              disabled={readOnly}
              onGlobalSaved={refresh}
              onApplyAndRender={async (updatedProject) => {
                setProject(updatedProject);
                const nextDraft = await api.prepareDraft(
                  updatedProject,
                  draft.clip_id,
                );
                setDraft(nextDraft);
                setFormRevision(nextDraft.revision);
                refresh();
              }}
            />
          )}
          <form
            key={draft.id + ":" + formRevision}
            ref={form}
            onChange={() => setDirty(true)}
            onSubmit={(e) => e.preventDefault()}
          >
            <fieldset className="publish-fields" disabled={readOnly}>
              <label className="field">
                投稿标题（最多 80 字）
                <input
                  name="title"
                  required
                  value={titleEdit ?? draft.title}
                  onChange={(e) =>
                    setTitleEdit(
                      e.target.value === draft.title ? null : e.target.value,
                    )
                  }
                />
                {draft.filename && (
                  <small className="draft-filename">
                    {unsaved ? "当前下载文件名（保存后更新）" : "下载文件名"}　
                    {download.download}
                  </small>
                )}
              </label>
              <CommonFields data={data} values={draft} />
              <label className="field">
                定时发布 · {Intl.DateTimeFormat().resolvedOptions().timeZone}
                <input
                  type="datetime-local"
                  name="scheduled_at"
                  defaultValue={localSchedule(draft.scheduled_at)}
                />
                <small>
                  留空立即投稿，定时请选择 2 小时至 15
                  天后。生成封面或调整切点前会自动保存填写的内容。
                </small>
              </label>
            </fieldset>
            {draft.message && <p className="banner">{draft.message}</p>}
          </form>
        </div>
      </div>
      <footer className="review-footer">
        <span
          role="status"
          className={error || projectError ? "publish-error" : ""}
        >
          {error ||
            projectError ||
            busy ||
            (changed
              ? "稿件已由其他窗口更新，请关闭后重新打开。"
              : invalidSong
                ? "请填写歌名，或撤销歌曲修改。"
                : unsaved
                  ? "请保存更改后再确认投稿。"
                  : issue || "确认后会真实投递到 B 站。")}
        </span>
        {finalDraft(draft) ? (
          <button onClick={close}>关闭</button>
        ) : (
          <>
            <button
              disabled={!unsaved || readOnly || invalidSong}
              onClick={() => void act("save")}
            >
              保存稿件
            </button>
            <button
              className="primary"
              disabled={readOnly || unsaved || !!issue || !!projectError}
              onClick={() => void act("submit")}
            >
              <Send size={15} />
              确认投稿到 B 站
            </button>
          </>
        )}
      </footer>
    </Modal>
  );
}
