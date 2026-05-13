# scraper.py
# ─────────────────────────────────────────────────────────────
# Background scraper — runs alongside the betting Flask server.
# Reuses the existing logged-in `session.driver` (with `session.lock`)
# instead of creating its own browser.
#
# Flow per sport (interleaved, NOT batched):
#   1. fetch ONE sport from betwar
#   2. detect changes vs previous state
#   3. send changed games to 4casters immediately
#   4. save state
#   5. sleep random 10–20s
#   6. move to next sport
# ─────────────────────────────────────────────────────────────

import json
import random
import threading
import time
from datetime import datetime, date as _date
from typing import Dict

import pytz

import session
from browser import timed_call_api
from config import (
    LINES_URL,
    SPORT_VALUES,
    SPORT_ALIASES,
    FOURCASTERS_URL,
    FOURCASTERS_USERNAME,
    FOURCASTERS_PASSWORD,
)
from scraper_helper import build_schema
from state_manager import StateManager
from api_sender import APIQueue
from telegram import send_telegram_debounced


# child→parent merge map: {"NHLS": "NHL", "NHL-OT": "NHL"}
MERGE_SPORTS = {
    child: parent
    for parent, children in SPORT_ALIASES.items()
    for child in children
}

EMPTY_THRESHOLD = 2
SKIP_DURATION = 5
SPORT_FETCH_DELAY_MIN = 10
SPORT_FETCH_DELAY_MAX = 20

# Stuck-session recovery: if SERVER_500s persist (which happens when Betwar's
# rotating token gets invalidated and our cached token never refreshes,
# because we only update it on successful responses), force a fresh login
# to break out of the death spiral. The cooldown prevents rapid relogin
# loops if Betwar itself is having a real outage.
CONSECUTIVE_500_RELOGIN_THRESHOLD = 10   # ~one full iteration of all sports failing
RELOGIN_COOLDOWN_SECONDS = 60            # min seconds between forced relogins

CST = pytz.timezone("US/Central")
NCAA_LIMIT_CAP = 500
UFC_LIMIT_CAP = 1000

sport_skip_state = {s: {"empty_count": 0, "skip_remaining": 0} for s in SPORT_VALUES}
scraper_running = False

# Module-level recovery state (single scraper thread, so no lock needed)
_consecutive_500_count = 0
_last_forced_relogin_monotonic = 0.0


def _parse_header_date(date_str: str):
    if not date_str:
        return None
    try:
        now_cst = datetime.now(CST)
        parts = date_str.strip().split("/")
        if len(parts) == 2:
            month, day = int(parts[0]), int(parts[1])
            year = now_cst.year
            candidate = _date(year, month, day)
            if (now_cst.date() - candidate).days > 30:
                candidate = _date(year + 1, month, day)
            return candidate
    except Exception:
        pass
    return None


def _apply_limit_cap(schema, game_date, cap):
    if game_date is None:
        return schema
    now_cst = datetime.now(CST)
    today_cst = now_cst.date()
    should_cap = game_date > today_cst or (game_date == today_cst and now_cst.hour < 9)
    if should_cap:
        for field in ("SpreadLimit", "MoneyLineLimit", "TotalLimit"):
            try:
                val = int(str(schema.get(field, "")).replace("$", "").replace(",", "").strip())
                if val > cap:
                    schema[field] = cap
            except (ValueError, TypeError):
                schema[field] = cap
    return schema


def _fetch_sport(sport_name: str, value: str):
    payload = {
        "menuItems": [{
            "idSport": value,
            "token": session.current_token or "",
        }],
        "iscontest": False,
        "wagerTypeInfo": "1",
        "isRefresh": False,
        "contestOrderBy": 0,
        "isContestRelated": False,
        "specialEvent": None,
        "getOnlyPeriods": False,
    }
    with session.lock:
        if session.driver is None:
            raise RuntimeError("NO_DRIVER")
        _, resp, duration = timed_call_api(session.driver, LINES_URL, payload)
    resp_data = json.loads(json.loads(resp)["d"])
    # Capture rotating token for the next request.
    if resp_data.get("token"):
        session.current_token = resp_data["token"]
    return resp_data, duration


