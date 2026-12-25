import glob
import hashlib
import json
import math
import os
import random
import unittest

from provbench import analyze, workloads


def row(tag, outcome="answered", label="chat_short", first=0.5, last=2.5, completion=200, charged=0.001, correct=None, **more):
    answered = outcome == "answered"
    r = {"model": "a/m", "tag": tag, "provider": tag.split("/")[0], "variant": "unknown", "label": label, "outcome": outcome,
         "correct": correct, "first_token": first if answered else None, "first_answer": first if answered else None,
         "last_token": last if answered else None, "chunks": 20 if answered else 0, "text": "x" * 800 if answered else "",
         "reasoning_chars": 0, "usage": {"prompt": 1000, "cached": 0, "completion": completion if answered else None, "reasoning": 0},
         "charged_usd": charged, "price": {"input": 1.0, "cached": 0.1, "output": 2.0}}
    r.update(more)
    return r


def over(n, tag, *args, **more):
    """One request in each of n slots: n independent hours of one endpoint."""
    return [row(tag, *args, slot="s%02d" % i, **more) for i in range(n)]


def cell_of(rows, tag="a", label="chat_short"):
    return analyze.cells(rows)[("a/m", tag, label)]


class Cells(unittest.TestCase):
    def test_every_attempt_counts_and_failures_are_named(self):
        rows = [row("a"), row("a"), row("a", "timeout"), row("a", "rate_limited")]
        cell = cell_of(rows)
        self.assertEqual((cell["attempts"], cell["answered"]), (4, 2))
        self.assertEqual(cell["outcomes"], {"answered": 2, "rate_limited": 1, "timeout": 1})
        self.assertEqual(cell["success"], 0.5)

    def test_a_request_blocked_by_the_paying_accounts_settings_is_not_an_attempt(self):
        rows = [row("a"), row("a", "client_suspended", charged=None), row("b", "account_policy", charged=None)]
        made = analyze.cells(rows)
        a, b = made[("a/m", "a", "chat_short")], made[("a/m", "b", "chat_short")]
        self.assertEqual((a["attempts"], a["answered"], a["not_measured"], a["success"]), (1, 1, 1, 1.0))
        self.assertEqual((b["attempts"], b["answered"], b["not_measured"], b["success"], b["usd_per_answer"], b["slots"]), (0, 0, 1, None, None, 0))
        self.assertEqual(b["first_answer"], {"answered": None, "known": 0, "slots": 0, "all": None})
        ranked = {r["tag"]: r for r in analyze.ranking(made, "a/m", "chat_short", "first_answer", minimum=1)}
        self.assertEqual((ranked["a"]["rank"], ranked["b"]["rank"], ranked["b"]["why"]), (1, None, "not measured"))

    def test_cost_is_every_charge_including_failed_attempts_divided_by_the_answers(self):
        rows = [row("a", charged=0.004), row("a", "no_answer_length", charged=0.010), row("a", "timeout", charged=None)]
        self.assertAlmostEqual(cell_of(rows)["usd_per_answer"], 0.014)
        self.assertEqual(cell_of([row("a", "timeout", charged=0.002)])["usd_per_answer"], None)

    def test_a_charge_that_was_not_reported_is_worked_out_from_the_listed_price_and_reported_tokens(self):
        r = row("a", charged=None, completion=500)
        r["usage"] = {"prompt": 1000, "cached": 400, "completion": 500, "reasoning": 0}
        cell = cell_of([r])
        self.assertAlmostEqual(cell["usd_per_answer"], (600 * 1.0 + 400 * 0.1 + 500 * 2.0) / 1e6)
        self.assertEqual(cell["charges_estimated"], 1)

    def test_a_cost_that_rests_on_an_estimate_is_shown_and_never_ranked(self):
        # the listed price is what the endpoint says it charges, not what was charged: an estimate may not win a cost rank
        cells = analyze.cells(over(8, "a", charged=0.004) + over(7, "b", charged=0.0001) + [row("b", charged=None, slot="s07")])
        table = {r["tag"]: r for r in analyze.ranking(cells, "a/m", "chat_short", "usd_per_answer")}
        self.assertEqual((table["a"]["rank"], table["b"]["rank"]), (1, None))
        self.assertEqual(table["b"]["note"], "not ranked: 1 charge was not reported and is estimated from the listed price")
        self.assertIsNotNone(table["b"]["value"])

    def test_a_charge_that_is_not_a_plain_amount_counts_as_not_reported_and_breaks_nothing(self):
        for bad in (float("nan"), float("inf"), -1.0, "0.002", True):
            r = row("a", charged=bad, slot="s00")
            r["usage"] = {"prompt": None, "cached": None, "completion": None, "reasoning": None}
            cell = cell_of([r] + over(8, "a"))
            self.assertEqual((cell["charges_unknown"], cell["usd_per_answer"]), (1, None), repr(bad))
            analyze.ranking({("a/m", "a", "chat_short"): cell}, "a/m", "chat_short", "usd_per_answer")

    def test_a_reply_that_never_began_costs_nothing_and_one_that_began_and_reported_no_charge_is_unknown(self):
        def cost(outcome, **more):
            r = row("a", outcome, charged=None, **more)
            r["usage"] = {"prompt": None, "cached": None, "completion": None, "reasoning": None}
            return analyze.charge(r)[1]
        self.assertEqual([cost(o) for o in ("timeout", "rate_limited", "server_error", "rejected", "stream_error", "no_response", "out_of_time")],
                         ["none"] * 7)
        self.assertEqual(cost("timeout", first_token=0.4), "unknown")
        self.assertEqual(cost("stream_error", first_token=0.4), "unknown")
        self.assertEqual([cost(o) for o in ("incomplete", "cut_off", "empty", "no_answer_length", "thinking_only", "unreadable")], ["unknown"] * 6)

    def test_speed_counts_the_wait_for_the_first_token_and_decode_speed_does_not(self):
        cell = cell_of([row("a", first=1.0, last=5.0, completion=400)])
        self.assertAlmostEqual(cell["output_speed"]["answered"], 80.0)
        self.assertAlmostEqual(cell["decode_speed"]["answered"], 400 * 19 / 20 / 4.0)
        self.assertAlmostEqual(cell["chars_per_s"]["answered"], 160.0)

    def test_generation_speed_is_timed_from_the_first_piece_to_the_last_and_leaves_the_first_piece_out(self):
        r = row("a", first=1.0, last=5.0, chars=800, first_chars=40)
        self.assertAlmostEqual(analyze.measure(r, "gen_speed"), (800 - 40) / 4.0)
        old = row("a", first=1.0, last=5.0)   # a row saved before the first piece's size was kept: estimated from the number of pieces
        self.assertAlmostEqual(analyze.measure(old, "gen_speed"), 800 * 19 / 20 / 4.0)
        self.assertEqual(analyze.measure(row("a", first=1.0, last=5.0, chunks=3), "gen_speed"), None)
        self.assertEqual(analyze.measure(row("a", first=1.0, last=1.05), "gen_speed"), None)
        self.assertAlmostEqual(analyze.measure(row("a", first=1.0, last=1.2, chars=100, first_chars=0), "gen_speed"), 500.0)   # a fifth of a second is enough to time
        self.assertEqual(analyze.MIN_SPAN, 0.1)

    def test_thinking_sent_under_two_names_was_counted_once_when_the_reply_was_read(self):
        r = row("a", first=1.0, last=5.0, chars=500, first_chars=0, text="x" * 100, reasoning_chars=400)
        self.assertAlmostEqual(analyze.measure(r, "gen_speed"), 125.0)

    def test_a_wrong_answer_is_a_failure_for_time_and_cost(self):
        right = over(8, "a", label="tool_call", correct=True, first=0.9, last=1.5, charged=0.002)
        wrong = over(8, "b", label="tool_call", correct=False, first=0.1, last=0.2, charged=0.001)
        cells = analyze.cells(right + wrong)
        b = cells[("a/m", "b", "tool_call")]
        self.assertEqual((b["answered"], b["good"], b["right"], b["usd_per_answer"]), (8, 0, 0, None))
        self.assertEqual(b["first_answer"]["all"], None)
        for name in ("first_answer", "total_time", "usd_per_answer"):
            table = analyze.ranking(cells, "a/m", "tool_call", name)
            self.assertEqual([(r["tag"], r["rank"]) for r in table], [("a", 1), ("b", None)], name)   # fast and wrong is no place at all
        half = analyze.cells([row("c", label="tool_call", correct=True, charged=0.002), row("c", label="tool_call", correct=False, charged=0.002)])
        self.assertAlmostEqual(half[("a/m", "c", "tool_call")]["usd_per_answer"], 0.004)

    def test_a_charge_nobody_reported_leaves_the_cost_unknown_and_unranked(self):
        unknown = row("b", charged=None, slot="s07")
        unknown["usage"] = {"prompt": None, "cached": None, "completion": None, "reasoning": None}
        cells = analyze.cells(over(8, "a", charged=0.004) + over(7, "b", charged=0.0001) + [unknown])
        b = cells[("a/m", "b", "chat_short")]
        self.assertEqual((b["charges_unknown"], b["usd_per_answer"]), (1, None))
        table = {r["tag"]: r for r in analyze.ranking(cells, "a/m", "chat_short", "usd_per_answer")}
        self.assertEqual((table["a"]["rank"], table["b"]["rank"], table["b"]["note"]), (1, None, "not ranked: 1 charge was not reported"))
        self.assertEqual(analyze.interval(b, "usd_per_answer"), None)

    def test_a_cell_that_half_failed_never_shows_a_speed_it_did_not_have(self):
        cell = cell_of([row("a", first=1.0, last=5.0, completion=400), row("a", "timeout")])
        self.assertEqual(cell["output_speed"]["all"], 0.0)
        self.assertEqual(cell["first_answer"]["all"], None)
        two = cell_of([row("a", first=0.2), row("a", first=0.6)])
        self.assertEqual(two["first_answer"]["all"], 0.6)   # between two values the worse one stands; nothing is averaged

    def test_what_is_the_measuring_sides_own_fault_is_never_an_attempt(self):
        rows = [row("a")] + [row("a", outcome, charged=None) for outcome in ("account_refused", "client_failure", "harness_error", "client_suspended",
                                                                         "account_policy", "router_refused")]
        cell = cell_of(rows)
        self.assertEqual((cell["attempts"], cell["not_measured"], cell["success"]), (1, 6, 1.0))
        failed = cell_of([row("a")] + [row("a", outcome, correct=False) for outcome in ("thinking_only", "unreadable")])
        self.assertEqual((failed["attempts"], failed["answered"], failed["not_measured"]), (3, 1, 0))   # the endpoint's own failures are attempts
        cut = cell_of([row("a"), row("a", "cut_off")])
        self.assertEqual((cut["attempts"], cut["answered"]), (2, 1))

    def test_an_endpoint_the_slot_did_not_reach_before_its_starting_time_was_over_is_set_aside(self):
        """Version 4: a slot ends inside its hour by construction, so no endpoint is started after a fixed moment. Which
        endpoints that leaves out is chance (the order is drawn from the salt), so their requests say nothing about them."""
        self.assertIn("not_reached", analyze.NOT_MEASURED)
        cell = cell_of([row("a"), row("a", "not_reached", charged=None)])
        self.assertEqual((cell["attempts"], cell["answered"], cell["not_measured"], cell["success"]), (1, 1, 1, 1.0))

    def test_a_request_the_endpoint_had_no_time_left_for_is_its_failed_attempt(self):
        """Version 4: an endpoint has a time budget per slot. A request it did not reach was never sent, and it is that
        endpoint's failure: an endpoint must not be able to shed its slow hour by hanging."""
        self.assertNotIn("out_of_time", analyze.NOT_MEASURED)
        cell = cell_of([row("a"), row("a", "out_of_time", charged=None)])
        self.assertEqual((cell["attempts"], cell["answered"], cell["not_measured"], cell["outcomes"]), (2, 1, 0, {"answered": 1, "out_of_time": 1}))
        self.assertEqual(cell["first_answer"]["all"], None)

    def test_an_unreported_token_count_leaves_speed_unknown_and_is_never_estimated(self):
        r = row("a")
        r["usage"]["completion"] = None
        cell = cell_of([r])
        self.assertEqual(cell["output_speed"]["answered"], None)
        self.assertAlmostEqual(cell["first_answer"]["answered"], 0.5)

    def test_over_all_attempts_a_failure_is_the_worst_result_so_failing_cannot_improve_a_median(self):
        often_fails = [row("a", first=0.2, last=1.0)] + [row("a", "timeout")] * 2
        slow_but_answers = [row("b", first=0.9, last=4.0)] * 3
        cells = analyze.cells(often_fails + slow_but_answers)
        a, b = cells[("a/m", "a", "chat_short")], cells[("a/m", "b", "chat_short")]
        self.assertAlmostEqual(a["first_answer"]["answered"], 0.2)
        self.assertEqual(a["first_answer"]["all"], None)
        self.assertEqual(a["output_speed"]["all"], 0.0)
        self.assertAlmostEqual(b["first_answer"]["all"], 0.9)

    def test_correctness_is_counted_over_all_attempts_where_there_is_a_right_answer(self):
        rows = [row("a", label="tool_call", correct=True), row("a", label="tool_call", correct=False), row("a", "timeout", label="tool_call")]
        cell = cell_of(rows, label="tool_call")
        self.assertAlmostEqual(cell["correct"], 1 / 3)
        self.assertEqual(cell["right"], 1)
        self.assertEqual(cell_of([row("a")])["correct"], None)
        self.assertFalse(hasattr(analyze, "GRADED"))      # whether a workload has a right answer is read from its rows, not from a list here
        chat = cell_of([row("a", correct=True), row("a", correct=False)])
        self.assertEqual((chat["correct"], chat["good"]), (0.5, 1))

    def test_a_cells_labels_are_the_commonest_across_its_rows_and_every_one_seen_is_kept(self):
        rows = [row("a", variant="fp8", tier=None)] + [row("a", variant="fp4", tier="flex")] * 2
        cell = cell_of(rows)
        self.assertEqual((cell["variant"], cell["tier"]), ("fp4", "flex"))
        self.assertEqual(cell["labels"], [["fp4", "flex"], ["fp8", None]])
        self.assertEqual(cell_of([row("a", variant="fp8")])["labels"], [["fp8", None]])

    def test_two_endpoints_of_one_provider_stay_two_rows(self):
        cells = analyze.cells([row("p/fast", first=0.1), row("p", first=0.9)])
        self.assertEqual(sorted(k[1] for k in cells), ["p", "p/fast"])

    def test_dollars_are_added_so_that_every_python_prints_the_same_digits(self):
        """Third trial, slot 2026-12-25T03: three cost cells printed another last digit on Python 3.9 than on 3.15,
        because the built-in sum rounds differently from 3.12 on. These are those cells' charges, three tool calls
        each. With an exactly rounded sum both versions give the same number."""
        for charges, digits in (([4.725e-05, 6.37125e-05, 7.21875e-05], "0.0000611"), ([3.54e-05, 6.67125e-05, 7.20375e-05], "0.0000581"),
                                ([0.00043575, 0.00064125, 0.0009345], "0.000670")):
            cell = cell_of([row("a", label="tool_call", correct=True, charged=c) for c in charges], label="tool_call")
            self.assertEqual(cell["usd_per_answer"], math.fsum(charges) / 3)
            self.assertEqual(cell["usd_total"], math.fsum(charges))
            self.assertEqual("%.*f" % (2 - int(math.floor(math.log10(cell["usd_per_answer"]))), cell["usd_per_answer"]), digits)


