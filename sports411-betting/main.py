# main.py
# ─────────────────────────────────────────────────────────────
# Flask app — thin layer with endpoints only
# ─────────────────────────────────────────────────────────────

import json
import os
import re
import threading
import time

import psutil
from flask import Flask, request, jsonify

import catalog
import session
from bet_placer import place_bet
from fourc_games import find_fourcaster_game, side_for_participant
from game_matcher import match_game_with_retry, fetch_live_games
from monitors import *
from odds import format_odds
from session import create_new_driver
from telegram import *
from config import HEALTH_CHECK_INTERVAL, SPORT_META, SPORT_VALUES
from scheduler import start_scheduler, _is_active_hours, _now_central, START_HOUR, STOP_HOUR

app = Flask(__name__)


def _extract_tx_ids(payload):
    """Return the request's id-set as a deduplicated list of idempotency keys.

    id-set = ({tx_id} if tx_id truthy) ∪ (set(tx_ids) if tx_ids present),
    dropping any None/empty/blank entries.

    The singular ``tx_id`` is used by the 1x2 payload shape; the ``tx_ids``
    array is used by the legacy 2-way (moneyline/spread/total) shape, where the
    upstream pph queue may coalesce several partial fills (each with its own
    tx_id) of one resting order into a SINGLE layoff bet. ONE bet can therefore
    legitimately consume MULTIPLE tx_ids, all of which must be deduped/recorded.

    Reading only the singular key is what let betwar double-place 609516826
    (KC @ CLE total 7 -121, 2026-08-28): the first request carried
    tx_id="6a91dedb…" and filled, the resend 3s later carried the SAME id under
    tx_ids=["6a91dedb…"], read as None, and skipped the check entirely.

    Order-preserving (singular first, then array order) and deduplicated so the
    "first" id stays a stable representative for logging.
    """
    if not isinstance(payload, dict):
        return []

    ids = []
    seen = set()

    def _add(raw):
        if raw is None:
            return
        s = str(raw).strip()
        if not s or s in seen:
            return
        seen.add(s)
        ids.append(s)

    _add(payload.get("tx_id"))

    raw_tx_ids = payload.get("tx_ids")
    if isinstance(raw_tx_ids, (list, tuple, set)):
        for item in raw_tx_ids:
            _add(item)

    return ids


def _record_tx_ids(tx_ids):
    """Add every id in ``tx_ids`` to session.already_processed_txids, keeping it
    deduplicated and trimmed to the existing 250-cap (newest-first)."""
    for tid in tx_ids:
        if tid in session.already_processed_txids:
            continue
        session.already_processed_txids.insert(0, tid)
    session.already_processed_txids[:] = session.already_processed_txids[:250]


# ═══════════════════════════════════════════════════════════════
#  PLACE BET ENDPOINT
# ═══════════════════════════════════════════════════════════════

