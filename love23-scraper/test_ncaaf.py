"""NCAAF wiring tests for the Love23 scraper: league discovery by label, the
hours-to-post gate, and the per-sport limit policy.

Run:  python3 -m pytest test_ncaaf.py   (needs requests + psutil importable)
"""

import os
import sys
import time
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import helper  # noqa: E402
import main    # noqa: E402


def _date(hours_from_now):
    return (datetime.now(timezone.utc) + timedelta(hours=hours_from_now)).strftime("%Y-%m-%d %H:%M")


def _ts(hours_from_now):
    return int(time.time() + hours_from_now * 3600)


# idLeague 2 is the row exactly as atl123 returned it on 2026-08-28; the rest
# are the shapes Paradise/betwar-style DGS books use for derivative boards.
LEAGUES = [
    {"idLeague": 1,   "rowDescription": "FOOTBALL",   "leagueDescription": "NFL"},
    {"idLeague": 2,   "shortDescription": "NCAA FOOTBALL", "rowDescription": "FOOTBALL",
                      "leagueDescription": "NCAA", "idSport": "CFB  "},
    {"idLeague": 3,   "rowDescription": "BASKETBALL", "leagueDescription": "NBA"},
    {"idLeague": 4,   "rowDescription": "BASKETBALL", "leagueDescription": "COLLEGE BASKETBALL"},
    {"idLeague": 96,  "rowDescription": "FOOTBALL",   "leagueDescription": "COLLEGE FOOTBALL 1ST HALF"},
    {"idLeague": 97,  "rowDescription": "FOOTBALL",   "leagueDescription": "NCAA FOOTBALL 2H"},
    {"idLeague": 300, "rowDescription": "FOOTBALL",   "leagueDescription": "College Football - Extra"},
    {"idLeague": 301, "rowDescription": "FOOTBALL",   "leagueDescription": "College Football - FCS"},
    {"idLeague": 302, "rowDescription": "FOOTBALL",   "leagueDescription": "College Football - Playoffs"},
    {"idLeague": 303, "rowDescription": "FOOTBALL",   "leagueDescription": "College Football - Bowls"},
    {"idLeague": 400, "rowDescription": "FOOTBALL",   "leagueDescription": "NCAAF PROPS"},
    {"idLeague": 401, "rowDescription": "FOOTBALL",   "leagueDescription": "NCAAF FUTURES"},
    {"idLeague": 402, "rowDescription": "FOOTBALL",   "leagueDescription": "NCAAFB -- LIVE QUARTERS"},
    {"idLeague": 403, "rowDescription": "FOOTBALL",   "leagueDescription": "College Football Team Totals"},
    {"idLeague": 404, "rowDescription": "FOOTBALL",   "leagueDescription": "College Football - Heisman"},
    {"idLeague": 405, "rowDescription": "FOOTBALL",   "leagueDescription": "College Football Player Props"},
    {"idLeague": 500, "rowDescription": "COLLEGE FOOTBALL", "leagueDescription": "FBS"},
    {"idLeague": 501, "rowDescription": "FOOTBALL", "leagueDescription": "EXTRA GAMES", "idSport": "CFB"},
    {"idLeague": 502, "rowDescription": "FOOTBALL", "leagueDescription": "EXTRA", "shortDescription": "NCAA FOOTBALL 1H"},
    {"idLeague": 600, "rowDescription": "SOCCER",     "leagueDescription": "NCAA SOCCER"},
    {"idLeague": None, "rowDescription": "FOOTBALL",  "leagueDescription": "COLLEGE FOOTBALL"},
    "garbage",
]
EXPECTED_IDS = {2, 300, 301, 302, 303, 500, 501}


# ── discovery ─────────────────────────────────────────────────

def test_discovery_picks_game_boards_only():
    found = helper.ncaaf_leagues_from(LEAGUES)
    assert set(found) == EXPECTED_IDS
    assert found[300] == "College Football - Extra"
    assert found[2] == "NCAA"


def test_discovery_matches_the_live_atl123_row_alone():
    live = [{"idLeague": 2, "shortDescription": "NCAA FOOTBALL", "rowDescription": "FOOTBALL",
             "leagueDescription": "NCAA", "idSport": "CFB  "}]
    assert helper.ncaaf_leagues_from(live) == {2: "NCAA"}
    assert helper.NCAAF_LEAGUE_ID == 2
    assert main.LEAGUE_MAP[2]["name"] == "NCAAF"


def test_discovery_empty_inputs():
    assert helper.ncaaf_leagues_from([]) == {}
    assert helper.ncaaf_leagues_from(None) == {}
    assert helper.ncaaf_leagues_from([{"idLeague": 1, "rowDescription": "FOOTBALL", "leagueDescription": "NFL"}]) == {}


def test_football_row_labels_lists_every_football_league():
    labels = helper.football_row_labels(LEAGUES)
    assert "1: NFL / None" in labels
    assert "2: NCAA / NCAA FOOTBALL" in labels
    assert not any(l.startswith("3:") for l in labels)


