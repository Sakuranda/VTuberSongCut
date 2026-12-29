from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
import math
from contextlib import contextmanager
from threading import RLock
from .domain import Job
from .store import Store, ConflictError


@dataclass
class JobResult:
    artifacts: list[str]
    message: str


class JobRunner:
    """One heavy operation per project, one GPU worker per local service."""
    def __init__(self, store: Store):
        self.store = store
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="songcut")
        self.active: set[str] = set()
        self._jobs: dict[str, Job] = {}
        self.lock = RLock()
        store.recover()

    @contextmanager
    def reserve(self, project_id: str):
        """Keep project availability stable through draft creation and enqueue."""
        with self.lock:
            if project_id in self.active:
                raise ConflictError("这个项目已有任务在处理，请稍后再试")
            yield

    def submit(self, project_id: str, kind: str, operation, input_revision: int | None = None, model_info: dict | None = None, *, wait=False) -> Job:
        with self.reserve(project_id):
            job = Job(project_id=project_id, kind=kind, input_revision=input_revision, **(model_info or {}))
            self.store.save_job(job)
            self.active.add(project_id)
            self._jobs[job.id] = job

        def run():
            try:
                with self.lock:
                    job.status, job.message = "running", "正在处理"
                    self.store.save_job(job)
                result = operation(job.id)
                if not isinstance(result, JobResult):
                    result = JobResult(result or [], "处理完成")
                job.artifacts, job.message = result.artifacts, result.message
                job.status, job.progress = "succeeded", 1
            except Exception as exc:
                job.status, job.message = "failed", str(exc)[-2000:]
            finally:
                with self.lock:
                    try:
                        self.store.save_job(job)
                    finally:
                        self._jobs.pop(job.id, None)
                        self.active.discard(project_id)
        try:
            future = self.pool.submit(run)
        except Exception:
            with self.lock:
                self._jobs.pop(job.id, None)
                self.active.discard(project_id)
                job.status, job.message = "failed", "无法启动任务"
                self.store.save_job(job)
            raise
        if wait:
            future.result()
        return job

    def update_progress(self, job_id: str, progress: float, message: str | None = None):
        """Persist real worker progress; only successful completion may reach 100%."""
        if not math.isfinite(progress):
            raise ValueError("任务进度必须为有限数值")
        with self.lock:
            job = self._jobs.get(job_id)
            if job is None or job.status != "running":
                return
            job.progress = max(job.progress, min(.99, max(0, progress)))
            if message:
                job.message = message
            self.store.save_job(job)

    def reset_progress(self, job_id: str, message: str):
        """Start a real fallback encoding attempt instead of retaining copy progress."""
        with self.lock:
            job = self._jobs.get(job_id)
            if job is None or job.status != "running":
                return
            job.progress, job.message = 0, message
            self.store.save_job(job)

    def close(self):
        self.pool.shutdown(wait=True)
