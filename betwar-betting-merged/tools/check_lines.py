"""
One-shot diagnostic: log in to Betwar and hit LINES_URL for each sport,
printing the HTTP status and a snippet of the body. No Flask, no scheduler,
no scraper loop, no Telegram.

Run from the betwar-betting-merged directory:

    cd betwar-betting-merged
    python3 -m venv .venv
    source .venv/bin/activate
    pip install -r requirements.txt
    BET_MODE=DEV python tools/check_lines.py
    # Or test a specific sport only:
    BET_MODE=DEV python tools/check_lines.py NBA
"""

import json
import os
import sys
import time

# Make sibling modules importable when run via `python tools/check_lines.py`.
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import session as betwar_session
from browser import create_driver, call_api_with_driver
from config import LINES_URL, SPORT_VALUES


def fetch_one(driver, sport_name, value):
    payload = {
        "menuItems": [{
            "idSport": value,
            "token": betwar_session.current_token or "",
        }],
        "iscontest": False,
        "wagerTypeInfo": "1",
        "isRefresh": False,
        "contestOrderBy": 0,
        "isContestRelated": False,
        "specialEvent": None,
        "getOnlyPeriods": False,
    }
    start = time.time()
    try:
        status, body = call_api_with_driver(driver, LINES_URL, payload)
        elapsed = time.time() - start
        body_snippet = str(body)[:300]
        line_count = None
        new_token = None
        try:
            parsed = json.loads(json.loads(body)["d"])
            line_count = len(parsed.get("lines", []))
            new_token = parsed.get("token")
            if new_token:
                betwar_session.current_token = new_token
        except Exception:
            pass
        token_preview = (new_token[:12] + "…") if new_token else "<none>"
        print(f"✅ {sport_name}: HTTP {status} in {elapsed:.2f}s | "
              f"lines={line_count} | token={token_preview} | body[:300]={body_snippet}")
    except Exception as e:
        elapsed = time.time() - start
        print(f"❌ {sport_name}: {type(e).__name__}: {e} (after {elapsed:.2f}s)")


def main():
    only = sys.argv[1].upper() if len(sys.argv) > 1 else None

    print(f"🔧 Local diagnostic — only={only or 'ALL SPORTS'}")
    print(f"🔧 LINES_URL = {LINES_URL}")

    driver = create_driver(headless=True, max_retries=3)
    try:
        targets = (
            [(only, SPORT_VALUES[only])]
            if only and only in SPORT_VALUES
            else list(SPORT_VALUES.items())
        )

        if only and only not in SPORT_VALUES:
            print(f"❌ Unknown sport '{only}'. Known: {list(SPORT_VALUES.keys())}")
            return 1

        for sport_name, value in targets:
            fetch_one(driver, sport_name, value)
            time.sleep(2)
        return 0
    finally:
        try:
            driver.quit()
        except Exception:
            pass


if __name__ == "__main__":
    sys.exit(main())
