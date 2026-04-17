# session.py
# ─────────────────────────────────────────────────────────────
# Driver lifecycle management, relogin, shared state
# for PlayerFantasy bet placement
# ─────────────────────────────────────────────────────────────

import threading
import time

from browser import create_pf_driver, kill_zombie_chromes
from telegram import send_telegram_message


# ═══════════════════════════════════════════════════════════════
#  SHARED STATE  (imported by other modules)
# ═══════════════════════════════════════════════════════════════

driver = None
lock = threading.Lock()
relogin_lock = threading.Lock()
relogin_in_progress = False
bet_in_progress = False
already_processed_txids = []


# ═══════════════════════════════════════════════════════════════
#  DRIVER LIFECYCLE
# ═══════════════════════════════════════════════════════════════

def create_new_driver(notify_login=False):
    """Quit old driver, kill zombies, create fresh driver."""
    global driver

    if driver is not None:
        try:
            driver.quit()
        except Exception:
            pass
        driver = None

    kill_zombie_chromes()
    driver = create_pf_driver(headless=True, max_retries=10)
    print("[PF] ✅ Logged in successfully — browser driver is live")
    if notify_login:
        send_telegram_message("✅ <b>Login SUCCESS (PF)</b>\nBrowser session is live.")


def _safe_relogin(dead_driver=None):
    """Thread-safe relogin — skips if another thread already refreshed."""
    global relogin_in_progress
    with relogin_lock:
        if dead_driver is not None and driver is not dead_driver:
            print("[AM] ⏭️ Relogin skipped — another thread already refreshed the session")
            return
        relogin_in_progress = True
        try:
            send_telegram_message("🔄 <b>Relogin TRIGGERED (PF)</b>\nRestarting browser session...")
            create_new_driver()
            send_telegram_message("✅ <b>Relogin SUCCESS (PF)</b>\nBrowser session restored.")

        except Exception as e:
            send_telegram_message(f"❌ <b>Relogin FAILED (PF)</b>\n{str(e)[:300]}")
            raise
        finally:
            relogin_in_progress = False


def relogin():
    """Quit the current driver and create a fresh logged-in driver."""
    global driver
    print("[PF] 🔄 Relogin triggered — closing old driver and starting fresh")
    dead_driver = driver
    _safe_relogin(dead_driver=dead_driver)
