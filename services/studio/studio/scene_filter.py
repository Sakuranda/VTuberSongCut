"""Conservative local game-UI matching for automatically detected songs.

The optional NPZ contains five grayscale template patches taken from the
median of aligned 352x198 game frames. Optional layouts pair two distinct
HUD regions. No recording name or time is used to classify a frame.
"""
import logging
import os
from pathlib import Path
import subprocess

from .domain import Clip

logger = logging.getLogger(__name__)


def _match(frame, template, bounds, scales=(1,)):
    """Normalized patch correlation, allowing small layout and exposure changes."""
    import numpy as np
    from numpy.lib.stride_tricks import sliding_window_view

    x1, y1, x2, y2 = bounds
    area = frame[y1:y2, x1:x2].astype(np.float32)
    h, w = template.shape
    score = 0.0
    for scale in scales:
        rows, cols = round(h * scale), round(w * scale)
        iy = np.arange(rows) * h // rows
        ix = np.arange(cols) * w // cols
        patch = template[np.ix_(iy, ix)].astype(np.float32)
        patch -= patch.mean()
        windows = sliding_window_view(area, patch.shape)
        corr = np.einsum("ijkl,kl->ij", windows, patch) / patch.size
        denom = np.maximum(windows.std(axis=(2, 3)), 10) * max(patch.std(), 10)
        score = max(score, float((corr / denom).max()))
    return score


def _scores(frame, model):
    return (
        _match(frame, model["avatar"], (260, 136, 326, 198), (.75, .85, 1)),
        _match(frame, model["map"], (316, 5, 352, 50)),
        _match(frame, model["bar"], (127, 157, 225, 184)),
        _match(frame, model["score"], (111, 29, 188, 58)),
        _match(frame, model["roster"], (239, 119, 288, 193)),
    )


def _gameplay(scores):
    # A small corner avatar can also accompany a cover. Require corroborating
    # HUD evidence, allowing for cutscenes and momentarily hidden menus.
    avatar_votes = hud_votes = match_votes = 0
    for avatar, radar, bar, score, roster in scores:
        if avatar >= .81:
            avatar_votes += 1
            if radar >= .80 or bar >= .65:
                hud_votes += 1
        if score >= .70 and roster >= .45:
            match_votes += 1
    return (avatar_votes >= 3 and hud_votes >= 1) or match_votes >= 3


def _layouts(data):
    """Read extra pairs independently of the original five templates."""
    if "layout_boxes" not in data:
        return []
    pairs = []
    boxes = data["layout_boxes"]
    if boxes.ndim != 3 or boxes.shape[1:] != (2, 4) or boxes.dtype.kind not in "iu":
        raise ValueError("游戏画面模板的区域格式错误")
    for i, pair in enumerate(boxes):
        patches = []
        for j, box in enumerate(pair):
            x, y, w, h = map(int, box)
            patch = data[f"layout_{i}_{j}"]
            if not (0 <= x < x + w <= 352 and 0 <= y < y + h <= 198 and patch.shape == (h, w)):
                raise ValueError("游戏界面区域与模板大小不匹配")
            if j:
                a, b, c, d = map(int, pair[0])
                if x < a+c and a < x+w and y < b+d and b < y+h:
                    raise ValueError("游戏界面的两处识别区域不能重叠")
            bounds = max(0, x-5), max(0, y-5), min(352, x+w+5), min(198, y+h+5)
            patches.append((patch, bounds))
        pairs.append(patches)
    return pairs


def _layout_gameplay(frames, pairs):
    # Both regions of the SAME interface must appear together in a majority
    # of frames. A shared chat widget or corner avatar alone is insufficient.
    for pair in pairs:
        votes = sum(all(_match(frame, patch, bounds) >= .75 for patch, bounds in pair)
                    for frame in frames)
        if votes >= 3:
            return True
    return False