def _process_response(sport_name: str, resp_data: dict) -> Dict[str, dict]:
    if not resp_data or not resp_data.get("lines"):
        return {}
    games = {}
    current_limits = {}
    current_date = None
    for item in resp_data.get("lines", []):
        if item.get("eventtype") == 1:
            current_limits = {
                "pslimit": item.get("pslimit", ""),
                "mllimit": item.get("mllimit", ""),
                "tolimit": item.get("tolimit", ""),
            }
            current_date = _parse_header_date(item.get("dateandtime", ""))
        elif item.get("eventtype") == 2 and item.get("sides"):
            match_id = str(item.get("matchId", ""))
            if not match_id:
                continue
            api_sport_name = MERGE_SPORTS.get(sport_name, sport_name)
            schema = build_schema(item, api_sport_name, current_limits, match_id)
            if sport_name == "NCAA":
                schema = _apply_limit_cap(schema, current_date, NCAA_LIMIT_CAP)
            elif sport_name == "ufc":
                schema = _apply_limit_cap(schema, current_date, UFC_LIMIT_CAP)
            games[match_id] = schema
    return games


def _process_one_sport(sport_name, value, state_manager, api_queue):
    """Fetch one sport, detect changes, send to 4casters, save state."""
    # Yield to bet placement
    while session.bet_in_progress or session.relogin_in_progress:
        time.sleep(0.2)

    state = sport_skip_state[sport_name]
    if state["skip_remaining"] > 0:
        state["skip_remaining"] -= 1
        print(f"⏭️  {sport_name}: skipped (recheck in {state['skip_remaining']} iterations)")
        return 0, 0

    global _consecutive_500_count, _last_forced_relogin_monotonic

    try:
        resp_data, duration = _fetch_sport(sport_name, value)
    except Exception as e:
        err = str(e)
        print(f"❌ Scraper fetch {sport_name}: {err[:120]}")

        # AUTH_EXPIRED → relogin (session is actually bad).
        # SERVER_500 → usually a transient upstream NullReferenceException,
        # so don't relogin on every one. BUT if they pile up
        # (CONSECUTIVE_500_RELOGIN_THRESHOLD in a row), it almost always
        # means our rotating token is stale and the session is stuck —
        # in which case a forced relogin is the only way to recover.
        if "AUTH_EXPIRED" in err:
            gen = session.get_driver_generation()
            session.relogin(failed_generation=gen)
        elif "SERVER_500" in err:
            _consecutive_500_count += 1
            now_str = datetime.now(CST).strftime("%Y-%m-%d %H:%M %Z")
            send_telegram_debounced(
                key=f"betwar_server_500:{sport_name}",
                message=(
                    f"⚠️ <b>Betwar SERVER_500 (Betwar)</b>\n"
                    f"🕐 Time: {now_str}\n"
                    f"Sport: {sport_name}\n"
                    f"Error: {err[:300]}\n"
                    f"Consecutive 500s: {_consecutive_500_count}\n"
                    f"(will force relogin at "
                    f"{CONSECUTIVE_500_RELOGIN_THRESHOLD} consecutive failures)"
                ),
                min_interval_seconds=900,
            )

            if _consecutive_500_count >= CONSECUTIVE_500_RELOGIN_THRESHOLD:
                now_mono = time.monotonic()
                since_last = now_mono - _last_forced_relogin_monotonic
                if since_last >= RELOGIN_COOLDOWN_SECONDS:
                    print(
                        f"🚨 {_consecutive_500_count} consecutive SERVER_500s — "
                        f"forcing relogin to refresh stale session/token"
                    )
                    send_telegram_debounced(
                        key="betwar_stuck_session_relogin",
                        message=(
                            f"🚨 <b>Betwar session stuck (Betwar)</b>\n"
                            f"🕐 Time: {now_str}\n"
                            f"{_consecutive_500_count} consecutive SERVER_500s — "
                            f"forcing a relogin to recover."
                        ),
                        min_interval_seconds=900,
                    )
                    _last_forced_relogin_monotonic = now_mono
                    gen = session.get_driver_generation()
                    session.relogin(failed_generation=gen)
                else:
                    secs_left = int(RELOGIN_COOLDOWN_SECONDS - since_last)
                    print(
                        f"⏳ Stuck-session relogin on cooldown "
                        f"({secs_left}s left, count={_consecutive_500_count})"
                    )
        raise

    # Successful fetch — reset the stuck-session counter.
    if _consecutive_500_count > 0:
        print(f"✅ Recovered after {_consecutive_500_count} consecutive 500s")
        _consecutive_500_count = 0

    games = _process_response(sport_name, resp_data) if resp_data else {}
    print(f"⚡ {sport_name}: {len(games)} games in {duration:.3f}s")

    if games:
        state["empty_count"] = 0
    else:
        state["empty_count"] += 1
        if state["empty_count"] >= EMPTY_THRESHOLD:
            state["skip_remaining"] = SKIP_DURATION
            print(f"💤 {sport_name}: no games for {EMPTY_THRESHOLD} iterations, "
                  f"skipping next {SKIP_DURATION}")

    if not games:
        return 0, 0

    # Merge children (NHLS, NHL-OT) into parent (NHL) for state + sending
    storage_key = MERGE_SPORTS.get(sport_name, sport_name)
    if storage_key != sport_name:
        existing = state_manager.load_previous_state(storage_key)
        merged = dict(existing)
        merged.update(games)
        current_for_state = merged
    else:
        current_for_state = games

    games_to_send, new_ids, removed_ids = state_manager.detect_changes(
        storage_key, current_for_state
    )
    summary = state_manager.get_change_summary(games_to_send, new_ids, removed_ids)
    print(f"🔍 {sport_name}: {len(games)} total, {summary}")

    sent = 0
    if games_to_send:
        stats = api_queue.send_batch(games_to_send)
        sent = stats["sent"]
        if stats["failed"] > 0:
            print(f"⚠️  {sport_name}: {stats['failed']} failed to send")

    state_manager.save_current_state(storage_key, current_for_state)
    return sent, len(games_to_send)


