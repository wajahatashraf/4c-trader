# monitors.py
# ─────────────────────────────────────────────────────────────
# Background health check + RAM monitor threads
# ─────────────────────────────────────────────────────────────

import hashlib
import json
import os
import random
import threading
import time

import psutil

import report_log
from browser import timed_call_api, token_seconds_remaining, probe_token_rotation
from config import (
    HEALTH_CHECK_INTERVAL,
    RAM_CHECK_INTERVAL,
    RAM_CRITICAL,
    OFFERING_URL,
    ADD_TO_WAGER_URL,
    SPORT_CONFIGS,
    BETTING_PROBE_ENABLED,
    BETTING_PROBE_URL,
    BETTING_PROBE_PAYLOAD,
    BETTING_PROBE_MIN_INTERVAL_S,
    BETTING_PROBE_MAX_INTERVAL_S,
    WRITE_CANARY_ENABLED,
    WRITE_CANARY_SPORT,
    WRITE_CANARY_MIN_INTERVAL_S,
    WRITE_CANARY_MAX_INTERVAL_S,
    WRITE_CANARY_LOCK_WAIT_S,
    RELOGIN_WARM_OFFERING,
    PENDING_WAGERS_URL,
    PENDING_WAGERS_PAYLOAD,
    TOKEN_ROTATION_PROBE_ENABLED,
)
from session import lock, wager_lock, _safe_relogin, kill_zombie_chromes
from telegram import send_telegram_message

# Refresh the book's JWT this many seconds BEFORE its `exp`, so a bet never
# discovers a dead session mid-flight. The token lasts ~2h, but betamapola
# kills the session server-side AHEAD of the JWT's own exp claim — observed
# 2026-07-01 (ticket 135788305): SessionExpired returned with ~138s still on
# the token, so the old 120s buffer could never fire first. Keep this well
# above the observed early-kick margin.
TOKEN_REFRESH_BUFFER_S = int(os.getenv("TOKEN_REFRESH_BUFFER_S", "300"))

# Age-based proactive soft relogin: write-side session kicks correlate with
# time since OUR login (07-02..07-09 stats: <10 min ≈ 25% first-attempt kick,
# >17 min ≈ 85%), and a fresh login always wins. Refreshing every ~10 min
# keeps bets on young sessions instead of paying a reactive relogin (or a
# retry-path miss) on the bet's critical path. 0 disables. A ±60s jitter is
# applied per cycle so the logins aren't machine-regular.
PROACTIVE_RELOGIN_S = int(os.getenv("PROACTIVE_RELOGIN_S", "600"))
PROACTIVE_RELOGIN_JITTER_S = int(os.getenv("PROACTIVE_RELOGIN_JITTER_S", "60"))


# betamapola returns this when the JWT was kicked by another login. Only shows
# on write-side endpoints — read-side GetSportOffering looks healthy after a
# takeover, so the write-gated probe below is what actually catches it.
_TAKEOVER_PHRASES = (
    "another user has taken over your session",
    "another user has taken over",
)


def _looks_like_takeover(msg) -> bool:
    if not msg:
        return False
    low = str(msg).lower()
    return any(p in low for p in _TAKEOVER_PHRASES)


# ═══════════════════════════════════════════════════════════════
#  PENDING-WAGERS TRACKER
# ═══════════════════════════════════════════════════════════════
# Each health cycle, fetch the account's pending-wager list
# (reports.asmx/GetPendingWagers) and log a compact summary; any row not seen
# on the previous cycle is logged in full + emitted as a queryable report_log
# event ("pending_wager_new"). This surfaces phantom fills: wagers the book
# holds that never produced a bet_placed (e.g. "Wager already processed"
# retries). Note Betting.asmx/GetOpenPlays is NOT this list — DGS "open
# plays" are open parlay/teaser slots.

_pending_wagers_seen = None  # None until the first parsed response (baseline)
_pending_wagers_schema_dumped = False  # one-time raw Data dump to pin the schema


def _pending_wager_key(row):
    """Stable identity for one pending-wager row: ticket/wager/item when
    present, else a content hash so an unknown schema still dedupes."""
    t = row.get("TicketNumber")
    if t not in (None, 0, "", "0"):
        return f"ticket={t}/w={row.get('WagerNumber', 0)}/i={row.get('itemNumber', 0)}"
    try:
        blob = json.dumps(row, sort_keys=True, default=str)
    except Exception:
        blob = repr(row)
    return "sha1=" + hashlib.sha1(blob.encode()).hexdigest()[:16]


