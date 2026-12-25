"""Per-character (live room / streamer) profiles for multi-room slicing, recognition, and publishing."""
from __future__ import annotations

from contextlib import suppress
import fnmatch
import json
import os
from pathlib import Path
import re
import sqlite3
from threading import RLock
import time

from fastapi import APIRouter, HTTPException
from pydantic import Field, model_validator

from .domain import Record
from .song_titles import PLACEHOLDERS, TITLE_FORMAT


KNOWN_BILI_ROOMS: dict[str, tuple[str, str]] = {
    "3797243": ("ii7", "ii7"),
    "876328": ("玖肆仟", "玖肆仟"),
    "27798210": ("刷刷堡QwQ", "刷刷堡QwQ"),
}

_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")


def slugify_character_id(raw: str) -> str:
    cleaned = re.sub(r"[^a-z0-9_-]+", "-", raw.strip().lower()).strip("-_")
    if not cleaned:
        cleaned = "streamer"
    if not cleaned[0].isalnum():
        cleaned = "s-" + cleaned
    return cleaned[:32]


def _extract_bili_room_id(url: str) -> str:
    m = re.search(r"live\.bilibili\.com/(?:blanc/|h5/)?(\d+)", url or "")
    return m.group(1) if m else ""


class CharacterProfile(Record):
    id: str = Field(min_length=1, max_length=32)
    name: str = Field(min_length=1, max_length=60)
    performer: str = Field(default="", max_length=60)
    prefix: str = Field(min_length=1, max_length=40)
    room_url: str = Field(default="", max_length=300)
    biliup_streamer_id: int | None = None

    # Vocal detection & automatic song processing
    detector_model_id: str | None = None
    auto_detect: bool = False
    use_scene_filter: bool = False
    auto_identify: bool = True
    include_lyrics: bool = True

    # Publishing & AI cover character preset
    title_template: str = Field(default=TITLE_FORMAT, min_length=1)
    description: str = ""
    tags: list[str] = Field(default_factory=lambda: ["虚拟主播", "翻唱", "直播切片"])
    tid: int = Field(default=31, ge=1)
    account: str = ""
    copyright: int = Field(default=1, ge=1, le=2)
    source: str = ""
    cover_prompt: str = "保留主播形象，突出舞台灯光和现场演唱氛围。只在曲名明确时加上简洁清晰的中文歌名。"
    cover_pre_prompt: str = Field(default="", max_length=8000)
    auto_cover: bool = True

    @model_validator(mode="after")
    def validate_profile(self):
        self.id = self.id.strip().lower()
        if not _SLUG_RE.fullmatch(self.id):
            raise ValueError("人物标识只能包含小写字母、数字、连字符或下划线")
        self.name = self.name.strip()
        self.prefix = self.prefix.strip()
        self.performer = (self.performer.strip() or self.name)
        self.room_url = self.room_url.strip()
        self.title_template = self.title_template.strip()
        if not self.title_template or re.search(r"[{}]", PLACEHOLDERS.sub("", self.title_template)):
            raise ValueError("请使用标题模板允许的变量")
        return self


class CharacterCreate(Record):
    id: str = Field(default="", max_length=32)
    name: str = Field(min_length=1, max_length=60)
    performer: str = Field(default="", max_length=60)
    prefix: str = Field(min_length=1, max_length=40)
    room_url: str = Field(default="", max_length=300)
    detector_model_id: str | None = None
    auto_detect: bool = False
    use_scene_filter: bool = False
    auto_identify: bool = True
    include_lyrics: bool = True
    title_template: str = Field(default=TITLE_FORMAT, min_length=1)
    description: str = ""
    tags: list[str] = Field(default_factory=lambda: ["虚拟主播", "翻唱", "直播切片"])
    tid: int = Field(default=31, ge=1)
    account: str = ""
    copyright: int = Field(default=1, ge=1, le=2)
    source: str = ""
    cover_prompt: str = "保留主播形象，突出舞台灯光和现场演唱氛围。只在曲名明确时加上简洁清晰的中文歌名。"
    cover_pre_prompt: str = Field(default="", max_length=8000)
    auto_cover: bool = True


