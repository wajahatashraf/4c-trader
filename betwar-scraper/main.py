# main.py
import json
import os
import time
from datetime import datetime, timedelta
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Dict, Tuple
import threading
import psutil
import gc
import pytz
from helper import create_logged_in_driver, timed_call_api, build_schema, send_telegram_message
from state_manager import StateManager
from api_sender import APIQueue

# Configuration
FOURCASTERS_USERNAME = "betwar"
FOURCASTERS_PASSWORD = "nDrFGj)426+p"
FOURCASTERS_URL = "https://api.4casters.io/lines/json/saveLine"

LINES_URL = "https://betwar.com/Player/app/services/linesAJX.aspx/GetLines"

# Sport configurations
SPORT_VALUES = {
    "NBA": "9,9/0,1",
    "1H-NBA":"9,9/0,2",
    "MLB":"7,7/0,1",
    "F5-MLB": "7,7/0,8",
    "NCAA": "10,10/0,1",
    "NHL": "11,11/0,1",
    "NHL-OT": "15,15/0,1",
    "atp_singles": "485,485/0,1",
    "wta_singles": "487,487/0,1",
    "ufc":"221,221/0,1",
    "golf": "250,250/0,1"

}

# Merge config: child sport → parent sport name
# Children are scraped separately but merged into the parent for state + API sending.
# All merged games are sent with the parent's Sport name.
MERGE_SPORTS = {
    "NHL-OT": "NHL",   # NHL-OT games get saved/sent as "NHL"
}

# Performance settings
ITERATION_DELAY = 0.1  # Seconds between full iterations
PARALLEL_WORKERS = 3  # Number of sports to fetch in parallel
API_WORKERS = 50  # Number of parallel API calls to 4casters
RAM_CRITICAL = 85.0
RAM_CHECK_INTERVAL = 300
ram_monitor_running = False
last_ram_check_time = None
last_ram_action = None

# Daily restart settings (UTC 14:00:30)
DAILY_RESTART_HOUR_UTC = 14
DAILY_RESTART_MINUTE_UTC = 0
DAILY_RESTART_SECOND_UTC = 30
DAILY_RESTART_CHECK_INTERVAL = 5  # Check every 5 seconds for precision
daily_restart_running = False

# Sport auto-skip settings
EMPTY_THRESHOLD = 10   # Skip after this many consecutive empty iterations
SKIP_DURATION = 50     # Number of iterations to skip before rechecking

# Tracks per-sport skip state: {sport_name: {"empty_count": int, "skip_remaining": int}}
sport_skip_state = {sport: {"empty_count": 0, "skip_remaining": 0} for sport in SPORT_VALUES}

def kill_zombie_chromes():
    """Force-kill any leftover Chrome processes that weren't cleaned up by driver.quit()"""
    import subprocess
    try:
        result = subprocess.run(["pkill", "-f", "chrome"], capture_output=True)
        if result.returncode == 0:
            print("🔪 Killed leftover Chrome processes")
        time.sleep(1)
    except Exception as e:
        print(f"⚠️ pkill chrome failed: {e}")


def ram_monitor_loop():
    """
    Background loop that checks RAM every hour.
    If usage exceeds RAM_THRESHOLD %, it clears RAM and sends a Telegram alert.
    """
    global ram_monitor_running, last_ram_check_time, last_ram_action

    ram_monitor_running = True
    print(f"🔄 RAM monitor started (checks every {RAM_CHECK_INTERVAL}s, restarts at {RAM_CRITICAL}%)")

    while ram_monitor_running:
        try:
            mem = psutil.virtual_memory()
            used_pct = mem.percent
            used_mb = mem.used // 1024 // 1024
            total_mb = mem.total // 1024 // 1024
            last_ram_check_time = time.time()

            print(f"📊 RAM check: {used_pct:.1f}% used ({used_mb} MB / {total_mb} MB)")

            if used_pct > RAM_CRITICAL:
                last_ram_action = f"RESTARTED at {used_pct:.1f}%"
                print(f"💀 RAM at {used_pct:.1f}% — restarting...")

                try:
                    send_telegram_message(
                        f"🔴 <b>RAM Critical — Auto Restart</b>\n"
                        f"RAM: <b>{used_pct:.1f}%</b> ({used_mb} MB / {total_mb} MB)\n"
                        f"Server is restarting now. Will be back in ~30s."
                    )
                except Exception:
                    pass

                try:
                    if driver is not None:
                        driver.quit()
                except Exception:
                    pass

                kill_zombie_chromes()
                os._exit(1)  # Force kill entire process from thread — Docker will restart container

            else:
                last_ram_action = f"OK at {used_pct:.1f}%"

        except Exception as e:
            print(f"❌ RAM monitor error: {e}")
            last_ram_action = f"ERROR: {e}"

        time.sleep(RAM_CHECK_INTERVAL)

