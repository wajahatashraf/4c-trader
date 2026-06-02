# odds.py
# ─────────────────────────────────────────────────────────────
# Odds math, team normalization, line data extraction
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
#  BOOK ERROR PARSING
# ═══════════════════════════════════════════════════════════════

def extract_max_wager_limit(error_text):
    """Parse bone.ag's max-wager error and return the effective cap.

    bone.ag emits two distinct shapes for this error:

      Shape A (account-wide max for the wager type):
        "Exceeds maximum wager amount for 3,002 the limit is: 1,000.00"
        → "for X" is the rejected amount, "the limit is: Y" is the cap.
        → Effective cap = Y.

      Shape B (limit shrinks because of prior wagers on the same game):
        "Exceeds maximum wager amount for 603 [Considering previous wagers
         on this game] the limit is: 5,000.00"
        → "for X" is what we can still place RIGHT NOW (gross_limit minus
          already-wagered), "the limit is: Y" is the gross_limit (misleading
          if used naively — retrying at Y would just hit the same error).
        → Effective cap = X (smaller of the two).

    Strategy: pull both numbers when present and return the smaller. That
    lands on Y in shape A and X in shape B without needing to detect the
    qualifier text. Also handles "exceeds your account setting limit of X"
    (paradise-style phrasing) as a single-number fallback.

    Returns the effective cap (float) or None if nothing parseable.
    """
    if not error_text:
        return None
    text = str(error_text)

    candidates = []

    for_match = re.search(
        r"exceeds\s+maximum\s+wager\s+amount\s+for\s+\$?\s*([\d,]+(?:\.\d+)?)",
        text, re.IGNORECASE,
    )
    if for_match:
        try:
            candidates.append(float(for_match.group(1).replace(",", "")))
        except ValueError:
            pass

    limit_match = re.search(
        r"the\s+limit\s+is\s*:?\s*\$?\s*([\d,]+(?:\.\d+)?)",
        text, re.IGNORECASE,
    )
    if limit_match:
        try:
            candidates.append(float(limit_match.group(1).replace(",", "")))
        except ValueError:
            pass

    if not candidates:
        paradise_match = re.search(
            r"exceeds\s+your\s+account\s+setting\s+limit\s+of\s+\$?\s*([\d,]+(?:\.\d+)?)",
            text, re.IGNORECASE,
        )
        if paradise_match:
            try:
                candidates.append(float(paradise_match.group(1).replace(",", "")))
            except ValueError:
                pass

    if not candidates:
        return None
    return min(candidates)


# ═══════════════════════════════════════════════════════════════
#  TEAM NORMALIZATION
# ═══════════════════════════════════════════════════════════════

def normalize_team(team):
    """Normalize team string to handle typos and 3-way soccer outcomes."""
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
    """Get (visitor, home) team names from a bone.ag game object."""
    return game.get("Team1ID", ""), game.get("Team2ID", "")


# ═══════════════════════════════════════════════════════════════
#  LINE DATA EXTRACTION  (bone.ag game structure)
# ═══════════════════════════════════════════════════════════════

def extract_line_data(game, bet_type, team):
    """
    Extract (wager_id, handicap, odds) from a bone.ag GameLine.

    bone.ag GameLine structure:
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