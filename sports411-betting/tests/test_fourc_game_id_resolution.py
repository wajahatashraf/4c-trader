"""Standalone tests for `fourc_game_id` → Sports411 idgm resolution.

game_matcher.py imports selenium (via browser/session), which isn't installed in
CI/dev here, so `_resolve_match_id` is loaded out of the shipped source by AST
and exec'd against the real `matcher` helpers — the test stays pinned to the
code that runs in production rather than a copy of it. `matcher` itself imports
cleanly (pytz + config only).

Run:  python3 tests/test_fourc_game_id_resolution.py
"""

import ast
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.join(HERE, "..")
sys.path.insert(0, ROOT)

from matcher import resolve_s411_game, tolerance_for  # noqa: E402

GAME_MATCHER_PY = os.path.join(ROOT, "game_matcher.py")
FOURC_GAMES_PY = os.path.join(ROOT, "fourc_games.py")


def _load_fn(path, name, ns=None):
    """Exec one top-level function out of `path` without importing the module
    (fourc_games pulls in requests, game_matcher pulls in selenium)."""
    with open(path, "r") as f:
        tree = ast.parse(f.read(), filename=path)
    fn = next((n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == name), None)
    assert fn is not None, f"{name} not found in {path}"
    scope = dict(ns or {})
    scope.setdefault("print", print)
    exec(compile(ast.Module(body=[fn], type_ignores=[]), path, "exec"), scope)
    return scope[name]


side_for_participant = _load_fn(FOURC_GAMES_PY, "side_for_participant")
apply_action_gross_up = _load_fn(
    os.path.join(ROOT, "bet_placer.py"), "apply_action_gross_up", {"ACTION_GROSS_UP": 1.09}
)


def _load_resolve_match_id():
    """Extract `_resolve_match_id` from game_matcher.py and exec it against the
    real matcher helpers."""
    with open(GAME_MATCHER_PY, "r") as f:
        tree = ast.parse(f.read(), filename=GAME_MATCHER_PY)

    fn = next(
        (n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "_resolve_match_id"),
        None,
    )
    assert fn is not None, "_resolve_match_id not found in game_matcher.py"

    ns = {"resolve_s411_game": resolve_s411_game, "tolerance_for": tolerance_for, "print": print}
    exec(compile(ast.Module(body=[fn], type_ignores=[]), GAME_MATCHER_PY, "exec"), ns)
    return ns["_resolve_match_id"]


_resolve_match_id = _load_resolve_match_id()


# ── fixtures ────────────────────────────────────────────────────────────────
# Sports411 stamps gmdt/gmtm in US Eastern; 2026-06-24 18:45 ET == 22:45 UTC.

def s411(idgm, away, home, gmdt="20260624", gmtm="18:45:00", uuid=None):
    return {"idgm": idgm, "vtm": away, "htm": home, "gmdt": gmdt, "gmtm": gmtm,
            "uuid": uuid or f"UUID-{idgm}"}


def fourc(gid, away, home, start="2026-06-24T22:45:00Z", league="MLB",
          home_id="P-HOME", away_id="P-AWAY"):
    return {"id": gid, "away_name": away, "home_name": home, "start": start, "league": league,
            "home_id": home_id, "away_id": away_id}


CASES = []


def case(fn):
    CASES.append(fn)
    return fn


# ── resolve_s411_game ───────────────────────────────────────────────────────

@case
def test_exact_match():
    board = [s411("111", "Boston Red Sox", "New York Yankees")]
    game, reason = resolve_s411_game(fourc("g1", "Boston Red Sox", "New York Yankees"), board,
                                     tolerance_minutes=tolerance_for("MLB"))
    assert reason is None, reason
    assert game["idgm"] == "111"


