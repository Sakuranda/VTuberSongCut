import { useState } from "react";
import { AudioLines } from "lucide-react";
import { formatTimecode } from "./editing";
import type { RefObject } from "react";
import { api } from "./api";
import type { Job, TrainingDataset, TrainingSample } from "./api";
import { OperationProgress } from "./OperationProgress";
import { usePolling } from "./usePolling";

export function TrainingPlayer({
  active,
  dataset,
  sample,
  video,
  now,
  disabled,
  onTime,
  onStop,
}: {
  active: boolean;
  dataset: TrainingDataset;
  sample: TrainingSample;
  video: RefObject<HTMLVideoElement | null>;
  now: number;
  disabled: boolean;
  onTime: (now: number) => void;
  onStop: () => void;
}) {
  const [mediaError, setMediaError] = useState(false);
  const [audioOnly, setAudioOnly] = useState(false);
  const [mediaReady, setMediaReady] = useState(false);
  const [networkError, setNetworkError] = useState(false);
  const [preview, setPreview] = useState<Job | null>(null);
  const [previewBusy, setPreviewBusy] = useState(false);
  const [previewRestored, setPreviewRestored] = useState(false);
  const [previewError, setPreviewError] = useState("");
  const [pollError, setPollError] = useState("");
  const [version, setVersion] = useState("");
  usePolling(
    async (signal) => {
      try {
        const jobs = await api.jobs(`training-media:${sample.id}`, signal);
        if (signal.aborted) return false;
        const current = jobs.find(
          (job) =>
            job.project_id === `training-media:${sample.id}` &&
            job.kind === "training_preview",
        );
        setPollError("");
        if (current) {
          setPreview(current);
          if (current.status === "succeeded") {
            setVersion(current.id);
            setMediaError(false);
            setNetworkError(false);
          }
        }
        return !!current && ["queued", "running"].includes(current.status);
      } catch {
        if (!signal.aborted) setPollError("无法更新预览进度，正在重试。");
        return true;
      } finally {
        if (!signal.aborted) setPreviewRestored(true);
      }
    },
    active,
    2000,
    `${sample.id}:${preview?.id || ""}`,
  );
  const waitingPreview =
    previewBusy ||
    (!!preview && ["queued", "running"].includes(preview.status));
  const hasPreview =
    sample.preview_available || preview?.status === "succeeded";
  const flv = /\.flv$/i.test(sample.name);
  const showCompatibility = mediaError || (flv && !hasPreview && !mediaReady);
  const previewFailed =
    preview?.status === "failed" || preview?.status === "interrupted";
  async function generatePreview() {
    setPreviewBusy(true);
    setPreviewError("");
    try {
      setPreview(await api.trainingPreview(dataset.id, sample.id));
    } catch (e) {
      setPreviewError(
        e instanceof Error ? e.message : "无法生成预览，请重试。",
      );
    } finally {
      setPreviewBusy(false);
    }
  }
  return (
    <div className="train-player">
      <div className="training-preview">
        <video
          ref={video}
          key={`${sample.id}-${version}`}
          src={`${api.trainingMedia(dataset.id, sample.id)}?preview=${version}`}
          controls
          aria-label="训练素材预览"
          tabIndex={0}
          preload="metadata"
          onPause={onStop}
          onEnded={onStop}
          onTimeUpdate={(event) =>
            onTime(Math.round(event.currentTarget.currentTime * 1000))
          }
          onError={(event) => {
            onStop();
            setMediaError(true);
            setMediaReady(false);
            setNetworkError(event.currentTarget.error?.code === 2);
          }}
          onLoadedMetadata={(event) =>
            setAudioOnly(!event.currentTarget.videoWidth)
          }
          onLoadedData={() => {
            setMediaError(false);
            setNetworkError(false);
            setMediaReady(true);
          }}
        />
        {!showCompatibility && (
          <>
            <code className="train-clock">{formatTimecode(now)}</code>
            {audioOnly && (
              <div className="train-audio">
                <AudioLines size={36} />
                音频素材
              </div>
            )}
          </>
        )}
        {showCompatibility && (
          <div className="training-media-error">
            <strong>
              {networkError
                ? "视频读取中断"
                : flv
                  ? "FLV 需要兼容预览来播放与标注"
                  : "当前浏览器无法直接播放此录播"}
            </strong>
            <p>
              {networkError
                ? "请检查服务连接后重新加载视频。"
                : "生成可播放的预览副本后继续标注，训练仍读取原始素材。"}
            </p>
            <button
              className="primary"
              disabled={disabled || waitingPreview || !previewRestored}
              onClick={() =>
                networkError ? video.current?.load() : void generatePreview()
              }
            >
              {waitingPreview
                ? "正在生成预览…"
                : !previewRestored
                  ? "正在检查预览状态…"
                  : networkError
                    ? "重新加载视频"
                    : previewFailed
                      ? "重新生成兼容预览"
                      : "生成兼容预览"}
            </button>
          </div>
        )}
      </div>
      {(previewBusy || (preview && preview.status !== "succeeded")) && (
        <OperationProgress
          title={
            previewBusy
              ? "正在提交预览任务"
              : preview?.status === "queued"
                ? "预览任务等待中"
                : preview?.status === "succeeded"
                  ? "兼容预览已生成"
                  : previewFailed
                    ? "兼容预览未完成"
                    : "正在生成兼容预览"
          }
          percent={
            previewBusy
              ? null
              : preview?.status === "succeeded"
                ? 100
                : typeof preview?.progress === "number"
                  ? Math.min(
                      99,
                      Math.floor(Math.max(0, preview.progress) * 100),
                    )
                  : null
          }
          failed={previewFailed}
          detail={
            previewBusy ? "正在连接服务…" : preview?.message || "正在准备预览…"
          }
        />
      )}
      {previewError && (
        <p className="training-inline-error" role="alert">
          {previewError}
        </p>
      )}
      {pollError && (
        <p className="training-inline-error" role="status">
          {pollError}
        </p>
      )}
    </div>
  );
}
