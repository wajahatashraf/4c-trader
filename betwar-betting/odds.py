# odds.py
# ─────────────────────────────────────────────────────────────
# Odds math, line parsing, number parser utilities
# ─────────────────────────────────────────────────────────────

import re
import unicodedata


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
    """
    Compute the signed distance between two American odds values,
    handling the gap across the +100/-100 boundary.
    """
    new_pos = new_odds > 0
    old_pos = old_odds > 0
    if new_pos != old_pos:
        if not new_pos:  # new is negative, old is positive
            return new_odds - old_odds + 200
        else:            # new is positive, old is negative
            return new_odds - old_odds - 200
    return new_odds - old_odds


def odds_within_tolerance(new_odds, old_odds, tolerance=3):
    """
    Returns True if new_odds are worse than old_odds by AT MOST `tolerance` cents.
    If new_odds are better or equal, returns False (no need for tolerance logic).
    """
    if new_odds is None or old_odds is None:
        return False
    new_val, old_val = int(new_odds), int(old_odds)
    if new_val >= old_val:
        return False
    return abs(subtract_odds(new_val, old_val)) <= tolerance


# ═══════════════════════════════════════════════════════════════
#  LINE DATA EXTRACTION
# ═══════════════════════════════════════════════════════════════

def _parse_line_value(line_value, strip_ou_prefix=False):
    """Parse a line value string (e.g. '+4½ -110', 'o146.5 -110') into a float."""
    if line_value is None:
        return None
    if not isinstance(line_value, str):
        return float(line_value) if line_value is not None else None

    # Replace fraction symbols
    line_str = line_value.replace('½', '.5').replace('¼', '.25').replace('¾', '.75')

    if strip_ou_prefix:
        match = re.search(r'[ou]?(\d+\.?\d*)', line_str)
    else:
        match = re.search(r'([+-]?\d+\.?\d*)', line_str)

    return float(match.group(1)) if match else None


def extract_line_data(game, bet_type, team):
    """
    Extract (bet_data, actual_handicap, actual_odds) from a game for given bet_type + team.
    Returns (None, None, None) if not found.

    Game structure:
      sides: [{rotation, name, spread, total, moneyline}, ...]
      visitor = min rotation, home = max rotation
    """
    sides = game.get("sides", [])
    if not sides:
        return None, None, None

    visitor = min(sides, key=lambda x: int(x.get("rotation", 0)))
    home = max(sides, key=lambda x: int(x.get("rotation", 0)))

    if bet_type == "spread":
        side = visitor if team == "visitor" else home
        bet_data = side.get("spread", {})
        actual_odds = bet_data.get("odds", {}).get("OddsValue")
        actual_handicap = _parse_line_value(bet_data.get("line"))
        return bet_data, actual_handicap, actual_odds

    elif bet_type == "total":
        total_data = visitor.get("total", {})
        if team == "over":
            bet_data = total_data.get("over", {})
        elif team == "under":
            bet_data = total_data.get("under", {})
        else:
            side = visitor if team == "visitor" else home
            bet_data = side.get("total", {})
        actual_odds = bet_data.get("odds", {}).get("OddsValue") if bet_data else None
        actual_handicap = _parse_line_value(
            bet_data.get("line") if bet_data else None, strip_ou_prefix=True
        )
        return bet_data, actual_handicap, actual_odds

    elif bet_type == "moneyline":
        side = visitor if team == "visitor" else home
        bet_data = side.get("moneyline", {})
        actual_odds = bet_data.get("odds", {}).get("OddsValue")
        return bet_data, None, actual_odds

    return None, None, None


# ═══════════════════════════════════════════════════════════════
#  NUMBER PARSER
# ═══════════════════════════════════════════════════════════════

def parse_unicode_number(val):
    """Parse a string with possible Unicode fraction characters into a number."""
    if not val:
        return ""
    val = val.strip()
    if val[0] in ("o", "u"):
        val = val[1:]
    val = val.split()[0]

    sign = -1 if val.startswith("-") else 1
    val = val.lstrip("+-")

    whole = ""
    fraction = 0.0
    for ch in val:
        if ch.isdigit() or ch == ".":
            whole += ch
        else:
            try:
                fraction += unicodedata.numeric(ch)
            except Exception:
                pass
    try:
        whole_val = float(whole) if whole else 0.0
        return sign * (whole_val + fraction)
    except Exception:
        return ""
