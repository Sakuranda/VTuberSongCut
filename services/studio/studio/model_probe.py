"""Isolated model checks and segmentation. Never enable unrestricted checkpoint loading."""
import argparse
import json
import math
import os
from pathlib import Path
import subprocess
import sys

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

try:
    from studio.adapters import rust_audio
except ImportError:
    rust_audio = None


def validate_postprocess(profile):
    """Accept only numeric overrides, keeping the checkpoint's frame grid fixed."""
    limits = {"on_threshold": 1, "off_threshold": 1, "median_s": 60,
              "min_blip_s": 600, "max_gap_s": 600, "merge_gap_s": 600,
              "min_song_s": 600, "pad_before_s": 600, "pad_after_s": 600,
              "split_long_s": 1800}
    if not isinstance(profile, dict) or profile.keys() - limits.keys():
        raise ValueError("模型含不支持的切歌参数")
    for key, value in profile.items():
        if type(value) not in (int, float) or not 0 <= value <= limits[key] or not math.isfinite(value):
            raise ValueError(f"切歌参数 {key} 必须是 0 到 {limits[key]} 之间的数值")
    if profile.get("off_threshold", .4) > profile.get("on_threshold", .6):
        raise ValueError("切歌结束阈值不能高于开始阈值")
    if "split_long_s" in profile and profile["split_long_s"] < 120:
        raise ValueError("长段切歌阈值至少为 120 秒")
    return profile


