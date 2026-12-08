"""Tiny in-process rate limiter.

Enough to stop casual abuse of the public endpoints (message send, image
upload, login, lead submit) without pulling in Redis. It is intentionally
process-local: if you run several workers, each gets its own budget, which is
acceptable for a self-hosted help desk.
"""

from __future__ import annotations

import threading
import time
from collections import defaultdict, deque

_lock = threading.Lock()
_hits: dict[str, deque[float]] = defaultdict(deque)
_calls = 0


def allow(bucket: str, identity: str, limit: int, window: int) -> bool:
    """Return True when ``identity`` is still inside its budget."""
    global _calls
    key = f"{bucket}:{identity}"
    now = time.time()
    with _lock:
        dq = _hits[key]
        while dq and now - dq[0] > window:
            dq.popleft()
        if len(dq) >= limit:
            return False
        dq.append(now)

        _calls += 1
        if _calls % 500 == 0:  # opportunistic cleanup of stale buckets
            for k in [k for k, v in _hits.items() if not v]:
                del _hits[k]
    return True


def reset() -> None:
    with _lock:
        _hits.clear()