@app.route("/api/place-bet-payload", methods=["POST"])
def api_place_bet():
    # ── Schedule gate ──
    if not _is_active_hours():
        now_str = _now_central().strftime("%H:%M %Z")
        return jsonify({
            "success": False,
            "message": f"Server is outside active hours ({START_HOUR:02d}:00–{STOP_HOUR:02d}:00 Central). Current time: {now_str}",
        }), 503

    start_time = time.time()

    payload = request.json
    if not payload:
        return jsonify({"error": "No payload provided"}), 400

    # Normalize 3-way soccer ML aliases so the rest of the code only ever sees
    # bet_type=="moneyline" with team="draw" as a third valid value (same
    # convention as the bone/paradise bots).
    bet_to_place = payload.get("bet_to_place")
    if isinstance(bet_to_place, dict) and isinstance(bet_to_place.get("type"), str):
        _raw_type = bet_to_place["type"].strip().lower()
        if _raw_type in ("moneyline1x2", "moneyline_1x2", "moneyline-1x2", "moneyline_3way", "moneyline3way"):
            bet_to_place["type"] = "moneyline"

    # ── Idempotency check (before lock — fast reject) ──
    # id-set spans BOTH payload shapes: the singular "tx_id" (1x2 shape) and the
    # "tx_ids" array (legacy 2-way shape, where one layoff bet may package
    # several partial-fill tx_ids). Dedup/record must use the full set; logging
    # keeps the first id as the representative.
    tx_ids = _extract_tx_ids(payload)
    tx_id = tx_ids[0] if tx_ids else None
    # Any-overlap = duplicate: if ANY id in the set was already processed,
    # reject the whole request.
    dup_ids = [t for t in tx_ids if t in session.already_processed_txids]
    if dup_ids:
        print(f"⚠️ Duplicate tx_id rejected: {dup_ids}")
        return jsonify({"success": False, "message": f"tx_id {dup_ids[0]} already processed"}), 200

    # ── 4Casters game identity (resolved ONCE, off the retry loop) ──
    # A caller that only knows a 4C gameID sends `fourc_game_id` + `league`.
    # The 4C board lookup happens HERE — cached, and outside the bet lock — so
    # match_game can pair that game against each freshly fetched Sports411
    # schedule without another 4C round trip inside the retry loop.
    if payload.get("fourc_game_id") and not payload.get("match_id") and not payload.get("uuid"):
        league = (
            payload.get("league") or (bet_to_place or {}).get("sport_name") or ""
        ).strip().upper()
        if not league:
            return jsonify({
                "success": False,
                "message": "fourc_game_id requires `league` (or bet_to_place.sport_name)",
            }), 400

        try:
            fourc_game = find_fourcaster_game(payload["fourc_game_id"], league)
        except Exception as e:
            print(f"❌ 4C board fetch failed for {league}: {e}")
            return jsonify({
                "success": False,
                "message": f"could not fetch the 4Casters {league} board: {e}",
            }), 502

        if not fourc_game:
            msg = f"4C game {payload['fourc_game_id']} is not on the {league} board"
            print(f"❌ {msg}")
            elapsed = time.time() - start_time
            send_no_game_notification(payload, [{"error": msg}], time_taken=elapsed)
            return jsonify({
                "is_game_matched": False,
                "success": False,
                "message": msg,
                "mismatch": [{"error": msg}],
                "oddsDifferent": False,
                "newOdds": None,
                "time_taken": round(elapsed, 2),
            }), 404

        # Now the Sports411 side. A league with no SPORT_VALUES entry is not the
        # end of the road: the catalogue indexes every board on the site by team
        # pair, so the game can still be found. That is what lets the seeder
        # hedge leagues nobody hand-mapped — which is most of them, since it
        # fills across tennis and ~25 soccer competitions.
        if league not in SPORT_VALUES:
            entry, why = catalog.find(fourc_game)
            if entry:
                print(f"🗂️ catalogue: {league} → board {entry['idlg']} game {entry['idgm']}")
                payload["match_id"] = entry["idgm"]
                payload["_league_ids"] = [entry["idlg"]]
            else:
                msg = (
                    f"league {league} has no Sports411 board id and the catalogue "
                    f"could not place the game: {why}"
                )
                print(f"❌ {msg}")
                elapsed = time.time() - start_time
                send_no_game_notification(payload, [{"error": msg}], time_taken=elapsed)
                return jsonify({
                    "is_game_matched": False,
                    "success": False,
                    "message": msg,
                    "mismatch": [{"error": msg}],
                    "oddsDifferent": False,
                    "newOdds": None,
                    "time_taken": round(elapsed, 2),
                }), 422

        if league not in SPORT_META:
            print(f"⚠️ {league} has no SPORT_META entry — the wager will be built "
                  f"with NBA/basketball metadata")

        # Bind the side by participant id when the caller sent one. Names pick
        # the game; ids pick the side — a side flip is the expensive mistake.
        participant_id = (bet_to_place or {}).get("participant_id")
        if isinstance(bet_to_place, dict) and participant_id and not bet_to_place.get("team"):
            side = side_for_participant(fourc_game, participant_id)
            if not side:
                msg = (
                    f"participant {participant_id} is not on 4C game "
                    f"{payload['fourc_game_id']} ({fourc_game.get('away_name')} @ "
                    f"{fourc_game.get('home_name')}) — not guessing a side"
                )
                print(f"❌ {msg}")
                elapsed = time.time() - start_time
                send_no_game_notification(payload, [{"error": msg}], time_taken=elapsed)
                return jsonify({
                    "is_game_matched": True,
                    "success": False,
                    "message": msg,
                    "mismatch": [{"error": msg}],
                    "oddsDifferent": False,
                    "newOdds": None,
                    "time_taken": round(elapsed, 2),
                }), 422
            bet_to_place["team"] = side
            print(f"🔗 participant {participant_id} → team {side}")

        payload["_fourc_game"] = fourc_game
        payload.setdefault(
            "team_names",
            f"{fourc_game.get('away_name')} @ {fourc_game.get('home_name')}",
        )
        if isinstance(bet_to_place, dict):
            bet_to_place.setdefault("sport_name", league)

    # ── Serialize: only one bet processed at a time ──
    with session.bet_lock:
        session.bet_in_progress = True
        try:
            game, mismatch = match_game_with_retry(payload)

            if not game:
                time_taken = time.time() - start_time
                return _handle_no_game(payload, mismatch, time_taken)

            is_aggregator = payload.get("is_aggregator_bet", False)
            result = place_bet(game, payload["bet_to_place"], start_time=start_time,
                               is_aggregator_bet=is_aggregator)
            time_taken = time.time() - start_time

            # Record every id the bet consumed
            if tx_ids and result.get("success") is True:
                _record_tx_ids(tx_ids)
                print(f"✅ tx_id(s) {tx_ids} recorded as processed")

            # Check if odds changed
            odds_different = False
            new_odds = None
            bet_to_place = payload.get("bet_to_place", {})
            expected_odds = bet_to_place.get("odds") or bet_to_place.get("oddds")
            if expected_odds is not None and result.get("success"):
                resp = result.get("response", {})
                wagers = resp.get("Wagers", [])
                # Sports411 doesn't return new odds in the wager response;
                # odds change detection is handled upstream in bet_placer validation
                pass

            return jsonify({
                "is_game_matched": True,
                "bet_result": result,
                "oddsDifferent": odds_different,
                "newOdds": new_odds,
                "time_taken": round(time_taken, 2),
            })
        finally:
            session.bet_in_progress = False


