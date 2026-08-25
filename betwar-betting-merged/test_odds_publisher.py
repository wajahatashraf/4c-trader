# test_odds_publisher.py
# ─────────────────────────────────────────────────────────────
# Covers the publisher's loop behaviour with the network and the browser
# stubbed out: change detection, the forced full refresh, and the guarantee
# that a bet in flight is never made to wait behind a poll.
#
#   python3 -m pytest betwar-scraper/test_odds_publisher.py -q
# ─────────────────────────────────────────────────────────────

import threading
import time

import pytest

import odds_publisher
import session
from test_lines import MLB_GAME, NFL_GAME


@pytest.fixture(autouse=True)
def clean_publisher_state(monkeypatch):
    """Each test gets an empty change-detection cache and no real POSTs."""
    odds_publisher._published.clear()
    odds_publisher.total_posted = 0
    odds_publisher.total_failed = 0
    session.bet_in_progress = False
    yield
    odds_publisher._published.clear()
    session.bet_in_progress = False


def _use_games(monkeypatch, pairs):
    """Point the publisher at a fixed set of (game, sport) or
    (game, sport, board_lmt) tuples; two-tuples get board_lmt=None."""
    triples = [p if len(p) == 3 else (p[0], p[1], None) for p in pairs]
    monkeypatch.setattr(
        odds_publisher, "board_groups", lambda: [("NFL", ["TEST"])]
    )
    monkeypatch.setattr(
        odds_publisher,
        "fetch_board_games",
        lambda boards, sport: triples if boards == ["TEST"] else [],
    )


def _capture_posts(monkeypatch, ok=True):
    posted = []

    def fake_post(data):
        posted.append(data)
        return ok

    monkeypatch.setattr(odds_publisher, "post_save_line", fake_post)
    return posted


# ── change detection ──────────────────────────────────────────

def test_first_pass_publishes_every_game(monkeypatch):
    _use_games(monkeypatch, [(NFL_GAME, "NFL"), (MLB_GAME, "MLB")])
    posted = _capture_posts(monkeypatch)

    seen, sent, failed = odds_publisher.publish_once()

    assert (seen, sent, failed) == (2, 2, 0)
    assert {p["Match id"] for p in posted} == {602633328, 608873555}


def test_unchanged_prices_are_not_republished(monkeypatch):
    """An idle board must cost schedules calls only, never saveLine POSTs."""
    _use_games(monkeypatch, [(NFL_GAME, "NFL")])
    posted = _capture_posts(monkeypatch)

    odds_publisher.publish_once()
    assert len(posted) == 1

    odds_publisher.publish_once()
    assert len(posted) == 1


def test_board_lmt_reaches_posted_payload(monkeypatch):
    """A today-game (no ela) posted with a board header carries the header's
    NORMAL limits — the auto-fetched replacement for the hardcoded default."""
    lmt = {"m": 10000, "s": 5000, "t": 3000}
    _use_games(monkeypatch, [(MLB_GAME, "MLB", lmt)])
    posted = _capture_posts(monkeypatch)
    odds_publisher.publish_once()

    assert len(posted) == 1
    assert posted[0]["MoneyLineLimit"] == 10000
    assert posted[0]["SpreadLimit"] == 5000
    assert posted[0]["TotalLimit"] == 3000


def test_board_lmt_change_alone_triggers_republish(monkeypatch):
    """Limits are part of the price signature: when the book moves a limit
    (early window lapsing at 10AM ET) the game re-posts without a price move."""
    _use_games(monkeypatch, [(MLB_GAME, "MLB", {"m": 200, "s": 300, "t": 200})])
    posted = _capture_posts(monkeypatch)
    odds_publisher.publish_once()
    assert len(posted) == 1

    _use_games(monkeypatch, [(MLB_GAME, "MLB", {"m": 10000, "s": 5000, "t": 3000})])
    odds_publisher.publish_once()
    assert len(posted) == 2
    assert posted[1]["MoneyLineLimit"] == 10000