def _cutscene(clip, scores, sample):
    # Cutscenes can hide the entire HUD. Only veto when the same small avatar
    # persists and gameplay is independently visible on BOTH sides.
    if clip.end_ms - clip.start_ms < 30000 or sum(s[0] >= .81 for s in scores) < 4:
        return False
    for edge, direction in [(clip.start_ms, -1), (clip.end_ms, 1)]:
        # A regularly hidden interface can disappear at both one-minute
        # sample points. Check every 30 s without widening the search window.
        for distance in range(30000, 120001, 30000):
            timestamp = edge + direction * distance
            if timestamp <= 0:
                return False
            avatar, radar, bar, _, _ = sample(timestamp)
            if avatar >= .81 and (radar >= .80 or bar >= .65):
                break
        else:
            return False
    return True


def _frame(ffmpeg, source, timestamp):
    import numpy as np

    result = subprocess.run([
        ffmpeg, "-nostdin", "-v", "error", "-threads", "1", "-ss", f"{timestamp}ms",
        "-i", str(source), "-an", "-map", "0:V:0", "-frames:v", "1", "-filter_threads", "1",
        "-vf", "scale=352:198", "-pix_fmt", "gray", "-f", "rawvideo", "pipe:1",
    ], capture_output=True, check=True, timeout=20)
    return np.frombuffer(result.stdout, dtype=np.uint8).reshape(198, 352)


def _quiet_playback(source, clip):
    """Optional level calibration for a fixed stream mix, never assume it for other inputs."""
    setting = os.getenv("SONGCUT_QUIET_PLAYBACK_DBFS", "")
    duration = (clip.end_ms - clip.start_ms) / 1000
    if not setting or not 30 <= duration <= 120:
        return False
    import numpy as np
    from .model_probe import stereo_levels

    limit = float(setting)
    levels = stereo_levels(source, clip.start_ms / 1000, duration)
    if len(levels) < duration * 9:
        return False
    mid, side = levels.T
    # Require continuous stereo playback, quiet centre audio and less than a
    # second of prominent centred sound. Quiet solos and mono mixes pass.
    foreground = (mid > limit + 2) & (mid - side > 15)
    return (np.mean(side > -75) >= .8 and np.percentile(mid, 95) < limit
            and np.count_nonzero(foreground) < 10)


def filter_clips(source: Path, clips: list[Clip]) -> list[Clip]:
    """Veto clear game scenes only. Missing models or failed sampling retain candidates."""
    keep = []
    for clip in clips:
        try:
            if _quiet_playback(source, clip):
                continue
        except Exception:
            logger.warning("Audio check unavailable", exc_info=True)
        keep.append(clip)
    clips = keep
    path = os.getenv("SONGCUT_SCENE_MODEL")
    if not clips or not path or not Path(path).is_file():
        return clips
    try:
        import numpy as np
        import imageio_ffmpeg

        ffmpeg = os.getenv("SONGCUT_FFMPEG") or imageio_ffmpeg.get_ffmpeg_exe()
        with np.load(path, allow_pickle=False) as data:
            model = {k: data[k] for k in ("avatar", "map", "bar", "score", "roster")}
            try:
                layouts = _layouts(data)
            except (ValueError, KeyError, TypeError):
                logger.warning("Invalid additional layout, using base scene model", exc_info=True)
                layouts = []
    except Exception:
        logger.warning("Scene model unavailable, keeping all clips", exc_info=True)
        return clips

    def sample(timestamp):
        return _scores(_frame(ffmpeg, source, timestamp), model)

    keep = []
    for clip in clips:
        duration = clip.end_ms - clip.start_ms
        try:
            frames = []
            for pct in (10, 30, 50, 70, 90):
                timestamp = clip.start_ms + duration * pct // 100
                frames.append(_frame(ffmpeg, source, timestamp))
            scores = [_scores(frame, model) for frame in frames]
            if _gameplay(scores) or _layout_gameplay(frames, layouts) or _cutscene(clip, scores, sample):
                logger.info("Filtered gameplay in %s at %d–%d ms", source.name, clip.start_ms, clip.end_ms)
                continue
        except Exception:
            logger.warning("Cannot check game UI in %s, keeping clip %s", source, clip.id, exc_info=True)
        keep.append(clip)
    return keep