class Slots(unittest.TestCase):
    """The slot is the unit of evidence: the requests of one slot share that hour's load and are not independent."""

    def test_a_cells_value_is_the_median_over_its_slots_of_each_slots_own_median(self):
        rows = [row("a", first=f, slot="s0") for f in (0.2, 0.3, 0.4)] + [row("a", first=0.9, slot="s1")]
        rows += [row("a", first=0.5, slot="s2"), row("a", "timeout", slot="s2")]
        cell = cell_of(rows)
        self.assertEqual(cell["slots"], 3)
        self.assertEqual(cell["by_slot"]["first_answer"], [0.3, 0.9, analyze.INF])      # in a slot, the worse of two middle values stands
        self.assertEqual(cell["first_answer"]["all"], 0.9)                               # pooled, the six attempts would have given 0.5
        self.assertEqual(cell_of(rows[:4])["first_answer"]["all"], 0.9)                  # and across two slots the worse one stands too

    def test_one_bad_hour_is_one_hour_however_many_requests_it_held(self):
        rows = [row("a", "rate_limited", slot="s00")] * 9 + [row("a", first=0.5, slot="s%02d" % i) for i in range(1, 9)]
        cell = cell_of(rows)
        self.assertEqual((cell["attempts"], cell["good"], cell["slots"]), (17, 8, 9))
        self.assertEqual(cell["first_answer"]["all"], 0.5)        # eight good hours of nine: pooled, 9 failures of 17 attempts would have read "none"
        self.assertEqual(cell["success"], 8 / 17)                 # the share stays the pooled count

    def test_cost_is_one_value_a_slot_and_the_median_over_slots(self):
        rows = [row("a", charged=0.001, slot="s0"), row("a", "timeout", charged=0.003, slot="s0"), row("a", charged=0.002, slot="s1"),
                row("a", charged=0.009, slot="s2")]
        cell = cell_of(rows)
        self.assertEqual(cell["by_slot"]["usd_per_answer"], [0.004, 0.002, 0.009])       # a slot's charges, failed attempts included, over its good answers
        self.assertEqual(cell["usd_per_answer"], 0.004)
        self.assertEqual(cell["usd_total"], math.fsum([0.001, 0.003, 0.002, 0.009]))
        none = cell_of([row("a", charged=0.001, slot="s0"), row("a", "timeout", charged=0.003, slot="s1")])
        self.assertEqual((none["by_slot"]["usd_per_answer"], none["usd_per_answer"]), ([0.001, analyze.INF], None))

    def test_the_minimum_counts_slots_not_attempts(self):
        self.assertEqual((analyze.MIN_SLOTS, analyze.MIN_GOOD), (8, 0.9))
        self.assertFalse(hasattr(analyze, "MINIMUM"))
        many = [row("a", slot="s%d" % (i % 3)) for i in range(12)]            # twelve requests in three hours are three observations
        table = analyze.ranking(analyze.cells(many + over(8, "b", first=0.9)), "a/m", "chat_short", "first_answer")
        self.assertEqual([(r["tag"], r["rank"], r["note"], r["why"]) for r in table],
                         [("b", 1, None, None), ("a", None, "not ranked: 3 slots, 8 needed", "too few slots")])
        one = analyze.ranking(analyze.cells([row("a", slot="s0")] * 12), "a/m", "chat_short", "first_answer")
        self.assertEqual(one[0]["note"], "not ranked: 1 slot, 8 needed")
        self.assertEqual(analyze.ranking(analyze.cells(many), "a/m", "chat_short", "first_answer", minimum=1)[0]["rank"], 1)   # a pilot passes 1

    def test_an_interval_comes_from_resampling_slots_and_repeats(self):
        firsts = [0.2, 0.8, 0.3, 0.7, 0.4, 0.6, 0.5, 0.9, 0.1, 1.0]
        once = [row("a", first=f, slot="s%02d" % i) for i, f in enumerate(firsts)]
        thrice = [r for r in once for _ in range(3)]                           # three requests of one slot are not three observations
        span = analyze.interval(cell_of(once), "first_answer")
        self.assertEqual(analyze.interval(cell_of(thrice), "first_answer"), span)
        self.assertEqual(analyze.interval(cell_of(list(reversed(once))), "first_answer"), span)   # the same on every run, in whatever order the rows are read
        rng = random.Random(int(hashlib.sha256(b"a/m|a|chat_short|first_answer").hexdigest()[:16], 16))
        medians = sorted(analyze._worse(rng.choices(firsts, k=10), True) for _ in range(analyze.RESAMPLES))
        self.assertEqual(span, (medians[25], medians[974]))
        self.assertTrue(span[0] < 0.6 < span[1])

    def test_the_resampling_rests_on_the_one_part_of_pythons_generator_that_is_promised_not_to_change(self):
        """The same rows must print the same intervals on every Python, for as long as someone wants to build the report again."""
        import random
        cell = cell_of([row("a", first=0.2 + i / 10, slot="s%02d" % i) for i in range(10)])
        before = analyze.interval(cell, "first_answer")

        def no(*a, **k):
            raise AssertionError("the resampling used a part of Python's generator that may change")
        saved = {name: getattr(random.Random, name) for name in ("shuffle", "choice", "sample", "randrange", "randint", "choices", "getrandbits")}
        try:
            for name in saved:
                setattr(random.Random, name, no)
            self.assertEqual(analyze.interval(cell, "first_answer"), before)
        finally:
            for name, real in saved.items():
                setattr(random.Random, name, real)
        self.assertIsNotNone(before)

    def test_no_interval_of_any_kind_stands_beside_a_few_requests(self):
        """Third trial: a 95% interval was printed beside counts of one, two and three requests of one hour."""
        self.assertFalse(hasattr(analyze, "wilson"))
        few = cell_of(over(7, "a", label="tool_call", correct=True) * 3, label="tool_call")
        self.assertEqual((few["attempts"], few["slots"]), (21, 7))
        for name in ("first_token", "total_time", "gen_speed", "usd_per_answer", "success", "correct"):
            self.assertEqual(analyze.interval(few, name), None, name)
        enough = cell_of(over(8, "a", label="tool_call", correct=True), label="tool_call")
        for name in ("first_token", "total_time", "gen_speed", "usd_per_answer", "success", "correct"):
            self.assertIsNotNone(analyze.interval(enough, name), name)
        self.assertNotIn("success_interval", enough)
        self.assertEqual(analyze.interval(cell_of(over(8, "a")), "correct"), None)       # nothing to be right about: no share, no interval

    def test_a_shares_interval_resamples_slots_with_their_counts(self):
        rows = []
        for i in range(10):       # every third hour all three requests are refused: 9 of 30 fail, in 3 hours of 10
            rows += [row("a", "rate_limited" if i % 3 == 0 and i else "answered", slot="s%02d" % i)] * 3
        cell = cell_of(rows)
        self.assertEqual((cell["answered"], cell["attempts"], cell["success"]), (21, 30, 0.7))
        low, high = analyze.interval(cell, "success")
        self.assertTrue(0.3 <= low < 0.7 < high <= 1.0)
        self.assertEqual({round(low * 10, 6), round(high * 10, 6)} <= set(range(11)), True)     # every resample is whole hours: tenths, never thirtieths
        self.assertEqual(analyze.interval(cell_of(over(8, "a")), "success"), (1.0, 1.0))

    def test_the_interval_of_the_share_right_leaves_out_what_the_share_leaves_out(self):
        """Eight hours of one right answer and one answer nobody graded: 8 of 8 judged were right, and no resample of whole hours can
        say otherwise. Counted over all attempts every resample would say half."""
        rows = []
        for i in range(8):
            rows += [row("a", correct=True, slot="s%02d" % i), row("a", slot="s%02d" % i)]
        cell = cell_of(rows)
        self.assertEqual((cell["right"], cell["judged"], cell["attempts"], cell["correct"]), (8, 8, 16, 1.0))
        self.assertEqual(analyze.interval(cell, "correct"), (1.0, 1.0))
        self.assertEqual(analyze.interval(cell, "success"), (1.0, 1.0))

    def test_a_shares_interval_pools_the_requests_of_the_drawn_slots(self):
        """Four hours of one request that answered and four hours of three that did not: each resample is answered requests over all
        requests of the hours drawn, as the share itself is, not the mean of the hours' own shares."""
        rows = []
        for i in range(8):
            rows += [row("a", slot="s%02d" % i)] if i < 4 else [row("a", "timeout", slot="s%02d" % i)] * 3
        cell = cell_of(rows)
        self.assertEqual((cell["answered"], cell["attempts"]), (4, 16))
        pooled = {round(n / (24 - 2 * n), 9) for n in range(9)}          # n hours of the eight drawn answered: n of n + 3 (8 - n) requests
        means = {round(n / 8, 9) for n in range(9)}
        low, high = (round(v, 9) for v in analyze.interval(cell, "success"))
        self.assertTrue({low, high} <= pooled, (low, high))
        self.assertFalse({low, high} <= means, (low, high))


