# client.py
"""
Auto-refreshing API client for api.love23.bet.
Handles login, token refresh, and all API calls.
"""

import os
import requests
import json
import time
import threading


# Hard ceiling on outbound calls to api.love23.bet. The scraper loop is paced at
# ITERATION_DELAY, but a single iteration can fire a schedule call and one or more
# compile calls back-to-back, so pacing the loop alone does not bound the request
# rate. This does.
MAX_REQUESTS_PER_SECOND = float(os.getenv("LOVE23_MAX_RPS", "2"))


class _RateLimiter:
    """Thread-safe pacer: hands out evenly-spaced slots, no bursting."""

    def __init__(self, rate_per_second: float):
        self.min_interval = 1.0 / rate_per_second if rate_per_second > 0 else 0.0
        self._lock = threading.Lock()
        self._next_slot = 0.0

    def acquire(self):
        """Block until this caller's slot comes up."""
        if self.min_interval <= 0:
            return

        with self._lock:
            slot = max(time.monotonic(), self._next_slot)
            self._next_slot = slot + self.min_interval

        wait = slot - time.monotonic()
        if wait > 0:
            time.sleep(wait)


class Love23API:
    """
    Auto-refreshing client for api.love23.bet.

    - Access token refreshes automatically before expiry.
    - Refresh tokens are single-use (rotated each call).
    - Falls back to full re-login if refresh fails.
    - All data calls are rate-limited to MAX_REQUESTS_PER_SECOND.
    """

    BASE_URL = "https://api.love23.bet"
    REFRESH_BUFFER_SECONDS = 300  # Refresh 5 min before expiry

    def __init__(self, username: str, password: str):
        self.username = username
        self.password = password
        self.access_token = None
        self.refresh_token = None
        self.player_id = None
        self.user_name = None
        self.expires_at = 0
        self.refresh_expires_at = 0
        self._refresh_timer = None
        self._lock = threading.Lock()
        self._limiter = _RateLimiter(MAX_REQUESTS_PER_SECOND)

    # ── AUTH ──────────────────────────────────────────────

    def login(self):
        """Authenticate and start the auto-refresh loop."""
        print("[AUTH] Logging in...")
        resp = requests.post(f"{self.BASE_URL}/v1/auth/login", json={
            "username": self.username,
            "password": self.password
        }, headers={"Content-Type": "application/json", "Accept": "application/json"}, timeout=15)

        if resp.status_code != 200:
            raise Exception(f"Login failed ({resp.status_code}): {resp.text}")

        self._store_tokens(resp.json())
        print(f"[AUTH] Logged in as {self.user_name} (player_id: {self.player_id})")
        self._schedule_refresh()

    def _refresh(self):
        """Exchange the refresh token for a new access token."""
        with self._lock:
            print("[AUTH] Refreshing access token...")
            try:
                resp = requests.post(f"{self.BASE_URL}/v1/auth/refresh", json={
                    "refresh_token": self.refresh_token
                }, headers={"Content-Type": "application/json", "Accept": "application/json"}, timeout=15)

                if resp.status_code == 200:
                    self._store_tokens(resp.json())
                    print(f"[AUTH] Token refreshed. Expires in {self.expires_at - time.time():.0f}s")
                    self._schedule_refresh()
                else:
                    print(f"[AUTH] Refresh failed ({resp.status_code}). Re-logging in...")
                    self.login()
            except Exception as e:
                print(f"[AUTH] Refresh error: {e}. Re-logging in...")
                self.login()

    def _store_tokens(self, data: dict):
        now = time.time()
        self.access_token = data["access_token"]
        self.refresh_token = data["refresh_token"]
        self.player_id = data.get("player_id")
        self.user_name = data.get("user_name")
        self.expires_at = now + data.get("expires_in", 3600)
        self.refresh_expires_at = now + data.get("refresh_expires_in", 86400)

    def _schedule_refresh(self):
        if self._refresh_timer:
            self._refresh_timer.cancel()
        delay = max((self.expires_at - time.time()) - self.REFRESH_BUFFER_SECONDS, 10)
        print(f"[AUTH] Next refresh in {delay:.0f}s")
        self._refresh_timer = threading.Timer(delay, self._refresh)
        self._refresh_timer.daemon = True
        self._refresh_timer.start()

    def logout(self):
        if self._refresh_timer:
            self._refresh_timer.cancel()
        try:
            requests.post(f"{self.BASE_URL}/v1/auth/logout", headers=self._headers(), timeout=10)
        except:
            pass
        self.access_token = None
        self.refresh_token = None
        print("[AUTH] Logged out.")

    def is_authenticated(self) -> bool:
        return self.access_token is not None and time.time() < self.expires_at

    def ensure_auth(self):
        """Re-login if token is expired or missing."""
        if not self.is_authenticated():
            print("[AUTH] Token expired or missing, re-logging in...")
            self.login()

    # ── HELPERS ───────────────────────────────────────────

    def _headers(self) -> dict:
        return {
            "Authorization": f"Bearer {self.access_token}",
            "Accept": "application/json"
        }

    def get(self, path: str, params: dict = None, timeout: int = 15) -> requests.Response:
        self.ensure_auth()
        self._limiter.acquire()
        return requests.get(f"{self.BASE_URL}{path}", headers=self._headers(), params=params, timeout=timeout)

    def post(self, path: str, payload: dict = None, timeout: int = 15) -> requests.Response:
        self.ensure_auth()
        self._limiter.acquire()
        headers = {**self._headers(), "Content-Type": "application/json"}
        return requests.post(f"{self.BASE_URL}{path}", json=payload, headers=headers, timeout=timeout)

    # ── PLAYER ENDPOINTS ──────────────────────────────────

    def profile(self) -> dict:
        return self.get("/v1/players/me").json()

    def balance(self) -> dict:
        return self.get("/v1/players/balance").json()

    def open_bets(self) -> list:
        return self.get("/v1/players/openbets").json()

    def settled_bets(self) -> list:
        return self.get("/v1/players/settled").json()

    # ── SPORTS ENDPOINTS ──────────────────────────────────

    def leagues(self, route_id: int = 0):
        return self.get("/v1/sports/leagues", params={"route_id": route_id}).json()

    def session_alive(self, timeout: int = 10) -> bool:
        """Probe whether the book still recognises this session.

        The schedule endpoint returns an empty board for a dead token instead of
        a 401, so "no games" tells us nothing on its own. This endpoint answers
        definitively, which keeps us from spending a relogin on a board that is
        simply empty.
        """
        try:
            resp = self.get("/v1/players/balance", timeout=timeout)
        except Exception as exc:
            print(f"[AUTH] Session probe error: {exc}")
            return False

        if resp.status_code == 200:
            return True

        print(f"[AUTH] Session probe returned {resp.status_code}")
        return False

    def schedule(self, league_ids: str = "", timeout: int = 20):
        """
        Fetch game schedule for given league IDs (comma-separated).
        """
        return self.get("/v1/sports/schedule", params={"leagueIds": league_ids}, timeout=timeout).json()

    def compile_wagers(self, bets: list, timeout: int = 15) -> dict:
        """
        Call /v1/wagers/0/compile to get limits for a list of bets.

        bets: list of bet dicts, each with keys:
            Id (str): e.g. "2658988_0_4.5_102"
            InitialPrice (int), InitialBase (float),
            BidPrice (int), BidBase (float)

        Returns the compile response dict with limits per bet.
        """
        payload = {
            "BetType": 0,
            "AmountType": 0,
            "Amount": 1,
            "TeaserBuy": 0,
            "Id": 0,
            "SlotId": 0,
            "OpenSlots": 0,
            "UseFreePlay": False,
            "Bets": bets,
        }
        return self.post("/v1/wagers/0/compile", payload=payload, timeout=timeout).json()