def start_ram_monitor():
    """Start the background RAM monitor thread"""
    global ram_monitor_running
    if ram_monitor_running:
        print("⚠️ RAM monitor already running")
        return
    thread = threading.Thread(target=ram_monitor_loop, daemon=True)
    thread.start()
    print("🚀 RAM monitor thread started")


def daily_restart_loop():
    """
    Background loop that restarts the Docker container daily at UTC 14:00:30.
    Checks every 5 seconds for precision. Calls os._exit(1) so Docker restarts.
    """
    global daily_restart_running
    daily_restart_running = True
    restarted_today = None  # Track which UTC date we already restarted on

    print(f"🕘 Daily restart scheduler started (target: {DAILY_RESTART_HOUR_UTC}:{DAILY_RESTART_MINUTE_UTC:02d}:{DAILY_RESTART_SECOND_UTC:02d} UTC)")

    while daily_restart_running:
        try:
            from datetime import datetime as _dt, timezone
            now_utc = _dt.now(timezone.utc)
            today_date = now_utc.date()

            # Only trigger once per day, at 14:00:30 UTC (30-second window)
            if (
                restarted_today != today_date
                and now_utc.hour == DAILY_RESTART_HOUR_UTC
                and now_utc.minute == DAILY_RESTART_MINUTE_UTC
                and now_utc.second >= DAILY_RESTART_SECOND_UTC
                and now_utc.second < DAILY_RESTART_SECOND_UTC + 30  # 30-second window
            ):
                restarted_today = today_date
                print(f"🕘 Daily restart triggered at {now_utc.strftime('%Y-%m-%d %H:%M:%S')} UTC")

                try:
                    send_telegram_message(
                        f"🔄 <b>Scheduled Daily Restart</b>\n"
                        f"Time: <b>{now_utc.strftime('%Y-%m-%d %H:%M:%S')} UTC</b>\n"
                        f"Server is restarting now. Will be back in ~30s."
                    )
                except Exception:
                    pass

                try:
                    if driver is not None:
                        driver.quit()
                except Exception:
                    pass

                kill_zombie_chromes()
                os._exit(1)  # Force kill — Docker will restart container

        except Exception as e:
            print(f"❌ Daily restart scheduler error: {e}")

        time.sleep(DAILY_RESTART_CHECK_INTERVAL)


def start_daily_restart_scheduler():
    """Start the background daily restart scheduler thread"""
    global daily_restart_running
    if daily_restart_running:
        print("⚠️ Daily restart scheduler already running")
        return
    thread = threading.Thread(target=daily_restart_loop, daemon=True)
    thread.start()
    print("🚀 Daily restart scheduler thread started")


def fetch_sport_data(driver, sport_name: str, value: str) -> Tuple[str, dict, float]:
    """
    Fetch data for a single sport.
    Returns: (sport_name, parsed_response_data, duration)
    """
    payload = {
        "value": value,
        "iscontest": False,
        "wagerTypeInfo": 1,
        "isRefresh": True,
        "contestOrderBy": 0,
        "getOnlyPeriods": False,
        "isContestRelated": False,
        "specialEventId": 0
    }

    try:
        _, resp, duration = timed_call_api(driver, LINES_URL, payload)
        resp_data = json.loads(json.loads(resp)["d"])
        return sport_name, resp_data, duration
    except RuntimeError as e:
        # Re-raise AUTH_EXPIRED and SERVER_500 to trigger browser restart
        print(f"❌ Error fetching {sport_name}: {str(e)}")
        raise
    except Exception as e:
        print(f"❌ Error fetching {sport_name}: {str(e)[:100]}")
        # Treat unknown errors as potential session issues
        raise RuntimeError("FETCH_ERROR")


CST = pytz.timezone("US/Central")
NCAA_LIMIT_CAP = 500  # $500 cap for NCAA games not yet eligible for full limits
UFC_LIMIT_CAP = 1000  # $1000 cap for UFC games not yet eligible for full limits


