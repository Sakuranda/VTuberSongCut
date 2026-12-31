"""Persistent, revisioned review queue. Only the confirmed submit route contacts the upload API."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from threading import Event, Lock, Thread
import json
import logging
import os
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import time

from fastapi import APIRouter, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse
from pydantic import Field, StrictBool
from typing import Literal

from . import cover, character_backfill
from .media_ownership import managed, managed_video, private_asset, publish_source
from . import song_search, song_lyrics
from .song_titles import (DEFAULT_TITLE, PLACEHOLDERS, TITLE_FORMAT, Song, SongEdit, apply_song,
                          filename, link_video, render_title)
from .adapters.lyrics import effective_subtitle_style
from .biliup import BiliupSubmissionUnknown
from .characters import CharacterUpdate
from .connections import Connections
from .domain import Clip, Project, Record, SubtitleDefaults, uid
from .store import ConflictError

log = logging.getLogger(__name__)

_PERMANENT_SONG_ERRORS = (
    "片段过短",
    "未安装识曲组件",
    "未配置可用的识曲服务",
    "无法提取音频",
    "片段有新的修改",
    "找不到原录播项目",
)
_TRANSIENT_SONG_MARKERS = (
    "限流",
    "连接识曲服务失败",
    "暂不可用",
    "请求失败",
    "返回异常",
    "仍在忙",
    "服务已重启",
    "正在关闭",
)


def is_retryable_song(song_data: Song | dict | None) -> bool:
    song = song_data if isinstance(song_data, Song) else Song.model_validate(song_data or {})
    msg = song.message or ""
    if any(marker in msg for marker in _PERMANENT_SONG_ERRORS):
        return False
    if song.status == "error":
        return True
    if song.status == "uncertain" and not song.title.strip():
        return any(marker in msg for marker in _TRANSIENT_SONG_MARKERS)
    return False


def _max_song_retries() -> int:
    raw = os.getenv("SONGCUT_SONG_MAX_RETRIES", "5").strip()
    try:
        return max(0, int(raw))
    except ValueError:
        return 5


def _retry_base_seconds() -> float:
    raw = os.getenv("SONGCUT_SONG_RETRY_BASE_SECONDS", "25").strip()
    try:
        return max(0.05, float(raw))
    except ValueError:
        return 25.0


class Fields(Record):
    description: str = ""
    tags: list[str] = Field(default_factory=lambda: ["虚拟主播", "翻唱", "直播切片"])
    tid: int = Field(default=31, ge=1)
    account: str = ""
    cover_prompt: str = "保留主播形象，突出舞台灯光和现场演唱氛围。只在曲名明确时加上简洁清晰的中文歌名。"
    copyright: int = Field(default=1, ge=1, le=2)
    source: str = ""


CoverProvider = Literal["auto", "codex", "antigravity"]
CoverEngine = Literal["codex", "antigravity"]
_COVER_LABELS: dict[str, str] = {"codex": "Codex", "antigravity": "Antigravity"}


def _render_changed(old: Clip, current: Clip) -> bool:
    return (
        old.start_ms != current.start_ms
        or old.end_ms != current.end_ms
        or old.lyrics != current.lyrics
        or old.subtitle != current.subtitle
    )


def _sync_clip_song(d: dict, project: Project, old: Clip | None, clip: Clip, *, default_performer: str = "") -> bool:
    prev_song = Song.model_validate(d.get("song") or {})
    clean_title = clip.title.strip()
    clean_artist = clip.original_artist.strip()
    is_named = bool(clean_title) and DEFAULT_TITLE.fullmatch(clean_title) is None
    prev_rendered = (
        render_title(d["_template"], project, old, lyric=prev_song.lyric, default_performer=default_performer)
        if old
        else ""
    )
    if is_named:
        if (
            prev_song.title != clean_title
            or prev_song.artist != clean_artist
            or prev_song.status not in {"matched", "manual"}
        ):
            same_title = prev_song.title == clean_title
            prev_song = Song(
                status="manual",
                title=clean_title,
                artist=clean_artist,
                lyric=prev_song.lyric if same_title else "",
                lyric_source=prev_song.lyric_source if same_title else "",
                candidates=prev_song.candidates,
                message="已从剪辑台同步歌名",
            )
            d["song"] = prev_song.model_dump()
    elif prev_song.title:
        prev_song = Song()
        d.pop("song", None)
    if old is None or clip.title != old.title or clip.performer != old.performer:
        if not d.get("_custom_title") or (prev_rendered and d.get("title") == prev_rendered):
            new_title = render_title(
                d["_template"], project, clip, lyric=prev_song.lyric, default_performer=default_performer
            )
            d["_custom_title"] = False
            changed = d.get("title") != new_title
            d["title"] = new_title
            return changed
    return False


class Defaults(Fields):
    title_template: str = Field(default=TITLE_FORMAT, min_length=1)
    cover_pre_prompt: str = Field(default="", max_length=8000)
    auto_cover: bool = True
    cover_provider: CoverProvider = "auto"
    auto_identify: bool = False
    include_lyrics: bool = True
    subtitle_defaults: SubtitleDefaults = Field(default_factory=SubtitleDefaults)


class CoverPresetUpdate(Record):
    cover_pre_prompt: str = Field(default="", max_length=8000)


class PresetImageLabel(Record):
    label: str = Field(default="", max_length=80)


class Revision(Record):
    revision: int


class CoverRequest(Revision):
    provider: CoverEngine | None = None
    feedback: str = Field(default="", max_length=1000)


class Edits(Fields, Revision):
    title: str
    scheduled_at: int | None = None


class Submit(Revision):
    confirmed: StrictBool


Decision = Literal["pending", "approved", "skipped", "needs_trim"]


class Review(Revision):
    decision: Decision


class Batch(Record):
    draft_ids: list[str]


class BatchReview(Batch):
    decision: Decision


class RetrySongs(Record):
    draft_ids: list[str] | None = None
    character_id: str = ""


class Resolution(Revision):
    action: Literal["confirm_submitted", "reopen_review"]


class Assignment(Record):
    project_id: str
    character_id: str


class Backfill(Record):
    assignments: list[Assignment]


def machine_busy(draft):
    return draft["status"] in {"preparing", "covering", "submitting"}


def render_reason(draft, clip, defaults, data):
    if not draft or not draft.get("_video") or not Path(draft["_video"]).is_file():
        return "missing_video"
    try:
        managed_video(data, Path(draft["_video"]), draft.get("id", ""))
    except ValueError:
        return "unmanaged_video"
    if clip and _render_changed(Clip.model_validate(draft["_clip"]), clip):
        return "clip_changed"
    if (clip and clip.subtitle.enabled and clip.lyrics and not clip.subtitle.customized
            and draft.get("_subtitle_style") and draft["_subtitle_style"] != defaults.model_dump()):
        return "subtitle_changed"
    return ""


class Publishing:
    def __init__(self, config, store, media, runner, characters=None):
        self.store, self.media, self.runner = store, media, runner
        self.characters = characters
        self.folder = managed(config.data, "publishing", config.data / "publishing")
        self.character_image_path = private_asset(config.data / "cover-character.jpg")
        self.preset_images_dir = private_asset(config.data / "cover-presets")
        self._preset_lock = Lock()
        self.connections = Connections(config.data, config.publish_staging)
        self.stopping = Event()
        self._retry_wakeup = Event()
        self._retry_lock = Lock()
        self._retry_schedule: dict[str, float] = {}
        # A cover job owns its draft snapshot exclusively. If a recognition ends
        # first, the cover writer must retire that token when it saves the snapshot.
        # Both accesses are serialized by BEGIN IMMEDIATE on the drafts database.
        self._finished_during_cover: set[str] = set()
        self.songs = ThreadPoolExecutor(max_workers=1, thread_name_prefix="song")
        self.covers = ThreadPoolExecutor(max_workers=1, thread_name_prefix="covers")
        self.router = APIRouter(prefix="/api")
        for path, func, method in [
            ("/publishing", self.listing, "GET"),
            ("/publishing/drafts/{draft_id}/decision", self.decision, "PATCH"),
            ("/publishing/drafts/batch-decision", self.batch_decision, "POST"),
            ("/publishing/drafts/batch-use-frame-cover", self.batch_frame, "POST"),
            ("/publishing/drafts/{draft_id}/resolve-uncertain", self.resolve_uncertain, "POST"),
            ("/publishing/sessions/{project_id}", self.session, "GET"),
            ("/publishing/retry-songs", self.retry_songs, "POST"),
            ("/characters/backfill-preview", self.backfill_preview, "POST"),
            ("/characters/backfill-apply", self.backfill_apply, "POST"),
            ("/publishing/settings", self.save_settings, "PUT"),
            ("/publishing/cover-preset", self.save_cover_preset, "PUT"),
            ("/publishing/preset-images", self.upload_preset_image, "POST"),
            ("/publishing/preset-images/{img_id}", self.get_preset_image, "GET"),
            ("/publishing/preset-images/{img_id}", self.update_preset_image, "PUT"),
            ("/publishing/preset-images/{img_id}", self.delete_preset_image, "DELETE"),
            ("/publishing/character-image", self.get_character_image, "GET"),
            ("/publishing/character-image", self.upload_character_image, "POST"),
            ("/publishing/character-image", self.delete_character_image, "DELETE"),
            ("/publishing/identify-retry", self.retry_identifications, "POST"),
            ("/projects/{ident}/sync", self.sync_project, "POST"),
            ("/projects/{ident}/clips/{clip_id}/prepare", self.prepare, "POST"),
            ("/publishing/{ident}", self.edit, "PUT"),
            ("/publishing/{ident}/identify", self.identify, "POST"),
            ("/publishing/{ident}/song", self.edit_song, "PUT"),
            ("/publishing/{ident}/cover", self.generate, "POST"),
            ("/publishing/{ident}/cover-approve", self.approve_cover, "POST"),
            ("/publishing/{ident}/defer", self.defer, "POST"),
            ("/publishing/{ident}/frame", self.frame, "POST"),
            ("/publishing/{ident}/submit", self.submit, "POST"),
            ("/publishing/{ident}/{asset}", self.asset, "GET"),
        ]:
            self.router.add_api_route(path, func, methods=[method])
        startup_retries: list[str] = []
        max_retries = _max_song_retries()
        with store.connect() as db:
            db.execute("CREATE TABLE IF NOT EXISTS publish_defaults (id INTEGER PRIMARY KEY, data TEXT)")
            db.execute("""CREATE TABLE IF NOT EXISTS drafts (id TEXT PRIMARY KEY, project_id TEXT, clip_id TEXT,
                          data TEXT NOT NULL, UNIQUE(project_id, clip_id))""")
            for raw, in db.execute("SELECT data FROM drafts ORDER BY rowid DESC").fetchall():
                d = json.loads(raw)
                interrupted = d.pop("_identifying", False)
                d.pop("_identify_token", None)
                if interrupted:
                    self._song_interrupted(d, "服务已重启，请重新识曲")
                if d["status"] == "submitting":
                    self._write(db, d, "uncertain", "提交期间服务重启，请先在 biliup 核对，避免重复投稿")
                elif d["status"] in {"preparing", "covering"}:
                    self._write(db, d, "failed", "服务重启，请重新准备视频或封面")
                elif interrupted:
                    self._write(db, d, d["status"], d["message"])
                if (max_retries > 0 and d.get("status") == "review"
                        and (interrupted or "_song_retries" in d or not d.get("_custom_title"))
                        and int(d.get("_song_retries", 0)) < max_retries
                        and is_retryable_song(d.get("song"))
                        and d.get("_video") and Path(d["_video"]).is_file()):
                    startup_retries.append(d["id"])
        if startup_retries:
            base = min(5.0, _retry_base_seconds())
            now = time.monotonic()
            with self._retry_lock:
                for idx, ident in enumerate(startup_retries):
                    self._retry_schedule[ident] = now + base + idx * 0.5
            self._retry_wakeup.set()
        self._retry_thread = Thread(target=self._retry_loop, name="song-retry", daemon=True)
        self._retry_thread.start()

    def close(self):
        self.stopping.set()
        song_search.shutdown_worker()
        self._retry_wakeup.set()
        self._retry_thread.join(timeout=3)
        self.songs.shutdown(wait=True, cancel_futures=True)
        self.covers.shutdown(wait=True)
        self.connections.close()

    def _character_for_project(self, project: Project | None):
        if self.characters is None or project is None:
            return None
        return self.characters.get(project.character_id) if project.character_id else self.characters.match_filename(project.source_name)

    def _performer_for_project(self, project: Project | None) -> str:
        char = self._character_for_project(project)
        return char.performer if char is not None else ""

    def _schedule_retry(self, ident: str, delay: float) -> None:
        with self._retry_lock:
            self._retry_schedule[ident] = time.monotonic() + max(0.0, delay)
        self._retry_wakeup.set()

    def _clear_retry(self, ident: str) -> None:
        with self._retry_lock:
            self._retry_schedule.pop(ident, None)

    def _cancel_identification(self, d: dict) -> None:
        """Invalidate both running and queued work under the draft write transaction."""
        d.pop("_identifying", None)
        d.pop("_identify_token", None)
        d.pop("_song_retries", None)
        self._clear_retry(d["id"])

    def _start_identification(self, d: dict) -> None:
        self._clear_retry(d["id"])
        d.update(_identifying=True, _identify_token=uid())

    def _queue_identification(self, d: dict, *, auto=False, is_retry=False) -> None:
        self.songs.submit(self._identify, d, auto, is_retry, token=d["_identify_token"])

    def _retry_loop(self) -> None:
        while not self.stopping.is_set():
            now = time.monotonic()
            due_id: str | None = None
            next_wait = 10.0
            with self._retry_lock:
                if self._retry_schedule:
                    ident, due_at = min(self._retry_schedule.items(), key=lambda kv: kv[1])
                    if due_at <= now:
                        due_id = ident
                    else:
                        next_wait = min(next_wait, max(0.05, due_at - now))
            if due_id is None:
                self._retry_wakeup.wait(timeout=next_wait)
                self._retry_wakeup.clear()
                continue
            if self._any_identifying():
                if self.stopping.wait(0.5):
                    break
                continue
            self._try_dispatch_retry(due_id, due_at=due_at)

    def _any_identifying(self) -> bool:
        with self.store.connect() as db:
            return db.execute(
                "SELECT 1 FROM drafts WHERE json_extract(data, '$._identifying') LIMIT 1"
            ).fetchone() is not None

    def _try_dispatch_retry(self, ident: str, *, due_at: float | None = None) -> bool:
        max_retries = _max_song_retries()
        if self.stopping.is_set():
            return False
        with self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if due_at is not None:
                # A manual edit may have cancelled or replaced the selected retry.
                with self._retry_lock:
                    if self._retry_schedule.get(ident) != due_at:
                        return False
                    self._retry_schedule.pop(ident)
            if max_retries <= 0:
                return False
            row = db.execute("SELECT data FROM drafts WHERE id=?", (ident,)).fetchone()
            if not row:
                return False
            d = json.loads(row[0])
            if (d.get("_identifying") or d.get("status") != "review"
                    or int(d.get("_song_retries", 0)) >= max_retries
                    or not is_retryable_song(d.get("song"))
                    or not d.get("_video") or not Path(d["_video"]).is_file()):
                return False
            proj_row = db.execute("SELECT data FROM projects WHERE id=?", (d["project_id"],)).fetchone()
            if not proj_row:
                return False
            project = Project.model_validate_json(proj_row[0])
            if Clip.model_validate(d["_clip"]) not in project.clips:
                return False
            self._start_identification(d)
            self._write(db, d, d["status"], d["message"])
        try:
            self._queue_identification(d, is_retry=True)
            return True
        except RuntimeError:
            return False

    def _character_for_draft(self, d: dict, project: Project | None = None):
        if self.characters is None:
            return None
        saved_id = str(d.get("character_id") or "").strip().lower()
        if saved_id:
            found = self.characters.get(saved_id)
            if found is not None:
                return found
        proj = project
        if proj is None and d.get("project_id"):
            with suppress(KeyError):
                proj = self.store.get(d["project_id"])
        return self._character_for_project(proj)

    def settings(self, character_id: str = ""):
        with self.store.connect() as db:
            row = db.execute("SELECT data FROM publish_defaults WHERE id=1").fetchone()
        result = Defaults.model_validate_json(row[0]) if row else Defaults()
        result.subtitle_defaults = self.store.subtitle_defaults()
        if character_id and self.characters is not None:
            char = self.characters.get(character_id)
            if char is not None:
                result.title_template = char.title_template
                result.description = char.description
                result.tags = list(char.tags)
                result.tid = char.tid
                result.account = char.account or result.account
                result.copyright = char.copyright
                result.source = char.source
                result.cover_prompt = char.cover_prompt
                result.cover_pre_prompt = char.cover_pre_prompt
                result.auto_cover = char.auto_cover
                result.auto_identify = char.auto_identify
                result.include_lyrics = char.include_lyrics
        return result

    def save_settings(self, body: Defaults, character_id: str = ""):
        if not body.title_template.strip() or re.search(r"[{}]", PLACEHOLDERS.sub("", body.title_template)):
            raise ValueError("请使用标题模板下方列出的变量")
        provided = set(body.model_fields_set)
        if character_id and self.characters is not None:
            char = self.characters.get(character_id)
            if char is None:
                raise HTTPException(404, "未找到该人物档案")
            global_existing = self.settings()
            if "subtitle_defaults" in provided:
                body.subtitle_defaults = self.store.save_subtitle_defaults(body.subtitle_defaults)
            else:
                body.subtitle_defaults = self.store.subtitle_defaults()
            if "cover_provider" in provided:
                global_existing.cover_provider = body.cover_provider
                with self.store.connect() as db:
                    db.execute("INSERT OR REPLACE INTO publish_defaults VALUES (1,?)", (global_existing.model_dump_json(),))
            else:
                body.cover_provider = global_existing.cover_provider
            next_pre_prompt = body.cover_pre_prompt if "cover_pre_prompt" in provided else char.cover_pre_prompt
            self.characters.update(
                char.id,
                CharacterUpdate(
                    title_template=body.title_template,
                    description=body.description,
                    tags=body.tags,
                    tid=body.tid,
                    account=body.account,
                    copyright=body.copyright,
                    source=body.source,
                    cover_prompt=body.cover_prompt,
                    cover_pre_prompt=next_pre_prompt,
                    auto_cover=body.auto_cover,
                    auto_identify=body.auto_identify if "auto_identify" in provided else char.auto_identify,
                    include_lyrics=body.include_lyrics if "include_lyrics" in provided else char.include_lyrics,
                ),
            )
            body.cover_pre_prompt = next_pre_prompt
            return body.model_dump(
                exclude={"auto_identify", "include_lyrics", "cover_provider", "subtitle_defaults", "cover_pre_prompt"} - provided
            )
        existing = self.settings()
        if "cover_pre_prompt" not in provided:
            body.cover_pre_prompt = existing.cover_pre_prompt
        if "subtitle_defaults" in provided:
            body.subtitle_defaults = self.store.save_subtitle_defaults(body.subtitle_defaults)
        else:
            body.subtitle_defaults = self.store.subtitle_defaults()
        with self.store.connect() as db:
            db.execute("INSERT OR REPLACE INTO publish_defaults VALUES (1,?)", (body.model_dump_json(),))
        return body.model_dump(
            exclude={"auto_identify", "include_lyrics", "cover_provider", "subtitle_defaults", "cover_pre_prompt"} - provided
        )

    def save_cover_preset(self, body: CoverPresetUpdate, character_id: str = ""):
        cleaned = body.cover_pre_prompt.strip()
        if character_id and self.characters is not None:
            char = self.characters.get(character_id)
            if char is None:
                raise HTTPException(404, "未找到该人物档案")
            updated = self.characters.update(char.id, CharacterUpdate(cover_pre_prompt=cleaned))
            return {"cover_pre_prompt": updated.cover_pre_prompt, "character_id": updated.id}
        current = self.settings()
        current.cover_pre_prompt = cleaned
        with self.store.connect() as db:
            db.execute("INSERT OR REPLACE INTO publish_defaults VALUES (1,?)", (current.model_dump_json(),))
        return {"cover_pre_prompt": current.cover_pre_prompt}

    def _resolve_preset_dir(self, character_id: str = "") -> tuple[Path, bool]:
        """Return (preset_dir, allow_legacy_fallback) for global or per-character preset galleries."""
        if not character_id:
            return self.preset_images_dir, True
        if self.characters is None:
            raise HTTPException(404, "未找到该人物档案")
        char = self.characters.get(character_id)
        if char is None:
            raise HTTPException(404, "未找到该人物档案")
        is_primary = self.characters._is_primary_legacy_room(char.prefix, char.name, char.room_url)
        char_dir = private_asset(self.preset_images_dir / char.id)
        # One-time seamless migration of pre-existing global preset images to the primary legacy character (ii7)
        if is_primary and not (char_dir / "manifest.json").is_file() and (self.preset_images_dir / "manifest.json").is_file():
            with suppress(OSError, ValueError):
                raw = json.loads((self.preset_images_dir / "manifest.json").read_text(encoding="utf-8"))
                if isinstance(raw, list):
                    char_dir.mkdir(parents=True, exist_ok=True)
                    copied = []
                    for row in raw[:6]:
                        if isinstance(row, dict) and isinstance(row.get("id"), str) and re.fullmatch(r"[0-9a-f]{12,32}", row["id"]):
                            src = self.preset_images_dir / f"{row['id']}.jpg"
                            if private_asset(src).is_file():
                                dst = char_dir / f"{row['id']}.jpg"
                                if not private_asset(dst).is_file():
                                    dst.write_bytes(src.read_bytes())
                                copied.append({"id": row["id"], "label": str(row.get("label") or "").strip()[:80]})
                    (char_dir / "manifest.json").write_text(json.dumps(copied, ensure_ascii=False), encoding="utf-8")
        return char_dir, is_primary

    def _load_preset_manifest(self, character_id: str = "") -> list[dict[str, object]]:
        preset_dir, allow_legacy = self._resolve_preset_dir(character_id)
        manifest = preset_dir / "manifest.json"
        items: list[dict[str, object]] = []
        if manifest.is_file():
            try:
                raw = json.loads(manifest.read_text(encoding="utf-8"))
                if isinstance(raw, list):
                    for row in raw:
                        if isinstance(row, dict) and isinstance(row.get("id"), str) and re.fullmatch(r"[0-9a-f]{12,32}", row["id"]):
                            img_path = preset_dir / f"{row['id']}.jpg"
                            if private_asset(img_path).is_file():
                                items.append({
                                    "id": row["id"],
                                    "label": str(row.get("label") or "").strip()[:80],
                                    "v": int(img_path.stat().st_mtime_ns // 1_000_000),
                                })
            except (OSError, ValueError):
                items = []
        elif allow_legacy and self.character_image_path.is_file():
            preset_dir.mkdir(parents=True, exist_ok=True)
            migrated_id = uid()[:16]
            dest = preset_dir / f"{migrated_id}.jpg"
            dest.write_bytes(self.character_image_path.read_bytes())
            items = [{
                "id": migrated_id,
                "label": "主人物设定参考图",
                "v": int(dest.stat().st_mtime_ns // 1_000_000),
            }]
            manifest.write_text(json.dumps(items, ensure_ascii=False), encoding="utf-8")
        return items[:6]

    def _save_preset_manifest(self, items: list[dict[str, object]], character_id: str = "") -> None:
        preset_dir, _ = self._resolve_preset_dir(character_id)
        preset_dir.mkdir(parents=True, exist_ok=True)
        manifest = preset_dir / "manifest.json"
        clean = [{"id": str(i["id"]), "label": str(i.get("label") or "").strip()[:80]} for i in items[:6]]
        manifest.write_text(json.dumps(clean, ensure_ascii=False), encoding="utf-8")

    def _character_image_info(self, character_id: str = "") -> dict[str, object]:
        _, allow_legacy = self._resolve_preset_dir(character_id)
        items = self._load_preset_manifest(character_id)
        if items:
            return {
                "preset_images": items,
                "has_character_image": True,
                "character_image_v": int(items[0]["v"]),
            }
        if allow_legacy and self.character_image_path.is_file():
            return {
                "preset_images": [],
                "has_character_image": True,
                "character_image_v": int(self.character_image_path.stat().st_mtime_ns // 1_000_000),
            }
        return {"preset_images": [], "has_character_image": False, "character_image_v": 0}

    def _validate_preset_id(self, img_id: str, character_id: str = "") -> Path:
        if not re.fullmatch(r"[0-9a-f]{12,32}", img_id):
            raise HTTPException(404, "未找到该预设参考图")
        preset_dir, _ = self._resolve_preset_dir(character_id)
        path = preset_dir / f"{img_id}.jpg"
        if not path.is_file():
            raise HTTPException(404, "未找到该预设参考图")
        return path

    def get_preset_image(self, img_id: str, character_id: str = ""):
        return FileResponse(self._validate_preset_id(img_id, character_id), media_type="image/jpeg")

    def upload_preset_image(self, file: UploadFile = File(...), label: str = Form(""), character_id: str = ""):
        suffix = Path(file.filename or "").suffix.lower()
        if suffix not in {".png", ".jpg", ".jpeg", ".webp"}:
            raise HTTPException(415, "请上传 PNG、JPG 或 WebP 格式的预设参考图")
        max_upload = 15 * 1024 * 1024
        with self._preset_lock:
            preset_dir, _ = self._resolve_preset_dir(character_id)
            current = self._load_preset_manifest(character_id)
            if len(current) >= 6:
                file.file.close()
                raise ValueError("最多可添加 6 张预设参考图，请先删除旧图后再添加")
            preset_dir.mkdir(parents=True, exist_ok=True)
            img_id = uid()[:16]
            dest = preset_dir / f"{img_id}.jpg"
            try:
                with TemporaryDirectory(dir=preset_dir) as tmp:
                    raw_path = Path(tmp) / ("upload" + suffix)
                    total = 0
                    with raw_path.open("wb") as out:
                        while chunk := file.file.read(512 * 1024):
                            total += len(chunk)
                            if total > max_upload:
                                raise HTTPException(413, "单张参考图不能超过 15 MB")
                            out.write(chunk)
                    cover.normalize_reference_image(self.media.ffmpeg, raw_path, dest)
            finally:
                file.file.close()
            default_label = label.strip()[:80] or ("主人物立绘" if not current else f"参考图 {len(current) + 1}")
            current.append({"id": img_id, "label": default_label})
            self._save_preset_manifest(current, character_id)
            return self._character_image_info(character_id)

    def update_preset_image(self, img_id: str, body: PresetImageLabel, character_id: str = ""):
        with self._preset_lock:
            self._validate_preset_id(img_id, character_id)
            current = self._load_preset_manifest(character_id)
            for item in current:
                if item["id"] == img_id:
                    item["label"] = body.label.strip()[:80]
                    break
            else:
                raise HTTPException(404, "未找到该预设参考图")
            self._save_preset_manifest(current, character_id)
            return self._character_image_info(character_id)

    def delete_preset_image(self, img_id: str, character_id: str = ""):
        with self._preset_lock:
            preset_dir, allow_legacy = self._resolve_preset_dir(character_id)
            path = preset_dir / f"{img_id}.jpg"
            if re.fullmatch(r"[0-9a-f]{12,32}", img_id):
                path.unlink(missing_ok=True)
            current = [i for i in self._load_preset_manifest(character_id) if i["id"] != img_id]
            self._save_preset_manifest(current, character_id)
            if not current and allow_legacy and not character_id:
                self.character_image_path.unlink(missing_ok=True)
            return self._character_image_info(character_id)

    def get_character_image(self):
        items = self._load_preset_manifest()
        if items:
            return FileResponse(self.preset_images_dir / f"{items[0]['id']}.jpg", media_type="image/jpeg")
        if not self.character_image_path.is_file():
            raise HTTPException(404, "尚未上传主人物参考图")
        return FileResponse(self.character_image_path, media_type="image/jpeg")

    def upload_character_image(self, file: UploadFile = File(...)):
        return self.upload_preset_image(file=file, label="主人物设定参考图")

    def delete_character_image(self):
        with self._preset_lock:
            for item in self._load_preset_manifest():
                (self.preset_images_dir / f"{item['id']}.jpg").unlink(missing_ok=True)
            (self.preset_images_dir / "manifest.json").unlink(missing_ok=True)
            self.character_image_path.unlink(missing_ok=True)
            return self._character_image_info()

    @staticmethod
    def _read(db, ident, revision=None):
        row = db.execute("SELECT data FROM drafts WHERE id=?", (ident,)).fetchone()
        if not row:
            raise KeyError(ident)
        d = json.loads(row[0])
        if revision is not None and (d["revision"] != revision or d["status"] not in {"review", "failed"}):
            raise ConflictError("稿件已变化或正在处理，请刷新复核队列")
        return d

    @staticmethod
    def _write(db, d, status, message):
        d.setdefault("review_decision", "pending")
        d.update(status=status, message=message, revision=d["revision"] + 1)
        d.pop("in_progress", None)
        db.execute("""INSERT INTO drafts VALUES (?,?,?,?) ON CONFLICT(id) DO UPDATE SET data=excluded.data""",
                   (d["id"], d["project_id"], d["clip_id"], json.dumps(d, ensure_ascii=False)))

    def _finish(self, d, status, message):
        with self.store.connect() as db:
            if d.get("status") == "covering" and status != "covering" and d.get("_identifying"):
                db.execute("BEGIN IMMEDIATE")
                token = d["_identify_token"]
                if token in self._finished_during_cover:
                    self._finished_during_cover.remove(token)
                    self._cancel_identification(d)
            self._write(db, d, status, message)
        return self._view(d)

    def _view(self, d, project=None, global_subtitle: SubtitleDefaults | None = None):
        project = project or self.store.get(d["project_id"])
        clip = Clip.model_validate(d["_clip"])
        global_sub = global_subtitle or self.store.subtitle_defaults()
        sub_enabled = bool(clip.subtitle.enabled and clip.lyrics)
        sub_stale = bool(
            sub_enabled
            and not clip.subtitle.customized
            and d.get("_subtitle_style")
            and d["_subtitle_style"] != global_sub.model_dump()
        )
        result = {k: v for k, v in d.items() if not k.startswith("_")}
        char = self._character_for_draft(d, project)
        song = Song.model_validate(d.get("song") or {})
        if d.get("_identifying"):
            song.status, song.message = "recognizing", "正在后台识曲，可随时手动填写或剪辑"
        current = next((item for item in project.clips if item.id == d["clip_id"]), None)
        # Show the saved edit immediately. Keep _clip tied to the MP4 for
        # render checks, recognition duration and the submission guard.
        edited = current if current and d["status"] in {"review", "failed"} else clip
        reason = render_reason(d, current, global_sub, self.folder.parent)
        result.update(song=song.model_dump(), filename=filename(d["title"]),
                      character_id=char.id if char is not None else "",
                      character_name=char.name if char is not None else "",
                      has_video=bool(d["_video"] and Path(d["_video"]).is_file()),
                      has_cover=self._cover(d).is_file(), clip_title=edited.title,
                      in_progress=machine_busy(d), machine_busy=machine_busy(d),
                      review_decision=d.get("review_decision", "pending"),
                      needs_render=bool(reason), render_reason=reason,
                      updated_at=float(d.get("_updated_at", 0.0)),
                      subtitle_enabled=sub_enabled,
                      subtitle_lines=len(clip.lyrics),
                      subtitle_customized=clip.subtitle.customized,
                      subtitle_stale=sub_stale,
                      start_ms=edited.start_ms, end_ms=edited.end_ms, source_name=project.source_name)
        if clip in project.clips:
            result["project_revision"] = project.revision
        return result

    def listing(self):
        global_sub = self.store.subtitle_defaults()
        with self.store.connect() as db:
            rows = db.execute("SELECT data FROM drafts ORDER BY rowid DESC").fetchall()
            projects = {ident: Project.model_validate_json(raw) for ident, raw in db.execute(
                "SELECT id,data FROM projects WHERE id IN (SELECT project_id FROM drafts)")}
        items = []
        for raw, in rows:
            d = json.loads(raw)
            project = projects.get(d["project_id"])
            if project is None:
                continue
            if any(c.id == d["clip_id"] for c in project.clips) or d["status"] in {"submitted", "uncertain", "submitting"}:
                items.append(self._view(d, project, global_sub))
        available = song_search.local_enabled() or song_search.song_identification.any_provider_available()
        conn_status = self.connections.status()
        characters_payload = []
        if self.characters is not None:
            with suppress(Exception):
                self.characters.sync_from_biliup()
            for char in self.characters.all():
                characters_payload.append({
                    **char.model_dump(),
                    "preset_images": self._load_preset_manifest(char.id),
                })
        return {
            "antigravity": False,
            **conn_status,
            **self._character_image_info(),
            "characters": characters_payload,
            "settings": self.settings(),
            "items": items,
            "song_available": available,
            "song_cooldown": song_search.song_identification.get_cooldown_status(),
        }

    def _cover(self, d):
        return private_asset(managed(self.folder.parent, "publishing", self.folder / d["id"] / "cover.jpg"))

    def asset(self, ident: str, asset: str, portable: bool = False):
        with self.store.connect() as db:
            d = self._read(db, ident)
        path = {"cover": self._cover(d), "video": Path(d["_video"])}[asset]
        if not path.is_file() or d["status"] == "preparing":
            raise KeyError(asset)
        if asset == "video":
            path = publish_source(self.folder.parent, path, draft_id=d["id"])
            name = filename(d["title"], portable=portable)
            return FileResponse(path, filename=name, content_disposition_type="inline")
        return FileResponse(path)

    def edit(self, ident: str, body: Edits):
        with self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            d = self._read(db, ident, body.revision)
            title_changed = d["title"] != body.title
            if title_changed:
                d["_custom_title"] = True
                self._cancel_identification(d)
            d["_updated_at"] = time.time()
            d.update(body.model_dump(exclude={"revision"}))
            self._write(db, d, d["status"], "已保存修改" if d["status"] == "review" else d["message"])
        if title_changed:
            self._named_copy(d)
        return self._view(d)

    def defer(self, ident: str, body: Revision):
        with self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            d = self._read(db, ident, body.revision)
            self._write(db, d, d["status"], "已移回待复核列表")
        return self._view(d)

    def _begin(self, project, clip, auto=False):
        char = self._character_for_project(project)
        defaults = self.settings(char.id if char is not None else "")
        with self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            # Saving a name (or finishing recognition) can race the earlier
            # project read. Changes to other clips do not invalidate this MP4.
            row = db.execute("SELECT data FROM projects WHERE id=?", (project.id,)).fetchone()
            latest = Project.model_validate_json(row[0]) if row else None
            if not latest or latest.source_file != project.source_file or clip not in latest.clips:
                if auto:
                    return None
                raise ConflictError("片段有新的修改，请刷新后重新准备成片")
            project = latest
            row = db.execute("SELECT data FROM drafts WHERE project_id=? AND clip_id=?", (project.id, clip.id)).fetchone()
            keep_ai_cover = False
            if row:
                d = json.loads(row[0])
                if auto and d["status"] != "failed":
                    return None
                if d["status"] not in {"review", "failed"}:
                    raise ConflictError("稿件正在处理或已交给 biliup，请勿重复提交")
                keep_ai_cover = bool(d.get("_ai_cover")) and self._cover(d).is_file()
                if char is not None and not d.get("character_id"):
                    d["character_id"] = char.id
            else:
                d = defaults.model_dump(
                    exclude={
                        "title_template",
                        "cover_pre_prompt",
                        "auto_cover",
                        "cover_provider",
                        "auto_identify",
                        "include_lyrics",
                        "subtitle_defaults",
                    }
                )
                d.update(id=uid(), revision=0, project_id=project.id, clip_id=clip.id,
                         character_id=char.id if char is not None else "",
                         _template=defaults.title_template, _custom_title=False, scheduled_at=None)
                if d.get("copyright") == 2:
                    d["source"] = d["source"] or (char.room_url if char is not None else "") or os.getenv("SONGCUT_SOURCE_URL", "")
                else:
                    d["source"] = ""
            if not auto:
                d["_updated_at"] = time.time()
            self._cancel_identification(d)
            song = Song.model_validate(d.get("song") or {})
            clean_title = clip.title.strip()
            is_named = bool(clean_title) and DEFAULT_TITLE.fullmatch(clean_title) is None
            if song.title and clean_title != song.title:
                song = Song(candidates=song.candidates)
                d.pop("song", None)
            if is_named and song.title != clean_title:
                song = Song(
                    status="manual",
                    title=clean_title,
                    artist=clip.original_artist.strip(),
                    candidates=song.candidates,
                    message="已从剪辑台同步歌名",
                )
                d["song"] = song.model_dump()
            if not d["_custom_title"]:
                d["title"] = render_title(
                    d["_template"],
                    project,
                    clip,
                    lyric=song.lyric,
                    default_performer=self._performer_for_project(project),
                )
            d["_auto_identify"] = (defaults.auto_identify and song.status != "manual"
                                   and DEFAULT_TITLE.fullmatch(clip.title) is not None)
            if keep_ai_cover:
                d["_keep_cover"] = True
            else:
                d.pop("_keep_cover", None)
                d["cover_review_required"] = False
                d["_ai_cover"] = False
            if clip.subtitle.enabled and clip.lyrics:
                d["_subtitle_style"] = effective_subtitle_style(clip, self.store.subtitle_defaults()).model_dump()
            else:
                d.pop("_subtitle_style", None)
            d.update(project_revision=project.revision, _clip=clip.model_dump(), _video="",
                     _auto=defaults.auto_cover and not keep_ai_cover and not d.get("_use_frame"))
            self._write(db, d, "preparing", "正在准备 MP4 成片" if keep_ai_cover else "正在准备 MP4 和视频截图")
        return d

    def on_project_saved(self, project: Project) -> None:
        to_link: list[dict] = []
        with self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            # A sibling song can finish between the project save and this callback.
            # Sync the latest committed clips, never a stale copy of their titles.
            row = db.execute("SELECT data FROM projects WHERE id=?", (project.id,)).fetchone()
            if not row:
                return
            project = Project.model_validate_json(row[0])
            clips_by_id = {c.id: c for c in project.clips}
            rows = db.execute("SELECT data FROM drafts WHERE project_id=?", (project.id,)).fetchall()
            for (raw,) in rows:
                d = json.loads(raw)
                if d.get("status") not in {"review", "failed"}:
                    continue
                clip = clips_by_id.get(d["clip_id"])
                if clip is None:
                    continue
                old = Clip.model_validate(d["_clip"])
                render_changed = _render_changed(old, clip)
                meta_changed = (
                    clip.title != old.title
                    or clip.original_artist != old.original_artist
                    or clip.performer != old.performer
                )
                if not render_changed and clip == old:
                    continue
                dirty = False
                title_changed = False
                if render_changed or meta_changed:
                    d["_updated_at"] = time.time()
                    dirty = True
                if meta_changed:
                    title_changed = _sync_clip_song(
                        d, project, old, clip, default_performer=self._performer_for_project(project)
                    )
                    if (d.get("song") or {}).get("status") == "manual":
                        self._cancel_identification(d)
                    if render_changed:
                        d["_clip"].update(title=clip.title, original_artist=clip.original_artist, performer=clip.performer)
                if not render_changed:
                    d["_clip"] = clip.model_dump()
                    d["project_revision"] = project.revision
                    dirty = True
                if dirty:
                    if render_changed and meta_changed:
                        msg = "已同步歌名，切点有调整，同步或重导出后更新成片"
                    elif meta_changed:
                        msg = "已从剪辑台同步歌名"
                    else:
                        msg = d["message"]
                    self._write(db, d, d["status"], msg)
                    if title_changed and not render_changed and d.get("_video") and Path(d["_video"]).is_file():
                        to_link.append(d.copy())
        for item in to_link:
            self._named_copy(item)

    def backfill_preview(self):
        with self.store.connect() as db:
            return {"items": character_backfill.preview(db)}

    def backfill_apply(self, body: Backfill):
        with self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            return character_backfill.apply_assignments(db, body.model_dump()["assignments"])

    def retry_songs(self, body: RetrySongs | None = None, character_id: str = ""):
        body = body or RetrySongs()
        return self.retry_identifications(body.character_id or character_id, body.draft_ids)

    def decision(self, draft_id: str, body: Review):
        with self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            draft = self._read(db, draft_id, body.revision)
            draft["review_decision"] = body.decision
            self._write(db, draft, draft["status"], draft["message"])
        return self._view(draft)

    def resolve_uncertain(self, draft_id: str, body: Resolution):
        with self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            draft = self._read(db, draft_id)
            if draft["revision"] != body.revision or draft["status"] != "uncertain":
                raise ConflictError("稿件已变化或无需核对")
            if body.action == "confirm_submitted":
                self._write(db, draft, "submitted", "人工确认已投稿")
            else:
                self._write(db, draft, "review", "人工确认未投稿，已恢复复核")
        return self._view(draft)

    def _batch(self, ids, operation):
        items, errors = [], []
        for ident in dict.fromkeys(ids):
            try:
                with self.store.connect() as db:
                    revision = self._read(db, ident)["revision"]
                items.append(operation(ident, revision))
            except (KeyError, ConflictError, ValueError, OSError):
                errors.append({"draft_id": ident, "message": "稿件不可用或已变化"})
        return dict(items=items, errors=errors)

    def batch_decision(self, body: BatchReview):
        return self._batch(body.draft_ids, lambda ident, rev: self.decision(ident, Review(revision=rev, decision=body.decision)))

    def batch_frame(self, body: Batch):
        return self._batch(body.draft_ids, lambda ident, rev: self.frame(ident, Revision(revision=rev)))

    def session(self, project_id: str):
        project = self.store.get(project_id)
        defaults = self.store.subtitle_defaults()
        with self.store.connect() as db:
            drafts = [self._view(json.loads(raw), project, defaults) for raw, in db.execute(
                "SELECT data FROM drafts WHERE project_id=?", (project_id,))]
        by_clip = {draft["clip_id"]: draft for draft in drafts}
        counts = dict(total=len(project.clips), pending=0, approved=0, skipped=0, needs_trim=0, submitted=0, failed=0, busy=0)
        clips = []
        for clip in project.clips:
            draft = by_clip.get(clip.id)
            reason = draft["render_reason"] if draft else "missing_video"
            clips.append(dict(**clip.model_dump(), needs_render=bool(reason), render_reason=reason))
            if draft and draft["machine_busy"]:
                counts["busy"] += 1
            elif draft and draft["status"] in {"submitted", "failed"}:
                counts[draft["status"]] += 1
            else:
                counts[draft["review_decision"] if draft else "pending"] += 1
        return dict(project_id=project_id, clips=clips, drafts=drafts, summary=counts)

    def _render_clip(self, project, clip, draft, progress):
        data = self.folder.parent
        folder = managed(data, "exports", data / "exports" / project.id)
        folder.mkdir(parents=True, exist_ok=True)
        output = managed(data, "exports", folder / (draft["id"] + ".mp4"))
        with TemporaryDirectory(dir=folder) as tmp:
            video = self.media.review_video(project, clip, Path(tmp), on_progress=progress)
            video.replace(output)
        self._ready(draft, output)

    def sync_project(self, ident: str, body: Revision):
        project = self.store.get(ident)
        if project.revision != body.revision:
            raise ConflictError("录播已修改，请重新载入")
        self.on_project_saved(project)
        with self.store.connect() as db:
            drafts = {key: json.loads(raw) for key, raw in db.execute(
                "SELECT clip_id,data FROM drafts WHERE project_id=?", (project.id,))}
        defaults = self.store.subtitle_defaults()
        selected = []
        for clip in project.clips:
            draft = drafts.get(clip.id)
            if draft and (machine_busy(draft) or draft["status"] not in {"review", "failed"}):
                continue
            if project.has_video and render_reason(draft, clip, defaults, self.folder.parent):
                selected.append(clip)
        summary = dict(synced=0, failed=0, skipped=len(project.clips) - len(selected), errors=[])

        def render_batch(job):
            for index, clip in enumerate(selected):
                draft = None
                try:
                    current = self.store.get(ident)
                    if clip not in current.clips or current.source_file != project.source_file:
                        summary["skipped"] += 1
                        continue
                    draft = self._begin(current, clip)
                    self._render_clip(current, clip, draft, lambda value: self.runner.update_progress(
                        job, (index + value) / len(selected)))
                    if draft["status"] == "failed":
                        raise ValueError(draft["message"])
                    summary["synced"] += 1
                except Exception:
                    log.exception("Clip sync failed: %s", clip.id)
                    message = "成片准备失败，请检查视频、字幕设置和磁盘空间后重试"
                    if draft and draft["status"] == "preparing":
                        self._finish(draft, "failed", message)
                    summary["failed"] += 1
                    summary["errors"].append(dict(clip_id=clip.id, message=message))
            return []

        if selected:
            self.runner.submit(project.id, "prepare", render_batch, project.revision, wait=True)
        return {**self.listing(), "queued": len(selected), **summary}

    def prepare(self, ident: str, clip_id: str, body: Revision):
        project = self.store.get(ident)
        if project.revision != body.revision:
            raise ConflictError("录播已修改，请重新载入")
        clip = next((c for c in project.clips if c.id == clip_id), None)
        if not clip or not project.has_video:
            raise ValueError("请选择包含视频的片段")
        def render(job):
            try:
                self._render_clip(project, clip, d, lambda value: self.runner.update_progress(job, value))
            except Exception:
                self._finish(d, "failed", "成片准备失败，请检查视频、字幕设置和磁盘空间后重试")
                raise
            return []
        # Acquire a slot before changing the existing review snapshot.
        with self.runner.reserve(project.id):
            d = self._begin(project, clip)
            result = self._view(d, project)
            try:
                self.runner.submit(project.id, "prepare", render, project.revision)
            except Exception:
                self._finish(d, "failed", "无法启动成片任务，请稍后重试")
                raise
        return result

    def on_export(self, project: Project, clip: Clip, path: Path):
        d = self._begin(project, clip, auto=True)
        if d:
            self._ready(d, path)

    def _ready(self, d, path):
        self._cover(d).parent.mkdir(parents=True, exist_ok=True)
        d["_video"] = str(path)
        keep_cover = bool(d.pop("_keep_cover", False)) and self._cover(d).is_file()
        if not keep_cover:
            self._cover(d).unlink(missing_ok=True)
            try:
                self._snapshot(d, self._cover(d))
            except Exception:
                log.exception("Cannot prepare thumbnail for draft %s", d["id"])
                self._finish(d, "failed", "成片已保存，截图失败，请重新截取封面")
                return
        if d.get("_auto_identify"):
            self._start_identification(d)
            self._finish(d, "review", "成片已保存，请复核歌名、切点和封面")
            self._queue_identification(d, auto=True)
        elif keep_cover:
            self._finish(d, "review", "成片已重新压制并保留原有封面，请预览确认")
            if d.get("song"):
                self._named_copy(d)
        elif d["_auto"] and (providers := self._available_cover_providers()):
            self._start_cover(d, providers)
        else:
            self._finish(d, "review", "已使用视频截图，请复核切点、标题和封面")
            if d.get("song"):
                self._named_copy(d)

    def _named_copy(self, d):
        if os.getenv("SONGCUT_NAMED_EXPORTS") == "1":
            try:
                # A song can be saved after trimming but before re-exporting.
                # Do not give the obsolete MP4 the new edit's name.
                if Clip.model_validate(d["_clip"]) not in self.store.get(d["project_id"]).clips:
                    return
                link_video(self.folder.parent, d)
            except (KeyError, ValueError, OSError):
                log.exception("Could not create named hard link for %s", d["id"])

    def identify(self, ident: str, body: Revision):
        with self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            d = self._read(db, ident, body.revision)
            if d.get("_identifying"):
                raise ConflictError("稿件已在后台识曲，请勿重复提交")
            if (d.get("song") or {}).get("status") == "manual":
                return self._view(d)
            if not Path(d["_video"]).is_file():
                raise ValueError("请先准备成片")
            d.pop("_song_retries", None)
            self._start_identification(d)
            self._write(db, d, d["status"], d["message"])
        view = self._view(d)
        self._queue_identification(d)
        return view

    def retry_identifications(self, character_id: str = "", draft_ids: list[str] | None = None):
        """Reset retry counters and queue review drafts with failed or transient-degraded recognition."""
        target_char = character_id.strip().lower()
        selected = set(draft_ids) if draft_ids is not None else None
        immediate: dict | None = None
        scheduled: list[str] = []
        busy_now = self._any_identifying()
        with self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            rows = db.execute("""SELECT d.data, p.data FROM drafts d JOIN projects p ON d.project_id=p.id
                                 ORDER BY d.rowid DESC""").fetchall()
            for raw, proj_raw in rows:
                d = json.loads(raw)
                if selected is not None and d["id"] not in selected:
                    continue
                if d.get("_identifying") or d.get("status") != "review":
                    continue
                if not d.get("_video") or not Path(d["_video"]).is_file():
                    continue
                project = Project.model_validate_json(proj_raw)
                if target_char:
                    proj_char = self._character_for_project(project)
                    actual_char_id = (d.get("character_id") or project.character_id or (proj_char.id if proj_char else "")).strip().lower()
                    if (actual_char_id or "__unassigned__") != target_char:
                        continue
                if Clip.model_validate(d["_clip"]) not in project.clips:
                    continue
                if not is_retryable_song(d.get("song")):
                    continue
                d["_song_retries"] = 0
                if immediate is None and not busy_now:
                    self._start_identification(d)
                    self._write(db, d, d["status"], d["message"])
                    immediate = d
                else:
                    db.execute("UPDATE drafts SET data=? WHERE id=?",
                               (json.dumps(d, ensure_ascii=False), d["id"]))
                    scheduled.append(d["id"])
            for idx, ident in enumerate(scheduled):
                self._schedule_retry(ident, idx * 0.2)
        if immediate is not None:
            self._queue_identification(immediate)
        total = (1 if immediate is not None else 0) + len(scheduled)
        return {**self.listing(), "queued": total}

    def edit_song(self, ident: str, body: SongEdit):
        if not body.title.strip():
            raise ValueError("请输入原曲歌名")
        with self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            d = self._read(db, ident, body.revision)
            proj_row = db.execute("SELECT data FROM projects WHERE id=?", (d["project_id"],)).fetchone()
            project = Project.model_validate_json(proj_row[0]) if proj_row else None
            song = Song(status="manual", title=body.title.strip(), artist=body.artist.strip(),
                        lyric=body.lyric.strip(), lyric_source="手动填写" if body.lyric.strip() else "",
                        candidates=(d.get("song") or {}).get("candidates", []), message="已按手动填写的歌名更新")
            apply_song(db, d, song, manual=True, default_performer=self._performer_for_project(project))
            self._cancel_identification(d)
            self._write(db, d, d["status"], d["message"])
        self._named_copy(d)
        return self._view(d)

    @staticmethod
    def _song_interrupted(d, message):
        song = Song.model_validate(d.get("song") or {})
        if not song.title:
            song.status = "error"
        song.message = message
        d["song"] = song.model_dump()

    def _identification_draft(self, ident: str, token: str) -> dict | None:
        with self.store.connect() as db:
            current = self._read(db, ident)
        if current.get("_identifying") and current.get("_identify_token") == token:
            return current
        return None

    def _identify(self, initial, auto, is_retry=False, *, token: str):
        # Skip obsolete work before decoding and before any optional lyric request.
        if not self._identification_draft(initial["id"], token):
            return
        try:
            clip = Clip.model_validate(initial["_clip"])
            result = Song.model_validate(song_search.identify(
                Path(initial["_video"]), clip.end_ms - clip.start_ms, self.media.ffmpeg, stopping=self.stopping))
            current = self._identification_draft(initial["id"], token)
            if current is None:
                return
            char_for_song = self._character_for_draft(current)
            include_lyrics = (
                char_for_song.include_lyrics if char_for_song is not None else self.settings().include_lyrics
            )
            if not include_lyrics:
                result.lyric = result.lyric_source = ""
            elif (result.status == "matched" and not result.lyric
                  and current["status"] in {"review", "failed"} and not self.stopping.is_set()):
                result.lyric, result.lyric_source = song_lyrics.find_lyric(result.title, result.artist)
        except Exception:
            log.exception("Identification failed for %s", initial["id"])
            result = Song(status="error", message="识曲暂不可用，可重试或手动填写")
        retry_delay: float | None = None
        with self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            d = self._read(db, initial["id"])
            if not d.get("_identifying") or d.get("_identify_token") != token:
                return
            if d["status"] == "covering":
                self._finished_during_cover.add(token)
                return
            if d["status"] not in {"review", "failed"} or (d.get("song") or {}).get("status") == "manual":
                return
            d.pop("_identifying")
            d.pop("_identify_token")
            try:
                proj_row = db.execute("SELECT data FROM projects WHERE id=?", (d["project_id"],)).fetchone()
                project = Project.model_validate_json(proj_row[0]) if proj_row else None
                apply_song(db, d, result, default_performer=self._performer_for_project(project))
            except ConflictError as exc:
                self._song_interrupted(d, str(exc))
                d.pop("_song_retries", None)
                auto = False
            else:
                max_retries = _max_song_retries()
                current_song = d.get("song") or {}
                if max_retries > 0 and is_retryable_song(current_song):
                    attempts = int(d.get("_song_retries", 0)) + (1 if is_retry else 0)
                    d["_song_retries"] = attempts
                    if attempts < max_retries:
                        base = _retry_base_seconds()
                        backoff = min(900.0, base * (2 ** attempts))
                        cooldown = song_search.song_identification.cooldown_remaining()
                        retry_delay = max(backoff, cooldown + 2.0 if cooldown > 0 else 0.0)
                else:
                    d.pop("_song_retries", None)
            self._write(db, d, d["status"], d["message"])
            if retry_delay is not None and not self.stopping.is_set():
                self._schedule_retry(d["id"], retry_delay)
            else:
                self._clear_retry(d["id"])
                self._retry_wakeup.set()
        self._named_copy(d)
        if (auto and d["_auto"] and not d.get("_ai_cover") and not self.stopping.is_set()
                and (providers := self._available_cover_providers())):
            try:
                self._start_cover(self._claim_cover(d["id"], Revision(revision=d["revision"]), manual=False), providers)
            except ConflictError:
                pass

    def _available_cover_providers(self, requested: CoverEngine | None = None) -> list[CoverEngine]:
        st = self.connections.status()
        online: dict[CoverEngine, bool] = {
            "codex": bool(st.get("codex")),
            "antigravity": bool(st.get("antigravity")),
        }
        if requested is not None:
            return [requested] if online.get(requested) else []
        pref = self.settings().cover_provider
        if pref == "codex":
            return ["codex"] if online["codex"] else []
        if pref == "antigravity":
            return ["antigravity"] if online["antigravity"] else []
        return [p for p in ("codex", "antigravity") if online[p]]

    def _snapshot(self, d, dest):
        clip = d["_clip"]
        cover.snapshot(self.media.ffmpeg, Path(d["_video"]), dest, clip["end_ms"] - clip["start_ms"])

    def _claim_cover(self, ident, body, *, manual: bool = True):
        with self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            d = self._read(db, ident, body.revision)
            if not Path(d["_video"]).is_file():
                raise ValueError("请先准备成片")
            if manual:
                d["_updated_at"] = time.time()
                d["_auto"] = False
            self._write(db, d, "covering", "正在准备封面")
        return d

    def frame(self, ident: str, body: Revision):
        d = self._claim_cover(ident, body, manual=True)
        try:
            self._snapshot(d, self._cover(d))
        except Exception:
            return self._finish(d, "failed", "截取失败，请检查成片后重试")
        d["cover_review_required"] = False
        d["_ai_cover"] = False
        d["_use_frame"] = True
        d.pop("cover_feedback", None)
        return self._finish(d, "review", "已切换为视频截图封面，请复核")

    def approve_cover(self, ident: str, body: Revision):
        with self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            d = self._read(db, ident, body.revision)
            if not self._cover(d).is_file():
                raise ValueError("尚未生成可确认的封面图片")
            d["cover_review_required"] = False
            d["_auto"] = False
            d["_updated_at"] = time.time()
            self._write(db, d, d["status"], "封面已人工确认，可提交投稿")
        return self._view(d)

    def generate(self, ident: str, body: CoverRequest):
        providers = self._available_cover_providers(body.provider)
        if not providers:
            target = body.provider or self.settings().cover_provider
            if target == "codex":
                raise ValueError("请先在账号连接中登录 Codex")
            if target == "antigravity":
                raise ValueError("请先在账号连接中登录 Antigravity")
            raise ValueError("请先在账号连接中登录 Codex 或 Antigravity")
        return self._start_cover(self._claim_cover(ident, body), providers, body.feedback.strip())

    def _start_cover(
        self,
        d,
        providers: list[CoverEngine] | None = None,
        feedback: str = "",
    ):
        chain = providers or ["codex"]
        label = _COVER_LABELS.get(chain[0], "AI")
        if feedback:
            d["cover_feedback"] = feedback
        action_text = f"{label} 正在按修改意见重新生成封面" if feedback else f"{label} 正在生成封面"
        view = self._finish(d, "covering", action_text)
        self.covers.submit(self._generate, d, chain, feedback)
        return view

    def _generate(
        self,
        d,
        providers: list[CoverEngine] | None = None,
        feedback: str = "",
    ):
        chain = providers or ["codex"]
        last_label = _COVER_LABELS.get(chain[-1], "AI")
        char = self._character_for_draft(d)
        char_id = char.id if char is not None else ""
        preset_dir, allow_legacy = self._resolve_preset_dir(char_id)
        if char is not None:
            pre_prompt = char.cover_pre_prompt.strip()
        else:
            pre_prompt = self.settings().cover_pre_prompt.strip()
        preset_manifest = self._load_preset_manifest(char_id)
        char_source = (
            self.character_image_path
            if (allow_legacy and not preset_manifest and self.character_image_path.is_file())
            else None
        )
        prev_cover = self._cover(d) if (feedback and d.get("_ai_cover") and self._cover(d).is_file()) else None
        clip_for_ocr = Clip.model_validate(d["_clip"])
        need_ocr = bool(
            not d.get("song")
            and not d.get("_custom_title")
            and re.fullmatch(r"演唱片段 \d+|未命名歌曲", clip_for_ocr.title)
        )
        for idx, provider in enumerate(chain):
            label = _COVER_LABELS.get(provider, "AI")
            try:
                with TemporaryDirectory() as tmp:
                    frame = Path(tmp) / "frame.jpg"
                    self._snapshot(d, frame)
                    staged_presets: list[tuple[Path, str]] = []
                    for p_idx, item in enumerate(preset_manifest, 1):
                        src_img = preset_dir / f"{item['id']}.jpg"
                        if src_img.is_file():
                            p_copy = Path(tmp) / f"preset_{p_idx}.jpg"
                            p_copy.write_bytes(src_img.read_bytes())
                            staged_presets.append((p_copy, str(item.get("label") or "")))
                    char_copy = None
                    if char_source is not None and char_source.is_file():
                        char_copy = Path(tmp) / "char.jpg"
                        char_copy.write_bytes(char_source.read_bytes())
                    prev_copy = None
                    if prev_cover is not None and prev_cover.is_file():
                        prev_copy = Path(tmp) / "prev.jpg"
                        Path(prev_copy).write_bytes(prev_cover.read_bytes())
                    extra_kw: dict[str, object] = {}
                    if pre_prompt:
                        extra_kw["pre_prompt"] = pre_prompt
                    if char is not None and char.name.strip():
                        extra_kw["character_name"] = char.name.strip()
                    if staged_presets:
                        extra_kw["preset_images"] = staged_presets
                    elif char_copy is not None:
                        extra_kw["character_image"] = char_copy
                    if feedback:
                        extra_kw["feedback"] = feedback
                    if prev_copy is not None:
                        extra_kw["previous_cover"] = prev_copy
                    if provider == "antigravity":
                        if not need_ocr and not hasattr(cover.generate, "_mock_name"):
                            extra_kw["need_song_title"] = False
                        exe = getattr(self.connections, "antigravity_exe", None) or "agy"
                        name = cover.generate(
                            exe,
                            frame,
                            self._cover(d),
                            d["cover_prompt"],
                            d["title"],
                            provider="antigravity",
                            **extra_kw,
                        )
                    else:
                        name = cover.generate(
                            self.connections.exe,
                            frame,
                            self._cover(d),
                            d["cover_prompt"],
                            d["title"],
                            **extra_kw,
                        )
                clip = Clip.model_validate(d["_clip"])
                if name and not d.get("song") and not d["_custom_title"] and re.fullmatch(r"演唱片段 \d+|未命名歌曲", clip.title):
                    proj = self.store.get(d["project_id"])
                    d["title"] = render_title(
                        d["_template"], proj, clip, name, default_performer=self._performer_for_project(proj)
                    )
                    self._named_copy(d)
                d["_ai_cover"] = True
                d.pop("_use_frame", None)
                d["cover_review_required"] = True
                d["_updated_at"] = time.time()
                self._finish(
                    d,
                    "review",
                    f"已由 {label} 生成封面，请复核封面效果（可提修改意见重生成，确认后解锁投稿）",
                )
                with suppress(KeyError, ConflictError, ValueError):
                    latest_proj = self.store.get(d["project_id"])
                    latest_clip = next((c for c in latest_proj.clips if c.id == d["clip_id"]), None)
                    if latest_clip is not None and _render_changed(Clip.model_validate(d["_clip"]), latest_clip):
                        self.prepare(latest_proj.id, latest_clip.id, Revision(revision=latest_proj.revision))
                return
            except Exception:
                log.exception("Cannot generate cover via %s for draft %s", provider, d["id"])
                if idx + 1 < len(chain):
                    next_label = _COVER_LABELS.get(chain[idx + 1], "AI")
                    self._finish(d, "covering", f"{label} 生成失败，正在切换 {next_label} 重试")
        status = "review" if self._cover(d).is_file() else "failed"
        self._finish(d, status, f"{last_label} 未生成新图，请检查连接或使用视频截图")

    def submit(self, ident: str, body: Submit):
        if not body.confirmed:
            raise ValueError("请先人工确认稿件")
        with self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            d = self._read(db, ident, body.revision)
            project = Project.model_validate_json(db.execute("SELECT data FROM projects WHERE id=?",
                                                               (d["project_id"],)).fetchone()[0])
            if d.get("review_decision") in {"skipped", "needs_trim"}:
                raise ConflictError("稿件已跳过或需要修剪，请先更新复核决定")
            if d["status"] != "review" or Clip.model_validate(d["_clip"]) not in project.clips:
                raise ConflictError("成片未准备好或原片段已修改，请重新导出并复核")
            rendered_clip = Clip.model_validate(d["_clip"])
            if (
                rendered_clip.subtitle.enabled
                and rendered_clip.lyrics
                and not rendered_clip.subtitle.customized
                and d.get("_subtitle_style")
                and d["_subtitle_style"] != self.store.subtitle_defaults().model_dump()
            ):
                raise ValueError("全局字幕样式已更新，请先重压 MP4 预览确认后再提交投稿")
            if d.get("cover_review_required"):
                raise ValueError("请先复核并确认当前生成的封面，或切换为视频截图后再提交投稿")
            self._cancel_identification(d)
            self._write(db, d, "submitting", "正在交给 biliup")
        try:
            with self.connections.lock:
                receipt = self.connections.bili.submit(Path(d["_video"]), self._cover(d),
                    **{key: d[key] for key in ("title", "description", "tags", "tid", "account", "scheduled_at",
                                                "copyright", "source")})
        except BiliupSubmissionUnknown as exc:
            return self._finish(d, "uncertain", str(exc))
        except (ValueError, RuntimeError) as exc:
            return self._finish(d, "review", str(exc))
        except Exception:
            return self._finish(d, "uncertain", "未收到完整回执，请先到 biliup 核对投稿结果")
        d["_receipt"] = receipt
        return self._finish(d, "submitted", receipt["message"] + " · " + receipt["task_id"])
