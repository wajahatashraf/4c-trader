"""Wager-limit retry classification tests (bet_placer.py).

Regression for the 2026-08-31 METS@RAYS miss: the book rejected an $8,941
home-ML bet with "Max Wager Online Exceeded. Your Current Wager Limit is
10000 USD." while $1,625.94 (6 x $270.99) was already on the line. That
phrasing wasn't classified as a cumulative cap, so the stated 10000 looked
like a per-wager max bigger than the request and no resized retry fired —
the right retry was 10000 - 1625.94 = $8,374.06.

Run:  python3 -m pytest test_limit_retry.py
"""

import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import bet_placer  # noqa: E402
from odds import extract_max_wager  # noqa: E402

METS_RAYS_MSG = "Max Wager Online Exceeded. Your Current Wager Limit is 10000 USD."


def test_max_wager_online_is_cumulative():
    assert bet_placer._is_cumulative_limit_error(METS_RAYS_MSG)


def test_known_cumulative_phrasings_still_match():
    assert bet_placer._is_cumulative_limit_error(
        "Amount In Total Exceeded. Limit For This Game is 7500 USD.")


def test_plain_single_wager_max_is_not_cumulative():
    # No "exceeded" → single-wager phrasing keeps the stated-limit retry path.
    assert not bet_placer._is_cumulative_limit_error("Maximum wager is 5000 USD")
    assert not bet_placer._is_cumulative_limit_error(None)
    assert not bet_placer._is_cumulative_limit_error("")


def test_extract_max_wager_parses_current_wager_limit():
    assert extract_max_wager(METS_RAYS_MSG) == 10000


def test_mets_rays_incident_now_sizes_a_retry():
    """Replay the exact incident through the same sizing logic place_bet uses."""
    match_id, bet_type, requested = "test-2976369", "moneyline", 8941.0
    for _ in range(6):
        bet_placer._record_placed_risk(match_id, bet_type, 270.99)

    max_wager = extract_max_wager(METS_RAYS_MSG)
    assert bet_placer._is_cumulative_limit_error(METS_RAYS_MSG)
    already_placed = bet_placer._get_placed_risk(match_id, bet_type)
    retry_amount = round(max_wager - already_placed, 2)

    assert already_placed == 1625.94
    assert retry_amount == 8374.06
    assert bet_placer.MIN_LIMIT_RETRY_AMOUNT <= retry_amount < requested


def test_empty_ledger_still_falls_back_to_no_retry():
    """After a restart the ledger is empty: retry_amount equals the stated
    limit, which is >= the request, so the guard correctly skips the retry
    (today's behavior) instead of re-sending an amount the book will refuse."""
    max_wager = extract_max_wager(METS_RAYS_MSG)
    already_placed = bet_placer._get_placed_risk("test-unseen-match", "moneyline")
    retry_amount = round(max_wager - already_placed, 2)

    assert already_placed == 0.0
    assert not (bet_placer.MIN_LIMIT_RETRY_AMOUNT <= retry_amount < 8941.0)
