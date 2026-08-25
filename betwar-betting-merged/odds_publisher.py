# odds_publisher.py
# ─────────────────────────────────────────────────────────────
# The "odds creator": polls betwar.ag's schedules API and publishes each
# game's main lines to core-api's /lines/json/saveLine.
#
# This is the PRIMARY source for book=BETWAR. It is the only producer that
# supplies `Match id` (betwar's game number `gn`) — the id core-api stamps
# onto MarketOdds.userReference and the betting server matches on when the
# seeder sends a layoff back here. Without it the round trip cannot close:
#
#   this loop ──saveLine──▶ core-api ──MarketOdds──▶ monkey BetWar seeder
#        ▲                                                    │
#        └────────────── /api/place-bet-payload ◀─────────────┘
#
# Runs in-process with the betting server so both share one Chrome and one
# betwar.ag login. Bet placement always wins the shared driver lock — see
# _wait_for_bet_window.
# ─────────────────────────────────────────────────────────────

import json
import threading
import time

import requests

import session
from browser import timed_call_api
from config import (
    FOURCASTERS_PASSWORD,
    FOURCASTERS_URL,
    FOURCASTERS_USERNAME,
    ODDS_BOARDS,
    ODDS_FULL_REFRESH_INTERVAL,
    ODDS_PERIOD_BOARDS,
    ODDS_POLL_INTERVAL,
    ODDS_UNLOCK_REFRESH_AT,
    SCHEDULES_URL,
)
from lines import build_save_line_data, is_off_the_board, price_signature

# How long a POST may take before we give up on it. Short on purpose: a stalled
# saveLine must not hold up the next poll, and the next poll re-sends anyway
# because the price signature was never recorded as published.
POST_TIMEOUT = 5

# Bets take priority over polling. When a bet is in flight we wait this long
# per check before looking again, up to _BET_YIELD_MAX_WAIT.
_BET_YIELD_POLL = 0.25
_BET_YIELD_MAX_WAIT = 30


# ═══════════════════════════════════════════════════════════════
#  STATE (read by the /api/odds-status endpoint)
# ═══════════════════════════════════════════════════════════════

publisher_running = False
last_poll_time = None
last_poll_games = 0
last_poll_posted = 0
last_poll_error = None
total_posted = 0
total_failed = 0

# Central calendar date the post-unlock full re-post last fired on. Module-level
# so /api/odds-status can report whether today's push has happened.
_unlock_refresh_fired_on = None

# gn → price signature of the last payload we successfully published. Change
# detection lives here so an unchanged board costs one schedules call and zero
# saveLine POSTs.
_published = {}
_published_lock = threading.Lock()

# (label, sport) pairs already warned about, so a repurposed board logs once
# rather than every poll.
_warned_boards = set()

# Logged once so we can find a real game DATE on the schedule wrapper later.
# Today we publish gameDate as a time-of-day string, which core-api anchors to
# today's Eastern date — fine for matching (which keys on rotation + league)
# but it makes PeriodCutOffDateTime wrong for games that are not today.
_logged_schedule_keys = False


# ═══════════════════════════════════════════════════════════════
#  SENDING
# ═══════════════════════════════════════════════════════════════

def post_save_line(data):
    """
    POST one game's lines to core-api. Returns True on 2xx.

    Errors are logged and swallowed: the next poll will retry, because a
    failed POST never updates the published signature.
    """
    payload = {
        "username": FOURCASTERS_USERNAME,
        "password": FOURCASTERS_PASSWORD,
        "data": data,
    }
    try:
        resp = requests.post(
            FOURCASTERS_URL,
            json=payload,
            headers={"Content-Type": "application/json"},
            timeout=POST_TIMEOUT,
        )
        if 200 <= resp.status_code < 300:
            return True
        print(
            f"⚠️ saveLine {resp.status_code} for {data.get('Sport')} "
            f"rot={data.get('Rotation')} gn={data.get('Match id')}"
        )
        return False
    except requests.exceptions.Timeout:
        print(f"⏱️ saveLine timeout gn={data.get('Match id')}")
        return False
    except Exception as e:
        print(f"❌ saveLine error gn={data.get('Match id')}: {str(e)[:80]}")
        return False


