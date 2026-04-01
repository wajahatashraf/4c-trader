# session.py
# ─────────────────────────────────────────────────────────────
# Driver lifecycle management, relogin, zombie cleanup, shared state
# ─────────────────────────────────────────────────────────────

import subprocess
import threading
import time

from browser import create_driver


# ═══════════════════════════════════════════════════════════════
#  SHARED STATE  (imported by other modules)
# ═══════════════════════════════════════════════════════════════

driver = None
current_token = None
lock = threading.Lock()
relogin_lock = threading.Lock()
relogin_in_progress = False
bet_in_progress = False
already_processed_txids = []


# ═══════════════════════════════════════════════════════════════
#  ZOMBIE CLEANUP
# ═══════════════════════════════════════════════════════════════

def kill_zombie_chromes():
    """Force-kill leftover Chrome processes not cleaned up by driver.quit()."""
    try:
        result = subprocess.run(["pkill", "-f", "chrome"], capture_output=True)
        if result.returncode == 0:
            print("🔪 Killed leftover Chrome processes")
        time.sleep(1)
    except Exception as e:
        print(f"⚠️ pkill chrome failed: {e}")


# ═══════════════════════════════════════════════════════════════
#  DRIVER LIFECYCLE
# ═══════════════════════════════════════════════════════════════

def create_new_driver():
    """Quit old driver, kill zombies, create fresh driver."""
    global driver, current_token

    if driver is not None:
        try:
            driver.quit()
        except Exception:
            pass
        driver = None

    kill_zombie_chromes()
    driver = create_driver(headless=True, max_retries=10)
    print("✅ Logged in successfully — browser driver is live")


def _safe_relogin(dead_driver=None):
    """Thread-safe relogin — skips if another thread already refreshed."""
    global relogin_in_progress
    with relogin_lock:
        if dead_driver is not None and driver is not dead_driver:
            print("⏭️ Relogin skipped — another thread already refreshed the session")
            return
        relogin_in_progress = True
        try:
            create_new_driver()
        finally:
            relogin_in_progress = False


def relogin():
    """Quit the current driver and create a fresh logged-in driver."""
    global driver, current_token
    print("🔄 Relogin triggered — closing old driver and starting fresh")
    current_token = None
    dead_driver = driver
    _safe_relogin(dead_driver=dead_driver)
