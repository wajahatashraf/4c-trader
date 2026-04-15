# monitors.py
# ─────────────────────────────────────────────────────────────
# Background RAM monitor thread
# (Health check removed — see scraper.py for background work)
# ─────────────────────────────────────────────────────────────

import os
import threading
import time

import psutil

from config import RAM_CHECK_INTERVAL, RAM_CRITICAL
from session import kill_zombie_chromes
from telegram import send_telegram_message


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
                        f"🔴 <b>RAM Critical — Auto Restart </b>\n"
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