def _extract_wager_rows(data):
    """GetPendingWagers returns Data as a bare list of row dicts (verified
    live 2026-07-09); stay tolerant of a dict wrapping one or more lists."""
    if isinstance(data, list):
        return [r for r in data if isinstance(r, dict)]
    if isinstance(data, dict):
        rows = []
        for v in data.values():
            if isinstance(v, list):
                rows.extend(r for r in v if isinstance(r, dict))
        return rows
    return []


def _track_pending_wagers(driver, token):
    """Fetch + diff the pending-wager list. Never raises — must not break the
    health loop."""
    global _pending_wagers_seen, _pending_wagers_schema_dumped
    try:
        _, raw, dur = timed_call_api(driver, token, PENDING_WAGERS_URL,
                                     PENDING_WAGERS_PAYLOAD)
        d = json.loads(raw).get("d", {}) if raw else {}
        data = d.get("Data")
        if data is None:
            # Null Data is a hiccup/unexpected shape — don't reset the seen-
            # set on it, or every row would re-log as new on the next cycle.
            print(f"📖 Pending wagers: Data null (Code={d.get('Code')} "
                  f"Msg={str(d.get('Message'))[:80]})")
            return
        if not _pending_wagers_schema_dumped:
            _pending_wagers_schema_dumped = True
            print("📖 Pending-wagers raw Data (one-time schema dump): "
                  f"{json.dumps(data, default=str)[:2000]}")
        keyed = [(_pending_wager_key(r), r) for r in _extract_wager_rows(data)]
        print(f"📖 Pending wagers ({dur:.2f}s): {len(keyed)} "
              f"[{', '.join(k for k, _ in keyed)}]")
        if _pending_wagers_seen is None:
            for k, r in keyed:
                print(f"📖 Pending-wagers baseline {k}: "
                      f"{json.dumps(r, default=str)[:1500]}")
            _pending_wagers_seen = {k for k, _ in keyed}
            return
        for k, r in keyed:
            if k not in _pending_wagers_seen:
                print(f"🆕 New pending wager {k}: {json.dumps(r, default=str)[:1500]}")
                report_log.emit("pending_wager_new", wager_key=k, wager=r,
                                pending_count=len(keyed))
        _pending_wagers_seen = {k for k, _ in keyed}
    except Exception as exc:
        print(f"⚠️ Pending-wagers tracker error (ignored): {exc}")


def _accepted_epoch_s(row):
    """AcceptedDateTime arrives as '/Date(1784130220407)/' (epoch ms)."""
    raw = str(row.get("AcceptedDateTime") or "")
    digits = "".join(ch for ch in raw if ch.isdigit())
    return int(digits) / 1000.0 if digits else None


def find_pending_wager_for_game(driver, token, game_num, max_age_s=180):
    """Fetch the live pending-wager list and report whether a wager for
    game_num was accepted within the last max_age_s seconds.

    Returns (status, row):
      ("found", row)    — a fresh pending wager for this game exists on the book
      ("absent", None)  — the list was fetched OK and holds no such wager
      ("unknown", None) — the check itself failed; DO NOT retry the bet on this

    Used by the bet path to disambiguate "Wager already processed.": "found"
    means the wager actually landed (report the fill, never re-bet); "absent"
    means the error was GBS slip-state noise and a retry is safe; "unknown"
    must fail closed — retrying without proof of absence risks a double bet.
    Never raises. Recency is judged from the book's AcceptedDateTime — a true
    UTC epoch (verified 2026-07-15: /Date(1784130220407)/ matched our logs to
    the second) — against our wall clock; rows without a parseable timestamp
    count as recent to stay on the safe (no re-bet) side.
    """
    try:
        # Callers (bet_placer failure paths) never hold session.lock here;
        # the plain Lock is NOT reentrant, so this must not be called from
        # inside a `with lock:` block.
        with lock:
            _, raw, _ = timed_call_api(driver, token, PENDING_WAGERS_URL,
                                       PENDING_WAGERS_PAYLOAD)
        d = json.loads(raw).get("d", {}) if raw else {}
        data = d.get("Data")
        if not d.get("IsSuccess", False) or data is None:
            print(f"⚠️ find_pending_wager_for_game: unusable response "
                  f"(Code={d.get('Code')} Msg={str(d.get('Message'))[:80]})")
            return "unknown", None
        rows = _extract_wager_rows(data)
        candidates = [r for r in rows
                      if str(r.get("GameNum")) == str(game_num)]
        if not candidates:
            return "absent", None
        for r in candidates:
            accepted = _accepted_epoch_s(r)
            if accepted is None or time.time() - accepted <= max_age_s:
                print(f"📖 Pending wager found for game {game_num}: "
                      f"{_pending_wager_key(r)} accepted={r.get('AcceptedDateTimeString')}")
                return "found", r
        return "absent", None
    except Exception as exc:
        print(f"⚠️ find_pending_wager_for_game error: {exc}")
        return "unknown", None


