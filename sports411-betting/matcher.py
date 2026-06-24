# matcher.py
# ─────────────────────────────────────────────────────────────
# Match Sports411 GetSchedule games <-> 4Casters games by team name + start
# time. Both feeds originate from Planatech, so club names are usually
# identical; a small alias map reconciles the cases that differ (mostly World
# Cup national teams, e.g. "Korea Republic" vs "South Korea").
# ─────────────────────────────────────────────────────────────

from collections import defaultdict
from datetime import datetime

import pytz

from config import SPORTS411_TZ

_ET = pytz.timezone(SPORTS411_TZ)

# Normalized-variant -> canonical normalized name. Keys/values are the output
# of normalize_team() (uppercase, alphanumeric only). Extend as unmatched names
# surface from the /api/matched-games "unmatched" lists.
TEAM_ALIASES = {
    # World Cup national-team naming differences (Sports411 -> 4Casters style)
    "KOREAREPUBLIC": "SOUTHKOREA",
    "IRANISLAMICREPUBLIC": "IRAN",
    "DRCONGO": "CONGODR",
}


# Max start-time skew (minutes) allowed when pairing a Sports411 game to a 4C
# game. MLB start times are precise so we keep it tight; World Cup is looser.
LEAGUE_TOLERANCE_MINUTES = {
    "MLB": 30,
    "WORLD-CUP": 180,
}
DEFAULT_TOLERANCE_MINUTES = 30


def tolerance_for(league):
    return LEAGUE_TOLERANCE_MINUTES.get((league or "").upper(), DEFAULT_TOLERANCE_MINUTES)


def normalize_team(name):
    return "".join(ch for ch in (name or "").upper() if ch.isalnum())


def canon_team(name):
    n = normalize_team(name)
    return TEAM_ALIASES.get(n, n)


def s411_start_utc(game):
    """Sports411 gmdt='20260624' + gmtm='18:45:00' are US Eastern -> UTC."""
    gmdt = str(game.get("gmdt", "")).strip()
    gmtm = (str(game.get("gmtm", "")).strip() or "00:00:00")
    if gmtm.count(":") == 1:
        gmtm += ":00"
    try:
        naive = datetime.strptime(f"{gmdt} {gmtm}", "%Y%m%d %H:%M:%S")
    except ValueError:
        return None
    return _ET.localize(naive).astimezone(pytz.utc)


def parse_iso_utc(s):
    """Parse 4Casters start '2026-06-24T22:45:00.000Z' -> aware UTC datetime."""
    if not s:
        return None
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = pytz.utc.localize(dt)
    return dt.astimezone(pytz.utc)


def _s411_brief(g, start_utc):
    return {
        "idgm": g.get("idgm"),
        "uuid": g.get("uuid"),
        "away": g.get("vtm"),
        "home": g.get("htm"),
        "start_utc": start_utc.isoformat() if start_utc else None,
        "idlg": g.get("idlg"),
        "idspt": g.get("idspt"),
    }


def _fourc_brief(g):
    return {
        "id": g.get("id"),
        "away": g.get("away_name"),
        "home": g.get("home_name"),
        "start_utc": g.get("start"),
        "league": g.get("league"),
    }


def match_games(s411_games, fourc_games, tolerance_minutes=DEFAULT_TOLERANCE_MINUTES):
    """
    s411_games:  list of Sports411 game dicts (htm/vtm/gmdt/gmtm/idgm/uuid)
    fourc_games: list of normalized 4C games (home_name/away_name/start)

    Match on canonical (away, home) team names. When a matchup repeats across
    days (or as a doubleheader), candidate pairs are assigned globally by
    smallest start-time skew first, and a pair is only made when the two starts
    are within `tolerance_minutes` — so a next-day Sports411 game is never
    paired to today's 4C game. Returns (matched, s411_unmatched, fourc_unmatched).
    """
    s_entries = [
        (sg, s411_start_utc(sg), (canon_team(sg.get("vtm")), canon_team(sg.get("htm"))))
        for sg in s411_games
    ]
    f_entries = [
        (fg, parse_iso_utc(fg["start"]), (canon_team(fg["away_name"]), canon_team(fg["home_name"])))
        for fg in fourc_games
    ]

    # Build candidate pairs that share a team key and start within tolerance.
    pairs = []  # (skew_seconds, si, fi)
    tol = tolerance_minutes * 60
    for si, (sg, ss, sk) in enumerate(s_entries):
        for fi, (fg, fs, fk) in enumerate(f_entries):
            if sk != fk or ss is None or fs is None:
                continue
            skew = abs((fs - ss).total_seconds())
            if skew <= tol:
                pairs.append((skew, si, fi))
    pairs.sort(key=lambda x: x[0])  # closest first — global greedy assignment

    used_s, used_f = set(), set()
    matched = []
    for skew, si, fi in pairs:
        if si in used_s or fi in used_f:
            continue
        used_s.add(si)
        used_f.add(fi)
        sg, ss, _ = s_entries[si]
        fg, _fs, _ = f_entries[fi]
        matched.append({
            "away": fg.get("away_name"),
            "home": fg.get("home_name"),
            "start_skew_min": round(skew / 60, 1),
            "sports411": _s411_brief(sg, ss),
            "fourcaster": _fourc_brief(fg),
        })

    s411_unmatched = [_s411_brief(sg, ss) for si, (sg, ss, _) in enumerate(s_entries) if si not in used_s]
    fourc_unmatched = [_fourc_brief(fg) for fi, (fg, _fs, _) in enumerate(f_entries) if fi not in used_f]
    return matched, s411_unmatched, fourc_unmatched
