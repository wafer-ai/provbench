import contextlib
import io
import json
import os
import tempfile
import unittest

from provbench import analyze, standing
from tests.test_analyze import over, row
from tests.test_verify import PROTOCOL, write_slot


def rows():
    """Eight endpoints over eight slots. On the chat the operator's two stand first and fifth; on the tool call one of
    them is right half the time."""
    out = []
    for tag, first in (("alpha", 0.1), ("alpha/fast", 0.5), ("b1", 0.2), ("b2", 0.3), ("b3", 0.4), ("b4", 0.6), ("b5", 0.7), ("b6", 0.8)):
        out += over(8, tag, first=first, last=first + 1, charged=first / 100, correct=True)
        out += over(8, tag, label="tool_call", first=first, last=first + 1, correct=True)
        out += over(8, tag, label="ledger", correct=tag in ("alpha", "b1", "b2"))
    for r in out:
        if r["tag"] == "alpha/fast" and r["label"] == "tool_call" and r["slot"] < "s04":
            r["correct"] = False
        if r["tag"] == "b6" and r["label"] == "chat_short" and r["slot"] == "s00":
            r.update(outcome="rate_limited", correct=False, first_token=None, first_answer=None, last_token=None)
    return out


class Owned(unittest.TestCase):
    def test_an_endpoint_is_the_operators_when_its_tag_is_one_of_the_tags_or_starts_with_one_and_a_slash(self):
        self.assertTrue(standing.owned("alpha", ["alpha"]))
        self.assertTrue(standing.owned("alpha/fast/us", ["beta", "alpha"]))
        self.assertTrue(standing.owned("alpha/fast", ["alpha/fast"]))
        for tag in ("alphabet", "beta/alpha", "alpha-two/fast", "alph", ""):
            self.assertFalse(standing.owned(tag, ["alpha"]), tag)
        self.assertFalse(standing.owned("alpha", []))

    def test_the_operator_is_read_from_the_manifests_and_a_manifest_that_names_none_is_said_to(self):
        named = {"slot": "s1", "operator": {"name": "Alpha Inc", "tags": ["alpha"]}}
        also = {"slot": "s2", "operator": {"name": "Alpha Inc", "tags": ["alpha", "alpha-two"]}}
        self.assertEqual(standing.operator([named, also]), (["Alpha Inc"], ["alpha", "alpha-two"], []))
        silent = [{"slot": "s3", "operator": None}, {"slot": "s4"}, {"slot": "s5", "operator": "Alpha Inc"}, {"slot": "s6", "operator": {"name": "", "tags": []}}]
        self.assertEqual(standing.operator([named] + silent), (["Alpha Inc"], ["alpha"], ["s3", "s4", "s5", "s6"]))   # a name with no tags marks nothing
        self.assertEqual(standing.operator(silent, extra=["alpha"]), ([], ["alpha"], ["s3", "s4", "s5", "s6"]))


