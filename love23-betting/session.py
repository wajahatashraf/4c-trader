# session.py
# ─────────────────────────────────────────────────────────────
# Love23API client lifecycle, relogin, shared state
# ─────────────────────────────────────────────────────────────

import threading
import time
from datetime import datetime, timezone, timedelta

from client import Love23API
from config import (
    USERNAME, PASSWORD,
    update_tennis_in_league_configs, TENNIS_REFRESH_HOUR, TENNIS_REFRESH_MINUTE,
    update_ncaaf_in_league_configs, NCAAF_REDISCOVER_S,
)

# Central Time as fixed UTC-6 offset.
# (CDT is UTC-5 in summer — ±1 hour doesn't matter for an 8:30 AM daily check)
CT = timezone(timedelta(hours=-5))


# ═══════════════════════════════════════════════════════════════
#  SHARED STATE
# ═══════════════════════════════════════════════════════════════

api = None               # Love23API client instance
lock = threading.Lock()
relogin_lock = threading.Lock()
relogin_in_progress = False
bet_in_progress = False
already_processed_txids = []

# Tennis league refresh tracking
tennis_refresh_date = None  # date object of last tennis discovery

# NCAAF league refresh tracking (monotonic timestamp of the next attempt)
ncaaf_next_discovery = 0.0


# ═══════════════════════════════════════════════════════════════
#  CLIENT LIFECYCLE
# ═══════════════════════════════════════════════════════════════

def create_api_client():
    """Create and login a Love23API client, then discover tennis leagues."""
    print(datetime.now(CT))

    global api, tennis_refresh_date
    if api is not None:
        try:
            api.logout()
        except Exception:
            pass
        api = None

    api = Love23API(username=USERNAME, password=PASSWORD)
    api.login()
    print("✅ Logged in — API client is live (Love23)")

    # Discover tennis leagues on startup
    update_tennis_in_league_configs(api)
    tennis_refresh_date = datetime.now(CT).date()

    # Look for extra NCAAF boards on startup; the health check repeats every 6h
    refresh_ncaaf_now()


def should_refresh_tennis() -> bool:
    """Returns True if it's past 8:30 AM CT today and we haven't refreshed today."""
    global tennis_refresh_date
    now_ct = datetime.now(CT)
    today = now_ct.date()

    if tennis_refresh_date == today:
        return False

    if now_ct.hour > TENNIS_REFRESH_HOUR or (
        now_ct.hour == TENNIS_REFRESH_HOUR and now_ct.minute >= TENNIS_REFRESH_MINUTE
    ):
        return True
    return False


def refresh_tennis_if_needed():
    """Check and run daily tennis league refresh."""
    global tennis_refresh_date
    if not should_refresh_tennis():
        return
    if api is None:
        return

    print("🎾 Daily tennis refresh (8:30 AM CT)...")
    update_tennis_in_league_configs(api)
    tennis_refresh_date = datetime.now(CT).date()
    print("🎾 Tennis leagues refreshed")


def refresh_ncaaf_now():
    """Run NCAAF board discovery and schedule the next pass."""
    global ncaaf_next_discovery
    added = update_ncaaf_in_league_configs(api)
    ncaaf_next_discovery = time.monotonic() + NCAAF_REDISCOVER_S
    return added


def refresh_ncaaf_if_needed():
    """Called from the health check: rediscover when due."""
    if api is None or time.monotonic() < ncaaf_next_discovery:
        return
    print("🏈 NCAAF league refresh...")
    refresh_ncaaf_now()


def _safe_relogin(dead_api=None):
    """Thread-safe relogin — skips if another thread already refreshed."""
    global relogin_in_progress
    with relogin_lock:
        if dead_api is not None and api is not dead_api:
            print("⏭️ Relogin skipped — another thread already refreshed")
            return
        relogin_in_progress = True
        try:
            create_api_client()
        finally:
            relogin_in_progress = False


def relogin():
    """Trigger a relogin from any module."""
    global api
    print("🔄 Relogin triggered (Love23)")
    dead = api
    _safe_relogin(dead_api=dead)