import { useEffect, useMemo, useRef, useState } from "react";
import {
  Camera,
  Captions,
  Check,
  Download,
  ImagePlus,
  Scissors,
  Send,
  Sparkles,
  Trash2,
  UserRound,
} from "lucide-react";
import { api, downloadLink } from "./api";
import type {
  CoverProvider,
  Draft,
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
  draftStatus,
  finalDraft,
  localSchedule,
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

const PRE_PROMPT_PLACEHOLDER =
  "【主人物外观设定】封面主角固定为虚拟主播 ii7：浅金色长直发、齐刘海、暖琥珀色眼眸、温柔甜美的日系二次元少女形象（即使直播截图未出现人物或仅是歌词/背景画面，也必须将该角色作为封面核心主角绘制）。\n" +
  "【全局画风与排版预设】高清日系二次元插画质感，16:9 横版演唱舞台光影氛围，人物放在画面中央或中偏左，中文歌名字体醒目干净，不添加多余英文乱码或水印。";

function CoverCharacterPresetFields({
  prePrompt,
  onPrePromptChange,
  hasImage,
  imageVersion,
  disabled,
  onImageChanged,
  onError,
}: {
  prePrompt: string;
  onPrePromptChange: (value: string) => void;
  hasImage: boolean;
  imageVersion: number;
  disabled: boolean;
  onImageChanged: (info: {
    has_character_image: boolean;
    character_image_v: number;
  }) => void;
  onError: (msg: string) => void;
}) {
  const [imgBusy, setImgBusy] = useState(false);
  return (
    <div className="cover-preset-box">
      <label className="field">
        第一轮对话前置预提示词（主人物长相描述 & 封面生成全局预设）
        <textarea
          rows={6}
          value={prePrompt}
          disabled={disabled || imgBusy}
          placeholder={PRE_PROMPT_PLACEHOLDER}
          onChange={(e) => onPrePromptChange(e.target.value)}
        />
        <small>
          每次调用 Antigravity 或 Codex 生图时，这段设定会固定放在第一轮对话的最开头并完整透传。哪怕当前切片截图里没有出现主播本人，模型也会按这里设定的主人物外貌与预设风格绘制封面主角。
        </small>
      </label>
      <div className="character-ref-bar">
        {hasImage ? (
          <a
            href={api.characterImage(imageVersion)}
            target="_blank"
            rel="noreferrer"
            className="character-ref-thumb"
          >
            <img
              alt="主人物设定参考图"
              src={api.characterImage(imageVersion)}
            />
          </a>
        ) : (
          <div className="character-ref-empty">未上传立绘参考</div>
        )}
        <div className="character-ref-meta">
          <strong>主人物形象参考图（选填，立绘 / 设定图）</strong>
          <small>
            上传一张清晰的主播立绘或人设图后，每次生图会连同预提示词一起附给模型，直播截图黑屏或无人物时也能稳定还原同一张脸与发型服饰。
          </small>
          <div className="nas-actions">
            <label className="file-btn">
              <ImagePlus size={14} />
              {imgBusy
                ? "处理中…"
                : hasImage
                  ? "更换主人物参考图"
                  : "上传主人物参考图"}
              <input
                type="file"
                accept=".png,.jpg,.jpeg,.webp,image/png,image/jpeg,image/webp"
                hidden
                disabled={disabled || imgBusy}
                onChange={async (e) => {
                  const file = e.target.files?.[0];
                  e.target.value = "";
                  if (!file) return;
                  setImgBusy(true);
                  onError("");
                  try {
                    onImageChanged(await api.uploadCharacterImage(file));
                  } catch (err) {
                    onError(errorText(err));
                  } finally {
                    setImgBusy(false);
                  }
                }}
              />
            </label>
            {hasImage && (
              <button
                type="button"
                disabled={disabled || imgBusy}
                onClick={async () => {
                  setImgBusy(true);
                  onError("");
                  try {
                    onImageChanged(await api.deleteCharacterImage());
                  } catch (err) {
                    onError(errorText(err));
                  } finally {
                    setImgBusy(false);
                  }
                }}
              >
                <Trash2 size={14} />
                移除参考图
              </button>
            )}
          </div>
        </div>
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
  onClose,
  refresh,
}: Props & { refresh?: () => void }) {
  const { settings } = data;
  const [template, setTemplate] = useState(settings.title_template);
  const [coverPrePrompt, setCoverPrePrompt] = useState(
    settings.cover_pre_prompt ?? "",
  );
  const [charImg, setCharImg] = useState({
    has_character_image: Boolean(data.has_character_image),
    character_image_v: data.character_image_v ?? 0,
  });
  const [subtitleStyle, setSubtitleStyle] = useState<SubtitleDefaults>(() => ({
    ...DEFAULT_SUBTITLE_STYLE,
    ...(settings.subtitle_defaults ?? {}),
  }));
  const songSettings = data.song_available !== undefined;
  const { setDirty, busy, setBusy, error, setError, close } =
    useChanges(onClose);
  const form = useRef<HTMLFormElement>(null);
  async function save() {
    if (!form.current?.reportValidity() || busy) return;
    const fields = new FormData(form.current);
    setBusy("保存中…");
    setError("");
    try {
      await api.savePublishDefaults({
        ...commonValues(fields),
        title_template: String(fields.get("title_template")),
        cover_pre_prompt: coverPrePrompt.trim(),
        ...(songSettings && {
          auto_identify: fields.has("auto_identify"),
          include_lyrics: fields.has("include_lyrics"),
        }),
        auto_cover: fields.has("auto_cover"),
        cover_provider: String(
          fields.get("cover_provider") || "auto",
        ) as CoverProvider,
        subtitle_defaults: subtitleStyle,
      });
      refresh?.();
      onClose();
    } catch (err) {
      setError(errorText(err));
    } finally {
      setBusy("");
    }
  }
  return (
    <Modal title="投稿设置" onClose={close}>
      <div className="dialog-body publish-settings">
        <p className="hint">
          用于新建稿件，已保存的稿件会保留原有内容。每次投稿都需要人工确认。
        </p>
        {data.message && <p className="banner">{data.message}</p>}
        <form
          ref={form}
          onChange={() => setDirty(true)}
          onSubmit={(e) => e.preventDefault()}
        >
          <fieldset disabled={!!busy} className="publish-fields">
            <div className="section-head">
              <label htmlFor="title-template">标题模板</label>
              {songSettings && (
                <button
                  type="button"
                  className="text-action"
                  onClick={() => {
                    setTemplate(songTemplate);
                    setDirty(true);
                  }}
                >
                  使用歌名、歌词和短日期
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
                可用变量 {"{performer}"} 主播、{"{title}"} 歌名、{"{date}"}{" "}
                日期、{"{source}"} 录播名、{"{start}"} 起点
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
                    defaultChecked={settings.auto_identify}
                  />
                  导出 MP4 后自动识别歌名
                </label>
                <label className="publish-check">
                  <input
                    type="checkbox"
                    name="include_lyrics"
                    defaultChecked={settings.include_lyrics}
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
            <CommonFields values={settings} data={data} defaults />
            <details className="song-editor subtitle-review" open>
              <summary className="section-head">
                <strong>
                  <UserRound size={15} />
                  封面主人物设定 & 第一轮前置预提示词（全局预设）
                </strong>
                <span
                  data-song={
                    coverPrePrompt.trim() || charImg.has_character_image
                      ? "matched"
                      : "pending"
                  }
                >
                  {coverPrePrompt.trim() && charImg.has_character_image
                    ? "已配预提示词 + 主人物参考图"
                    : coverPrePrompt.trim()
                      ? "已配前置预提示词"
                      : charImg.has_character_image
                        ? "已配主人物参考图"
                        : "待填写主人物设定"}
                </span>
              </summary>
              <CoverCharacterPresetFields
                prePrompt={coverPrePrompt}
                onPrePromptChange={(next) => {
                  setCoverPrePrompt(next);
                  setDirty(true);
                }}
                hasImage={charImg.has_character_image}
                imageVersion={charImg.character_image_v}
                disabled={!!busy}
                onImageChanged={(info) => {
                  setCharImg(info);
                  refresh?.();
                }}
                onError={setError}
              />
            </details>
            <label className="field">
              默认封面生成服务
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
                defaultChecked={settings.auto_cover}
              />
              导出后自动调用已连接的 AI 服务生成封面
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
          {busy || "保存设置"}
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
  const [prePromptDraft, setPrePromptDraft] = useState(
    data.settings.cover_pre_prompt ?? "",
  );
  const [prePromptDirty, setPrePromptDirty] = useState(false);
  const [savingPrePrompt, setSavingPrePrompt] = useState(false);
  const [prePromptNotice, setPrePromptNotice] = useState("");
  const [charImg, setCharImg] = useState({
    has_character_image: Boolean(data.has_character_image),
    character_image_v: data.character_image_v ?? 0,
  });
  useEffect(() => {
    if (!prePromptDirty) {
      setPrePromptDraft(data.settings.cover_pre_prompt ?? "");
    }
  }, [data.settings.cover_pre_prompt, prePromptDirty]);
  useEffect(() => {
    setCharImg({
      has_character_image: Boolean(data.has_character_image),
      character_image_v: data.character_image_v ?? 0,
    });
  }, [data.has_character_image, data.character_image_v]);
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
                  open={
                    !data.settings.cover_pre_prompt?.trim() &&
                    !charImg.has_character_image
                  }
                >
                  <summary className="section-head">
                    <strong>
                      <UserRound size={15} />
                      主人物 & 封面前置预提示词（全局）
                    </strong>
                    <span
                      data-song={
                        prePromptDirty
                          ? "uncertain"
                          : prePromptDraft.trim() || charImg.has_character_image
                            ? "matched"
                            : "pending"
                      }
                    >
                      {prePromptDirty
                        ? "未保存"
                        : prePromptDraft.trim() || charImg.has_character_image
                          ? "已生效"
                          : "点此配置主人物"}
                    </span>
                  </summary>
                  <CoverCharacterPresetFields
                    prePrompt={prePromptDraft}
                    onPrePromptChange={(next) => {
                      setPrePromptDraft(next);
                      setPrePromptDirty(true);
                      setPrePromptNotice("");
                    }}
                    hasImage={charImg.has_character_image}
                    imageVersion={charImg.character_image_v}
                    disabled={readOnly || savingPrePrompt}
                    onImageChanged={(info) => {
                      setCharImg(info);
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
                          const res = await api.saveCoverPreset(prePromptDraft);
                          setPrePromptDraft(res.cover_pre_prompt);
                          setPrePromptDirty(false);
                          setPrePromptNotice(
                            "全局前置预提示词已保存，现在点击下方生成封面即可按最新人物设定出图。",
                          );
                          refresh();
                        } catch (err) {
                          setError(errorText(err));
                        } finally {
                          setSavingPrePrompt(false);
                        }
                      }}
                    >
                      {savingPrePrompt ? "保存中…" : "保存全局前置预提示词"}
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