@case
def test_start_skew_inside_tolerance_matches():
    # Sports411 says 19:05 ET (23:05 UTC), 4C says 22:45 UTC — 20 min, under MLB's 30.
    board = [s411("111", "Boston Red Sox", "New York Yankees", gmtm="19:05:00")]
    game, reason = resolve_s411_game(fourc("g1", "Boston Red Sox", "New York Yankees"), board,
                                     tolerance_minutes=tolerance_for("MLB"))
    assert reason is None, reason
    assert game["idgm"] == "111"


@case
def test_start_skew_outside_tolerance_refused():
    # 19:45 ET (23:45 UTC) vs 22:45 UTC — 60 min, over MLB's 30.
    board = [s411("111", "Boston Red Sox", "New York Yankees", gmtm="19:45:00")]
    game, reason = resolve_s411_game(fourc("g1", "Boston Red Sox", "New York Yankees"), board,
                                     tolerance_minutes=tolerance_for("MLB"))
    assert game is None
    assert "tolerance" in reason and "60 min" in reason, reason


@case
def test_two_games_in_window_is_ambiguous_not_a_coin_flip():
    board = [
        s411("111", "Boston Red Sox", "New York Yankees", gmtm="18:45:00"),
        s411("222", "Boston Red Sox", "New York Yankees", gmtm="18:55:00"),
    ]
    game, reason = resolve_s411_game(fourc("g1", "Boston Red Sox", "New York Yankees"), board,
                                     tolerance_minutes=tolerance_for("MLB"))
    assert game is None
    assert "ambiguous" in reason, reason


@case
def test_doubleheader_hours_apart_still_resolves():
    board = [
        s411("111", "Boston Red Sox", "New York Yankees", gmtm="13:05:00"),
        s411("222", "Boston Red Sox", "New York Yankees", gmtm="18:45:00"),
    ]
    game, reason = resolve_s411_game(fourc("g1", "Boston Red Sox", "New York Yankees"), board,
                                     tolerance_minutes=tolerance_for("MLB"))
    assert reason is None, reason
    assert game["idgm"] == "222"


@case
def test_team_alias_bridges_naming_differences():
    board = [s411("333", "Korea Republic", "Iran Islamic Republic",
                  gmdt="20260624", gmtm="18:45:00")]
    game, reason = resolve_s411_game(
        fourc("g2", "South Korea", "Iran", league="WORLD-CUP"), board,
        tolerance_minutes=tolerance_for("WORLD-CUP"))
    assert reason is None, reason
    assert game["idgm"] == "333"


@case
def test_no_name_match_says_so():
    board = [s411("111", "Chicago Cubs", "St. Louis Cardinals")]
    game, reason = resolve_s411_game(fourc("g1", "Boston Red Sox", "New York Yankees"), board,
                                     tolerance_minutes=tolerance_for("MLB"))
    assert game is None
    assert "no Sports411 game named" in reason, reason


@case
def test_unparseable_4c_start_refused():
    board = [s411("111", "Boston Red Sox", "New York Yankees")]
    game, reason = resolve_s411_game(fourc("g1", "Boston Red Sox", "New York Yankees", start=""),
                                     board, tolerance_minutes=tolerance_for("MLB"))
    assert game is None
    assert "start time" in reason, reason


# ── _resolve_match_id precedence ────────────────────────────────────────────

def _board_map(games):
    return {g["idgm"]: g for g in games}


@case
def test_fourc_game_resolves_to_idgm():
    games = [s411("111", "Boston Red Sox", "New York Yankees")]
    payload = {"_fourc_game": fourc("g1", "Boston Red Sox", "New York Yankees")}
    match_id, err = _resolve_match_id(payload, _board_map(games), {})
    assert err is None, err
    assert match_id == "111"


@case
def test_resolved_idgm_is_written_back_onto_the_payload():
    # Downstream code (the odds-mismatch classifier, the notifications) keys off
    # payload["match_id"]; without the write-back a fourc-addressed request that
    # found its game but lost on odds reads as "no matching game".
    games = [s411("111", "Boston Red Sox", "New York Yankees")]
    payload = {"_fourc_game": fourc("g1", "Boston Red Sox", "New York Yankees")}
    _resolve_match_id(payload, _board_map(games), {})
    assert payload["match_id"] == "111"


