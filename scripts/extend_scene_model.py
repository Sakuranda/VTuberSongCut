"""Learn an additional game layout from two separate HUD regions in known game frames."""
import argparse
from pathlib import Path
import sys

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "services/studio"))
from studio.scene_filter import _frame, _layouts


def extend(base, frames, boxes):
    if len(frames) < 3 or any(frame.shape != (198, 352) for frame in frames):
        raise ValueError("请至少提供 3 张 352 × 198 的灰度游戏画面")
    existing = _layouts(base)
    result = dict(base)
    regions = np.asarray(boxes, dtype=np.int64).reshape(1, 2, 4)
    previous = result.get("layout_boxes", np.empty((0, 2, 4), dtype=np.int64))
    result["layout_boxes"] = np.concatenate([previous, regions])
    median = np.median(frames, axis=0).astype(np.float32)
    for i, (x, y, w, h) in enumerate(regions[0]):
        if not (0 <= x < x+w <= 352 and 0 <= y < y+h <= 198 and w >= 8 and h >= 8):
            raise ValueError("请在画面内选择至少 8 × 8 的区域")
        patch = median[y:y+h, x:x+w]
        if patch.std() < 10:
            raise ValueError("区域缺少稳定的对比，请选择清晰的游戏界面元素")
        result[f"layout_{len(existing)}_{i}"] = patch
    _layouts(result)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("base", type=Path)
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--seconds", nargs="+", type=float, required=True)
    parser.add_argument("--box", nargs=4, type=int, action="append", metavar=("X", "Y", "W", "H"),
                        required=True, help="在 352 × 198 画面上指定区域，重复两次")
    parser.add_argument("--ffmpeg", default="ffmpeg")
    args = parser.parse_args()
    if (len(args.box) != 2 or len(set(args.seconds)) < 3 or
            any(not np.isfinite(t) or t < 0 for t in args.seconds)):
        parser.error("需要两处游戏界面区域和至少三个不同的有效时间点")
    frames = [_frame(args.ffmpeg, args.source, round(t * 1000)) for t in sorted(set(args.seconds))]
    with np.load(args.base, allow_pickle=False) as base:
        result = extend(base, frames, args.box)
    with args.output.open("xb") as target:
        np.savez_compressed(target, **result)


if __name__ == "__main__":
    main()
