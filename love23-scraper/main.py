import json
import os
import time
import gc
import threading
import psutil
from datetime import datetime, timezone, timedelta
from typing import Dict, List, Tuple
from zoneinfo import ZoneInfo

from client import Love23API
from helper import (
    process_schedule_response,
    send_telegram_message,
    build_game_schema,
    build_compile_bets,
    map_compile_limits,
)
from state_manager import StateManager
from api_sender import APIQueue

# ── CONFIGURATION ─────────────────────────────────────────
# Override via environment (e.g. second scraper: test001 + ps3838-l23 4casters user).

LOVE23_USERNAME = os.getenv("LOVE23_USERNAME", "db5999")
LOVE23_PASSWORD = os.getenv("LOVE23_PASSWORD", "paigow")

FOURCASTERS_USERNAME = os.getenv("FOURCASTERS_USERNAME", "love23")
FOURCASTERS_PASSWORD = os.getenv("FOURCASTERS_PASSWORD", "93:PGh5Xums")
FOURCASTERS_URL = os.getenv(
    "FOURCASTERS_URL", "https://api.4casters.io/lines/json/saveLine"
)

SCRAPER_STATE_DIR = os.getenv("SCRAPER_STATE_DIR", "love23_states")
SCRAPER_FAILED_QUEUE = os.getenv("SCRAPER_FAILED_QUEUE", "failed_queue.json")

# Performance (daytime gap between iterations; ps3838 scraper sets SCRAPER_ITERATION_DELAY=3)
ITERATION_DELAY = float(os.getenv("SCRAPER_ITERATION_DELAY", "0.5"))
NIGHT_ITERATION_DELAY = 60      # Slow poll between 11 PM – 9 AM Central (only if RUN_AT_NIGHT=true)
NIGHT_START_HOUR = 23           # 11 PM CT (inclusive)
NIGHT_END_HOUR = 9              # 9 AM CT  (exclusive)
RUN_AT_NIGHT = os.getenv("SCRAPER_RUN_AT_NIGHT", "false").lower() == "true"  # Default instance pauses at night
API_WORKERS = 60
BATCH_SIZE = 30                 # Max league IDs per schedule call
RAM_THRESHOLD = 85.0
RAM_CHECK_INTERVAL = 300

# Auto-skip for empty leagues
EMPTY_THRESHOLD = 10
SKIP_DURATION = 50


# ── RAM MONITOR ───────────────────────────────────────────

ram_monitor_running = False


def ram_monitor_loop():
    global ram_monitor_running
    ram_monitor_running = True
    print("🔄 RAM monitor started")
    while ram_monitor_running:
        try:
            mem = psutil.virtual_memory()
            print(f"📊 RAM: {mem.percent:.1f}% ({mem.used // 1024 // 1024}MB / {mem.total // 1024 // 1024}MB)")
            if mem.percent > RAM_THRESHOLD:
                gc.collect()
                mem_after = psutil.virtual_memory()
                freed = (mem.used - mem_after.used) // 1024 // 1024
                print(f"⚠️ RAM cleared: {mem.percent:.1f}% → {mem_after.percent:.1f}% (freed ~{freed}MB)")
                send_telegram_message(
                    f"⚠️ <b>RAM Alert - Love23 Scraper</b>\n"
                    f"Before: <b>{mem.percent:.1f}%</b>\nAfter: <b>{mem_after.percent:.1f}%</b>"
                )
        except Exception as e:
            print(f"❌ RAM monitor error: {e}")
        time.sleep(RAM_CHECK_INTERVAL)


def start_ram_monitor():
    global ram_monitor_running
    if ram_monitor_running:
        return
    threading.Thread(target=ram_monitor_loop, daemon=True).start()