def _scraper_loop():
    global scraper_running
    scraper_running = True
    print("🕷️  Background scraper started")

    state_manager = StateManager()
    api_queue = APIQueue(
        api_url=FOURCASTERS_URL,
        username=FOURCASTERS_USERNAME,
        password=FOURCASTERS_PASSWORD,
        timeout=3,
    )
    api_queue.load_queue_from_file()

    time.sleep(10)  # let initial login settle

    iteration = 0
    while scraper_running:
        iteration += 1
        iter_start = time.time()

        print(f"\n{'=' * 60}")
        print(f"📍 Iteration #{iteration} - {datetime.now().strftime('%H:%M:%S')}")
        print(f"{'=' * 60}")

        total_sent = 0
        total_changes = 0
        sport_items = list(SPORT_VALUES.items())
        total_sports = len(sport_items)

        try:
            for idx, (sport_name, value) in enumerate(sport_items):
                try:
                    sent, changes = _process_one_sport(
                        sport_name, value, state_manager, api_queue
                    )
                    total_sent += sent
                    total_changes += changes
                except Exception as e:
                    print(f"⚠️ {sport_name} error: {str(e)[:200]}")

                if idx < total_sports - 1:
                    delay = random.uniform(SPORT_FETCH_DELAY_MIN, SPORT_FETCH_DELAY_MAX)
                    print(f"⏳ Sleeping {delay:.1f}s before next sport fetch...")
                    time.sleep(delay)

            if api_queue.get_queue_size() > 0 and iteration % 5 == 0:
                retry_stats = api_queue.retry_failed()
                if retry_stats["sent"] > 0:
                    print(f"🔄 Retry: {retry_stats['sent']} recovered")

            iteration_duration = time.time() - iter_start
            print(f"\n📊 Summary: {total_sent} API calls, {total_changes} changes detected")
            print(f"⏱️  Iteration time: {iteration_duration:.2f}s")

            if api_queue.get_queue_size() > 0:
                print(f"📦 Queue: {api_queue.get_queue_size()} items waiting")

        except Exception as e:
            print(f"⚠️ Scraper loop error: {str(e)[:200]}")
            time.sleep(5)


def start_scraper():
    global scraper_running
    if scraper_running:
        print("⚠️ Scraper already running")
        return
    threading.Thread(target=_scraper_loop, daemon=True).start()
    print("🚀 Background scraper thread started")