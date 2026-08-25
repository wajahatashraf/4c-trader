# test_lines.py
# ─────────────────────────────────────────────────────────────
# Pins lines.py against the two line encodings betwar.ag actually emits.
# Both fixtures are verbatim captures taken 2026-08-17 from
# /api/debug-schedules on the live betwar-betting-merged VM.
#
#   python3 -m pytest betwar-scraper/test_lines.py -q
# ─────────────────────────────────────────────────────────────

from lines import (
    build_save_line_data,
    early_limits,
    format_game_time,
    game_limits,
    is_off_the_board,
    pick_main_line,
    price_signature,
    wager_id_game_number,
)


# NFL — alternates share the game's gn and are separated by `b`.
NFL_GAME = {
    "gn": 602633328,
    "n": "New England Patriots @ Seattle Seahawks (NBC)",
    "t": "20:20:00",
    "ob": False,
    "ela": {
        "ela": True, "elm": 200, "els": 200, "elt": 200, "eltt": 200,
        "msg": "Early limits in effect until 9:00AM ET the day of the game",
    },
    "ts": [
        {
            "n": "New England Patriots", "m": "Patriots", "rn": 451, "l": 20,
            "ls": {
                "s": [
                    {"b": 0, "i": "0_602633328_4_-110_0_0_0", "o": -110, "p": 4},
                    {"b": 0.5, "i": "0_602633328_4.5_-120_0.5_0_0", "o": -120, "p": 4.5},
                    {"b": 1.0, "i": "0_602633328_5.0_-130_1.0_0_0", "o": -130, "p": 5.0},
                ],
                "m": [{"b": 0, "i": "2_602633328_0_170_0_0_0", "o": 170, "p": 0}],
                "t": [
                    {"b": -1.0, "i": "4_602633328_42.5_-130_-1.0_0_0", "o": -130, "p": 42.5},
                    {"b": -0.5, "i": "4_602633328_43.0_-120_-0.5_0_0", "o": -120, "p": 43.0},
                    {"b": 0, "i": "4_602633328_43.5_-110_0_0_0", "o": -110, "p": 43.5},
                ],
            },
        },
        {
            "n": "Seattle Seahawks", "m": "Seahawks", "rn": 452, "l": 30,
            "ls": {
                "s": [
                    {"b": 0, "i": "1_602633328_-4_-110_0_0_0", "o": -110, "p": -4},
                    {"b": 0.5, "i": "1_602633328_-3.5_-120_0.5_0_0", "o": -120, "p": -3.5},
                    {"b": 1.0, "i": "1_602633328_-3.0_-150_1.0_0_0", "o": -150, "p": -3.0},
                ],
                "m": [{"b": 0, "i": "3_602633328_0_-199_0_0_0", "o": -199, "p": 0}],
                "t": [
                    {"b": 0, "i": "5_602633328_43.5_-110_0_0_0", "o": -110, "p": 43.5},
                    {"b": 0.5, "i": "5_602633328_44.0_-120_0.5_0_0", "o": -120, "p": 44.0},
                    {"b": 1.0, "i": "5_602633328_44.5_-130_1.0_0_0", "o": -130, "p": 44.5},
                ],
            },
        },
    ],
}

# MLB — every runline alternate is b=0 and carries its OWN game number.
MLB_GAME = {
    "gn": 608873555,
    "n": "Baltimore Orioles (61-63) @ Tampa Bay Rays (74-49)",
    "t": "18:05:00",
    "ob": False,
    "ela": None,
    "ts": [
        {
            "n": "Baltimore Orioles", "rn": 911, "l": 82,
            "ls": {
                "s": [
                    {"b": 0, "i": "0_608873559_-1.5_231_0_0_0", "o": 231, "p": -1.5},
                    {"b": 0, "i": "0_608873557_-1_193_0_0_0", "o": 193, "p": -1},
                    {"b": 0, "i": "0_608873558_1_-110_0_0_0", "o": -110, "p": 1},
                    {"b": 0, "i": "0_608873555_1.5_-154_0_0_0", "o": -154, "p": 1.5},
                    {"b": 0, "i": "0_608873560_2.5_-255_0_0_0", "o": -255, "p": 2.5},
                ],
                "m": [{"b": 0, "i": "2_608873555_0_145_0_0_0", "o": 145, "p": 0}],
                "t": [{"b": 0, "i": "4_608873555_7.5_-118_0_0_0", "o": -118, "p": 7.5}],
            },
        },
        {
            "n": "Tampa Bay Rays", "rn": 912, "l": 106,
            "ls": {
                "s": [
                    {"b": 0, "i": "1_608873560_-2.5_204_0_0_0", "o": 204, "p": -2.5},
                    {"b": 0, "i": "1_608873555_-1.5_132_0_0_0", "o": 132, "p": -1.5},
                    {"b": 0, "i": "1_608873558_-1_-110_0_0_0", "o": -110, "p": -1},
                    {"b": 0, "i": "1_608873557_1_-240_0_0_0", "o": -240, "p": 1},
                    {"b": 0, "i": "1_608873559_1.5_-290_0_0_0", "o": -290, "p": 1.5},
                ],
                "m": [{"b": 0, "i": "3_608873555_0_-160_0_0_0", "o": -160, "p": 0}],
                "t": [{"b": 0, "i": "5_608873555_7.5_-102_0_0_0", "o": -102, "p": 7.5}],
            },
        },
    ],
}


