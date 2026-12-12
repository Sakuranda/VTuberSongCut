"""Re-train the recurrent classifier of a fused binary AutoSlicer CRNN.

The manifest is a private list of recordings. Each entry contains id, group
(livestream ID), fold, features (relative .npy path), positive and optional
unknown intervals in seconds. Use fold -1 for material seen by the base
checkpoint. Never mix parts of the same show across folds. Each cache row
contains the frozen 256-dimensional projection at 3.125 Hz. Legacy 516-column
caches additionally include the original GRU output and four class scores.
"""
import argparse
import json
from pathlib import Path
import sys

import numpy as np
import torch
from torch.nn import functional as F


WIDTH = 96
PROFILE = dict(on_threshold=.72, off_threshold=.45, median_s=3, min_blip_s=10,
               max_gap_s=2, merge_gap_s=2, min_song_s=36, pad_before_s=5,
               pad_after_s=5, split_long_s=350)


def read_dataset(path, held_out):
    folds, rows = {}, {}
    for row in json.loads(path.read_text(encoding="utf-8")):
        group, fold, key = row["group"], row["fold"], row["id"]
        if folds.setdefault(group, fold) != fold:
            raise ValueError("同一场直播的不同文件必须使用相同的验证分组")
        if key in rows:
            raise ValueError("录播编号重复")
        rows[key] = row
    if held_out is not None and (held_out < 0 or held_out not in folds.values()):
        raise ValueError("没有可留出的验证分组")
    data = {}
    for key, row in rows.items():
        if row["fold"] == held_out:
            continue
        x = np.load(path.parent / row["features"], mmap_mode="r", allow_pickle=False)
        if x.ndim != 2 or x.shape[1] not in (256, 516) or len(x) < WIDTH:
            raise ValueError(f"{key} 的声学特征格式不兼容或时长不足")
        if x.shape[1] == 516:
            x = x[:, 256:512]
        if not np.isfinite(x).all():
            raise ValueError("声学特征包含无效数值")
        y = np.zeros(len(x), dtype=np.float32)
        for field, label in (("positive", 1), ("unknown", -1)):
            for a, b in row.get(field, []):
                if not 0 <= a < b:
                    raise ValueError("标注起止时间错误")
                y[round(a / .32):round(b / .32)] = label
        if not (y >= 0).any():
            raise ValueError("每份训练录播至少需要一段可用标注")
        data[key] = (row, torch.tensor(x, dtype=torch.float32), torch.from_numpy(y))
    return data


def adapt(checkpoint, data, steps, rate):
    from models import build_model
    torch.set_num_threads(4)
    torch.manual_seed(332)
    rng = np.random.default_rng(6130)
    net = build_model("crnn", rnn_hidden=512, dropout=.2)
    net.load_state_dict(checkpoint["model"])
    for key, value in net.state_dict().items():
        if key.startswith("proj.") and not torch.equal(*value.chunk(2)):
            raise ValueError("底模的两组声学投影不同，无法共用缓存")
    optimizer = torch.optim.AdamW([*net.rnn.parameters(), *net.head.parameters()], lr=rate)
    schedule = torch.optim.lr_scheduler.CosineAnnealingLR(optimizer, T_max=steps, eta_min=rate * .16)
    ids = list(data)
    positive = [t for t in ids if data[t][0]["positive"]]
    new_songs = [t for t in positive if data[t][0]["fold"] >= 0]
    negative = [t for t in ids if t not in positive]
    if not new_songs or not negative:
        raise ValueError("需要至少一份新歌回和一份不含有效演唱的录播")
    positions = {t: [np.flatnonzero(data[t][2].numpy() == c) for c in (0, 1)] for t in ids}
    for _ in range(steps):
        batch = []
        # Balance soft singing, hard negatives, transitions and ordinary material.
        for j in range(10):
            key = rng.choice(ids)
            if j < 3:
                key = rng.choice(new_songs)
            if j in (3, 4):
                key = rng.choice(negative)
            if j in (5, 6):
                key = rng.choice(positive)
                edge = rng.choice(data[key][0]["positive"])[rng.integers(2)]
                centre = round(edge / .32)
            else:
                label = int(j < 3 or j == 7)
                choices = positions[key][label]
                centre = rng.choice(choices if len(choices) else positions[key][1-label])
            _, x, y = data[key]
            start = max(0, min(len(x) - WIDTH, centre - WIDTH // 2))
            batch.append((x[start:start+WIDTH], y[start:start+WIDTH]))
        x, y = [torch.stack(col) for col in zip(*batch)]
        x = F.dropout1d(x.transpose(1, 2), p=.09).transpose(1, 2) + torch.randn_like(x)*.035
        optimizer.zero_grad(set_to_none=True)
        logits = net.head(net.rnn(x.repeat(1, 1, 2))[0])[:, :, 0]
        valid = y >= 0
        if not valid.any():
            raise ValueError("本批次缺少可用标注")
        loss = F.binary_cross_entropy_with_logits(logits[valid], y[valid]*.98+.01, pos_weight=torch.tensor(1.65))
        if not torch.isfinite(loss):
            raise ValueError("训练损失无效")
        loss.backward()
        torch.nn.utils.clip_grad_norm_(net.parameters(), 2.)
        optimizer.step()
        schedule.step()
    return dict(checkpoint, model=net.state_dict(), step=checkpoint.get("step", 0)+steps,
                songcut_postprocess=PROFILE, recipe=checkpoint.get("recipe", "") +
                f" Session-grouped fine-tuning, {steps} steps on covers and performance, gameplay, speech and "
                f"music-only negatives. Recurrent layers and classification output. lr={rate}.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("base", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--hold-out", type=int)
    parser.add_argument("--steps", type=int, default=110)
    parser.add_argument("--lr", type=float, default=.0001)
    args = parser.parse_args()
    if args.output.exists() or args.steps < 1 or not 0 < args.lr < 1:
        parser.error("请使用新的输出文件、正数训练步数和正确的学习率")
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "upstream/AutoSlicer-v2/src"))
    data = read_dataset(args.manifest, args.hold_out)
    checkpoint = torch.load(args.base, weights_only=True, map_location="cpu")
    result = adapt(checkpoint, data, args.steps, args.lr)
    with args.output.open("xb") as target:
        torch.save(result, target)
    print(f"已用 {len(data)} 份录播训练并保存至 {args.output}")


if __name__ == "__main__":
    main()
