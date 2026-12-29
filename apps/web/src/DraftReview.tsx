import { useState, useEffect, useRef, useMemo, type RefObject } from "react";
import { Download, Scissors, Send } from "lucide-react";
import {
  api,
  downloadLink,
  type Draft,
  type Project,
  type Publishing,
  type SongEdits,
  type Decision,
} from "./api";
import { SongEditor } from "./SongEditor";
import { SubtitleReview } from "./SubtitleReview";
import { errorText } from "./RecordingLibrary";
import { commonValues, CommonFields, useChanges } from "./PublishDialog";
import {
  activeDraft,
  draftStatus,
  finalDraft,
  localSchedule,
  reviewIssue,
  songState,
} from "./recordings";
import { formatTimecode } from "./editing";
import { reviewShortcut, auditionRange } from "./review";
import { CoverReview, useCoverEditor, type CoverAction } from "./CoverReview";

export function DraftReview({
  data,
  initial,
  guard,
  advance,
  batching,
  onEdit,
  refresh,
}: {
  data: Publishing;
  guard: RefObject<() => boolean>;
  advance: (step: number, decided?: Draft) => void;
  batching: boolean;
  initial: Draft;
  onEdit: (draft: Draft) => Promise<boolean | undefined>;
  refresh: () => void;
}) {
  const [songEdits, setSongEdits] = useState<SongEdits | null>(null);
  const [titleEdit, setTitleEdit] = useState<string | null>(null);
  const cover = useCoverEditor(initial, data);
  const {
    coverFeedback,
    draftCharId,
    draftCharName,
    prePromptDirty,
    savingPrePrompt,
    feedbackDirty,
    setFeedbackDirty,
  } = cover;
  const [tab, setTab] = useState("基本信息");
  const [subtitleDirty, setSubtitleDirty] = useState(false);

  const subtitleSave = useRef<
    ((project: Project) => Promise<Project | undefined>) | null
  >(null);
  const player = useRef<HTMLVideoElement>(null);
  const stopAt = useRef<number | null>(null);
  const { dirty, setDirty, busy, setBusy, error, setError } = useChanges(
    () => {},
    !!songEdits || prePromptDirty || subtitleDirty || feedbackDirty,
  );
  const unsaved =
    dirty || !!songEdits || prePromptDirty || subtitleDirty || feedbackDirty;
  useEffect(() => {
    guard.current = () =>
      !busy &&
      !savingPrePrompt &&
      !batching &&
      (!unsaved || window.confirm("放弃本首未保存的修改？"));
    return () => {
      guard.current = () => true;
    };
  }, [busy, unsaved, guard, savingPrePrompt, batching]);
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
    if (busy || unsaved) return;
    // Identification in a sibling clip advances the project without changing
    // this draft. Keep this form and its unsaved song edits mounted.
    if (
      latest &&
      latest.revision === draft.revision &&
      (latest.project_revision > draft.project_revision ||
        latest.needs_render !== draft.needs_render)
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
    [
      draft.id,
      draft.has_video,
      draft.start_ms,
      draft.end_ms,
      draft.needs_render,
    ],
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
    ((draft.needs_render ?? project.revision !== draft.project_revision) ||
      clip?.start_ms !== draft.start_ms ||
      clip?.end_ms !== draft.end_ms);
  const issue = reviewIssue(draft, data, project);
  const readOnly =
    !!busy ||
    batching ||
    savingPrePrompt ||
    activeDraft(draft) ||
    finalDraft(draft) ||
    !!changed ||
    songState(draft) === "recognizing";
  const account = data.accounts.find((a) => a.id === draft.account);
  async function act(
    action:
      | Decision
      | "save"
      | "prepare"
      | CoverAction
      | "submit"
      | "edit"
      | "identify",
  ) {
    if (
      busy ||
      (readOnly && (action !== "edit" || unsaved)) ||
      !form.current ||
      invalidSong
    )
      return;
    if (action === "identify" && songEdits) return;
    if (action === "submit") {
      if (unsaved || issue || draft.review_decision !== "approved") return;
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
    if (dirty && !form.current.checkValidity()) {
      setTab("基本信息");
      setError("请检查必填字段和输入格式。");
      return;
    }
    const fields = dirty ? new FormData(form.current) : null;
    setError("");
    setBusy(
      {
        approved: "保留中…",
        skipped: "跳过中…",
        needs_trim: "标记中…",
        pending: "恢复中…",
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
      await cover.savePrompt();
      if (
        feedbackDirty &&
        !action.startsWith("cover-") &&
        action !== "cover" &&
        action !== "save"
      ) {
        setTab("封面");
        setError("修改意见尚未用于生成封面，请先生成或清空意见。");
        return;
      }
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
      let savedProject = project;
      if (subtitleDirty) {
        if (!project || !subtitleSave.current) return;
        setTab("歌词字幕");
        savedProject =
          (await subtitleSave.current(
            songEdits
              ? { ...project, revision: current.project_revision }
              : project,
          )) ?? null;
        if (!savedProject) return;
        setProject(savedProject);
        const updated = (
          await api.sessionDetails(draft.project_id)
        ).drafts.find((item) => item.id === draft.id);
        if (!updated) throw new Error("稿件不存在，请刷新复核队列");
        current = updated;
        setDraft(current);
      }
      if (
        action === "approved" ||
        action === "skipped" ||
        action === "needs_trim" ||
        action === "pending"
      ) {
        const decided = await api.decide(current, action);
        setDraft(decided);
        advance(1, decided);
        return;
      }
      if (action === "edit") {
        if (!(await onEdit(current)))
          setError("无法打开原始录播，请检查剪辑工作区的提示。");
        return;
      }
      if (action === "prepare" && savedProject) {
        const revision =
          songEdits && !subtitleDirty
            ? current.project_revision
            : savedProject.revision;
        current = await api.prepareDraft(
          { ...savedProject, revision },
          draft.clip_id,
        );
      }
      if (action === "identify") current = await api.identifySong(current);
      if (action === "frame")
        current = await api.generateCover(current, "frame");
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
      if (["cover", "cover-codex", "cover-antigravity"].includes(action))
        setFeedbackDirty(false);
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
  function listen(part: string) {
    const media = player.current;
    if (!media || !Number.isFinite(media.duration)) return;
    const range = auditionRange(media.duration, part);
    media.currentTime = range.start;
    stopAt.current = range.end;
    void media.play().catch((err) => setError(errorText(err)));
  }
  async function resolve(action: "confirm_submitted" | "reopen_review") {
    if (
      !window.confirm(
        "已在 biliup 核对实际入队状态？此操作只更新记录，不发起投稿。",
      )
    )
      return;
    setBusy("更新中…");
    try {
      setDraft(await api.resolveSubmission(draft, action));
      refresh();
    } catch (err) {
      setError(errorText(err));
    } finally {
      setBusy("");
    }
  }
  useEffect(() => {
    function handle(event: KeyboardEvent) {
      if (event.defaultPrevented || document.querySelector("dialog[open]"))
        return;
      const target = event.target instanceof Element ? event.target : null;
      const action = reviewShortcut(
        event,
        !!target?.closest(
          "input,textarea,select,[contenteditable]:not([contenteditable=false]),[role=textbox],video",
        ) ||
          (["Enter", " "].includes(event.key) &&
            !!target?.closest("button,a,summary")),
      );
      if (!action) return;
      event.preventDefault();
      if (action === "next" || action === "prev")
        advance(action === "next" ? 1 : -1);
      else if (action === "play") {
        stopAt.current = null;
        const media = player.current;
        if (media?.paused)
          void media.play().catch((err) => setError(errorText(err)));
        else media?.pause();
      } else if (["start", "middle", "end"].includes(action)) listen(action);
      else if (
        action === "approved" ||
        action === "skipped" ||
        action === "needs_trim" ||
        action === "edit" ||
        action === "save"
      )
        void act(action);
    }
    window.addEventListener("keydown", handle);
    return () => window.removeEventListener("keydown", handle);
  });
  return (
    <>
      <div className="publish-review">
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
            <video
              ref={player}
              controls
              preload="metadata"
              src={video}
              onTimeUpdate={(event) => {
                if (
                  stopAt.current !== null &&
                  event.currentTarget.currentTime >= stopAt.current
                ) {
                  event.currentTarget.pause();
                  stopAt.current = null;
                }
              }}
            />
          ) : (
            <div className="publish-poster">等待导出成片</div>
          )}
          <div className="hint">
            {draftCharName && (
              <span className="char-badge" data-char={draftCharId || undefined}>
                {draftCharName}
              </span>
            )}
            {draft.source_name}
            <br />
            {formatTimecode(draft.start_ms)} – {formatTimecode(draft.end_ms)}
          </div>
          <div className="nas-actions">
            {draft.has_video &&
              ["开头", "中间", "结尾"].map((label, index) => (
                <button
                  key={label}
                  onClick={() => listen(["start", "middle", "end"][index])}
                >
                  {index + 1} 听{label} 8s
                </button>
              ))}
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
              <Scissors size={15} />E 微调切点
            </button>
            {canPrepare && (
              <button className="primary" onClick={() => void act("prepare")}>
                {draft.has_video ? "重新导出 MP4" : "准备成片"}
              </button>
            )}
          </div>
          <p className="hint">
            Space 播放 / 暂停 · J 下一首 · K 上一首 · Ctrl / ⌘ + S 保存
          </p>
          {draft.status === "uncertain" && (
            <div className="banner">
              请先核对 biliup 队列，避免重复投稿。
              <div className="nas-actions">
                <button
                  disabled={!!busy}
                  onClick={() => resolve("confirm_submitted")}
                >
                  确认已入队
                </button>
                <button
                  disabled={!!busy}
                  onClick={() => resolve("reopen_review")}
                >
                  未提交，退回待复核
                </button>
              </div>
            </div>
          )}
        </div>
        <div className="publish-details">
          <div className="station-tabs">
            {["基本信息", "封面", "歌词字幕", "投稿确认"].map((label) => (
              <button
                key={label}
                aria-pressed={tab === label}
                onClick={() => setTab(label)}
              >
                {label}
              </button>
            ))}
          </div>
          <CoverReview
            editor={cover}
            hidden={tab !== "封面"}
            draft={draft}
            data={data}
            act={act}
            readOnly={readOnly}
            canCover={canCover}
            refresh={refresh}
            setError={setError}
          />
          <div hidden={tab !== "基本信息"}>
            <SongEditor
              draft={draft}
              available={!!data.song_available}
              disabled={readOnly || !clip}
              edits={songEdits}
              onChange={setSongEdits}
              onIdentify={() => void act("identify")}
            />
          </div>
          <div hidden={tab !== "歌词字幕"}>
            {finalDraft(draft) ? (
              <p>该稿件已锁定。</p>
            ) : (
              <SubtitleReview
                onDirty={setSubtitleDirty}
                saveRef={subtitleSave}
                onSaved={setProject}
                allowRender={
                  !dirty && !songEdits && !prePromptDirty && !feedbackDirty
                }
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
                  refresh();
                }}
              />
            )}
          </div>
          <form
            hidden={tab !== "基本信息"}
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
          {tab === "投稿确认" && (
            <section className="panel">
              <h3>{draft.title}</h3>
              <p>
                {account?.name} · {draft.tags.join(" / ")}
              </p>
              <p>{draft.description}</p>
              <p>
                {draft.scheduled_at
                  ? new Date(draft.scheduled_at * 1000).toLocaleString()
                  : "立即投稿"}
              </p>
              {draft.has_cover && (
                <img
                  width="100%"
                  alt="投稿封面"
                  src={api.draftAsset(draft, "cover")}
                />
              )}
              {draft.review_decision !== "approved" && <p>请先保留此歌曲。</p>}
              <button
                className="primary"
                disabled={
                  readOnly ||
                  unsaved ||
                  !!issue ||
                  !!projectError ||
                  draft.review_decision !== "approved"
                }
                onClick={() => void act("submit")}
              >
                <Send size={15} />
                确认投稿到 B 站
              </button>
            </section>
          )}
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
              ? "有新版本，请核对后再保存。"
              : invalidSong
                ? "请填写歌名，或撤销歌曲修改。"
                : unsaved
                  ? "请保存更改后再确认投稿。"
                  : issue || "确认后会真实投递到 B 站。")}
        </span>
        {changed && unsaved && (
          <button
            onClick={() => {
              if (
                window.confirm(
                  "载入新版本并保留本地表单？再次保存将以当前表单为准。",
                )
              )
                setDraft(latest);
            }}
          >
            保留输入并核对新版本
          </button>
        )}
        <button onClick={() => advance(-1)}>上一首</button>
        <button onClick={() => advance(1)}>下一首</button>
        {!finalDraft(draft) && (
          <>
            <button
              disabled={!unsaved || readOnly || invalidSong}
              onClick={() => void act("save")}
            >
              保存修改
            </button>
            <button disabled={readOnly} onClick={() => void act("needs_trim")}>
              R 标记需精剪
            </button>
            {draft.review_decision === "skipped" ? (
              <button disabled={readOnly} onClick={() => void act("pending")}>
                恢复待复核
              </button>
            ) : (
              <button disabled={readOnly} onClick={() => void act("skipped")}>
                X 跳过并下一首
              </button>
            )}
            <button
              className="primary"
              disabled={readOnly}
              onClick={() => void act("approved")}
            >
              Enter 保留并下一首
            </button>
          </>
        )}
      </footer>
    </>
  );
}