# ── HARDCODED LEAGUE MAP ──────────────────────────────────
LEAGUE_MAP = {
    4:    {"name": "NCAABM",                     "row": "BASKETBALL",  "short": "NCAABM",   "idSport": ""},
    1096: {"name": "NCAABL",                     "row": "BASKETBALL",  "short": "NCAABL",   "idSport": ""},
    98:   {"name": "NCAABK1H",                   "row": "BASKETBALL",  "short": "NCAABK1H", "idSport": ""},
    99:   {"name": "NCAABK2H",                   "row": "BASKETBALL",  "short": "NCAABK2H", "idSport": ""},
    3:    {"name": "NBA",                        "row": "BASKETBALL",  "short": "NBA",      "idSport": ""},
    94:   {"name": "NBA1H",                      "row": "BASKETBALL",  "short": "NBA1H",    "idSport": ""},
    95:   {"name": "NBA2H",                      "row": "BASKETBALL",  "short": "NBA2H",    "idSport": ""},
    1089: {"name": "NBALW",                      "row": "BASKETBALL",  "short": "NBALW",     "idSport": ""},
    4021: {"name": "NBAPTP",                     "row": "BASKETBALL",  "short": "NBAPTP",   "idSport": ""},
    4022: {"name": "NBAPTA",                     "row": "BASKETBALL",  "short": "NBAPTA",   "idSport": ""},
    4023: {"name": "NBAPTR",                     "row": "BASKETBALL",  "short": "NBAPTR",   "idSport": ""},
    4024: {"name": "NBAPT3",                     "row": "BASKETBALL",  "short": "NBAPT3",   "idSport": ""},
    4025: {"name": "NBAPRA",                     "row": "BASKETBALL",  "short": "NBAPRA",   "idSport": ""},
    7:    {"name": "NHL",                        "row": "HOCKEY",      "short": "NHL",      "idSport": ""},
    5:    {"name": "MLB",                        "row": "BASEBALL",    "short": "MLB",      "idSport": ""},
    41:   {"name": "MLB1H",                      "row": "BASEBALL",    "short": "MLB1H",    "idSport": ""},
    47:   {"name": "MLBLW",                      "row": "BASKETBALL",  "short": "MLBLW",    "idSport": ""},
    2043: {"name": "MMA",                        "row": "MMA",         "short": "MMA",      "idSport": ""},
}

# ── TENNIS AUTO-DISCOVERY ────────────────────────────────

# Patterns to match in league descriptions (case-insensitive).
# Each entry: (substring_to_match, tag_name_for_4casters)
TENNIS_PATTERNS = [
    ("ATP SINGLES", "atp_singles"),
    ("WTA SINGLES", "wta_singles"),
]

# Daily refresh time: 8:30 AM Central Time
TENNIS_REFRESH_HOUR = 8
TENNIS_REFRESH_MINUTE = 30
CT = ZoneInfo("America/Chicago")


def discover_tennis_leagues(api) -> Dict[int, dict]:
    """
    Hit /v1/sports/leagues, find all ATP SINGLES and WTA SINGLES leagues,
    and return them as a league_map fragment: {league_id: {...}}
    """
    discovered = {}
    try:
        all_leagues = api.leagues()
        for lg in all_leagues:
            row = (lg.get("rowDescription") or "").upper()
            if row != "TENNIS":
                continue

            desc = (lg.get("leagueDescription") or "").upper().strip()
            lid = lg.get("idLeague")
            if not lid:
                continue

            for pattern, tag in TENNIS_PATTERNS:
                if pattern in desc:
                    discovered[lid] = {
                        "name": tag,
                        "row": "TENNIS",
                        "short": tag.upper(),
                        "idSport": "",
                    }
                    print(f"🎾 Discovered: {desc} (ID: {lid}) → {tag}")
                    break  # Don't double-match

        if not discovered:
            print("🎾 No ATP/WTA SINGLES leagues found")
        else:
            print(f"🎾 Total tennis leagues discovered: {len(discovered)}")

    except Exception as e:
        print(f"⚠️ Tennis discovery error: {e}")

    return discovered


def _should_refresh_tennis(last_refresh_date) -> bool:
    """
    Returns True if it's past 8:30 AM CT today and we haven't refreshed today yet.
    last_refresh_date: a date object of the last refresh day, or None.
    """
    now_ct = datetime.now(CT)
    today = now_ct.date()

    # Already refreshed today
    if last_refresh_date == today:
        return False

    # Past the refresh time
    if now_ct.hour > TENNIS_REFRESH_HOUR or (
        now_ct.hour == TENNIS_REFRESH_HOUR and now_ct.minute >= TENNIS_REFRESH_MINUTE
    ):
        return True

    return False


