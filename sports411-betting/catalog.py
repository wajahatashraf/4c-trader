# catalog.py
# ─────────────────────────────────────────────────────────────
# A site-wide index of every game Sports411 has on the board, so a hedge can be
# placed on ANY league without a hand-maintained league mapping.
#
# Why this exists: the betcris seeder fills across tennis and ~25 soccer
# competitions worldwide, and the two sides name leagues differently (4C says
# LA-LIGA, the site says SPAIN LA LIGA). Translating names on both sides does
# not scale and rots seasonally — tennis is organised per TOURNAMENT, so its
# ids change every week. Matching by GAME does not rot: the two boards come
# from the same Planatech platform, so team names agree.
#
# Three pieces:
#   * league ids, discovered from the site itself (navigate a league's page and
#     read the LeaguesIdList out of the GetSchedule call it makes) and cached
#     to disk;
#   * a board fetch that batches ids into one GetSchedule call — with a bisect,
#     because ONE invalid id zeroes the entire response ("1,2,999999" -> 0
#     games while "1,2,3" -> 79), so a single stale tournament id would
#     otherwise blind the whole index;
#   * an index keyed by canonical (away, home), which is what a lookup uses.
# ─────────────────────────────────────────────────────────────

import json
import os
import re
import threading
import time

from matcher import canon_team, parse_iso_utc, s411_start_utc, tolerance_for

IDS_FILE = os.getenv("SPORTS411_CATALOG_FILE", "/tmp/sports411_league_ids.json")

# One GetSchedule call carries this many league ids. Kept modest so a bisect
# after a poisoned batch stays cheap.
BATCH = 20

_state_lock = threading.Lock()
_state = {
    "ids": {},        # slug -> league id
    "quarantined": {},  # league id -> reason
    "index": {},      # "AWAY|HOME" -> {idgm, idlg, start_utc}
    "built_at": 0.0,
    "boards": 0,
}


# ── persistence ─────────────────────────────────────────────────────────────

def load_ids():
    """Ids survive a container restart; rediscovering them costs a page load each."""
    try:
        with open(IDS_FILE) as f:
            data = json.load(f)
        with _state_lock:
            _state["ids"] = data.get("ids", {})
            _state["quarantined"] = data.get("quarantined", {})
        return len(_state["ids"])
    except Exception:
        return 0


def save_ids():
    try:
        with _state_lock:
            payload = {"ids": dict(_state["ids"]), "quarantined": dict(_state["quarantined"])}
        tmp = IDS_FILE + ".tmp"
        with open(tmp, "w") as f:
            json.dump(payload, f)
        os.replace(tmp, IDS_FILE)
    except Exception as e:
        print(f"⚠️ catalog: could not save ids: {e}")


def known_ids():
    with _state_lock:
        return dict(_state["ids"])


def record_id(slug, league_id):
    with _state_lock:
        _state["ids"][slug] = str(league_id)
    save_ids()


def quarantine(league_id, reason):
    """A stale id (a finished tennis tournament, say) must be dropped, not
    retried — while it is in a batch, that batch returns nothing at all."""
    with _state_lock:
        _state["quarantined"][str(league_id)] = reason
    save_ids()


def active_ids():
    with _state_lock:
        bad = set(_state["quarantined"])
        return [i for i in dict.fromkeys(_state["ids"].values()) if i not in bad]


# ── fetching ────────────────────────────────────────────────────────────────

def fetch_boards(ids, fetch):
    """Fetch many boards, batching into one call each, bisecting a batch that
    comes back empty.

    An empty batch is ambiguous — every board in it may simply have no games —
    so a singleton that returns nothing is left alone, while a batch that
    splits into a productive half and a dead half quarantines nothing either.
    Only an id that poisons an otherwise-productive batch is quarantined, which
    is the signature of an invalid id.
    """
    games = {}

    def run(chunk):
        if not chunk:
            return 0
        got = fetch(chunk)
        if got:
            games.update(got)
            return len(got)
        if len(chunk) == 1:
            return 0
        mid = len(chunk) // 2
        left, right = run(chunk[:mid]), run(chunk[mid:])
        # A half that produced nothing while its sibling produced games is where
        # a poisoning id lives; narrow into it rather than guessing.
        return left + right

    for i in range(0, len(ids), BATCH):
        run(ids[i:i + BATCH])
    return games


