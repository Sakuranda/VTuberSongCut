"""Bounded-memory AutoSlicer inference for a local recording, in an isolated worker."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import time


# PCM window and context sizes are integer output frames.
SAMPLE_RATE = 16_000
POOL = 16
HOP = 320
FRAME = HOP * POOL
WINDOW = 200     # 64 s
CONTEXT = 50     # 16 s on either side


def mel_windows(stream, frontend):
    """Decode once. Retain the overlapping PCM and emit each usable frame once."""
    import numpy as np

    # One sample of lookahead distinguishes a full final window from an interior one.
    pcm = np.empty(WINDOW * FRAME + 1, dtype="<f4")
    buffer = memoryview(pcm).cast("B")
    filled = offset = 0
    while True:
        while filled < len(buffer):
            count = stream.readinto(buffer[filled:])
            if not count:
                break
            filled += count
        if filled % pcm.itemsize:
            raise ValueError("音频解码返回了不完整的采样")
        final = filled < len(buffer)
        samples = min(filled // pcm.itemsize, WINDOW * FRAME)
        if not samples:
            raise ValueError("未能解码出音频，请检查录播文件的音轨")
        if samples < FRAME - HOP:
            raise ValueError("音轨太短，无法检测演唱")
        mel = frontend(pcm[:samples])
        # Only the true end of the recording includes the last centred STFT frame.
        first = CONTEXT * POOL if offset else 0
        last = None if final else (WINDOW - CONTEXT) * POOL
        yield mel[..., first:last], offset * FRAME + samples, final
        if final:
            return
        step = WINDOW - 2 * CONTEXT
        offset += step
        keep = len(pcm) - step * FRAME
        pcm[:keep] = pcm[-keep:]
        filled = keep * pcm.itemsize


def predict_stream(stream, frontend, predict):
    """Keep the model's original temporal context using only compact mel features."""
    import numpy as np

    # The trained bidirectional GRU needs the same context as infer.py. Holding
    # 600 s of 80-bin features costs ~10 MB. The STFT and CNN run on small tiles.
    window = 600 * SAMPLE_RATE // HOP
    step = 570 * SAMPLE_RATE // HOP
    offset = written = 0
    chunks = []
    pending = None
    for mel, samples, final in mel_windows(stream, frontend):
        pending = mel if pending is None else np.concatenate((pending, mel), axis=-1)
        while final or pending.shape[-1] > window + 1:
            tile = pending[..., :window + 1]
            probs = predict(tile)
            if probs.shape != (tile.shape[-1] // POOL,) or not np.isfinite(probs).all():
                raise ValueError("模型返回的概率或帧率与 AutoSlicer 不兼容")
            # Reproduce upstream's global frame offsets and average the 30 s overlap.
            start = offset // POOL
            overlap = written - start
            if overlap:
                # A final window only a few samples past the boundary may
                # produce one fewer frame than the 30 s overlap rounds to.
                previous = chunks[-1][-overlap:][:len(probs)]
                previous[:] = (previous + probs[:len(previous)]) / 2
            chunks.append(probs[overlap:].copy())
            written = max(written, start + len(probs))
            if final and samples <= (offset + window) * HOP:
                result = np.zeros(samples // FRAME + 1, dtype=np.float32)
                result[:written] = np.concatenate(chunks)
                return result, samples
            pending = pending[..., step:]
            offset += step


def tiled_cnn(cnn):
    """Bound the first convolution's temporary buffers without shortening GRU context."""
    import torch

    class Tiled(torch.nn.Module):
        def __init__(self):
            super().__init__()
            self.blocks = cnn

        def forward(self, x):
            # Four blocks with two 3x3 convolutions and 2x pooling see
            # 2*(1+2+4+8) = 30 mel frames beyond each output group.
            outputs = []
            frames = x.shape[-1] // POOL
            for start in range(0, frames, 16):
                stop = min(start + 16, frames)
                left = max(0, start - 2)
                block = self.blocks(x[..., left * POOL:(stop + 2) * POOL])
                outputs.append(block[..., start - left:stop - left])
            return torch.cat(outputs, dim=-1)

    return Tiled()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--repository", required=True, type=Path)
    parser.add_argument("--input", required=True, type=Path)
    parser.add_argument("--checkpoint", required=True, type=Path)
    parser.add_argument("--out-dir", required=True, type=Path)
    parser.add_argument("--device", default="cpu")
    args = parser.parse_args()
    sys.path.insert(0, str(args.repository / "src"))

    import numpy as np
    import torch
    from devices import resolve_device
    from features import FeatureConfig, LogMel
    from models import build_model

    torch.set_num_threads(2)
    torch.set_num_interop_threads(1)
    device = resolve_device("cpu" if args.device == "auto" else args.device)
    checkpoint = torch.load(args.checkpoint, map_location="cpu", weights_only=True)
    config = checkpoint["args"]
    name = config["model"]
    model = build_model(name, **json.loads(config.get("model_kwargs", "{}")))
    model.load_state_dict(checkpoint["model"])
    del checkpoint
    model.cnn = tiled_cnn(model.cnn)
    model.to(device).eval()
    cfg = FeatureConfig()
    if (cfg.sample_rate, cfg.hop_length, cfg.time_pool) != (SAMPLE_RATE, HOP, POOL):
        raise ValueError("需要 16 kHz、每秒 3.125 帧的 AutoSlicer 模型")
    frontend = LogMel(cfg).eval()
    inference = 0.

    def features(pcm):
        nonlocal inference
        start = time.monotonic()
        mel = frontend(torch.from_numpy(pcm)).numpy()
        inference += time.monotonic() - start
        return mel

    def predict(mel):
        nonlocal inference
        start = time.monotonic()
        mel = torch.from_numpy(mel).to(device)
        logits = model(mel)[0].float()
        probs = logits.softmax(-1)[:, 1] if logits.ndim == 2 else logits.sigmoid()
        result = probs.cpu().numpy()
        inference += time.monotonic() - start
        return result

    command = [os.getenv("AUTOSLICER_FFMPEG") or "ffmpeg", "-nostdin", "-v", "error",
               "-threads", "1", "-filter_threads", "1", "-i", str(args.input),
               "-map", "0:a:0", "-ac", "1", "-ar", str(SAMPLE_RATE), "-f", "f32le", "-"]
    start = time.monotonic()
    with subprocess.Popen(command, stdout=subprocess.PIPE) as process, torch.inference_mode():
        probs, samples = predict_stream(process.stdout, features, predict)
    if process.returncode:
        raise RuntimeError("ffmpeg 读取录播音轨失败")
    elapsed = time.monotonic() - start
    duration = samples / SAMPLE_RATE
    from postprocess import PostProcessConfig, probs_to_segments
    segments = probs_to_segments(probs, PostProcessConfig(frame_rate=cfg.output_frame_rate),
                                 total_duration_s=duration)
    data = dict(input=str(args.input), duration_s=round(duration, 1), model=name,
                checkpoint=str(args.checkpoint), decode_time_s=round(elapsed - inference, 1),
                inference_time_s=round(inference, 1), rtf=round(elapsed / max(1, duration), 4),
                segments=segments)
    args.out_dir.mkdir(parents=True, exist_ok=True)
    np.save(args.out_dir / f"{args.input.stem}.probs.npy", probs)
    (args.out_dir / f"{args.input.stem}.segments.json").write_text(
        json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"流式检测完成，音频 {duration:.1f} 秒，耗时 {elapsed:.1f} 秒，设备 {device}")


if __name__ == "__main__":
    main()