# ═══════════════════════════════════════════════════════════════
#  HEALTH CHECK
# ═══════════════════════════════════════════════════════════════

health_check_running = False
last_health_check_time = None
last_health_check_status = None

_HEALTH_CHECK_PAYLOAD = {
    "sportType": "Basketball",
    "sportSubType": "NBA",
    "wagerType": "Straight Bet",
    "hoursAdjustment": 0,
    "gameNum": None,
    "parentGameNum": None,
    "periodNumber": None,
    "requestMode": None,
    "teaserName": "",
}


def _offering_payload(sport_type, sport_sub_type, game_num=None):
    """GetSportOffering request body for one board."""
    return {
        "sportType": sport_type,
        "sportSubType": sport_sub_type,
        "wagerType": "Straight Bet",
        "hoursAdjustment": 0,
        "gameNum": game_num,
        "parentGameNum": None,
        "periodNumber": None,
        "requestMode": None,
        "teaserName": "",
    }


def _distinct_boards():
    """Every unique (sportType, sportSubType) in SPORT_CONFIGS.

    Several league codes share one board (F5-MLB rides MLB, all seven football
    codes ride Football/""), so de-dupe or the warm-up repeats calls for free.
    """
    seen = []
    for cfg in SPORT_CONFIGS.values():
        key = (cfg["sportType"], cfg["sportSubType"])
        if key not in seen:
            seen.append(key)
    return seen


def _warm_offering_state():
    """Register every configured board with a freshly logged-in session.

    A new session answers GetSportOffering with Data:null until something asks
    for that board, so without this the first bet after a relogin can find an
    empty board and pay a second relogin to rescue itself (see
    RELOGIN_WARM_OFFERING in config.py). Runs off the bet's critical path and
    never raises — a failed warm-up just leaves the board as cold as it is today.

    Reads driver/token per board rather than taking them as arguments: the sweep
    spans ~3.5s and a bet-path relogin can rotate the JWT underneath it, which
    would otherwise leave every remaining board warming with a dead token.
    """
    import session

    if not RELOGIN_WARM_OFFERING or session.driver is None:
        return
    warmed, empty, failed = 0, 0, 0
    t0 = time.time()
    for sport_type, sport_sub_type in _distinct_boards():
        try:
            # Selenium drivers are not thread-safe and every other caller of
            # timed_call_api holds `lock` (fetch_live_games, the health probe,
            # bet_placer). Warming ran without it, and _safe_relogin has already
            # cleared relogin_in_progress — and may have spawned
            # _drain_pending_bets — by the time we get here, so a queued or live
            # bet can be driving the same driver. Per-board rather than around
            # the whole loop: the boards are independent, and holding it for the
            # full ~3.5s would block bets longer than a cold board costs.
            with lock:
                _, resp, _ = timed_call_api(
                    session.driver, session.current_token, OFFERING_URL,
                    _offering_payload(sport_type, sport_sub_type),
                )
            d = json.loads(resp).get("d", {})
            rows = ((d.get("Data") or {}).get("GameLines") or [])
            if rows:
                warmed += 1
            else:
                empty += 1
        except Exception:
            failed += 1
    print(f"🔥 Offering warm-up ({time.time() - t0:.2f}s): "
          f"{warmed} board(s) with rows, {empty} empty, {failed} failed")
    report_log.emit("slow_step", kind="offering_warmup",
                    boards_with_rows=warmed, boards_empty=empty,
                    boards_failed=failed,
                    elapsed_s=round(time.time() - t0, 3))


