# main.py
# ─────────────────────────────────────────────────────────────
# PlayerFantasy.ag line scraper
# Same architecture as BetWar main.py:
#   - Browser login (undetected_chromedriver)
#   - Continuous loop fetching leagues
#   - Change detection via StateManager
#   - Parallel API sending to 4casters
# ─────────────────────────────────────────────────────────────

import json
import os
import re
import time
import threading
from datetime import datetime
from typing import Dict, Tuple
import psutil
from bs4 import BeautifulSoup
from helper import *
from state_manager import StateManager
from api_sender import APIQueue


# ═══════════════════════════════════════════════════════════════
#  CONFIGURATION
# ═══════════════════════════════════════════════════════════════

FOURCASTERS_USERNAME = "playersfantasy"
FOURCASTERS_PASSWORD = "9e+i|7~VM5"
FOURCASTERS_URL = "https://api.4casters.io/lines/json/saveLine"

# Performance settings
ITERATION_DELAY = 0.1
API_WORKERS = 50
RAM_CRITICAL = 85.0
RAM_CHECK_INTERVAL = 300

# Sport auto-skip settings
EMPTY_THRESHOLD = 10
SKIP_DURATION = 50

# Per-sport skip state
sport_skip_state = {
    sport: {"empty_count": 0, "skip_remaining": 0}
    for sport in PF_SPORT_LEAGUES
}

# RAM monitor state
ram_monitor_running = False


# ═══════════════════════════════════════════════════════════════
#  RAM MONITOR  (same as BetWar)
# ═══════════════════════════════════════════════════════════════

def ram_monitor_loop():
    global ram_monitor_running, last_ram_check_time, last_ram_action

    ram_monitor_running = True
    print(f"[PF] 🔄 RAM monitor started (checks every {RAM_CHECK_INTERVAL}s, restarts at {RAM_CRITICAL}%)")

    while ram_monitor_running:
        try:
            mem = psutil.virtual_memory()
            used_pct = mem.percent
            used_mb = mem.used // 1024 // 1024
            total_mb = mem.total // 1024 // 1024
            last_ram_check_time = time.time()

            print(f"[PF] 📊 RAM: {used_pct:.1f}% ({used_mb} MB / {total_mb} MB)")

            if used_pct > RAM_CRITICAL:
                last_ram_action = f"RESTARTED at {used_pct:.1f}%"
                print(f"[PF] 💀 RAM at {used_pct:.1f}% — restarting...")
                try:
                    send_telegram_message(
                        f"🔴 <b>PF RAM Critical — Auto Restart</b>\n"
                        f"RAM: <b>{used_pct:.1f}%</b> ({used_mb} MB / {total_mb} MB)\n"
                        f"PF Server restarting now."
                    )
                except Exception:
                    pass
                kill_zombie_chromes()
                os._exit(1)
            else:
                last_ram_action = f"OK at {used_pct:.1f}%"

        except Exception as e:
            print(f"[PF] ❌ RAM monitor error: {e}")
            last_ram_action = f"ERROR: {e}"

        time.sleep(RAM_CHECK_INTERVAL)


def start_ram_monitor():
    global ram_monitor_running
    if ram_monitor_running:
        return
    threading.Thread(target=ram_monitor_loop, daemon=True).start()
    print("[PF] 🚀 RAM monitor thread started")


# ═══════════════════════════════════════════════════════════════
#  FETCH + PROCESS ALL LEAGUES (batch by section)
# ═══════════════════════════════════════════════════════════════