def test_moved_price_is_republished(monkeypatch):
    _use_games(monkeypatch, [(NFL_GAME, "NFL")])
    posted = _capture_posts(monkeypatch)
    odds_publisher.publish_once()

    moved = {
        **NFL_GAME,
        "ts": [
            NFL_GAME["ts"][0],
            {
                **NFL_GAME["ts"][1],
                "ls": {
                    **NFL_GAME["ts"][1]["ls"],
                    "m": [{"b": 0, "i": "3_602633328_0_-205_0_0_0", "o": -205, "p": 0}],
                },
            },
        ],
    }
    _use_games(monkeypatch, [(moved, "NFL")])

    odds_publisher.publish_once()
    assert len(posted) == 2
    assert posted[-1]["HMoneyline"] == -205


def test_force_all_republishes_unchanged_games(monkeypatch):
    """
    The periodic full refresh exists so core-api's 24h BETWAR metadata cache
    can't lapse on a game whose price never moves.
    """
    _use_games(monkeypatch, [(NFL_GAME, "NFL")])
    posted = _capture_posts(monkeypatch)

    odds_publisher.publish_once()
    odds_publisher.publish_once(force_all=True)

    assert len(posted) == 2


def test_failed_post_is_retried_next_pass(monkeypatch):
    """A failure must not be recorded as published, or the game goes dark."""
    _use_games(monkeypatch, [(NFL_GAME, "NFL")])
    posted = _capture_posts(monkeypatch, ok=False)

    seen, sent, failed = odds_publisher.publish_once()
    assert (sent, failed) == (0, 1)

    odds_publisher.publish_once()
    assert len(posted) == 2


def test_unpublishable_games_are_skipped_not_posted(monkeypatch):
    _use_games(monkeypatch, [({"gn": None, "ts": []}, "NFL")])
    posted = _capture_posts(monkeypatch)

    seen, sent, failed = odds_publisher.publish_once()

    assert seen == 1
    assert (sent, failed) == (0, 0)
    assert posted == []


# ── bets take priority ────────────────────────────────────────

def test_publisher_yields_while_a_bet_is_in_flight(monkeypatch):
    """
    A layoff that queues behind a schedules call has already lost money, so
    the publisher must wait for the bet rather than race it for the lock.
    """
    monkeypatch.setattr(odds_publisher, "_BET_YIELD_POLL", 0.01)
    session.bet_in_progress = True

    released = threading.Event()

    def clear_flag():
        time.sleep(0.05)
        session.bet_in_progress = False
        released.set()

    threading.Thread(target=clear_flag, daemon=True).start()
    waited = odds_publisher._wait_for_bet_window()

    assert released.wait(timeout=2)
    assert waited > 0
    assert session.bet_in_progress is False


def test_bet_yield_gives_up_rather_than_wedging(monkeypatch):
    """A stuck bet_in_progress flag must not silently kill the publisher."""
    monkeypatch.setattr(odds_publisher, "_BET_YIELD_POLL", 0.01)
    monkeypatch.setattr(odds_publisher, "_BET_YIELD_MAX_WAIT", 0.05)
    session.bet_in_progress = True

    waited = odds_publisher._wait_for_bet_window()

    assert waited >= 0.05


# ── driver lifecycle ──────────────────────────────────────────

def test_no_driver_yields_no_games_and_never_relogins(monkeypatch):
    """
    The scheduler owns the driver and parks it outside active hours. A
    relogin from here would hold a betwar.ag session open overnight.
    """
    monkeypatch.setattr(session, "driver", None)

    relogins = []
    monkeypatch.setattr(session, "relogin", lambda: relogins.append(1))

    assert odds_publisher.fetch_board_games([74], "NFL") == []
    assert relogins == []


# ── board batching ────────────────────────────────────────────

def test_boards_are_batched_one_call_per_sport():
    """
    At ~0.21s per schedules call, one call per board dominates the refresh
    interval. Batching by Sport cuts 34 calls to one per Sport.
    """
    groups = odds_publisher.board_groups()
    sports = [sport for sport, _ in groups]

    assert len(sports) == len(set(sports)), "each Sport must be a single call"

    batched = sum(len(boards) for _, boards in groups)
    total = len(odds_publisher.ODDS_BOARDS) + len(odds_publisher.ODDS_PERIOD_BOARDS)
    assert batched == total, "every configured board must still be fetched"
    assert len(groups) < total, "batching must actually reduce the call count"