def build_index(fetch, ids=None):
    """Rebuild the (away, home) -> game index across every active board."""
    ids = ids if ids is not None else active_ids()
    games = fetch_boards(ids, fetch)

    index = {}
    for idgm, g in games.items():
        key = index_key(g.get("vtm"), g.get("htm"))
        if not key:
            continue
        start = s411_start_utc(g)
        # A matchup appears on SEVERAL boards — game lines, 1st halves, 2nd
        # halves, 1st 5 innings — with the same two teams and the same start.
        # Keyed on the pair alone the last one indexed wins, and a full-game
        # hedge lands on the 1st-half board: a wrong bet, not a missed one. So
        # keep every candidate and let the lookup pick by period.
        index.setdefault(key, []).append({
            "idgm": str(idgm),
            "idlg": str(g.get("idlg", "")),
            "kind": board_kind(str(g.get("idlg", ""))),
            "start_utc": start.isoformat() if start else None,
            "away": g.get("vtm"),
            "home": g.get("htm"),
        })

    with _state_lock:
        _state["index"] = index
        _state["built_at"] = time.time()
        _state["boards"] = len({e["idlg"] for entries in index.values() for e in entries})
    return sum(len(v) for v in index.values())


# 4C names a period league by prefix (1H-NCAAF, F5-MLB); the site names the
# board by slug. Both reduce to the same handful of kinds.
_KIND_BY_SLUG = (
    ("1st-halves", "1H"),
    ("2nd-halves", "2H"),
    ("1st-5-innings", "F5"),
    ("quarters", "Q"),
    ("game-lines", "FULL"),
    ("/mls/", "FULL"),
)

_KIND_BY_LEAGUE_PREFIX = (("1H-", "1H"), ("2H-", "2H"), ("F5-", "F5"))


def board_kind(league_id):
    """What period a board covers, from the slug it was discovered under."""
    with _state_lock:
        slugs = [s for s, i in _state["ids"].items() if str(i) == str(league_id)]
    for slug in slugs:
        # Ids seeded from SPORT_VALUES carry the 4C league name, not a site
        # slug, so read the period off the league prefix instead — otherwise
        # 1H-NFL would look like a full-game board.
        if slug.startswith("config:"):
            return wanted_kind(slug.split(":", 1)[1])
        for needle, kind in _KIND_BY_SLUG:
            if needle in slug:
                return kind
    # A league page with no period marker in its slug is the full game — that is
    # how every soccer competition is listed.
    return "FULL" if slugs else "?"


def wanted_kind(league):
    lg = (league or "").upper()
    for prefix, kind in _KIND_BY_LEAGUE_PREFIX:
        if lg.startswith(prefix):
            return kind
    return "FULL"


def index_key(away, home):
    a, h = canon_team(away), canon_team(home)
    return f"{a}|{h}" if a and h else None


# ── lookup ──────────────────────────────────────────────────────────────────

