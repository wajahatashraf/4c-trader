# odds.py
# ─────────────────────────────────────────────────────────────
# Odds math, line parsing for PlayerFantasy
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
        if not new_pos:
            return new_odds - old_odds + 200
        else:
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


def extract_line_data(game, bet_type, team):
    """
    Extract (checkbox_value, actual_handicap, actual_odds) from a PF parsed game.

    PF game structure:
        {game_id, date, time,
         visitor: {name, rotation, spread: {line, odds, value}, total: {line, odds, side, value}, moneyline: {odds, value}},
         home:    {name, rotation, spread: {line, odds, value}, total: {line, odds, side, value}, moneyline: {odds, value}}}

    The checkbox "value" field (e.g. "0_6486570_5.5_-110") is the key we need
    to construct the sel= parameter for CreateWager.aspx.

    Team mapping for totals (consistent with other bots):
        - "over", "visitor", "away" → Over (visitor row, bet_code 2)
        - "under", "home"           → Under (home row, bet_code 3)

    Returns: (checkbox_value, actual_handicap, actual_odds) or (None, None, None)
    """
    visitor = game.get("visitor", {})
    home = game.get("home", {})

    if bet_type == "spread":
        side = visitor if team == "visitor" else home
        spread_data = side.get("spread", {})
        if not spread_data:
            return None, None, None
        return (
            spread_data.get("value"),
            spread_data.get("line"),
            spread_data.get("odds"),
        )

    elif bet_type == "total":
        if team in ("over", "visitor", "away"):
            # Over is on visitor row (bet_code 2)
            total_data = visitor.get("total", {})
        elif team in ("under", "home"):
            # Under is on home row (bet_code 3)
            total_data = home.get("total", {})
        else:
            # fallback: visitor side (over)
            print(f"[PF] ⚠️ Unknown team value '{team}' for total bet — defaulting to over")
            total_data = visitor.get("total", {})
        if not total_data:
            return None, None, None
        return (
            total_data.get("value"),
            total_data.get("line"),
            total_data.get("odds"),
        )

    elif bet_type == "moneyline":
        side = visitor if team == "visitor" else home
        ml_data = side.get("moneyline", {})
        if not ml_data:
            return None, None, None
        return (
            ml_data.get("value"),
            None,
            ml_data.get("odds"),
        )

    return None, None, None