import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
from threading import Event, Timer
import time
from typing import Callable
import unicodedata
from ..domain import Project, Clip, ExportSettings, SubtitleDefaults
from .lyrics import render_ass


def export_stem(template: str, clip: Clip, source_name: str, index: int, used: set[str]) -> str:
    """Interpolate once, keeping every output inside the job directory on all platforms."""
    minutes, seconds = divmod(clip.start_ms // 1000, 60)
    hours, minutes = divmod(minutes, 60)
    values = {
        "title": clip.title.strip() or "未命名歌曲",
        "performer": clip.performer.strip() or "未填写主播",
        "artist": clip.original_artist.strip() or "未填写原唱",
        "source": Path(source_name).stem.strip() or "录播",
        "index": f"{index:02}",
        "start": f"{hours:02}-{minutes:02}-{seconds:02}",
    }
    name = re.sub(r"\{(title|performer|artist|source|index|start)\}", lambda m: values[m[1]], template.strip())
    name = re.sub(r'[<>:"/\\?*\x00-\x1f]+', "_", name)
    if os.name == "nt":
        name = name.replace("|", "｜")
    stem = unicodedata.normalize("NFC", name).encode("utf-8")[:200].decode("utf-8", "ignore").strip(" .") or "clip"
    if re.match(r"^(con|prn|aux|nul|com[1-9]|lpt[1-9])(\.|$)", stem, re.I):
        stem = "_" + stem
    candidate = stem
    suffix = 2
    while candidate.lower() in used:
        candidate = f"{stem} ({suffix})"
        suffix += 1
    used.add(candidate.lower())
    return candidate


class _PreviewEncodingError(RuntimeError):
    """An FFmpeg failure that permits a stream-copy attempt to fall back."""


class FFmpegMedia:
    def __init__(self, subtitle_defaults: Callable[[], SubtitleDefaults] | None = None):
        import imageio_ffmpeg
        self.ffmpeg = os.environ.get("SONGCUT_FFMPEG") or imageio_ffmpeg.get_ffmpeg_exe()
        self.ffprobe = os.environ.get("SONGCUT_FFPROBE", "ffprobe")
        self.subtitle_defaults = subtitle_defaults

    def run(self, args: list[str], cwd: Path | None = None, timeout: int = 6*3600):
        result = subprocess.run([self.ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", "-y", *args],
                                cwd=cwd, capture_output=True, text=True, timeout=timeout, creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
        if result.returncode:
            raise RuntimeError("媒体处理失败：" + result.stderr[-1500:])

    def _probe_data(self, source: Path):
        try:
            result = subprocess.run([self.ffprobe, "-v", "error", "-show_format", "-show_streams", "-of", "json", str(source)],
                                    capture_output=True, text=True, check=True, timeout=60, creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
        except subprocess.CalledProcessError as exc:
            raise ValueError("无法读取媒体文件，请检查素材是否损坏或格式是否受支持：" + (exc.stderr or "")[-500:]) from exc
        except subprocess.TimeoutExpired as exc:
            raise ValueError("检查媒体超时，请确认素材文件可读取后重试") from exc
        except OSError as exc:
            raise ValueError("无法启动媒体检查工具 ffprobe，请确认媒体工具可用：" + str(exc)) from exc
        try:
            return json.loads(result.stdout)
        except ValueError as exc:
            raise ValueError("无法读取媒体信息，请检查素材是否完整") from exc

    def probe(self, source: Path) -> tuple[int, bool]:
        data = self._probe_data(source)
        try:
            duration_ms = round(float(data["format"]["duration"])*1000)
            streams = data["streams"]
        except (KeyError, TypeError, ValueError, OverflowError) as exc:
            raise ValueError("无法读取媒体时长，请检查素材是否完整") from exc
        if not any(s.get("codec_type") == "audio" for s in streams):
            raise ValueError("录播需要包含音轨")
        if duration_ms <= 0:
            raise ValueError("无法读取媒体时长")
        return duration_ms, any(s.get("codec_type") == "video" and not s.get("disposition", {}).get("attached_pic") for s in streams)

    def source_fps(self, source: Path) -> float | None:
        from fractions import Fraction
        try:
            result = subprocess.run([self.ffprobe, "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=avg_frame_rate", "-of", "json", str(source)],
                                    capture_output=True, text=True, check=True, timeout=30, creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
            streams = json.loads(result.stdout).get("streams", [])
            rate = float(Fraction(streams[0]["avg_frame_rate"])) if streams else 0
            return rate if rate > 0 else None
        except (OSError, subprocess.SubprocessError, ValueError, KeyError, ZeroDivisionError):
            return None

    def capabilities(self):
        available = bool(shutil.which(self.ffmpeg))
        subtitle = False
        if available:
            result = subprocess.run([self.ffmpeg, "-hide_banner", "-filters"], capture_output=True, text=True, timeout=10, creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
            subtitle = " ass " in result.stdout or " subtitles " in result.stdout
        return {"ffmpeg": available, "ffprobe": bool(shutil.which(self.ffprobe)), "subtitle_burn": subtitle}

    def preview(self, source: Path, output: Path, *, duration_ms: int | None = None,
                on_progress: Callable[[float], None] | None = None,
                on_fallback: Callable[[], None] | None = None, force_transcode: bool = False):
        if source.resolve() == output.resolve():
            raise ValueError("兼容预览不能覆盖原素材")
        data = self._probe_data(source)
        streams = data.get("streams", [])
        audio = next((stream for stream in streams if stream.get("codec_type") == "audio"), None)
        video = next((stream for stream in streams if stream.get("codec_type") == "video"
                      and not stream.get("disposition", {}).get("attached_pic")), None)
        if audio is None:
            raise ValueError("素材需要包含音轨")
        if duration_ms is None:
            try:
                duration_ms = round(float(data["format"]["duration"]) * 1000)
            except (KeyError, TypeError, ValueError, OverflowError) as exc:
                raise ValueError("无法读取媒体时长，请检查素材是否完整") from exc
        if duration_ms <= 0:
            raise ValueError("无法读取媒体时长")
        report = on_progress or (lambda value: None)
        audio_copy = (audio.get("codec_name") == "aac" and audio.get("profile") == "LC"
                      and audio.get("channels") in (1, 2))
        video_copy = video is None or (video.get("codec_name") == "h264" and video.get("pix_fmt") == "yuv420p"
                      and video.get("profile") in {"Baseline", "Constrained Baseline", "Main", "High"})
        mapped = ["-i", str(source)]
        if video is not None:
            mapped += ["-map", f"0:{video['index']}"]
        mapped += ["-map", f"0:{audio['index']}", "-sn", "-dn"]
        # Retain mono and low sample rates; only downmix/resample sources
        # beyond the compatibility target instead of upsampling small audio.
        sample_rate = min(int(audio.get("sample_rate") or 48000), 48000)
        encoded_audio = ["-c:a", "aac", "-profile:a", "aac_low", "-ac", "1" if audio.get("channels") == 1 else "2",
                         "-ar", str(sample_rate)]
        output.parent.mkdir(parents=True, exist_ok=True)
        handle, temporary_name = tempfile.mkstemp(prefix=f".{output.stem}-", suffix=".mp4", dir=output.parent)
        os.close(handle)
        temporary = Path(temporary_name)
        try:
            if not force_transcode and video_copy and (video is not None or audio_copy):
                copied = ["-c", "copy"] if audio_copy else ["-c:v", "copy", *encoded_audio]
                try:
                    self._run_preview([*mapped, *copied, "-movflags", "+faststart", str(temporary)], duration_ms, report)
                except _PreviewEncodingError:
                    # A container can still reject timestamps or extradata even
                    # when its declared codecs are suitable for a browser.
                    temporary.unlink(missing_ok=True)
                    if on_fallback:
                        on_fallback()
                    elif on_progress:
                        on_progress(0)
                else:
                    temporary.replace(output)
                    return
            encoded = list(mapped)
            if video is None:
                encoded += ["-vn"]
            else:
                encoded += ["-vf", "scale=w='min(iw,1280)':h='min(ih,720)':force_original_aspect_ratio=decrease:force_divisible_by=2",
                            "-c:v", "libx264", "-preset", "veryfast", "-crf", "25", "-pix_fmt", "yuv420p", "-profile:v", "main"]
            encoded += [*encoded_audio, "-movflags", "+faststart", str(temporary)]
            self._run_preview(encoded, duration_ms, report)
            temporary.replace(output)
        finally:
            temporary.unlink(missing_ok=True)

    def _run_preview(self, arguments, duration_ms, on_progress, timeout=6*3600):
        self._run_encoding(arguments, duration_ms, on_progress, timeout, preview=True)

    def _run_encoding(self, arguments, duration_ms, on_progress, timeout=6*3600, *, cwd=None, preview=False):
        action = "生成兼容预览" if preview else "导出"
        command = [self.ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
                   "-nostats", "-stats_period", "0.25", "-progress", "pipe:1", *arguments]
        # stderr must be drained independently from machine-readable stdout.
        # A temporary file also prevents large decoder error logs filling a pipe.
        with tempfile.TemporaryFile() as errors:
            process = subprocess.Popen(command, cwd=cwd, stdout=subprocess.PIPE, stderr=errors,
                                       text=True, encoding="utf-8", errors="replace",
                                       creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
            expired = Event()
            def expire():
                expired.set()
                if process.poll() is None:
                    process.kill()
            timer = Timer(timeout, expire)
            timer.daemon = True
            timer.start()
            last_report, last_progress, latest_progress = float("-inf"), -1., 0.
            try:
                for line in process.stdout:
                    key, separator, value = line.strip().partition("=")
                    if separator and key == "progress" and value == "end" and latest_progress > last_progress:
                        on_progress(latest_progress)
                        last_progress = latest_progress
                    if not separator or key != "out_time_us":
                        continue
                    try:
                        progress = min(.99, max(0., int(value) / (duration_ms * 1000)))
                    except ValueError:
                        continue
                    latest_progress = max(latest_progress, progress)
                    now = time.monotonic()
                    if progress > last_progress and (now - last_report >= .5 or progress == .99):
                        on_progress(progress)
                        last_report, last_progress = now, progress
                code = process.wait()
                if expired.is_set():
                    raise TimeoutError(f"{action}超时，请检查素材后重试")
                if code:
                    errors.seek(0, os.SEEK_END)
                    errors.seek(max(0, errors.tell() - 6000))
                    error = _PreviewEncodingError if preview else RuntimeError
                    raise error(f"{action}失败：" + errors.read().decode("utf-8", errors="replace")[-1500:])
            finally:
                timer.cancel()
                if process.poll() is None:
                    process.kill()
                    process.wait()
                process.stdout.close()

    def render(self, project: Project, clip: Clip, output: Path) -> list[Path]:
        return self.render_selection(project, [clip], output, clip.export_settings, merge=False)

    def review_video(self, project: Project, clip: Clip, output: Path,
                     on_progress: Callable[[float], None] | None = None) -> Path:
        """Use an edit list for a plain cut, re-encode when requested or timing is off."""
        settings = clip.export_settings.model_copy(update=dict(video=True, audio=False, video_format="mp4",
                                                               video_codec="h264", filename_template="video"))
        target = output / "clip.mp4"
        if (not clip.subtitle.enabled and settings == ExportSettings(audio=False, filename_template="video")
                and Path(project.source_file).is_file()):
            try:
                length = clip.end_ms - clip.start_ms
                # Seeking to zero on a segmented FLV can skip its first keyframe.
                seek = ["-ss", f"{clip.start_ms}ms"] if clip.start_ms else []
                self.run([*seek, "-i", project.source_file, "-t", f"{length}ms",
                          "-map", "0:V:0", "-map", "0:a:0", "-c", "copy", "-movflags", "+faststart", str(target)])
                streams = self._probe_data(target)["streams"]
                if ([s.get("codec_name") for s in streams] == ["h264", "aac"] and
                        all(abs(float(s.get("start_time", "0"))) <= .1 and
                            abs(float(s["duration"]) * 1000 - length) <= 150 for s in streams)):
                    return target
            except (RuntimeError, ValueError, KeyError):
                pass
            target.unlink(missing_ok=True)
        files = self.render_selection(project, [clip], output, settings, merge=False, on_progress=on_progress)
        video, = (path for path in files if path.suffix == ".mp4")
        return video

    def render_selection(self, project: Project, clips: list[Clip], output: Path, settings: ExportSettings,
                         *, merge: bool, on_progress: Callable[[float], None] | None = None) -> list[Path]:
        """Render a chronological selection, with one encoder pass per output group."""
        video = project.has_video and settings.video
        if not video and not settings.audio:
            raise ValueError("源文件没有视频画面，请勾选 MP3 导出")
        if video and any(clip.subtitle.enabled for clip in clips):
            for clip in clips:
                if clip.subtitle.enabled and not clip.lyrics:
                    raise ValueError(f"「{clip.title}」已开启字幕，请先导入歌词或关闭字幕")
            if not self.capabilities()["subtitle_burn"]:
                raise RuntimeError("当前 FFmpeg 未包含 libass 字幕渲染，请安装支持 libass 的版本")

        output = output.resolve()
        output.mkdir(parents=True, exist_ok=True)
        source = str(Path(project.source_file).resolve())
        total = sum(clip.end_ms - clip.start_ms for clip in clips)
        elapsed = 0
        files = []
        used: set[str] = set()
        groups = [clips] if merge else [[clip] for clip in clips]
        for index, group in enumerate(groups, 1):
            stem = export_stem(settings.filename_template, group[0], project.source_name, index, used)
            duration = sum(clip.end_ms - clip.start_ms for clip in group)
            inputs, filters, pads = [], [], []
            for i, clip in enumerate(group):
                # Seek directly to each selection, without decoding hours of discarded footage.
                seconds = (clip.end_ms - clip.start_ms) / 1000
                if clip.start_ms:
                    inputs += ["-ss", f"{clip.start_ms/1000:.3f}"]
                inputs += ["-t", f"{seconds:.3f}"]
                if len(group) > 1:
                    inputs += ["-threads", "1"]
                inputs += ["-i", source]
                if video:
                    chain = ["setpts=PTS-STARTPTS"]
                    if i < len(group) - 1 and project.source_fps:
                        # concat pads short audio with silence to match the last picture.
                        # Hold the last whole frame instead of adding a gap at every cut.
                        last_frame = max(0, seconds - 1 / project.source_fps)
                        chain.append(f"select='lte(t,{last_frame:.6f})'")
                    chain.append(self._scale(settings))
                    if clip.subtitle.enabled:
                        # ASS uses this clip's own time base, before concatenation.
                        filename = "lyrics.ass" if len(clips) == 1 else f"lyrics-{index+i:02}.ass"
                        chain.append(self._subtitle_filter(clip, output, filename))
                        files.append(output / filename)
                    filters.append(f"[{i}:V:0]" + ",".join(chain) + f"[v{i}]")
                    pads.append(f"[v{i}]")
                filters.append(f"[{i}:a:0]asetpts=PTS-STARTPTS[a{i}]")
                pads.append(f"[a{i}]")

            # Joining decoded A/V together avoids encoder delay and silence at each AAC/MP3 cut.
            video_pad, audio_pad = "[v0]", "[a0]"
            if len(group) > 1:
                video_pad, audio_pad = "[vjoined]", "[ajoined]"
                outputs = (video_pad if video else "") + audio_pad
                filters.append("".join(pads) + f"concat=n={len(group)}:v={int(video)}:a=1" + outputs)
            if video and settings.fps:
                filters.append(f"{video_pad}fps={settings.fps}[vfps]")
                video_pad = "[vfps]"
            if video and settings.audio:
                filters.append(f"{audio_pad}asplit[aac][mp3]")

            args = [*inputs, "-filter_complex", ";".join(filters)]
            first = group[0]
            metadata = ["-metadata", f"title={first.title}", "-metadata", f"artist={first.performer or first.original_artist}"]
            bitrate = f"{settings.audio_bitrate_kbps}k"
            if video:
                path = output / f"{stem}.{settings.video_format}"
                args += ["-map", video_pad, "-map", "[aac]" if settings.audio else audio_pad,
                         *self._video_options(settings), "-c:a", "aac", "-b:a", bitrate, *metadata, str(path)]
                files.append(path)
            if settings.audio:
                path = output / f"{stem}.mp3"
                args += ["-map", "[mp3]" if video else audio_pad, "-vn", "-c:a", "libmp3lame",
                         "-b:a", bitrate, *metadata, str(path)]
                files.append(path)

            def report(value):
                if on_progress:
                    on_progress((elapsed + value * duration) / total)
            self._run_encoding(args, duration, report, cwd=output)
            elapsed += duration
        return files

    @staticmethod
    def _scale(settings: ExportSettings) -> str:
        dimensions = {"720p": (1280, 720), "1080p": (1920, 1080), "2160p": (3840, 2160)}
        if settings.resolution in dimensions:
            width, height = dimensions[settings.resolution]
            return f"scale={width}:{height}:force_original_aspect_ratio=decrease:force_divisible_by=2"
        return "scale=trunc(iw/2)*2:trunc(ih/2)*2"

    def _subtitle_filter(self, clip: Clip, output: Path, filename: str) -> str:
        font_family = os.environ.get("SONGCUT_FONT_FAMILY") or (
            "Hiragino Sans GB" if sys.platform == "darwin" else "Microsoft YaHei" if sys.platform == "win32" else "Noto Sans CJK SC")
        defaults = self.subtitle_defaults() if self.subtitle_defaults is not None else None
        (output / filename).write_text(render_ass(clip, font_family, defaults=defaults), encoding="utf-8")
        # Supply a local CJK font explicitly: bundled FFmpeg may lack system font discovery.
        font_candidates = [Path(os.environ.get("SONGCUT_FONT_FILE", "__not_configured__")),
            Path("/System/Library/Fonts/Hiragino Sans GB.ttc"),
            Path("C:/Windows/Fonts/msyh.ttc"),
            Path("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc")]
        font = next((p for p in font_candidates if p.is_file()), None)
        if font:
            fonts = output / "fonts"
            fonts.mkdir(exist_ok=True)
            target_font = fonts / ("subtitle" + font.suffix)
            if not target_font.exists():
                try:
                    target_font.symlink_to(font.resolve())
                except OSError:
                    shutil.copyfile(font, target_font)
        return f"ass={filename}" + (":fontsdir=fonts" if font else "")

    @staticmethod
    def _video_options(settings: ExportSettings) -> list[str]:
        codec = "libx264" if settings.video_codec == "h264" else "libx265"
        options = ["-c:v", codec, "-preset", "fast", "-pix_fmt", "yuv420p"]
        options += ["-crf", str(settings.crf)] if settings.rate_control == "quality" else ["-b:v", f"{settings.video_bitrate_kbps}k"]
        if settings.video_format in ("mov", "mp4"):
            options += ["-movflags", "+faststart"]
            if settings.video_codec == "hevc":
                options += ["-tag:v", "hvc1"]
        return options
