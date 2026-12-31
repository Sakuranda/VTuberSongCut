import { useEffect, useRef, useState } from "react";
import { api, ApiError } from "./api";
import type {
  Capabilities,
  CharacterProfile,
  Clip,
  DetectorDevice,
  Draft,
  ExportSettings,
  Job,
  Project,
} from "./api";
import type { FileUploadState } from "./UploadFeedback";
import {
  locksEditor,
  mergeBackgroundChanges,
  scopedModel,
  modelKey,
  normalizeProject,
  validateProject,
} from "./editing";
import { resolveItemCharacterId } from "./recordings";
import { usePolling } from "./usePolling";

export const jobRunning = (job: Job) =>
  job.status === "queued" || job.status === "running";
const message = (err: unknown) =>
  err instanceof Error ? err.message : "操作失败，请重试";

export function useRecording(
  active: boolean,
  drafts: Draft[] = [],
  onSaved?: () => void,
  characters: CharacterProfile[] = [],
  initialProject?: string,
  browseCharacter = "",
) {
  const [projects, setProjects] = useState<Project[]>([]);
  const [project, setProject] = useState<Project | null>(null);
  const [jobs, setJobs] = useState<Job[]>([]);
  const [capabilities, setCapabilities] = useState<Capabilities | null>(null);
  const [busy, setBusy] = useState("正在连接工作台");
  const [error, setError] = useState("");
  const [conflict, setConflict] = useState(false);
  const [songConflict, setSongConflict] = useState<Project | null>(null);
  const [pollError, setPollError] = useState(false);
  const [invalidTime, setInvalidTime] = useState(false);
  const [saving, setSaving] = useState(false);
  const [saveFailed, setSaveFailed] = useState(false);
  const [uploadState, setUploadState] = useState<FileUploadState | null>(null);
  const owner = (item: Project) =>
    resolveItemCharacterId(
      item.character_id ?? undefined,
      item.source_name,
      characters,
    );
  const key = modelKey(project ? owner(project) : browseCharacter);
  const [preferences, setPreferences] = useState<Record<string, string>>({});
  function preference(key: string) {
    try {
      return preferences[key] ?? localStorage.getItem(key);
    } catch {
      return preferences[key] ?? null;
    }
  }
  const preferred = preference(key);
  const [device, setDevice] = useState<DetectorDevice>("auto");
  const pending = useRef<Promise<void> | null>(null);
  const current = useRef<Project | null>(null);
  const baseline = useRef<Project | null>(null);
  const runningJob = jobs.find(jobRunning);
  const dirty = project !== baseline.current;
  const locked = !!busy || locksEditor(runningJob);
  const blocked = !!busy || !!runningJob || conflict || invalidTime;
  const reviewRevision = drafts.reduce(
    (version, d) =>
      d.project_id === project?.id
        ? Math.max(version, d.project_revision)
        : version,
    0,
  );

  function apply(value: Project) {
    current.current = value;
    setProject(value);
  }
  function accept(raw: Project) {
    const p = normalizeProject(raw);
    baseline.current = p;
    apply(p);
    setProjects((list) => [p, ...list.filter((other) => other.id !== p.id)]);
    setConflict(false);
    setSongConflict(null);
    setSaveFailed(false);
  }
  function mergeUpdate(fresh: Project, submitted = current.current) {
    const base = baseline.current;
    const local = current.current;
    if (!base || !local || !submitted) return null;
    const merged = mergeBackgroundChanges(base, local, fresh);
    const retry =
      submitted === local
        ? merged
        : mergeBackgroundChanges(base, submitted, fresh);
    if (!merged || !retry) {
      setSongConflict(
        mergeBackgroundChanges(base, local, fresh, "keep-local-song")
          ? fresh
          : null,
      );
      return null;
    }
    baseline.current = fresh;
    apply(merged);
    return retry;
  }
  function keepSongEdits() {
    const base = baseline.current;
    const local = current.current;
    if (!base || !local || !songConflict) return;
    const merged = mergeBackgroundChanges(
      base,
      local,
      songConflict,
      "keep-local-song",
    );
    if (!merged) return;
    accept(songConflict);
    apply(merged);
    setError("");
  }
  function edit(patch: Partial<Project>) {
    if (current.current) apply({ ...current.current, ...patch });
  }
  function chooseModel(id: string | null) {
    try {
      localStorage.setItem(key, id ?? "");
    } catch {
      /* Storage may be disabled in an embedded browser. */
    }
    setPreferences((prev) => ({ ...prev, [key]: id ?? "" }));
    if (!locked) edit({ detector_model_id: id });
  }
  function chooseDevice(next: DetectorDevice) {
    setDevice(next);
    edit({ detector_device: next });
  }
  function fail(reason: unknown) {
    setError(message(reason));
  }
  async function save(): Promise<Project | null> {
    if (invalidTime) throw new Error("请先修正片段的起止时间。");
    if (conflict) throw new Error("其他窗口已修改这份录播，请先处理版本冲突。");
    if (pending.current) await pending.current;
    const base = baseline.current;
    const draft = current.current;
    if (!base || !draft || draft === base) return draft;
    const issue = validateProject(draft);
    if (issue) throw new Error(issue);
    setSaveFailed(false);
    setSaving(true);
    // A late response must never overwrite changes made while saving.
    let submitted = draft;
    const task = api
      .save(draft)
      .catch(async (reason) => {
        if (!(reason instanceof ApiError) || reason.status !== 409) throw reason;
        // A preview or recognition may have landed just before autosave.
        // Retry the original edit once, leaving any newer keystrokes unsaved.
        const fresh = normalizeProject(await api.project(draft.id));
        if (baseline.current !== base) throw reason;
        const retry = mergeUpdate(fresh, draft);
        if (!retry) throw reason;
        submitted = retry;
        return api.save(retry);
      })
      .then((raw) => {
        if (current.current?.id !== draft.id) return;
        if (current.current === submitted) accept(raw);
        else {
          baseline.current = normalizeProject(raw);
          apply({ ...current.current, revision: raw.revision });
        }
        onSaved?.();
      })
      .catch((reason) => {
        setSaveFailed(true);
        if (reason instanceof ApiError && reason.status === 409)
          setConflict(true);
        throw reason;
      })
      .finally(() => {
        pending.current = null;
        setSaving(false);
      });
    pending.current = task;
    await task;
    return current.current;
  }
  useEffect(() => {
    // Recognizing or correcting a song writes the title back to its clip.
    // A reply arriving after a local edit must never revert that edit.
    if (
      !active ||
      !project ||
      project.revision >= reviewRevision ||
      busy ||
      dirty ||
      invalidTime
    )
      return;
    const ctrl = new AbortController();
    api
      .project(project.id, ctrl.signal)
      .then((fresh) => {
        if (
          !ctrl.signal.aborted &&
          current.current === project &&
          current.current === baseline.current &&
          fresh.revision > project.revision
        )
          accept(fresh);
      })
      .catch((err) => {
        if (!ctrl.signal.aborted) fail(err);
      });
    return () => ctrl.abort();
  }, [active, project, reviewRevision, busy, dirty, invalidTime]);
  useEffect(() => {
    if (
      !dirty ||
      locked ||
      invalidTime ||
      conflict ||
      saveFailed ||
      saving ||
      !project ||
      validateProject(project)
    )
      return;
    const timer = setTimeout(() => void save().catch(fail), 950);
    return () => clearTimeout(timer);
  }, [project, dirty, locked, invalidTime, conflict, saving, saveFailed]);
  useEffect(() => {
    const warn = (event: BeforeUnloadEvent) => {
      if (
        current.current !== baseline.current ||
        busy === "导入录播" ||
        invalidTime
      )
        event.preventDefault();
    };
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [busy, invalidTime]);

  async function guarded(title: string, work: () => Promise<void>) {
    setBusy(title);
    setError("");
    try {
      await work();
    } catch (reason) {
      fail(reason);
    } finally {
      setBusy("");
    }
  }
  async function open(id: string, fromLibrary = false, trialModel?: string) {
    if (
      conflict &&
      !window.confirm("重新载入会丢弃本窗口未保存的修改，继续吗？")
    )
      return;
    let opened = false;
    await guarded("打开录播", async () => {
      if (!conflict) await save();
      const projectId = fromLibrary ? (await api.openRecording(id)).id : id;
      const history = await api.jobs(projectId);
      const fresh = await api.project(projectId);
      setJobs(history);
      setInvalidTime(false);
      accept(fresh);
      if (trialModel) edit({ detector_model_id: trialModel });
      setUploadState(null);
      opened = true;
    });
    return opened;
  }
  useEffect(() => {
    let stale = false;
    api
      .capabilities()
      .then((caps) => {
        if (!stale) setCapabilities(caps);
      })
      .catch((reason) => {
        if (!stale) fail(reason);
      });
    api
      .projects()
      .then(async (list) => {
        if (stale) return;
        setProjects(list);
        if (!list.length) return;
        const id =
          list.find((item) => item.id === initialProject)?.id ?? list[0].id;
        const history = await api.jobs(id).catch((reason) => {
          if (!stale) fail(reason);
          return [];
        });
        const latest = await api.project(id);
        if (!stale && !current.current) {
          setJobs(history);
          accept(latest);
        }
      })
      .catch((reason) => {
        if (!stale) fail(reason);
      })
      .finally(() => {
        if (!stale) setBusy("");
      });
    return () => {
      stale = true;
    };
  }, []);
  usePolling(
    async (signal) => {
      if (!project) return;
      try {
        const list = await api.jobs(project.id, signal);
        if (signal.aborted || current.current?.id !== project.id) return;
        const finishedPrepare = list.some(
          (job) =>
            job.status === "succeeded" &&
            job.kind === "prepare" &&
            jobs.some((old) => old.id === job.id && jobRunning(old)),
        );
        if (finishedPrepare) onSaved?.();
        const finished = list.find(
          (job) =>
            job.status === "succeeded" &&
            job.kind !== "export" &&
            jobs.some((old) => old.id === job.id && jobRunning(old)),
        );
        if (finished) {
          const fresh = normalizeProject(await api.project(project.id, signal));
          if (
            signal.aborted ||
            current.current?.id !== project.id ||
            pending.current
          )
            return;
          if (baseline.current && fresh.revision > baseline.current.revision) {
            if (current.current === baseline.current) accept(fresh);
            else if (!mergeUpdate(fresh)) setConflict(true);
          }
        }
        setJobs(list);
        setPollError(false);
      } catch {
        if (!signal.aborted) setPollError(true);
      }
    },
    active && !!project && !busy,
    runningJob ? 1000 : 10000,
    project?.id,
  );

  function upload(file: File) {
    return guarded("导入录播", async () => {
      await save();
      setUploadState({
        filename: file.name,
        phase: "uploading",
        loaded: 0,
        total: file.size,
      });
      try {
        const p = await api.upload(file, (progress) =>
          setUploadState({ ...progress, filename: file.name }),
        );
        setJobs([]);
        accept(p);
        setUploadState(null);
        // A long upload can outlive a model installation or removal.
        const catalog = await api.models().catch(() => null);
        const target = owner(p);
        const profile = characters.find((item) => item.id === target);
        const model = scopedModel(
          preference(modelKey(target)),
          target || (characters.length ? "__unassigned__" : ""),
          profile?.detector_model_id,
          catalog,
        );
        if (model || device !== "auto")
          edit({ detector_model_id: model, detector_device: device });
      } catch (reason) {
        setUploadState(
          (state) =>
            state && { ...state, phase: "failed", error: message(reason) },
        );
      }
    });
  }
  function lyrics(clip: Clip, text: string, offset: number) {
    return guarded("导入歌词", async () => {
      const p = await save();
      if (p) accept(await api.lyrics(p.id, clip.id, text, offset));
    });
  }
  function run(
    kind: "detect" | "preview" | "export",
    render?: {
      clips: Clip[];
      mode: "merge" | "separate";
      settings: ExportSettings;
    },
  ) {
    return guarded("提交任务", async () => {
      const p = await save();
      if (!p) return;
      const job =
        kind === "export" && render
          ? await api.exportSelection(
              p,
              render.clips,
              render.mode,
              render.settings,
            )
          : kind === "detect"
            ? await api.detect(p.id)
            : await api.preview(p.id, !!p.preview_file);
      setJobs((list) => [job, ...list.filter((item) => item.id !== job.id)]);
      if (job.status === "succeeded" && kind !== "export")
        accept(await api.project(p.id));
    });
  }
  return {
    project,
    projects,
    jobs,
    runningJob,
    capabilities,
    busy,
    dirty,
    saving,
    locked,
    blocked,
    invalidTime,
    setInvalidTime,
    error,
    setError,
    conflict,
    keepSongEdits: songConflict ? keepSongEdits : undefined,
    pollError,
    uploadState,
    preferred,
    device,
    chooseModel,
    reconnect: () =>
      guarded("重新连接", async () => {
        setCapabilities(await api.capabilities());
        setProjects(await api.projects());
      }),
    chooseDevice,
    open,
    upload,
    edit,
    lyrics,
    run,
    refreshJobs: async (projectId?: string) => {
      const targetId = projectId ?? current.current?.id;
      if (!targetId) return;
      const list = await api.jobs(targetId);
      if (current.current?.id === targetId) setJobs(list);
    },
    saveCurrent: save,
    save: () =>
      guarded("保存修改", async () => {
        await save();
      }),
  };
}
