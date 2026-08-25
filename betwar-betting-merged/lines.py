# lines.py
# ─────────────────────────────────────────────────────────────
# Pure transforms: betwar.ag schedules game JSON → saveLine payload.
#
# Everything here is side-effect free so it can be unit-tested against
# captured book responses without a browser session. See test_lines.py,
# which pins the two shapes betwar.ag actually emits (verified live
# 2026-08-17 via /api/debug-schedules on the betwar-betting-merged VM).
# ─────────────────────────────────────────────────────────────


# ═══════════════════════════════════════════════════════════════
#  MAIN-LINE SELECTION
# ═══════════════════════════════════════════════════════════════
#
# betwar.ag returns the base line and its alternates in one `ls.{s,m,t}`
# array, and it uses TWO different encodings depending on the sport:
#
#   NFL/NBA style — every alternate shares the game's own `gn`, and the
#   `b` (buy-points) field distinguishes them:
#       [{b: 0,   p: 4,   o: -110},   ← main
#        {b: 0.5, p: 4.5, o: -120},
#        {b: 1.0, p: 5.0, o: -130}]
#
#   MLB runline style — every alternate is b=0, and each one is a SEPARATE
#   game number embedded in the wager id; only one of them is this game's:
#       [{b: 0, i: "0_608873559_-1.5_231_..."},
#        {b: 0, i: "0_608873555_1.5_-154_..."},  ← main (i's gn == game gn)
#        {b: 0, i: "0_608873560_2.5_-255_..."}]
#
# So neither rule alone works. Filtering on the game's own `gn` first and
# only then preferring b=0 handles both. This matters: picking by array
# position (what the betting bot's mismatch-reporting fallback does) pairs
# visitor +(-1) with home -1.5 on an MLB runline — two different lines,
# which would publish a bogus market.


def wager_id_game_number(wager_id):
    """
    Extract the game number embedded in a betwar wager id.

    Format is `{sideIdx}_{gn}_{point}_{odds}_{b}_0_0`, e.g.
    "0_608873555_1.5_-154_0_0_0" → 608873555. Returns None when the id is
    missing or not in that shape, so callers fall back to positional rules
    rather than dropping the line.
    """
    if not wager_id:
        return None
    parts = str(wager_id).split("_")
    if len(parts) < 2:
        return None
    try:
        return int(parts[1])
    except (TypeError, ValueError):
        return None


def pick_main_line(lines, game_number):
    """
    Return the main (non-alternate) line from a betwar `ls.*` array.

    Narrows to lines belonging to this game number, then prefers the b=0
    entry. Returns None for an empty array — an absent market, which the
    caller renders as 0 odds (betwar's "off the board" signal).
    """
    if not lines:
        return None

    own = [ln for ln in lines if wager_id_game_number(ln.get("i")) == game_number]
    pool = own or lines

    base = [ln for ln in pool if ln.get("b") == 0]
    return (base or pool)[0]


def _line_values(lines, game_number):
    """(point, odds) for the main line, or (0, 0) when the market is absent."""
    main = pick_main_line(lines, game_number)
    if main is None:
        return 0, 0
    return _num(main.get("p")), _int(main.get("o"))


def _num(val):
    """Coerce a handicap/total to float, collapsing missing values to 0."""
    if val is None or val == "":
        return 0
    try:
        f = float(val)
    except (TypeError, ValueError):
        return 0
    # Render whole numbers as ints so a 4.0 spread serializes as 4, matching
    # what the legacy scraper sent and what the game documents carry.
    return int(f) if f == int(f) else f


def _int(val):
    """Coerce American odds to int, collapsing missing values to 0."""
    if val is None or val == "":
        return 0
    try:
        return int(float(val))
    except (TypeError, ValueError):
        return 0


# ═══════════════════════════════════════════════════════════════
#  GAME TIME
# ═══════════════════════════════════════════════════════════════

def format_game_time(raw):
    """
    Convert betwar's 24-hour time-of-day ("20:20:00") to the 12-hour Eastern
    wall-clock string the saveLine endpoint requires ("8:20 PM").

    core-api's convertSugarFreeTimeToUTC only parses `H:MM AM/PM` and returns
    null for anything else — a null there drops the whole update — so this is
    the one field where format matters more than precision. Hours are NOT
    zero-padded (matching the "9:00 PM" examples the endpoint accepts);
    minutes are.

    Returns "" when the input is unparseable, which the caller treats as a
    reason to skip the game rather than post an update core-api will reject.
    """
    if not raw:
        return ""
    parts = str(raw).strip().split(":")
    if len(parts) < 2:
        return ""
    try:
        hours = int(parts[0])
        minutes = int(parts[1])
    except (TypeError, ValueError):
        return ""
    if not (0 <= hours <= 23 and 0 <= minutes <= 59):
        return ""

    period = "AM" if hours < 12 else "PM"
    hour12 = hours % 12
    if hour12 == 0:
        hour12 = 12
    return f"{hour12}:{minutes:02d} {period}"


# ═══════════════════════════════════════════════════════════════
#  LIMITS
# ═══════════════════════════════════════════════════════════════

def _limits_from(source, key_map):
    """{payload_key: int} for positive numeric entries of `source`."""
    limits = {}
    for payload_key, book_key in key_map:
        value = (source or {}).get(book_key)
        if isinstance(value, (int, float)) and value > 0:
            limits[payload_key] = int(value)
    return limits


def early_limits(game):
    """
    Per-market limits from betwar's early-limit block, or {} when none apply.

    `ela` is present and `ela.ela` true only while a game is under early
    limits ("Early limits in effect until 9:00AM ET the day of the game");
    it is null once normal limits take over.
    """
    ela = game.get("ela")
    if not isinstance(ela, dict) or not ela.get("ela"):
        return {}

    return _limits_from(ela, (
        ("MoneyLineLimit", "elm"),
        ("SpreadLimit", "els"),
        ("TotalLimit", "elt"),
    ))


