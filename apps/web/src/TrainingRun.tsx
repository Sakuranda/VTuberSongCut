import { useState } from "react";
import {
  ArrowRight,
  CheckCircle2,
  Cpu,
  Play,
  SlidersHorizontal,
} from "lucide-react";
import type {
  ModelCatalog,
  ModelInfo,
  TrainingDataset,
  TrainingJob,
  TrainingSettings,
} from "./api";
import type { TrainingMode } from "./training";
import { durationText, trainingReadiness } from "./training";

const defaults: TrainingSettings = {
  device: "auto",
  steps: 2000,
  batch_size: 2,
  window_s: 32,
  val_every: 100,
  lr: 0.0003,
  seed: 42,
  warmup: 100,
};
const fields = [
  { key: "steps", label: "训练步数", min: 1, max: 50000, step: 1 },
  { key: "batch_size", label: "每批样本数", min: 1, max: 32, step: 1 },
  { key: "window_s", label: "采样秒数", min: 1.28, max: 192, step: 0.32 },
  { key: "val_every", label: "每隔几步验证", min: 1, max: 10000, step: 1 },
  { key: "lr", label: "学习率", min: 1e-7, max: 0.1, step: 0.0001 },
  { key: "seed", label: "随机种子", min: 0, max: 4294967295, step: 1 },
  { key: "warmup", label: "预热步数", min: 0, max: 10000, step: 1 },
] as const;
const jobStatus: Record<TrainingJob["status"], string> = {
  queued: "等待中",
  running: "训练中",
  succeeded: "已完成",
  failed: "失败",
  cancelled: "已取消",
  interrupted: "已中断",
};
const stageLabels: Record<string, string> = {
  queued: "等待准备",
  preparing: "准备音频与标注",
  training: "训练与验证",
  registering: "保存模型",
  finished: "训练结束",
};

export function TrainingRun({
  dataset,
  mode,
  onMode,
  disabled,
  pending,
  running,
  catalog,
  onStart,
}: {
  dataset: TrainingDataset;
  mode: TrainingMode;
  onMode: (value: TrainingMode) => void;
  disabled: boolean;
  pending: boolean;
  running: boolean;
  catalog: ModelCatalog | null;
  onStart: (value: TrainingSettings) => void;
}) {
  const [settings, setSettings] = useState(defaults);
  const invalid = fields.find(({ key, min, max, step }) => {
    const value = settings[key];
    return (
      !Number.isFinite(value) ||
      value < min ||
      value > max ||
      (step === 1 && !Number.isInteger(value))
    );
  });
  const reasons = trainingReadiness(dataset, mode);
  if (pending) reasons.unshift("还有未提交的选区，请先添加、更新或清空。");
  const device = catalog?.devices.find((item) => item.id === settings.device);
  if (device && !device.available)
    reasons.push("所选设备不可用，请在训练设置中选择自动或 CPU。");
  if (invalid)
    reasons.push(
      `${invalid.label}应为 ${invalid.min}–${invalid.max}${invalid.step === 1 ? " 的整数" : ""}。`,
    );
  if (!catalog?.engine_ready)
    reasons.push(catalog?.engine_error || "请检查训练环境是否就绪。");
  let singing = 0;
  let other = 0;
  for (const sample of dataset.samples) {
    for (const region of sample.regions) {
      if (region.label === "target") singing += region.end_ms - region.start_ms;
      else other += region.end_ms - region.start_ms;
    }
  }

  return (
    <section className="panel train-run">
      <h3>
        <Cpu size={17} />
        训练模型
      </h3>
      <div className="train-mode" role="group" aria-label="训练方式">
        <button
          disabled={disabled}
          aria-pressed={mode === "segments"}
          onClick={() => onMode("segments")}
        >
          仅用选段
        </button>
        <button
          disabled={disabled}
          aria-pressed={mode === "full"}
          onClick={() => onMode("full")}
        >
          整场复核
        </button>
      </div>
      <p className="train-muted">
        {mode === "segments"
          ? "空白处不参与训练。每类留约 20% 做验证，同场录播的分数仅供参考。"
          : "用不同录播分别训练和验证。请标全主播演唱，没标的部分都算其他声音。"}
      </p>
      <div className="train-totals">
        <div>
          <span>主播唱歌</span>
          <strong>{durationText(singing)}</strong>
        </div>
        <div>
          <span>已标其他声音</span>
          <strong>{durationText(other)}</strong>
        </div>
      </div>
      <details className="train-advanced">
        <summary>
          <SlidersHorizontal size={15} />
          训练设置{" "}
          <span>
            {settings.device === "auto"
              ? "自动"
              : settings.device.toUpperCase()}{" "}
            · {settings.steps} 步
          </span>
        </summary>
        <div>
          <label>
            运行设备
            <select
              disabled={disabled || running}
              value={settings.device}
              onChange={(event) =>
                setSettings({
                  ...settings,
                  device: event.target.value as TrainingSettings["device"],
                })
              }
            >
              {!catalog?.devices.length && (
                <option value="auto">自动选择</option>
              )}
              {catalog?.devices.map((item) => (
                <option
                  key={item.id}
                  value={item.id}
                  disabled={!item.available}
                >
                  {item.label}
                  {!item.available && "（不可用）"}
                </option>
              ))}
            </select>
          </label>
          {fields.map((field) => (
            <label key={field.key}>
              {field.label}
              <input
                type="number"
                min={field.min}
                max={field.max}
                step={field.step}
                disabled={disabled || running}
                value={
                  Number.isNaN(settings[field.key]) ? "" : settings[field.key]
                }
                onChange={(event) =>
                  setSettings({
                    ...settings,
                    [field.key]: event.target.valueAsNumber,
                  })
                }
              />
            </label>
          ))}
        </div>
        <button
          className="train-quiet"
          disabled={disabled || running}
          onClick={() => setSettings(defaults)}
        >
          恢复默认设置
        </button>
      </details>
      {reasons.length ? (
        <div className="train-hints">
          {reasons.map((reason) => (
            <p key={reason}>{reason}</p>
          ))}
        </div>
      ) : (
        <p className="train-ready">
          <CheckCircle2 size={15} />
          标注已就绪
        </p>
      )}
      <button
        className="primary"
        disabled={disabled || running || !!reasons.length}
        onClick={() => onStart(settings)}
      >
        <Play size={15} />
        {running ? "已有训练进行中" : "开始训练模型"}
      </button>
    </section>
  );
}

