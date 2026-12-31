"""Apply a reviewed set of offline matches without exporting or uploading videos.

Run on the studio host with its configured SONGCUT_DATA and PYTHONPATH.
The JSON manifest pins the draft, revision, clip and source name for each row.
The dry run is the default. Every row is checked before committing any change.
"""
import argparse
import json
from pathlib import Path
import sqlite3
import re

from studio.config import Settings
from studio.publishing import Publishing
from studio.song_titles import PLACEHOLDERS, Song, apply_song, link_video
from studio.store import ConflictError


def apply_catalog(db, rows, template, *, commit=False):
    if not rows or len({row["id"] for row in rows}) != len(rows):
        raise ValueError("清单为空或有重复的稿件 ID")
    if "{title}" not in template or re.search(r"[{}]", PLACEHOLDERS.sub("", template)):
        raise ValueError("标题模板应包含歌名并使用已知变量")
    changed = []
    with db:
        db.execute("BEGIN IMMEDIATE" if commit else "BEGIN")
        for row in rows:
            draft = Publishing._read(db, row["id"], row["revision"])
            if (draft["status"] != "review" or draft.get("_custom_title") or draft.get("_identifying")
                    or not Path(draft["_video"]).is_file()
                    or draft["clip_id"] != row["clip_id"] or draft["project_id"] != row["project_id"]
                    or draft["title"] != row["old_title"]):
                raise ConflictError(f"请重新核对稿件 {row['id']}")
            current = json.loads(db.execute("SELECT data FROM projects WHERE id=?",
                                            (draft["project_id"],)).fetchone()[0])
            if current["source_name"] != row["source_name"]:
                raise ConflictError("原录播不匹配")
            song = Song.model_validate(row["song"])
            if song.status not in {"matched", "uncertain", "unknown", "manual"}:
                raise ValueError("请先完成歌曲识别")
            if song.status in {"matched", "manual"} and not song.title.strip():
                raise ValueError("匹配结果缺少歌名")
            apply_song(db, draft, song, template=template, fallback=row["fallback"])
            if not draft["title"].strip() or len(draft["title"]) > 80:
                raise ValueError(f"请调整标题长度 {row['id']}")
            Publishing._write(db, draft, "review", "请复核曲名、切点和封面")
            changed.append(draft)
        if not commit:
            db.rollback()
    return changed


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--backup", type=Path)
    args = parser.parse_args()
    data = Settings.load().data
    batch = json.loads(args.manifest.read_text(encoding="utf-8"))
    db = sqlite3.connect((data/"studio.sqlite3").as_uri() + "?mode=rw", uri=True, timeout=15)
    try:
        if args.apply:
            if not args.backup:
                parser.error("--apply requires a fresh --backup path")
            args.backup.touch(mode=0o600, exist_ok=False)
            backup = sqlite3.connect(args.backup)
            try:
                db.backup(backup)
                if backup.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                    raise ValueError("备份校验失败")
            finally:
                backup.close()
        drafts = apply_catalog(db, batch["rows"], batch["template"], commit=args.apply)
    finally:
        db.close()
    if args.apply:
        for d in drafts:
            dest = link_video(data, d)
            if not dest:
                raise ValueError(f"请检查成片路径 {d['id']}")
            print(json.dumps(dict(id=d["id"], filename=dest.name), ensure_ascii=False), flush=True)
    else:
        print("待更新稿件", len(drafts))


if __name__ == "__main__":
    main()
