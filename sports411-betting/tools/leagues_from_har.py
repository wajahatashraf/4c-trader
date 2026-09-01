#!/usr/bin/env python3
"""Extract Sports411 league ids and sport metadata from a browser HAR capture.

SPORT_VALUES and SPORT_META cannot be discovered from an API — the ids only
appear in the site's own traffic. Rather than hand-reading a HAR every time a
league is added, capture one and run this:

    python3 tools/leagues_from_har.py ~/Downloads/be.sports411.ag.har

To capture: log into be.sports411.ag, DevTools -> Network, filter on
`BetslipProxy.aspx`, click each league's game-lines page (that alone gives its
`LeaguesIdList`), and add one selection to the betslip per SPORT you have no
metadata for (that gives `categoryDesc` / `IdRealSport`, which are per-sport,
not per-league). Then File -> Export HAR.

Read-only, and it prints nothing but ids: the HAR itself holds live session
cookies, so keep it out of the repo.
"""

import json
import re
import sys
from collections import Counter, defaultdict


def _bodies(entry):
    yield (entry.get("request", {}).get("postData") or {}).get("text", "") or ""
    yield (entry.get("response", {}).get("content") or {}).get("text", "") or ""


def _first(pattern, text, default="?"):
    m = re.search(pattern, text)
    return m.group(1) if m else default


def league_ids(entries):
    """LeaguesIdList -> what the schedule returned for it."""
    out = {}
    for e in entries:
        if "GetSchedule" not in e["request"]["url"]:
            continue
        req = (e["request"].get("postData") or {}).get("text", "") or ""
        lid = _first(r'"LeaguesIdList"\s*:\s*"?([^",}]+)"?', req)
        body = (e["response"].get("content") or {}).get("text", "") or ""
        teams = re.findall(r'"htm"\s*:\s*"([^"]+)"', body)
        out[lid] = {
            "idspt": sorted(set(re.findall(r'"idspt"\s*:\s*"([A-Z0-9]+)"', body))),
            "games": len(re.findall(r'"idgm"', body)),
            "sample_teams": teams[:4],
        }
    return out


def sport_meta(entries):
    """categoryDesc -> IdRealSport, from the Bet objects on the betslip."""
    pairs = Counter()
    for e in entries:
        for body in _bodies(e):
            for m in re.finditer(r'"categoryDesc"\s*:\s*"([^"]+)"', body):
                window = body[max(0, m.start() - 1500):m.start() + 1500]
                pairs[(m.group(1), _first(r'"IdRealSport"\s*:\s*"?(\d+)"?', window))] += 1
    return pairs


def limits(entries):
    """Account + per-game ceilings, from any GetMaxRiskAsync response."""
    found = defaultdict(set)
    for e in entries:
        if "GetMaxRiskAsync" not in e["request"]["url"]:
            continue
        body = (e["response"].get("content") or {}).get("text", "") or ""
        for key in ("PlayerLimit", "MaxPayout"):
            for v in re.findall(r'"%s"\s*:\s*([\d.]+)' % key, body):
                found[key].add(v)
        for v in re.findall(r'"Limit"\s*:\s*([\d.]+)', body):
            found["per-game Limit"].add(v)
    return found


def main(path):
    entries = json.load(open(path))["log"]["entries"]
    print(f"{len(entries)} entries\n")

    print("── league ids (SPORT_VALUES) ──")
    for lid, info in sorted(league_ids(entries).items(), key=lambda kv: -kv[1]["games"]):
        teams = ", ".join(info["sample_teams"])
        print(f'  LeaguesIdList {lid:<8} idspt={",".join(info["idspt"]) or "?":<6} '
              f'games={info["games"]:<4} {teams}')

    print("\n── sport metadata (SPORT_META) ──")
    for (desc, id_real), n in sport_meta(entries).most_common():
        print(f'  "categoryDesc": "{desc}", "IdRealSport": {id_real}   (seen x{n})')

    print("\n── account limits ──")
    for k, v in limits(entries).items():
        print(f"  {k}: {', '.join(sorted(v))}")

    print("\nMap each league id to its 4C league CODE by the sample teams, then add\n"
          "it to SPORT_VALUES; add the sport's pair to SPORT_META if it is new.")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    main(sys.argv[1])