def fetch_all_leagues(driver) -> Dict[str, Tuple[dict, float]]:
    """
    Fetch all configured PF leagues by section.
    1. Load sports page ONCE (get ViewState)
    2. For each section, POST all league checkboxes in one request
    3. Parse all games from the combined response

    Returns: {sport_name: (games_dict, duration)}
    """
    results = {}

    # Step 1: Load sports page once
    clear_sports_cache()
    load_sports_page(driver)

    # Step 2: Fetch each section (one POST per section)
    for continue_idx, league_list in PF_SECTION_GROUPS.items():
        # Filter to leagues that exist on the page and aren't being skipped
        active_leagues = []
        for league_key, league_id in league_list:
            state = sport_skip_state[league_key]
            if state["skip_remaining"] > 0:
                state["skip_remaining"] -= 1
                print(f"[PF] ⏭️ {league_key}: skipped (recheck in {state['skip_remaining']})")
                continue
            if not league_exists_on_page(league_id):
                print(f"[PF] ⚠️ {league_key} (lg_{league_id}) not on sports page — skipping")
                continue
            active_leagues.append((league_key, league_id))

        if not active_leagues:
            continue

        # POST all leagues in this section at once
        league_ids = [lid for _, lid in active_leagues]
        try:
            html, duration = fetch_section_html(driver, league_ids, continue_idx)
        except RuntimeError:
            raise  # Let AUTH_EXPIRED / SERVER_500 bubble up

        if not html:
            for league_key, _ in active_leagues:
                sport_name = league_key
                results.setdefault(sport_name, ({}, 0))
                _update_skip_state(league_key, has_games=False)
            continue

        # Parse all games from the combined HTML
        games = parse_schedule_html(html)

        # Build schemas and distribute to sport buckets
        for game in games:
            gid = game.get("game_id")
            if not gid:
                continue

            match_id = gid

            # Figure out which league_key this game belongs to based on
            # the response (all games from the same section come back together).
            # We use the first active league's sport name for the whole section.
            # For sections with mixed leagues (e.g. MLB + MLB_1H in BASEBALL),
            # all games share the section's sport name.
            # But ideally we'd identify per-league. Since the HTML groups by league
            # headers, we'll tag them all per-league-key.

            # For now: use the section's first league sport name
            # (The HTML response contains games from ALL checked leagues)

        # Better approach: parse per-league from the HTML
        # The response has card headers like "MLB - 1ST FIVE INNINGS", "MAJOR LEAGUE BASEBALL"
        games_by_league = _split_games_by_league_header(html)

        for league_key, league_id in active_leagues:
            sport_name = league_key
            league_games = games_by_league.get(league_id, [])

            schemas = {}
            for game in league_games:
                gid = game.get("game_id")
                if gid:
                    match_id = gid
                    schemas[match_id] = build_pf_schema(game, sport_name, match_id)

            # Merge into results
            if sport_name in results:
                existing, dur = results[sport_name]
                existing.update(schemas)
                results[sport_name] = (existing, max(dur, duration))
            else:
                results[sport_name] = (schemas, duration)

            # Update skip state
            _update_skip_state(league_key, has_games=bool(schemas))

            print(f"[PF] ⚡ {league_key}: {len(schemas)} games")

    return results


def _split_games_by_league_header(html):
    """
    When multiple leagues are fetched in one section, the response HTML
    contains multiple card blocks. Parse each card separately and return
    {league_id_guess: [games]}.

    If there's only one card (single league), all games go under that card.
    The form action URL contains 'lg=XXX' which tells us the league IDs.
    """
    soup = BeautifulSoup(html, "html.parser")
    all_games = {}

    # Check form action for league IDs: SplitSchedule.aspx?WT=0&lg=5,765
    form = soup.find("form", {"id": "aspnetForm"})
    league_ids_from_url = []
    if form:
        action = form.get("action", "")
        lg_match = re.search(r"lg=([0-9,]+)", action)
        if lg_match:
            league_ids_from_url = lg_match.group(1).split(",")

    # Find all card blocks (each league gets its own card)
    cards = soup.find_all("div", class_="card")

    if not cards:
        # Fallback: parse entire page as one block
        games = parse_schedule_html(html)
        # Assign to first league ID if available
        if league_ids_from_url:
            for lid in league_ids_from_url:
                all_games[lid] = games
        return all_games

    for card in cards:
        card_html = str(card)
        games = parse_schedule_html(card_html)

        if not games:
            continue

        # Try to match this card to a league ID
        # Look at the card header text
        matched_lid = None
        for lid in league_ids_from_url:
            if lid not in all_games:
                matched_lid = lid
                break

        if matched_lid:
            all_games[matched_lid] = games
        else:
            # Assign to "unknown" — will be picked up by any league in the section
            existing = all_games.get("_unknown", [])
            existing.extend(games)
            all_games["_unknown"] = existing

    # If we got league IDs from URL but some didn't get cards,
    # distribute unknown games
    if "_unknown" in all_games and league_ids_from_url:
        for lid in league_ids_from_url:
            if lid not in all_games:
                all_games[lid] = all_games["_unknown"]
                break

    return all_games


