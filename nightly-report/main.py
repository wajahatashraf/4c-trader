"""Nightly bet report — pulls structured bet events from Cloud Logging and posts
a per-bot Telegram summary listing missed bets and slow bets (>5s).

Designed to run as a Cloud Run job triggered by Cloud Scheduler at ~23:05 CT.
Currently scoped to bone + paradise + amapola; add a row to ``SERVERS`` to
onboard additional betting bots.

The structured events come from ``report_log.py`` inside each betting bot
(`bet_requested`, `bet_placed`, `bet_missed`, `slow_step`). The marker key
``report_log=v1`` lets the query find them without depending on log strings.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable

import requests
from google.cloud import logging as gcp_logging

# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------

PROJECT_ID = os.environ.get("REPORT_PROJECT", "fourcaster-bet-montreal")
SLOW_THRESHOLD_S = float(os.environ.get("SLOW_THRESHOLD_S", "5.0"))
DEFAULT_TZ = timezone(timedelta(hours=-5))  # Central; DST adjustments left for v2

# Same hard-coded default the betting bots use in their config.py. Env var wins
# if set, so we can still override per environment without redeploying.
TELEGRAM_BOT_TOKEN = os.environ.get(
    "TELEGRAM_BOT_TOKEN",
    "8558614844:AAE40HrWbswm3FzxBoQ6kQPaFrv9HmGq07M",
)

# Each bot is one row. instance_id maps to the GCE VM the betting bot runs on
# (we filter logs by instance_id rather than container_name because the
# Konlet-managed container name changes across deploys).
SERVERS: list[dict[str, str]] = [
    {
        "name": "Bone",
        "instance_id": "739000008786230859",
        "chat_id": os.environ.get("BONE_CHAT_ID", "-4987353242"),
    },
    {
        "name": "Paradise",
        "instance_id": "3673994416244675026",
        "chat_id": os.environ.get("PARADISE_CHAT_ID", "-4945911662"),
    },
    {
        "name": "Amapola",
        "instance_id": "1977002994504248598",
        # Defaults to the main Amapola Telegram chat (also used for live bet
        # alerts) per user choice on initial onboarding. Override via
        # AMAPOLA_CHAT_ID once a dedicated daily-report chat exists, to keep
        # the report from interleaving with realtime bet pings.
        "chat_id": os.environ.get("AMAPOLA_CHAT_ID", "-4821594350"),
    },
    {
        "name": "Love23",
        "instance_id": "257037784102301133",
        # Defaults to the main Love23 Telegram chat (also used for live bet
        # alerts), mirroring the Amapola onboarding. Override via LOVE23_CHAT_ID
        # once a dedicated daily-report chat exists.
        "chat_id": os.environ.get("LOVE23_CHAT_ID", "-4648079496"),
    },
]


# ---------------------------------------------------------------------------
# Per-request state assembled from event stream
# ---------------------------------------------------------------------------


@dataclass
class BetRequest:
    req_id: str
    bot: str
    started_at: datetime
    ended_at: datetime | None = None
    placed: bool = False
    miss_reason: str | None = None
    requested: dict[str, Any] = field(default_factory=dict)
    placed_event: dict[str, Any] | None = None
    missed_event: dict[str, Any] | None = None
    slow_steps: list[dict[str, Any]] = field(default_factory=list)

    @property
    def elapsed_s(self) -> float:
        end_ts = (self.placed_event or self.missed_event or {}).get("elapsed_s")
        if isinstance(end_ts, (int, float)):
            return float(end_ts)
        if self.ended_at is not None:
            return (self.ended_at - self.started_at).total_seconds()
        return 0.0

    @property
    def matchup(self) -> str:
        for src in (self.placed_event, self.missed_event, self.requested):
            if src and src.get("matchup"):
                return src["matchup"]
        return "—"

    @property
    def bet_summary(self) -> str:
        """e.g. 'ML visitor -118 $273' or 'spread visitor -1.5 +144 $5'."""
        src = self.placed_event or self.missed_event or self.requested
        if not src:
            return ""
        bet_type = (src.get("bet_type") or "").lower()
        side = src.get("team", "") or src.get("side", "")
        amount = src.get("amount")
        odds = src.get("expected_odds") or src.get("odds")
        hcap = src.get("handicap")
        type_short = {"moneyline": "ML", "spread": "spread", "total": "total"}.get(bet_type, bet_type)
        parts = [type_short, str(side or "")]
        if hcap not in (None, "", 0, "0"):
            parts.append(str(hcap))
        if odds not in (None, ""):
            parts.append(_format_odds(odds))
        if amount is not None:
            parts.append(f"${_format_amount(amount)}")
        return " ".join(p for p in parts if p)


def _format_odds(v: Any) -> str:
    try:
        n = int(float(v))
    except (TypeError, ValueError):
        return str(v)
    return f"+{n}" if n > 0 else str(n)


def _format_amount(v: Any) -> str:
    try:
        n = float(v)
    except (TypeError, ValueError):
        return str(v)
    if n.is_integer():
        return f"{int(n):,}"
    return f"{n:,.2f}"


# ---------------------------------------------------------------------------
# Cloud Logging query
# ---------------------------------------------------------------------------


def fetch_events(client: gcp_logging.Client, instance_id: str, bot_name: str,
                 start: datetime, end: datetime) -> list[dict[str, Any]]:
    filter_str = (
        f'resource.type="gce_instance" '
        f'resource.labels.instance_id="{instance_id}" '
        f'logName="projects/{PROJECT_ID}/logs/cos_containers" '
        f'jsonPayload.report_log="v1" '
        f'jsonPayload.bot="{bot_name}" '
        f'timestamp>="{start.isoformat()}" '
        f'timestamp<"{end.isoformat()}"'
    )
    events: list[dict[str, Any]] = []
    for entry in client.list_entries(filter_=filter_str, order_by=gcp_logging.ASCENDING):
        payload = entry.payload
        if not isinstance(payload, dict):
            continue
        # Attach the entry timestamp so we have a real datetime even if the
        # in-payload `ts` is missing or skewed.
        payload = dict(payload)
        payload["_log_timestamp"] = entry.timestamp
        events.append(payload)
    return events


# ---------------------------------------------------------------------------
# Event-stream → per-request reduction
# ---------------------------------------------------------------------------


def reduce_to_requests(events: Iterable[dict[str, Any]], bot_name: str) -> list[BetRequest]:
    """Group events by req_id. slow_step events fall back to nearest-in-time
    request when they don't carry a req_id (the helpers don't emit one)."""
    by_id: dict[str, BetRequest] = {}
    slow_unassigned: list[dict[str, Any]] = []

    for ev in events:
        event = ev.get("event")
        req_id = ev.get("req_id")
        ts = ev.get("_log_timestamp")
        if event == "bet_requested" and req_id:
            by_id[req_id] = BetRequest(req_id=req_id, bot=bot_name, started_at=ts, requested=ev)
        elif event == "bet_placed" and req_id:
            req = by_id.get(req_id)
            if req is None:
                req = BetRequest(req_id=req_id, bot=bot_name, started_at=ts)
                by_id[req_id] = req
            req.placed = True
            req.placed_event = ev
            req.ended_at = ts
        elif event == "bet_missed" and req_id:
            req = by_id.get(req_id)
            if req is None:
                req = BetRequest(req_id=req_id, bot=bot_name, started_at=ts)
                by_id[req_id] = req
            req.miss_reason = ev.get("reason") or "unknown"
            req.missed_event = ev
            req.ended_at = ts
        elif event == "slow_step":
            slow_unassigned.append(ev)
        # silently drop unknown events

    # Assign each slow_step to the request whose [started_at, ended_at] window
    # contains the slow_step's log timestamp. Bets are serialized by session.lock
    # so unambiguous overlap is the norm.
    sorted_reqs = sorted(by_id.values(), key=lambda r: r.started_at)
    for step in slow_unassigned:
        ts = step.get("_log_timestamp")
        for req in sorted_reqs:
            if req.started_at <= ts and (req.ended_at is None or ts <= req.ended_at):
                req.slow_steps.append(step)
                break

    return sorted_reqs


# ---------------------------------------------------------------------------
# Report rendering
# ---------------------------------------------------------------------------


def build_telegram_report(bot_name: str, requests_list: list[BetRequest],
                          date_label: str) -> str:
    placed = [r for r in requests_list if r.placed]
    missed = [r for r in requests_list if not r.placed]
    slow_placed = [r for r in placed if r.elapsed_s > SLOW_THRESHOLD_S]

    header = (
        f"<b>📊 {bot_name} Daily Report — {date_label}</b>\n"
        f"Requested: {len(requests_list)} · "
        f"Placed: {len(placed)} · "
        f"Missed: {len(missed)}\n"
    )

    if not requests_list:
        return (
            f"<b>📊 {bot_name} Daily Report — {date_label}</b>\n"
            f"Requested: 0 — no activity."
        )

    missed_block = "\n<b>Missed:</b> none"
    if missed:
        lines = ["\n<b>Missed:</b> " + str(len(missed))]
        for i, r in enumerate(missed, 1):
            time_label = r.started_at.astimezone(DEFAULT_TZ).strftime("%H:%M")
            reason_line = _missed_reason_line(r)
            elapsed_label = f"{r.elapsed_s:.2f}s" if r.elapsed_s else "—"
            lines.append(
                f"{i}. {time_label} · {elapsed_label} · {r.matchup} · {r.bet_summary}\n"
                f"   → {reason_line}"
            )
            if r.slow_steps:
                lines.append(f"   ↳ {_slow_reason_line(r)}")
        missed_block = "\n" + "\n".join(lines)

    slow_block = f"\n<b>Slow (&gt;{int(SLOW_THRESHOLD_S)}s):</b> none"
    if slow_placed:
        lines = [f"\n<b>Slow (&gt;{int(SLOW_THRESHOLD_S)}s):</b> {len(slow_placed)}"]
        for i, r in enumerate(slow_placed, 1):
            time_label = r.started_at.astimezone(DEFAULT_TZ).strftime("%H:%M")
            why = _slow_reason_line(r)
            lines.append(
                f"{i}. {time_label} · {r.elapsed_s:.2f}s · {r.matchup} · {r.bet_summary}\n"
                f"   → {why}"
            )
        slow_block = "\n" + "\n".join(lines)

    return header + missed_block + "\n" + slow_block


def _missed_reason_line(r: BetRequest) -> str:
    ev = r.missed_event or {}
    reason = (r.miss_reason or "").lower()
    if reason == "odds_mismatch":
        exp = _format_odds(ev.get("expected_odds"))
        act = _format_odds(ev.get("actual_odds"))
        retries = ev.get("retries") or ev.get("attempts") or 0
        return f"Line moved {exp} → {act} ({retries} retries)"
    if reason == "no_game":
        return "No matching game found on book after retries"
    if reason == "duplicate_txid":
        return f"Duplicate tx_id ({ev.get('tx_id')}) — already processed earlier"
    if reason == "queued":
        return "Chrome was restarting — bet queued and not placed in window"
    if reason == "outside_hours":
        return "Server outside active hours (09:00–23:00 CT)"
    if reason == "place_bet_failed":
        details = ev.get("details") or "Unknown error"
        return f"place_bet failed: {details[:140]}"
    return reason or "Unknown"


def _slow_reason_line(r: BetRequest) -> str:
    if not r.slow_steps:
        return "Latency without recorded retry — investigate"
    kinds = [s.get("kind", "?") for s in r.slow_steps]
    triggers = [s.get("trigger", "") for s in r.slow_steps if s.get("trigger")]
    kind_label = {
        "relogin": "full relogin",
        "page_refresh": "page refresh + retry",
    }.get(kinds[0], kinds[0])
    if triggers:
        return f'{triggers[0][:140]} → {kind_label}'
    if len(kinds) > 1:
        more = " + ".join(kinds[1:])
        return f"{kind_label} (+ {more})"
    return kind_label


# ---------------------------------------------------------------------------
# Telegram
# ---------------------------------------------------------------------------


def send_telegram(bot_token: str, chat_id: str, text: str) -> None:
    if not bot_token or not chat_id:
        print(f"skip-send: missing bot_token or chat_id (chat_id={chat_id!r})", file=sys.stderr)
        return
    url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
    resp = requests.post(
        url,
        json={"chat_id": chat_id, "text": text, "parse_mode": "HTML",
              "disable_web_page_preview": True},
        timeout=15,
    )
    if resp.status_code != 200:
        print(f"telegram error: {resp.status_code} {resp.text}", file=sys.stderr)


# ---------------------------------------------------------------------------
# Active-hours window helper
# ---------------------------------------------------------------------------


def active_window(date_local: datetime) -> tuple[datetime, datetime]:
    """Return the UTC [start, end) of the 09:00–23:00 CT window for date_local
    (a naive or tz-aware date in DEFAULT_TZ)."""
    start_local = date_local.replace(hour=9, minute=0, second=0, microsecond=0, tzinfo=DEFAULT_TZ)
    end_local = date_local.replace(hour=23, minute=5, second=0, microsecond=0, tzinfo=DEFAULT_TZ)
    return start_local.astimezone(timezone.utc), end_local.astimezone(timezone.utc)


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


def main() -> int:
    parser = argparse.ArgumentParser(description="Nightly bet report")
    parser.add_argument("--server", help="Run for one server by name (default: all configured)")
    parser.add_argument("--date", help="YYYY-MM-DD in Central time (default: today)")
    parser.add_argument("--dry-run", action="store_true",
                        help="Print the Telegram body to stdout instead of sending")
    args = parser.parse_args()

    if args.date:
        date_local = datetime.strptime(args.date, "%Y-%m-%d")
    else:
        date_local = datetime.now(DEFAULT_TZ).replace(tzinfo=None)
    start_utc, end_utc = active_window(date_local)
    date_label = date_local.strftime("%a %b %-d, %Y")

    targets = [s for s in SERVERS if not args.server or s["name"].lower() == args.server.lower()]
    if not targets:
        print(f"no servers matched --server={args.server!r}", file=sys.stderr)
        return 2

    logging_client = gcp_logging.Client(project=PROJECT_ID)

    overall_rc = 0
    for s in targets:
        if not s.get("instance_id"):
            print(f"skip {s['name']}: instance_id not configured", file=sys.stderr)
            continue
        try:
            events = fetch_events(logging_client, s["instance_id"], s["name"], start_utc, end_utc)
            requests_list = reduce_to_requests(events, s["name"])
            body = build_telegram_report(s["name"], requests_list, date_label)
            if args.dry_run:
                print(f"---- {s['name']} ----")
                print(body)
                print()
            else:
                send_telegram(TELEGRAM_BOT_TOKEN, s["chat_id"], body)
                print(f"sent {s['name']} report ({len(requests_list)} requests, "
                      f"{sum(1 for r in requests_list if not r.placed)} missed, "
                      f"{sum(1 for r in requests_list if r.placed and r.elapsed_s > SLOW_THRESHOLD_S)} slow)")
        except Exception as exc:
            overall_rc = 1
            print(f"error processing {s['name']}: {exc}", file=sys.stderr)
            import traceback
            traceback.print_exc()
    return overall_rc


if __name__ == "__main__":
    raise SystemExit(main())