class Count(unittest.TestCase):
    def setUp(self):
        self.cells = analyze.cells(rows())
        self.figures = standing.count(self.cells, ["alpha"], analyze.rankings(self.cells))

    def test_attempts_answered_and_right_are_counted_for_the_operator_and_for_everyone_else(self):
        self.assertEqual(self.figures["operator"], {"endpoints": 2, "models": 1, "cells": 6, "attempts": 48, "answered": 48, "graded": 48, "right": 36})
        self.assertEqual(self.figures["others"], {"endpoints": 6, "models": 1, "cells": 18, "attempts": 144, "answered": 143, "graded": 144, "right": 111})
        self.assertEqual((self.figures["models"], self.figures["slots"]), (1, (8, 8)))

    def test_places_are_counted_per_measure_only_over_cells_that_have_a_rank(self):
        measures = dict(self.figures["measures"])
        # chat: 7 ranked (b6 failed one of eight: 87.5% good), so the top quarter is place 1 and the top half places 1 to 3; the
        # operator stands 1st and 5th. Tool call: 7 ranked without the operator's second endpoint; the first stands 1st.
        self.assertEqual(measures["first_answer"], {"cells": 4, "ranked": 3, "top_quarter": 2, "top_half": 2, "unranked": {"too few good answers": 1}})
        self.assertEqual(measures["chars_per_s"]["cells"], 2)                     # ranked on the chat only
        self.assertEqual(measures["usd_per_answer"]["ranked"], 3)
        self.assertEqual([name for name, _ in self.figures["measures"]], ["first_answer", "total_time", "chars_per_s", "usd_per_answer"])

    def test_an_item_shown_by_its_share_of_right_answers_gives_the_share_and_no_place(self):
        self.assertEqual(self.figures["shares"], [("ledger", (8, 16), (16, 48))])

    def test_an_answer_nobody_graded_is_not_one_of_the_attempts_a_share_is_counted_over(self):
        given = rows() + over(3, "alpha", label="ledger") + over(2, "b1", label="ledger")      # five more answers, and no verdict on any
        figures = standing.count(analyze.cells(given), ["alpha"], {})
        self.assertEqual(figures["shares"], [("ledger", (8, 16), (16, 48))])
        self.assertEqual((figures["operator"]["right"], figures["operator"]["graded"]), (8 + 12 + 16, 16 * 3))

    def test_a_table_too_small_to_have_a_top_quarter_gives_none(self):
        three = analyze.cells([r for r in rows() if r["tag"] in ("alpha", "b1", "b2") and r["label"] == "chat_short"])
        measures = dict(standing.count(three, ["alpha"], analyze.rankings(three))["measures"])
        self.assertEqual(measures["first_answer"], {"cells": 1, "ranked": 1, "top_quarter": 0, "top_half": 1, "unranked": {}})   # first of three: 1 > 3/4

    def test_the_size_of_a_table_is_the_number_of_its_ranked_endpoints(self):
        """Endpoints that failed have no rank, and they push nobody up: second of four that work is not in the top quarter of eight."""
        given = []
        for tag, first in (("b1", 0.1), ("alpha", 0.2), ("b2", 0.3), ("b3", 0.4)):
            given += over(8, tag, first=first, last=first + 1)
        for tag in ("f1", "f2", "f3", "f4"):
            given += over(8, tag, "timeout")
        cells = analyze.cells(given)
        got = dict(standing.count(cells, ["alpha"], analyze.rankings(cells))["measures"])["first_answer"]
        self.assertEqual(got, {"cells": 1, "ranked": 1, "top_quarter": 0, "top_half": 1, "unranked": {}})

    def test_the_top_half_ends_at_half_the_ranked_endpoints(self):
        for others, half in ((6, 0), (7, 1)):                                 # fourth of seven is below the middle; fourth of eight is in the top half
            given = over(8, "alpha", first=0.35, last=2.0)
            for i in range(others):
                given += over(8, "b%d" % i, first=0.1 * (i + 1) + (0.3 if i >= 3 else 0), last=2.0)
            cells = analyze.cells(given)
            table = analyze.ranking(cells, "a/m", "chat_short", "first_answer")
            self.assertEqual(next(r["rank"] for r in table if r["tag"] == "alpha"), 4)
            got = dict(standing.count(cells, ["alpha"], analyze.rankings(cells))["measures"])["first_answer"]
            self.assertEqual((got["top_half"], got["top_quarter"]), (half, 0), others)

    def test_the_lines_state_the_unit_and_every_figure(self):
        lines = standing.lines(self.figures, analyze.MIN_SLOTS)
        text = "\n".join(lines)
        self.assertIn("one cell is one endpoint of one model on one workload", lines[0])
        self.assertIn("- The operator's endpoints: 2, on 1 of the 1 models measured; 6 cells, each with 8 counted slots.", lines)
        self.assertIn("- Attempts answered: the operator's 48 of 48; all others 143 of 144.", lines)
        self.assertIn("- Attempts with the right answer, where there is one: the operator's 36 of 48; all others 111 of 144.", lines)
        self.assertIn("- First answer: ranked in 3 of 4 cells; top quarter of its table in 2, top half in 2; no rank in 1 (too few good answers 1).", lines)
        self.assertFalse([l for l in lines if l.startswith("- First token")])      # shown and never ranked: no place on it is counted
        self.assertIn("- Ledger (shown by its share of right answers only): the operator's 8 of 16 attempts right; all others 16 of 48.", lines)
        self.assertNotIn("no interval", text)
        pilot = standing.lines(standing.count(self.cells, ["alpha"], analyze.rankings(self.cells, 1)), 1)
        self.assertIn("ranked here from 1 slot on", "\n".join(pilot))

    def test_with_fewer_slots_than_an_interval_needs_the_lines_say_that_no_place_can_be_told_from_noise(self):
        cells = analyze.cells([r for r in rows() if r["slot"] == "s01"])
        lines = standing.lines(standing.count(cells, ["alpha"], analyze.rankings(cells, 1)), 1)
        self.assertIn("each with 1 counted slot.", "\n".join(lines))
        self.assertIn("- No interval is given under 8 slots: with 1, no place below can be told from chance.", lines)

    def test_a_place_on_a_model_counts_with_that_models_tokens(self):
        """The fourth method review: every model counted the same, and the model with six tenths of the tokens was the one
        where the operator stood last. Here the operator is last of four on a model with nine tenths of the tokens and
        first of four on the other."""
        given = []
        for tag, first in (("alpha", 0.9), ("b1", 0.1), ("b2", 0.2), ("b3", 0.3)):
            given += over(8, tag, first=first, last=first + 1)
        for tag, first in (("alpha", 0.1), ("b1", 0.2), ("b2", 0.3), ("b3", 0.4)):
            given += over(8, tag, first=first, last=first + 1, model="b/n")
        cells = analyze.cells(given)
        tables = analyze.rankings(cells)
        figures = standing.count(cells, ["alpha"], tables, weights={"a/m": 90, "b/n": 10, "c/o": 900})     # a model nobody measured weighs nothing
        got = dict(figures["measures"])["first_answer"]
        self.assertEqual((got["ranked"], got["top_quarter"], got["top_half"], got["by_tokens"]), (2, 1, 1, 0.1))
        self.assertEqual((figures["largest"]["model"], figures["largest"]["share"]), ("a/m", 0.9))
        self.assertEqual(dict(figures["largest"]["measures"])["first_answer"], {"cells": 1, "ranked": 1, "top_quarter": 0, "top_half": 0, "unranked": {}})
        lines = standing.lines(figures, analyze.MIN_SLOTS)
        self.assertIn("- First answer: ranked in 2 of 2 cells; top quarter of its table in 1, top half in 1; with each cell counted by its model's "
                      "tokens, 10% of the ranked cells stand in the top half.", lines)
        self.assertIn("- On `a/m`, the model with the most tokens (90% of the tokens of the models measured), the operator's cells in the top half: "
                      "First answer 0 of 1 ranked; Total time 0 of 1 ranked; Speed 0 of 1 ranked; Cost per good answer 1 of 1 ranked.", lines)
        self.assertNotIn("by_tokens", dict(standing.count(cells, ["alpha"], tables)["measures"])["first_answer"])     # no weights given, none claimed
        self.assertIsNone(standing.count(cells, ["alpha"], tables)["largest"])
        elsewhere = standing.count(cells, ["b1"], tables, weights={"a/m": 10, "b/n": 5, "z/z": 90})
        self.assertEqual(elsewhere["largest"]["model"], "a/m")                                # the largest of the models that were measured
        gone = standing.lines(standing.count({k: c for k, c in cells.items() if not (k[0] == "a/m" and k[1] == "alpha")}, ["alpha"], tables,
                                             weights={"a/m": 90, "b/n": 10}), analyze.MIN_SLOTS)
        self.assertIn("- On `a/m`, the model with the most tokens (90% of the tokens of the models measured), the operator has no endpoint.", gone)

    def test_no_endpoint_of_the_operator_is_said_in_words(self):
        lines = standing.lines(standing.count(self.cells, ["zeta"], analyze.rankings(self.cells)), analyze.MIN_SLOTS)
        self.assertIn("- The operator's endpoints: none among the 8 endpoints measured.", lines)