# ── wager id parsing ──────────────────────────────────────────

def test_wager_id_game_number_extracts_the_second_segment():
    assert wager_id_game_number("0_608873555_1.5_-154_0_0_0") == 608873555


def test_wager_id_game_number_tolerates_junk():
    assert wager_id_game_number(None) is None
    assert wager_id_game_number("") is None
    assert wager_id_game_number("nounderscores") is None
    assert wager_id_game_number("0_notanumber_1.5") is None


# ── main-line selection ───────────────────────────────────────

def test_picks_b_zero_when_alternates_share_the_game_number():
    """NFL style: all three spreads are this game; `b` picks the main one."""
    spreads = NFL_GAME["ts"][0]["ls"]["s"]
    assert pick_main_line(spreads, 602633328)["p"] == 4


def test_picks_own_game_number_when_every_alternate_is_b_zero():
    """MLB style: b can't discriminate, the embedded gn can."""
    spreads = MLB_GAME["ts"][0]["ls"]["s"]
    main = pick_main_line(spreads, 608873555)
    assert (main["p"], main["o"]) == (1.5, -154)


def test_runline_sides_pair_with_each_other():
    """
    The regression this rule exists to prevent: visitor and home must quote
    the same line with opposite signs. Positional selection returns
    visitor -1 against home -1.5 here, which is two different markets.
    """
    v = pick_main_line(MLB_GAME["ts"][0]["ls"]["s"], 608873555)
    h = pick_main_line(MLB_GAME["ts"][1]["ls"]["s"], 608873555)
    assert v["p"] == -h["p"]


def test_absent_market_returns_none():
    assert pick_main_line([], 1) is None
    assert pick_main_line(None, 1) is None


# ── game time ─────────────────────────────────────────────────

def test_format_game_time_renders_endpoint_shape():
    assert format_game_time("20:20:00") == "8:20 PM"
    assert format_game_time("18:05:00") == "6:05 PM"
    assert format_game_time("09:30:00") == "9:30 AM"


def test_format_game_time_handles_noon_and_midnight():
    assert format_game_time("12:00:00") == "12:00 PM"
    assert format_game_time("00:15:00") == "12:15 AM"


def test_format_game_time_rejects_unparseable_input():
    for bad in (None, "", "tbd", "25:00:00", "12:99:00"):
        assert format_game_time(bad) == ""


# ── limits ────────────────────────────────────────────────────

def test_early_limits_published_when_in_effect():
    assert early_limits(NFL_GAME) == {
        "MoneyLineLimit": 200, "SpreadLimit": 200, "TotalLimit": 200,
    }


def test_no_limits_published_when_early_limits_are_off():
    """core-api's BETWAR_LIMIT default must win, so we send nothing."""
    assert early_limits(MLB_GAME) == {}
    assert early_limits({"ela": {"ela": False, "elm": 200}}) == {}


# Board header limits, as served live 2026-08-25 for MLB board 1.
MLB_BOARD_LMT = {
    "m": 10000, "s": 5000, "t": 3000, "tt": 500, "c": 2000,
    "el_m": 200, "el_s": 300, "el_t": 200, "el_tt": 200,
    "el_h": 10, "el_d": False, "el_ugt": False,
    "cl_m": 0, "cl_s": 0, "cl_t": 0, "cl_tt": 0,
    "cl_h": 9, "cl_d": True, "cl_ugt": False,
    "im": False, "is": False, "it": False, "itt": False,
}


def test_game_limits_uses_board_lmt_when_early_window_lapsed():
    """A today-game (no ela) publishes the board's NORMAL limits."""
    assert game_limits(MLB_GAME, MLB_BOARD_LMT) == {
        "MoneyLineLimit": 10000, "SpreadLimit": 5000, "TotalLimit": 3000,
    }


def test_game_limits_early_block_beats_board_lmt():
    """While ela.ela is true the early numbers win over the header."""
    assert game_limits(NFL_GAME, MLB_BOARD_LMT) == {
        "MoneyLineLimit": 200, "SpreadLimit": 200, "TotalLimit": 200,
    }


def test_game_limits_inactive_ela_falls_through_to_board_lmt():
    """ela present but ela.ela false = configured-not-active → header wins."""
    game = {"ela": {"ela": False, "elm": 200}}
    assert game_limits(game, MLB_BOARD_LMT) == {
        "MoneyLineLimit": 10000, "SpreadLimit": 5000, "TotalLimit": 3000,
    }


def test_game_limits_without_header_preserves_old_behavior():
    """No ela and no header → {} so core-api's default still wins."""
    assert game_limits(MLB_GAME) == {}
    assert game_limits(MLB_GAME, None) == {}


def test_game_limits_dollar_one_sentinel_passes_through():
    """A not-permitted board ($1 limits) publishes honestly rather than 0."""
    assert game_limits(MLB_GAME, {"m": 1, "s": 1, "t": 1}) == {
        "MoneyLineLimit": 1, "SpreadLimit": 1, "TotalLimit": 1,
    }