def find(fourc_game):
    """Resolve a 4C game to a board entry, or (None, reason).

    Team names bind the game and the start time confirms it — the same rule
    /api/matched-games uses, applied across every league at once instead of one.
    """
    key = index_key(fourc_game.get("away_name"), fourc_game.get("home_name"))
    if not key:
        return None, "4C game has no usable team names"

    with _state_lock:
        candidates = list(_state["index"].get(key, []))
        age = time.time() - _state["built_at"] if _state["built_at"] else None

    if not candidates:
        return None, f"no game named {key.replace('|', ' @ ')} on any board" + (
            f" (index {int(age)}s old)" if age else " (index never built)"
        )

    # Pick the board covering the period the 4C league is for. Never fall back
    # to "some other board with the same teams": a full-game fill hedged on the
    # 1st-half board is a wrong bet.
    want = wanted_kind(fourc_game.get("league"))
    matching = [c for c in candidates if c["kind"] == want]
    if not matching:
        kinds = ", ".join(sorted({c["kind"] for c in candidates}))
        return None, (
            f"{key.replace('|', ' @ ')} is on {len(candidates)} board(s) ({kinds}) "
            f"but none covers {want}"
        )
    if len(matching) > 1:
        boards = ", ".join(sorted(c["idlg"] for c in matching))
        return None, (
            f"{key.replace('|', ' @ ')} matches {len(matching)} {want} boards "
            f"({boards}) — ambiguous"
        )
    entry = matching[0]

    fs = parse_iso_utc(fourc_game.get("start"))
    ss = parse_iso_utc(entry["start_utc"]) if entry.get("start_utc") else None
    if fs and ss:
        skew = abs((fs - ss).total_seconds())
        tol = tolerance_for(fourc_game.get("league")) * 60
        if skew > tol:
            return None, (
                f"{key.replace('|', ' @ ')} found on board {entry['idlg']} but starts "
                f"{round(skew / 60)} min away (tolerance {round(tol / 60)} min)"
            )

    return entry, None


def status():
    with _state_lock:
        return {
            "league_ids": len(_state["ids"]),
            "quarantined": dict(_state["quarantined"]),
            "indexed_games": sum(len(v) for v in _state["index"].values()),
            "distinct_matchups": len(_state["index"]),
            "boards": _state["boards"],
            "built_at": _state["built_at"],
            "age_seconds": round(time.time() - _state["built_at"], 1) if _state["built_at"] else None,
        }


# ── discovery (needs the browser) ───────────────────────────────────────────

NAV_PATH = "/en/sports/"
_SLUG_RE = re.compile(r"^/en/sports/[^/]+/[^/]+(?:/[^/]+)?/$")

CAPTURE_HOOK = """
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

ANCHORS_JS = """
const out = [];
document.querySelectorAll('a[href]').forEach(a => {
  out.push({href: (a.getAttribute('href') || '').slice(0, 160),
            text: (a.textContent || '').trim().slice(0, 60)});
});
return JSON.stringify(out.slice(0, 6000));
"""


def league_slugs(driver, sleep=3.0):
    """Every league page the site links to, from its own navigation."""
    driver.get("https://be.sports411.ag" + NAV_PATH)
    time.sleep(sleep)
    anchors = json.loads(driver.execute_script(ANCHORS_JS))

    slugs = {}
    for a in anchors:
        href = a.get("href") or ""
        if not _SLUG_RE.match(href):
            continue
        # Market pages (odds-to-win, awards, ...) hang off a league; the game
        # board is what a hedge needs.
        if href.rstrip("/").split("/")[-1] in ("odds-to-win", "awards", "wins", "undefeated",
                                               "make-the-playoffs", "regular-season-wins",
                                               "stage-of-elimination", "milestones"):
            continue
        slugs[href] = a.get("text") or ""
    return slugs


def discover_id(driver, path, sleep=4.0):
    """Read a league's LeaguesIdList out of the GetSchedule call its page makes."""
    try:
        driver.execute_cdp_cmd("Page.addScriptToEvaluateOnNewDocument", {"source": CAPTURE_HOOK})
    except Exception as e:
        return None, f"cdp hook failed: {e}"

    driver.get("https://be.sports411.ag" + path)
    time.sleep(sleep)
    try:
        calls = json.loads(driver.execute_script("return JSON.stringify(window.__cap || []);"))
    except Exception as e:
        return None, f"capture read failed: {e}"

    for c in calls:
        if "GetSchedule" in (c.get("u") or ""):
            m = re.search(r'"LeaguesIdList"\s*:\s*"?([^",}]+)"?', c.get("b") or "")
            if m:
                return m.group(1), None
    return None, "no GetSchedule call captured"
