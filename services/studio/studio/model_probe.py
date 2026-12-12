"""Isolated model checks and segmentation. Never enable unrestricted checkpoint loading."""
import argparse
import json
import math
from pathlib import Path
import sys


def validate_postprocess(profile):
    """Accept only numeric overrides, keeping the checkpoint's frame grid fixed."""
    limits = {"on_threshold": 1, "off_threshold": 1, "median_s": 60,
              "min_blip_s": 600, "max_gap_s": 600, "merge_gap_s": 600,
              "min_song_s": 600, "pad_before_s": 600, "pad_after_s": 600}
    if not isinstance(profile, dict) or profile.keys() - limits.keys():
        raise ValueError("模型含不支持的切歌参数")
    for key, value in profile.items():
        if type(value) not in (int, float) or not 0 <= value <= limits[key] or not math.isfinite(value):
            raise ValueError(f"切歌参数 {key} 必须是 0 到 {limits[key]} 之间的数值")
    if profile.get("off_threshold", .4) > profile.get("on_threshold", .6):
        raise ValueError("切歌结束阈值不能高于开始阈值")
    return profile


def resegment(prefix, profile):
    """Use the installed AutoSlicer algorithm without running the neural net twice."""
    import numpy as np
    from postprocess import PostProcessConfig, probs_to_segments

    path = Path(prefix + ".segments.json")
    data = json.loads(path.read_text(encoding="utf-8"))
    probs = np.load(prefix + ".probs.npy", allow_pickle=False)
    if probs.ndim != 1 or not len(probs) or not np.isfinite(probs).all():
        raise ValueError("演唱概率无效，无法切歌")
    config = PostProcessConfig(**validate_postprocess(profile))
    segments = probs_to_segments(probs, config, total_duration_s=data["duration_s"])
    for left, right in zip(segments, segments[1:]):
        if left["cut_end"] > right["cut_start"]:
            # Share only the overlapping padding. Keep both vocal cores intact.
            middle = round((left["end"] + right["start"]) / 2, 2)
            boundary = min(left["cut_end"], max(right["cut_start"], middle))
            left["cut_end"] = right["cut_start"] = boundary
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