@case
def test_failed_resolution_writes_nothing_back():
    games = [s411("999", "Chicago Cubs", "St. Louis Cardinals")]
    payload = {"_fourc_game": fourc("g1", "Boston Red Sox", "New York Yankees")}
    _resolve_match_id(payload, _board_map(games), {})
    assert "match_id" not in payload


@case
def test_dockerfile_ships_every_module_main_imports():
    """The image copies a hardcoded file list; a module missing from it is a
    ModuleNotFoundError at container start, not a test failure here."""
    import re
    root_files = {f for f in os.listdir(ROOT) if f.endswith(".py")}
    copied = set(re.findall(r"^COPY (\S+\.py) \.", open(os.path.join(ROOT, "Dockerfile")).read(), re.M))
    missing = sorted(root_files - copied)
    assert not missing, f"Dockerfile does not COPY: {missing}"


@case
def test_explicit_match_id_wins_over_fourc_game():
    games = [s411("111", "Boston Red Sox", "New York Yankees"),
             s411("999", "Chicago Cubs", "St. Louis Cardinals")]
    payload = {"match_id": "999", "_fourc_game": fourc("g1", "Boston Red Sox", "New York Yankees")}
    match_id, err = _resolve_match_id(payload, _board_map(games), {})
    assert err is None, err
    assert match_id == "999"


@case
def test_uuid_wins_over_fourc_game():
    games = [s411("111", "Boston Red Sox", "New York Yankees"),
             s411("999", "Chicago Cubs", "St. Louis Cardinals")]
    payload = {"uuid": "uuid-999", "_fourc_game": fourc("g1", "Boston Red Sox", "New York Yankees")}
    match_id, err = _resolve_match_id(payload, _board_map(games), {"UUID-999": "999"})
    assert err is None, err
    assert match_id == "999"


@case
def test_unresolvable_fourc_game_is_an_error_not_a_fallback():
    games = [s411("999", "Chicago Cubs", "St. Louis Cardinals")]
    payload = {"_fourc_game": fourc("g1", "Boston Red Sox", "New York Yankees")}
    match_id, err = _resolve_match_id(payload, _board_map(games), {})
    assert match_id == ""
    assert err is not None
    # "not found" is what makes match_game_with_retry stop retrying immediately.
    assert "not found" in err["error"], err
    assert err["fourc_game_id"] == "g1"


@case
def test_legacy_payload_without_any_4c_fields_is_untouched():
    games = [s411("111", "Boston Red Sox", "New York Yankees")]
    match_id, err = _resolve_match_id({"match_id": 111}, _board_map(games), {})
    assert err is None
    assert match_id == "111"


# ── side binding by participant id ──────────────────────────────────────────

@case
def test_participant_id_binds_the_side():
    g = fourc("g1", "Boston Red Sox", "New York Yankees")
    assert side_for_participant(g, "P-HOME") == "home"
    assert side_for_participant(g, "P-AWAY") == "visitor"


@case
def test_unknown_participant_is_none_not_a_guess():
    g = fourc("g1", "Boston Red Sox", "New York Yankees")
    assert side_for_participant(g, "P-SOMEONE-ELSE") is None
    assert side_for_participant(g, "") is None
    assert side_for_participant(g, None) is None


@case
def test_participant_ids_compare_as_strings():
    g = fourc("g1", "A", "B", home_id="123", away_id="456")
    assert side_for_participant(g, 123) == "home"
    assert side_for_participant(g, "456") == "visitor"


# ── 90% action account ──────────────────────────────────────────────────────

@case
def test_action_is_grossed_up_to_face_value():
    # "$100 of action needs $109 bet"
    bet = {"amount": 100}
    apply_action_gross_up(bet)
    assert bet["amount"] == 109.0
    assert bet["_requested_action"] == 100.0