def _write_canary():
    """OPT-IN. AddToWager on a real game — the only call proven to surface a
    DGS supersession kick (config.py has the full evidence trail).

    Returns (kicked: bool, reason: str). Never raises: an unparseable or 500
    response is inconclusive, not a takeover, so it can never start a relogin
    storm. riskAmt/toWinAmt are 0 and no ProcessTicket follows, so nothing is
    placed — but this DOES touch the server-side wager slip, which is why it is
    off by default.
    """
    cfg = SPORT_CONFIGS.get(WRITE_CANARY_SPORT.upper())
    if not cfg:
        print(f"⚠️ Write canary: '{WRITE_CANARY_SPORT}' is not a SPORT_CONFIGS key — skipped")
        return False, ""

    # This mutates the server-side wager slip, so it has to respect the same
    # lock a bet does — otherwise it can land between a bet's AddToWager and its
    # ProcessTicket, the exact interleaving wager_lock exists to stop.
    # session.bet_in_progress is only snapshotted at the top of the health
    # cycle, so it is not sufficient on its own. Lock order is
    # wager_lock -> lock, matching place_bet; the reverse order would deadlock.
    # If a bet already holds it, skip the cycle — that bet surfaces any kick
    # itself, which is the whole point of the canary.
    if not wager_lock.acquire(timeout=WRITE_CANARY_LOCK_WAIT_S):
        print("⏭️ Write canary skipped — a bet holds the wager lock")
        return False, ""
    try:
        return _write_canary_locked(cfg)
    finally:
        wager_lock.release()


def _write_canary_locked(cfg):
    """Body of the canary, run with wager_lock already held.

    Reads driver/token here rather than taking them from the call site: we may
    have waited up to WRITE_CANARY_LOCK_WAIT_S for wager_lock, and the bet that
    held it can have relogged in and rotated the JWT in that time. Probing with
    the pre-wait token would come back SessionExpired, which the canary would
    read as a live kick and answer with a relogin that queues incoming fills —
    a self-inflicted outage in exactly the window it exists to protect. place_bet
    has the same discipline: it reads session.current_token at each call, under
    the lock.
    """
    import session

    if session.driver is None:
        return False, ""
    try:
        with lock:
            _, resp, _ = timed_call_api(
                session.driver, session.current_token, OFFERING_URL,
                _offering_payload(cfg["sportType"], cfg["sportSubType"]),
            )
        rows = ((json.loads(resp).get("d", {}).get("Data") or {}).get("GameLines") or [])
    except Exception as e:
        print(f"⚠️ Write canary: offering fetch failed ({e}) — skipped")
        return False, ""
    if not rows:
        # No game to probe against. Not evidence either way.
        return False, ""

    game = rows[0]
    payload = {
        "subWagerType": "S",
        "gameNumber": game.get("GameNum"),
        "periodNumber": game.get("PeriodNumber", 0),
        "chosenTeamIdx": "1",
        "riskAmt": 0,
        "toWinAmt": 0,
        "isLineUpdate": False,
        "keepOpenPlay": False,
    }
    try:
        with lock:
            _, raw, dur = timed_call_api(
                session.driver, session.current_token, ADD_TO_WAGER_URL, payload)
        d = json.loads(raw).get("d", {})
    except Exception as e:
        print(f"⚠️ Write canary inconclusive (ignored): {e}")
        return False, ""

    msg = d.get("Message")
    code = d.get("Code")
    expired = d.get("SessionExpired")
    kicked = bool(_looks_like_takeover(msg) or code == 5 or expired is True)
    report_log.emit("write_canary", game_num=game.get("GameNum"),
                    code=code, session_expired=expired,
                    message=str(msg or "")[:120], kicked=kicked,
                    elapsed_s=round(dur, 3))
    if kicked:
        reason = f"write canary: Code={code} SessionExpired={expired} Msg={str(msg)[:100]}"
        print(f"☠️ Write canary caught the kick ({dur:.2f}s): {reason}")
        return True, reason
    print(f"✅ Write canary OK ({dur:.2f}s)")
    return False, ""