class Ranking(unittest.TestCase):
    def rows(self):
        out = []
        for tag, first in (("a", 0.30), ("b", 0.31), ("c", 0.90)):
            out += [row(tag, first=first + 0.01 * (i % 3), slot="s%02d" % i) for i in range(12)]
        out += over(3, "d", first=0.05)
        return out

    def test_every_endpoint_is_listed_and_one_with_too_few_slots_is_shown_but_not_ranked(self):
        table = analyze.ranking(analyze.cells(self.rows()), "a/m", "chat_short", "first_answer")
        self.assertEqual([r["tag"] for r in table], ["a", "b", "c", "d"])
        self.assertEqual([r["rank"] for r in table], [1, 2, 3, None])
        self.assertEqual((table[3]["note"], table[3]["value"], table[3]["slots"]), ("not ranked: 3 slots, 8 needed", 0.05, 3))

    def test_an_endpoint_whose_interval_overlaps_the_firsts_is_marked_level_with_it(self):
        table = analyze.ranking(analyze.cells(self.rows()), "a/m", "chat_short", "first_answer")
        self.assertEqual([r["level_with_first"] for r in table[:3]], [True, True, False])

    def test_below_the_slots_an_interval_needs_nobody_is_called_level_or_not_level(self):
        rows = [r for r in self.rows() if r["slot"] < "s05"]
        table = analyze.ranking(analyze.cells(rows), "a/m", "chat_short", "first_answer", minimum=1)
        self.assertEqual([(r["tag"], r["rank"], r["level_with_first"], r["interval"]) for r in table[:3]],
                         [("d", 1, True, None), ("a", 2, None, None), ("b", 3, None, None)])
        self.assertEqual(table[1]["note"], "no interval is given under 8 slots, so this place cannot be told from the first")

    def test_higher_is_better_for_speed_and_lower_for_time_and_cost(self):
        cells = analyze.cells(over(8, "a", first=0.5, last=2.0, completion=100) + over(8, "b", first=0.6, last=2.0, completion=300))
        self.assertEqual(analyze.ranking(cells, "a/m", "chat_short", "output_speed")[0]["tag"], "b")
        self.assertEqual(analyze.ranking(cells, "a/m", "chat_short", "first_answer")[0]["tag"], "a")

    def test_equal_values_share_a_rank(self):
        rows = over(8, "b", first=0.5) + over(8, "a", first=0.5) + over(8, "c", first=0.9)
        table = analyze.ranking(analyze.cells(rows), "a/m", "chat_short", "first_answer")
        self.assertEqual([(r["tag"], r["rank"]) for r in table], [("a", 1), ("b", 1), ("c", 3)])

    def test_an_endpoint_that_fails_nearly_half_its_requests_is_not_ranked_ahead_of_one_that_answers_them_all(self):
        """The method review's case: A answers 15 of 28 in 0.50 second and refuses 13; B answers 28 of 28 in 0.55.
        Version 3 put A first on first token and on total time, because a failure counted only once half had failed."""
        rows = over(15, "a", first=0.50, last=1.0) + [row("a", "rate_limited", charged=None, slot="s%02d" % i) for i in range(15, 28)]
        rows += over(28, "b", first=0.55, last=1.1)
        cells = analyze.cells(rows)
        self.assertEqual(cells[("a/m", "a", "chat_short")]["first_token"]["all"], 0.50)
        for name in ("first_answer", "total_time", "usd_per_answer"):
            table = analyze.ranking(cells, "a/m", "chat_short", name)
            self.assertEqual([(r["tag"], r["rank"], r["level_with_first"]) for r in table], [("b", 1, True), ("a", None, None)], name)
            self.assertEqual((table[1]["note"], table[1]["why"]), ("not ranked: 15 of 28 attempts were good answers, 90% needed", "too few good answers"))
        shown = {r["tag"]: (r["value"], r["why"]) for r in analyze.ranking(cells, "a/m", "chat_short", "first_token")}
        self.assertEqual(shown, {"a": (0.50, "too few good answers"), "b": (0.55, "one measuring place")})     # its value is still shown

    def test_exactly_nine_good_answers_in_ten_are_enough_and_one_fewer_is_not(self):
        for goods, attempts, ranked in ((9, 10, True), (63, 70, True), (62, 70, False), (26, 29, False), (27, 30, True)):
            rows = over(goods, "a") + [row("a", "timeout", slot="s%02d" % i) for i in range(goods, attempts)]
            table = analyze.ranking(analyze.cells(rows), "a/m", "chat_short", "first_answer")
            self.assertEqual(table[0]["rank"] == 1, ranked, (goods, attempts))

    def test_a_cell_with_no_value_gets_no_rank_and_no_level_mark(self):
        """Third trial, one model's structured output: 9 endpoints had a value; the other 36 had one right answer of
        two, so no value, and version 3 printed all 36 as "10th" and marked some level with first place."""
        rows = []
        for i in range(9):
            rows += [row("ok%d" % i, label="json_schema", correct=True, first=0.3 + i / 10)] * 2
        for i in range(36):
            rows += [row("no%02d" % i, label="json_schema", correct=True, first=0.2), row("no%02d" % i, label="json_schema", correct=False, first=0.2)]
        table = analyze.ranking(analyze.cells(rows), "a/m", "json_schema", "first_answer", minimum=1)
        self.assertEqual([r["rank"] for r in table], list(range(1, 10)) + [None] * 36)
        for r in table[9:]:
            self.assertEqual((r["value"], r["absent"], r["level_with_first"], r["rank_in_variant"], r["interval"]), (None, "none", None, None, None))
            self.assertEqual(r["note"], "not ranked: 1 of 2 attempts were good answers, 90% needed")

    def test_no_value_is_no_rank_even_where_nine_attempts_in_ten_were_good(self):
        """Half the slots failed, but they held few requests: the share of good answers passes and the middle slot is
        still a failure."""
        rows = [row("a", "timeout", slot="s%d" % i) for i in range(4)] + [row("a", slot="s%d" % i) for i in range(4, 8)] * 9
        rows += over(8, "b", first=0.9)
        table = analyze.ranking(analyze.cells(rows), "a/m", "chat_short", "first_answer")
        self.assertEqual([(r["tag"], r["rank"], r["absent"], r["why"]) for r in table], [("b", 1, None, None), ("a", None, "none", "no value")])
        self.assertEqual(table[1]["note"], "no rank: it failed too often to have a value (36 of 40 attempts were good answers)")

    def test_when_the_first_place_failed_too_often_to_be_bounded_nobody_is_called_level_with_it(self):
        rows = [row("a", "timeout", slot="s%d" % i) for i in range(3)] + [row("a", first=0.1, slot="s%d" % i) for i in range(3, 8)] * 6
        rows += over(8, "b", first=0.5)
        table = analyze.ranking(analyze.cells(rows), "a/m", "chat_short", "first_answer")
        self.assertEqual([(r["tag"], r["rank"], r["level_with_first"]) for r in table], [("a", 1, True), ("b", 2, None)])
        self.assertEqual(table[0]["interval"], (0.1, None))
        self.assertEqual(table[1]["note"], "the first place failed too often for its interval to be bounded")

    def test_replies_that_cannot_be_timed_are_not_ranked_and_are_told_apart_from_failures(self):
        """Third trial: one endpoint's good reply came as 65 pieces within 0.03 second and its speed read "none", the
        word for an endpoint that failed. It answered; it could not be timed."""
        rows = over(8, "a", first=1.0, last=5.0) + over(8, "b", first=1.0, last=5.0, chunks=2) + over(8, "c", "timeout")
        table = {r["tag"]: r for r in analyze.ranking(analyze.cells(rows), "a/m", "chat_short", "gen_speed")}
        self.assertEqual((table["a"]["rank"], table["b"]["rank"], table["c"]["rank"]), (None, None, None))       # the measure is shown, never ranked
        self.assertEqual((table["a"]["why"], table["a"]["value"]), ("can be held back", 190.0))
        self.assertEqual((table["b"]["note"], table["b"]["why"]), ("not ranked: the replies came in too few pieces to time", "not timed"))
        self.assertEqual((table["a"]["absent"], table["b"]["absent"], table["c"]["absent"]), (None, "not timed", "none"))
        self.assertEqual((table["b"]["value"], table["c"]["value"]), (None, None))

    def test_a_rank_among_one_variant_label_is_given_only_where_three_providers_carry_it(self):
        # a bracket of one or two is a first place for the asking: in the trial data it would have handed a provider "1 of 1" on three models
        rows = []
        for tag, variant, first in (("a", "fp4", 0.1), ("b", "fp8", 0.2), ("c", "fp8", 0.3), ("d", "fp8", 0.4), ("e", "unknown", 0.5),
                                    ("f", "unknown", 0.6), ("g", "unknown", 0.7), ("p/x", "fp16", 0.8), ("p/y", "fp16", 0.9), ("q", "fp16", 1.0)):
            rows += over(8, tag, first=first, variant=variant)
        table = analyze.ranking(analyze.cells(rows), "a/m", "chat_short", "first_answer")
        self.assertEqual([(r["tag"], r["rank"], r["rank_in_variant"], r["variant_size"]) for r in table],
                         [("a", 1, None, 1), ("b", 2, 1, 3), ("c", 3, 2, 3), ("d", 4, 3, 3), ("e", 5, None, None), ("f", 6, None, None),
                          ("g", 7, None, None), ("p/x", 8, None, 3), ("p/y", 9, None, 3), ("q", 10, None, 3)])   # three endpoints, two providers
        self.assertEqual(analyze.BRACKET, 3)

    def test_a_timed_measure_is_ranked_only_on_as_many_timed_slots_as_any_rank_needs(self):
        half = over(4, "a", first=1.0, last=5.0) + [row("a", first=1.0, last=5.0, chunks=2, slot="s%02d" % i) for i in range(4, 8)]
        whole = over(8, "b", first=1.0, last=5.0)
        table = {r["tag"]: r for r in analyze.ranking(analyze.cells(half + whole), "a/m", "chat_short", "gen_speed")}
        self.assertEqual((table["a"]["rank"], table["a"]["note"]), (None, "not ranked: 4 of 8 good replies could be timed, in 4 slots; 8 slots needed"))
        self.assertEqual((table["b"]["why"], table["a"]["absent"]), ("can be held back", None))

    def test_an_endpoint_that_never_answered_is_listed_after_the_ranked_ones_with_the_count(self):
        rows = over(8, "a") + over(8, "b", "server_error")
        table = analyze.ranking(analyze.cells(rows), "a/m", "chat_short", "first_answer")
        self.assertEqual([(r["tag"], r["rank"], r["value"], r["absent"]) for r in table], [("a", 1, 0.5, None), ("b", None, None, "none")])
        self.assertEqual((table[1]["note"], table[1]["good"], table[1]["attempts"]), ("not ranked: 0 of 8 attempts were good answers, 90% needed", 0, 8))