@case
def test_gross_up_does_not_compound_across_retries():
    # place_bet recurses with the same dict; a plain multiply would give
    # 1.09^3 = $129.50 by the third attempt.
    bet = {"amount": 100}
    for _ in range(3):
        apply_action_gross_up(bet)
    assert bet["amount"] == 109.0


@case
def test_gross_up_is_configurable_and_can_be_disabled():
    bet = {"amount": 100}
    apply_action_gross_up(bet, gross_up=1.0)
    assert bet["amount"] == 100.0

    # If the rate is ever literally stake x 0.9 rather than +9%.
    other = {"amount": 100}
    apply_action_gross_up(other, gross_up=1.1111)
    assert other["amount"] == 111.11


@case
def test_gross_up_rounds_to_cents():
    bet = {"amount": 23.45}
    apply_action_gross_up(bet)
    assert bet["amount"] == 25.56  # 23.45 * 1.09 = 25.5605


# ── league / sport configuration ────────────────────────────────────────────

@case
def test_football_and_soccer_are_configured_from_the_verified_capture():
    from config import SPORT_VALUES, SPORT_META

    assert SPORT_VALUES["NFL"] == "1"
    assert SPORT_VALUES["1H-NFL"] == "104"
    assert SPORT_VALUES["EPL"] == "10003"
    # Verified by game count against the 4C board, 2026-08-28.
    assert SPORT_VALUES["NCAAF"] == "2"
    assert SPORT_VALUES["1H-NCAAF"] == "108"
    assert SPORT_VALUES["LA-LIGA"] == "12159"
    assert SPORT_META["NCAAF"]["IdRealSport"] == 2

    # categoryDesc/IdRealSport are per-SPORT and go into the Bet object.
    assert SPORT_META["NFL"] == {"categoryDesc": "FOOTBALL", "idspt": "NFL", "IdRealSport": 2}
    assert SPORT_META["EPL"]["IdRealSport"] == 1
    assert SPORT_META["WORLD-CUP"]["categoryDesc"] == "SOCCER"


@case
def test_no_league_claims_support_without_a_board_to_fetch():
    """Every SPORT_META entry needs a SPORT_VALUES id — metadata for a league
    the bot cannot fetch is dead config that reads as support."""
    from config import SPORT_VALUES, SPORT_META

    orphans = sorted(set(SPORT_META) - set(SPORT_VALUES))
    assert not orphans, f"SPORT_META without a league id: {orphans}"


@case
def test_period_prefixed_4c_names_match_the_plain_board():
    # 4C: "1H North Carolina @ 1H TCU"; Sports411's 1H board: "North Carolina
    # @ TCU". 1H-NCAAF matched 0 of 8 games before the marker was stripped.
    board = [s411("111", "North Carolina", "TCU")]
    game, reason = resolve_s411_game(
        fourc("g1", "1H North Carolina", "1H TCU", league="1H-NCAAF"), board,
        tolerance_minutes=tolerance_for("1H-NCAAF"))
    assert reason is None, reason
    assert game["idgm"] == "111"


@case
def test_european_club_aliases():
    from matcher import canon_team
    for s411_name, fourc_name in [
        ("RC Deportivo La Coruna", "Deportivo Coruna"),
        ("RC Lens", "Racing Club de Lens"),
        ("ESTAC Troyes", "Troyes"),
    ]:
        assert canon_team(s411_name) == canon_team(fourc_name), s411_name


# ── catalogue: find any league's game without a league mapping ──────────────

@case
def test_catalogue_finds_a_game_on_an_unmapped_board():
    import catalog
    catalog._state["ids"] = {"/en/sports/soccer/south-america/peru-liga-1/": "12809"}
    catalog.build_index(
        lambda ids: {"777": dict(s411("777", "Sport Huancayo", "Sporting Cristal"), idlg="12809")},
        ids=["12809"])
    entry, why = catalog.find(fourc("g1", "Sport Huancayo", "Sporting Cristal",
                                    league="PERU-LIGA-1"))
    assert why is None, why
    assert entry["idgm"] == "777"
    assert entry["idlg"] == "12809"