def test_every_board_in_a_batch_shares_one_sport():
    """
    Response blocks carry the book's league label, not the IdSport that
    produced them, so a batch spanning two Sports would be unattributable.
    """
    for sport, boards in odds_publisher.board_groups():
        for board in boards:
            mapped = odds_publisher.ODDS_BOARDS.get(
                board, odds_publisher.ODDS_PERIOD_BOARDS.get(board)
            )
            assert mapped == sport


def test_batched_payload_is_one_entry_per_board():
    payload = odds_publisher._board_payload([74, 98, (25, 1)])
    assert payload == [
        {"IdSport": 74, "Period": 0},
        {"IdSport": 98, "Period": 0},
        {"IdSport": 25, "Period": 1},
    ]


# ── board curation ────────────────────────────────────────────
#
# ODDS_BOARDS publishes everything it sees, so a futures or LIVE board in the
# map becomes bogus straight-bet lines on a real game's rotation. These pin
# the curation that the 2026-08-17 live probe established.

# Labels the book actually returned for every configured board.
VERIFIED_LABELS = [
    "NFL", "NFL - Preseason", "NFL - Week 1", "NFL - Playoffs",
    "College Football", "College Football - Extra", "College Football - FCS",
    "College Football - Bowls", "College Football - Playoffs",
    "College Football - Early Extra",
    "NBA", "NBA - Finals", "WNBA", "NCAA Basketball", "March Madness",
    "Conference Tournaments", "NIT Tournament",
    "NHL", "NHL - Stanley Cup", "MLB",
    "UFC Fight Night", "UFC - 330", "Tennis - Mens", "Tennis - Womens",
]

# Boards that exist on the book but must never be published as game lines.
NON_GAME_BOARDS = {
    13: "MLB - Team Futures",
    8: "MLB - Season Long Player Futures",
    12: "MLB - Futures",
    11: "MLB - Futures",
    15: "MLB - LIVE",
    3: "MLB - All Star Game",
}


def test_mlb_futures_and_live_boards_are_not_published():
    """
    SPORT_IDS["MLB"] resolves to 1, 2, 13, 8, 15, 12, 11 — safe for the
    betting bot, which looks up one gn, but only 1 and 2 are game boards.
    """
    for board in (13, 8, 12, 11, 15):
        assert board not in odds_publisher.ODDS_BOARDS, (
            f"board {board} ({NON_GAME_BOARDS[board]}) must not be published"
        )

    mlb = [b for b, s in odds_publisher.ODDS_BOARDS.items() if s == "MLB"]
    assert sorted(mlb) == [1, 2]


def test_only_f5_is_published_among_derivative_boards():
    assert odds_publisher.ODDS_PERIOD_BOARDS == {(1, 1): "F5-MLB"}


def test_no_configured_board_label_trips_the_guard(capsys):
    """The curated set must not produce false positives every poll."""
    for label in VERIFIED_LABELS:
        odds_publisher._warned_boards.clear()
        odds_publisher._warn_if_not_a_game_board(label, "TEST")
        assert capsys.readouterr().out == "", f"false positive on {label!r}"


def test_guard_fires_for_futures_and_live_labels(capsys):
    for label in NON_GAME_BOARDS.values():
        if label == "MLB - All Star Game":
            continue  # a real game board, just out of season
        odds_publisher._warned_boards.clear()
        odds_publisher._warn_if_not_a_game_board(label, "MLB")
        assert "futures/live/props" in capsys.readouterr().out, label


def test_guard_warns_once_per_label(capsys):
    odds_publisher._warned_boards.clear()
    odds_publisher._warn_if_not_a_game_board("MLB - Futures", "MLB")
    assert capsys.readouterr().out != ""
    odds_publisher._warn_if_not_a_game_board("MLB - Futures", "MLB")
    assert capsys.readouterr().out == ""


