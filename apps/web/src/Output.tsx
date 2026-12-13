import { useEffect, useRef, useState } from "react";
import type { ReactNode } from "react";
import { Check, Download, Files, ListVideo, Merge, X } from "lucide-react";
import { api, downloadLink } from "./api";
import type { Clip, ExportSettings, Job, Project } from "./api";
import {
  formatTimecode as format,
  outputNames,
  validateProject,
} from "./editing";
import { ExportControls } from "./ExportControls";
import { jobRunning } from "./useRecording";

export function Modal({
  title,
  onClose,
  children,
}: {
  title: string;
  onClose: () => void;
  children: ReactNode;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    const d = dialog.current!;
    d.showModal();
    return () => d.close();
  }, []);
  return (
    <dialog
      className="studio-dialog"
      ref={dialog}
      aria-label={title}
      onCancel={(e) => {
        e.preventDefault();
        onClose();
      }}
    >
      <header>
        <h2>{title}</h2>
        <button aria-label="关闭" className="icon-button" onClick={onClose}>
          <X size={18} />
        </button>
      </header>
      {children}
    </dialog>
  );
}
export function ExportDialog({
  project,
  clip,
  onClose,
  onExport,
  onSave,
}: {
  project: Project;
  clip: Clip;
  onClose: () => void;
  onSave: (clips: Clip[], settings: ExportSettings) => void;
  onExport: (
    clips: Clip[],
    mode: "merge" | "separate",
    settings: ExportSettings,
    remember: boolean,
  ) => void;
}) {
  const all = project.clips.slice().sort((a, b) => a.start_ms - b.start_ms);
  const [checked, setChecked] = useState([clip.id]);
  const [mode, setMode] = useState<"merge" | "separate">("merge");
  const [settings, setSettings] = useState({
    ...clip.export_settings,
    video: project.has_video && clip.export_settings.video,
    audio: !project.has_video || clip.export_settings.audio,
  });
  const [remember, setRemember] = useState(false);
  const clips = all.filter((item) => checked.includes(item.id));
  const total = clips.reduce((ms, item) => ms + item.end_ms - item.start_ms, 0);
  const merge = mode === "merge" && clips.length > 1;
  const stems = outputNames(
    project.source_name,
    merge ? clips.slice(0, 1) : clips,
    settings.filename_template,
  );
  const invalidSettings = validateProject({
    ...project,
    clips: [{ ...clip, export_settings: settings }],
  });
  const issue =
    invalidSettings ||
    (settings.video &&
    clips.some((item) => item.subtitle.enabled && !item.lyrics.length)
      ? "有片段已打开字幕却没有歌词。请导入歌词或关闭字幕。"
      : "");
  const toggle = (id: string) =>
    setChecked((prev) =>
      prev.includes(id) ? prev.filter((i) => i !== id) : [...prev, id],
    );
  const input = useRef<HTMLInputElement>(null);
  function insert(token: string) {
    const node = input.current!;
    const start = node.selectionStart ?? node.value.length;
    const end = node.selectionEnd ?? start;
    setSettings({
      ...settings,
      filename_template:
        node.value.slice(0, start) + token + node.value.slice(end),
    });
    requestAnimationFrame(() => {
      node.focus();
      node.setSelectionRange(start + token.length, start + token.length);
    });
  }
  return (
    <Modal title="导出片段" onClose={onClose}>
      <div className="export-grid dialog-body">
        <div>
          <div className="section-head">
            <h3>
              <ListVideo size={17} />
              选择片段 · {clips.length}/{all.length}
            </h3>
            <button
              className="text-action"
              onClick={() =>
                setChecked(
                  clips.length === all.length ? [] : all.map((c) => c.id),
                )
              }
            >
              {clips.length === all.length ? "清空" : "全选"}
            </button>
          </div>
          <div className="checklist">
            {all.map((c, i) => (
              <label key={c.id}>
                <input
                  type="checkbox"
                  checked={checked.includes(c.id)}
                  onChange={() => toggle(c.id)}
                />
                <span>
                  <strong>{c.title || "未命名歌曲 " + (i + 1)}</strong>
                  <code>
                    {format(c.start_ms)} – {format(c.end_ms)}
                  </code>
                </span>
              </label>
            ))}
          </div>
          {clips.length > 1 && (
            <>
              <div className="segments">
                <button aria-pressed={merge} onClick={() => setMode("merge")}>
                  <Merge size={15} />
                  合并导出
                </button>
                <button
                  aria-pressed={!merge}
                  onClick={() => setMode("separate")}
                >
                  <Files size={15} />
                  分别导出
                </button>
              </div>
              <p className="hint">
                {merge
                  ? "按录播时间拼接，文件名使用第一段的信息。"
                  : "每段单独生成文件，重名时自动加编号。"}
              </p>
            </>
          )}
          <div className="output-preview">
            <strong>文件名预览</strong>
            {stems.length ? (
              stems.map((stem) => (
                <div key={stem}>
                  {settings.video && (
                    <p>
                      {stem}.{settings.video_format}
                    </p>
                  )}
                  {settings.audio && <p>{stem}.mp3</p>}
                </div>
              ))
            ) : (
              <p>请先选择片段</p>
            )}
          </div>
        </div>
        <div className="output-config">
          <label className="field">
            文件名或命名模板
            <input
              ref={input}
              value={settings.filename_template}
              placeholder="输入文件名，不含扩展名"
              onChange={(e) =>
                setSettings({ ...settings, filename_template: e.target.value })
              }
            />
          </label>
          <div className="tokens">
            {Object.entries({
              title: "歌名",
              performer: "主播",
              artist: "原唱",
              index: "序号",
              source: "录播名",
              start: "起始时间",
            }).map(([key, title]) => (
              <button key={key} onClick={() => insert("{" + key + "}")}>
                + {title}
              </button>
            ))}
          </div>
          <span className="hint">点击插入变量，扩展名自动添加。</span>
          <ExportControls
            value={settings}
            onChange={setSettings}
            disabled={false}
            hasVideo={project.has_video}
          />
          {issue && (
            <p role="alert" className="settings-error">
              {issue}
            </p>
          )}
          {clips.length > 1 && (
            <label className="apply-settings">
              <input
                type="checkbox"
                checked={remember}
                onChange={(e) => setRemember(e.target.checked)}
              />
              将这些导出设置保存到所有勾选片段
            </label>
          )}
        </div>
      </div>
      <footer>
        <span>
          {clips.length} 段 · {format(total).slice(0, -2)}
        </span>
        <button
          disabled={!clips.length || !!invalidSettings}
          title="保存到勾选的片段，不立即导出"
          onClick={() => onSave(clips, settings)}
        >
          仅保存设置
        </button>
        <button
          className="primary"
          disabled={!clips.length || !!issue}
          onClick={() => {
            onExport(
              clips,
              merge ? "merge" : "separate",
              settings,
              clips.length === 1 || remember,
            );
          }}
        >
          <Download size={16} />
          开始导出
        </button>
      </footer>
    </Modal>
  );
}