# ═══════════════════════════════════════════════════════════════
#  FETCHING
# ═══════════════════════════════════════════════════════════════

def _board_entry(board):
    """Schedules request entry for a board key: an int, or (IdSport, Period)."""
    if isinstance(board, tuple):
        id_sport, period = board
        return {"IdSport": id_sport, "Period": period}
    return {"IdSport": board, "Period": 0}


def _board_payload(boards):
    """Schedules request body covering several boards in one call."""
    return [_board_entry(b) for b in boards]


def board_groups():
    """
    Group every configured board by the Sport it publishes as.

    The schedules API answers a multi-entry request with one sport block per
    entry, so boards can be batched — and batching matters: at ~0.21s per
    call, one call per board costs ~7s of the cycle, which is most of the
    delay between a line moving on betwar.ag and it reaching the orderbook.

    Grouping is BY SPORT rather than "as many boards as fit", because the
    response blocks carry the book's own league label (`sc.l`), not the
    IdSport that produced them. Batching two different Sports into one call
    would leave us unable to tell which block to publish under which Sport.
    Same-Sport batching sidesteps that entirely — every block in the response
    maps to the same Sport by construction.

    Returns [(sport, [board, ...]), ...].
    """
    grouped = {}
    for board, sport in list(ODDS_BOARDS.items()) + list(ODDS_PERIOD_BOARDS.items()):
        grouped.setdefault(sport, []).append(board)
    return sorted(grouped.items())


# League labels that mean a board is NOT a straight-bet game board. Publishing
# one of these as a game Sport puts futures or live prices onto a real game's
# rotation. ODDS_BOARDS is curated to exclude them, but the book can renumber
# or repurpose a board at any time, so this catches it loudly instead of
# silently mispricing a market.
_NON_GAME_LABELS = ("futures", "live", "props", "totals", "odds to ", "to win")


def _warn_if_not_a_game_board(league_label, sport):
    """Log once per (label, sport) when a board looks like futures/live/props."""
    if not league_label:
        return
    lowered = str(league_label).lower()
    if not any(bad in lowered for bad in _NON_GAME_LABELS):
        return
    key = (lowered, sport)
    if key in _warned_boards:
        return
    _warned_boards.add(key)
    print(
        f"🚨 Board returning '{league_label}' is being published as Sport={sport} — "
        f"this looks like a futures/live/props board, not a straight-bet game "
        f"board. Check ODDS_BOARDS in config.py."
    )


def _extract_games(resp_text, sport=None):
    """
    Flatten a schedules response into a list of (game, board_lmt) pairs.

    Mirrors game_matcher.parse_schedules_response but returns a list rather
    than a gn-keyed dict, because a single poll spans several boards and we
    want each game paired with the board's Sport, not merged across boards.

    board_lmt is the sport block's `sc.lmt` header — the board-wide limit
    schedule (normal `m`/`s`/`t`, early `el_*`, circle `cl_*`/`c`). It rides
    along per game because a multi-board response carries one header per
    block, and same-Sport boards can have different limits (MLB board 1
    allows 10000 ml, board 2 only 250).
    """
    global _logged_schedule_keys

    games = []
    data = json.loads(resp_text)
    if not isinstance(data, list):
        return games

    for sport_block in data:
        sc = sport_block.get("sc", {})
        _warn_if_not_a_game_board(sc.get("l"), sport)
        board_lmt = sc.get("lmt") if isinstance(sc.get("lmt"), dict) else None
        for schedule in sc.get("schl", []):
            if not _logged_schedule_keys:
                # One-shot diagnostic: the game object carries only a
                # time-of-day (`t`), so a real date — if betwar exposes one —
                # must live on this wrapper. Logging the keys is how we find
                # out without guessing at a field name.
                print(f"🔍 schedule wrapper keys: {sorted(schedule.keys())}")
                _logged_schedule_keys = True
            games.extend((g, board_lmt) for g in schedule.get("g", []))

    return games