def _parse_header_date(date_str: str) -> "date | None":
    """
    Parse the date from an eventtype=1 header row.
    Format is 'M/D' (e.g. '3/17', '3/18').  Year is inferred from current CST date.
    """
    if not date_str:
        return None
    try:
        now_cst = datetime.now(CST)
        parts = date_str.strip().split("/")
        if len(parts) == 2:
            month, day = int(parts[0]), int(parts[1])
            # Use current year; handle Dec→Jan rollover
            year = now_cst.year
            from datetime import date as _date
            candidate = _date(year, month, day)
            # If the date is more than 30 days in the past, it's probably next year
            if (now_cst.date() - candidate).days > 30:
                candidate = _date(year + 1, month, day)
            return candidate
    except Exception:
        pass
    return None


def apply_ncaa_limit_override(schema: dict, game_date) -> dict:
    """
    For NCAA games only:
    - If game_date is tomorrow or later → cap limits at $500
    - If game_date is today but current time is before 9 AM CST → cap limits at $500
    - If game_date is today and current time is 9 AM CST or later → send full limit

    game_date: a datetime.date object from the header row
    """
    if game_date is None:
        return schema

    now_cst = datetime.now(CST)
    today_cst = now_cst.date()

    should_cap = False

    if game_date > today_cst:
        # Game is tomorrow or later → always cap
        should_cap = True
    elif game_date == today_cst:
        # Game is today → cap only if before 9 AM CST
        if now_cst.hour < 9:
            should_cap = True
        # else: 9 AM CST or later → full limit

    if should_cap:
        for field in ("SpreadLimit", "MoneyLineLimit", "TotalLimit"):
            original = schema.get(field, "")
            try:
                original_val = int(str(original).replace("$", "").replace(",", "").strip())
                if original_val > NCAA_LIMIT_CAP:
                    schema[field] = NCAA_LIMIT_CAP
            except (ValueError, TypeError):
                schema[field] = NCAA_LIMIT_CAP
        v_team = schema.get("VTeamName", "")
        h_team = schema.get("HTeamName", "")
        print(f"💰 NCAA limit capped to ${NCAA_LIMIT_CAP}: {v_team} vs {h_team} (game date: {game_date})")

    return schema


def apply_ufc_limit_override(schema: dict, game_date) -> dict:
    """
    For UFC games only:
    - If game_date is tomorrow or later → cap limits at $1000
    - If game_date is today but current time is before 9 AM CST → cap limits at $1000
    - If game_date is today and current time is 9 AM CST or later → send full limit

    game_date: a datetime.date object from the header row
    """
    if game_date is None:
        return schema

    now_cst = datetime.now(CST)
    today_cst = now_cst.date()

    should_cap = False

    if game_date > today_cst:
        # Game is tomorrow or later → always cap
        should_cap = True
    elif game_date == today_cst:
        # Game is today → cap only if before 9 AM CST
        if now_cst.hour < 9:
            should_cap = True
        # else: 9 AM CST or later → full limit

    if should_cap:
        for field in ("SpreadLimit", "MoneyLineLimit", "TotalLimit"):
            original = schema.get(field, "")
            try:
                original_val = int(str(original).replace("$", "").replace(",", "").strip())
                if original_val > UFC_LIMIT_CAP:
                    schema[field] = UFC_LIMIT_CAP
            except (ValueError, TypeError):
                schema[field] = UFC_LIMIT_CAP
        v_team = schema.get("VTeamName", "")
        h_team = schema.get("HTeamName", "")
        print(f"💰 UFC limit capped to ${UFC_LIMIT_CAP}: {v_team} vs {h_team} (game date: {game_date})")

    return schema


def process_sport_response(sport_name: str, resp_data: dict) -> Dict[str, dict]:
    """
    Process raw API response into normalized game data.
    Returns: {match_id: game_schema}
    """
    if not resp_data or not resp_data.get("lines"):
        return {}

    games = {}
    current_limits = {}
    current_date = None  # Tracks the date from eventtype=1 header rows

    for item in resp_data.get("lines", []):
        # Type 1 = limits update
        if item.get("eventtype") == 1:
            current_limits = {
                "pslimit": item.get("pslimit", ""),
                "mllimit": item.get("mllimit", ""),
                "tolimit": item.get("tolimit", "")
            }
            # Parse the date from the header (e.g. "3/17", "3/18")
            current_date = _parse_header_date(item.get("dateandtime", ""))

        # Type 2 = actual game
        elif item.get("eventtype") == 2 and item.get("sides"):
            match_id = str(item.get("matchId", ""))
            if match_id:
                # Use parent sport name for merged sports (e.g. NHL-OT → NHL)
                api_sport_name = MERGE_SPORTS.get(sport_name, sport_name)
                schema = build_schema(item, api_sport_name, current_limits, match_id)

                # NCAA-only: cap limits at $500 for tomorrow's games
                # or today's games before 9 AM CST
                if sport_name == "NCAA":
                    schema = apply_ncaa_limit_override(schema, current_date)

                # UFC-only: cap limits at $1000 for tomorrow's games
                # or today's games before 9 AM CST
                if sport_name == "ufc":
                    schema = apply_ufc_limit_override(schema, current_date)

                games[match_id] = schema

    return games