def _handle_no_game(payload, mismatch, time_taken):
    """Handle the case where no matching game was found after retries."""
    match_id_val = payload.get("match_id")
    payload_uuid = payload.get("uuid")
    bet_to_place_info = payload.get("bet_to_place", {})

    # Find the odds-mismatch entry — could be keyed by match_id or uuid
    odds_mismatch_entry = None
    if mismatch:
        for m in mismatch:
            if "expected_odds" not in m:
                continue
            m_id = m.get("match_id")
            m_uuid = m.get("uuid")
            if m_id and match_id_val is not None and m_id == str(match_id_val):
                odds_mismatch_entry = m
                break
            if m_uuid and payload_uuid and m_uuid == payload_uuid.strip().upper():
                odds_mismatch_entry = m
                break

    # Display identifier for notifications
    display_id = match_id_val or payload_uuid or payload.get("fourc_game_id") or "unknown"

    if odds_mismatch_entry:
        m = odds_mismatch_entry
        teams = m.get("teams", [])
        matchup = " @ ".join(teams) if teams else payload.get("team_names", "Unknown Teams")
        exp_odds = format_odds(m.get("expected_odds", ""))
        act_odds = format_odds(m.get("actual_odds", ""))
        exp_hcap = m.get("expected_handicap", "")
        act_hcap = m.get("actual_handicap", "")
        bet_type_str = bet_to_place_info.get("type", "").upper()
        team_str = bet_to_place_info.get("team", "")
        amount = bet_to_place_info.get("amount", 0)
        handicap = bet_to_place_info.get("handicap", "")
        odds_str = format_odds(bet_to_place_info.get("odds") or bet_to_place_info.get("oddds", ""))

        if bet_type_str == "MONEYLINE":
            bet_info = f"{team_str} {odds_str} ${amount}"
        else:
            bet_info = f"{team_str} {handicap} {odds_str} ${amount}"

        if not payload.get("is_aggregator_bet", False):
            msg = (
                f"❌ <b>BET FAILED - MISMATCH (Sports411)</b>\n"
                f"Match ID: {display_id}\n"
                f"Game: {matchup}\n"
                f"Bet Type: {bet_type_str}\n"
                f"Bet: {bet_info}\n"
                f"⏱️ Time: {time_taken:.2f}s\n"
                f"\n📊 <b>Mismatch:</b>\n"
                f"Old Handicap: {exp_hcap} | Old Odds: {exp_odds} | "
                f"New Handicap: {act_hcap} | New Odds: {act_odds}"
            )
            route_notification(msg, amount)

        return jsonify({
            "is_game_matched": True,
            "success": False,
            "message": "Odds worsened - bet not placed",
            "mismatch": mismatch[:3],
            "oddsDifferent": True,
            "newOdds": int(m.get("actual_odds")) if m.get("actual_odds") is not None else None,
            "time_taken": round(time_taken, 2),
        }), 200
    else:
        send_no_game_notification(payload, mismatch, time_taken=time_taken)
        return jsonify({
            "is_game_matched": False,
            "success": False,
            "message": "No matching game found after retries",
            "mismatch": mismatch[:3] if mismatch else [],
            "oddsDifferent": False,
            "newOdds": None,
            "time_taken": round(time_taken, 2),
        }), 404


