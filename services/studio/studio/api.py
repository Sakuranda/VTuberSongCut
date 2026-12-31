"""Shared desktop/server HTTP controller, with explicit authenticated server mode."""
from contextlib import asynccontextmanager
import hmac
import os
from pathlib import Path
import secrets
import shutil
import tempfile
from threading import Lock
from typing import Literal
from uuid import uuid4
from fastapi import FastAPI, UploadFile, File, HTTPException, Request, Form
from pydantic import Field
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.trustedhost import TrustedHostMiddleware
from .characters import CharacterRegistry
from .config import Settings
from .server_config import ServerConfig
from .domain import Record, Project, Clip, Job, ExportSelection, SubtitleDefaults, SubtitlePosition
from .store import Store, ConflictError
from .jobs import JobRunner
from .service import Studio, preview_path, preview_source
from .adapters.autoslicer import AutoSlicerDetector
from .adapters.lyrics import format_lrc, parse_lrc
from .adapters.media import FFmpegMedia
from .adapters.waveform import waveform
from .model_library import ModelLibrary, ModelInfo, MAX_MODEL_BYTES
from .training import TrainingService, normalize_settings
from .recordings import Recordings
from .scene_filter import filter_clips
from .suggestions import review_suggestions
from .media_ownership import preview_allowed, preview_directory, writable_root


MEDIA_SUFFIXES = {".mp4", ".flv", ".mkv", ".mov", ".webm", ".avi", ".ts", ".m4v",
                  ".wav", ".mp3", ".m4a", ".flac", ".aac", ".ogg", ".opus"}


class SaveProject(Record):
    revision: int
    clips: list[Clip]
    detector_model_id: str | None = None
    detector_device: Literal["auto", "cpu", "mps", "cuda"] = "auto"


class ImportLyrics(Record):
    text: str
    offset_ms: int = 0


class FetchLyrics(Record):
    title: str = Field(default="", max_length=120)
    artist: str = Field(default="", max_length=120)


class UpdateSubtitles(Record):
    revision: int
    lrc: str = Field(default="", max_length=200000)
    offset_ms: int = 0
    enabled: bool = False
    customized: bool = False
    layout: Literal["single", "double", "ktv"] = "single"
    position: SubtitlePosition = "bottom_center"
    font_size: int = Field(default=52, ge=16, le=120)
    margin_bottom: int = Field(default=64, ge=0, le=500)
    margin_x: int = Field(default=120, ge=0, le=600)
    color: str = Field(default="#FFFFFF", pattern=r"^#[0-9a-fA-F]{6}$")
    highlight: str = Field(default="#FFE066", pattern=r"^#[0-9a-fA-F]{6}$")
    outline_color: str = Field(default="#181B29", pattern=r"^#[0-9a-fA-F]{6}$")
    outline: int = Field(default=2, ge=0, le=8)
    shadow: int = Field(default=1, ge=0, le=6)
    bold: bool = False


class RecordingSample(Record):
    recording_id: str
    revision: int
    split: Literal["train", "validation"] = "train"
    import_project_clips: bool = False


class CreateDataset(Record):
    character_id: str | None = None
    name: str
    target_name: str


class UpdateSample(Record):
    revision: int
    split: Literal["train", "validation"]
    reviewed: bool
    regions: list[dict]


class DatasetRevision(Record):
    revision: int


class StartTraining(Record):
    revision: int
    settings: dict = {}
    mode: Literal["full", "segments"] = "full"