@case
def test_full_game_never_lands_on_the_first_half_board():
    """The same matchup sits on game-lines AND 1st-halves with identical teams
    and start. Picking by team pair alone put a CFL full game on board 12146,
    the 1st-half board — a wrong bet, not a missed one."""
    import catalog
    catalog._state["ids"] = {
        "/en/sports/football/cfl/game-lines/": "12145",
        "/en/sports/football/cfl/1st-halves/": "12146",
    }
    boards = {
        "100": dict(s411("100", "Montreal Alouettes", "Winnipeg Blue Bombers"), idlg="12145"),
        "200": dict(s411("200", "Montreal Alouettes", "Winnipeg Blue Bombers"), idlg="12146"),
    }
    catalog.build_index(lambda ids: boards, ids=["12145", "12146"])

    full, why = catalog.find(fourc("g1", "Montreal Alouettes", "Winnipeg Blue Bombers",
                                   league="CFL"))
    assert why is None, why
    assert full["idlg"] == "12145", "full game must take the game-lines board"

    half, why = catalog.find(fourc("g1", "1H Montreal Alouettes", "1H Winnipeg Blue Bombers",
                                   league="1H-CFL"))
    assert why is None, why
    assert half["idlg"] == "12146", "1H must take the 1st-halves board"


@case
def test_no_board_for_the_period_is_refused_not_substituted():
    import catalog
    catalog._state["ids"] = {"/en/sports/football/cfl/game-lines/": "12145"}
    catalog.build_index(
        lambda ids: {"100": dict(s411("100", "Montreal Alouettes", "Winnipeg Blue Bombers"),
                                 idlg="12145")},
        ids=["12145"])
    entry, why = catalog.find(fourc("g1", "1H Montreal Alouettes", "1H Winnipeg Blue Bombers",
                                    league="1H-CFL"))
    assert entry is None
    assert "none covers 1H" in why, why


@case
def test_catalogue_refuses_a_same_name_game_at_the_wrong_time():
    import catalog
    catalog._state["ids"] = {"/en/sports/soccer/south-america/peru-liga-1/": "12809"}
    catalog.build_index(
        lambda ids: {"777": dict(s411("777", "Sport Huancayo", "Sporting Cristal",
                                      gmtm="09:00:00"), idlg="12809")},
        ids=["12809"])
    entry, why = catalog.find(fourc("g1", "Sport Huancayo", "Sporting Cristal",
                                    league="PERU-LIGA-1"))
    assert entry is None
    assert "tolerance" in why, why


@case
def test_catalogue_miss_says_so():
    import catalog
    catalog.build_index(lambda ids: {}, ids=[])
    entry, why = catalog.find(fourc("g1", "Boston Red Sox", "New York Yankees"))
    assert entry is None
    assert "no game named" in why, why


@case
def test_a_poisoned_batch_is_bisected_not_abandoned():
    """One invalid id zeroes the WHOLE GetSchedule response, so a batch that
    returns nothing must be split rather than believed — otherwise a single
    stale tournament id blinds the entire index."""
    import catalog
    good = {"1": {"vtm": "A", "htm": "B", "idlg": "1"}}

    def fetch(ids):
        return {} if "BAD" in ids else ({"1": good["1"]} if "1" in ids else {})

    got = catalog.fetch_boards(["1", "BAD"], fetch)
    assert "1" in got, "the healthy board must survive a poisoned batch"


if __name__ == "__main__":
    failed = 0
    for fn in CASES:
        try:
            fn()
            print(f"✅ {fn.__name__}")
        except AssertionError as e:
            failed += 1
            print(f"❌ {fn.__name__}: {e}")
    print(f"\n{len(CASES) - failed}/{len(CASES)} passed")
    sys.exit(1 if failed else 0)