def session_health_check_loop():
    global health_check_running, last_health_check_time, last_health_check_status
    import session

    health_check_running = True
    consecutive_failures = 0
    next_probe_at = 0.0  # write-gated probe fires on a randomized cadence
    next_canary_at = 0.0  # write-side canary, same idea (opt-in, see config)
    # Age threshold for the next proactive relogin, re-jittered after each one.
    next_age_relogin_at = PROACTIVE_RELOGIN_S + random.uniform(
        -PROACTIVE_RELOGIN_JITTER_S, PROACTIVE_RELOGIN_JITTER_S)
    print("🔄 Background session health check started (Amapola)")
    time.sleep(15)

    while health_check_running:
        needs_relogin = False
        relogin_reason = ""
        run_canary = False

        try:
            if session.relogin_in_progress or session.bet_in_progress:
                time.sleep(HEALTH_CHECK_INTERVAL)
                continue

            # ── Proactive token refresh ──
            # The book's JWT carries an `exp` (~2h life). Decode it locally (no
            # network) and soft-relogin shortly BEFORE it lapses, so a bet never
            # has to discover a dead session and pay the reactive relogin cost.
            # Falls through to the normal probe when there's no usable exp.
            remaining = token_seconds_remaining(session.current_token)
            if (remaining is not None and remaining <= TOKEN_REFRESH_BUFFER_S
                    and not session.relogin_in_progress):
                print(f"⏰ Token exp in {remaining}s (≤ {TOKEN_REFRESH_BUFFER_S}s) — "
                      f"proactive soft relogin (Amapola)")
                try:
                    _safe_relogin()
                    new_remaining = token_seconds_remaining(session.current_token)
                    last_health_check_status = f"PROACTIVE_REFRESH (new exp in {new_remaining}s)"
                    print(f"✅ Proactive token refresh OK — new token exp in {new_remaining}s (Amapola)")
                    _warm_offering_state()
                except Exception as e:
                    print(f"❌ Proactive token refresh failed: {e}")
                time.sleep(HEALTH_CHECK_INTERVAL)
                continue

            # ── Proactive age-based refresh ──
            # Don't let the session grow old between bets: first-attempt
            # AddToWager kicks climb steeply with session age (see
            # PROACTIVE_RELOGIN_S above). bet_in_progress was already
            # checked at the top of the loop, so this never lands a relogin
            # on a bet's critical path.
            session_age = (time.time() - session.last_login_time
                           if getattr(session, "last_login_time", None) else None)
            if (PROACTIVE_RELOGIN_S > 0 and session_age is not None
                    and session_age >= next_age_relogin_at):
                print(f"⏰ Session age {session_age:.0f}s ≥ {next_age_relogin_at:.0f}s — "
                      f"proactive soft relogin (Amapola)")
                try:
                    _safe_relogin()
                    last_health_check_status = "PROACTIVE_AGE_REFRESH"
                    print("✅ Proactive age-based relogin OK (Amapola)")
                    _warm_offering_state()
                except Exception as e:
                    print(f"❌ Proactive age-based relogin failed: {e}")
                next_age_relogin_at = PROACTIVE_RELOGIN_S + random.uniform(
                    -PROACTIVE_RELOGIN_JITTER_S, PROACTIVE_RELOGIN_JITTER_S)
                time.sleep(HEALTH_CHECK_INTERVAL)
                continue

            # ── Fast-path: a previous bet observed a write-side takeover ──
            # (betamapola SessionExpired / "taken over your session") and
            # flagged session.session_dead. Skip the read-side probe and relogin
            # immediately so the NEXT bet finds a fresh JWT instead of paying the
            # relogin on its own critical path.
            if session.session_dead:
                needs_relogin = True
                relogin_reason = f"session_dead flag set ({session.session_dead_reason})"

            with lock:
                if needs_relogin:
                    # Already decided above (session_dead) — skip the probe.
                    pass
                elif session.driver is None:
                    needs_relogin = True
                    relogin_reason = "no driver"
                else:
                    try:
                        _, resp, duration = timed_call_api(
                            session.driver, session.current_token,
                            OFFERING_URL, _HEALTH_CHECK_PAYLOAD
                        )
                        data = json.loads(resp)
                        d = data.get("d", {})
                        if d.get("IsSuccess") or (d.get("Data") or {}).get("GameLines") is not None:
                            last_health_check_time = time.time()
                            last_health_check_status = "OK"
                            consecutive_failures = 0
                            print(f"✅ Health check OK ({duration:.2f}s) - Session alive (Amapola)")
                        else:
                            raise RuntimeError("Invalid response format")

                        # ── Write-gated second probe (Phase 1b) ──
                        # GetSportOffering above succeeds even when betamapola
                        # has killed our JWT on the write side, so follow up with
                        # a Betting.asmx call that DOES surface it. Failures here
                        # are advisory: only an actual takeover / Code 5 /
                        # SessionExpired triggers relogin, so a wrong URL or
                        # transient error can never cause a relogin storm.
                        # Fires on a randomized 45–90s cadence (not every
                        # cycle) so the probe traffic isn't machine-regular.
                        if BETTING_PROBE_ENABLED and time.time() >= next_probe_at:
                            next_probe_at = time.time() + random.uniform(
                                BETTING_PROBE_MIN_INTERVAL_S,
                                BETTING_PROBE_MAX_INTERVAL_S,
                            )
                            try:
                                _, probe_resp, probe_dur = timed_call_api(
                                    session.driver, session.current_token,
                                    BETTING_PROBE_URL, BETTING_PROBE_PAYLOAD,
                                )
                                try:
                                    probe_data = json.loads(probe_resp)
                                    probe_d = probe_data.get("d", {})
                                except Exception:
                                    probe_d = {}
                                probe_msg = probe_d.get("Message")
                                probe_code = probe_d.get("Code")
                                probe_session_expired = probe_d.get("SessionExpired")
                                if (
                                    _looks_like_takeover(probe_msg)
                                    or probe_code == 5
                                    or probe_session_expired is True
                                ):
                                    needs_relogin = True
                                    relogin_reason = (
                                        f"write-gated probe takeover: "
                                        f"Code={probe_code} Msg={str(probe_msg)[:120]}"
                                    )
                                    print(
                                        f"☠️ Write-gated probe detected takeover "
                                        f"({probe_dur:.2f}s): {relogin_reason}"
                                    )
                                else:
                                    print(f"✅ Write-gated probe OK ({probe_dur:.2f}s)")
                            except RuntimeError as probe_err:
                                probe_err_s = str(probe_err)
                                if "AUTH_EXPIRED" in probe_err_s:
                                    needs_relogin = True
                                    relogin_reason = f"write-gated probe: {probe_err_s}"
                                else:
                                    print(f"⚠️ Write-gated probe error (ignored): {probe_err_s}")
                            except Exception as probe_err:
                                print(f"⚠️ Write-gated probe exception (ignored): {probe_err}")

                        # ── Write-side canary (opt-in; the only proven detector) ──
                        # Only DECIDE here — the call itself must happen after
                        # this `with lock:` block releases. _write_canary takes
                        # wager_lock and then `lock`, and `lock` is a plain
                        # non-reentrant Lock, so invoking it from in here would
                        # deadlock the health thread on its first enabled cycle
                        # while pinning both locks and starving every bet.
                        if (WRITE_CANARY_ENABLED and not needs_relogin
                                and time.time() >= next_canary_at):
                            next_canary_at = time.time() + random.uniform(
                                WRITE_CANARY_MIN_INTERVAL_S,
                                WRITE_CANARY_MAX_INTERVAL_S,
                            )
                            run_canary = True

                        # ── Token-rotation diagnostic (read-only, never raises) ──
                        # Does betamapola hand back a fresher token than we pin?
                        if TOKEN_ROTATION_PROBE_ENABLED:
                            probe_token_rotation(
                                session.driver, session.current_token, BETTING_PROBE_URL
                            )

                        # ── Pending-wagers tracker (read-only, never raises) ──
                        _track_pending_wagers(session.driver, session.current_token)

                    except RuntimeError as e:
                        err = str(e)
                        consecutive_failures += 1
                        last_health_check_status = f"ERROR: {err}"

                        if "SERVER_500" in err:
                            if consecutive_failures >= 2:
                                needs_relogin = True
                                relogin_reason = err
                            else:
                                print(f"⚠️ Health check SERVER_500 (attempt {consecutive_failures}) — will retry")
                        elif "AUTH_EXPIRED" in err or "CONNECTION_ERROR" in err:
                            needs_relogin = True
                            relogin_reason = err
                        elif consecutive_failures >= 3:
                            # A dead session can answer the offering call with a
                            # parseable-but-empty body ("Invalid response format")
                            # forever — observed 2026-07-10 when a garbage-wGBS
                            # AddToWager killed the session and the loop errored
                            # every cycle without ever relogging in. Reset the
                            # counter so a still-broken book retriggers at most
                            # once per 3 cycles, not every cycle.
                            needs_relogin = True
                            relogin_reason = (
                                f"{consecutive_failures} consecutive health failures: {err}"
                            )
                            consecutive_failures = 0
                            print(f"☠️ Health check failing repeatedly ({err}) → relogin")
                        else:
                            print(f"⚠️ Health check error: {err} (attempt {consecutive_failures})")

                    except Exception as e:
                        consecutive_failures += 1
                        last_health_check_status = f"EXCEPTION: {e}"
                        needs_relogin = True
                        relogin_reason = str(e)

            # Canary runs with `lock` released (see the decision site above) so
            # it can take wager_lock -> lock in the same order a bet does.
            if run_canary and not needs_relogin:
                canary_kicked, canary_reason = _write_canary()
                if canary_kicked:
                    needs_relogin = True
                    relogin_reason = canary_reason

            if needs_relogin and not session.relogin_in_progress:
                print(f"⚠️ Health check failed: {relogin_reason} → Proactive relogin (Amapola)")
                try:
                    _safe_relogin()
                    consecutive_failures = 0
                    last_health_check_status = "RECOVERED"
                    print("✅ Proactive relogin successful (Amapola)")
                    _warm_offering_state()
                    time.sleep(5)
                except Exception as relogin_error:
                    print(f"❌ Proactive relogin failed: {relogin_error}")
                    last_health_check_status = f"RELOGIN_FAILED: {relogin_error}"

        except Exception as e:
            print(f"❌ Health check loop error: {e}")
            last_health_check_status = f"LOOP_ERROR: {e}"

        time.sleep(HEALTH_CHECK_INTERVAL)