def create_app(settings: Settings | None = None):
    server = ServerConfig.load()
    config = settings or Settings.load()
    writable_root(config.data)
    for subdir in ("media", "jobs", "training", "training/uploads", "training/previews", "models/managed"):
        writable_root(config.data / subdir)
    store = Store(config.data / "studio.sqlite3")
    runner = JobRunner(store)
    media = FFmpegMedia(subtitle_defaults=store.subtitle_defaults)
    library = ModelLibrary(config, store)
    studio = Studio(config.data, store, runner, None, media)
    training = TrainingService(config, store, library=library, register_model=lambda path, metadata:
        library.register_file(path, f"{metadata['target_name']} · 训练模型", "trained", metadata).model_dump())
    compute_lock = Lock()
    token = secrets.token_urlsafe(32)
    characters = CharacterRegistry(store)
    publishing = None
    if os.getenv("SONGCUT_RECORDINGS"):
        from .publishing import Publishing
        publishing = Publishing(config, store, media, runner, characters=characters)
    recordings = Recordings(config, store, library, media, studio, training, compute_lock,
                            publishing.on_export if publishing else None, filter_clips,
                            biliup_guard=(lambda: publishing.connections.bili) if publishing else None,
                            characters=characters)
    biliup_gateway = None
    biliup_url = os.getenv("SONGCUT_BILIUP_URL", "").strip()
    gw_port = int(os.getenv("SONGCUT_BILIUP_GATEWAY_PORT", "19158") or "0")
    if biliup_url and recordings.root and gw_port > 0:
        from .biliup_gateway import BiliupGateway
        biliup_gateway = BiliupGateway(
            upstream_url=biliup_url,
            recordings_root=recordings.root,
            listen_hosts=server.listen_hosts,
            port=gw_port,
            studio_db_path=config.data / "studio.sqlite3",
        )

    @asynccontextmanager
    async def lifespan(app):
        recordings.start()
        if biliup_gateway is not None:
            biliup_gateway.start()
        try:
            yield
        finally:
            if biliup_gateway is not None:
                biliup_gateway.close()
            recordings.close()
            training.close()
            runner.close()
            if publishing:
                publishing.close()

    app = FastAPI(title="VTuber SongCut", version="0.1.0", lifespan=lifespan)
    app.state.studio = studio
    app.state.models = library
    app.state.training = training
    app.state.recordings = recordings
    app.state.publishing = publishing
    app.state.characters = characters
    app.include_router(characters.router)
    app.include_router(recordings.router)
    if publishing:
        app.include_router(publishing.connections.router)
        app.include_router(publishing.router)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=server.allowed_hosts)

    @app.middleware("http")
    async def protect_service(request: Request, call_next):
        origin = request.headers.get("origin")
        if origin and origin not in server.allowed_origins:
            return JSONResponse({"detail": "请求来源不在工作台允许列表中"}, status_code=403)
        # The explicit LAN mode skips Basic only. Host, origin and session checks still apply.
        if server.enabled and not server.trusted_lan and request.url.path != "/api/health":
            if not server.authenticate(request.headers.get("authorization", "")):
                return JSONResponse({"detail": "请使用服务器账户登录"}, status_code=401,
                                    headers={"WWW-Authenticate": 'Basic realm="SongCut", charset="UTF-8"',
                                             "Cache-Control": "no-store"})
        if request.url.path.startswith("/api/") and request.method not in {"GET", "HEAD", "OPTIONS"}:
            if not hmac.compare_digest(request.headers.get("x-studio-token", ""), token):
                return JSONResponse({"detail": "会话已失效，请刷新工作台"}, status_code=403)
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "same-origin"
        response.headers["X-Frame-Options"] = "DENY"
        if server.enabled and request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.exception_handler(KeyError)
    async def not_found(request, error):
        return JSONResponse({"detail": "项目或片段不存在"}, status_code=404)

    @app.exception_handler(ConflictError)
    async def conflict(request, error):
        return JSONResponse({"detail": str(error)}, status_code=409)

    @app.exception_handler(ValueError)
    async def invalid(request, error):
        return JSONResponse({"detail": str(error)}, status_code=422)

    @app.exception_handler(RequestValidationError)
    async def validation(request, error):
        # Do not echo a raw credential from a malformed login form.
        if request.url.path.rstrip("/") == "/api/connections/biliup":
            return JSONResponse({"detail": "请检查 biliup 网页用户名和密码"}, status_code=422)
        return await request_validation_exception_handler(request, error)

    @app.get("/api/health")
    def health():
        return {"application": "VTuberSongCut", "version": "0.1.0"}

    @app.get("/api/session")
    def session():
        return JSONResponse({"token": token}, headers={"Cache-Control": "no-store"})

    @app.get("/api/capabilities")
    def capabilities():
        return {**media.capabilities(), "detector_ready": (config.upstream / "src/infer.py").is_file(),
                "recognition": False, "alignment": False}

    @app.get("/api/subtitle-defaults")
    def get_subtitle_defaults() -> SubtitleDefaults:
        return store.subtitle_defaults()

    @app.put("/api/subtitle-defaults")
    def put_subtitle_defaults(body: SubtitleDefaults) -> SubtitleDefaults:
        return store.save_subtitle_defaults(body)

    @app.get("/api/projects")
    def projects() -> list[Project]:
        return store.projects()

    @app.post("/api/projects/upload", status_code=201)
    def upload(file: UploadFile = File(...)) -> Project:
        suffix = Path(file.filename or "").suffix.lower()
        if suffix not in MEDIA_SUFFIXES:
            raise HTTPException(415, "请选择 MP4、FLV、MKV、MOV、WebM、AVI、TS、M4V 或常见音频文件")
        folder = config.data / "media" / uuid4().hex
        folder.mkdir(parents=True)
        source = folder / ("source" + suffix)
        try:
            with source.open("wb") as output:
                shutil.copyfileobj(file.file, output, length=1024*1024)
            duration, has_video = media.probe(source)
            project = Project(name=Path(file.filename).stem, source_name=Path(file.filename).name,
                              source_file=str(source), duration_ms=duration, has_video=has_video, source_fps=media.source_fps(source) if has_video else None)
            store.create(project)
        except Exception as exc:
            shutil.rmtree(folder)
            if isinstance(exc, ValueError):
                raise
            raise HTTPException(422, "导入未完成，请检查磁盘空间和文件权限后重试") from exc
        finally:
            file.file.close()
        return project

    @app.get("/api/projects/{ident}")
    def project(ident: str) -> Project:
        return store.get(ident)

    @app.put("/api/projects/{ident}")
    def save(ident: str, body: SaveProject) -> Project:
        project = store.get(ident)
        project.clips = body.clips
        if "detector_model_id" in body.model_fields_set:
            if body.detector_model_id:
                library.resolve(body.detector_model_id)
            project.detector_model_id = body.detector_model_id
        if "detector_device" in body.model_fields_set:
            project.detector_device = body.detector_device
        saved = store.save(project, body.revision)
        if publishing:
            publishing.on_project_saved(saved)
        return saved

    @app.post("/api/projects/{ident}/detect", status_code=202)
    def detect(ident: str) -> Job:
        project = store.get(ident)
        if not project.detector_model_id:
            raise ValueError("请先选择主播声线模型并保存，再开始检测")
        with compute_lock:
            if any(j["status"] in {"queued", "running"} for j in training.jobs()):
                raise ConflictError("模型正在训练，请等待完成或取消训练后再检测")
            info, checkpoint = library.resolve(project.detector_model_id)
            device = library.resolve_device(project.detector_device)
            detector = AutoSlicerDetector(config.upstream, checkpoint, device, config.model_python, media.ffmpeg,
                                          postprocess=info.metadata.get("songcut_postprocess"))
            matched_char = characters.get(project.character_id) if project.character_id else characters.match_filename(project.source_name)
            return studio.detect(
                ident,
                detector,
                {"model_id": info.id, "model_name": info.name, "model_sha256": info.sha256, "device": device},
                use_scene_filter=(matched_char.use_scene_filter if matched_char is not None else True),
                default_performer=(matched_char.performer if matched_char is not None else ""),
            )

    @app.post("/api/projects/{ident}/preview", status_code=202)
    def preview(ident: str, force: bool = False) -> Job:
        return studio.preview(ident, force=force)

    @app.post("/api/projects/{ident}/clips/{clip_id}/export", status_code=202)
    def export(ident: str, clip_id: str) -> Job:
        return studio.export(ident, clip_id)

    @app.post("/api/projects/{ident}/export", status_code=202)
    def export_selection(ident: str, body: ExportSelection) -> Job:
        return studio.export_selection(ident, body)

    @app.post("/api/projects/{ident}/clips/{clip_id}/lyrics")
    def lyrics(ident: str, clip_id: str, body: ImportLyrics) -> Project:
        saved = studio.lyrics(ident, clip_id, body.text, body.offset_ms)
        if publishing:
            publishing.on_project_saved(saved)
        return saved

    @app.get("/api/projects/{ident}/clips/{clip_id}/lyrics/lrc")
    def clip_lrc(ident: str, clip_id: str):
        project = store.get(ident)
        clip = studio.find_clip(project, clip_id)
        return {
            "lrc": format_lrc(clip),
            "lines": len(clip.lyrics),
            "subtitle": clip.subtitle.model_dump(),
            "global_subtitle": store.subtitle_defaults().model_dump(),
        }

    @app.post("/api/projects/{ident}/clips/{clip_id}/lyrics/fetch")
    def fetch_clip_lrc(ident: str, clip_id: str, body: FetchLyrics):
        from . import song_lyrics
        project = store.get(ident)
        clip = studio.find_clip(project, clip_id)
        title = (body.title or clip.title).strip()
        artist = (body.artist or clip.original_artist).strip()
        if not title:
            raise ValueError("请先填写歌名再获取 LRC 歌词")
        lrc, provider = song_lyrics.fetch_synced_lrc(title, artist)
        if not lrc:
            raise ValueError("未找到匹配的带时间轴 LRC 歌词，可导入本地 .lrc 文件或手动粘贴")
        return {"lrc": lrc, "source": provider}

    @app.put("/api/projects/{ident}/clips/{clip_id}/subtitles")
    def update_clip_subtitles(ident: str, clip_id: str, body: UpdateSubtitles) -> Project:
        project = store.get(ident)
        clip = studio.find_clip(project, clip_id)
        if body.lrc.strip():
            clip.lyrics = parse_lrc(body.lrc, clip.start_ms + body.offset_ms, project.duration_ms)
        else:
            clip.lyrics = []
        if body.enabled and not clip.lyrics:
            raise ValueError("开启视频硬字幕前，请先填写或拉取带时间标签的 LRC 歌词")
        clip.subtitle.enabled = body.enabled
        clip.subtitle.customized = body.customized
        style_src = body if body.customized else store.subtitle_defaults()
        clip.subtitle.layout = style_src.layout
        clip.subtitle.position = style_src.position
        clip.subtitle.font_size = style_src.font_size
        clip.subtitle.margin_bottom = style_src.margin_bottom
        clip.subtitle.margin_x = style_src.margin_x
        clip.subtitle.color = style_src.color
        clip.subtitle.highlight = style_src.highlight
        clip.subtitle.outline_color = style_src.outline_color
        clip.subtitle.outline = style_src.outline
        clip.subtitle.shadow = style_src.shadow
        clip.subtitle.bold = style_src.bold
        saved = store.save(project, body.revision)
        if publishing:
            publishing.on_project_saved(saved)
        return saved

    @app.get("/api/projects/{ident}/media")
    def source_media(ident: str):
        project = store.get(ident)
        path = preview_path(project) or Path(project.source_file)
        if not path.is_file():
            raise HTTPException(404, "找不到录播文件，请检查原始素材路径")
        return FileResponse(path)

    @app.get("/api/projects/{ident}/waveform")
    def project_waveform(ident: str) -> list[int]:
        project = store.get(ident)
        return waveform(media.ffmpeg, Path(project.source_file), project.duration_ms)

    @app.post("/api/projects/{ident}/suggestions")
    def suggestions(ident: str):
        project = store.get(ident)
        history = store.jobs(limit=None, project_id=ident)
        char = characters.get(project.character_id) if project.character_id else characters.match_filename(project.source_name)
        return review_suggestions(project, history, config.data / "jobs", char.use_scene_filter if char else True)

    @app.get("/api/training/datasets/{dataset_id}/samples/{sample_id}/waveform")
    def training_waveform(dataset_id: str, sample_id: str) -> list[int]:
        sample = next((s for s in training.get_dataset(dataset_id)["samples"] if s["id"] == sample_id), None)
        if not sample:
            raise KeyError(sample_id)
        return waveform(media.ffmpeg, Path(sample["path"]), sample["duration_ms"])

    @app.get("/api/jobs")
    def jobs(project_id: str | None = None) -> list[Job]:
        return store.jobs(project_id=project_id)

    @app.get("/api/artifacts/{job_id}/{filename}")
    def artifact(job_id: str, filename: str, portable: bool = False):
        job = store.get_job(job_id)
        if not job or job.status != "succeeded" or filename not in job.artifacts or Path(filename).name != filename:
            raise HTTPException(404, "文件不存在或任务尚未完成")
        download = filename.replace("|", "｜") if portable else filename
        return FileResponse(config.data / "jobs" / job_id / filename, filename=download)

    @app.get("/api/models")
    def models(refresh: bool = False):
        items = library.list(seed=False)
        runtime = library.runtime_status(refresh)
        return {"models": items, "default_model_id": recordings.model_id or None,
                "engine_probing": runtime["engine_probing"], "devices": runtime["devices"], "engine_ready": runtime["engine_ready"],
                "engine_error": runtime["engine_error"] or library.seed_error}

    @app.post("/api/models/upload", status_code=201)
    def import_model(file: UploadFile = File(...), name: str = Form("")) -> ModelInfo:
        filename = Path((file.filename or "model.pt").replace("\\", "/")).name
        if Path(filename).suffix.lower() not in {".pt", ".pth"}:
            raise HTTPException(415, "请选择 AutoSlicer 训练得到的 .pt 或 .pth 模型")
        try:
            with tempfile.TemporaryDirectory(dir=config.data) as directory:
                path = Path(directory) / filename
                size = 0
                with path.open("wb") as output:
                    while chunk := file.file.read(1024*1024):
                        size += len(chunk)
                        if size > MAX_MODEL_BYTES:
                            raise HTTPException(413, "模型不能超过 256 MB")
                        output.write(chunk)
                return library.register_file(path, name or Path(filename).stem)
        finally:
            file.file.close()

    @app.get("/api/models/{model_id}/download")
    def download_model(model_id: str):
        info, path = library.resolve(model_id)
        return FileResponse(path, filename="voice-model.pt", media_type="application/octet-stream")

    def dataset_view(dataset):
        dataset.setdefault("character_id", None)
        for sample in dataset["samples"]:
            sample["preview_available"] = (config.data / "training/previews" / (sample["id"] + ".mp4")).is_file()
        return dataset

    @app.get("/api/training/datasets")
    def datasets():
        return [dataset_view(dataset) for dataset in training.datasets()]

    @app.post("/api/training/datasets", status_code=201)
    def create_dataset(body: CreateDataset):
        return dataset_view(training.create_dataset(body.name, body.target_name, body.character_id))

    @app.get("/api/training/datasets/{dataset_id}")
    def dataset(dataset_id: str):
        return dataset_view(training.get_dataset(dataset_id))

    @app.post("/api/training/datasets/{dataset_id}/samples", status_code=201)
    def add_sample(dataset_id: str, revision: int = Form(...), file: UploadFile = File(...)):
        training.get_dataset(dataset_id)
        suffix = Path(file.filename or "").suffix.lower()
        if suffix not in MEDIA_SUFFIXES:
            raise HTTPException(415, "请选择 MP4、FLV、MKV、MOV、WebM、AVI、TS、M4V 或常见音频素材")
        folder = config.data / "training/uploads" / uuid4().hex
        folder.mkdir(parents=True)
        path = folder / ("source" + suffix)
        try:
            with path.open("wb") as output:
                shutil.copyfileobj(file.file, output, length=1024*1024)
            duration, _ = media.probe(path)
            return dataset_view(training.add_sample(dataset_id, path, Path(file.filename).name, duration,
                                                   expected_revision=revision))
        except Exception:
            shutil.rmtree(folder)
            raise
        finally:
            file.file.close()

    @app.post("/api/training/datasets/{dataset_id}/samples/from-recording", status_code=201)
    def reference_recording(dataset_id: str, body: RecordingSample):
        if training.get_dataset(dataset_id)["revision"] != body.revision:
            raise ConflictError("数据集已更新，请重新载入")
        path = recordings.reference(body.recording_id)
        try:
            project = store.get(body.recording_id)
        except KeyError:
            project = None
        if project and Path(project.source_file) != path:
            raise ConflictError("录播项目素材已变化")
        duration = project.duration_ms if project else media.probe(path)[0]
        regions = []
        if project and body.import_project_clips:
            regions = [dict(start_ms=clip.start_ms, end_ms=clip.end_ms, label="target") for clip in project.clips]
        return dataset_view(training.add_sample(dataset_id, path, path.name, duration, split=body.split,
                            expected_revision=body.revision, recording_id=body.recording_id, regions=regions))

    @app.put("/api/training/datasets/{dataset_id}/samples/{sample_id}")
    def update_sample(dataset_id: str, sample_id: str, body: UpdateSample):
        return dataset_view(training.update_sample(dataset_id, sample_id, body.model_dump(exclude={"revision"}), body.revision))

    @app.delete("/api/training/datasets/{dataset_id}/samples/{sample_id}")
    def remove_sample(dataset_id: str, sample_id: str, body: DatasetRevision):
        return dataset_view(training.remove_sample(dataset_id, sample_id, body.revision))

    @app.get("/api/training/datasets/{dataset_id}/samples/{sample_id}/media")
    def training_media(dataset_id: str, sample_id: str):
        sample = next((s for s in training.get_dataset(dataset_id)["samples"] if s["id"] == sample_id), None)
        if not sample:
            raise KeyError(sample_id)
        preview = config.data / "training/previews" / (sample_id + ".mp4")
        return FileResponse(preview if preview.is_file() else sample["path"])

    @app.post("/api/training/datasets/{dataset_id}/samples/{sample_id}/preview", status_code=202)
    def training_preview(dataset_id: str, sample_id: str):
        sample = next((s for s in training.get_dataset(dataset_id)["samples"] if s["id"] == sample_id), None)
        if not sample:
            raise KeyError(sample_id)
        source = Path(sample["path"])
        if not preview_allowed(source):
            raise ValueError("原始录播禁止生成整场预览副本")
        project_id = "training-media:" + sample_id
        preview = config.data / "training/previews" / (sample_id + ".mp4")
        if preview.is_file():
            previous = next((job for job in store.jobs(project_id=project_id)
                             if job.kind == "training_preview" and job.status == "succeeded"), None)
            if previous:
                return previous
            completed = Job(project_id=project_id, kind="training_preview", status="succeeded", message="兼容预览已存在")
            store.save_job(completed)
            return completed
        def operation(job_id):
            directory = preview_directory(config.data, training=True)
            directory.mkdir(parents=True, exist_ok=True)
            temporary = directory / (sample_id + "." + job_id + ".pending.mp4")
            try:
                runner.update_progress(job_id, 0, "正在生成兼容预览")
                with preview_source(source):
                    media.preview(source, temporary, duration_ms=sample["duration_ms"],
                                  on_progress=lambda value: runner.update_progress(job_id, value),
                                  on_fallback=lambda: runner.reset_progress(job_id, "正在转换兼容预览"))
                temporary.replace(directory / preview.name)
            finally:
                temporary.unlink(missing_ok=True)
            return []
        return runner.submit(project_id, "training_preview", operation)

    @app.post("/api/training/datasets/{dataset_id}/train", status_code=202)
    def start_training(dataset_id: str, body: StartTraining):
        with compute_lock:
            if any(j.kind == "detect" and j.status in {"queued", "running"} for j in store.jobs(limit=None)):
                raise ConflictError("正在检测录播，请等待检测完成后再训练")
            settings = normalize_settings(body.settings)
            library.resolve_device(settings["device"])
            return training.start(dataset_id, settings, body.revision, mode=body.mode)

    @app.get("/api/training/jobs")
    def training_jobs():
        return training.jobs()

    @app.get("/api/training/jobs/{job_id}")
    def training_job(job_id: str):
        return training.get_job(job_id)

    @app.post("/api/training/jobs/{job_id}/cancel")
    def cancel_training(job_id: str):
        return training.cancel(job_id)

    @app.get("/help/faq.md")
    def faq_markdown():
        return FileResponse(config.root / "docs/FAQ.md", media_type="text/plain; charset=utf-8")

    def render_help_document(filename: str):
        import markdown
        source = (config.root / "docs" / filename).read_text(encoding="utf-8")
        source = source.replace("(MODELS.md", "(/help/models").replace("(FAQ.md", "(/help/faq")
        source = source.replace("(../packages/", "(https://github.com/Sakuranda/VTuberSongCut/blob/main/packages/")
        source = source.replace("(../patches/", "(https://github.com/Sakuranda/VTuberSongCut/blob/main/patches/")
        content = markdown.markdown(source,
                                    extensions=["fenced_code", "tables", "toc"])
        return HTMLResponse("<!doctype html><html lang='zh-CN'><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'>"
                            "<title>拾歌 · 使用帮助</title><style>body{max-width:850px;margin:40px auto;padding:0 24px;font:16px/1.8 system-ui;color:#30354e;background:#f7f8fc}"
                            "a{color:#5159a8}pre{overflow:auto;padding:18px;background:#eaecf7}h2{margin-top:36px}table{border-collapse:collapse}td,th{padding:8px;border:1px solid #d7dbeb}</style>"
                            "<a href='/'>← 返回拾歌</a>" + content + "</html>",
                            headers={"Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'"})

    @app.get("/help/faq", response_class=HTMLResponse)
    def faq():
        return render_help_document("FAQ.md")

    @app.get("/help/models", response_class=HTMLResponse)
    def model_help():
        return render_help_document("MODELS.md")

    web = config.root / "apps/web/dist"
    if web.is_dir():
        app.mount("/", StaticFiles(directory=web, html=True), name="web")
    return app


def _bind_sockets(hosts: tuple[str, ...], port: int):
    import socket
    sockets = []
    try:
        for host in hosts:
            family = socket.AF_INET6 if ":" in host else socket.AF_INET
            sock = socket.socket(family, socket.SOCK_STREAM)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            if family == socket.AF_INET6:
                sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
            sock.bind((host, port))
            sock.set_inheritable(False)
            sockets.append(sock)
    except Exception:
        for sock in sockets:
            sock.close()
        raise
    return sockets


def main():
    import uvicorn
    server = ServerConfig.load()
    app = create_app()
    if server.extra_hosts:
        sockets = _bind_sockets(server.listen_hosts, server.port)
        try:
            cfg = uvicorn.Config(app, host=server.host, port=server.port, access_log=False,
                                 proxy_headers=server.enabled, forwarded_allow_ips="127.0.0.1")
            uvicorn.Server(cfg).run(sockets=sockets)
        finally:
            for sock in sockets:
                sock.close()
        return
    uvicorn.run(app, host=server.host, port=server.port, access_log=False,
                proxy_headers=server.enabled, forwarded_allow_ips="127.0.0.1")


if __name__ == "__main__":
    main()
