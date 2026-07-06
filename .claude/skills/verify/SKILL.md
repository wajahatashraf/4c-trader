# Verify: betting-bot servers (amapola, bone, paradise, …)

## Never drive these live

Each bot dir is a Flask server that drives a real sportsbook account
through Chrome. Logging in locally **kicks the production session**
(books enforce single-session), and failed/placed bets send real
Telegram messages. Production runs as Docker containers on GCP
(`<bot>-betting-server` instances, project `fourcaster-bet-montreal`);
SSH is blocked — read production behavior via Cloud Logging
(`cos_containers`, structured `jsonPayload.report_log="v1"` events).

## Local harness recipe (works for amapola & bone; adapt for siblings)

`bot_harness.py` in this directory runs the **real Flask app + real
matcher/placer code** with only two boundaries faked:

1. `sys.modules["browser"] = fake` before any bot import — `browser.py`
   is the Chrome/book boundary (`timed_call_api`, `extract_wgbs`,
   `create_driver`, …). The fake dispatches scripted JSON responses by
   URL kind (offering / AddToWager / ProcessTicket).
2. `requests.post` wrapped to pass through localhost and capture (not
   send) everything else — this is the Telegram kill-switch.

Then set `session.driver = object()`, `session.relogin_in_progress =
False`, no-op the `relogin` bindings in `session`/`game_matcher`/
`bet_placer`, start `main.app.run` on a local port, and POST real
payloads to `/api/place-bet-payload`.

```bash
python3 -m venv "$SCRATCH/venv" && "$SCRATCH/venv/bin/pip" install flask requests pytz psutil
"$SCRATCH/venv/bin/python" bot_harness.py /Users/adamwiniecke/4c-trader/amapola-betting 5091
```

Real production payload shape (from `bet_requested` log events):

```json
{"bet_to_place": {"amount": 2180, "handicap": 3.5, "odds": "-107",
 "sport_name": "WNBA", "team": "visitor", "type": "spread"},
 "match_id": 115348472, "tx_ids": ["<24-hex>"]}
```

## Gotchas

- Both bots dedupe on the full id-set (`tx_id` singular ∪ `tx_ids`
  list) — reuse of any id across POSTs returns `duplicate_txid`. Use
  a fresh suffix per request.
- GameLine row for spread matching needs: `GameNum`, `PeriodNumber`,
  `Team1ID/Team2ID`, `Team1RotNum/Team2RotNum`, `Spread1/2`,
  `SpreadAdj1/2` (visitor = Team1 side).
- Offering response envelope: `{"d": {"IsSuccess": true, "Data":
  {"GameLines": [...]}}}`; the book sends `"Data": null` when the
  board is empty.
- Local run prints `DEV … TEST BETS ONLY` — mode comes from env,
  harmless locally.
- Flows worth driving: empty board (Data:null) → should retry all 3
  match attempts; board-present-but-game-absent → should fast-fail
  after attempt 1; ProcessTicket `Data:null` → clean "No TicketNumber"
  fail; bone `GET /api/debug-offering` exercises main.py's own
  offering parse.
