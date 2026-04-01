# client.py
"""
Auto-refreshing API client for api.love23.bet.
Handles login, token refresh, and all API calls.
"""

import requests
import json
import time
import threading


class Love23API:
    """
    Auto-refreshing client for api.love23.bet.

    - Access token refreshes automatically before expiry.
    - Refresh tokens are single-use (rotated each call).
    - Falls back to full re-login if refresh fails.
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
        return requests.get(f"{self.BASE_URL}{path}", headers=self._headers(), params=params, timeout=timeout)

    def post(self, path: str, payload: dict = None, timeout: int = 15) -> requests.Response:
        self.ensure_auth()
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
            TeaserId: null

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