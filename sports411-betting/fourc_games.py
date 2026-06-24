# fourc_games.py
# ─────────────────────────────────────────────────────────────
# Fetch upcoming 4Casters games for a league (read-only) via the public
# exchange/v2/getGames API — the same endpoint the polymarket-poller uses.
# We only ever READ; this never modifies anything on the 4Casters side.
# ─────────────────────────────────────────────────────────────

import requests

from config import FOURCASTERS_API_URL, FOURCASTERS_TOKEN


def fetch_fourcaster_games(league):
    """
    Return a list of normalized 4Casters games for `league`, e.g. "MLB" or
    "WORLD-CUP". Each game:
      {
        "id": <str>, "league": <str>, "sport": <str>,
        "start": <ISO8601 UTC str>, "live": <bool>,
        "home_name": <str>, "away_name": <str>, "event_name": <str>,
      }
    """
    resp = requests.get(
        FOURCASTERS_API_URL,
        params={"league": league},
        headers={"authorization": FOURCASTERS_TOKEN},
        timeout=15,
    )
    resp.raise_for_status()
    games = resp.json().get("data", {}).get("games", [])

    out = []
    for g in games:
        parts = {p.get("homeAway"): p for p in g.get("participants", [])}
        home = parts.get("home", {})
        away = parts.get("away", {})
        out.append({
            "id": g.get("id"),
            "league": g.get("league"),
            "sport": g.get("sport"),
            "start": g.get("start"),          # ISO 8601, UTC (…Z)
            "live": bool(g.get("live", False)),
            "home_name": home.get("longName"),
            "away_name": away.get("longName"),
            "event_name": g.get("eventName"),
        })
    return out