class CharacterUpdate(Record):
    name: str | None = Field(default=None, min_length=1, max_length=60)
    performer: str | None = Field(default=None, max_length=60)
    prefix: str | None = Field(default=None, min_length=1, max_length=40)
    room_url: str | None = Field(default=None, max_length=300)
    detector_model_id: str | None = None
    auto_detect: bool | None = None
    use_scene_filter: bool | None = None
    auto_identify: bool | None = None
    include_lyrics: bool | None = None
    title_template: str | None = None
    description: str | None = None
    tags: list[str] | None = None
    tid: int | None = Field(default=None, ge=1)
    account: str | None = None
    copyright: int | None = Field(default=None, ge=1, le=2)
    source: str | None = None
    cover_prompt: str | None = None
    cover_pre_prompt: str | None = Field(default=None, max_length=8000)
    auto_cover: bool | None = None


class CharacterRegistry:
    def __init__(self, store, *, recordings_root: Path | None = None):
        self.store = store
        self._lock = RLock()
        self._cache: list[CharacterProfile] | None = None
        self._last_sync_at = 0.0
        if recordings_root is not None:
            self.recordings_root = recordings_root
        elif folder := os.getenv("SONGCUT_RECORDINGS"):
            self.recordings_root = Path(folder).expanduser().resolve()
        else:
            self.recordings_root = None

        self.router = APIRouter(prefix="/api/characters")
        self.router.add_api_route("", self.list_route, methods=["GET"])
        self.router.add_api_route("", self.create_route, methods=["POST"])
        self.router.add_api_route("/{char_id}", self.update_route, methods=["PUT"])
        self.router.add_api_route("/{char_id}", self.delete_route, methods=["DELETE"])

        with self.store.connect() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS characters (
                id TEXT PRIMARY KEY,
                sort_order INTEGER NOT NULL DEFAULT 0,
                data TEXT NOT NULL
            )""")
        self.sync_from_biliup()

    def _legacy_defaults(self) -> dict:
        with self.store.connect() as db:
            tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if "publish_defaults" in tables:
                row = db.execute("SELECT data FROM publish_defaults WHERE id=1").fetchone()
                if row and row[0]:
                    with suppress(ValueError, TypeError):
                        parsed = json.loads(row[0])
                        if isinstance(parsed, dict):
                            return parsed
        return {}

    def _is_primary_legacy_room(self, prefix: str, remark: str, room_url: str) -> bool:
        pattern = os.getenv("SONGCUT_AUTO_PATTERN", "ii7*").strip() or "ii7*"
        sample = f"{prefix}2026-01-01.flv"
        if fnmatch.fnmatchcase(sample, pattern):
            return True
        if prefix.lower() == "ii7" or remark.lower() == "ii7" or _extract_bili_room_id(room_url) == "3797243":
            return True
        return False

    def _build_seeded_profile(
        self,
        *,
        char_id: str,
        remark: str,
        prefix: str,
        room_url: str,
        streamer_id: int | None,
        legacy: dict,
    ) -> CharacterProfile:
        room_id = _extract_bili_room_id(room_url)
        known_name, known_performer = KNOWN_BILI_ROOMS.get(room_id, (remark or prefix, remark or prefix))
        is_primary = self._is_primary_legacy_room(prefix, remark, room_url)

        shared_account = str(legacy.get("account") or "")
        shared_tid = int(legacy.get("tid") or 31)
        shared_copyright = int(legacy.get("copyright") or 1)
        shared_auto_identify = bool(legacy.get("auto_identify", False))
        shared_include_lyrics = bool(legacy.get("include_lyrics", True))
        shared_auto_cover = bool(legacy.get("auto_cover", True))
        shared_cover_prompt = str(
            legacy.get("cover_prompt")
            or "保留主播形象，突出舞台灯光和现场演唱氛围。只在曲名明确时加上简洁清晰的中文歌名。"
        )

        if is_primary:
            auto_model = os.getenv("SONGCUT_AUTO_MODEL_ID", "").strip() or None
            env_performer = os.getenv("SONGCUT_PERFORMER", "").strip()
            # Keep existing title style like 【ii7】 if already configured in publish_defaults
            tmpl = str(legacy.get("title_template") or TITLE_FORMAT)
            performer_name = known_performer or env_performer or remark or prefix
            tags = legacy.get("tags")
            if not isinstance(tags, list) or not tags:
                tags = ["虚拟主播", "翻唱", "直播切片", known_name]
            return CharacterProfile(
                id=char_id,
                name=known_name,
                performer=performer_name,
                prefix=prefix,
                room_url=room_url,
                biliup_streamer_id=streamer_id,
                detector_model_id=auto_model,
                auto_detect=bool(auto_model),
                use_scene_filter=True,
                auto_identify=shared_auto_identify,
                include_lyrics=shared_include_lyrics,
                title_template=tmpl,
                description=str(legacy.get("description") or ""),
                tags=[str(t) for t in tags if str(t).strip()],
                tid=shared_tid,
                account=shared_account,
                copyright=shared_copyright,
                source=str(legacy.get("source") or ""),
                cover_prompt=shared_cover_prompt,
                cover_pre_prompt=str(legacy.get("cover_pre_prompt") or ""),
                auto_cover=shared_auto_cover,
            )

        tags = ["虚拟主播", "翻唱", "直播切片"]
        if known_name not in tags:
            tags.append(known_name)
        return CharacterProfile(
            id=char_id,
            name=known_name,
            performer=known_performer,
            prefix=prefix,
            room_url=room_url,
            biliup_streamer_id=streamer_id,
            detector_model_id=None,
            auto_detect=False,
            use_scene_filter=False,
            auto_identify=shared_auto_identify,
            include_lyrics=shared_include_lyrics,
            title_template=TITLE_FORMAT,
            description="",
            tags=tags,
            tid=shared_tid,
            account=shared_account,
            copyright=shared_copyright,
            source=room_url if shared_copyright == 2 else "",
            cover_prompt=shared_cover_prompt,
            cover_pre_prompt="",
            auto_cover=shared_auto_cover,
        )

    def sync_from_biliup(self, streamers: list[dict] | None = None, *, force: bool = False) -> list[CharacterProfile]:
        now = time.monotonic()
        if streamers is None and not force and self._cache is not None and (now - self._last_sync_at) < 30.0:
            return self.all()
        self._last_sync_at = now
        rows: list[dict] = []
        if streamers is not None:
            rows = [r for r in streamers if isinstance(r, dict)]
        elif self.recordings_root and (self.recordings_root / "data" / "data.sqlite3").is_file():
            db_file = self.recordings_root / "data" / "data.sqlite3"
            with suppress(sqlite3.Error, OSError):
                con = sqlite3.connect(f"file:{db_file}?mode=ro", uri=True, timeout=5)
                con.row_factory = sqlite3.Row
                try:
                    tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                    if "livestreamers" in tables:
                        rows = [
                            dict(r)
                            for r in con.execute(
                                "SELECT id, url, remark, filename_prefix FROM livestreamers ORDER BY id"
                            )
                        ]
                finally:
                    con.close()

        if not rows:
            return self.all()

        existing = self.all()
        by_id = {c.id: c for c in existing}
        by_streamer = {c.biliup_streamer_id: c for c in existing if c.biliup_streamer_id is not None}
        by_prefix = {c.prefix.lower(): c for c in existing}
        by_url = {c.room_url: c for c in existing if c.room_url}
        legacy = self._legacy_defaults()

        next_order = len(existing)
        to_save: list[tuple[int, CharacterProfile]] = []

        for row in rows:
            sid = row.get("id") if type(row.get("id")) is int else None
            url = str(row.get("url") or "").strip()
            remark = str(row.get("remark") or "").strip()
            prefix = str(row.get("filename_prefix") or remark).strip()
            if not prefix:
                continue

            matched = (
                (by_streamer.get(sid) if sid is not None else None)
                or by_prefix.get(prefix.lower())
                or (by_url.get(url) if url else None)
            )
            if matched is not None:
                changed = False
                if sid is not None and matched.biliup_streamer_id != sid:
                    matched.biliup_streamer_id = sid
                    changed = True
                if url and not matched.room_url:
                    matched.room_url = url
                    changed = True
                if changed:
                    order = next((idx for idx, item in enumerate(existing) if item.id == matched.id), 0)
                    to_save.append((order, matched))
                continue

            base_slug = slugify_character_id(prefix or remark or f"room-{sid or next_order + 1}")
            slug = base_slug
            suffix = 2
            while slug in by_id:
                slug = f"{base_slug[:28]}-{suffix}"
                suffix += 1

            profile = self._build_seeded_profile(
                char_id=slug,
                remark=remark or prefix,
                prefix=prefix,
                room_url=url,
                streamer_id=sid,
                legacy=legacy,
            )
            by_id[profile.id] = profile
            by_prefix[profile.prefix.lower()] = profile
            if sid is not None:
                by_streamer[sid] = profile
            if url:
                by_url[url] = profile
            to_save.append((next_order, profile))
            next_order += 1

        if to_save:
            with self._lock:
                with self.store.connect() as db:
                    for order, profile in to_save:
                        db.execute(
                            "INSERT INTO characters (id, sort_order, data) VALUES (?, ?, ?) "
                            "ON CONFLICT(id) DO UPDATE SET data=excluded.data",
                            (profile.id, order, profile.model_dump_json()),
                        )
                self._cache = None
        return self.all()

    def all(self) -> list[CharacterProfile]:
        with self._lock:
            if self._cache is not None:
                return [c.model_copy(deep=True) for c in self._cache]
            with self.store.connect() as db:
                rows = db.execute("SELECT data FROM characters ORDER BY sort_order ASC, rowid ASC").fetchall()
            items: list[CharacterProfile] = []
            for (raw,) in rows:
                with suppress(ValueError, TypeError):
                    items.append(CharacterProfile.model_validate_json(raw))
            self._cache = items
            return [c.model_copy(deep=True) for c in items]

    def _sorted_by_prefix(self) -> list[CharacterProfile]:
        with self._lock:
            if self._cache is None:
                self.all()
            return sorted(self._cache or [], key=lambda c: len(c.prefix), reverse=True)

    def get(self, char_id: str) -> CharacterProfile | None:
        if not char_id:
            return None
        key = char_id.strip().lower()
        for item in self.all():
            if item.id == key:
                return item
        return None

    def match_filename(self, source_name: str) -> CharacterProfile | None:
        if not source_name:
            return None
        base = Path(source_name).name
        lower = base.lower()
        for profile in self._sorted_by_prefix():
            pref = profile.prefix.lower()
            if not pref or not lower.startswith(pref):
                continue
            rest = base[len(pref):]
            if not rest or rest[0].isdigit() or rest[0] in ("_", "-", ".", " ", "T", "t"):
                return profile.model_copy(deep=True)
        return None

    def save(self, profile: CharacterProfile) -> CharacterProfile:
        clean = CharacterProfile.model_validate(profile.model_dump())
        with self._lock:
            with self.store.connect() as db:
                existing_order = db.execute("SELECT sort_order FROM characters WHERE id=?", (clean.id,)).fetchone()
                if existing_order is not None:
                    order = int(existing_order[0])
                else:
                    max_row = db.execute("SELECT COALESCE(MAX(sort_order), -1) + 1 FROM characters").fetchone()
                    order = int(max_row[0]) if max_row else 0
                db.execute(
                    "INSERT INTO characters (id, sort_order, data) VALUES (?, ?, ?) "
                    "ON CONFLICT(id) DO UPDATE SET sort_order=excluded.sort_order, data=excluded.data",
                    (clean.id, order, clean.model_dump_json()),
                )
            self._cache = None
        return clean

    def create(self, body: CharacterCreate) -> CharacterProfile:
        char_id = slugify_character_id(body.id or body.prefix or body.name)
        if self.get(char_id) is not None:
            raise ValueError(f"人物标识「{char_id}」已存在，请直接编辑或更换标识")
        data = body.model_dump()
        data["id"] = char_id
        if not data.get("performer"):
            data["performer"] = body.name.strip()
        profile = CharacterProfile.model_validate(data)
        return self.save(profile)

    def update(self, char_id: str, body: CharacterUpdate) -> CharacterProfile:
        current = self.get(char_id)
        if current is None:
            raise KeyError(char_id)
        merged = current.model_dump()
        for field_name in body.model_fields_set:
            merged[field_name] = getattr(body, field_name)
        updated = CharacterProfile.model_validate(merged)
        return self.save(updated)

    def delete(self, char_id: str) -> None:
        key = char_id.strip().lower()
        with self._lock:
            with self.store.connect() as db:
                changed = db.execute("DELETE FROM characters WHERE id=?", (key,)).rowcount
            self._cache = None
        if not changed:
            raise KeyError(char_id)

    def list_route(self):
        self.sync_from_biliup(force=True)
        return {"items": [c.model_dump() for c in self.all()]}

    def create_route(self, body: CharacterCreate):
        try:
            created = self.create(body)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from None
        return created.model_dump()

    def update_route(self, char_id: str, body: CharacterUpdate):
        try:
            updated = self.update(char_id, body)
        except KeyError:
            raise HTTPException(404, "未找到该人物档案") from None
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from None
        return updated.model_dump()

    def delete_route(self, char_id: str):
        try:
            self.delete(char_id)
        except KeyError:
            raise HTTPException(404, "未找到该人物档案") from None
        return {"deleted": char_id.strip().lower(), "items": [c.model_dump() for c in self.all()]}