def parallel_fetch_all_sports(driver) -> Dict[str, Tuple[dict, float]]:
    """
    Fetch all sports in parallel using ThreadPoolExecutor.
    Skips sports that have returned no data for EMPTY_THRESHOLD consecutive iterations.
    Returns: {sport_name: (games_dict, duration)}
    """
    results = {}

    for sport_name, value in SPORT_VALUES.items():
        state = sport_skip_state[sport_name]

        # If this sport is being skipped, decrement counter and move on
        if state["skip_remaining"] > 0:
            state["skip_remaining"] -= 1
            remaining = state["skip_remaining"]
            print(f"⏭️  {sport_name}: skipped (recheck in {remaining} iterations)")
            results[sport_name] = ({}, 0.0)
            continue

        sport_name, resp_data, duration = fetch_sport_data(driver, sport_name, value)

        if resp_data:
            games = process_sport_response(sport_name, resp_data)
            results[sport_name] = (games, duration)
            print(f"⚡ {sport_name}: {len(games)} games in {duration:.3f}s")

            if games:
                # Has data — reset empty counter
                state["empty_count"] = 0
            else:
                # Response OK but zero games
                state["empty_count"] += 1
                if state["empty_count"] >= EMPTY_THRESHOLD:
                    state["skip_remaining"] = SKIP_DURATION
                    print(f"💤 {sport_name}: no games for {EMPTY_THRESHOLD} iterations, "
                          f"skipping next {SKIP_DURATION}")
        else:
            results[sport_name] = ({}, duration)
            state["empty_count"] += 1
            if state["empty_count"] >= EMPTY_THRESHOLD:
                state["skip_remaining"] = SKIP_DURATION
                print(f"💤 {sport_name}: no data for {EMPTY_THRESHOLD} iterations, "
                      f"skipping next {SKIP_DURATION}")

    return results


