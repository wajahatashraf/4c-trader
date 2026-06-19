# odds.py
# ─────────────────────────────────────────────────────────────
# Odds math, team normalization, line data extraction
# ─────────────────────────────────────────────────────────────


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
    if t in ("draw", "d", "x", "tie"):
        return "draw"
    return t


def get_team_names(game):
    """Get (visitor, home) team names from a Amapola game object."""
    return game.get("Team1ID", ""), game.get("Team2ID", "")


# ═══════════════════════════════════════════════════════════════
#  LINE DATA EXTRACTION  (Amapola game structure)
# ═══════════════════════════════════════════════════════════════

def extract_line_data(game, bet_type, team):
    """
    Extract (wager_id, handicap, odds) from a Amapola GameLine.

    Amapola GameLine structure:
      - Spread:     Spread1/Spread2, SpreadAdj1/SpreadAdj2, Team1RotNum/Team2RotNum
      - MoneyLine:  MoneyLine1/MoneyLine2
      - Total:      TotalPoints, TtlPtsAdj1 (over), TtlPtsAdj2 (under)

    Team mapping:
      - "visitor" → Team1 side
      - "home"    → Team2 side
      - "over"    → Team1 (over side of total)
      - "under"   → Team2 (under side of total)
    """
    team = normalize_team(team)

    if bet_type == "spread":
        if team == "visitor":
            return game.get("Team1RotNum"), game.get("Spread1"), game.get("SpreadAdj1")
        elif team == "home":
            return game.get("Team2RotNum"), game.get("Spread2"), game.get("SpreadAdj2")

    elif bet_type == "moneyline":
        if team == "visitor":
            return game.get("Team1RotNum"), 0, game.get("MoneyLine1")
        elif team == "home":
            return game.get("Team2RotNum"), 0, game.get("MoneyLine2")
        elif team == "draw":
            # 1X2 soccer — draw outcome lives on its own DrawRotNum with
            # MoneyLineDraw odds. On 2-way games these will be None and the
            # match check will fail cleanly with actual_odds=None.
            return game.get("DrawRotNum"), 0, game.get("MoneyLineDraw")

    elif bet_type == "total":
        total_points = game.get("TotalPoints")
        if team in ("over", "visitor"):
            return game.get("Team1RotNum"), total_points, game.get("TtlPtsAdj1")
        elif team in ("under", "home"):
            return game.get("Team2RotNum"), total_points, game.get("TtlPtsAdj2")

    return None, None, None