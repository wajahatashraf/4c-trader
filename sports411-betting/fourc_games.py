# fourc_games.py
# ─────────────────────────────────────────────────────────────
# Fetch upcoming 4Casters games for a league (read-only) via the public
# exchange/v2/getGames API — the same endpoint the polymarket-poller uses.
# We only ever READ; this never modifies anything on the 4Casters side.
# ─────────────────────────────────────────────────────────────

import threading
import time

import requests

from config import FOURCASTERS_API_URL, FOURCASTERS_GAMES_TTL, FOURCASTERS_TOKEN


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
            # Participant ids, so a caller can bind the SIDE by id instead of by
            # name — see side_for_participant().
            "home_id": str(home.get("id") or ""),
            "away_id": str(away.get("id") or ""),
            "event_name": g.get("eventName"),
        })
    return out


# ═══════════════════════════════════════════════════════════════
#  CACHED BOARD + LOOKUP BY 4C GAME ID
# ═══════════════════════════════════════════════════════════════
#
# The place-bet path resolves a caller's `fourc_game_id` to a Sports411 game.
# match_game_with_retry already spends up to 3 GetSchedule round trips per bet
# under a global lock, so the 4C side of that resolution is cached per league
# and done ONCE, off the retry loop.

_board_cache = {}          # LEAGUE -> (monotonic fetched_at, games)
_board_lock = threading.Lock()


def _board(league, force=False, ttl=FOURCASTERS_GAMES_TTL):
    """Return (games, served_from_cache) for `league`.

    A failed refetch serves the stale board rather than raising: the board is
    only ever used to look a game up BY ID and then match it on its own names
    and start time, so staleness can cost a match — never produce a wrong one.
    """
    key = (league or "").upper()
    with _board_lock:
        entry = _board_cache.get(key)

    if entry and not force and (time.monotonic() - entry[0]) < ttl:
        return entry[1], True

    try:
        games = fetch_fourcaster_games(key)
    except Exception as e:
        if entry:
            print(f"⚠️ 4C board fetch failed for {key} ({e}) — serving the cached board")
            return entry[1], True
        raise

    with _board_lock:
        _board_cache[key] = (time.monotonic(), games)
    return games, False


def fetch_fourcaster_games_cached(league, force=False):
    """`fetch_fourcaster_games` behind a per-league TTL cache."""
    return _board(league, force=force)[0]


def find_fourcaster_game(game_id, league):
    """Look up one 4C game by id on `league`'s board, or None.

    A miss on a CACHED board forces exactly one refetch — the game may have been
    created since the cache was filled. A miss on a board we just fetched is
    final; retrying the same call would return the same answer.
    """
    gid = str(game_id or "").strip()
    if not gid:
        return None

    games, from_cache = _board(league)
    hit = _by_id(games, gid)
    if hit or not from_cache:
        return hit

    return _by_id(_board(league, force=True)[0], gid)


def _by_id(games, gid):
    for g in games:
        if str(g.get("id")) == gid:
            return g
    return None


def side_for_participant(fourc_game, participant_id):
    """Map a 4Casters participant id to the bot's team value, or None.

    Names bind the GAME (matcher.py); ids bind the SIDE. A participant id can't
    be flipped by a naming difference or by a home/away convention disagreeing
    between two boards, so a caller that knows which participant it must back
    should send that rather than "home"/"visitor".
    """
    pid = str(participant_id or "").strip()
    if not pid:
        return None
    if pid == str(fourc_game.get("home_id") or ""):
        return "home"
    if pid == str(fourc_game.get("away_id") or ""):
        return "visitor"
    return None
