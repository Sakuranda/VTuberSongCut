"""Character-only migration shared by the HTTP and offline tools."""
import json
from collections import defaultdict
from pathlib import Path


def matches_prefix(name, prefix):
    base = Path(name).name.lower()
    rest = base[len(prefix):]
    return bool(prefix and base.startswith(prefix.lower()) and
                (not rest or rest[0].isdigit() or rest[0] in "_-. t"))


def preview(db):
    characters = {ident: json.loads(raw) for ident, raw in db.execute("SELECT id,data FROM characters")}
    drafts = defaultdict(list)
    for project_id, raw in db.execute("SELECT project_id,data FROM drafts"):
        drafts[project_id].append(json.loads(raw))
    items = []
    for ident, raw in db.execute("SELECT id,data FROM projects ORDER BY id"):
        project = json.loads(raw)
        assigned = project.get("character_id")
        missing = [draft for draft in drafts[ident] if not draft.get("character_id")]
        if assigned and not missing:
            continue
        evidence = {draft["character_id"] for draft in drafts[ident] if draft.get("character_id")}
        if assigned:
            evidence.add(assigned)
        for key, char in characters.items():
            if matches_prefix(project.get("source_name", ""), char.get("prefix", "")):
                evidence.add(key)
        matched = len(evidence) == 1 and evidence.issubset(characters)
        items.append(dict(project_id=ident, character_id=next(iter(evidence)) if matched else None,
                          status="matched" if matched else "conflict" if evidence else "unknown",
                          evidence=sorted(evidence), unassigned_drafts=len(missing),
                          draft_ids=[draft["id"] for draft in missing if draft.get("status") in {"review", "failed"}]))
    return items


def apply_assignments(db, assignments):
    projects = drafts = 0
    seen = set()
    for item in assignments:
        ident, character = item["project_id"], item["character_id"]
        if ident in seen or not db.execute("SELECT 1 FROM characters WHERE id=?", (character,)).fetchone():
            raise ValueError("重复项目或无效人物")
        seen.add(ident)
        row = db.execute("SELECT json_extract(data,'$.character_id') FROM projects WHERE id=?", (ident,)).fetchone()
        if not row or row[0] and row[0] != character:
            raise ValueError("项目不存在或已绑定其他人物")
        if not row[0]:
            projects += db.execute("UPDATE projects SET data=json_set(data,'$.character_id',?) WHERE id=?",
                                   (character, ident)).rowcount
        drafts += db.execute("""UPDATE drafts SET data=json_set(data,'$.character_id',?) WHERE project_id=?
            AND coalesce(json_extract(data,'$.character_id'),'')=''
            AND json_extract(data,'$.status') IN ('review','failed')
            AND NOT coalesce(json_extract(data,'$._identifying'),0)""", (character, ident)).rowcount
    return dict(projects=projects, drafts=drafts)