const jobKinds: Record<string, string> = {
  export: "导出片段",
  detect: "检测演唱",
  preview: "兼容预览",
  prepare: "准备投稿成片",
};
const status = {
  queued: "排队中",
  running: "处理中",
  succeeded: "完成",
  interrupted: "中断",
  failed: "失败",
};
const mediaFile = /\.(mp4|mov|mkv|mp3)$/i;
export function JobInfo({
  job,
  compact = false,
}: {
  job: Job;
  compact?: boolean;
}) {
  const files =
    job.kind === "export"
      ? job.artifacts.filter((name) => mediaFile.test(name))
      : [];
  const extras = job.artifacts.filter((name) => !mediaFile.test(name));
  const link = (name: string) => (
    <a key={name} {...downloadLink(api.artifact(job, name), name)}>
      <Download size={14} />
      {name}
    </a>
  );
  return (
    <div className={"job-info " + job.status + (compact ? " compact" : "")}>
      <div className="job-message">
        <strong>
          {job.status === "succeeded" && <Check size={15} />}
          {jobKinds[job.kind] || job.kind} · {status[job.status]}
        </strong>
        <span>{job.message}</span>
        {jobRunning(job) && (
          <progress
            max={1}
            value={job.progress || undefined}
            aria-label="任务进度"
          />
        )}
        {!compact && job.model_name && (
          <small>
            {job.model_name} · {job.device}
          </small>
        )}
      </div>
      {!!files.length && (
        <div className="file-links">
          {(compact ? files.slice(0, 2) : files).map(link)}
          {compact && files.length > 2 && (
            <small>共 {files.length} 个文件，查看任务记录下载全部</small>
          )}
          {!compact && !!extras.length && (
            <details>
              <summary>字幕与工程文件</summary>
              {extras.map(link)}
            </details>
          )}
        </div>
      )}
    </div>
  );
}