# ═══════════════════════════════════════════════════════════════
#  OTHER ENDPOINTS
# ═══════════════════════════════════════════════════════════════

@app.route("/api/live-games", methods=["GET"])
def api_live_games():
    try:
        sport_name = request.args.get("sport", "").upper() or None
        live_games, _ = fetch_live_games(sport=sport_name)
        return jsonify({
            "count": len(live_games),
            "games": [
                {
                    "match_id": idgm,
                    "teams": [g.get("vtm", ""), g.get("htm", "")],
                    "date": g.get("gmdt", ""),
                    "time": g.get("gmtm", ""),
                }
                for idgm, g in live_games.items()
            ],
        })
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route("/api/matched-games", methods=["GET"])
def api_matched_games():
    """
    Match Sports411 schedule games to 4Casters games by team + start time.
    Query param: ?league=MLB (or WORLD-CUP). Omit to do both. Read-only.
    """
    from fourc_games import fetch_fourcaster_games_cached
    from matcher import match_games, tolerance_for

    requested = request.args.get("league", "").upper()
    leagues = [requested] if requested else ["MLB", "WORLD-CUP"]

    out = {}
    for lg in leagues:
        try:
            s411_games, _ = fetch_live_games(sport=lg)
            fourc_games = fetch_fourcaster_games_cached(lg)
            matched, s411_unmatched, fourc_unmatched = match_games(
                list(s411_games.values()), fourc_games, tolerance_minutes=tolerance_for(lg)
            )
            out[lg] = {
                "tolerance_minutes": tolerance_for(lg),
                "counts": {
                    "sports411": len(s411_games),
                    "fourcaster": len(fourc_games),
                    "matched": len(matched),
                    "sports411_unmatched": len(s411_unmatched),
                    "fourcaster_unmatched": len(fourc_unmatched),
                },
                "matched": matched,
                "sports411_unmatched": s411_unmatched,
                "fourcaster_unmatched": fourc_unmatched,
            }
        except Exception as e:
            out[lg] = {"error": str(e)}

    return jsonify(out)


