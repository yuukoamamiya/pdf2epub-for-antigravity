"""Cross-platform advisory file lock shared by small state registries."""
from __future__ import annotations

import errno
import os
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Callable, Iterator


_THREAD_LOCKS: dict[str, threading.Lock] = {}
_THREAD_LOCKS_GUARD = threading.Lock()
_DEFAULT_LOCK_TIMEOUT_SECONDS = 60.0
_LOCK_RETRY_INITIAL_SECONDS = 0.02
_LOCK_RETRY_MAX_SECONDS = 0.25


def _thread_lock_for(path: Path) -> threading.Lock:
    key = os.path.normcase(str(path.resolve()))
    with _THREAD_LOCKS_GUARD:
        return _THREAD_LOCKS.setdefault(key, threading.Lock())


def _is_retryable_lock_error(exc: OSError) -> bool:
    """Return True for contention errors that may clear on a later attempt."""
    return exc.errno in (errno.EACCES, errno.EDEADLK, errno.EAGAIN) or isinstance(
        exc, PermissionError
    )


def _retry_until_deadline(timeout: float, attempt: Callable[[], None]) -> None:
    """Run ``attempt`` with bounded backoff until ``timeout`` expires."""
    deadline = time.monotonic() + max(0.0, float(timeout))
    delay = _LOCK_RETRY_INITIAL_SECONDS
    while True:
        try:
            attempt()
            return
        except OSError as exc:
            if not _is_retryable_lock_error(exc):
                raise
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(
                    f"Timed out after {timeout:.1f}s waiting for state lock"
                ) from exc
            time.sleep(min(delay, remaining))
            delay = min(delay * 1.5, _LOCK_RETRY_MAX_SECONDS)


def _acquire_windows_lock(handle, timeout: float) -> None:
    """Acquire a Windows byte-range lock with bounded backoff instead of LK_LOCK's 10s EDEADLK."""
    import msvcrt

    def attempt() -> None:
        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)

    _retry_until_deadline(timeout, attempt)


def _acquire_posix_lock(handle, timeout: float) -> None:
    """Acquire a POSIX advisory lock with the same bounded backoff as Windows."""
    import fcntl

    def attempt() -> None:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)

    _retry_until_deadline(timeout, attempt)


@contextmanager
def state_lock(
    state_path: Path,
    *,
    timeout: float = _DEFAULT_LOCK_TIMEOUT_SECONDS,
) -> Iterator[None]:
    """Serialize JSON state mutations on Windows and POSIX hosts."""
    lock_path = Path(f"{state_path}.lock")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    # Windows byte-range locks do not serialize threads in the same process
    # consistently, so pair them with a per-path in-process mutex. The file
    # lock still coordinates independent processes. The timeout bounds the
    # whole wait, including contention on this in-process mutex.
    budget = max(0.0, float(timeout))
    deadline = time.monotonic() + budget
    thread_lock = _thread_lock_for(lock_path)
    if not thread_lock.acquire(timeout=budget):
        raise TimeoutError(f"Timed out after {timeout:.1f}s waiting for state lock")
    try:
        try:
            # Exclusive creation ensures only one contender initializes the
            # lock byte; existing lock files are never written without a lock.
            handle = lock_path.open("x+b")
        except FileExistsError:
            handle = lock_path.open("r+b")
        with handle:
            remaining = max(0.0, deadline - time.monotonic())
            if os.name == "nt":
                _acquire_windows_lock(handle, remaining)
            else:
                _acquire_posix_lock(handle, remaining)
            try:
                if os.fstat(handle.fileno()).st_size == 0:
                    handle.seek(0)
                    handle.write(b"0")
                    handle.flush()
                yield
            finally:
                if os.name == "nt":
                    import msvcrt
                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
    finally:
        thread_lock.release()


@contextmanager
def locked_json_update(path: Path) -> Iterator[dict]:
    """Read, mutate and atomically publish one JSON object under the same lock."""
    import json
    from .workflow_contracts import atomic_write_json

    with state_lock(path):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            data = {}
        if not isinstance(data, dict):
            raise ValueError(f"Expected a JSON object: {path}")
        yield data
        atomic_write_json(path, data)
