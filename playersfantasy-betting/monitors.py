# monitors.py
# ─────────────────────────────────────────────────────────────
# Background health check + RAM monitor threads
# for PlayerFantasy bet placement
# ─────────────────────────────────────────────────────────────

import os
import threading
import time

import psutil

from browser import navigate_to_sports_page, kill_zombie_chromes
from config import HEALTH_CHECK_INTERVAL, RAM_CHECK_INTERVAL, RAM_CRITICAL
from session import lock, _safe_relogin
from telegram import send_telegram_message


# ═══════════════════════════════════════════════════════════════
#  HEALTH CHECK
# ═══════════════════════════════════════════════════════════════

health_check_running = False
last_health_check_time = None
last_health_check_status = None


def session_health_check_loop():
    global health_check_running, last_health_check_time, last_health_check_status
    import session

    health_check_running = True
    consecutive_failures = 0
    print("[PF] 🔄 Background session health check started")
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
                        # Health check = load sports page
                        html = navigate_to_sports_page(session.driver)

                        # Verify we got a valid page (has league checkboxes)
                        if "lg_" in html:
                            last_health_check_time = time.time()
                            last_health_check_status = "OK"
                            consecutive_failures = 0
                            print(f"[PF] ✅ Health check OK - Session alive")
                        else:
                            raise RuntimeError("AUTH_EXPIRED: no league checkboxes on page")

                    except RuntimeError as e:
                        err = str(e)
                        consecutive_failures += 1
                        last_health_check_status = f"ERROR: {err}"

                        if "SERVER_500" in err:
                            if consecutive_failures >= 2:
                                needs_relogin = True
                                relogin_reason = err
                            else:
                                print(f"[PF] ⚠️ Health check SERVER_500 (attempt {consecutive_failures})")
                        elif "AUTH_EXPIRED" in err:
                            needs_relogin = True
                            relogin_reason = err
                        else:
                            print(f"[PF] ⚠️ Health check error: {err}")

                    except Exception as e:
                        consecutive_failures += 1
                        last_health_check_status = f"EXCEPTION: {e}"
                        needs_relogin = True
                        relogin_reason = str(e)

            if needs_relogin and not session.relogin_in_progress:
                print(f"[PF] ⚠️ Health check failed: {relogin_reason} → Proactive relogin")
                try:
                    _safe_relogin()
                    consecutive_failures = 0
                    last_health_check_status = "RECOVERED"
                    print("[PF] ✅ Proactive relogin successful")
                    time.sleep(5)
                except Exception as relogin_error:
                    print(f"[PF] ❌ Proactive relogin failed: {relogin_error}")
                    last_health_check_status = f"RELOGIN_FAILED: {relogin_error}"

        except Exception as e:
            print(f"[PF] ❌ Health check loop error: {e}")
            last_health_check_status = f"LOOP_ERROR: {e}"

        time.sleep(HEALTH_CHECK_INTERVAL)


def start_health_check():
    global health_check_running
    if health_check_running:
        print("[PF] ⚠️ Health check already running")
        return
    threading.Thread(target=session_health_check_loop, daemon=True).start()
    print("[PF] 🚀 Background health check thread started")


def stop_health_check():
    global health_check_running
    health_check_running = False
    print("[PF] 🛑 Background health check stopped")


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
    print(f"[PF] 🔄 RAM monitor started (checks every {RAM_CHECK_INTERVAL}s, restarts at {RAM_CRITICAL}%)")

    while ram_monitor_running:
        try:
            mem = psutil.virtual_memory()
            used_pct = mem.percent
            used_mb = mem.used // 1024 // 1024
            total_mb = mem.total // 1024 // 1024
            last_ram_check_time = time.time()

            print(f"[PF] 📊 RAM check: {used_pct:.1f}% used ({used_mb} MB / {total_mb} MB)")

            if used_pct > RAM_CRITICAL:
                last_ram_action = f"RESTARTED at {used_pct:.1f}%"
                print(f"[PF] 💀 RAM at {used_pct:.1f}% — restarting...")
                try:
                    send_telegram_message(
                        f"🔴 <b>PF Bet Placer RAM Critical — Auto Restart</b>\n"
                        f"RAM: <b>{used_pct:.1f}%</b> ({used_mb} MB / {total_mb} MB)\n"
                        f"Server is restarting now."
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
            print(f"[PF] ❌ RAM monitor error: {e}")
            last_ram_action = f"ERROR: {e}"

        time.sleep(RAM_CHECK_INTERVAL)


def start_ram_monitor():
    global ram_monitor_running
    if ram_monitor_running:
        print("[PF] ⚠️ RAM monitor already running")
        return
    threading.Thread(target=ram_monitor_loop, daemon=True).start()
    print("[PF] 🚀 RAM monitor thread started")