class Labels(unittest.TestCase):
    def test_what_is_ranked_on_each_workload(self):
        self.assertEqual(analyze.RANKED["long_answer"], ("first_token", "first_answer", "total_time", "chars_per_s", "gen_speed", "usd_per_answer"))
        for label, names in analyze.RANKED.items():                         # every timed table shows all three times, as the protocol says
            self.assertEqual(names[:3], ("first_token", "first_answer", "total_time"), label)

    def test_speed_is_ranked_over_the_whole_request_and_the_rate_after_the_first_piece_is_only_shown(self):
        """Review 3, finding 11, open until now: characters after the first piece over the time from the first piece to the last
        rewards an endpoint that holds its reply back and sends it in a burst. Here `held` waits 9.5 s and then sends everything
        in half a second; `steady` streams the same reply over 4 s. The whole request took `held` 10 s and `steady` 5."""
        rows = over(8, "held", first=9.5, last=10.0, chars=800, first_chars=40) + over(8, "steady", first=1.0, last=5.0, chars=800, first_chars=40)
        cells = analyze.cells(rows)
        self.assertGreater(analyze.measure(rows[0], "gen_speed"), analyze.measure(rows[-1], "gen_speed"))       # the old measure puts `held` first
        whole = analyze.ranking(cells, "a/m", "chat_short", "chars_per_s")
        self.assertEqual([(r["tag"], r["rank"], r["value"]) for r in whole], [("steady", 1, 160.0), ("held", 2, 80.0)])
        burst = {r["tag"]: r for r in analyze.ranking(cells, "a/m", "chat_short", "gen_speed")}
        self.assertEqual((burst["held"]["rank"], burst["held"]["value"], burst["held"]["why"]), (None, 1520.0, "can be held back"))
        self.assertIn("held back", burst["held"]["note"])
        for label in ("chat_short", "long_answer"):
            self.assertEqual(analyze.RANKED[label][3:5], ("chars_per_s", "gen_speed"), label)
        self.assertEqual(list(analyze.SHOWN_ONLY), ["first_token", "gen_speed"])

    def test_the_time_to_the_first_token_is_shown_and_never_ranked(self):
        """The fourth method review: from one measuring place the time to the first token is mostly the distance to the
        endpoint, and the whole top quarter lay within 0.13 second. It is shown with its value; no place is given."""
        self.assertIn("first_token", analyze.SHOWN_ONLY)
        rows = over(8, "a", first=0.40, last=1.0) + over(8, "b", first=0.55, last=1.1)
        cells = analyze.cells(rows)
        table = analyze.ranking(cells, "a/m", "chat_short", "first_token")
        self.assertEqual([(r["tag"], r["rank"], r["value"], r["level_with_first"], r["why"]) for r in table],
                         [("a", None, 0.40, None, "one measuring place"), ("b", None, 0.55, None, "one measuring place")])
        self.assertIn("one measuring place", table[0]["note"])
        self.assertEqual([r["rank"] for r in analyze.ranking(cells, "a/m", "chat_short", "first_answer")], [1, 2])     # the other times are ranked as before
        few = analyze.cells(over(3, "a") + over(8, "b"))
        self.assertEqual(analyze.ranking(few, "a/m", "chat_short", "first_token")[0]["why"], "too few slots")          # a reason that holds for the whole cell comes first
        self.assertEqual(sorted(analyze.RANKED), ["cached_turn", "chat_short", "json_schema", "long_answer", "long_context", "tool_call"])
        self.assertEqual(analyze.BY_SHARE, ("schema_only", "ledger"))       # graded items that never feed a time or a cost rank

    def test_the_scoring_rules_are_plain_data_that_the_protocol_can_freeze(self):
        got = analyze.scoring()
        self.assertEqual(json.loads(json.dumps(got)), got)
        self.assertEqual({k: v for k, v in got.items() if k != "ranked"},
                         {"min_slots": 8, "min_good": 0.9, "min_pieces": 8, "min_span": 0.1, "bracket": 3, "resamples": 1000,
                          "shown_only": ["first_token", "gen_speed"], "by_share": ["schema_only", "ledger"],
                          "lower_is_better": ["first_token", "first_answer", "total_time", "usd_per_answer"]})
        self.assertEqual(got["ranked"], {label: list(names) for label, names in analyze.RANKED.items()})
        self.assertEqual(got["ranked"]["long_answer"], ["first_token", "first_answer", "total_time", "chars_per_s", "gen_speed", "usd_per_answer"])

    def test_right_answers_are_pooled_by_variant_label(self):
        rows = over(4, "a", label="ledger", correct=True, variant="fp8") + over(4, "b", label="ledger", correct=False, variant="fp8")
        rows += over(4, "c", label="ledger", correct=True, variant="fp4") + [row("c", "timeout", label="ledger", variant="fp4", slot="s09")]
        rows += over(2, "d", label="ledger", correct=True) + over(2, "d", variant="unknown") + over(3, "a", label="tool_call", correct=True, variant="fp8")
        rows += over(2, "e", label="ledger", correct=True, model="b/n", variant="fp8")
        got = analyze.by_variant(analyze.cells(rows), "a/m")
        self.assertEqual(got, {"fp8": {"endpoints": 2, "items": {"ledger": (4, 8), "tool_call": (3, 3)}},
                               "fp4": {"endpoints": 1, "items": {"ledger": (4, 5)}},          # the request that timed out is not right
                               None: {"endpoints": 1, "items": {"ledger": (2, 2)}}})          # no label given; an ungraded chat adds no item

    def test_an_item_shown_by_its_share_of_right_answers_is_sorted_by_it_and_by_nothing_else(self):
        rows = [row("quick", label="ledger", correct=False, first=0.01, charged=0.0)] * 2
        rows += [row("slow", label="ledger", correct=True, first=9.0, charged=1.0)] * 2
        rows += [row("half", label="ledger", correct=True), row("half", "timeout", label="ledger"), row("also", label="ledger", correct=True),
                 row("also", label="ledger", correct=False), row("blocked", "account_policy", label="ledger", charged=None)]
        listed = analyze.by_share(analyze.cells(rows), "a/m", "ledger")
        self.assertEqual([(c["tag"], c["right"], c["attempts"]) for c in listed],
                         [("slow", 2, 2), ("also", 1, 2), ("half", 1, 2), ("quick", 0, 2), ("blocked", 0, 0)])

    def test_an_endpoint_that_only_failed_has_no_right_answer_and_stands_among_those_with_none(self):
        """A failed request can carry no verdict at all: it is still an attempt that was not right, not an endpoint to list last."""
        rows = [row("zeta", label="ledger", correct=False), row("failed", "timeout", label="ledger"), row("good", label="ledger", correct=True)]
        listed = analyze.by_share(analyze.cells(rows), "a/m", "ledger")
        self.assertEqual([(c["tag"], c["right"], c["attempts"]) for c in listed], [("good", 1, 1), ("failed", 0, 1), ("zeta", 0, 1)])

    def test_a_workload_is_graded_for_every_endpoint_when_it_is_graded_for_one(self):
        """A failed request can carry no verdict: on a graded workload it still counts as an attempt that was not right, so an endpoint
        that only failed shows 0 of N and never a dash."""
        rows = [row("good", label="ledger", correct=True), row("failed", "timeout", label="ledger"), row("failed", "out_of_time", label="ledger"),
                row("chat")]
        cells = analyze.cells(rows)
        self.assertEqual((cells[("a/m", "failed", "ledger")]["correct"], cells[("a/m", "failed", "ledger")]["right"]), (0.0, 0))
        self.assertIsNone(cells[("a/m", "chat", "chat_short")]["correct"])      # nothing on this workload was graded

    def test_an_answer_that_carries_no_verdict_is_not_a_wrong_one(self):
        """Rows of an older version graded fewer workloads. Pooled with rows that are graded, an answer nobody graded is left out of the
        share of right answers: it is not stated, and counts neither as right nor as wrong. A failed attempt is never left out."""
        rows = [row("a", slot="s1"), row("a", slot="s1"),                                           # answered, and nobody graded them
                row("a", correct=True, slot="s2"), row("a", correct=False, slot="s2"), row("a", "timeout", slot="s2")]
        cell = cell_of(rows)
        self.assertEqual((cell["right"], cell["judged"], cell["attempts"]), (1, 3, 5))
        self.assertEqual(cell["correct"], 1 / 3)
        self.assertEqual(cell["counts"], [(2, 2, 0, 0), (3, 2, 1, 3)])                              # per slot: attempts, answered, right, judged
        listed = analyze.by_share(analyze.cells(rows + [row("b", correct=True, slot="s2"), row("b", correct=False, slot="s2")]), "a/m", "chat_short")
        self.assertEqual([c["tag"] for c in listed], ["b", "a"])                                    # one of two before one of three
        self.assertEqual(cell_of([row("a"), row("a", "timeout")])["judged"], 0)                     # a workload nobody graded has nothing judged

    def test_the_word_for_an_answer_that_is_not_json_is_the_graders_own(self):
        """The count rests on one word of the grader's. If the grader words it another way, this fails and the count is not silently zero."""
        for name in analyze.BY_SHARE:
            turn = workloads.build(name, 0, "2027-01-11T05", "alpha", model="a/m", salt="5" * 64)[0]
            verdict = workloads.check(turn, {"text": "The total is 1204 cents, and that is my answer."})
            self.assertEqual((verdict["answered"], verdict["correct"], verdict["detail"]), (True, False, analyze.NOT_JSON), name)
            self.assertNotEqual(workloads.check(turn, {"text": "{}"})["detail"], analyze.NOT_JSON)        # JSON of the wrong shape is another miss

    def test_a_wrong_answer_that_is_not_json_is_counted_apart_from_one_with_a_wrong_value(self):
        rows = [row("a", label="ledger", correct=False, detail="not JSON")] * 2 + [row("a", label="ledger", correct=False, detail="value: total")] * 3
        rows += [row("a", label="ledger", correct=True), row("a", "timeout", label="ledger", correct=False, detail="not JSON")]
        cell = cell_of(rows, label="ledger")
        self.assertEqual((cell["right"], cell["wrong"], cell["not_json"], cell["answered"], cell["attempts"]), (1, 5, 2, 6, 7))


class Neutral(unittest.TestCase):
    def test_no_code_names_a_provider(self):
        here = os.path.join(os.path.dirname(os.path.dirname(__file__)), "provbench", "*.py")
        names = ["wafer", "fireworks", "together", "deepinfra", "baseten", "groq", "cerebras", "novita", "parasail", "nebius"]
        for path in glob.glob(here):
            with open(path) as f:
                text = f.read().lower()
            self.assertEqual([n for n in names if n in text], [], path)


if __name__ == "__main__":
    unittest.main()
