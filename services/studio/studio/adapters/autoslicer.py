import json
import os
from pathlib import Path
import subprocess
import sys
from ..domain import Clip, ExportSettings
from ..runtime import frozen, worker_command


class AutoSlicerDetector:
    def __init__(self, repository: Path, checkpoint: Path, device: str = "auto", python: str | None = None,
                 ffmpeg: str = "ffmpeg", *, postprocess: dict | None = None):
        self.repository, self.checkpoint, self.device = repository, checkpoint, device
        self.python = python
        self.ffmpeg = ffmpeg
        self.postprocess = postprocess

    def detect(self, source: Path, output: Path, duration_ms: int) -> list[Clip]:
        if not (self.repository / "src/infer.py").is_file():
            raise RuntimeError("未安装 AutoSlicer，请运行项目安装步骤")
        if not self.checkpoint.is_file():
            raise RuntimeError("缺少声线模型，请先下载官方模型或配置模型路径")
        output.mkdir(parents=True, exist_ok=True)
        # Separate interpreter keeps upstream's flat module names out of the application.
        environment = os.environ.copy()
        environment["AUTOSLICER_FFMPEG"] = self.ffmpeg
        environment["PYTHONUTF8"] = "1"
        args = ["--input", str(source), "--checkpoint", str(self.checkpoint),
                "--out-dir", str(output), "--device", self.device]
        if not frozen() and environment.get("SONGCUT_STREAM_INFER") == "1":
            script = Path(__file__).resolve().parents[1] / "stream_infer.py"
            command = [self.python or sys.executable, "-u", str(script), "--repository", str(self.repository), *args]
            environment.update(OMP_NUM_THREADS="2", MKL_NUM_THREADS="2", OPENBLAS_NUM_THREADS="1",
                               VECLIB_MAXIMUM_THREADS="2", MALLOC_ARENA_MAX="2")
        else:
            command = worker_command("infer", args, repository=self.repository, python=self.python)
        commands = [(command, "检测")]
        if self.postprocess or os.getenv("SONGCUT_REFINE_BOUNDARIES") == "1":
            args = ["--resegment", str(output / source.stem), json.dumps(self.postprocess, allow_nan=False)]
            commands.append((worker_command("probe", args, repository=self.repository, python=self.python), "切歌"))
        with (output / "detector.log").open("w", encoding="utf-8") as log:
            for command, stage in commands:
                result = subprocess.run(command, stdout=log, stderr=subprocess.STDOUT, timeout=6*3600, env=environment,
                                        creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
                if result.returncode:
                    raise RuntimeError(f"{stage}失败，请查看任务目录中的 detector.log")
        data = json.loads((output / f"{source.stem}.segments.json").read_text(encoding="utf-8"))
        clips = []
        for segment in data["segments"]:
            start = max(0, round(segment["cut_start"] * 1000))
            end = min(duration_ms, round(segment["cut_end"] * 1000))
            if end > start:
                clips.append(Clip(start_ms=start, end_ms=end, detection="autoslicer",
                                   title=f"演唱片段 {len(clips)+1:02d}",
                                   export_settings=ExportSettings(filename_template="{index} - {title}")))
        return clips