def test_payload_carries_board_limits_for_today_game():
    data = build_save_line_data(MLB_GAME, "MLB", MLB_BOARD_LMT)
    assert data["MoneyLineLimit"] == 10000
    assert data["SpreadLimit"] == 5000
    assert data["TotalLimit"] == 3000


def test_limit_transition_changes_price_signature():
    """When ela lapses (early → normal limits) the signature must change so
    the game re-posts even if no price moved — that re-post is what carries
    the big limits to core-api at 10:00 AM ET."""
    early = build_save_line_data(NFL_GAME, "NFL", MLB_BOARD_LMT)
    ela_lapsed = {k: v for k, v in NFL_GAME.items() if k != "ela"}
    normal = build_save_line_data(ela_lapsed, "NFL", MLB_BOARD_LMT)
    assert price_signature(early) != price_signature(normal)


# ── payload ───────────────────────────────────────────────────

def test_nfl_payload():
    data = build_save_line_data(NFL_GAME, "NFL")
    assert data["Match id"] == 602633328
    assert data["Sport"] == "NFL"
    assert data["Rotation"] == 451
    assert data["HRotation"] == 452
    assert data["gameDate"] == "8:20 PM"
    assert data["offline"] is False
    assert (data["VSpread"], data["VSpreadOdds"]) == (4, -110)
    assert (data["HSpread"], data["HSpreadOdds"]) == (-4, -110)
    assert (data["VMoneyline"], data["HMoneyline"]) == (170, -199)
    assert (data["Total"], data["OverOdds"], data["UnderOdds"]) == (43.5, -110, -110)
    assert data["SpreadLimit"] == 200


def test_mlb_payload_uses_the_true_runline():
    data = build_save_line_data(MLB_GAME, "MLB")
    assert data["Match id"] == 608873555
    assert data["Rotation"] == 911
    assert data["gameDate"] == "6:05 PM"
    assert (data["VSpread"], data["VSpreadOdds"]) == (1.5, -154)
    assert (data["HSpread"], data["HSpreadOdds"]) == (-1.5, 132)
    assert (data["VMoneyline"], data["HMoneyline"]) == (145, -160)
    assert (data["Total"], data["OverOdds"], data["UnderOdds"]) == (7.5, -118, -102)
    assert "SpreadLimit" not in data


def test_payload_never_carries_a_source_key():
    """
    source='lineManager' and source='kiblStream' both route core-api away
    from the primary-scraper branch that authors match_id and limits.
    """
    assert "source" not in build_save_line_data(NFL_GAME, "NFL")


def test_offline_game_is_flagged():
    game = dict(MLB_GAME, ob=True)
    assert build_save_line_data(game, "MLB")["offline"] is True


def test_missing_market_publishes_zeroes():
    """Zero is betwar's off-the-board signal, not a dropped field."""
    game = {
        "gn": 1, "t": "19:00:00",
        "ts": [
            {"n": "A", "rn": 701, "ls": {"m": [{"b": 0, "i": "2_1_0_120_0_0_0", "o": 120, "p": 0}]}},
            {"n": "B", "rn": 702, "ls": {"m": [{"b": 0, "i": "3_1_0_-140_0_0_0", "o": -140, "p": 0}]}},
        ],
    }
    data = build_save_line_data(game, "NBA")
    assert (data["VMoneyline"], data["HMoneyline"]) == (120, -140)
    assert (data["VSpread"], data["VSpreadOdds"]) == (0, 0)
    assert (data["Total"], data["OverOdds"], data["UnderOdds"]) == (0, 0, 0)


def test_unpublishable_games_are_dropped():
    assert build_save_line_data({"gn": 1, "t": "19:00:00", "ts": []}, "NBA") is None
    assert build_save_line_data(dict(NFL_GAME, gn=None), "NFL") is None
    assert build_save_line_data(dict(NFL_GAME, t="tbd"), "NFL") is None

    no_rotation = dict(NFL_GAME)
    no_rotation["ts"] = [dict(NFL_GAME["ts"][0], rn=None), NFL_GAME["ts"][1]]
    assert build_save_line_data(no_rotation, "NFL") is None


# ── change detection ──────────────────────────────────────────

def test_price_signature_ignores_static_fields():
    a = build_save_line_data(NFL_GAME, "NFL")
    b = build_save_line_data(NFL_GAME, "NFL")
    b["VTeamName"] = "Renamed Somewhere Upstream"
    assert price_signature(a) == price_signature(b)


def test_price_signature_catches_an_odds_move():
    a = build_save_line_data(NFL_GAME, "NFL")
    b = dict(a, HMoneyline=-205)
    assert price_signature(a) != price_signature(b)


def test_off_the_board_detection():
    live = build_save_line_data(NFL_GAME, "NFL")
    assert not is_off_the_board(live)

    dead = dict(live, VMoneyline=0, HMoneyline=0, VSpreadOdds=0,
                HSpreadOdds=0, OverOdds=0, UnderOdds=0)
    assert is_off_the_board(dead)