def _is_night_hours() -> bool:
    """Return True if current CT time is in the night window (11 PM – 9 AM)."""
    hour = datetime.now(CT).hour
    return hour >= NIGHT_START_HOUR or hour < NIGHT_END_HOUR


def _sleep_until_morning():
    """
    Sleep until NIGHT_END_HOUR (9 AM CT).
    Used by the default instance which does not run at night.
    """
    now_ct = datetime.now(CT)
    # Calculate next 9 AM CT
    wake = now_ct.replace(hour=NIGHT_END_HOUR, minute=0, second=0, microsecond=0)
    if now_ct >= wake:
        wake += timedelta(days=1)
    sleep_secs = (wake - now_ct).total_seconds()
    print(f"🌙 Night mode: pausing until {wake.strftime('%Y-%m-%d %H:%M:%S')} CT ({sleep_secs / 3600:.1f}h)")
    time.sleep(sleep_secs)


def _current_iteration_delay() -> float:
    """
    Return the polling delay based on the current Central Time.
    If RUN_AT_NIGHT=true: slow down to NIGHT_ITERATION_DELAY during night hours.
    If RUN_AT_NIGHT=false (default): night check is handled externally — always return ITERATION_DELAY.
    """
    if RUN_AT_NIGHT and _is_night_hours():
        return NIGHT_ITERATION_DELAY
    return ITERATION_DELAY


# ── BATCHED FETCHING ──────────────────────────────────────

def fetch_all_schedules_batched(
    api: Love23API,
    league_map: Dict[int, dict],
    skip_state: dict,
    batch_size: int = BATCH_SIZE,
) -> Tuple[Dict[str, Dict[str, dict]], Dict[str, dict]]:
    """
    Fetch schedules for ALL leagues using batched calls.

    Returns:
        (all_results, raw_games_by_id)
        - all_results: {league_name: {match_id: game_schema}}
        - raw_games_by_id: {raw_game_id_str: raw_game_dict} for compile lookups
    """
    all_results = {}       # league_name → games dict
    raw_games_by_id = {}   # raw game id (str) → raw Love23 game dict

    # Separate league IDs into: to-fetch vs skipped
    ids_to_fetch = []
    for lid, info in league_map.items():
        league_name = info["name"]
        if not league_name:
            continue

        if league_name not in skip_state:
            skip_state[league_name] = {"empty_count": 0, "skip_remaining": 0}

        state = skip_state[league_name]
        if state["skip_remaining"] > 0:
            state["skip_remaining"] -= 1
            continue

        ids_to_fetch.append(lid)

    if not ids_to_fetch:
        return all_results, raw_games_by_id

    # Batch into chunks
    batches = [ids_to_fetch[i:i + batch_size] for i in range(0, len(ids_to_fetch), batch_size)]
    print(f"📡 Fetching {len(ids_to_fetch)} leagues in {len(batches)} batch(es)...")

    for batch_idx, batch_ids in enumerate(batches):
        ids_str = ",".join(str(lid) for lid in batch_ids)
        start = time.time()

        try:
            schedule_data = api.schedule(league_ids=ids_str, timeout=30)
            duration = time.time() - start
            print(f"  Batch {batch_idx + 1}/{len(batches)}: {len(batch_ids)} leagues in {duration:.2f}s")

            if not isinstance(schedule_data, list):
                continue

            for league_obj in schedule_data:
                league_id = league_obj.get("id")
                league_name = league_obj.get("name", "").strip()

                if league_id in league_map:
                    league_name = league_map[league_id]["name"] or league_name

                if not league_name:
                    continue

                games = {}
                for group in league_obj.get("groups", []):
                    for game in group.get("games", []):
                        raw_id = str(game.get("id", ""))
                        if not raw_id:
                            continue

                        is_futures = (game.get("link", 0) == 0 or game.get("htm") is None)
                        match_key = f"{raw_id}_{game.get('rot', '')}" if is_futures else raw_id

                        schema = build_game_schema(game, league_name, league_name)
                        if schema:
                            schema["Match id"] = match_key
                            games[match_key] = schema

                        # Store raw game keyed by its id for compile later
                        raw_games_by_id[raw_id] = game

                if games:
                    if league_name in all_results:
                        all_results[league_name].update(games)
                    else:
                        all_results[league_name] = games
                    skip_state[league_name]["empty_count"] = 0
                else:
                    state = skip_state.get(league_name, {"empty_count": 0, "skip_remaining": 0})
                    state["empty_count"] += 1
                    if state["empty_count"] >= EMPTY_THRESHOLD:
                        state["skip_remaining"] = SKIP_DURATION
                        print(f"  💤 {league_name}: empty {EMPTY_THRESHOLD}x, skip {SKIP_DURATION}")
                    skip_state[league_name] = state

        except Exception as e:
            duration = time.time() - start
            err_str = str(e)
            print(f"  ❌ Batch {batch_idx + 1} error ({duration:.2f}s): {err_str[:100]}")

            if any(hint in err_str for hint in ("Expecting value", "429", "401", "403", "Unauthorized")):
                raise RuntimeError(f"AUTH_OR_RATE_LIMIT: {err_str[:100]}")

    return all_results, raw_games_by_id