class FakeAPI:
    def __init__(self, leagues=None, exc=None, sched=None):
        self._leagues = leagues
        self._exc = exc
        self._sched = sched
        self.leagues_calls = 0

    def leagues(self):
        self.leagues_calls += 1
        if self._exc:
            raise self._exc
        return self._leagues

    def schedule(self, league_ids="", timeout=20):
        return self._sched


def _base_map():
    """What main() starts from: the hardcoded map incl. the verified NCAAF id."""
    return {
        5: {"name": "MLB", "row": "BASEBALL", "short": "MLB", "idSport": ""},
        2: dict(main.LEAGUE_MAP[2]),
    }


def _ncaaf_ids(league_map):
    return {lid for lid, v in league_map.items() if v["name"] == "NCAAF"}


def test_refresh_adds_new_boards_next_to_the_verified_id(monkeypatch):
    monkeypatch.setattr(main, "NCAAF_LEAGUE_IDS", "")
    league_map = _base_map()
    assert main.refresh_ncaaf_league_map(FakeAPI(LEAGUES), league_map) is True
    assert _ncaaf_ids(league_map) == EXPECTED_IDS
    assert league_map[5]["name"] == "MLB"                       # untouched
    assert league_map[2] == main.LEAGUE_MAP[2]                  # verified entry untouched
    assert league_map[300]["label"] == "College Football - Extra"


def test_refresh_is_a_noop_when_the_book_lists_only_the_verified_board(monkeypatch):
    monkeypatch.setattr(main, "NCAAF_LEAGUE_IDS", "")
    live = [{"idLeague": 2, "shortDescription": "NCAA FOOTBALL", "rowDescription": "FOOTBALL",
             "leagueDescription": "NCAA", "idSport": "CFB  "}]
    league_map = _base_map()
    assert main.refresh_ncaaf_league_map(FakeAPI(live), league_map) is False
    assert _ncaaf_ids(league_map) == {2}


def test_refresh_never_removes_the_verified_id(monkeypatch):
    monkeypatch.setattr(main, "NCAAF_LEAGUE_IDS", "")
    for api in (FakeAPI(exc=RuntimeError("boom")),
                FakeAPI([{"idLeague": 1, "rowDescription": "FOOTBALL", "leagueDescription": "NFL"}]),
                FakeAPI([])):
        league_map = _base_map()
        assert main.refresh_ncaaf_league_map(api, league_map) is False
        assert _ncaaf_ids(league_map) == {2}


def test_refresh_pin_replaces_the_set_without_touching_the_api(monkeypatch):
    monkeypatch.setattr(main, "NCAAF_LEAGUE_IDS", "7, 8")
    api = FakeAPI(exc=RuntimeError("must not be called"))
    league_map = _base_map()
    assert main.refresh_ncaaf_league_map(api, league_map) is True
    assert api.leagues_calls == 0
    assert _ncaaf_ids(league_map) == {7, 8}
    assert league_map[5]["name"] == "MLB"


def test_refresh_pin_skips_malformed_entries(monkeypatch):
    monkeypatch.setattr(main, "NCAAF_LEAGUE_IDS", "7,abc, ,9")
    league_map = _base_map()
    assert main.refresh_ncaaf_league_map(FakeAPI(), league_map) is True
    assert _ncaaf_ids(league_map) == {7, 9}


def test_refresh_all_malformed_pin_keeps_the_verified_id(monkeypatch):
    monkeypatch.setattr(main, "NCAAF_LEAGUE_IDS", "abc")
    league_map = _base_map()
    assert main.refresh_ncaaf_league_map(FakeAPI(), league_map) is False
    assert _ncaaf_ids(league_map) == {2}


# ── limit policy ──────────────────────────────────────────────

def _schema(sport, **limits):
    base = {
        "Sport": sport,
        "VSpreadLimit": "", "HSpreadLimit": "",
        "VMoneyLineLimit": "", "HMoneyLineLimit": "",
        "VTotalLimit": "", "HTotalLimit": "",
        "DrawMoneyLimit": "",
    }
    base.update(limits)
    return base


def test_limits_cap_fill_and_keep_zero():
    s = _schema("NCAAF", VMoneyLineLimit=25000, HMoneyLineLimit=8000,
                HSpreadLimit=12000, VTotalLimit=6000, HTotalLimit=0)
    helper.apply_sport_limits(s)
    assert s["VMoneyLineLimit"] == 10000      # capped
    assert s["HMoneyLineLimit"] == 8000       # book's lower number wins
    assert s["VSpreadLimit"] == 10000         # compile silent → policy
    assert s["HSpreadLimit"] == 10000         # capped
    assert s["VTotalLimit"] == 5000           # capped
    assert s["HTotalLimit"] == 0              # zeroed by the book stays zero
    assert s["DrawMoneyLimit"] == ""          # not a policy market
    assert all(isinstance(s[f], int) for f in ("VMoneyLineLimit", "VSpreadLimit", "VTotalLimit"))


