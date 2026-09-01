# Retry ladder for betwar's over-limit refusals.
#
# Betwar refuses an oversized bet with one of two shapes:
#
#   'Exceeds your account setting limit of 3,000. You have 0 remaining
#    to wager on this line.'
#   'Your maximum wager is 7,500 until 16 hours before the game time'
#
# The "N remaining" figure is NOT reliable — the book reports 0 remaining on
# over-limit refusals generally, not only on genuinely spent lines. Live proof
# from our own logs (2026-09-01): a $500 bet refused against a $1,000 limit
# with "0 remaining". Both cannot be true unless the line was exhausted, and
# it was not. We used to fail immediately on that signal and dropped bets that
# would have fit.

from bet_placer import limit_retry_amounts, STEP_DOWN_FACTOR, STEP_DOWN_TRIES


class TestUsableCap:
    """The book named a ceiling worth aiming at."""

    def test_goes_straight_to_the_cap_then_halves(self):
        assert limit_retry_amounts(1000, 5000) == [1000, 500, 250]

    def test_beats_stepping_down_from_the_original(self):
        # The case that makes cap-first the right call: 10% off $5,000 is
        # $4,500, still miles over a $1,000 limit. Every stepped amount would
        # be refused; the cap lands first try.
        cap_ladder = limit_retry_amounts(1000, 5000)
        stepped = [5000 * 0.9, 5000 * 0.81, 5000 * 0.729]
        assert cap_ladder[0] <= 1000
        assert all(amount > 1000 for amount in stepped)


class TestUntrustworthyZeroRemaining:
    """The book said 0 remaining. Ignore it and step down."""

    def test_steps_down_ten_percent_three_times(self):
        got = limit_retry_amounts(0, 1000)
        assert [round(x, 2) for x in got] == [900.0, 810.0, 729.0]

    def test_tries_exactly_three_times(self):
        assert len(limit_retry_amounts(0, 3299)) == STEP_DOWN_TRIES == 3

    def test_every_step_is_below_what_was_rejected(self):
        # The caller skips anything not strictly lower than the rejected
        # amount, so a ladder that opened at or above it would silently do
        # nothing at all.
        original = 3299
        for amount in limit_retry_amounts(0, original):
            assert amount < original

    def test_strictly_decreasing(self):
        got = limit_retry_amounts(0, 888)
        assert got == sorted(got, reverse=True)
        assert len(set(got)) == len(got)

    def test_the_real_refusals_from_the_logs(self):
        # $3,299 refused against a stated 3,000 with "0 remaining"...
        assert [round(x) for x in limit_retry_amounts(0, 3299)] == [2969, 2672, 2405]
        # ...and the one that proves the signal is junk: $500 refused against
        # a $1,000 limit. Previously this failed outright; now it retries.
        assert limit_retry_amounts(0, 500)

    def test_negative_remaining_is_treated_the_same_as_zero(self):
        assert limit_retry_amounts(-50, 1000) == limit_retry_amounts(0, 1000)


class TestDegenerateInputs:
    def test_no_original_amount_yields_nothing_useful(self):
        assert all(x == 0 for x in limit_retry_amounts(0, 0))

    def test_missing_original_amount_does_not_raise(self):
        assert limit_retry_amounts(0, None) == [0.0, 0.0, 0.0]

    def test_step_factor_is_ten_percent(self):
        assert STEP_DOWN_FACTOR == 0.9
