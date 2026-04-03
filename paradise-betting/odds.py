# odds.py
# ─────────────────────────────────────────────────────────────
# Odds math, team normalization, line data extraction,
# error helpers, min wager detection
# ─────────────────────────────────────────────────────────────

import re


# ═══════════════════════════════════════════════════════════════
#  ODDS MATH
# ═══════════════════════════════════════════════════════════════

def format_odds(odds):
    """Format odds with + prefix for positive values."""
    if odds is None:
        return ""
    try:
        v = float(odds)
        return f"+{int(v)}" if v > 0 else str(int(v))
    except Exception:
        return str(odds)


def subtract_odds(new_odds, old_odds):
    """Calculate the difference between two American odds values."""
    new_pos = new_odds > 0
    old_pos = old_odds > 0
    if new_pos != old_pos:
        return new_odds - old_odds + (200 if not new_pos else -200)
    return new_odds - old_odds


def odds_within_tolerance(new_odds, old_odds, tolerance=3):
    """Check if new odds are within tolerance of old odds (worse direction only)."""
    if new_odds is None or old_odds is None:
        return False
    new_val, old_val = int(new_odds), int(old_odds)
    if new_val >= old_val:
        return False
    return abs(subtract_odds(new_val, old_val)) <= tolerance


# ═══════════════════════════════════════════════════════════════
#  TEAM NORMALIZATION
# ═══════════════════════════════════════════════════════════════

def normalize_team(team):
    """Normalize team string to handle typos."""
    if not team:
        return team
    t = team.strip().lower()
    if t in ("visitor", "vistor", "vistior", "visotr", "away", "vis"):
        return "visitor"
    if t in ("home", "hom"):
        return "home"
    return t


def get_team_names(game):
    """Get (visitor, home) team names from a game object."""
    ts = game.get("ts", [])
    visitor = ts[0].get("n", "") if len(ts) > 0 else ""
    home = ts[1].get("n", "") if len(ts) > 1 else ""
    return visitor, home


# ═══════════════════════════════════════════════════════════════
#  LINE DATA EXTRACTION
# ═══════════════════════════════════════════════════════════════

def extract_line_data(game, bet_type, team):
    """
    Extract (wager_id, handicap, odds) from a game for given bet_type + team.
    Returns (None, None, None) if not found.

    Game structure:
      ts[0] = visitor, ts[1] = home
      ls.s = spreads, ls.m = moneyline, ls.t = totals
    """
    team = normalize_team(team)
    ts = game.get("ts", [])
    if len(ts) < 2:
        return None, None, None

    visitor = ts[0]
    home = ts[1]

    if bet_type == "spread":
        side = visitor if team == "visitor" else home
        spreads = side.get("ls", {}).get("s", [])
        return _pick_base_line(spreads)

    elif bet_type == "moneyline":
        side = visitor if team == "visitor" else home
        mls = side.get("ls", {}).get("m", [])
        for m in mls:
            if m.get("b", -1) == 0:
                return m.get("i"), 0, m.get("o")
        if mls:
            return mls[0].get("i"), 0, mls[0].get("o")

    elif bet_type == "total":
        if team in ("over", "visitor"):
            totals = visitor.get("ls", {}).get("t", [])
        elif team in ("under", "home"):
            totals = home.get("ls", {}).get("t", [])
        else:
            totals = []
        return _pick_base_line(totals)

    return None, None, None


def _pick_base_line(lines):
    """
    Pick the base line (b=0) from spread or total lines.
    NBA-style: exactly one b=0 → use it.
    NHL-style: all b=0 → use index 1 if available.
    Fallback: first item.
    """
    if not lines:
        return None, None, None

    base = [ln for ln in lines if ln.get("b", -1) == 0]

    if len(base) == 1:
        ln = base[0]
        return ln.get("i"), ln.get("p"), ln.get("o")
    elif len(base) > 1:
        ln = lines[1] if len(lines) > 1 else lines[0]
        return ln.get("i"), ln.get("p"), ln.get("o")

    ln = lines[0]
    return ln.get("i"), ln.get("p"), ln.get("o")


def get_all_lines(game, bet_type, team):
    """
    Return ALL available lines (base + alternates) for a bet_type + team.
    Each item is (wager_id, handicap, odds).
    """
    team = normalize_team(team)
    ts = game.get("ts", [])
    if len(ts) < 2:
        return []

    visitor = ts[0]
    home = ts[1]

    if bet_type == "spread":
        side = visitor if team == "visitor" else home
        raw = side.get("ls", {}).get("s", [])
    elif bet_type == "moneyline":
        side = visitor if team == "visitor" else home
        raw = side.get("ls", {}).get("m", [])
    elif bet_type == "total":
        if team in ("over", "visitor"):
            raw = visitor.get("ls", {}).get("t", [])
        elif team in ("under", "home"):
            raw = home.get("ls", {}).get("t", [])
        else:
            raw = []
    else:
        raw = []

    return [(ln.get("i"), ln.get("p"), ln.get("o")) for ln in raw]


# ═══════════════════════════════════════════════════════════════
#  ERROR HELPERS
# ═══════════════════════════════════════════════════════════════

def get_error_description(error):
    """Extract description text from an error dict or string."""
    if isinstance(error, dict):
        return error.get("Description", "") or error.get("description", "") or str(error)
    return str(error)


def errors_contain(all_errors, keyword):
    """Check if any error contains the given keyword (case-insensitive)."""
    return any(keyword in get_error_description(e).lower() for e in all_errors)


def extract_min_wager(errors):
    """Return minimum wager amount if found in error list, else None."""
    for err in errors:
        if isinstance(err, dict):
            text = err.get("Description", "") or err.get("description", "") or str(err)
        else:
            text = str(err)
        match = re.search(r"minimum wager amount of \$?\s*(\d+(?:\.\d+)?)", text, re.IGNORECASE)
        if match:
            return float(match.group(1))
    return None


def extract_max_wager_limit(errors):
    """
    Return max wager limit if 'Exceeds your account setting limit' error found.
    Parses: 'Exceeds your account setting limit of 3,000. You have 0 remaining...'
    Returns the limit amount (e.g. 3000.0) or None.
    """
    for err in errors:
        if isinstance(err, dict):
            text = err.get("Description", "") or err.get("description", "") or str(err)
        else:
            text = str(err)
        match = re.search(
            r"exceeds your account setting limit of \$?\s*([\d,]+(?:\.\d+)?)",
            text, re.IGNORECASE
        )
        if match:
            return float(match.group(1).replace(",", ""))
    return None