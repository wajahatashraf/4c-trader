# discover_schedule.py
"""
Run this ONCE to see what the /v1/sports/schedule endpoint returns.
Paste the output back so I can build the correct schema mapper.
"""

import json
import os

from client import Love23API

api = Love23API(
    username=os.getenv("LOVE23_USERNAME", "db5999"),
    password=os.getenv("LOVE23_PASSWORD", "paigow"),
)
api.login()

# Get all leagues
leagues = api.leagues()
print(f"\n=== Total leagues: {len(leagues)} ===\n")

# Group by sport row
by_sport = {}
for lg in leagues:
    row = lg.get("rowDescription", "UNKNOWN")
    if row not in by_sport:
        by_sport[row] = []
    by_sport[row].append(lg)

for sport, lgs in by_sport.items():
    print(f"\n{'='*60}")
    print(f"  {sport} ({len(lgs)} leagues)")
    print(f"{'='*60}")
    for lg in lgs:
        print(f"  ID: {lg['idLeague']:>5}  | {lg['leagueDescription']}")

# Now fetch schedule for a few sample leagues to see the data structure
# Pick one from each major sport
sample_leagues = []
for sport, lgs in by_sport.items():
    # Pick the first "main" league (shortest description usually = main)
    main_lg = sorted(lgs, key=lambda x: len(x["leagueDescription"]))[0]
    sample_leagues.append(main_lg)
    if len(sample_leagues) >= 3:
        break

for lg in sample_leagues:
    lid = lg["idLeague"]
    desc = lg["leagueDescription"]
    print(f"\n\n{'#'*60}")
    print(f"  SCHEDULE for: {desc} (ID: {lid})")
    print(f"{'#'*60}")

    try:
        schedule = api.schedule(league_ids=str(lid))
        # Print first 2 games in full detail
        if isinstance(schedule, list):
            print(f"  → {len(schedule)} items returned (list)")
            for i, item in enumerate(schedule[:2]):
                print(f"\n  --- Game {i+1} ---")
                print(json.dumps(item, indent=4, ensure_ascii=False))
        elif isinstance(schedule, dict):
            print(f"  → Dict with keys: {list(schedule.keys())}")
            print(json.dumps(schedule, indent=4, ensure_ascii=False)[:3000])
        else:
            print(f"  → Type: {type(schedule)}")
            print(str(schedule)[:2000])
    except Exception as e:
        print(f"  ERROR: {e}")

api.logout()
print("\n\nDone! Paste this output back to me.")
