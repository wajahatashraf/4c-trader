# scheduler.py
# ─────────────────────────────────────────────────────────────
# Daily schedule: start at 09:00 Central, stop at 01:00 Central (next day)
# Sends Telegram notifications on start and stop.
# ─────────────────────────────────────────────────────────────

import threading
import time
from datetime import datetime

import pytz

from telegram import send_telegram_message

CENTRAL = pytz.timezone("America/Chicago")

START_HOUR = 9   # 09:00 Central
STOP_HOUR  = 1   # 01:00 Central next day (active window wraps midnight; 16h total)

_scheduler_thread = None
_scheduler_running = False


# ═══════════════════════════════════════════════════════════════
#  HELPERS
# ═══════════════════════════════════════════════════════════════

def _now_central():
    return datetime.now(CENTRAL)


def _is_active_hours():
    """Return True if the current Central time is within [START_HOUR, STOP_HOUR).

    Handles the wrap-past-midnight case (e.g. 09:00–01:00) by treating the
    window as the union of [START_HOUR, 24) and [0, STOP_HOUR) when
    STOP_HOUR <= START_HOUR.
    """
    h = _now_central().hour
    if STOP_HOUR > START_HOUR:
        return START_HOUR <= h < STOP_HOUR
    return h >= START_HOUR or h < STOP_HOUR


def _seconds_until(target_hour):
    """Seconds from now until the next occurrence of target_hour:00 Central."""
    now = _now_central()
    target = now.replace(hour=target_hour, minute=0, second=0, microsecond=0)
    if target <= now:
        # already passed today → roll to tomorrow
        from datetime import timedelta
        target += timedelta(days=1)
    return (target - now).total_seconds()


# ═══════════════════════════════════════════════════════════════
#  ACTIONS
# ═══════════════════════════════════════════════════════════════

def _do_start():
    """Start the driver and health-check monitors."""
    import session
    from session import create_new_driver
    from monitors import start_health_check, start_ram_monitor

    print("⏰ Scheduler: start time reached — launching driver...")
    try:
        create_new_driver()
        start_health_check()
        start_ram_monitor()
        now_str = _now_central().strftime("%Y-%m-%d %H:%M %Z")
        send_telegram_message(
            f"✅ <b>Server STARTED (Betwar)</b>\n"
            f"🕘 Time: {now_str}\n"
            f"Ready to accept bets."
        )
        print("✅ Scheduler: server started and Telegram notified.")
    except Exception as e:
        print(f"❌ Scheduler: _do_start error: {e}")
        send_telegram_message(f"❌ <b>Server START FAILED (Betwar)</b>\n{str(e)[:300]}")


def _do_stop():
    """Stop monitors, close driver, send Telegram notification."""
    import session
    from monitors import stop_health_check

    print("⏰ Scheduler: stop time reached — shutting down...")
    try:
        stop_health_check()

        if session.driver is not None:
            try:
                session.driver.quit()
                print("🛑 Driver closed by scheduler.")
            except Exception as e:
                print(f"⚠️ Error closing driver: {e}")
            session.driver = None
            session.current_token = None

        now_str = _now_central().strftime("%Y-%m-%d %H:%M %Z")
        send_telegram_message(
            f"🛑 <b>Server STOPPED (Betwar)</b>\n"
            f"🕒 Time: {now_str}\n"
            f"No bets will be accepted until 9:00 AM Central."
        )
        print("🛑 Scheduler: server stopped and Telegram notified.")
    except Exception as e:
        print(f"❌ Scheduler: _do_stop error: {e}")
        send_telegram_message(f"❌ <b>Server STOP FAILED (Betwar)</b>\n{str(e)[:300]}")


# ═══════════════════════════════════════════════════════════════
#  SCHEDULER LOOP
# ═══════════════════════════════════════════════════════════════

def _scheduler_loop():
    global _scheduler_running

    print(f"📅 Scheduler started — active hours: {START_HOUR:02d}:00–{STOP_HOUR:02d}:00 Central")

    # On boot: if we are already within active hours, start immediately
    if _is_active_hours():
        print("📅 Scheduler: currently within active hours — starting now.")
        _do_start()

    while _scheduler_running:
        now_h = _now_central().hour

        if _is_active_hours():
            # Currently active → wait until STOP_HOUR
            secs = _seconds_until(STOP_HOUR)
            print(f"📅 Scheduler: active. Stop in {secs/3600:.2f}h (at {STOP_HOUR}:00 Central)")
            # Sleep in small increments so we can break early if stopped
            _interruptible_sleep(secs)
            if not _scheduler_running:
                break
            _do_stop()
        else:
            # Currently inactive → wait until START_HOUR
            secs = _seconds_until(START_HOUR)
            print(f"📅 Scheduler: inactive. Start in {secs/3600:.2f}h (at {START_HOUR}:00 Central)")
            _interruptible_sleep(secs)
            if not _scheduler_running:
                break
            _do_start()

    print("📅 Scheduler loop exited.")


def _interruptible_sleep(total_seconds):
    """Sleep total_seconds but wake every 30s to check _scheduler_running."""
    global _scheduler_running
    elapsed = 0
    chunk = 30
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
    _scheduler_thread = threading.Thread(target=_scheduler_loop, daemon=True, name="scheduler")
    _scheduler_thread.start()
    print("🚀 Scheduler thread started.")


def stop_scheduler():
    global _scheduler_running
    _scheduler_running = False
    print("🛑 Scheduler stop requested.")
