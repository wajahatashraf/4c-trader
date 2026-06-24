# odds.py
# ─────────────────────────────────────────────────────────────
# Odds math, line parsing utilities
# ─────────────────────────────────────────────────────────────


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
    """
    if new_odds is None or old_odds is None:
        return False
    new_val, old_val = int(new_odds), int(old_odds)
    if new_val >= old_val:
        return False
    return abs(subtract_odds(new_val, old_val)) <= tolerance


def calculate_win(amount, odds):
    """Calculate win amount for American odds."""
    try:
        odds_val = int(odds)
        amount_val = float(amount)
        if odds_val > 0:
            return round(amount_val * odds_val / 100, 2)
        else:
            return round(amount_val * 100 / abs(odds_val), 2)
    except Exception:
        return 0.0


# ═══════════════════════════════════════════════════════════════
#  TEAM NORMALIZATION
# ═══════════════════════════════════════════════════════════════

def normalize_team(team):
    """Normalize team string to handle typos and 3-way soccer outcomes.
    Mirrors the bone/paradise convention: away->visitor, draw aliases->draw."""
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


# ═══════════════════════════════════════════════════════════════
#  SPORTS411 LINE DATA EXTRACTION
# ═══════════════════════════════════════════════════════════════

def get_main_line(game):
    """Get the derivative line at index=0 (main line) from a Sports411 game."""
    derivatives = game.get("Derivatives", {})
    lines = derivatives.get("line", [])
    if isinstance(lines, dict):
        lines = [lines]
    for line in lines:
        try:
            if int(line.get("index", -99)) == 0:
                return line
        except (TypeError, ValueError):
            pass
    return None


def extract_from_line(line, bet_type, team):
    """Extract (handicap, odds) from a specific derivative line dict."""
    if not line:
        return None, None
    team = normalize_team(team)
    try:
        if bet_type == "spread":
            h = float(line.get("hsprdt" if team == "home" else "vsprdt", 0))
            o = int(line.get("hsprdoddst" if team == "home" else "vsprdoddst", 0))
            return h, o
        elif bet_type == "total":
            is_over = team in ("over", "visitor")
            h = float(line.get("ovt" if is_over else "unt", 0))
            o = int(line.get("ovoddst" if is_over else "unoddst", 0))
            return h, o
        elif bet_type == "moneyline":
            # 1X2 soccer adds the draw price in `drawoddst`.
            if team == "draw":
                raw = line.get("drawoddst")
            elif team == "home":
                raw = line.get("hoddst")
            else:  # visitor
                raw = line.get("voddst")
            if raw is None:
                return None, None
            return None, int(raw)
    except (TypeError, ValueError):
        pass
    return None, None


def find_matching_line(game, bet_type, team, expected_handicap, expected_odds):
    """
    Search all derivative lines for the one matching expected_handicap AND expected_odds.
    Returns (matched_line, matched_index).
    Falls back to (main_line, 0) if no exact match found.
    """
    derivatives = game.get("Derivatives", {})
    lines = derivatives.get("line", [])
    if isinstance(lines, dict):
        lines = [lines]

    main_line = None
    for line in lines:
        try:
            if int(line.get("index", -99)) == 0:
                main_line = line
                break
        except (TypeError, ValueError):
            pass

    # If no specific values to match, return main line
    if expected_handicap is None and expected_odds is None:
        return main_line, 0

    for line in lines:
        try:
            idx = int(line.get("index", -99))
        except (TypeError, ValueError):
            continue

        h, o = extract_from_line(line, bet_type, team)
        if o is None:
            continue

        h_match = (expected_handicap is None or
                   (h is not None and abs(float(h) - float(expected_handicap)) < 0.01))
        o_match = (expected_odds is None or int(o) == int(expected_odds))

        if h_match and o_match:
            return line, idx

    # No match — fall back to main line
    return main_line, 0


def extract_line_data(game, bet_type, team):
    """
    Extract (main_line, actual_handicap, actual_odds) from a Sports411 game
    for the given bet_type and team.

    Sports411 game structure (main line at index=0):
      hsprdt / hsprdoddst  — home spread points / odds
      vsprdt / vsprdoddst  — visitor spread points / odds
      ovt / ovoddst        — over total / odds
      unt / unoddst        — under total / odds
      hoddst / voddst      — home/visitor moneyline (only when s_ml=1)
    """
    main_line = get_main_line(game)
    if not main_line:
        return None, None, None

    team = normalize_team(team)
    try:
        if bet_type == "spread":
            if team == "home":
                handicap = float(main_line.get("hsprdt", 0))
                odds = int(main_line.get("hsprdoddst", 0))
            else:  # visitor
                handicap = float(main_line.get("vsprdt", 0))
                odds = int(main_line.get("vsprdoddst", 0))
            return main_line, handicap, odds

        elif bet_type == "total":
            if team == "visitor":
                handicap = float(main_line.get("ovt", 0))
                odds = int(main_line.get("ovoddst", 0))
            else:  # under
                handicap = float(main_line.get("unt", 0))
                odds = int(main_line.get("unoddst", 0))
            return main_line, handicap, odds

        elif bet_type == "moneyline":
            # 1X2 soccer adds the draw price in `drawoddst`.
            if team == "draw":
                raw = main_line.get("drawoddst")
            elif team == "home":
                raw = main_line.get("hoddst")
            else:  # visitor
                raw = main_line.get("voddst")
            if raw is None:
                return None, None, None
            odds = int(raw)
            return main_line, None, odds

    except (TypeError, ValueError):
        pass

    return None, None, None
