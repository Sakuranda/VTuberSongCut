"""Song metadata, draft titles and reversible, non-destructive MP4 names."""
from __future__ import annotations

from datetime import datetime
import json
import logging
import os
from pathlib import Path
import re
from typing import Literal
import unicodedata

from pydantic import Field

from .domain import Clip, Project, Record, SongCandidate
from .media_ownership import managed, publish_source
from .store import ConflictError

TITLE_FORMAT = "【{performer}】{title}{lyric}（{short_date}）"
PLACEHOLDERS = re.compile(r"\{(performer|title|date|short_date|lyric|source|start)\}")
DEFAULT_TITLE = re.compile(r"(?:演唱片段|补检演唱|人工标注补剪|待识别|未识别)\s*\d*|未命名歌曲")
log = logging.getLogger(__name__)


class Song(Record):
    error_code: str | None = None
    status: Literal["pending", "recognizing", "matched", "uncertain", "unknown", "error", "manual"] = "pending"
    title: str = ""
    artist: str = ""
    lyric: str = ""
    lyric_source: str = ""
    message: str = ""
    candidates: list[SongCandidate] = Field(default_factory=list)


class SongEdit(Record):
    revision: int
    title: str = Field(min_length=1, max_length=120)
    artist: str = Field(default="", max_length=120)
    lyric: str = Field(default="", max_length=60)


def recording_date(project: Project) -> str:
    # A leading digit can be part of the performer name (ii72026-11-25).
    for match in re.finditer(r"(20\d\d)[-._]?(\d\d)[-._]?(\d\d)", project.source_name):
        try:
            return datetime(*map(int, match.groups())).strftime("%Y-%m-%d")
        except ValueError:
            continue
    try:
        return datetime.fromtimestamp(Path(project.source_file).stat().st_mtime).strftime("%Y-%m-%d")
    except OSError:
        return datetime.now().strftime("%Y-%m-%d")


def render_title(template: str, project: Project, clip: Clip, song="", lyric="", *, default_performer="") -> str:
    # Upgrade saved templates before interpolation, leaving literal song names intact.
    template = re.sub(r"\((\{(?:short_date|date)\})\)", r"（\1）", template)
    stamp = recording_date(project)
    seconds = clip.start_ms // 1000
    performer = clip.performer.strip() or default_performer.strip() or os.getenv("SONGCUT_PERFORMER", "主播")
    values = {"performer": performer,
              "title": song or clip.title, "date": stamp, "short_date": stamp[2:].replace("-", "."),
              "lyric": f" | {lyric.strip()}" if lyric.strip() else "",
              "source": Path(project.source_name).stem,
              "start": f"{seconds//3600:02d}:{seconds//60%60:02d}:{seconds%60:02d}"}
    def format_once():
        return PLACEHOLDERS.sub(lambda m: values[m[1]], template).strip()
    title = format_once()
    if len(title) > 80 and values["lyric"]:
        values["lyric"] = ""
        title = format_once()
    return title


def filename(title: str, *, portable=False) -> str:
    # U+FF0F displays as a slash but is a single filename character on all three OSes.
    name = unicodedata.normalize("NFC", title).replace("/", "／")
    name = re.sub(r'[<>:"\\?*\x00-\x1f\x7f]', "_", name).strip(" .")
    if portable or os.name == "nt":
        name = name.replace("|", "｜")
    if re.fullmatch(r"(?:con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\..*)?", name, re.I):
        name = "_" + name
    if len(name.encode()) > 230:
        # Retain the recording date even on long names.
        suffix = re.search(r"[（(]\d\d\.\d\d\.\d\d[）)]$", name)
        end = suffix[0] if suffix else ""
        name = name.encode()[:230-len(end.encode())].decode("utf-8", "ignore").rstrip(" .") + end
    return (name or "未命名歌曲") + ".mp4"


def link_video(data: Path, draft: dict) -> Path | None:
    """Publish a separate named hard link without replacing any existing directory entry."""
    video = Path(draft["_video"])
    if not video.is_file() or not video.resolve().is_relative_to(data.resolve()):
        return None
    video = publish_source(data, video, draft_id=draft.get("id", ""))
    folder = managed(data, "named", data / "named")
    folder.mkdir(mode=0o700, exist_ok=True)
    if folder.is_symlink():
        raise ValueError("命名目录不能是符号链接")
    name = filename(draft["title"])
    for i in range(1, 10000):
        target = folder / (name if i == 1 else f"{name[:-4]} ({i}).mp4")
        try:
            os.link(video, target)
        except FileExistsError:
            if not target.is_symlink() and target.is_file() and target.samefile(video):
                return target
        else:
            return target
    raise ValueError("同名文件过多")


def apply_song(db, draft: dict, result: Song, *, manual=False, template=None, fallback="", default_performer=""):
    """Apply automatic results only to a still-current render.

    A manual annotation may follow a trim. Preserve the MP4's original render
    settings so changing metadata never makes that obsolete video submittable.
    """
    row = db.execute("SELECT data FROM projects WHERE id=?", (draft["project_id"],)).fetchone()
    if not row:
        raise ConflictError("找不到原录播项目")
    project = Project.model_validate_json(row[0])
    rendered = Clip.model_validate(draft["_clip"])
    clip = next((c for c in project.clips if c.id == rendered.id), None)
    if clip is None or (clip != rendered and not manual):
        raise ConflictError("片段有新的修改，请先重新准备成片")
    if (clip.title, clip.original_artist) != (rendered.title, rendered.original_artist):
        raise ConflictError("片段歌名有新的修改，请先刷新复核队列")
    previous = Song.model_validate(draft.get("song") or {})
    known = result.status in ("matched", "manual") and bool(result.title.strip())
    if not manual and (previous.status == "manual" or
                       (not known and previous.title and previous.status == "matched")):
        previous.candidates = result.candidates or previous.candidates
        previous.message = "已保留原有歌名，新结果仅作候选。" + result.message
        result = previous
        known = False
        fallback = ""
    draft["song"] = result.model_dump()
    if not known and not fallback:
        return
    old = clip.model_copy()
    if default_performer.strip() and not clip.performer.strip():
        clip.performer = default_performer.strip()
    if known:
        clip.title = result.title.strip()
        clip.original_artist = result.artist.strip()
        clip.candidates = result.candidates
    elif DEFAULT_TITLE.fullmatch(clip.title):
        clip.title = fallback
    if clip != old:
        project.revision += 1
        db.execute("UPDATE projects SET revision=?,data=? WHERE id=?",
                   (project.revision, project.model_dump_json(), project.id))
        rendered.title, rendered.original_artist = clip.title, clip.original_artist
        rendered.performer, rendered.candidates = clip.performer, clip.candidates
        draft.update(project_revision=project.revision, _clip=rendered.model_dump())
    if manual or not draft.get("_custom_title"):
        draft["_template"] = template or draft["_template"]
        draft["title"] = render_title(
            draft["_template"],
            project,
            clip,
            lyric=result.lyric if known else "",
            default_performer=default_performer,
        )
        draft["_custom_title"] = manual
