"""One turn (or reset) at a time per thread (DEC-08, placeholder).

A turn is a read-modify-write of `messages` / slots, and the pooled saver does not serialise two of them. Taking the
lock never waits: a busy thread is answered with 409 THREAD_BUSY.

LIMITATION: this works inside ONE process only. Several workers / machines would need a Postgres advisory lock.
"""
from __future__ import annotations

# A set is enough for a non-blocking lock on a single event loop, and it never grows with idle threads.
_busy: set[str] = set()


def try_acquire(thread_id: str) -> bool:
    if thread_id in _busy:
        return False
    _busy.add(thread_id)
    return True


def release(thread_id: str) -> None:
    _busy.discard(thread_id)


def is_busy(thread_id: str) -> bool:
    return thread_id in _busy