def test_limits_untouched_for_other_sports():
    s = _schema("MLB", VMoneyLineLimit=25000)
    helper.apply_sport_limits(s)
    assert s["VMoneyLineLimit"] == 25000
    assert s["VSpreadLimit"] == ""


def test_limits_idempotent():
    s = _schema("NCAAF", VMoneyLineLimit=25000)
    helper.apply_sport_limits(s)
    snapshot = dict(s)
    helper.apply_sport_limits(s)
    assert s == snapshot


def test_policy_numbers():
    assert helper.SPORT_LIMITS["NCAAF"] == {"moneyline": 10000, "spread": 10000, "total": 5000}
    assert helper.SPORT_POST_WINDOW_HOURS["NCAAF"] == 4


# ── hours-to-post gate ────────────────────────────────────────

def test_window_gates_only_far_ncaaf_games():
    assert helper.within_post_window({"Sport": "NCAAF", "gameDate": _date(5)}) is False
    assert helper.within_post_window({"Sport": "NCAAF", "gameDate": _date(3.5)}) is True
    assert helper.within_post_window({"Sport": "NCAAF", "gameDate": _date(-0.5)}) is True   # started
    assert helper.within_post_window({"Sport": "NCAAF", "gameDate": ""}) is True            # no date: publish
    assert helper.within_post_window({"Sport": "NCAAF", "gameDate": "garbage"}) is True
    assert helper.within_post_window({"Sport": "MLB", "gameDate": _date(30)}) is True       # no window


def _game(gid, hours, rot=101):
    return {"id": gid, "rot": rot, "vtm": f"V{gid}", "htm": f"H{gid}", "kickoff": _ts(hours),
            "link": 1, "ap": -3.5, "apm": -110, "hp": 3.5, "hpm": -110,
            "am": -160, "hm": 140, "ou": 48.5, "om": -110, "um": -110}


def _league_map():
    return {
        2: {"name": "NCAAF", "row": "FOOTBALL", "short": "NCAAF", "idSport": ""},
        5: {"name": "MLB", "row": "BASEBALL", "short": "MLB", "idSport": ""},
    }


def test_batched_fetch_holds_far_ncaaf_games():
    sched = [
        {"id": 2, "name": "COLLEGE FOOTBALL", "groups": [{"games": [_game(1, 5), _game(2, 3)]}]},
        {"id": 5, "name": "MLB", "groups": [{"games": [_game(3, 30, rot=901)]}]},
    ]
    skip_state = {}
    results, raw = main.fetch_all_schedules_batched(FakeAPI(sched=sched), _league_map(), skip_state)
    assert set(results["NCAAF"]) == {"2"}            # 5h-out game held
    assert set(results["MLB"]) == {"3"}              # no window for MLB
    assert "1" not in raw and "2" in raw and "3" in raw
    assert results["NCAAF"]["2"]["Sport"] == "NCAAF"
    assert skip_state["NCAAF"]["empty_count"] == 0


def test_batched_fetch_all_held_is_not_an_empty_board():
    sched = [{"id": 2, "name": "COLLEGE FOOTBALL", "groups": [{"games": [_game(1, 10), _game(2, 26)]}]}]
    skip_state = {}
    results, raw = main.fetch_all_schedules_batched(FakeAPI(sched=sched), _league_map(), skip_state)
    assert "NCAAF" not in results
    assert skip_state["NCAAF"]["empty_count"] == 0   # held ≠ empty: no skip cycle
    assert raw == {}


def test_batched_fetch_logs_hold_only_when_the_count_changes(capsys):
    sched = [{"id": 2, "name": "COLLEGE FOOTBALL", "groups": [{"games": [_game(1, 10), _game(2, 26)]}]}]
    main._held_last_logged.clear()
    api = FakeAPI(sched=sched)
    for _ in range(3):
        main.fetch_all_schedules_batched(api, _league_map(), {})
    assert capsys.readouterr().out.count("game(s) held") == 1
    sched[0]["groups"][0]["games"].append(_game(3, 30))
    main.fetch_all_schedules_batched(api, _league_map(), {})
    assert "3 game(s) held" in capsys.readouterr().out
    sched[0]["groups"][0]["games"].clear()
    main.fetch_all_schedules_batched(api, _league_map(), {})
    assert "0 game(s) held" in capsys.readouterr().out


def test_batched_fetch_truly_empty_board_still_counts():
    sched = [{"id": 2, "name": "COLLEGE FOOTBALL", "groups": [{"games": []}]}]
    skip_state = {}
    main.fetch_all_schedules_batched(FakeAPI(sched=sched), _league_map(), skip_state)
    assert skip_state["NCAAF"]["empty_count"] == 1


if __name__ == "__main__":
    import pytest
    sys.exit(pytest.main([__file__, "-q"]))