def test_parked_sports_are_not_polled():
    """
    Parked boards must stay out of the poll cycle — and out of ODDS_BOARDS,
    so a sport can't end up in both dicts and get published twice.
    """
    from config import ODDS_BOARDS_PARKED

    polled = {b for _, boards in odds_publisher.board_groups() for b in boards}
    for board, sport in ODDS_BOARDS_PARKED.items():
        assert board not in polled, f"parked board {board} ({sport}) is being polled"
        assert board not in odds_publisher.ODDS_BOARDS


def test_parked_boards_keep_their_verified_labels():
    """
    Parking rather than deleting is the point: the board ids survive so
    re-enabling a sport is moving lines, not re-probing the book.
    """
    from config import ODDS_BOARDS_PARKED

    assert set(ODDS_BOARDS_PARKED.values()) == {"NHL", "NCAAB"}
    assert sorted(b for b, s in ODDS_BOARDS_PARKED.items() if s == "NHL") == [339, 527]
    assert sorted(b for b, s in ODDS_BOARDS_PARKED.items() if s == "NCAAB") == [39, 41, 368, 372]


# ── post-unlock full refresh ──────────────────────────────────
#
# The monkey BETWAR seeder unlocks at 09:00 Central. The publisher fires a
# full re-post just after, so the seeder wakes to a complete fresh set of
# MarketOdds and reseeds every game at once.

from datetime import date, datetime

import pytz

_CT = pytz.timezone("America/Chicago")


def _ct(y, m, d, hh, mm):
    return _CT.localize(datetime(y, m, d, hh, mm))


def test_fires_at_the_configured_time():
    assert odds_publisher.due_for_unlock_refresh(_ct(2026, 8, 18, 9, 1), None)


def test_does_not_fire_before_the_configured_time():
    """09:00 is when the unlock POST goes out; pushing then races it."""
    assert not odds_publisher.due_for_unlock_refresh(_ct(2026, 8, 18, 9, 0), None)
    assert not odds_publisher.due_for_unlock_refresh(_ct(2026, 8, 18, 8, 59), None)


def test_fires_only_once_per_day():
    today = date(2026, 8, 18)
    assert not odds_publisher.due_for_unlock_refresh(_ct(2026, 8, 18, 9, 2), today)
    assert not odds_publisher.due_for_unlock_refresh(_ct(2026, 8, 18, 23, 0), today)


def test_comes_due_again_the_next_day():
    assert odds_publisher.due_for_unlock_refresh(
        _ct(2026, 8, 19, 9, 1), date(2026, 8, 18)
    )


def test_does_not_fire_after_midnight_before_the_next_unlock():
    """
    The betting server's window wraps midnight (09:00-01:00), so the publisher
    is still polling at 00:30 on a new calendar date. That must not be mistaken
    for the new day's unlock push.
    """
    assert not odds_publisher.due_for_unlock_refresh(
        _ct(2026, 8, 19, 0, 30), date(2026, 8, 18)
    )


def test_still_fires_if_the_driver_came_up_late():
    """
    Keyed on the date rather than a timer, so a slow driver start delays the
    push instead of skipping the day entirely.
    """
    assert odds_publisher.due_for_unlock_refresh(_ct(2026, 8, 18, 9, 45), None)


def test_disabled_when_unconfigured(monkeypatch):
    monkeypatch.setattr(odds_publisher, "ODDS_UNLOCK_REFRESH_AT", None)
    assert not odds_publisher.due_for_unlock_refresh(_ct(2026, 8, 18, 9, 1), None)


def test_configured_time_sits_after_the_seeder_unlock():
    """
    Guards the whole point: BetWar.seeder.js unlocks on cron "0 0 9 * * *"
    Central, so this must be strictly later than 09:00 or the push can land
    while the account is still locked.
    """
    hh, mm = odds_publisher.ODDS_UNLOCK_REFRESH_AT
    assert (hh, mm) > (9, 0), "must be after the 09:00 Central unlock"
    assert hh == 9 and mm <= 15, "should follow the unlock promptly"