class CommandLine(unittest.TestCase):
    def run_main(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = standing.main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def protocol(self, root):
        path = os.path.join(root, "protocol.json")
        with open(path, "w") as f:
            json.dump(PROTOCOL, f)
        return path

    def test_a_pilot_slot_whose_manifest_names_no_operator_is_counted_with_the_tag_given_on_the_command_line(self):
        root = tempfile.mkdtemp()
        folder = write_slot(root, pilot=True, protocol=dict(PROTOCOL, operator=None), log=False)
        code, text, _ = self.run_main(folder, "--protocol", self.protocol(root), "--minimum", "1", "--operator-tag", "alpha")
        self.assertEqual(code, 0, text)
        self.assertIn("Operator: not stated in the manifests; endpoints whose tag is or starts with `alpha` (given on the command line).", text)
        self.assertIn("- The operator's endpoints: 2, on 1 of the 1 models measured;", text)
        self.assertIn("each with 1 counted slot.", text)
        code, text, _ = self.run_main(folder, "--protocol", self.protocol(root), "--minimum", "1")
        self.assertEqual(code, 0)
        self.assertIn("Operator: not stated in the manifests, and no tag was given: nothing can be counted for it.", text)

    def test_the_command_weighs_places_by_the_tokens_the_protocol_records_for_each_model(self):
        """The report did, and the command that the protocol's own trial figures are counted with did not."""
        root = tempfile.mkdtemp()
        folder = write_slot(root, pilot=True, protocol=dict(PROTOCOL, operator=None), log=False)
        weighed = dict(PROTOCOL, models=[dict(m, tokens=7) for m in PROTOCOL["models"]])
        path = os.path.join(root, "weighed.json")
        with open(path, "w") as f:
            json.dump(weighed, f)
        code, text, _ = self.run_main(folder, "--protocol", path, "--minimum", "1", "--operator-tag", "alpha")
        self.assertEqual(code, 0, text)
        self.assertIn("with each cell counted by its model's tokens", text)
        self.assertIn("the model with the most tokens (100% of the tokens of the models measured)", text)
        code, text, _ = self.run_main(folder, "--protocol", self.protocol(root), "--minimum", "1", "--operator-tag", "alpha")
        self.assertNotIn("counted by its model's tokens", text)                 # this protocol records no tokens: no share is claimed

    def test_the_tag_and_the_minimum_can_be_given_for_pilots_only(self):
        root = tempfile.mkdtemp()
        folder = write_slot(root)
        for flags in (["--operator-tag", "beta"], ["--minimum", "1"]):
            code, text, err = self.run_main(folder, "--protocol", self.protocol(root), *flags)
            self.assertEqual((code, text), (2, ""))
            self.assertIn("for pilots only", err)
        code, text, _ = self.run_main(folder, "--protocol", self.protocol(root))
        self.assertEqual(code, 0, text)
        self.assertIn("Operator: Alpha Inc; endpoints whose tag is or starts with `alpha` (as the manifests state).", text)
        self.assertIn("each with 1 counted slot.", text)
        speed = sum(1 for names in analyze.RANKED.values() if "chars_per_s" in names) * 2       # the operator's two endpoints, on each workload ranked on speed
        self.assertIn("- Speed: ranked in 0 of %d cells; top quarter of its table in 0, top half in 0; no rank in %d (too few slots %d)." % (
            speed, speed, speed), text)

    def test_a_slot_that_is_not_a_pilot_and_would_not_be_counted_in_a_report_is_not_counted_here(self):
        root = tempfile.mkdtemp()
        folder = write_slot(root)
        with open(os.path.join(folder, "rows.jsonl"), "a") as f:
            f.write("\n")                                                   # one byte more than the manifest took the digest of
        code, text, _ = self.run_main(folder, "--protocol", self.protocol(root))
        self.assertEqual(code, 0)
        self.assertIn("left out", text)
        self.assertIn("- The operator's endpoints: none among the 0 endpoints measured.", text)


if __name__ == "__main__":
    unittest.main()


class Providers(unittest.TestCase):
    """The fourth method review: the block of places existed for the operator alone. Every provider gets the same figures."""

    def setUp(self):
        self.cells = analyze.cells(rows())
        self.tables = analyze.rankings(self.cells)

    def test_every_provider_gets_the_figures_the_operator_gets_in_the_order_of_their_names(self):
        got = standing.providers(self.cells, self.tables)
        self.assertEqual([p["provider"] for p in got], ["alpha", "b1", "b2", "b3", "b4", "b5", "b6"])
        mine = standing.count(self.cells, ["alpha"], self.tables)
        self.assertEqual(got[0]["measures"], mine["measures"])
        self.assertEqual({k: got[0][k] for k in mine["operator"]}, mine["operator"])
        # b1 is second of seven ranked on the chat and second of seven on the tool call: top half both times, top quarter never
        self.assertEqual(dict(got[1]["measures"])["first_answer"], {"cells": 2, "ranked": 2, "top_quarter": 0, "top_half": 2, "unranked": {}})
        self.assertEqual((got[1]["endpoints"], got[1]["answered"], got[1]["attempts"], got[1]["right"], got[1]["graded"]), (1, 24, 24, 24, 24))
        self.assertEqual(dict(got[6]["measures"])["first_answer"]["unranked"], {"too few good answers": 1})          # b6 failed one chat of eight

    def test_with_tokens_given_every_provider_gets_the_weighted_share_too(self):
        got = standing.providers(self.cells, self.tables, weights={"a/m": 7})
        self.assertEqual(dict(got[0]["measures"])["first_answer"]["by_tokens"], 2 / 3)       # one model: the plain share of its ranked cells
        self.assertEqual(dict(got[5]["measures"])["first_answer"]["by_tokens"], 0.0)         # b5: sixth of seven both times