def _wait_for_bet_window():
    """
    Block while a bet is being placed.

    Polling and bet placement share one Chrome driver behind session.lock. A
    schedules call is ~0.5-2s, and a layoff that queues behind one has already
    lost money by the time it lands, so the publisher stands down instead of
    racing for the lock. The cap keeps a stuck bet_in_progress flag from
    wedging the publisher forever.
    """
    waited = 0.0
    while session.bet_in_progress and waited < _BET_YIELD_MAX_WAIT:
        time.sleep(_BET_YIELD_POLL)
        waited += _BET_YIELD_POLL
    return waited


def fetch_board_games(boards, sport):
    """
    Fetch every board for one Sport in a single call and return (game, sport)
    pairs. `boards` is a list of board keys.

    Raises RuntimeError for auth/server failures so the caller can relogin;
    everything else is logged and yields an empty list.
    """
    _wait_for_bet_window()

    with session.lock:
        if session.driver is None:
            # Not an auth failure — the scheduler owns the driver and parks it
            # outside active hours. Never relogin from here; that would fight
            # the scheduler and hold a betwar.ag session open overnight.
            return []
        _, resp, duration = timed_call_api(
            session.driver, session.current_token, SCHEDULES_URL, _board_payload(boards)
        )

    games = _extract_games(resp, sport)
    if games:
        print(
            f"📡 sport={sport} boards={len(boards)} games={len(games)} in {duration:.2f}s"
        )
    return [(g, sport, board_lmt) for g, board_lmt in games]


# ═══════════════════════════════════════════════════════════════
#  ONE PASS
# ═══════════════════════════════════════════════════════════════

def publish_once(force_all=False):
    """
    Poll every board once and publish games whose prices moved.

    `force_all` re-posts everything regardless of change detection, which is
    how the periodic full refresh keeps core-api's 24h BETWAR metadata cache
    from lapsing on a game whose price never moves.

    Returns (games_seen, posted, failed).
    """
    global total_posted, total_failed

    seen = 0
    posted = 0
    failed = 0

    for sport, boards in board_groups():
        try:
            pairs = fetch_board_games(boards, sport)
        except RuntimeError as e:
            err = str(e)
            if "AUTH_EXPIRED" in err or "SERVER_500" in err:
                print(f"🔄 odds publisher: {err} → relogin")
                session.relogin()
                time.sleep(2)
                continue
            print(f"⚠️ odds publisher: sport={sport} {err}")
            continue
        except Exception as e:
            print(f"❌ odds publisher: sport={sport} unexpected: {str(e)[:120]}")
            continue

        for game, game_sport, board_lmt in pairs:
            seen += 1
            data = build_save_line_data(game, game_sport, board_lmt)
            if data is None:
                continue

            gn = data["Match id"]
            signature = price_signature(data)

            if not force_all:
                with _published_lock:
                    if _published.get(gn) == signature:
                        continue

            if is_off_the_board(data):
                print(
                    f"🚫 OFF THE BOARD — all markets 0 for {game_sport} "
                    f"rot={data['Rotation']} gn={gn} "
                    f"({data['VTeamName']} @ {data['HTeamName']})"
                )

            if post_save_line(data):
                posted += 1
                total_posted += 1
                with _published_lock:
                    _published[gn] = signature
            else:
                failed += 1
                total_failed += 1

    return seen, posted, failed


# ═══════════════════════════════════════════════════════════════
#  LOOP
# ═══════════════════════════════════════════════════════════════

def due_for_unlock_refresh(now_ct, last_fired_on):
    """
    True when today's post-seeder-unlock full re-post is still owed.

    Fires once per Central calendar day, on the first pass at or after the
    configured time. Comparing against the DATE (not a timer) is what makes it
    survive the publisher idling overnight: it simply comes due again the next
    day, and if the driver is slow to come up the push happens as soon as
    polling resumes rather than being skipped for the day.
    """
    if ODDS_UNLOCK_REFRESH_AT is None:
        return False
    if last_fired_on == now_ct.date():
        return False
    hour, minute = ODDS_UNLOCK_REFRESH_AT
    target = now_ct.replace(hour=hour, minute=minute, second=0, microsecond=0)
    return now_ct >= target