@app.route("/api/site-menu", methods=["GET"])
def api_site_menu():
    """READ-ONLY: load a page in the browser and return it, so the league
    catalogue can be found.

    Board ids cannot be discovered by scanning — GetSchedule zeroes the WHOLE
    response if any single id in the list is invalid ("1,2,999999" -> 0 games,
    "1,2,3" -> 79) — so an unknown league's id has to come from the site's own
    navigation, the same place a person would find it.

    ?path=/en/... to pick a page; otherwise candidates are tried until one is
    not the 404. Returns the rendered HTML (capped) plus every anchor and any
    league-ish attribute, and puts the driver back where it started.
    """
    import session
    from session import lock, create_new_driver

    js = r"""
    const out = {href: location.href, title: document.title, anchors: [], idAttrs: []};
    document.querySelectorAll('a[href]').forEach(a => {
      out.anchors.push({href: (a.getAttribute('href') || '').slice(0, 160),
                        text: (a.textContent || '').trim().slice(0, 60)});
    });
    document.querySelectorAll('*').forEach(el => {
      for (const at of el.attributes || []) {
        if (/idlg|leagueid|league-id|data-lid|data-id/i.test(at.name)) {
          out.idAttrs.push({tag: el.tagName, attr: at.name, val: String(at.value).slice(0, 40),
                            text: (el.textContent || '').trim().slice(0, 60)});
        }
      }
    });
    out.anchors = out.anchors.slice(0, 6000);
    out.idAttrs = out.idAttrs.slice(0, 1500);
    out.html = document.documentElement.outerHTML.slice(0, 400000);
    return JSON.stringify(out);
    """

    requested = request.args.get("path")
    candidates = [requested] if requested else [
        "/en/sports/",
        "/en/",
        "/",
        "/en/sports/football/nfl/game-lines/",
    ]

    results = []
    try:
        with lock:
            if session.driver is None:
                create_new_driver()
            original = session.driver.current_url

            for path in candidates:
                url = "https://be.sports411.ag" + path
                try:
                    session.driver.get(url)
                    time.sleep(3)
                    # The nav renders lazily: a collapsed sport contributes no
                    # league anchors at all, which is why a first read saw only
                    # the four expanded sports. Expand every category, then every
                    # region inside it, before collecting.
                    for _ in range(2):
                        session.driver.execute_script(
                            "document.querySelectorAll('a[href^=\"#cat_\"]')"
                            ".forEach(a => a.click());"
                        )
                        time.sleep(2.5)
                        session.driver.execute_script(
                            "document.querySelectorAll('a[href^=\"#region_\"]')"
                            ".forEach(a => a.click());"
                        )
                        time.sleep(2.5)
                    raw = json.loads(session.driver.execute_script(js))
                    raw["requested"] = url
                    results.append(raw)
                    if "not-found" not in raw.get("href", "") and raw.get("anchors"):
                        break
                except Exception as e:
                    results.append({"requested": url, "error": str(e)[:300]})

            try:
                session.driver.get(original)
            except Exception:
                pass

        return jsonify({"tried": results})
    except Exception as e:
        return jsonify({"error": str(e)}), 502


@app.route("/api/catalog", methods=["GET", "POST"])
def api_catalog():
    """The site-wide game index: GET reports it, POST rebuilds it.

    The index is what lets a hedge land on a league nobody mapped by hand — it
    keys every board's games by canonical (away, home), so a 4C game is found
    by its teams rather than by translating league names between two systems.
    """
    if request.method == "GET":
        return jsonify(catalog.status())

    if session.driver is None:
        return jsonify({"error": "no browser session yet — try again once logged in"}), 503

    try:
        n = catalog.build_index(_catalog_fetch)
        return jsonify({"indexed_games": n, **catalog.status()})
    except Exception as e:
        return jsonify({"error": str(e)}), 502


@app.route("/api/catalog/find", methods=["GET"])
def api_catalog_find():
    """READ-ONLY: resolve a 4C game the way a hedge would, without betting.

    ?fourc_game_id=<id>&league=<4C code>. This is the whole bet-path resolution
    minus the wager, so a league can be proven bettable before any money moves
    — and when a hedge fails, it says which half broke.
    """
    game_id = request.args.get("fourc_game_id")
    league = (request.args.get("league") or "").strip().upper()
    if not game_id or not league:
        return jsonify({"error": "pass ?fourc_game_id=..&league=.."}), 400

    try:
        fourc_game = find_fourcaster_game(game_id, league)
    except Exception as e:
        return jsonify({"error": f"4C board fetch failed: {e}"}), 502
    if not fourc_game:
        return jsonify({"error": f"4C game {game_id} not on the {league} board"}), 404

    mapped = SPORT_VALUES.get(league)
    entry, why = catalog.find(fourc_game)
    return jsonify({
        "fourc": {"id": fourc_game.get("id"), "away": fourc_game.get("away_name"),
                  "home": fourc_game.get("home_name"), "start": fourc_game.get("start")},
        "sport_values_id": mapped,
        "catalogue": entry,
        "catalogue_miss_reason": why,
        "resolvable": bool(mapped or entry),
        "route": "SPORT_VALUES" if mapped else ("catalogue" if entry else "none"),
    })


