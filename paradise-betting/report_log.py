"""Structured-event emitter consumed by the nightly bet report (Cloud Run job).

Emits a single JSON-line per bet lifecycle event to stdout. GCP Cloud Logging
captures stdout from container VMs and auto-parses well-formed JSON into
`jsonPayload`, which means the reporter can filter with
`jsonPayload.event=~"^bet_"` instead of regexing pretty-printed log lines.

Keep this module dependency-free (pure stdlib) so it can be dropped into any
betting bot. The only per-bot change is `BOT_NAME` at the top.
"""

import json
import sys
import time
import uuid

BOT_NAME = "Paradise"

# Marker every emitted record carries so the reporter can locate them in a
# single filter regardless of which JSON keys callers add over time.
_MARKER_KEY = "report_log"
_MARKER_VAL = "v1"


def emit(event, **fields):
    """Print one JSON line per bet lifecycle event.

    `event` is one of: bet_requested | bet_placed | bet_missed | slow_step.
    `fields` are merged into the JSON record. Values that aren't JSON-serializable
    are stringified via `default=str` so the call site never has to think about it.

    Never raises — logging is best-effort. A broken emit must not break a bet.
    """
    try:
        record = {
            _MARKER_KEY: _MARKER_VAL,
            "event": event,
            "bot": BOT_NAME,
            "ts": time.time(),
            **fields,
        }
        print(json.dumps(record, default=str), flush=True)
    except Exception as exc:
        try:
            print(f"report_log.emit failed: {exc}", file=sys.stderr, flush=True)
        except Exception:
            pass


def new_request_id():
    """Stable id used to correlate the four events of a single bet flow."""
    return uuid.uuid4().hex
