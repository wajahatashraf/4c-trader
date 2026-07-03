# odds.py
# ─────────────────────────────────────────────────────────────
# Odds math, team normalization, Love23 line data extraction
# ─────────────────────────────────────────────────────────────

import re


# ═══════════════════════════════════════════════════════════════
#  ODDS MATH
# ═══════════════════════════════════════════════════════════════

def format_odds(odds):
    if odds is None:
        return ""
    try:
        v = float(odds)
        return f"+{int(v)}" if v > 0 else str(int(v))
    except Exception:
        return str(odds)


def subtract_odds(new_odds, old_odds):
    new_pos = new_odds > 0
    old_pos = old_odds > 0
    if new_pos != old_pos:
        return new_odds - old_odds + (200 if not new_pos else -200)
    return new_odds - old_odds


def odds_within_tolerance(new_odds, old_odds, tolerance=3):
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
    if not team:
        return team
    t = team.strip().lower()
    if t in ("visitor", "vistor", "vistior", "visotr", "away", "vis"):
        return "visitor"
    if t in ("home", "hom"):
        return "home"
    if t in ("draw", "tie", "x", "drw"):
        return "draw"
    return t


def get_team_names(game):
    """Love23 uses vtm (visitor) / htm (home)."""
    return game.get("vtm", ""), game.get("htm", "")


# ═══════════════════════════════════════════════════════════════
#  LINE DATA EXTRACTION (Love23 specific)
# ═══════════════════════════════════════════════════════════════

def extract_line_data(game, bet_type, team):
    """
    Extract (rotation, handicap, odds) from a Love23 game.

    Fields:
      rot: visitor rotation (home = rot + 1, draw = rot + 2)
      ap/apm: visitor spread / odds
      hp/hpm: home spread / odds
      am/hm/dm: visitor/home/draw moneyline (soccer 3-way / 1x2)
      ou/om/um: total points / over odds / under odds

    Returns (rotation, handicap, odds) or (None, None, None).
    """
    team = normalize_team(team)
    rot = game.get("rot")
    home_rot = (rot + 1) if rot else None
    # Draw rotation is informational only — the selection is encoded by the
    # play code in the bet Id (see bet_placer.get_bet_type_code), not by the
    # rotation. It must be truthy so the caller's guard passes.
    draw_rot = (rot + 2) if rot else None

    if bet_type == "spread":
        if team == "visitor":
            return rot, game.get("ap"), game.get("apm")
        elif team == "home":
            return home_rot, game.get("hp"), game.get("hpm")

    elif bet_type == "moneyline":
        if team == "visitor":
            return rot, 0, game.get("am")
        elif team == "home":
            return home_rot, 0, game.get("hm")
        elif team == "draw":
            return draw_rot, 0, game.get("dm")

    elif bet_type == "total":
        total_points = game.get("ou")
        if team in ("over", "visitor"):
            return rot, total_points, game.get("om")
        elif team in ("under", "home"):
            return home_rot, total_points, game.get("um")

    return None, None, None


# ═══════════════════════════════════════════════════════════════
#  ERROR HELPERS
# ═══════════════════════════════════════════════════════════════

def extract_max_wager(error_msg):
    """
    Extract max wager limit from an error message string.
    Returns float or None.
    """
    if not error_msg:
        return None
    match = re.search(r'(?:Wager Limit|Max Wager).*?(\d[\d,]*(?:\.\d+)?)\s*USD', error_msg, re.IGNORECASE)
    if not match:
        # Also covers "Limit For This Game is 7500 USD" — allow words between
        # "limit" and the number.
        match = re.search(r'\blimit\b\D{0,40}?(\d[\d,]*(?:\.\d+)?)', error_msg, re.IGNORECASE)
    if match:
        return float(match.group(1).replace(",", ""))
    return None
