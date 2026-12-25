"""Wall-clock guard for read-only calls whose socket timeout applies per operation."""
from concurrent.futures import Future
from threading import BoundedSemaphore, Thread
from time import monotonic

_slots = BoundedSemaphore(8)


def read_with_timeout(seconds, fn, /, *args, **kwargs):
    """Discard a late lookup. Never run playback, tool dispatch or other writes here."""
    until = monotonic() + seconds
    if seconds <= 0 or not _slots.acquire(blocking=False):
        raise TimeoutError("lookup budget exhausted")
    result = Future()

    def worker():
        try:
            result.set_result(fn(*args, **kwargs))
        except Exception as exc:
            result.set_exception(exc)
        finally:
            _slots.release()

    try:
        Thread(target=worker, daemon=True, name="jarvis-lookup").start()
    except RuntimeError:
        _slots.release()
        raise
    return result.result(timeout=max(0, until - monotonic()))
