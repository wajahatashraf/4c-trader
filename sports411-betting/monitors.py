# monitors.py
# ─────────────────────────────────────────────────────────────
# Background health check + RAM monitor threads
# ─────────────────────────────────────────────────────────────

import json
import os
import threading
import time

import psutil

from browser import timed_call_api
from config import HEALTH_CHECK_INTERVAL, RAM_CHECK_INTERVAL, RAM_CRITICAL, SPORT_VALUES, SCHEDULE_URL
from session import lock, _safe_relogin, kill_zombie_chromes
from telegram import send_telegram_message


# ═══════════════════════════════════════════════════════════════
#  HEALTH CHECK
# ═══════════════════════════════════════════════════════════════

health_check_running = False
last_health_check_time = None
last_health_check_status = None


def session_health_check_loop():
    global health_check_running, last_health_check_time, last_health_check_status
    import session  # read current state

    health_check_running = True
    consecutive_failures = 0
    print("🔄 Background session health check started")
    time.sleep(15)

    while health_check_running:
        needs_relogin = False
        relogin_reason = ""

        try:
            if session.relogin_in_progress or session.bet_in_progress:
                time.sleep(HEALTH_CHECK_INTERVAL)
                continue

            with lock:
                if session.driver is None:
                    needs_relogin = True
                    relogin_reason = "no driver"
                else:
                    try:
                        # Health check: fetch NBA schedule to verify session is alive
                        payload = {
                            "o": {
                                "BORequestData": {
                                    "BOParameters": {
                                        "BORt": {},
                                        "LeaguesIdList": SPORT_VALUES["NBA"],
                                        "LanguageId": "0",
                                        "LineStyle": "E",
                                        "LinkDeriv": "true",
                                        "ScheduleType": "american"
                                    }
                                }
                            }
                        }
                        _, resp, duration = timed_call_api(session.driver, SCHEDULE_URL, payload)

                        # Validate response is a proper schedule response
                        data = json.loads(resp)
                        if "Schedule" not in data:
                            raise RuntimeError("AUTH_EXPIRED: unexpected response format")

                        last_health_check_time = time.time()
                        last_health_check_status = "OK"
                        consecutive_failures = 0
                        print(f"✅ Health check OK ({duration:.2f}s) - Session alive")

                    except RuntimeError as e:
                        err = str(e)
                        consecutive_failures += 1
                        last_health_check_status = f"ERROR: {err}"

                        if "SERVER_500" in err:
                            if consecutive_failures >= 2:
                                needs_relogin = True
                                relogin_reason = err
                            else:
                                print(f"⚠️ Health check SERVER_500 (attempt {consecutive_failures}) — will retry before relogin")
                        elif "AUTH_EXPIRED" in err or "CONNECTION_ERROR" in err:
                            needs_relogin = True
                            relogin_reason = err
                        else:
                            print(f"⚠️ Health check error: {err}")

                    except Exception as e:
                        consecutive_failures += 1
                        last_health_check_status = f"EXCEPTION: {e}"
                        needs_relogin = True
                        relogin_reason = str(e)

            if needs_relogin and not session.relogin_in_progress:
                print(f"⚠️ Health check failed: {relogin_reason} → Proactive relogin")
                try:
                    _safe_relogin()
                    consecutive_failures = 0
                    last_health_check_status = "RECOVERED"
                    print("✅ Proactive relogin successful - Session refreshed")
                    time.sleep(5)
                except Exception as relogin_error:
                    print(f"❌ Proactive relogin failed: {relogin_error}")
                    last_health_check_status = f"RELOGIN_FAILED: {relogin_error}"

        except Exception as e:
            print(f"❌ Health check loop error: {e}")
            last_health_check_status = f"LOOP_ERROR: {e}"

        time.sleep(HEALTH_CHECK_INTERVAL)


def start_health_check():
    global health_check_running
    if health_check_running:
        print("⚠️ Health check already running")
        return
    threading.Thread(target=session_health_check_loop, daemon=True).start()
    print("🚀 Background health check thread started")


def stop_health_check():
    global health_check_running
    health_check_running = False
    print("🛑 Background health check stopped")


# ═══════════════════════════════════════════════════════════════
#  RAM MONITOR
# ═══════════════════════════════════════════════════════════════

ram_monitor_running = False
last_ram_check_time = None
last_ram_action = None


def ram_monitor_loop():
    global ram_monitor_running, last_ram_check_time, last_ram_action
    import session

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
                        f"🔴 <b>RAM Critical — Auto Restart (Sports411)</b>\n"
                        f"RAM: <b>{used_pct:.1f}%</b> ({used_mb} MB / {total_mb} MB)\n"
                        f"Server is restarting now. Will be back in ~30s."
                    )
                except Exception:
                    pass

                try:
                    if session.driver is not None:
                        session.driver.quit()
                except Exception:
                    pass

                kill_zombie_chromes()
                os._exit(1)
            else:
                last_ram_action = f"OK at {used_pct:.1f}%"

        except Exception as e:
            print(f"❌ RAM monitor error: {e}")
            last_ram_action = f"ERROR: {e}"

        time.sleep(RAM_CHECK_INTERVAL)


def start_ram_monitor():
    global ram_monitor_running
    if ram_monitor_running:
        print("⚠️ RAM monitor already running")
        return
    threading.Thread(target=ram_monitor_loop, daemon=True).start()
    print("🚀 RAM monitor thread started")