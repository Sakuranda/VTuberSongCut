"""Preview character matches; --apply --backup NEW_FILE confirms unambiguous matches only."""
import argparse
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import sys

from audit_studio_data import database_argument, readonly

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "services/studio"))
from studio.character_backfill import apply_assignments, preview
from studio.media_ownership import is_raw_recording


def run(path, apply=False, backup=None):
    with closing(readonly(path)) as source:
        if not apply:
            source.execute("BEGIN")
            return {"dry_run": True, "items": preview(source)}
        if not backup or is_raw_recording(backup) or is_raw_recording(path):
            raise ValueError("必须指定录播目录以外的新 SQLite 备份文件和工作台数据库")
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=rw", uri=True)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            items = preview(db)
            matches = [item for item in items if item["status"] == "matched"]
            os.close(os.open(backup, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
            with closing(sqlite3.connect(backup)) as target:
                source.backup(target)
                if target.execute("PRAGMA quick_check").fetchone() != ("ok",):
                    raise ValueError("备份完整性检查失败")
            return {"dry_run": False, **apply_assignments(db, matches), "skipped": len(items) - len(matches)}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    database_argument(parser)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--backup", type=Path)
    args = parser.parse_args()
    try:
        print(json.dumps(run(args.db, args.apply, args.backup), ensure_ascii=False, indent=2))
    except (OSError, sqlite3.Error, ValueError) as exc:
        parser.error(str(exc))