# ── MAIN LOOP ─────────────────────────────────────────────

def main():
    print("🚀 Starting Love23 line scraper (hardcoded leagues, batched)")
    print(f"🔄 Interval: {ITERATION_DELAY}s | Batch size: {BATCH_SIZE}")
    print(
        f"🔑 Love23: {LOVE23_USERNAME} → 4casters API user: {FOURCASTERS_USERNAME}\n"
    )

    state_manager = StateManager(state_dir=SCRAPER_STATE_DIR)
    api_queue = APIQueue(
        api_url=FOURCASTERS_URL,
        username=FOURCASTERS_USERNAME,
        password=FOURCASTERS_PASSWORD,
        timeout=3
    )
    api_queue.load_queue_from_file(SCRAPER_FAILED_QUEUE)

    api = Love23API(username=LOVE23_USERNAME, password=LOVE23_PASSWORD)
    api.login()

    try:
        bal = api.balance()
        print(f"💰 Balance: {bal.get('available', '?')} {bal.get('currency', '')}")
    except:
        pass

    # Use hardcoded league map
    league_map = LEAGUE_MAP.copy()

    # Discover tennis leagues at startup
    tennis_leagues = discover_tennis_leagues(api)
    league_map.update(tennis_leagues)
    tennis_refresh_date = datetime.now(CT).date()  # Mark today as refreshed

    print(f"📊 Monitoring {len(league_map)} leagues")

    by_row = {}
    for lid, info in league_map.items():
        by_row.setdefault(info["row"], []).append(info["name"])
    for row, names in sorted(by_row.items()):
        print(f"  {row}: {len(names)} leagues")

    skip_state = {}
    iteration = 0
    consecutive_errors = 0
    consecutive_empty = 0
    waiting_for_retry = False
    MAX_CONSECUTIVE_ERRORS = 2

    try:
        while True:
            iteration += 1
            iter_start = time.time()

            print(f"\n{'=' * 60}")
            print(f"📍 Iteration #{iteration} — {datetime.now().strftime('%H:%M:%S')} — {len(league_map)} leagues")
            if consecutive_errors > 0:
                print(f"⚠️  Consecutive errors: {consecutive_errors}")
            print(f"{'=' * 60}")

            # ── Daily tennis league refresh (8:30 AM CT) ──
            if _should_refresh_tennis(tennis_refresh_date):
                print("🎾 Daily tennis refresh...")
                # Remove old tennis entries from league_map
                old_tennis_ids = [lid for lid, info in league_map.items() if info["row"] == "TENNIS"]
                for lid in old_tennis_ids:
                    del league_map[lid]
                # Discover fresh
                tennis_leagues = discover_tennis_leagues(api)
                league_map.update(tennis_leagues)
                tennis_refresh_date = datetime.now(CT).date()
                print(f"🎾 League map now has {len(league_map)} leagues")

            try:
                # Fetch ALL schedules in batched calls
                league_results, raw_games_by_id = fetch_all_schedules_batched(api, league_map, skip_state)

                # Empty handling:
                #   3 consecutive empties → wait 60s and retry once
                #   if that retry is ALSO empty → force relogin
                if not league_results:
                    consecutive_empty += 1

                    if waiting_for_retry:
                        # This is the post-wait retry — still empty, so relogin
                        print("⚠️ Post-wait retry still empty — forcing relogin")
                        waiting_for_retry = False
                        consecutive_empty = 0
                        time.sleep(3)
                        api.login()
                        continue

                    if consecutive_empty >= 3:
                        print(f"⚠️ {consecutive_empty} consecutive empty results — sleeping 60s before retry")
                        time.sleep(60)
                        waiting_for_retry = True
                        consecutive_empty = 0
                        continue
                else:
                    consecutive_empty = 0
                    waiting_for_retry = False

                total_sent = 0
                total_changes = 0
                leagues_with_changes = 0

                # First pass: detect changes across all leagues and collect
                # raw game IDs that need compile (new + updated only)
                league_change_data = []   # [(league_name, current_games, games_to_send, new_ids, removed_ids)]
                changed_raw_game_ids = set()

                for league_name, current_games in league_results.items():
                    if not current_games:
                        continue

                    games_to_send, new_ids, removed_ids = state_manager.detect_changes(
                        league_name, current_games
                    )

                    # Carry forward limits from previous state for unchanged games
                    # (schedule endpoint never returns limits, so we preserve them)
                    previous_games = state_manager.load_previous_state(league_name)
                    changed_ids = set(g.get("Match id") for g in games_to_send) if games_to_send else set()
                    limit_fields = [
                        "VSpreadLimit", "HSpreadLimit",
                        "VMoneyLineLimit", "HMoneyLineLimit",
                        "VTotalLimit", "HTotalLimit",
                    ]
                    for mid, schema in current_games.items():
                        if mid not in changed_ids and mid in previous_games:
                            prev = previous_games[mid]
                            for lf in limit_fields:
                                prev_val = prev.get(lf)
                                if prev_val not in ("", None):
                                    schema[lf] = prev_val

                    if games_to_send:
                        league_change_data.append(
                            (league_name, current_games, games_to_send, new_ids, removed_ids)
                        )
                        # Collect raw game IDs for the games we need to send
                        for g in games_to_send:
                            mid = str(g.get("Match id", ""))
                            # Extract raw game id (strip _rot suffix for futures)
                            raw_id = mid.split("_")[0] if "_" in mid else mid
                            changed_raw_game_ids.add(raw_id)

                # Compile limits ONLY for changed games
                if changed_raw_game_ids and raw_games_by_id:
                    changed_raw_games = [
                        raw_games_by_id[gid]
                        for gid in changed_raw_game_ids
                        if gid in raw_games_by_id
                    ]
                    if changed_raw_games:
                        try:
                            compile_bets = build_compile_bets(changed_raw_games)
                            if compile_bets:
                                COMPILE_BATCH_SIZE = 50
                                compile_batches = [
                                    compile_bets[i:i + COMPILE_BATCH_SIZE]
                                    for i in range(0, len(compile_bets), COMPILE_BATCH_SIZE)
                                ]
                                print(f"📊 Compiling limits: {len(compile_bets)} bets in {len(compile_batches)} batch(es)")

                                limits_mapped = 0
                                for cb_idx, cb_batch in enumerate(compile_batches):
                                    try:
                                        compile_resp = api.compile_wagers(cb_batch, timeout=30)
                                        # Map limits into BOTH games_to_send and current_games
                                        for _, current_games, games_to_send, _, _ in league_change_data:
                                            # Map into games_to_send (what gets sent to 4casters)
                                            send_map = {g["Match id"]: g for g in games_to_send}
                                            map_compile_limits(compile_resp, send_map)
                                            # Also map into current_games (what gets saved to state)
                                            map_compile_limits(compile_resp, current_games)
                                        # Count how many bets got limits
                                        for b in compile_resp.get("bets", []):
                                            if b.get("limit") is not None:
                                                limits_mapped += 1
                                        print(f"  ✅ Compile batch {cb_idx + 1}/{len(compile_batches)}: {len(cb_batch)} bets")
                                    except Exception as ce:
                                        print(f"  ⚠️ Compile batch {cb_idx + 1} error: {str(ce)[:100]}")
                                if limits_mapped > 0:
                                    print(f"  📊 Mapped {limits_mapped} limits total")
                        except Exception as e:
                            print(f"⚠️ Compile limits error: {str(e)[:100]}")

                # Save state AFTER compile so limits are persisted
                for league_name, current_games in league_results.items():
                    if current_games:
                        state_manager.save_current_state(league_name, current_games)

                # Now send the changed games (with limits populated)
                for league_name, current_games, games_to_send, new_ids, removed_ids in league_change_data:
                    leagues_with_changes += 1
                    change_summary = state_manager.get_change_summary(
                        games_to_send, new_ids, removed_ids
                    )
                    print(f"🔍 {league_name}: {len(current_games)} total, {change_summary}")

                    send_stats = api_queue.send_batch(games_to_send, max_workers=API_WORKERS)
                    total_sent += send_stats["sent"]
                    total_changes += len(games_to_send)

                    if send_stats["failed"] > 0:
                        print(f"  ⚠️ {send_stats['failed']} failed")

                # Retry failed
                if api_queue.get_queue_size() > 0 and iteration % 5 == 0:
                    retry = api_queue.retry_failed()
                    if retry["sent"] > 0:
                        print(f"🔄 Retry: {retry['sent']} recovered")

                consecutive_errors = 0

                iter_dur = time.time() - iter_start
                active = len(league_results)
                print(f"\n📊 {active} leagues active, {leagues_with_changes} with changes, "
                      f"{total_sent} API calls, {total_changes} updates")
                print(f"⏱️  Iteration: {iter_dur:.2f}s")

                if api_queue.get_queue_size() > 0:
                    print(f"📦 Queue: {api_queue.get_queue_size()} waiting")

                # Default instance: pause entirely during night hours
                if not RUN_AT_NIGHT and _is_night_hours():
                    _sleep_until_morning()
                    continue

                sleep_time = max(0, _current_iteration_delay() - iter_dur)
                if sleep_time > 0:
                    time.sleep(sleep_time)

            except Exception as e:
                err_str = str(e)
                consecutive_errors += 1
                print(f"⚠️  Error (#{consecutive_errors}): {err_str[:200]}")

                # Immediate relogin for auth/rate-limit errors
                if "AUTH_OR_RATE_LIMIT" in err_str or "429" in err_str or "401" in err_str or "Expecting value" in err_str:
                    print("🔄 Auth/rate-limit error — re-authenticating immediately...")
                    time.sleep(5)  # Brief pause before relogin
                    try:
                        api.login()
                        print("✅ Re-login successful")
                    except Exception as login_err:
                        print(f"❌ Re-login failed: {login_err}")
                        time.sleep(15)
                    consecutive_errors = 0
                elif consecutive_errors >= MAX_CONSECUTIVE_ERRORS:
                    print("🔄 Too many errors — re-authenticating...")
                    try:
                        api.login()
                    except Exception as login_err:
                        print(f"❌ Re-login failed: {login_err}")
                        time.sleep(30)
                    consecutive_errors = 0
                else:
                    time.sleep(2)

    except KeyboardInterrupt:
        print("\n🛑 Stopped by user")

    finally:
        print("\n🧹 Cleanup...")
        if api_queue.get_queue_size() > 0:
            api_queue.save_queue_to_file(SCRAPER_FAILED_QUEUE)
        api.logout()
        print("✅ Shutdown complete")


if __name__ == "__main__":
    start_ram_monitor()
    print(datetime.now(CT))

    main()