def stereo_levels(source, start, duration):
    """Mid and side RMS in 100 ms bins. Keep raw PCM memory bounded."""
    import numpy as np

    ffmpeg = os.environ.get("AUTOSLICER_FFMPEG") or "ffmpeg"
    if rust_audio is not None and os.getenv("SONGCUT_DISABLE_RUST_AUDIO") != "1":
        levels = rust_audio.compute_stereo_levels(source, start, duration, ffmpeg=ffmpeg)
        if levels is not None:
            return levels

    command = [ffmpeg, "-nostdin", "-v", "error",
               "-ss", str(start), "-i", str(source), "-t", str(duration), "-map", "0:a:0",
               "-ar", "8000", "-ac", "2", "-f", "s16le", "-"]
    blocks = []
    with subprocess.Popen(command, stdout=subprocess.PIPE) as process:
        while raw := process.stdout.read(3200 * 100):
            samples = np.frombuffer(raw, dtype="<i2")[:len(raw) // 3200 * 1600]
            stereo = samples.reshape(-1, 800, 2).astype(np.float32) / 32768
            mid = stereo.mean(axis=2)
            side = stereo[:, :, 0] - mid
            power = np.column_stack([(x * x).mean(axis=1) for x in (mid, side)])
            blocks.append(10 * np.log10(power + 1e-12))
    if process.returncode or not blocks:
        return np.empty((0, 2), dtype=np.float32)
    return np.concatenate(blocks)


def pause_splits(levels, threshold, min_song):
    """Find a dip in both voice and accompaniment between two sustained passages."""
    import numpy as np
    from scipy.ndimage import uniform_filter1d

    if len(levels) < threshold * 10 or np.max(levels[:, 1]) < -60:
        return []
    # A short quiet centre needs active stereo music on *both* sides. A mono
    # source or a quiet track alone provides no evidence for a song change.
    energy = np.maximum(levels, [-75, -80]) @ np.array([.55, .45])
    quiet = uniform_filter1d(energy, 2)
    context = uniform_filter1d(energy, 170)
    drop = np.minimum(np.roll(context, 105), np.roll(context, -105)) - quiet
    margin = math.ceil(max(min_song, threshold * .42) * 10)
    pending, cuts = [(0, len(levels))], []
    while pending:
        a, b = pending.pop()
        if b - a < max(threshold * 10, margin * 2 + 1):
            continue
        indices = np.arange(a + margin, b - margin)
        indices = indices[(quiet[indices] < -53) & (drop[indices] > 17)]
        if not len(indices):
            continue
        # Prefer balanced cuts over splitting a brief instrumental break near an edge.
        distance = abs(2 * indices - a - b) / (b - a)
        split = int(indices[np.argmax(drop[indices] - distance * 16)])
        cuts.append(split / 10)
        pending.extend(((a, split), (split, b)))
    return sorted(cuts)


def split_medleys(segments, source, threshold, min_song):
    for segment in segments:
        left = segment.copy()
        duration = segment["end"] - segment["start"]
        if duration >= threshold:
            levels = stereo_levels(source, segment["start"], duration)
            for offset in pause_splits(levels, threshold, min_song):
                cut = round(segment["start"] + offset, 2)
                yield dict(left, end=cut, cut_end=cut)
                left.update(start=cut, cut_start=cut)
        yield left


def _extension_bins(levels, confidence, forward):
    """Look outwards from an existing cut, in 100 ms bins. Never create a song."""
    import numpy as np

    if len(levels) < 60:
        return 0
    side = levels[:, 1]
    # A mono input, or padding that already reaches the pause, needs no extension.
    if np.median(side[:30]) < -56:
        return 0
    # Ignore brief rests within a song. Allow one noisy bin during a 2 s pause.
    pauses = np.flatnonzero(np.convolve(side < -65, np.ones(20), mode="valid") >= 19)
    stop = int(pauses[0]) if len(pauses) else len(side)
    if stop < 40 or np.mean(side[:stop] > -63) < .8:
        return 0
    p = confidence[:stop]
    # Require four seconds of mostly low scores before ending a weaker passage.
    low = np.flatnonzero(np.convolve(p < .35, np.ones(40), mode="valid") >= 36)
    vocal_end = int(low[0]) if len(low) else stop

    def prominent_centre(length):
        mid = levels[:length, 0]
        return np.median(mid) > -29 and np.median(mid - side[:length]) > 8

    if len(pauses) and stop <= 900:
        if vocal_end >= min(100, stop) and (not forward or stop <= 300):
            # If a long intro includes prolonged low scores, look for a
            # quieter spot near the vocal entry instead of including chatter.
            if not forward and stop > 300:
                dips = np.flatnonzero(np.convolve(p < .25, np.ones(50), mode="valid") >= 45)
                if len(dips):
                    base = int(dips[0])
                    energy = levels[base:min(stop, base + 120)].mean(axis=1)
                    return base + int(np.argmin(np.convolve(energy, np.ones(10), mode="valid"))) + 5
            return stop
        # Even a soft vocal tail may keep a strong centre channel and a
        # sustained backing track. A short score dip alone cannot end it.
        if forward and stop > 300 and np.median(p[:150]) >= .30:
            sustained = np.min(np.convolve(p, np.ones(80) / 80, mode="valid")) >= .06
            if sustained and prominent_centre(stop):
                return stop
    # With no reliable pause follow only a contiguous vocal continuation.
    # Reject diffuse background music and weak, speech-like passages.
    if forward and len(low) and 80 <= vocal_end <= 750 and prominent_centre(vocal_end):
        return vocal_end
    return 0


def refine_boundaries(segments, source, probs, frame_rate, duration):
    """Extend padding only into unused gaps, sharing each short gap's decode."""
    import numpy as np

    for left, right in zip([None, *segments], [*segments, None]):
        a = left["cut_end"] if left else 0.
        b = right["cut_start"] if right else duration
        if b - a < 6:
            continue
        # Two seconds beyond the 90 s cap are used only to verify a pause.
        bins = min(920, int((b - a) * 10))
        offsets = (np.arange(bins) + .5) / 10
        edges = []
        for segment, times in ((left, a + offsets), (right, b - offsets)):
            if not segment:
                continue
            indices = np.clip((times * frame_rate).astype(int), 0, len(probs) - 1)
            confidence = probs[indices]
            if np.median(confidence[:60]) >= .28:
                edges.append((segment, confidence))
        shared = None
        if len(edges) == 2 and b - a <= 184:
            shared = stereo_levels(source, a, b - a)
        start, end = a, b
        for segment, confidence in edges:
            forward = segment is left
            levels = shared
            if levels is None:
                levels = stereo_levels(source, a if forward else b - bins / 10, bins / 10)
            if len(levels) < bins - 1:
                continue
            outward = levels[:bins] if forward else levels[::-1][:bins]
            extra = _extension_bins(outward, confidence, forward) / 10
            if forward:
                start = round(a + extra, 2)
            else:
                end = round(b - extra, 2)
        # Conflicting continuations without a clear shared pause are ambiguous.
        if start <= end:
            if left:
                left["cut_end"] = start
            if right:
                right["cut_start"] = end


def resegment(prefix, profile):
    """Use the installed AutoSlicer algorithm without running the neural net twice."""
    import numpy as np
    from postprocess import PostProcessConfig, probs_to_segments

    path = Path(prefix + ".segments.json")
    data = json.loads(path.read_text(encoding="utf-8"))
    probs = np.load(prefix + ".probs.npy", allow_pickle=False)
    if probs.ndim != 1 or not len(probs) or not np.isfinite(probs).all():
        raise ValueError("演唱概率无效，无法切歌")
    options = validate_postprocess(profile if profile is not None else {}).copy()
    threshold = options.pop("split_long_s", None)
    config = PostProcessConfig(**options)
    if "segments" in data and "songcut_postprocess" not in data:
        data["original_segments"] = data["segments"]
    if not profile and "original_segments" in data:
        segments = [segment.copy() for segment in data["original_segments"]]
    else:
        segments = probs_to_segments(probs, config, total_duration_s=data["duration_s"])
    if threshold and data.get("input") and Path(data["input"]).is_file():
        segments = list(split_medleys(segments, data["input"], threshold, config.min_song_s))
    for left, right in zip(segments, segments[1:]):
        if left["cut_end"] > right["cut_start"]:
            # Share only the overlapping padding. Keep both vocal cores intact.
            middle = round((left["end"] + right["start"]) / 2, 2)
            boundary = min(left["cut_end"], max(right["cut_start"], middle))
            left["cut_end"] = right["cut_start"] = boundary
    if os.getenv("SONGCUT_REFINE_BOUNDARIES") == "1" and data.get("input") and Path(data["input"]).is_file():
        refine_boundaries(segments, data["input"], probs, config.frame_rate, data["duration_s"])
    data.update(segments=segments, songcut_postprocess=profile)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--repository", required=True)
    parser.add_argument("--checkpoint")
    parser.add_argument("--resegment", nargs=2, metavar=("OUTPUT_PREFIX", "PROFILE_JSON"))
    args = parser.parse_args()
    sys.path.insert(0, str(Path(args.repository) / "src"))
    if args.resegment:
        prefix, profile = args.resegment
        resegment(prefix, json.loads(profile))
        return
    import torch
    from devices import resolve_device
    from models import build_model
    from features import LogMel  # verify audio frontend dependencies too
    devices = [{"id": "auto", "label": "自动（" + {"mps": "Apple GPU", "cuda": "NVIDIA GPU", "cpu": "CPU"}[resolve_device().type] + "）", "available": True},
               {"id": "cpu", "label": "CPU", "available": True},
               {"id": "mps", "label": "Apple GPU", "available": torch.backends.mps.is_available()},
               {"id": "cuda", "label": "NVIDIA GPU", "available": torch.cuda.is_available()}]
    result = {"devices": devices, "automatic_device": str(resolve_device())}
    if args.checkpoint:
        checkpoint = torch.load(args.checkpoint, map_location="cpu", weights_only=True)
        if not isinstance(checkpoint, dict) or not isinstance(checkpoint.get("args"), dict):
            raise ValueError("需要包含 args 和 model 的 AutoSlicer 训练检查点")
        if "songcut_postprocess" in checkpoint:
            result["songcut_postprocess"] = validate_postprocess(checkpoint["songcut_postprocess"])
        config = checkpoint["args"]
        architecture = config.get("model")
        if architecture not in {"crnn", "tcn"} or config.get("input_type", "mel") != "mel":
            raise ValueError("目前支持 AutoSlicer 的 mel/CRNN 或 mel/TCN 检测模型")
        # Match infer.py's actual contract rather than accepting formats it cannot execute.
        raw_kwargs = config.get("model_kwargs", "{}")
        if not isinstance(raw_kwargs, str):
            raise ValueError("model_kwargs 必须为 JSON 字符串")
        kwargs = json.loads(raw_kwargs)
        if not isinstance(kwargs, dict):
            raise ValueError("模型结构参数无效")
        model = build_model(architecture, **kwargs)
        model.load_state_dict(checkpoint["model"], strict=True)
        if any(not torch.isfinite(t).all() for t in model.state_dict().values() if t.is_floating_point()):
            raise ValueError("模型权重包含无效数值")
        model.eval()
        with torch.no_grad():
            prediction = model(torch.zeros(1, 80, 160))
        if not torch.isfinite(prediction).all() or prediction.ndim not in (2, 3):
            raise ValueError("模型无法完成有效的检测计算")
        if prediction.shape[0] != 1 or prediction.shape[1] != 10:
            raise ValueError("模型时间分辨率不兼容，需要 16 倍时间降采样的 AutoSlicer 模型")
        if config.get("out_fps") not in (None, 3.125):
            raise ValueError("模型帧率不兼容，当前支持每秒 3.125 帧的检测模型")
        classes = prediction.shape[-1] if prediction.ndim == 3 else 1
        if prediction.ndim == 3 and classes < 2:
            raise ValueError("模型分类输出不兼容")
        result.update(architecture=architecture, classes=classes)
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        message = str(error) if isinstance(error, ValueError) else "缺少模型环境依赖，请按安装说明准备训练环境" if isinstance(error, ImportError) else "无法读取兼容模型，请选择 AutoSlicer 训练生成的完整模型文件；不支持 RVC 等音色转换模型"
        print(json.dumps({"error": message[:1000]}, ensure_ascii=False))
        raise SystemExit(1)
