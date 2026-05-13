# scheduler.py
# ─────────────────────────────────────────────────────────────
# Daily schedule: start at 09:00 Central, stop at 23:00 Central
# Sends Telegram notifications on start and stop.
# ─────────────────────────────────────────────────────────────

import threading
import time
from datetime import datetime, timedelta

import pytz

from helper import send_telegram_message

CENTRAL = pytz.timezone("America/Chicago")

START_HOUR = 9   # 09:00 Central
STOP_HOUR  = 23  # 23:00 Central

_scheduler_thread  = None
_scheduler_running = False
_scraper_stop_event = None
_scraper_thread    = None


# ═══════════════════════════════════════════════════════════════
#  HELPERS
# ═══════════════════════════════════════════════════════════════

def _now_central():
    return datetime.now(CENTRAL)


def _is_active_hours():
    h = _now_central().hour
    return START_HOUR <= h < STOP_HOUR


def _seconds_until(target_hour):
    now    = _now_central()
    target = now.replace(hour=target_hour, minute=0, second=0, microsecond=0)
    if target <= now:
        target += timedelta(days=1)
    return (target - now).total_seconds()


# ═══════════════════════════════════════════════════════════════
#  ACTIONS
# ═══════════════════════════════════════════════════════════════

def _scraper_thread_target(run_scraper, stop_event):
    """
    Wrapper around run_scraper that converts any unhandled startup/runtime
    crash into a single Telegram notification — instead of relying on the
    process to die and restart, which spams the channel.
    """
    try:
        run_scraper(stop_event)
        print("📅 Scheduler: scraper exited cleanly.")
    except Exception as e:
        print(f"❌ Scheduler: scraper crashed: {e}")
        try:
            send_telegram_message(
                f"❌ <b>Scraper FAILED TO START (PF)</b>\n"
                f"{type(e).__name__}: {str(e)[:300]}\n"
                f"Will retry at next scheduled start ({START_HOUR:02d}:00 Central)."
            )
        except Exception:
            pass


def _do_start():
    global _scraper_stop_event, _scraper_thread
    from main import run_scraper, start_ram_monitor

    print("⏰ Scheduler: start time reached — launching scraper...")
    _scraper_stop_event = threading.Event()
    try:
        start_ram_monitor()
        _scraper_thread = threading.Thread(
            target=_scraper_thread_target,
            args=(run_scraper, _scraper_stop_event),
            daemon=True,
            name="pf-scraper",
        )
        _scraper_thread.start()
        print(
            "✅ Scheduler: scraper thread started. "
            "Telegram will fire from run_scraper after a successful login."
        )
    except Exception as e:
        print(f"❌ Scheduler: _do_start error: {e}")
        send_telegram_message(f"❌ <b>Scraper START FAILED (PF)</b>\n{str(e)[:300]}")


def _do_stop():
    global _scraper_stop_event

    print("⏰ Scheduler: stop time reached — signaling scraper to stop...")
    try:
        if _scraper_stop_event is not None:
            _scraper_stop_event.set()
        now_str = _now_central().strftime("%Y-%m-%d %H:%M %Z")
        send_telegram_message(
            f"🛑 <b>Scraper STOPPED (PF)</b>\n"
            f"🕒 Time: {now_str}\n"
            f"No scraping until {START_HOUR:02d}:00 Central."
        )
        print("🛑 Scheduler: scraper stop signaled.")
    except Exception as e:
        print(f"❌ Scheduler: _do_stop error: {e}")
        send_telegram_message(f"❌ <b>Scraper STOP FAILED (PF)</b>\n{str(e)[:300]}")


# ═══════════════════════════════════════════════════════════════
#  SCHEDULER LOOP
# ═══════════════════════════════════════════════════════════════

def _scheduler_loop():
    global _scheduler_running

    print(f"📅 PF Scheduler started — active hours: {START_HOUR:02d}:00–{STOP_HOUR:02d}:00 Central")

    # On boot: if already within active hours, start immediately
    if _is_active_hours():
        print("📅 Scheduler: currently within active hours — starting now.")
        _do_start()

    while _scheduler_running:
        if _is_active_hours():
            secs = _seconds_until(STOP_HOUR)
            print(f"📅 Scheduler: active. Stop in {secs/3600:.2f}h (at {STOP_HOUR}:00 Central)")
            _interruptible_sleep(secs)
            if not _scheduler_running:
                break
            _do_stop()
        else:
            secs = _seconds_until(START_HOUR)
            print(f"📅 Scheduler: inactive. Start in {secs/3600:.2f}h (at {START_HOUR}:00 Central)")
            _interruptible_sleep(secs)
            if not _scheduler_running:
                break
            _do_start()

    print("📅 Scheduler loop exited.")


def _interruptible_sleep(total_seconds):
    global _scheduler_running
    elapsed = 0
    chunk   = 30
    while elapsed < total_seconds and _scheduler_running:
        sleep_for = min(chunk, total_seconds - elapsed)
        time.sleep(sleep_for)
        elapsed += sleep_for


# ═══════════════════════════════════════════════════════════════
#  PUBLIC API
# ═══════════════════════════════════════════════════════════════

def start_scheduler():
    global _scheduler_thread, _scheduler_running
    if _scheduler_running:
        print("⚠️ Scheduler already running.")
        return
    _scheduler_running = True
    _scheduler_thread  = threading.Thread(
        target=_scheduler_loop, daemon=True, name="pf-scheduler"
    )
    _scheduler_thread.start()
    print("🚀 PF Scheduler thread started.")


def stop_scheduler():
    global _scheduler_running
    _scheduler_running = False
    if _scraper_stop_event is not None:
        _scraper_stop_event.set()
    print("🛑 Scheduler stop requested.")
    now_str = _now_central().strftime("%Y-%m-%d %H:%M %Z")
    send_telegram_message(
        f"⚪ <b>Scheduler STOPPED (PF)</b>\n"
        f"🕒 Time: {now_str}"
    )
