"""Read-only Studio metadata audit. Never open media or initialize the service."""
import argparse
from collections import Counter, defaultdict
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import time


def database_argument(parser):
    parser.add_argument("--db", type=Path, default=Path(os.getenv("SONGCUT_DATA", "var")) / "studio.sqlite3")


def readonly(path):
    return sqlite3.connect(path.resolve(strict=True).as_uri() + "?mode=ro", uri=True)


def audit(db):
    tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    characters = []
    if "characters" in tables:
        characters = [dict(id=ident, name=json.loads(raw).get("name"))
                      for ident, raw in db.execute("SELECT id,data FROM characters")]
    projects = {ident: {clip["id"] for clip in json.loads(raw).get("clips", [])}
                for ident, raw in db.execute("SELECT id,data FROM projects")}
    unassigned, statuses, orphaned = defaultdict(list), Counter(), []
    if "drafts" in tables:
        for ident, project, clip, raw in db.execute("SELECT id,project_id,clip_id,data FROM drafts ORDER BY project_id,id"):
            draft = json.loads(raw)
            statuses[draft.get("status", "unknown")] += 1
            if not draft.get("character_id"):
                unassigned[project].append(ident)
            if clip not in projects.get(project, set()) or draft.get("clip_id") != clip or draft.get("project_id") != project:
                orphaned.append(dict(draft_id=ident, project_id=project, clip_id=clip))
    recording = []
    if "recordings" in tables:
        now = time.time()
        stable = int(os.getenv("SONGCUT_STABLE_SECONDS", "90"))
        query = db.execute("SELECT * FROM recordings WHERE status='recording'")
        for values in query:
            row = dict(zip([col[0] for col in query.description], values))
            age = now - row["mtime_ns"] / 1e9
            reason = ("zero_byte" if not row["size_bytes"] else "future_mtime" if age < 0 else
                      "settled_stuck" if min(age, now - row["changed"]) >= stable else "writing")
            recording.append(dict(id=row["id"], auto=bool(row["auto"]), age_s=int(age), reason_code=reason))
    return dict(characters=characters, unassigned_count=sum(map(len, unassigned.values())),
                unassigned_by_project=unassigned, recording=recording, orphan_drafts=orphaned,
                submission_status=statuses)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    database_argument(parser)
    with closing(readonly(parser.parse_args().db)) as database:
        database.execute("BEGIN")
        print(json.dumps(audit(database), ensure_ascii=False, indent=2))