def game_limits(game, board_lmt=None):
    """
    The effective per-market limits for one game.

    Resolution mirrors how the book itself applies limits:

      1. Early limits (`game.ela`, active only while `ela.ela` is true) win.
      2. Otherwise the board header's `lmt` block (`sc.lmt`) carries the
         NORMAL limits as `m`/`s`/`t` — the numbers that apply to every
         game on the board once its early window lapses.
      3. With neither, publish nothing and core-api falls back to its
         BETWAR_LIMIT default.

    The sub-$2 sentinel: boards this account cannot bet report every limit
    as 1 (verified: golf 561/562, Australia soccer 250). Those pass through
    unchanged — a $1 limit is honest, and downstream sizing rounds it to
    nothing — but they should never reach here anyway, since ODDS_BOARDS
    only lists boards with real limits.
    """
    early = early_limits(game)
    if early:
        return early

    return _limits_from(board_lmt, (
        ("MoneyLineLimit", "m"),
        ("SpreadLimit", "s"),
        ("TotalLimit", "t"),
    ))


# ═══════════════════════════════════════════════════════════════
#  PAYLOAD
# ═══════════════════════════════════════════════════════════════

def build_save_line_data(game, sport, board_lmt=None):
    """
    Render one betwar.ag game as a `data` block for /lines/json/saveLine.

    `sport` must be a key of core-api's betWarSportTypes map — anything else
    is dropped upstream with "Skipping unsupported sport/rotation".

    `board_lmt` is the board header's `sc.lmt` block; it supplies the NORMAL
    per-market limits for games whose early window has lapsed (see
    game_limits). Omitting it preserves the old behavior: early limits only,
    core-api's BETWAR_LIMIT default otherwise.

    Returns None when the game can't be published: fewer than two sides, no
    away rotation number (core-api matches games on it), no game number
    (which becomes `Match id`, the id the betting bot matches on), or an
    unparseable start time.

    Note the omissions, which are deliberate:
      - No `source` key. core-api routes a payload with source='lineManager'
        down a branch that REQUIRES pre-existing cached metadata, and
        source='kiblStream' down one explicitly forbidden from authoring
        limits or match_id. This scraper is the primary source, so it must
        look like neither.
      - No circle flags. betwar.ag's schedules API carries no circled signal
        we have identified, and core-api reads a missing flag as "not
        circled". Publishing a guessed `false` and publishing nothing are the
        same wire result here, so this is a known gap, not a silent default.
    """
    ts = game.get("ts") or []
    if len(ts) < 2:
        return None

    game_number = game.get("gn")
    if game_number is None:
        return None

    visitor, home = ts[0], ts[1]

    rotation = visitor.get("rn")
    if rotation in (None, ""):
        return None

    game_date = format_game_time(game.get("t"))
    if not game_date:
        return None

    v_lines = visitor.get("ls") or {}
    h_lines = home.get("ls") or {}

    v_spread, v_spread_odds = _line_values(v_lines.get("s"), game_number)
    h_spread, h_spread_odds = _line_values(h_lines.get("s"), game_number)
    _, v_moneyline = _line_values(v_lines.get("m"), game_number)
    _, h_moneyline = _line_values(h_lines.get("m"), game_number)
    over_total, over_odds = _line_values(v_lines.get("t"), game_number)
    under_total, under_odds = _line_values(h_lines.get("t"), game_number)

    # Over and under should quote the same number; if only one side is up,
    # take whichever we have so the market still publishes.
    total = over_total or under_total

    data = {
        "Match id": game_number,
        "Sport": sport,
        "Rotation": rotation,
        "HRotation": home.get("rn", ""),
        "gameDate": game_date,
        "VTeamName": visitor.get("n", ""),
        "HTeamName": home.get("n", ""),
        # `ob` is betwar's off-the-board flag; core-api zeroes every line for
        # the game when offline is true, which is exactly the intent.
        "offline": bool(game.get("ob")),
        "VSpread": v_spread,
        "VSpreadOdds": v_spread_odds,
        "HSpread": h_spread,
        "HSpreadOdds": h_spread_odds,
        "VMoneyline": v_moneyline,
        "HMoneyline": h_moneyline,
        "Total": total,
        "OverOdds": over_odds,
        "UnderOdds": under_odds,
    }
    data.update(game_limits(game, board_lmt))
    return data


# ═══════════════════════════════════════════════════════════════
#  CHANGE DETECTION
# ═══════════════════════════════════════════════════════════════

# Only the priced fields decide whether a game is worth re-posting. Team
# names and rotations are static, and comparing the whole payload would
# re-post every game whenever a limit block flips.
_PRICED_FIELDS = (
    "VSpread", "VSpreadOdds",
    "HSpread", "HSpreadOdds",
    "VMoneyline", "HMoneyline",
    "Total", "OverOdds", "UnderOdds",
    "offline",
    "MoneyLineLimit", "SpreadLimit", "TotalLimit",
)


def price_signature(data):
    """Hashable snapshot of the fields that justify a saveLine POST."""
    return tuple(data.get(field) for field in _PRICED_FIELDS)


def is_off_the_board(data):
    """
    True when every market on the game is priced at 0.

    Worth logging loudly: it usually means the book pulled the game, but it
    also looks identical to a parse regression that zeroed everything.
    """
    return all(
        data.get(field) == 0
        for field in ("VMoneyline", "HMoneyline", "VSpreadOdds", "HSpreadOdds", "OverOdds", "UnderOdds")
    )