@app.route("/api/catalog/discover", methods=["POST"])
def api_catalog_discover():
    """Learn league ids from the site's own navigation.

    Each unknown league costs one page load (the id is only revealed by the
    GetSchedule call its page makes), so `limit` bounds a run — this walks the
    shared browser and should not be run while bets are flowing.
    """
    import session as sess
    from session import lock, create_new_driver

    limit = int(request.args.get("limit", "25"))
    learned, failed = [], []

    try:
        with lock:
            if sess.driver is None:
                create_new_driver()
            original = sess.driver.current_url

            slugs = catalog.league_slugs(sess.driver)
            known = catalog.known_ids()
            todo = [p for p in slugs if p not in known][:limit]

            for path in todo:
                league_id, err = catalog.discover_id(sess.driver, path)
                if league_id:
                    catalog.record_id(path, league_id)
                    learned.append({"path": path, "id": league_id, "name": slugs[path]})
                else:
                    failed.append({"path": path, "error": err})

            try:
                sess.driver.get(original)
            except Exception:
                pass

        return jsonify({
            "slugs_on_site": len(slugs),
            "already_known": len(known),
            "learned": learned,
            "failed": failed,
            "remaining": max(0, len(slugs) - len(known) - len(learned)),
        })
    except Exception as e:
        return jsonify({"error": str(e)}), 502


@app.route("/api/league-id", methods=["GET"])
def api_league_id():
    """READ-ONLY: discover a league's LeaguesIdList by loading its page.

    The nav gives every league as a slug but carries no numeric ids, and ids
    cannot be scanned for (one invalid id zeroes the whole GetSchedule
    response). The page itself knows: it calls GetSchedule with the right id on
    load. So hook fetch/XHR before navigating and read the id out of the call
    the page makes — which is how an unknown league becomes bettable without
    anyone hand-editing SPORT_VALUES.

    ?paths=/en/sports/soccer/europe/england-league-1/,/en/sports/...
    """
    import session
    from session import lock, create_new_driver

    hook = """
    window.__cap = [];
    (function () {
      const f = window.fetch;
      if (f) window.fetch = function (...a) {
        try { window.__cap.push({u: String(a[0] && a[0].url || a[0]),
                                 b: a[1] && a[1].body ? String(a[1].body).slice(0, 3000) : ''}); } catch (e) {}
        return f.apply(this, a);
      };
      const os = XMLHttpRequest.prototype.open, ss = XMLHttpRequest.prototype.send;
      XMLHttpRequest.prototype.open = function (m, u) { this.__u = u; return os.apply(this, arguments); };
      XMLHttpRequest.prototype.send = function (b) {
        try { window.__cap.push({u: String(this.__u), b: b ? String(b).slice(0, 3000) : ''}); } catch (e) {}
        return ss.apply(this, arguments);
      };
    })();
    """

    paths = [p for p in (request.args.get("paths") or "").split(",") if p.strip()]
    if not paths:
        return jsonify({"error": "pass ?paths=/en/sports/..."}), 400

    out = []
    try:
        with lock:
            if session.driver is None:
                create_new_driver()
            original = session.driver.current_url
            try:
                session.driver.execute_cdp_cmd(
                    "Page.addScriptToEvaluateOnNewDocument", {"source": hook}
                )
            except Exception as e:
                return jsonify({"error": f"cdp hook failed: {e}"}), 502

            for path in paths:
                path = path.strip()
                url = "https://be.sports411.ag" + path
                try:
                    session.driver.get(url)
                    time.sleep(4)
                    cap = session.driver.execute_script("return JSON.stringify(window.__cap || []);")
                    ids, calls = [], json.loads(cap)
                    for c in calls:
                        if "GetSchedule" in (c.get("u") or ""):
                            m = re.search(r'"LeaguesIdList"\s*:\s*"?([^",}]+)"?', c.get("b") or "")
                            if m and m.group(1) not in ids:
                                ids.append(m.group(1))
                    out.append({"path": path, "ids": ids, "calls": len(calls)})
                except Exception as e:
                    out.append({"path": path, "error": str(e)[:200]})

            try:
                session.driver.get(original)
            except Exception:
                pass

        return jsonify({"discovered": out})
    except Exception as e:
        return jsonify({"error": str(e)}), 502


