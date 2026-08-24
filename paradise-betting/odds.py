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
    # 1X2 soccer moneyline — the draw outcome.
    if t in ("draw", "d", "x", "tie"):
        return "draw"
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

# Names ParadiseWager may use for the 1X2 draw row in the `ts` array.
_DRAW_NAME_RE = re.compile(r"^\s*(draw|tie|empate|x)\s*$", re.IGNORECASE)


def _get_draw_side(game):
    """
    Return the `ts` entry holding the 1X2 draw moneyline, or None.

    On 3-way soccer games ParadiseWager carries the draw as a third entry in
    the `ts` array (named "Draw" in live captures). Prefer an entry whose
    name looks like a draw label; fall back to ts[2] when exactly one extra
    entry exists.
    """
    ts = game.get("ts", [])
    if len(ts) < 3:
        return None
    for side in ts[2:]:
        if _DRAW_NAME_RE.match(str(side.get("n", ""))):
            return side
    if len(ts) == 3:
        return ts[2]
    return None


def _moneyline_side(game, team):
    """
    Resolve the `ts` entry for a moneyline team: visitor / home / draw.

    US sports list the visitor first (ts[0]=visitor, ts[1]=home). 3-way
    soccer games are listed HOME-FIRST (international convention — verified
    against a live World Cup capture where host nations Mexico/USA/Canada all
    sit at ts[0], matching the line feed's HMoneyline side), so when a draw
    row is present the index mapping flips: ts[0]=home, ts[1]=visitor.
    """
    ts = game.get("ts", [])
    draw_side = _get_draw_side(game)
    if team == "draw":
        return draw_side
    if draw_side is not None:
        # 3-way soccer: home-first listing
        if team == "home":
            return ts[0] if len(ts) > 0 else None
        if team == "visitor":
            return ts[1] if len(ts) > 1 else None
        return None
    if team == "visitor":
        return ts[0] if len(ts) > 0 else None
    if team == "home":
        return ts[1] if len(ts) > 1 else None
    return None


def extract_line_data(game, bet_type, team):
    """
    Extract (wager_id, handicap, odds) from a game for given bet_type + team.
    Returns (None, None, None) if not found.

    Game structure:
      ts[0] = visitor, ts[1] = home, ts[2] = draw (1X2 soccer only)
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
        side = _moneyline_side(game, team)
        if side is None:
            # 2-way game asked for a draw (or unknown team) — fail cleanly so
            # the match check reports actual_odds=None.
            return None, None, None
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
        side = _moneyline_side(game, team)
        raw = side.get("ls", {}).get("m", []) if side is not None else []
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


# Phrases the book uses to signal a per-wager max / account cap that carries a
# dollar amount we can fall back to. Both are handled by extract_max_wager_limit
# and the _handle_max_wager_limit_retry cascade.
_MAX_WAGER_LIMIT_PHRASES = (
    "exceeds your account setting limit",
    "your maximum wager is",
)

# Regexes pairing each phrase with the dollar amount that follows it.
#   'Exceeds your account setting limit of 3,000. You have 0 remaining...'
#   'Your maximum wager is 7,500 until 16 hours before the game time'
_MAX_WAGER_LIMIT_PATTERNS = (
    r"exceeds your account setting limit of \$?\s*([\d,]+(?:\.\d+)?)",
    r"your maximum wager is \$?\s*([\d,]+(?:\.\d+)?)",
)


def is_max_wager_limit_error(text):
    """True if text matches any known max-wager / account-limit phrasing."""
    t = (text or "").lower()
    return any(phrase in t for phrase in _MAX_WAGER_LIMIT_PHRASES)


def errors_contain_max_wager_limit(errors):
    """True if any error in the list is a max-wager / account-limit error."""
    return any(is_max_wager_limit_error(get_error_description(e)) for e in errors)


def extract_remaining_allowance(errors):
    """
    Return the amount left to wager on this line, parsed from
    'You have N remaining to wager on this line', or None if absent.
    N=0 means the line's allowance is fully consumed — no amount will fit.
    """
    for err in errors:
        text = get_error_description(err)
        match = re.search(r"you have \$?\s*([\d,]+(?:\.\d+)?)\s+remaining", text, re.IGNORECASE)
        if match:
            return float(match.group(1).replace(",", ""))
    return None


def extract_max_wager_limit(errors):
    """
    Return the max wager limit if a max-wager / account-limit error is found.
    Parses either:
      'Exceeds your account setting limit of 3,000. You have 0 remaining...'
      'Your maximum wager is 7,500 until 16 hours before the game time'
    Returns the limit amount (e.g. 7500.0) or None.
    """
    for err in errors:
        text = get_error_description(err)
        for pattern in _MAX_WAGER_LIMIT_PATTERNS:
            match = re.search(pattern, text, re.IGNORECASE)
            if match:
                return float(match.group(1).replace(",", ""))
    return None