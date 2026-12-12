import type { TrainingDataset, TrainingRegion, TrainingSample } from "./api";

export type TrainingMode = "segments" | "full";
export const categoryKeys = [
  "target",
  "speech",
  "background",
  "other",
] as const;
export const categories = {
  target: { name: "主播唱歌", color: "#1b6dcc" },
  speech: { name: "说话聊天", color: "#af680d" },
  background: { name: "伴奏与背景声", color: "#0b807a" },
  other: { name: "他人或原唱", color: "#8550c6" },
};

export function annotationIssue(
  sample: TrainingSample,
  region: TrainingRegion,
  editing: number | null,
  mode: TrainingMode,
): string {
  const { start_ms: start, end_ms: end } = region;
  if (start < 0 || end > sample.duration_ms || start >= end)
    return "结束时间要晚于开始时间，且不能超出录播范围。";
  if (mode === "segments" && end - start < 2000)
    return "选段训练每段至少 2 秒，请再拉长一点。";
  const conflict = sample.regions.findIndex(
    (item, i) => i !== editing && start < item.end_ms && end > item.start_ms,
  );
  return conflict < 0
    ? ""
    : `与第 ${conflict + 1} 段标注重叠，请调整起止时间。`;
}

export function replaceRegion(
  sample: TrainingSample,
  editing: number | null,
  next?: TrainingRegion,
): TrainingSample {
  const regions = sample.regions.filter((_, index) => index !== editing);
  if (next) regions.push(next);
  regions.sort((a, b) => a.start_ms - b.start_ms);
  return { ...sample, regions, reviewed: false };
}

export function trainingReadiness(
  dataset: TrainingDataset,
  mode: TrainingMode,
): string[] {
  const { samples } = dataset;
  if (!samples.length) return ["先导入一份录播。"];
  if (mode === "segments") {
    let singing = false;
    let other = false;
    for (const sample of samples) {
      for (const [i, region] of sample.regions.entries()) {
        if (region.end_ms - region.start_ms < 2000)
          return [`「${sample.name}」第 ${i + 1} 段短于 2 秒，请延长或删除。`];
        if (region.label === "target") singing = true;
        else other = true;
      }
    }
    if (!singing && !other)
      return ["至少标一段主播唱歌和一段其他声音，每段 2 秒以上。"];
    if (!singing) return ["再标一段主播唱歌，至少 2 秒。"];
    if (!other) return ["再标一段说话、背景声或他人演唱，至少 2 秒。"];
    return [];
  }
  const reasons: string[] = [];
  if (new Set(samples.map((item) => item.sha256)).size < samples.length)
    reasons.push("请移除重复录播。");
  if (samples.some((sample) => !sample.reviewed))
    reasons.push("请逐份复核录播，确认没有漏标主播演唱。");
  for (const [split, name] of [
    ["train", "训练集"],
    ["validation", "验证集"],
  ]) {
    const group = samples.filter((sample) => sample.split === split);
    if (!group.length) {
      reasons.push(`请将一份独立录播设为${name}。`);
      continue;
    }
    // AutoSlicer assigns labels at 320 ms frame centres.
    let positive = 0;
    let frames = 0;
    for (const sample of group) {
      const count = Math.floor(sample.duration_ms / 320);
      frames += count;
      const edge = (ms: number) => Math.min(count, Math.ceil(ms / 320 - 0.5));
      for (const region of sample.regions) {
        if (region.label === "target")
          positive += edge(region.end_ms) - edge(region.start_ms);
      }
    }
    if (!positive || positive >= frames)
      reasons.push(`${name}需同时包含主播唱歌和其他声音。`);
  }
  return reasons;
}

export function durationText(ms: number) {
  if (ms < 60000) return `${+(ms / 1000).toFixed(2)} 秒`;
  return `${Math.floor(ms / 60000)} 分 ${Math.floor(ms / 1000) % 60} 秒`;
}
