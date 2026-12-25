"""One active music selection for the station. A newer command supersedes pending work."""
import threading
import time
import uuid
from dataclasses import dataclass, field

import jarvis_journal as journal


@dataclass
class Job:
    started: float
    request: str
    scenario: str | None
    new_only: bool
    tool_name: str = "spotify_play_mix"
    freshness: str | None = None
    id: str = field(default_factory=lambda: uuid.uuid4().hex)
    cancelled: threading.Event = field(default_factory=threading.Event)
    done: threading.Event = field(default_factory=threading.Event)


class StationJobs:
    def __init__(self):
        self.lock = threading.Lock()
        self.latest = -1
        self.current = None

    def cancel(self, started):
        with self.lock:
            if started < self.latest:
                return False
            self.latest = started
            if self.current:
                self.current.cancelled.set()
                self.current = None
            return True

    def recent(self):
        with self.lock:
            if self.current and time.monotonic() - self.current.started <= 120:
                return self.current
            return None

    def submit(self, job, work):
        with self.lock:
            if job.started < self.latest:
                return "superseded"
            if self.current and not self.current.done.is_set():
                if (self.current.tool_name, self.current.request, self.current.new_only) == (job.tool_name, job.request, job.new_only):
                    return "pending"
                self.current.cancelled.set()
            self.latest = job.started
            self.current = job
        threading.Thread(target=self._run, args=(job, work), daemon=True, name="station-music").start()
        return "started"

    @staticmethod
    def _run(job, work):
        start = time.monotonic()
        step = {"name": job.tool_name, "job_id": job.id}
        upstream = []
        try:
            if not job.cancelled.is_set():
                work(step, upstream, job.cancelled.is_set)
        except Exception as exc:
            step.update(outcome="error", error=type(exc).__name__)
        finally:
            if job.cancelled.is_set() and step.get("outcome") != "confirmed":
                step["outcome"] = "superseded"
            step.setdefault("outcome", "unfinished")
            step["ms"] = journal.ms(start)
            journal.record("station", "music_result", step=step, upstream=upstream)
            job.done.set()


station = StationJobs()