def start_health_check():
    global health_check_running
    if health_check_running:
        return
    threading.Thread(target=session_health_check_loop, daemon=True).start()
    print("🚀 Background health check thread started (Amapola)")


def stop_health_check():
    global health_check_running
    health_check_running = False


# ═══════════════════════════════════════════════════════════════
#  RAM MONITOR
# ═══════════════════════════════════════════════════════════════

ram_monitor_running = False
last_ram_check_time = None
last_ram_action = None


def ram_monitor_loop():
    global ram_monitor_running, last_ram_check_time, last_ram_action
    import session

    ram_monitor_running = True
    print(f"🔄 RAM monitor started (checks every {RAM_CHECK_INTERVAL}s, restarts at {RAM_CRITICAL}%)")

    while ram_monitor_running:
        try:
            mem = psutil.virtual_memory()
            used_pct = mem.percent
            used_mb = mem.used // 1024 // 1024
            total_mb = mem.total // 1024 // 1024
            last_ram_check_time = time.time()

            print(f"📊 RAM check: {used_pct:.1f}% used ({used_mb} MB / {total_mb} MB)")

            if used_pct > RAM_CRITICAL:
                last_ram_action = f"RESTARTED at {used_pct:.1f}%"
                print(f"💀 RAM at {used_pct:.1f}% — restarting...")

                try:
                    send_telegram_message(
                        f"🔴 <b>RAM Critical — Auto Restart</b>\n"
                        f"RAM: <b>{used_pct:.1f}%</b> ({used_mb} MB / {total_mb} MB)\n"
                        f"Server is restarting now. Will be back in ~30s."
                    )
                except Exception:
                    pass

                try:
                    if session.driver is not None:
                        session.driver.quit()
                except Exception:
                    pass

                kill_zombie_chromes()
                os._exit(1)
            else:
                last_ram_action = f"OK at {used_pct:.1f}%"

        except Exception as e:
            print(f"❌ RAM monitor error: {e}")
            last_ram_action = f"ERROR: {e}"

        time.sleep(RAM_CHECK_INTERVAL)


def start_ram_monitor():
    global ram_monitor_running
    if ram_monitor_running:
        print("⚠️ RAM monitor already running")
        return
    threading.Thread(target=ram_monitor_loop, daemon=True).start()
    print("🚀 RAM monitor thread started")