def _can_poll():
    """
    True when there is a live session to poll with.

    The scheduler owns the driver and tears it down outside active hours, so
    the publisher simply idles then rather than forcing a login of its own.
    """
    from scheduler import _is_active_hours

    return _is_active_hours() and session.driver is not None


def _loop():
    global publisher_running, last_poll_time, last_poll_games
    global last_poll_posted, last_poll_error, _unlock_refresh_fired_on

    publisher_running = True
    last_full_refresh = 0.0
    idle_logged = False

    print(
        f"📈 Odds publisher started — {len(ODDS_BOARDS) + len(ODDS_PERIOD_BOARDS)} boards, "
        f"every {ODDS_POLL_INTERVAL}s → {FOURCASTERS_URL} as '{FOURCASTERS_USERNAME}'"
    )

    while True:
        try:
            if not _can_poll():
                if not idle_logged:
                    print("😴 Odds publisher idle — no driver / outside active hours")
                    idle_logged = True
                # Prices we published are stale once we stop polling; drop the
                # signatures so the first pass after wake-up re-publishes
                # everything instead of suppressing it as "unchanged".
                with _published_lock:
                    _published.clear()
                time.sleep(ODDS_POLL_INTERVAL)
                continue
            idle_logged = False

            from scheduler import _now_central

            now = time.time()
            now_ct = _now_central()

            # The post-unlock push takes precedence over the periodic one and
            # also resets the periodic timer, so the seeder never sees two full
            # re-posts seconds apart.
            force_all = False
            if due_for_unlock_refresh(now_ct, _unlock_refresh_fired_on):
                _unlock_refresh_fired_on = now_ct.date()
                last_full_refresh = now
                force_all = True
                print(
                    f"🔓 Odds publisher: post-unlock full refresh "
                    f"({now_ct:%H:%M:%S %Z}) — reseeding every tracked game"
                )
            elif (now - last_full_refresh) >= ODDS_FULL_REFRESH_INTERVAL:
                last_full_refresh = now
                force_all = True
                print("♻️ Odds publisher: full refresh pass")

            seen, posted, failed = publish_once(force_all=force_all)

            last_poll_time = time.time()
            last_poll_games = seen
            last_poll_posted = posted
            last_poll_error = None

            if posted or failed:
                print(
                    f"📤 Odds publisher: games={seen} posted={posted} failed={failed} "
                    f"(totals: {total_posted} ok / {total_failed} failed)"
                )
        except Exception as e:
            last_poll_error = str(e)[:200]
            print(f"❌ Odds publisher pass failed: {e}")

        time.sleep(ODDS_POLL_INTERVAL)


def start_odds_publisher():
    """Start the publisher on a daemon thread. Safe to call once at startup."""
    global publisher_running
    if publisher_running:
        print("⏭️ Odds publisher already running")
        return
    threading.Thread(target=_loop, daemon=True, name="odds-publisher").start()


def status():
    """Snapshot for the /api/odds-status endpoint."""
    with _published_lock:
        tracked = len(_published)
    return {
        "running": publisher_running,
        "boards": len(ODDS_BOARDS) + len(ODDS_PERIOD_BOARDS),
        "poll_interval_s": ODDS_POLL_INTERVAL,
        "full_refresh_interval_s": ODDS_FULL_REFRESH_INTERVAL,
        "unlock_refresh_at_ct": (
            f"{ODDS_UNLOCK_REFRESH_AT[0]:02d}:{ODDS_UNLOCK_REFRESH_AT[1]:02d}"
            if ODDS_UNLOCK_REFRESH_AT
            else None
        ),
        "unlock_refresh_last_fired": (
            str(_unlock_refresh_fired_on) if _unlock_refresh_fired_on else None
        ),
        "tracked_games": tracked,
        "last_poll_time": last_poll_time,
        "last_poll_age_s": round(time.time() - last_poll_time, 1) if last_poll_time else None,
        "last_poll_games": last_poll_games,
        "last_poll_posted": last_poll_posted,
        "last_poll_error": last_poll_error,
        "total_posted": total_posted,
        "total_failed": total_failed,
        "save_line_url": FOURCASTERS_URL,
        "save_line_user": FOURCASTERS_USERNAME,
    }