@app.route("/api/leagues", methods=["GET"])
def api_leagues():
    """READ-ONLY league-id discovery: ?ids=<LeaguesIdList> (default empty).

    A league missing from SPORT_VALUES has no board to fetch, so hedges for it
    can never match — this is how you find its id without hand-reading the site.
    """
    from game_matcher import probe_leagues

    try:
        return jsonify({
            "configured": SPORT_VALUES,
            "probe": probe_leagues(request.args.get("ids", "")),
        })
    except Exception as e:
        return jsonify({"error": str(e)}), 502


@app.route("/api/health-status", methods=["GET"])
def api_health_status():
    now_str = _now_central().strftime("%H:%M %Z")
    return jsonify({
        "health_check_running": health_check_running,
        "last_check_time": last_health_check_time,
        "last_check_status": last_health_check_status,
        "check_interval_seconds": HEALTH_CHECK_INTERVAL,
        "driver_alive": session.driver is not None,
        "user_id": session.extracted_user_id or "from_config",
        "active_hours": f"{START_HOUR:02d}:00–{STOP_HOUR:02d}:00 Central",
        "server_active": _is_active_hours(),
        "current_time_central": now_str,
    })


@app.route("/api/ram-status", methods=["GET"])
def api_ram_status():
    mem = psutil.virtual_memory()
    return jsonify({
        "ram_monitor_running": ram_monitor_running,
        "check_interval_seconds": RAM_CHECK_INTERVAL,
        "critical_threshold_percent": RAM_CRITICAL,
        "current_usage_percent": mem.percent,
        "used_mb": mem.used // 1024 // 1024,
        "total_mb": mem.total // 1024 // 1024,
        "available_mb": mem.available // 1024 // 1024,
        "last_check_time": last_ram_check_time,
        "last_action": last_ram_action,
    })


@app.route("/", methods=["GET"])
def home():
    now_str = _now_central().strftime("%H:%M %Z")
    return jsonify({
        "status": "ok",
        "message": "Sports411 Betting Server is running ✅",
        "health_check_running": health_check_running,
        "health_check_interval": f"{HEALTH_CHECK_INTERVAL}s",
        "active_hours": f"{START_HOUR:02d}:00–{STOP_HOUR:02d}:00 Central",
        "server_active": _is_active_hours(),
        "current_time_central": now_str,
    })


# ═══════════════════════════════════════════════════════════════
#  START
# ═══════════════════════════════════════════════════════════════

def _catalog_fetch(ids):
    """Boards for a batch of league ids, as {idgm: game}."""
    games, _ = fetch_live_games(league_ids=ids)
    return games


def _seed_catalog_from_config():
    """SPORT_VALUES ids are known-valid, so the index has content from the first
    refresh instead of waiting on a discovery walk."""
    for league, league_id in SPORT_VALUES.items():
        catalog.record_id(f"config:{league}", league_id)


def _catalog_refresher():
    """Rebuild the index on a timer. Fetch only — no navigation — so it never
    disturbs the betting session the way a discovery walk would.

    It NEVER creates a driver. fetch_live_games would happily make one, and a
    refresh racing the scheduler's own launch had both threads patching
    undetected_chromedriver's binary at once — one died on a half-written file
    and took the login with it. The index simply waits for a session to exist.
    """
    interval = int(os.getenv("CATALOG_REFRESH_SECONDS", "300"))
    while True:
        try:
            if session.driver is None:
                print("🗂️ catalogue: no browser session yet — deferring refresh")
                time.sleep(30)
                continue
            n = catalog.build_index(_catalog_fetch)
            print(f"🗂️ catalogue: indexed {n} games across {catalog.status()['boards']} boards")
            time.sleep(interval)
        except Exception as e:
            print(f"⚠️ catalogue refresh failed: {e}")
            time.sleep(60)


if __name__ == "__main__":
    print("🚀 Starting Sports411 betting server")
    # Scheduler handles driver start/stop — do NOT call create_new_driver() here
    start_scheduler()
    # RAM monitor runs independently of active hours
    start_ram_monitor()

    # The catalogue: ids persist across restarts, SPORT_VALUES seeds the rest,
    # and a background thread keeps the index warm so a bet-time lookup is a
    # dict read rather than a fetch.
    restored = catalog.load_ids()
    _seed_catalog_from_config()
    print(f"🗂️ catalogue: {restored} ids restored, {len(catalog.known_ids())} known")
    threading.Thread(target=_catalog_refresher, daemon=True).start()

    app.run(host="0.0.0.0", port=5013)