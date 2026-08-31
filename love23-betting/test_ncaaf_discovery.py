"""NCAAF league discovery tests for the Love23 betting server (config.py).

Run:  python3 -m pytest test_ncaaf_discovery.py
"""

import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import config  # noqa: E402


# idLeague 2 is the row exactly as atl123 returned it on 2026-08-28.
LIVE_ROW = {"idLeague": 2, "shortDescription": "NCAA FOOTBALL", "rowDescription": "FOOTBALL",
            "leagueDescription": "NCAA", "idSport": "CFB  "}
LEAGUES = [
    {"idLeague": 1,   "rowDescription": "FOOTBALL",   "leagueDescription": "NFL"},
    LIVE_ROW,
    {"idLeague": 4,   "rowDescription": "BASKETBALL", "leagueDescription": "COLLEGE BASKETBALL"},
    {"idLeague": 96,  "rowDescription": "FOOTBALL",   "leagueDescription": "COLLEGE FOOTBALL 1ST HALF"},
    {"idLeague": 300, "rowDescription": "FOOTBALL",   "leagueDescription": "College Football - Extra"},
    {"idLeague": 302, "rowDescription": "FOOTBALL",   "leagueDescription": "College Football - Playoffs"},
    {"idLeague": 400, "rowDescription": "FOOTBALL",   "leagueDescription": "NCAAF PROPS"},
    {"idLeague": 402, "rowDescription": "FOOTBALL",   "leagueDescription": "NCAAFB -- LIVE QUARTERS"},
    {"idLeague": 500, "rowDescription": "COLLEGE FOOTBALL", "leagueDescription": "FBS"},
    {"idLeague": 501, "rowDescription": "FOOTBALL",   "leagueDescription": "EXTRA GAMES", "idSport": "CFB"},
    {"idLeague": 502, "rowDescription": "FOOTBALL",   "leagueDescription": "EXTRA", "shortDescription": "NCAA FOOTBALL 1H"},
]


class FakeClient:
    def __init__(self, leagues=None, exc=None):
        self._leagues = leagues
        self._exc = exc
        self.calls = 0

    def leagues(self):
        self.calls += 1
        if self._exc:
            raise self._exc
        return self._leagues


def _reset(monkeypatch):
    monkeypatch.setattr(config, "NCAAF_PINNED", False)
    config.LEAGUE_CONFIGS["NCAAF"] = "2"


def test_verified_id_is_hardcoded():
    assert config.LEAGUE_CONFIGS["NCAAF"] == "2"
    assert config.ncaaf_leagues_from([LIVE_ROW]) == {2: "NCAA"}


def test_discovery_picks_game_boards_only():
    assert set(config.ncaaf_leagues_from(LEAGUES)) == {2, 300, 302, 500, 501}


def test_update_appends_new_boards_only(monkeypatch):
    _reset(monkeypatch)
    assert config.update_ncaaf_in_league_configs(FakeClient(LEAGUES)) is True
    assert config.LEAGUE_CONFIGS["NCAAF"] == "2,300,302,500,501"
    # second pass: nothing new
    assert config.update_ncaaf_in_league_configs(FakeClient(LEAGUES)) is False
    assert config.LEAGUE_CONFIGS["NCAAF"] == "2,300,302,500,501"


def test_update_noop_when_only_the_verified_board_is_listed(monkeypatch):
    _reset(monkeypatch)
    assert config.update_ncaaf_in_league_configs(FakeClient([LIVE_ROW])) is False
    assert config.LEAGUE_CONFIGS["NCAAF"] == "2"


def test_update_never_removes_the_verified_id(monkeypatch):
    _reset(monkeypatch)
    for client in (FakeClient(exc=RuntimeError("boom")),
                   FakeClient([{"idLeague": 1, "rowDescription": "FOOTBALL", "leagueDescription": "NFL"}]),
                   FakeClient([])):
        assert config.update_ncaaf_in_league_configs(client) is False
        assert config.LEAGUE_CONFIGS["NCAAF"] == "2"


def test_pinned_never_touches_api(monkeypatch):
    monkeypatch.setattr(config, "NCAAF_PINNED", True)
    client = FakeClient(exc=RuntimeError("must not be called"))
    assert config.update_ncaaf_in_league_configs(client) is False
    assert client.calls == 0


def test_extras_alias_points_at_ncaaf():
    assert config.SPORT_ALIASES["NCAAF-EXTRAS"] == ["NCAAF"]


if __name__ == "__main__":
    import pytest
    sys.exit(pytest.main([__file__, "-q"]))
