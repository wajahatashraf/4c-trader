"""Drive the real betting-bot Flask server locally with the book API and
Telegram faked at their boundaries. Usage: verify_harness.py <bot_dir> <port>
"""
import json
import sys
import threading
import time
import types
import urllib.request

BOT_DIR = sys.argv[1]
PORT = int(sys.argv[2])
sys.path.insert(0, BOT_DIR)

# ── Kill-switch: no real outbound HTTP except localhost ─────────
import requests

captured_posts = []

_real_post = requests.post

def _guarded_post(url, *a, **kw):
    if "127.0.0.1" in url or "localhost" in url:
        return _real_post(url, *a, **kw)
    captured_posts.append({"url": url, "json": kw.get("json")})
    resp = requests.models.Response()
    resp.status_code = 200
    resp._content = b'{"ok": true}'
    return resp

requests.post = _guarded_post
requests.get = lambda url, *a, **kw: (_ for _ in ()).throw(
    RuntimeError(f"blocked outbound GET {url}"))

# ── Fake `browser` module: the Chrome/book boundary ─────────────
DATA_NULL = ('{"d":{"Data":null,"Code":0,"Message":"","Server":null,'
             '"IsSuccess":true,"AppLastUpdate":null,"SessionExpired":false}}')

GAME_ROW = {
    "GameNum": 115348472,
    "PeriodNumber": 0,
    "Team1ID": "Seattle Storm",
    "Team2ID": "Los Angeles Sparks",
    "Team1RotNum": 623,
    "Team2RotNum": 624,
    "Spread1": 3.5,
    "SpreadAdj1": -107,
    "Spread2": -3.5,
    "SpreadAdj2": -113,
}
BOARD = json.dumps({"d": {"IsSuccess": True, "Data": {"GameLines": [GAME_ROW]}}})
ADD_OK = json.dumps({"d": {"IsSuccess": True}})
TICKET_OK = json.dumps({"d": {"IsSuccess": True, "Data": {
    "TicketNumber": 424242,
    "GameWagerItems": [{"HasError": False, "RiskAmt": 2180, "ToWinAmt": 2037.38,
                        "FinalPrice": -107}],
}}})
TICKET_DATA_NULL = json.dumps({"d": {"IsSuccess": True, "Data": None}})

# per-URL-kind response queues, refilled by the driver between scenarios
queues = {"offering": [], "addtowager": [], "processticket": []}
defaults = {"offering": DATA_NULL, "addtowager": ADD_OK, "processticket": TICKET_OK}
api_calls = []


def _kind(url):
    u = url.lower()
    if "addtowager" in u or "wager" in u and "process" not in u:
        return "addtowager"
    if "processticket" in u or "process" in u:
        return "processticket"
    return "offering"


def timed_call_api(driver, token, url, payload):
    kind = _kind(url)
    api_calls.append(kind)
    resp = queues[kind].pop(0) if queues[kind] else defaults[kind]
    return None, resp, 0.01


fake_browser = types.ModuleType("browser")
fake_browser.timed_call_api = timed_call_api
fake_browser.extract_wgbs = lambda d: "harness-wgbs"
fake_browser.refresh_page = lambda *a, **k: None
fake_browser.create_driver = lambda *a, **k: (_ for _ in ()).throw(
    RuntimeError("harness: no real Chrome"))
fake_browser.extract_jwt_from_network_logs = lambda *a, **k: "harness-jwt"
fake_browser.log_token_claims = lambda *a, **k: None
fake_browser.token_seconds_remaining = lambda *a, **k: 9999
fake_browser.probe_token_rotation = lambda *a, **k: None
sys.modules["browser"] = fake_browser

# ── Import the real app, neutralize driver lifecycle ─────────────
import main            # noqa: E402
import session         # noqa: E402
import game_matcher    # noqa: E402
import bet_placer      # noqa: E402

session.driver = object()          # "Chrome is up"
session.current_token = "harness-token"
session.relogin_in_progress = False


def _no_relogin(*a, **k):
    print("(harness) relogin suppressed")


session.relogin = _no_relogin
game_matcher.relogin = _no_relogin
game_matcher.create_new_driver = lambda: None
bet_placer.relogin = _no_relogin

threading.Thread(
    target=lambda: main.app.run(host="127.0.0.1", port=PORT, threaded=True),
    daemon=True,
).start()
time.sleep(1.5)

PAYLOAD = {
    "bet_to_place": {"amount": 2180, "handicap": 3.5, "odds": "-107",
                     "sport_name": "WNBA", "team": "visitor", "type": "spread"},
    "match_id": 115348472,
    "tx_ids": ["6a4bc0b4459b4ddd93fb1c3f"],
}


def post_bet(tx_suffix):
    payload = dict(PAYLOAD, tx_ids=[f"6a4bc0b4459b4ddd93fb1c3f-{tx_suffix}"])
    req = urllib.request.Request(
        f"http://127.0.0.1:{PORT}/api/place-bet-payload",
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return r.status, r.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()


def scenario(name, offering=None, processticket=None):
    print(f"\n{'=' * 70}\nSCENARIO {name}\n{'=' * 70}")
    api_calls.clear()
    captured_posts.clear()
    queues["offering"] = list(offering or [])
    queues["addtowager"] = []
    queues["processticket"] = list(processticket or [])
    status, body = post_bet(name.split(":")[0])
    print(f"\n>>> HTTP {status}")
    print(f">>> BODY {body[:400]}")
    print(f">>> BOOK-API CALLS: {api_calls}")
    print(f">>> TELEGRAM CAPTURED (not sent): {len(captured_posts)} msg(s)")
    for p in captured_posts:
        text = (p["json"] or {}).get("text", "")
        print(f"    -> {p['url'].split('/bot')[0]}/bot***  text[:120]: {text[:120]!r}")


# A: the production incident — book returns Data:null on every fetch
scenario("A: empty board every attempt (production repro)")

# B: transient blip — null board on attempt 1, game present on attempt 2,
#    ticket succeeds
scenario("B: null board then recovery", offering=[DATA_NULL, BOARD])

# C: board fine, but ProcessTicket answers IsSuccess:true with Data:null
scenario("C: ProcessTicket Data:null", offering=[BOARD],
         processticket=[TICKET_DATA_NULL])

# D: board has games but NOT ours — the genuine no-game fast-fail must
#    still return after attempt 1, not burn retries
OTHER_ROW = dict(GAME_ROW, GameNum=999111222)
OTHER_BOARD = json.dumps({"d": {"IsSuccess": True,
                                "Data": {"GameLines": [OTHER_ROW]}}})
scenario("D: game genuinely absent (fast-fail intact)",
         offering=[OTHER_BOARD, OTHER_BOARD, OTHER_BOARD])

# E: bone-only diagnostic endpoint hits main.py's own Data-null parse
queues["offering"] = []          # default response is DATA_NULL
try:
    with urllib.request.urlopen(
            f"http://127.0.0.1:{PORT}/api/debug-offering", timeout=30) as r:
        print(f"\nDEBUG-OFFERING HTTP {r.status} body[:300]: "
              f"{r.read().decode()[:300]}")
except urllib.error.HTTPError as e:
    print(f"\nDEBUG-OFFERING HTTP {e.code} (endpoint absent on this bot)")

print("\nHARNESS DONE")
