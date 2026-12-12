"""Separate ML interpreter: build original log-mel inputs, invoke original train.py."""
from __future__ import annotations

import hashlib
import json
import math
import os
from pathlib import Path
import subprocess
import sys

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from studio.runtime import worker_command


def atomic_json(path, value):
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")
    temporary.replace(path)


def verify_source(sample):
    source = Path(sample["path"])
    digest = hashlib.sha256()
    with source.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    if digest.hexdigest() != sample["sha256"]:
        raise RuntimeError(f"素材已变化，请重新上传并复核：{sample['name']}")
    return source


def segment_features(sample, start_ms, frames, frontend):
    """Seek before decode and compute log-mel independently across split boundaries."""
    import torch
    cfg = frontend.cfg
    output_ms = int(1000 / cfg.output_frame_rate)
    command = [os.environ.get("AUTOSLICER_FFMPEG") or "ffmpeg", "-nostdin", "-v", "error",
               "-ss", f"{start_ms}ms", "-i", sample["path"], "-t", f"{frames * output_ms}ms",
               "-map", "0:a:0", "-ac", "1", "-ar", str(cfg.sample_rate), "-f", "f32le", "-"]
    audio = subprocess.run(command, capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
    location = f"「{sample['name']}」从 {start_ms / 1000:g} 秒开始的选段"
    if audio.returncode:
        raise RuntimeError(f"{location}无法读取音轨：" + audio.stderr.decode("utf-8", "replace")[-500:])
    steps = frames * cfg.time_pool
    # STFT centers are one hop apart, with reflection padding at both ends.
    if len(audio.stdout) < (steps - 1) * cfg.hop_length * 4:
        raise RuntimeError(f"{location}音轨长度不足，请缩短标注后重试")
    waveform = torch.frombuffer(bytearray(audio.stdout), dtype=torch.float32)
    mel = frontend(waveform)[0, :, :steps].to(torch.float16)
    if not torch.isfinite(mel).all():
        raise RuntimeError(f"{location}音频特征无效")
    return mel.numpy()


def prepare_segments(directory, samples, plan):
    import numpy as np
    from features import LogMel
    frontend = LogMel()
    cfg = frontend.cfg
    by_id = {sample["id"]: sample for sample in samples}
    verified = set()
    manifests = {}
    total = sum(item["frames"] for item in plan)
    done = 0
    for split in ("train", "validation"):
        items = [item for item in plan if item["split"] == split]
        count = sum(item["frames"] for item in items)
        mel_path = directory / "features" / f"{split}.mel.npy"
        label_path = directory / "features" / f"{split}.labels.npy"
        mel = np.lib.format.open_memmap(mel_path, mode="w+", dtype=np.float16, shape=(cfg.n_mels, count * cfg.time_pool))
        labels = np.empty(count, dtype=np.float32)
        offset = 0
        for item in items:
            sample = by_id[item["sample_id"]]
            if sample["id"] not in verified:
                atomic_json(directory / "progress.json", dict(stage="preparing", message=f"校验录播：{sample['name']}",
                                                              progress=.2 * done / total))
                verify_source(sample)
                verified.add(sample["id"])
            # Cap raw audio and STFT working memory even for a very long selection.
            chunk = int(64 * cfg.output_frame_rate)
            for first in range(0, item["frames"], chunk):
                start_ms = item["start_ms"] + first * int(1000 / cfg.output_frame_rate)
                frames = min(chunk, item["frames"] - first)
                atomic_json(directory / "progress.json", dict(stage="preparing", message=f"提取选段特征：{sample['name']}",
                                                              progress=.2 * done / total))
                mel[:, offset * cfg.time_pool:(offset + frames) * cfg.time_pool] = segment_features(
                    sample, start_ms, frames, frontend)
                labels[offset:offset + frames] = item["target"]
                offset += frames
                done += frames
        mel.flush()
        np.save(label_path, labels)
        manifests[split] = [dict(mel=str(mel_path), label=str(label_path), vod=split)]
    return manifests


def prepare_full(directory, samples):
    import numpy as np
    from features import extract_logmel_file
    manifests = {"train": [], "validation": []}
    cache = directory / "features"
    for index, sample in enumerate(samples):
        atomic_json(directory / "progress.json", dict(stage="preparing", message=f"提取特征 {index + 1}/{len(samples)}：{sample['name']}", progress=.2 * index / len(samples)))
        source = verify_source(sample)
        if not sample["reviewed"]:
            raise RuntimeError("训练快照含未复核素材")
        # CPU features are reproducible across CPU/MPS/CUDA training devices.
        mel = extract_logmel_file(source, device="cpu")
        if mel.ndim != 2 or mel.shape[0] != 80 or not np.isfinite(mel).all():
            raise RuntimeError(f"素材特征无效：{sample['name']}")
        n_frames = min(mel.shape[1] // 16, int(sample["duration_ms"] * 3.125 / 1000))
        if n_frames < 2:
            raise RuntimeError(f"素材太短，无法生成有效训练帧：{sample['name']}")
        # Cropping to a multiple of 16 keeps label and convolution frame grids exact.
        mel = mel[:, :n_frames * 16]
        centers = (np.arange(n_frames) + .5) * 1000 / 3.125
        labels = np.zeros(n_frames, dtype=np.float32)
        for region in sample["regions"]:
            if region["label"] == "target":
                labels[(centers >= region["start_ms"]) & (centers < region["end_ms"])] = 1
        mel_path, label_path = cache / f"{sample['id']}.mel.npy", cache / f"{sample['id']}.labels.npy"
        np.save(mel_path, mel)
        np.save(label_path, labels)
        manifests[sample["split"]].append(dict(mel=str(mel_path), label=str(label_path), vod=sample["id"]))
    return manifests


def main(snapshot_path):
    snapshot_path = Path(snapshot_path).resolve()
    directory = snapshot_path.parent
    snapshot = json.loads(snapshot_path.read_text(encoding="utf-8"))
    upstream = Path(snapshot["upstream"])
    if not (upstream / "src/train.py").is_file():
        raise RuntimeError("找不到原版训练入口，请先完成 AutoSlicer 安装")
    sys.path.insert(0, str(upstream / "src"))
    import numpy as np
    import torch
    # A modest thread count avoids oversubscription during local CPU training.
    torch.set_num_threads(min(4, os.cpu_count() or 1))
    config, dataset = snapshot["settings"], snapshot["dataset"]
    (directory / "features").mkdir(exist_ok=True)
    samples = dataset["samples"]
    if snapshot.get("mode", "full") == "segments":
        manifests = prepare_segments(directory, samples, snapshot["segments"])
    else:
        manifests = prepare_full(directory, samples)
    for split, items in manifests.items():
        all_labels = np.concatenate([np.load(item["label"]) for item in items])
        if not (np.any(all_labels == 1) and np.any(all_labels == 0)):
            raise RuntimeError(f"{split} 特征对齐后缺少正样本或负样本，请扩大有效标注区间")
        atomic_json(directory / f"manifest_{split}.json", items)
    atomic_json(directory / "progress.json", dict(stage="training", message="正在学习目标主播的演唱特征", progress=.2))
    command = worker_command("train", ["--model", "crnn", "--classes", "1",
               "--run-name", "model", "--manifest", str(directory / "manifest_train.json"),
               "--val-manifest", str(directory / "manifest_validation.json"), "--input-type", "mel", "--out-fps", "3.125"], repository=upstream)
    for name in ("device", "steps", "batch_size", "num_workers", "window_s", "val_every", "lr", "seed", "warmup"):
        command.extend(["--" + name.replace("_", "-"), str(config[name])])
    # Available only to direct test fixtures, never accepted by the service API.
    if "_test_model_kwargs" in snapshot:
        command.extend(["--model-kwargs", json.dumps(snapshot["_test_model_kwargs"])])
    environment = os.environ.copy()
    environment.setdefault("OMP_NUM_THREADS", "4")
    environment.setdefault("MKL_NUM_THREADS", "4")
    result = subprocess.run(command, cwd=directory, env=environment, creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
    if result.returncode:
        raise RuntimeError(f"原版训练程序退出，代码 {result.returncode}")
    checkpoint = directory / "runs/model/best.pt"
    payload = torch.load(checkpoint, map_location="cpu", weights_only=True)
    state = payload.get("model", {})
    if not state or not all(torch.isfinite(tensor).all().item() for tensor in state.values()):
        raise RuntimeError("训练权重包含非有限数值，未登记模型")
    metrics = payload.get("metrics", {})
    if not all(not isinstance(value, (int, float)) or math.isfinite(value) for value in metrics.values()):
        raise RuntimeError("训练指标包含非有限数值，未登记模型")
    if payload.get("args", {}).get("classes") != 1:
        raise RuntimeError("训练模型分类语义不匹配")
    atomic_json(directory / "result.json", dict(checkpoint_path=str(checkpoint), metrics=metrics, verified_finite=True,
                                               best_step=payload.get("step"), scope="target-vs-rest"))


if __name__ == "__main__":
    main(sys.argv[1])
