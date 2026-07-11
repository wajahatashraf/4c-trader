# timings.py
# ─────────────────────────────────────────────────────────────
# Per-bet step timing instrumentation (Phase 0 of the bet
# placement speedup). Collection is armed at the start of each
# /api/place-bet-payload request and disarmed at the end, so
# background threads (health check) don't pollute the data.
# Only one bet runs at a time (session.bet_in_progress), so a
# module-level dict is safe enough for diagnostics.
# ─────────────────────────────────────────────────────────────

import time
from collections import OrderedDict

_steps = OrderedDict()
_active = False


def start():
    """Arm collection at the start of a bet request."""
    global _active
    _steps.clear()
    _active = True


def stop():
    """Disarm collection at the end of a bet request."""
    global _active
    _active = False


def record(step, duration):
    """Add duration (seconds) to a step. Accumulates across retries."""
    if not _active:
        return
    _steps[step] = _steps.get(step, 0.0) + duration


class timed:
    """Context manager: with timed('p3_betslip_get'): ..."""

    def __init__(self, step):
        self.step = step

    def __enter__(self):
        self._start = time.time()
        return self

    def __exit__(self, *exc):
        record(self.step, time.time() - self._start)
        return False


def summary():
    """Compact one-line breakdown, e.g. 'm_sports_get=2.10s | ...'."""
    if not _steps:
        return ""
    return " | ".join(f"{k}={v:.2f}s" for k, v in _steps.items())