def main():
    print("🚀 Starting optimized line sync with change detection")
    print(f"📊 Monitoring: {', '.join(SPORT_VALUES.keys())}")
    print(f"🔄 Update interval: {ITERATION_DELAY}s\n")

    # Initialize components
    state_manager = StateManager()
    api_queue = APIQueue(
        api_url=FOURCASTERS_URL,
        username=FOURCASTERS_USERNAME,
        password=FOURCASTERS_PASSWORD,
        timeout=3  # 3 second timeout for faster detection
    )

    # Load any previously failed items
    api_queue.load_queue_from_file()

    # Create logged-in browser
    driver = create_logged_in_driver()

    iteration = 0
    consecutive_errors = 0
    server_500_count = 0
    MAX_CONSECUTIVE_ERRORS = 2
    MAX_SERVER_500_ERRORS = 2  # Restart browser after 3 consecutive 500 errors

    try:
        while True:
            iteration += 1
            iteration_start = time.time()

            print(f"\n{'=' * 60}")
            print(f"📍 Iteration #{iteration} - {datetime.now().strftime('%H:%M:%S')}")
            if consecutive_errors > 0 or server_500_count > 0:
                print(f"⚠️  Errors: {consecutive_errors} consecutive, {server_500_count} server 500")
            print(f"{'=' * 60}")

            try:
                # Fetch all sports data
                sport_results = parallel_fetch_all_sports(driver)

                # ── Merge child sports into their parents ──
                # e.g. NHL-OT games get merged into the NHL dict
                merged_results: Dict[str, Tuple[dict, float]] = {}
                for sport_name, (current_games, fetch_duration) in sport_results.items():
                    parent = MERGE_SPORTS.get(sport_name)
                    if parent:
                        # Merge into the parent entry
                        if parent in merged_results:
                            parent_games, parent_dur = merged_results[parent]
                            parent_games.update(current_games)
                            merged_results[parent] = (parent_games, max(parent_dur, fetch_duration))
                        else:
                            # Parent hasn't been added yet — seed with child data
                            merged_results[parent] = (dict(current_games), fetch_duration)
                    else:
                        # Not a child — add normally (or merge if parent already seeded by child)
                        if sport_name in merged_results:
                            existing_games, existing_dur = merged_results[sport_name]
                            existing_games.update(current_games)
                            merged_results[sport_name] = (existing_games, max(existing_dur, fetch_duration))
                        else:
                            merged_results[sport_name] = (current_games, fetch_duration)

                total_sent = 0
                total_changes = 0

                # Process each sport (now using merged results)
                for sport_name, (current_games, fetch_duration) in merged_results.items():
                    if not current_games:
                        print(f"⚠️  {sport_name}: No games available")
                        continue

                    # Detect changes
                    games_to_send, new_ids, removed_ids = state_manager.detect_changes(
                        sport_name,
                        current_games
                    )

                    # Summary
                    change_summary = state_manager.get_change_summary(
                        games_to_send,
                        new_ids,
                        removed_ids
                    )

                    print(f"🔍 {sport_name}: {len(current_games)} total, {change_summary}")

                    # Send updates if there are changes
                    if games_to_send:
                        send_stats = api_queue.send_batch(games_to_send, max_workers=API_WORKERS)
                        total_sent += send_stats["sent"]
                        total_changes += len(games_to_send)

                        if send_stats["failed"] > 0:
                            print(f"⚠️  {sport_name}: {send_stats['failed']} failed to send")

                    # Save current state
                    state_manager.save_current_state(sport_name, current_games)

                # Retry failed items periodically
                if api_queue.get_queue_size() > 0 and iteration % 5 == 0:
                    retry_stats = api_queue.retry_failed()
                    if retry_stats["sent"] > 0:
                        print(f"🔄 Retry: {retry_stats['sent']} recovered")

                # Reset error counter on success
                consecutive_errors = 0
                server_500_count = 0  # Reset on successful iteration

                # Iteration summary
                iteration_duration = time.time() - iteration_start
                print(f"\n📊 Summary: {total_sent} API calls, {total_changes} changes detected")
                print(f"⏱️  Iteration time: {iteration_duration:.2f}s")

                if api_queue.get_queue_size() > 0:
                    print(f"📦 Queue: {api_queue.get_queue_size()} items waiting")

                # Sleep to maintain iteration interval
                sleep_time = max(0, ITERATION_DELAY - iteration_duration)
                if sleep_time > 0:
                    time.sleep(sleep_time)

            except RuntimeError as e:
                err = str(e)
                consecutive_errors += 1

                if "AUTH_EXPIRED" in err or "FETCH_ERROR" in err:
                    print(f"🔒 Session expired (error #{consecutive_errors}) — restarting browser...")
                    try:
                        driver.quit()
                    except:
                        pass

                    wait_time = min(consecutive_errors * 5, 30)
                    print(f"⏳ Waiting {wait_time}s before restart...")
                    time.sleep(wait_time)

                    driver = create_logged_in_driver()
                    server_500_count = 0  # Reset on browser restart

                elif "SERVER_500" in err:
                    server_500_count += 1
                    print(f"⚠️  Server 500 error (#{server_500_count})")

                    if server_500_count >= MAX_SERVER_500_ERRORS:
                        print(f"🔄 Too many 500 errors ({server_500_count}) — restarting browser...")
                        try:
                            driver.quit()
                        except:
                            pass

                        print(f"⏳ Waiting 10s before restart...")
                        time.sleep(3)

                        driver = create_logged_in_driver()
                        server_500_count = 0
                        consecutive_errors = 0
                    else:
                        print(f"⏳ Waiting 5s before retry...")
                        time.sleep(2)

                else:
                    raise

                if consecutive_errors >= MAX_CONSECUTIVE_ERRORS:
                    print(f"⚠️  Too many consecutive errors ({consecutive_errors}). Taking longer break...")
                    time.sleep(5)
                    consecutive_errors = 0

            except Exception as e:
                consecutive_errors += 1
                print(f"⚠️  Loop error (#{consecutive_errors}): {str(e)[:200]}")

                if consecutive_errors >= MAX_CONSECUTIVE_ERRORS:
                    print("🔄 Too many errors — attempting full restart...")
                    try:
                        driver.quit()
                    except:
                        pass
                    time.sleep(3)
                    driver = create_logged_in_driver()
                    consecutive_errors = 0
                else:
                    time.sleep(2)

    except KeyboardInterrupt:
        print("\n🛑 Stopped by user")

    finally:
        print("\n🧹 Cleanup...")

        # Save any failed items
        if api_queue.get_queue_size() > 0:
            api_queue.save_queue_to_file()

        # Close browser
        try:
            driver.quit()
        except:
            pass

        print("✅ Shutdown complete")


if __name__ == "__main__":
    start_ram_monitor()
    start_daily_restart_scheduler()
    main()