export function TrainingProgress({
  trial,
  job,
  disabled,
  onCancel,
  onUseModel,
}: {
  job: TrainingJob;
  trial?: boolean;
  disabled: boolean;
  onCancel: (id: string) => void;
  onUseModel: (model: ModelInfo) => void;
}) {
  const latest = job.history.at(-1);
  const percent = (value: unknown) =>
    typeof value === "number" && Number.isFinite(value)
      ? (value * 100).toFixed(1) + "%"
      : "—";
  const running = job.status === "running" || job.status === "queued";
  const model = job.model;
  return (
    <article className="train-job">
      <div className="train-row">
        <strong>{stageLabels[job.stage] || job.stage}</strong>
        <span>{jobStatus[job.status]}</span>
      </div>
      {job.status === "succeeded" && model && (
        <>
          <strong>{model.name}</strong>
          <button
            className="primary"
            disabled={disabled}
            onClick={() => onUseModel(model)}
          >
            {trial ? "选一场未训练录播试切" : "用此模型去切歌"}{" "}
            <ArrowRight size={16} />
          </button>
          <p className="train-muted">建议用一场新录播检查误切和漏歌。</p>
        </>
      )}
      <p
        className={job.error ? "training-inline-error" : "train-muted"}
        role={job.error ? "alert" : undefined}
      >
        {job.error || job.message}
      </p>
      <progress
        value={Math.max(0, Math.min(1, job.progress))}
        max={1}
        aria-label="训练总进度"
      />
      <span>
        {Math.round(job.progress * 100)}% · {job.step} / {job.total_steps} 步 ·{" "}
        {job.mode === "segments" ? "仅用选段" : "整场复核"}
      </span>
      {latest && (
        <details>
          <summary>第 {latest.step} 步验证结果</summary>
          <div className="train-metrics">
            <div>
              精确率 <b>{percent(latest.frame_precision)}</b>
            </div>
            <div>
              召回率 <b>{percent(latest.frame_recall)}</b>
            </div>
            <div>
              帧级 F1 <b>{percent(latest.frame_f1)}</b>
            </div>
          </div>
          <p>精确率低时容易误切，召回率低时容易漏歌。这些数值按时间帧统计。</p>
          <details>
            <summary>原始指标</summary>
            <pre>{JSON.stringify(latest, null, 2)}</pre>
          </details>
          <p>
            {job.mode === "segments"
              ? "来自同批选段留出的约 20%，分数仅供参考。"
              : "结果来自独立验证录播，建议再用新录播测试。"}
          </p>
        </details>
      )}
      <details>
        <summary>查看训练日志</summary>
        <pre>{job.log_tail || "等待训练进程输出日志…"}</pre>
      </details>
      {running && (
        <button
          className="secondary"
          disabled={disabled}
          onClick={() => onCancel(job.id)}
        >
          取消这次训练
        </button>
      )}
    </article>
  );
}
