"""SQLite snapshots with optimistic concurrency; no ML objects in persistence."""
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from .domain import Project, Job, SubtitleDefaults


class ConflictError(Exception):
    pass


class Store:
    def __init__(self, path: Path):
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("CREATE TABLE IF NOT EXISTS projects (id TEXT PRIMARY KEY, revision INTEGER, data TEXT NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS jobs (id TEXT PRIMARY KEY, data TEXT NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS subtitle_defaults (id INTEGER PRIMARY KEY CHECK(id=1), data TEXT NOT NULL)")

    @contextmanager
    def connect(self):
        database = sqlite3.connect(self.path, timeout=30)
        try:
            with database:
                yield database
        finally:
            database.close()

    def create(self, project: Project):
        with self.connect() as db:
            db.execute("INSERT INTO projects VALUES (?, ?, ?)", (project.id, project.revision, project.model_dump_json()))

    def get(self, ident: str) -> Project:
        with self.connect() as db:
            row = db.execute("SELECT data FROM projects WHERE id=?", (ident,)).fetchone()
        if row is None:
            raise KeyError(ident)
        return Project.model_validate_json(row[0])

    def projects(self) -> list[Project]:
        with self.connect() as db:
            return [Project.model_validate_json(row[0]) for row in db.execute("SELECT data FROM projects ORDER BY rowid DESC")]

    def save(self, project: Project, expected_revision: int) -> Project:
        project = Project.model_validate(project.model_dump())
        project.revision = expected_revision + 1
        with self.connect() as db:
            changed = db.execute("UPDATE projects SET revision=?, data=? WHERE id=? AND revision=?",
                                 (project.revision, project.model_dump_json(), project.id, expected_revision)).rowcount
            if changed != 1:
                raise ConflictError("项目已更新，请重新载入后再保存")
        return project

    def attach_preview(self, ident: str, source: Path, target: Path):
        """Attach to the latest edit atomically, only if it still uses this source."""
        with self.connect() as db:
            changed = db.execute("""
                UPDATE projects SET revision=revision+1,
                    data=json_set(data, '$.preview_file', ?, '$.revision', revision+1)
                WHERE id=? AND json_extract(data, '$.source_file')=?
            """, (str(target), ident, str(source))).rowcount
            if changed != 1:
                raise ConflictError("原始录播已变化，请重新打开录播")

    def save_job(self, job: Job):
        with self.connect() as db:
            db.execute("INSERT INTO jobs VALUES (?, ?) ON CONFLICT(id) DO UPDATE SET data=excluded.data",
                       (job.id, job.model_dump_json()))

    def get_job(self, ident: str) -> Job:
        with self.connect() as db:
            row = db.execute("SELECT data FROM jobs WHERE id=?", (ident,)).fetchone()
        if row is None:
            raise KeyError(ident)
        return Job.model_validate_json(row[0])

    def jobs(self, limit: int | None = 100, project_id: str | None = None) -> list[Job]:
        with self.connect() as db:
            query, parameters = "SELECT data FROM jobs", []
            if project_id is not None:
                query += " WHERE json_extract(data, '$.project_id')=?"
                parameters.append(project_id)
            query += " ORDER BY rowid DESC"
            if limit is not None:
                query += " LIMIT ?"
                parameters.append(limit)
            rows = db.execute(query, parameters)
            return [Job.model_validate_json(row[0]) for row in rows]

    def recover(self):
        for job in self.jobs(limit=None):
            if job.status in ("queued", "running"):
                job.status, job.message = "interrupted", "服务已重启；请重新发起此任务"
                self.save_job(job)

    def subtitle_defaults(self) -> SubtitleDefaults:
        with self.connect() as db:
            row = db.execute("SELECT data FROM subtitle_defaults WHERE id=1").fetchone()
        return SubtitleDefaults.model_validate_json(row[0]) if row else SubtitleDefaults()

    def save_subtitle_defaults(self, value: SubtitleDefaults) -> SubtitleDefaults:
        clean = SubtitleDefaults.model_validate(value.model_dump())
        with self.connect() as db:
            db.execute(
                "INSERT INTO subtitle_defaults VALUES (1, ?) ON CONFLICT(id) DO UPDATE SET data=excluded.data",
                (clean.model_dump_json(),),
            )
        return clean
