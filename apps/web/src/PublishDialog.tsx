import { useEffect, useRef, useState } from "react";
import { Camera, Download, Scissors, Send, Sparkles } from "lucide-react";
import { api } from "./api";
import type { Draft, Project, PublishFields, Publishing } from "./api";
import { Modal } from "./Output";
import { errorText } from "./RecordingLibrary";
import {
  activeDraft,
  draftStatus,
  finalDraft,
  localSchedule,
  reviewIssue,
  splitTags,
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
            <option value={2}>转载</option>
            <option value={1}>自制</option>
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
                ? "留空时尝试使用录播对应的直播间地址"
                : "粘贴直播间或原视频地址"
            }
          />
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
        Codex 封面提示词
        <textarea
          name="cover_prompt"
          rows={3}
          defaultValue={values.cover_prompt}
        />
      </label>
    </>
  );
}

function useChanges(onClose: () => void) {
  const [dirty, setDirty] = useState(false);
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  useEffect(() => {
    if (!dirty) return;
    const warn = (e: BeforeUnloadEvent) => e.preventDefault();
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [dirty]);
  function close() {
    if (!busy && (!dirty || window.confirm("放弃本次未保存的修改？")))
      onClose();
  }
  return { dirty, setDirty, busy, setBusy, error, setError, close };
}
type Props = { data: Publishing; onClose: () => void };
export function PublishSettings({ data, onClose }: Props) {
  const { settings } = data;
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
        auto_cover: fields.has("auto_cover"),
      });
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
            <label className="field">
              标题模板
              <input
                name="title_template"
                required
                defaultValue={settings.title_template}
              />
              <small>
                可用变量 {"{performer}"} 主播、{"{title}"} 歌名、{"{date}"}{" "}
                日期、{"{source}"} 录播名、{"{start}"} 起点
              </small>
            </label>
            <CommonFields values={settings} data={data} defaults />
            <label className="publish-check">
              <input
                type="checkbox"
                name="auto_cover"
                defaultChecked={settings.auto_cover}
              />
              导出后自动调用 Codex 生成封面
            </label>
            {!data.codex && (
              <p className="hint">Codex 暂不可用。复核时可以使用视频截图。</p>
            )}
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
  const { dirty, setDirty, busy, setBusy, error, setError, close } =
    useChanges(onClose);
  const [draft, setDraft] = useState(initial);
  const [project, setProject] = useState<Project | null>(null);
  const [projectError, setProjectError] = useState("");
  const form = useRef<HTMLFormElement>(null);
  const latest = data.items.find((d) => d.id === draft.id);
  const changed = latest && latest.revision > draft.revision;
  useEffect(() => {
    if (!busy && !dirty && changed) setDraft(latest);
  }, [busy, dirty, changed, latest]);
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
  }, [draft.project_id, draft.revision]);
  const clip = project?.clips.find((c) => c.id === draft.clip_id);
  const stale =
    !!project &&
    (project.revision !== draft.project_revision ||
      clip?.start_ms !== draft.start_ms ||
      clip?.end_ms !== draft.end_ms);
  const issue = reviewIssue(draft, data, project);
  const readOnly =
    !!busy || activeDraft(draft) || finalDraft(draft) || !!changed;
  const account = data.accounts.find((a) => a.id === draft.account);
  async function act(
    action: "save" | "prepare" | "frame" | "cover" | "submit" | "edit",
  ) {
    if (busy || (readOnly && action !== "edit") || !form.current) return;
    if (action === "submit") {
      if (dirty || issue) return;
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
    setError("");
    setBusy(
      {
        save: "保存中…",
        prepare: "准备成片…",
        frame: "截取封面…",
        cover: "请求生成封面…",
        submit: "提交中…",
        edit: "打开剪辑台…",
      }[action],
    );
    try {
      let current = draft;
      if (dirty) {
        const fields = new FormData(form.current);
        const time = String(fields.get("scheduled_at"));
        current = await api.saveDraft(draft.id, {
          ...commonValues(fields),
          revision: draft.revision,
          title: String(fields.get("title")).trim(),
          scheduled_at: time
            ? Math.floor(new Date(time).getTime() / 1000)
            : null,
        });
        setDraft(current);
        setDirty(false);
      }
      if (action === "edit") {
        if (await onEdit(current)) onClose();
        else setError("无法打开原始录播，请检查剪辑工作区的提示。");
        return;
      }
      if (action === "prepare" && project)
        current = await api.prepareDraft(project, draft.clip_id);
      if (action === "frame" || action === "cover")
        current = await api.generateCover(current, action);
      if (action === "submit") current = await api.submitDraft(current);
      setDraft(current);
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
    (stale || !draft.has_video || draft.status === "failed");
  const canCover = !!clip && !readOnly && draft.has_video && !stale;
  return (
    <Modal title="复核投稿" onClose={close}>
      <div className="dialog-body publish-review">
        <div className="publish-media">
          <div className="section-head">
            <h3>{draftStatus[draft.status]}</h3>
            {draft.has_video && (
              <a href={api.draftAsset(draft, "video")} download>
                <Download size={14} />
                下载 MP4
              </a>
            )}
          </div>
          {draft.has_video ? (
            <video
              controls
              preload="metadata"
              src={api.draftAsset(draft, "video")}
            />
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
              disabled={!clip || !!busy || !!changed || activeDraft(draft)}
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
          <h3>投稿封面</h3>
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
          <div className="nas-actions">
            <button disabled={!canCover} onClick={() => void act("frame")}>
              <Camera size={15} />
              使用视频截图
            </button>
            <button
              disabled={!data.codex || !canCover}
              onClick={() => void act("cover")}
            >
              <Sparkles size={15} />
              {draft.has_cover ? "重新生成" : "生成封面"}
            </button>
          </div>
          {!data.codex && (
            <p className="hint">Codex 暂不可用，可用视频截图作为封面。</p>
          )}
        </div>
        <form
          key={draft.id + ":" + draft.revision}
          ref={form}
          onChange={() => setDirty(true)}
          onSubmit={(e) => e.preventDefault()}
        >
          <fieldset className="publish-fields" disabled={readOnly}>
            <label className="field">
              投稿标题（最多 80 字）
              <input name="title" required defaultValue={draft.title} />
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
              : dirty
                ? "请保存更改后再确认投稿。"
                : issue || "确认后会真实投递到 B 站。")}
        </span>
        {finalDraft(draft) ? (
          <button onClick={close}>关闭</button>
        ) : (
          <>
            <button
              disabled={!dirty || readOnly}
              onClick={() => void act("save")}
            >
              保存稿件
            </button>
            <button
              className="primary"
              disabled={readOnly || dirty || !!issue || !!projectError}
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