def _update_skip_state(league_key, has_games):
    """Update auto-skip state for a league."""
    state = sport_skip_state[league_key]
    if has_games:
        state["empty_count"] = 0
    else:
        state["empty_count"] += 1
        if state["empty_count"] >= EMPTY_THRESHOLD:
            state["skip_remaining"] = SKIP_DURATION
            print(f"[PF] 💤 {league_key}: empty for {EMPTY_THRESHOLD} iterations, "
                  f"skipping next {SKIP_DURATION}")


# ═══════════════════════════════════════════════════════════════
#  MAIN LOOP
# ═══════════════════════════════════════════════════════════════

def run_scraper(stop_event):
    print("[PF] 🚀 Starting PlayerFantasy line scraper")
    print(f"[PF] 📊 Monitoring: {', '.join(PF_SPORT_LEAGUES.keys())}")
    print(f"[PF] 🔄 Update interval: {ITERATION_DELAY}s\n")

    # Initialize components
    state_manager = StateManager(state_dir="pf_league_states")
    api_queue = APIQueue(
        api_url=FOURCASTERS_URL,
        username=FOURCASTERS_USERNAME,
        password=FOURCASTERS_PASSWORD,
        timeout=3,
    )
    api_queue.load_queue_from_file(filepath="pf_failed_queue.json")

    # Initial login — suppress per-login Telegram so we can send a richer
    # "Scraper STARTED" message only after we know the browser is live.
    driver = create_pf_driver(notify_login=False)

    try:
        from scheduler import START_HOUR, STOP_HOUR, _now_central
        now_str = _now_central().strftime("%Y-%m-%d %H:%M %Z")
        send_telegram_message(
            f"🟢 <b>Scraper STARTED (PF)</b>\n"
            f"🕘 Time: {now_str}\n"
            f"Active hours: {START_HOUR:02d}:00–{STOP_HOUR:02d}:00 Central.\n"
            f"Browser logged in. Scraping lines now."
        )
    except Exception as _telegram_err:
        print(f"[PF] ⚠️ Start Telegram failed: {_telegram_err}")

    iteration = 0
    consecutive_errors = 0
    server_500_count = 0
    MAX_CONSECUTIVE_ERRORS = 2
    MAX_SERVER_500_ERRORS = 2

    try:
        while not stop_event.is_set():
            iteration += 1
            iteration_start = time.time()

            print(f"\n{'=' * 60}")
            print(f"[PF] 📍 Iteration #{iteration} - {datetime.now().strftime('%H:%M:%S')}")
            if consecutive_errors > 0 or server_500_count > 0:
                print(f"[PF] ⚠️ Errors: {consecutive_errors} consecutive, {server_500_count} server 500")
            print(f"{'=' * 60}")

            try:
                # Fetch all leagues
                sport_results = fetch_all_leagues(driver)

                total_sent = 0
                total_changes = 0

                # Process each sport
                for sport_name, (current_games, fetch_duration) in sport_results.items():
                    if not current_games:
                        print(f"[PF] ⚠️ {sport_name}: No games")
                        continue

                    # Detect changes
                    games_to_send, new_ids, removed_ids = state_manager.detect_changes(
                        sport_name, current_games
                    )

                    change_summary = state_manager.get_change_summary(
                        games_to_send, new_ids, removed_ids
                    )

                    print(f"[PF] 🔍 {sport_name}: {len(current_games)} total, {change_summary}")

                    # Send updates
                    if games_to_send:
                        send_stats = api_queue.send_batch(games_to_send, max_workers=API_WORKERS)
                        total_sent += send_stats["sent"]
                        total_changes += len(games_to_send)

                        if send_stats["failed"] > 0:
                            print(f"[PF] ⚠️ {sport_name}: {send_stats['failed']} failed to send")

                    # Save state
                    state_manager.save_current_state(sport_name, current_games)

                # Retry failed items periodically
                if api_queue.get_queue_size() > 0 and iteration % 5 == 0:
                    retry_stats = api_queue.retry_failed()
                    if retry_stats["sent"] > 0:
                        print(f"[PF] 🔄 Retry: {retry_stats['sent']} recovered")

                # Reset error counters
                consecutive_errors = 0
                server_500_count = 0

                # Summary
                iteration_duration = time.time() - iteration_start
                print(f"\n[PF] 📊 Summary: {total_sent} API calls, {total_changes} changes")
                print(f"[PF] ⏱️ Iteration time: {iteration_duration:.2f}s")

                if api_queue.get_queue_size() > 0:
                    print(f"[PF] 📦 Queue: {api_queue.get_queue_size()} items waiting")

                sleep_time = max(0, ITERATION_DELAY - iteration_duration)
                if sleep_time > 0:
                    time.sleep(sleep_time)

            except RuntimeError as e:
                err = str(e)
                consecutive_errors += 1

                if "AUTH_EXPIRED" in err or "FETCH_ERROR" in err:
                    print(f"[PF] 🔒 Session expired (error #{consecutive_errors}) — restarting browser...")
                    send_telegram_message("🔄 <b>Relogin TRIGGERED (PF)</b>\nSession expired — restarting browser session...")
                    try:
                        driver.quit()
                    except Exception:
                        pass

                    wait_time = min(consecutive_errors * 5, 30)
                    print(f"[PF] ⏳ Waiting {wait_time}s before restart...")
                    time.sleep(wait_time)

                    try:
                        driver = create_pf_driver(notify_login=False)
                        send_telegram_message("✅ <b>Relogin SUCCESS (PF)</b>\nBrowser session restored.")
                    except Exception as relogin_err:
                        send_telegram_message(f"❌ <b>Relogin FAILED (PF)</b>\n{str(relogin_err)[:300]}")
                        raise
                    server_500_count = 0

                elif "SERVER_500" in err:
                    server_500_count += 1
                    print(f"[PF] ⚠️ Server 500 error (#{server_500_count})")

                    if server_500_count >= MAX_SERVER_500_ERRORS:
                        print(f"[PF] 🔄 Too many 500 errors — restarting browser...")
                        try:
                            driver.quit()
                        except Exception:
                            pass
                        time.sleep(3)
                        driver = create_pf_driver()
                        server_500_count = 0
                        consecutive_errors = 0
                    else:
                        time.sleep(2)

                else:
                    raise

                if consecutive_errors >= MAX_CONSECUTIVE_ERRORS:
                    print(f"[PF] ⚠️ Too many consecutive errors. Taking longer break...")
                    time.sleep(5)
                    consecutive_errors = 0

            except Exception as e:
                consecutive_errors += 1
                print(f"[PF] ⚠️ Loop error (#{consecutive_errors}): {str(e)[:200]}")

                if consecutive_errors >= MAX_CONSECUTIVE_ERRORS:
                    print("[PF] 🔄 Too many errors — full restart...")
                    try:
                        driver.quit()
                    except Exception:
                        pass
                    time.sleep(3)
                    driver = create_pf_driver()
                    consecutive_errors = 0
                else:
                    time.sleep(2)

    except KeyboardInterrupt:
        print("\n[PF] 🛑 Stopped by user")

    finally:
        print("\n[PF] 🧹 Cleanup...")
        if api_queue.get_queue_size() > 0:
            api_queue.save_queue_to_file(filepath="pf_failed_queue.json")
        try:
            driver.quit()
        except Exception:
            pass
        print("[PF] ✅ Shutdown complete")


if __name__ == "__main__":
    from scheduler import start_scheduler
    start_scheduler()
    # Keep main thread alive while scheduler/scraper run as daemon threads
    threading.Event().wait()