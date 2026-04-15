# scraper_helper.py
# ─────────────────────────────────────────────────────────────
# Pure helpers used by scraper.py.
# Driver creation, login, telegram, chrome options, and API call
# logic are NOT duplicated here — those live in:
#   browser.py   (timed_call_api, call_api_with_driver, chrome opts)
#   session.py   (create_new_driver, login, kill_zombie_chromes)
#   telegram.py  (send_telegram_message)
#   config.py    (URLs, sport values, intervals)
# Only build_schema and its pure dependencies are kept here.
# ─────────────────────────────────────────────────────────────

import re
import unicodedata

def parse_unicode_number(val):
    """
    Correctly parses sportsbook numbers:
    +10½  -> 10.5
    -10½  -> -10.5
    166⅓  -> 166.333...
    """
    if not val:
        return ""

    val = val.strip()

    # remove o/u for totals
    if val[0] in ("o", "u"):
        val = val[1:]

    val = val.split()[0]  # remove odds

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
            except:
                pass

    try:
        whole_val = float(whole) if whole else 0.0
        return sign * (whole_val + fraction)
    except:
        return ""


ML_LEAN = -2  # Applied to every moneyline


def add_lean(american_odds, lean=ML_LEAN):
    """
    Apply a lean to American odds, accounting for the gap between -100 and +100.
    e.g. add_lean(101, -2) → -101 (crosses the boundary, not 99)
    """
    leaned = float(american_odds) + float(lean)
    if abs(leaned) >= 100:
        return int(leaned)
    if american_odds > 0:
        return int(leaned - 200)
    return int(leaned + 200)


def build_schema(game, sport_name, limits, match_id):
    sides = game["sides"]

    # Away = lower rotation, Home = higher rotation
    v = min(sides, key=lambda x: int(x.get("rotation", 9999)))
    h = max(sides, key=lambda x: int(x.get("rotation", 0)))

    def clean_ml(val):
        try:
            val = int(val)
            return val if val != 0 else ""
        except:
            return ""

    def lean_odds(val):
        """Apply ML_LEAN to an odds value; return "" if empty/zero."""
        try:
            v = int(val)
            return add_lean(v) if v != 0 else ""
        except:
            return ""

    def get_circled(side_data, field_name):
        """Extract circled status from a field. Returns True if circled, False otherwise."""
        circled_value = side_data.get(field_name, {}).get("circled", "")
        return bool(circled_value and circled_value.strip())

    return {
        "gameDate": game.get("dateandtime", ""),
        "Sport": sport_name,
        "Match id": match_id,
        "offline": game.get("offline", False),
        # Both rotations
        "Rotation": v.get("rotation", ""),
        "HRotation": h.get("rotation", ""),

        "VTeamName": v.get("name", ""),
        "HTeamName": h.get("name", ""),

        # Spreads
        "VSpread": parse_unicode_number(v.get("spread", {}).get("line")),
        "VSpreadOdds": v.get("spread", {}).get("odds", {}).get("OddsValue", ""),
        "VSpreadCircle": get_circled(v, "spread"),

        "HSpread": parse_unicode_number(h.get("spread", {}).get("line")),
        "HSpreadOdds": h.get("spread", {}).get("odds", {}).get("OddsValue", ""),
        "HSpreadCircle": get_circled(h, "spread"),

        # Moneylines (lean applied only for NCAA)
        "VMoneyline": lean_odds(v.get("moneyline", {}).get("odds", {}).get("OddsValue", "")) if sport_name == "NCAA" else clean_ml(v.get("moneyline", {}).get("odds", {}).get("OddsValue", "")),
        "VMoneylineCircle": get_circled(v, "moneyline"),

        "HMoneyline": lean_odds(h.get("moneyline", {}).get("odds", {}).get("OddsValue", "")) if sport_name == "NCAA" else clean_ml(h.get("moneyline", {}).get("odds", {}).get("OddsValue", "")),
        "HMoneylineCircle": get_circled(h, "moneyline"),

        # Totals
        "Total": parse_unicode_number(v.get("total", {}).get("line")),
        "OverOdds": v.get("total", {}).get("odds", {}).get("OddsValue", ""),
        "OverOddsCircle": get_circled(v, "total"),

        "UnderOdds": h.get("total", {}).get("odds", {}).get("OddsValue", ""),
        "UnderOddsCircle": get_circled(h, "total"),

        "DrawMoney": "",

        "SpreadLimit": limits.get("pslimit", ""),
        "MoneyLineLimit": limits.get("mllimit", ""),
        "TotalLimit": limits.get("tolimit", "")
    }