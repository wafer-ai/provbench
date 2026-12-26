import contextlib
import datetime
import io
import json
import os
import re
import tempfile
import unittest

from provbench import analyze, report, run, workloads
from tests.test_analyze import row
from tests.test_verify import PROTOCOL as BASE, edit, forged_line, hour_line, write_slot

MORE = dict(request_sha="s", served_elsewhere=False, tier_differs=False, workload="chat_short", repeat=0, turn=0)
PROTOCOL = dict(BASE, window={"first_hour": "2027-01-11T00", "hours": 48})
WINDOW = [(datetime.datetime(2027, 1, 11) + datetime.timedelta(hours=i)).strftime("%Y-%m-%dT%H") for i in range(48)]
S = [WINDOW[i] for i in (1, 4, 6, 9, 13, 16, 20, 23, 26, 29, 31, 34)]      # twelve due hours, each with a slot that is counted
DEAD, SLEPT, NEVER = WINDOW[2], WINDOW[10], WINDOW[18]                      # due hours: a slot that died, one that is void, one never run
SILENT = [WINDOW[21], WINDOW[22], WINDOW[30]]                               # hours the runner never wrote a line for
NOW = WINDOW[36]                                                            # the hour the report is made in: twelve hours of the window are still to come
LOG = [hour_line(h, due=h in S + [DEAD, SLEPT, NEVER]) for h in WINDOW[:36] if h not in SILENT]
LISTED = ["alpha", "alpha/fast", "beta/fp8", "epsilon", "eta", "gamma", "theta", "zeta/flex"]


def rows():
    out = []
    for tag, first, reasoning, variant in (("alpha", 0.4, 0, "fp8"), ("alpha/fast", 0.2, 0, "fp4"), ("beta/fp8", 0.9, 50, "fp8")):
        for i in range(12):
            out.append(row(tag, first=first + 0.01 * (i % 3), reasoning_chars=reasoning, price_ratio=1.0, slot=S[i], variant=variant, **MORE))
    out += [row("gamma", "rate_limited", price_ratio=None, slot=S[0], **MORE)] * 3
    out += [row("epsilon", "account_policy", charged=None, price_ratio=None, slot=S[0], detail="paid-model-training-violation-by-account", **MORE)] * 2
    out += [row("alpha", "client_failure", charged=None, price_ratio=None, slot=S[0], variant="fp8",
                detail="the measuring machine could not reach the router", **MORE)]
    out += [row("zeta/flex", tier="flex", served_tier="flex", price_ratio=0.5, slot=S[i], **MORE) for i in range(2)]
    out += [row("eta", tier=None, served_tier="asap", price_ratio=1.0, slot=S[i], **dict(MORE, tier_differs=True)) for i in range(2)]
    unknown = row("theta", charged=None, price_ratio=None, slot=S[0], **MORE)
    unknown["usage"] = {"prompt": None, "cached": None, "completion": None, "reasoning": None}
    out += [row("theta", charged=0.00012345, price_ratio=1.0, slot=S[i], **MORE) for i in range(1, 12)] + [unknown]
    out += [row("alpha", first=0.01, price_ratio=1.0, slot=DEAD, variant="fp8", **MORE)] * 5
    return out


def manifest(slot, protocol=PROTOCOL, given=None, **more):
    line = next((l for l in LOG if l["hour"] == slot), None) or hour_line(slot)
    base = {"slot": slot, "pilot": False, "state": "complete", "void": [], "charged_usd": 0.125, "started_utc": slot + ":00:10Z",
            "finished_utc": slot + ":20:00Z", "requests": sum(1 for r in (rows() if given is None else given) if r["slot"] == slot),
            "operator": protocol.get("operator"), "code_sha": run.code_sha(), "protocol_sha": run._sha(protocol), "document_sha": run.document_sha(),
            "salt": {"round": line["round"], "value": line["salt"], "signature": line["signature"], "source": "a stand-in for the beacon"},
            "draw": {"round": line["round"], "value": 0, "of": 12}, "rows_sha256": "ab" * 32, "turn_gap": 2.0, "endpoint_budget": 600,
            "dropped_endpoints": [], "transport_bursts": [], "order": {"a/m": list(LISTED)},
            "look_alikes": {"a/m": [["beta/fp8", "beta/us"]] if slot == S[0] else []},
            "vantage": {"stated": "a rented machine in a named data centre in the central United States", "utc_offset_hours": 0.0},
            "not_run": [{"model": "a/m", "tag": "delta", "workload": "tool_call", "repeat": 0, "why": "not offered"}] if slot == S[0] else []}
    return dict(base, **more)


def manifests(protocol=PROTOCOL, given=None):
    return [manifest(s, protocol, given) for s in S] + [
        manifest(DEAD, protocol, given, state="failed", void=["the slot did not finish (KeyboardInterrupt: )"]),
        manifest(SLEPT, protocol, given, void=["the measuring machine was suspended during 4 requests"])]


def passed(made):
    """What `verify.slot` answers for a slot whose saved files hold: these manifests are made by hand, with no files."""
    return {m["slot"]: {"slot": m["slot"], "pilot": bool(m.get("pilot")), "rows": "ok", "requests": "ok: 9 of 9 requests rebuilt",
                        "salt": "ok: the round is the hour's", "draw": "ok: the salt draws 0 of 12, and the hours log says the same"} for m in made}


def build(given=None, made=None, protocol=PROTOCOL, **more):
    given = rows() if given is None else given
    made = manifests(protocol, given) if made is None else made
    more.setdefault("verified", passed(made))
    more.setdefault("hours", LOG)
    more.setdefault("now", NOW)
    return report.markdown(given, made, protocol, **more)


def cell(text, tag, name, section="### Short chat"):
    """The cell of one endpoint's line under the header called `name`, in the table that follows the line `section`."""
    lines = text.splitlines()
    start = lines.index(section)
    head = next(i for i in range(start, len(lines)) if lines[i].startswith("| Endpoint"))
    line = next(l for l in lines[head:] if l.startswith("| `%s` " % tag))
    return [c.strip() for c in line.split("|")][[c.strip() for c in lines[head].split("|")].index(name)]


def order(text, section="### Short chat"):
    lines = text.splitlines()
    out = []
    for l in lines[lines.index(section) + 1:]:
        if l.startswith("#"):
            break
        if l.startswith("| `"):
            out.append(l.split("|")[1].strip())
    return out


class Report(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.text = build()

    def cell(self, tag, name, section="### Short chat"):
        return cell(self.text, tag, name, section)

    def test_every_endpoint_is_a_row_in_tag_order_named_by_its_router_tag_with_the_routers_labels(self):
        self.assertEqual(order(self.text), ["`alpha` (operator)", "`alpha/fast` (operator)", "`beta/fp8`", "`epsilon`", "`eta`", "`gamma`", "`theta`",
                                            "`zeta/flex`"])
        self.assertIn("| `beta/fp8` | beta | fp8 |", self.text)

    def test_an_endpoint_with_too_few_slots_is_shown_and_not_ranked(self):
        self.assertEqual((self.cell("gamma", "Answered"), self.cell("gamma", "Slots")), ("0 of 3", "1"))
        for column in ("First answer rank", "Total rank", "Cost rank"):
            self.assertEqual(self.cell("gamma", column), "-", column)                 # said once under the table, not in every cell
        self.assertIn("Not ranked in this table, because they have attempts in fewer than 8 slots: `eta` (2), `gamma` (1), `zeta/flex` (2).", self.text)
        self.assertEqual(self.cell("gamma", "Characters/s after the first piece"), "none")     # it failed: no value, not a speed of 0
        self.assertEqual(self.cell("gamma", "Characters/s, whole request"), "none")

    def test_ranks_come_from_all_attempts_and_each_measure_has_its_own(self):
        self.assertEqual(self.cell("alpha/fast", "First answer rank")[:1], "1")
        self.assertIn("0.21", self.cell("alpha/fast", "First answer, s"))
        self.assertEqual(self.cell("beta/fp8", "First answer rank")[:1], "4")
        for name in ("First token, s", "First answer, s", "Total, s", "Total rank", "Characters/s, whole request", "Speed rank",
                     "Characters/s after the first piece",
                     "$ per good answer", "Cost rank"):
            self.assertNotEqual(self.cell("alpha", name), "", name)

    def test_a_rank_among_one_variant_label_is_shown_only_where_three_providers_carry_the_label(self):
        for tag in ("alpha", "beta/fp8", "theta", "alpha/fast"):       # two providers say fp8, one fp4, one nothing: no bracket for anyone
            self.assertNotIn("(", self.cell(tag, "First answer rank"), tag)
        three = []
        for tag, first, variant in (("a", 0.2, "fp8"), ("b", 0.4, "fp8"), ("c", 0.6, "fp8"), ("d", 0.1, "fp4")):
            three += [row(tag, first=first, price_ratio=1.0, slot=s, variant=variant, **MORE) for s in S]
        text = build(three)
        self.assertEqual({t: cell(text, t, "First answer rank") for t in "abcd"}, {"a": "2 (1 of 3)", "b": "3 (2 of 3)", "c": "4 (3 of 3)", "d": "1"})
        self.assertIn("where at least three providers carry the same variant label", text)

    def test_how_much_an_endpoint_thought_is_shown(self):
        self.assertEqual(self.cell("beta/fp8", "Thinking, characters"), "50")
        self.assertEqual(self.cell("alpha", "Thinking, characters"), "0")

    def test_a_cost_keeps_three_significant_digits_however_small(self):
        self.assertEqual(report._usd(0.00012345), "0.000123")
        self.assertEqual(report._usd(0.0123456), "0.0123")
        self.assertEqual(report._usd(1.23456), "1.23")
        self.assertEqual(report._usd(0.0000012345), "0.00000123")
        self.assertEqual(self.cell("alpha", "$ per good answer"), "0.00100 [0.00100 to 0.00100]")

    def test_a_cost_prints_the_same_digits_on_every_python(self):
        """Third trial: these three cells' last digits differed between Python 3.9 and 3.15 (0.0000610 and 0.0000611)."""
        given = []
        for tag, charges in (("a", [4.725e-05, 6.37125e-05, 7.21875e-05]), ("b", [3.54e-05, 6.67125e-05, 7.20375e-05]), ("c", [0.00043575, 0.00064125, 0.0009345])):
            given += [row(tag, label="tool_call", correct=True, charged=c, price_ratio=1.0, slot=S[0], **MORE) for c in charges]
        text = build(given, minimum=1, made=[manifest(S[0], given=given, pilot=True)])
        self.assertEqual([cell(text, t, "$ per good answer", "### Tool call") for t in "abc"], ["0.0000611", "0.0000581", "0.000670"])

    def test_a_charge_nobody_reported_is_counted_in_the_checks_and_leaves_the_cost_unranked(self):
        self.assertEqual(self.cell("theta", "$ per good answer"), "unknown")
        self.assertIn("not ranked", self.cell("theta", "Cost rank"))
        self.assertIn("a charge that nobody reported: 1 request", self.text)
        self.assertIn("a/m `theta` (1)", self.text)

    def test_the_checks_and_what_was_not_run_are_stated(self):
        self.assertIn("same request to every endpoint", self.text)
        self.assertIn("served by the pinned provider: 52 of 52", self.text)
        self.assertIn("charged at the pinned endpoint's listed price: 49 of 51", self.text)
        self.assertIn("`zeta/flex` charged 0.50 of its listed price (2)", self.text)
        self.assertIn("served on the tier the router lists for the endpoint: 50 of 52", self.text)
        self.assertIn("`eta` listed none, served asap (2)", self.text)
        self.assertIn("`delta`", self.text)
        self.assertIn("not offered", self.text)
        self.assertIn("Source: the router's public ranking", self.text)

    def test_endpoints_a_reply_cannot_tell_apart_are_named(self):
        self.assertIn("cannot show which of them served it", self.text)
        self.assertIn("a/m: `beta/fp8`, `beta/us`", self.text)

    def test_an_endpoint_the_paying_accounts_settings_block_is_shown_as_not_measured_with_the_reason(self):
        self.assertIn("not measured", self.cell("epsilon", "Slots"))
        self.assertIn("paid-model-training-violation-by-account", self.text)

    def test_a_request_that_failed_on_the_measuring_side_is_listed_and_not_counted(self):
        self.assertIn("the measuring machine could not reach the router", self.text)
        self.assertEqual(self.cell("alpha", "Answered"), "12 of 12; 1 set aside")      # what was set aside is shown where the count is read
        self.assertEqual(self.cell("alpha/fast", "Answered"), "12 of 12")

    def test_every_slot_is_listed_and_a_void_one_is_left_out_of_the_tables_with_its_reason(self):
        self.assertIn("12 slots counted, 2 void, 0 left out for another reason", self.text)
        self.assertIn("- `%s`: void: the slot did not finish (KeyboardInterrupt: )" % DEAD, self.text)
        self.assertIn("- `%s`: void: the measuring machine was suspended during 4 requests" % SLEPT, self.text)
        self.assertEqual(self.cell("alpha", "Answered"), "12 of 12; 1 set aside")   # the dead slot's five quick rows are not in the tables
        self.assertNotIn("0.01 ", self.cell("alpha", "First answer, s") + " ")

    def test_the_void_slots_can_be_shown_for_diagnosis_under_a_banner(self):
        text = build(include_void=True)
        self.assertIn("includes void slots", text.splitlines()[0])
        self.assertEqual(cell(text, "alpha", "Answered"), "17 of 17; 1 set aside")
        self.assertNotIn("includes void slots", self.text.splitlines()[0])
        failed = dict(passed(manifests()))                                      # a void slot whose saved files also fail a check is in neither copy
        failed[DEAD] = dict(failed[DEAD], rows="failed: rows.jsonl has the digest 0123456789ab and the manifest states abababababab")
        text = build(include_void=True, verified=failed)
        self.assertEqual(cell(text, "alpha", "Answered"), "12 of 12; 1 set aside")
        self.assertIn("- `%s`: void: the slot did not finish (KeyboardInterrupt: ); left out: check of the saved files: rows: failed" % DEAD, text)

    def test_where_and_how_it_was_measured_is_stated_as_the_manifests_state_it(self):
        self.assertIn("Measured from: a rented machine in a named data centre in the central United States.", self.text)
        self.assertIn("- Measured from: a rented machine in a named data centre in the central United States (as the manifests state it). One vantage",
                      self.text)
        self.assertIn("salt", self.text)
        two = build(made=[dict(m, vantage={"stated": "elsewhere"}) if m["slot"] == S[3] else m for m in manifests()])
        self.assertIn("Measured from: a rented machine in a named data centre in the central United States; elsewhere.", two)
        none = build(made=[dict(m, vantage=None) for m in manifests()])
        self.assertIn("Measured from: not stated.", none)

    def test_a_share_gets_an_interval_from_resampling_slots_and_none_beside_a_few_requests(self):
        """Third trial: "0% to 56%" stood beside "0 of 3", three requests of one hour."""
        self.assertEqual(self.cell("alpha", "Answered, 95%"), "100% to 100%")
        self.assertEqual(self.cell("gamma", "Answered, 95%"), "-")
        self.assertEqual(self.cell("eta", "Answered, 95%"), "-")
        self.assertEqual(self.cell("alpha", "Correct, 95%"), "-")
        self.assertNotIn("Wilson", self.text)
        self.assertIn("An interval of 100% to 100% says only that no counted slot held a failure", self.text)

    def test_the_words_under_the_title_say_what_each_word_and_column_means(self):
        self.assertIn("\"none\" means the endpoint failed too often to have a value", self.text)
        self.assertIn("\"not timed\" means it answered, but its replies could not be timed", self.text)
        self.assertIn("the median over its counted slots of one value per slot", self.text)
        self.assertIn("\"Cached share\"", self.text)
        self.assertIn("\"Thinking, characters\"", self.text)
        self.assertIn("at least 90% of its attempts were good answers", self.text)
        self.assertIn("attempts in at least 8 slots", self.text)

    def test_none_and_not_timed_are_different_words(self):
        given = rows() + [row("kappa", first=1.0, last=5.0, chunks=3, price_ratio=1.0, slot=s, **MORE) for s in S]
        text = build(given)
        self.assertEqual(cell(text, "kappa", "Characters/s after the first piece"), "not timed")
        self.assertEqual(cell(text, "gamma", "Characters/s after the first piece"), "none")
        self.assertRegex(cell(text, "kappa", "Speed rank"), r"^\d")                # speed is ranked over the whole request, which can always be timed
        self.assertNotIn("Speed after the first piece rank", text)                  # the rate after the first piece is shown and never ranked
        self.assertIn("The rate after the first piece is shown and never ranked: an endpoint that holds a reply back and then sends it in a burst "
                      "scores high on it while its customer waited longer.", text)
        self.assertEqual(cell(text, "kappa", "First answer rank")[:1], "5")
        self.assertNotIn("First token rank", text)                                  # the time to the first token is shown and never ranked
        self.assertIn("The time to the first token is shown and never ranked (see Limits).", text)

    def test_scoring_rules_and_analysis_code_other_than_the_frozen_ones_are_said(self):
        """The fourth method review: the thresholds and what is ranked lived in the analysis code alone, and nothing showed whether they
        were the ones fixed before the results were in."""
        frozen = dict(PROTOCOL, scoring=analyze.scoring(), analysis_code=report.analysis_sha())
        same = build(protocol=frozen)
        self.assertIn("The scoring rules and the analysis code are the ones the protocol froze.", same)
        changed = dict(analyze.scoring(), min_good=0.5, ranked=dict(analyze.scoring()["ranked"], chat_short=["total_time"]))
        other = build(protocol=dict(frozen, scoring=changed, analysis_code="0" * 64))
        self.assertIn("The scoring rules this report was made with are not the ones the protocol froze (they differ in: min_good, ranked).", other)
        self.assertIn("The analysis code is not the one the protocol froze (`000000000000`).", other)
        self.assertNotIn("are the ones the protocol froze", other)
        self.assertIn("The protocol froze no scoring rules and no analysis code, so nothing shows that the rules behind these tables were fixed "
                      "before the results were in.", self.text)

    def test_who_ran_it_and_which_code_and_protocol_made_it_are_stated(self):
        self.assertIn("Operator: Alpha Inc. Its endpoints are those whose router tag is or starts with `alpha`; each is marked \"(operator)\" "
                      "wherever this report names it.", self.text)
        self.assertIn("measuring code `%s`" % run.code_sha()[:12], self.text)
        self.assertIn("protocol `%s`" % run._sha(PROTOCOL)[:12], self.text)
        self.assertIn("analysis code `%s`" % report.analysis_sha()[:12], self.text)
        self.assertIn("the files this report was made from", self.text)

    def test_the_analysis_fingerprint_covers_every_file_that_reads_the_rows(self):
        for name in ("analyze.py", "report.py", "standing.py", "verify.py"):
            self.assertIn(name, report.ANALYSIS)
        self.assertEqual(report.analysis_sha(), run._files_sha(report.ANALYSIS))

    def test_the_report_makes_no_claim_about_anyone(self):
        for word in ("best", "winner", "leads", "beats", "fastest", "cheapest"):
            self.assertNotIn(word, self.text.lower(), word)


class Operator(unittest.TestCase):
    def test_the_operators_endpoints_are_marked_in_every_table(self):
        given = rows() + [row(tag, label=label, correct=True, price_ratio=1.0, slot=s, **MORE) for s in S for tag in ("alpha", "beta/fp8")
                          for label in ("tool_call", "ledger", "schema_only", "long_answer")]
        text = build(given)
        marked = [l.split("|")[1].strip() for l in text.splitlines() if l.startswith("| `alpha")]
        self.assertEqual(len(marked), 2 + 2 + 4)                               # two endpoints in the endpoint table and on the chat, one in four more tables
        self.assertEqual({m.split("` ")[1] for m in marked}, {"(operator)"})
        self.assertEqual([l for l in text.splitlines() if l.startswith("| `beta/fp8") and "(operator)" in l], [])
        self.assertNotIn("alphabet", text)
        narrow = dict(PROTOCOL, operator={"name": "Alpha Inc", "tags": ["alpha/fast"]})
        self.assertEqual(order(build(protocol=narrow))[:2], ["`alpha`", "`alpha/fast` (operator)"])     # only what the tag rule says

    def test_the_operators_endpoints_are_marked_in_every_list_that_names_an_endpoint(self):
        """Under Checks and under a table an endpoint is named by its tag alone. A reader must not have to look up whose it is."""
        given = rows() + [row("alpha/fast", "timeout", price_ratio=None, slot=s, **MORE) for s in S]
        made = manifests(given=given)
        made[0] = dict(made[0], look_alikes={"a/m": [["alpha", "alpha/fast"], ["beta/fp8", "beta/us"]]}, not_run=made[0]["not_run"] + [
            {"model": "a/m", "tag": "alpha/slow", "workload": "tool_call", "repeat": 0, "why": "not offered"}])
        text = build(given, made=made)
        for line in ("  - a/m `alpha` (operator): the measuring machine could not reach the router (1)",
                     "  - a/m `epsilon`: paid-model-training-violation-by-account (2)",
                     "  - a/m `alpha/fast` (operator): fp4, unknown",
                     "  - a/m `eta` listed none, served asap (2)",
                     "  - a/m: `alpha` (operator), `alpha/fast` (operator); `beta/fp8`, `beta/us`",
                     "Not ranked in this table, because fewer than 90% of their attempts were good answers: `alpha/fast` (operator) (12 of 24).",
                     "Not run: `alpha/slow` (operator) tool_call (not offered); `delta` tool_call (not offered)"):
            self.assertIn(line, text.splitlines())
        named = " ".join(l for l in text.splitlines() if not l.startswith("Operator:"))       # that line gives the tags themselves
        self.assertEqual(named.count("`alpha"), sum(named.count("`%s` (operator)" % tag) for tag in ("alpha", "alpha/fast", "alpha/slow")))
        self.assertEqual(named.count("| alpha (operator) |"), 1)                              # its one row in the table of every provider
        self.assertEqual(named.count("(operator)"), named.count("`alpha") + 1)                # and nobody else is marked

    def test_a_manifest_that_names_another_operator_than_its_protocol_is_left_out(self):
        """No digest covers the manifest. One edited to list fewer of the operator's tags would take the mark off its endpoints; the
        protocol the slot was measured with, whose fingerprint the slot must carry to be counted, says which tags there are."""
        for changed in ({"name": "Alpha Inc", "tags": ["alpha/fast"]}, {"name": "Alpha Inc", "tags": []}, {"name": "Someone Else", "tags": ["alpha"]}):
            made = [dict(m, operator=changed) if m["slot"] == S[3] else m for m in manifests()]
            text = build(made=made)
            self.assertIn("- `%s`: left out: its manifest names another operator than the protocol it was measured with" % S[3], text)
            self.assertIn("11 slots counted, 2 void, 1 left out for another reason", text)
            self.assertEqual(order(text)[:2], ["`alpha` (operator)", "`alpha/fast` (operator)"])
        pilots = [dict(m, pilot=True, draw=None, operator={"name": "Alpha Inc", "tags": ["alpha/fast"]}) for m in manifests()]
        self.assertIn("12 slots counted", build(made=pilots))                  # a pilot states what it states, and the report prints it

    def test_a_report_that_counts_a_slot_that_is_not_a_pilot_refuses_when_a_counted_slot_names_no_operator(self):
        """Third trial's report said "Run by: not stated." and went on. A reader must be told whose endpoints are among those measured."""
        for nothing in (None, "Alpha Inc", {"name": "Alpha Inc"}, {"name": "", "tags": ["alpha"]}):
            silent = [dict(m, operator=nothing) if m["slot"] == S[5] else m for m in manifests()]
            with self.assertRaises(report.Refused) as caught:
                build(made=silent)
            self.assertIn("`%s`" % S[5], str(caught.exception))
            self.assertIn("names no operator", str(caught.exception))
        void = [dict(m, operator=None) if m["slot"] == DEAD else m for m in manifests()]
        self.assertIn("Operator: Alpha Inc.", build(made=void))               # a slot that is not counted does not stop the report
        whole = build(made=void, include_void=True)                            # the copy for diagnosis holds the dead slot's rows, and says what it lacks
        self.assertIn("Operator: Alpha Inc.", whole)
        self.assertIn("The manifest of `%s` names no operator; its endpoints are marked as the other manifests state." % DEAD, whole)

    def test_a_pilot_report_says_not_stated_and_says_so_in_its_title(self):
        made = [dict(m, pilot=True, operator=None, draw=None) for m in manifests()]
        text = build(made=made)
        self.assertIn("pilot: a trial, not part of any published result", text.splitlines()[0])
        self.assertIn("(operator not stated)", text.splitlines()[0])
        self.assertIn("Operator: not stated in the manifests, so the operator's endpoints cannot be told from the others and are not marked.", text)
        self.assertNotIn("(operator)", "\n".join(text.splitlines()[1:]))
        self.assertIn("The operator is not stated, so nothing can be counted for it.", text)
        self.assertNotIn("(operator not stated)", build().splitlines()[0])
        some = build(made=[dict(m, pilot=True, draw=None, operator=None if m["slot"] in S[:2] else m["operator"]) for m in manifests()])
        self.assertNotIn("(operator not stated)", some.splitlines()[0])           # named by ten of its twelve slots: marked in all of them
        self.assertIn("Operator: Alpha Inc.", some)
        self.assertIn("The manifests of `%s`, `%s` name no operator; its endpoints are marked as the other manifests state." % tuple(S[:2]), some)
        self.assertEqual(order(some)[:2], ["`alpha` (operator)", "`alpha/fast` (operator)"])

    def test_a_pilot_may_be_given_the_operators_tag_by_hand_and_says_so_and_a_published_report_may_not(self):
        made = [dict(m, pilot=True, operator=None, draw=None) for m in manifests()]
        text = build(made=made, operator_tags=["alpha"])
        self.assertIn("(operator's endpoints marked by a tag given by hand, not by the manifests)", text.splitlines()[0])
        self.assertIn("Operator: not stated in the manifests. By a tag given by hand, the endpoints whose router tag is or starts with `alpha` are taken "
                      "to be the operator's; each is marked \"(operator)\" wherever this report names it.", text)
        self.assertEqual(order(text)[:3], ["`alpha` (operator)", "`alpha/fast` (operator)", "`beta/fp8`"])
        self.assertIn("- The operator's endpoints: 2, on 1 of the 1 models measured;", text)
        with self.assertRaises(report.Refused):
            build(operator_tags=["beta"])

    def test_where_the_operators_endpoints_stand_is_printed_under_the_header(self):
        text = build()
        at = text.splitlines().index("## Where the operator's endpoints stand")
        self.assertLess(at, text.splitlines().index("## Slots"))
        self.assertIn("- The operator's endpoints: 2, on 1 of the 1 models measured; 2 cells, each with 12 counted slots.", text)
        self.assertIn("- Attempts answered: the operator's 24 of 24; all others 28 of 31.", text)
        self.assertNotIn("Attempts with the right answer, where there is one", text)       # nothing here has a right answer
        self.assertIn("- First answer: ranked in 2 of 2 cells; top quarter of its table in 1, top half in 2.", text)
        self.assertNotIn("- First token: ranked", text)

    def test_every_provider_gets_the_same_counts_in_the_order_of_their_names(self):
        """The fourth method review: the block of places existed for the operator alone, and every model counted the same."""
        lines = build().splitlines()
        at, end = lines.index("## Where every provider stands"), lines.index("## How to read the tables")
        self.assertLess(lines.index("## Where the operator's endpoints stand"), at)
        self.assertLess(at, end)
        table = [l for l in lines[at:end] if l.startswith("| ")]
        self.assertEqual(table[0], "| Provider | Endpoints | Models | Answered | Right | First answer | First answer, by tokens | Total time | "
                                   "Total time, by tokens | Speed | Speed, by tokens | Cost per good answer | "
                                   "Cost per good answer, by tokens |")
        self.assertEqual([l.split(" | ")[0][2:] for l in table[1:]], ["alpha (operator)", "beta", "epsilon", "eta", "gamma", "theta", "zeta"])
        alpha = table[1].split(" | ")
        self.assertEqual(alpha[1:6], ["2", "1", "24 of 24", "-", "1 / 2 / 2"])              # top quarter / top half / ranked cells
        self.assertEqual(alpha[6], "-")                                                    # this protocol records no tokens: no share is claimed
        self.assertIn("The protocol records no tokens for the models, so no share by tokens is given.", lines[at:end])
        self.assertEqual(table[5].split(" | ")[5], "0 / 0 / 0")                             # gamma: three requests, all refused; no cell has a rank
        weighed = build(protocol=dict(PROTOCOL, models=[dict(PROTOCOL["models"][0], tokens=5)])).splitlines()
        row_of = next(l for l in weighed[weighed.index("## Where every provider stands"):] if l.startswith("| alpha (operator)")).split(" | ")
        self.assertEqual(row_of[5:7], ["1 / 2 / 2", "100%"])
        self.assertIn("- First answer: ranked in 2 of 2 cells; top quarter of its table in 1, top half in 2; with each cell counted by its model's "
                      "tokens, 100% of the ranked cells stand in the top half.", weighed)
        self.assertNotIn("The protocol records no tokens for the models, so no share by tokens is given.", weighed)

    def test_a_rank_under_the_fixed_number_of_slots_is_for_a_pilot_only_and_is_said_in_the_title(self):
        with self.assertRaises(report.Refused):
            build(minimum=1)
        made = [dict(m, pilot=True, draw=None) for m in manifests()]
        text = build(made=made, minimum=1)
        self.assertIn("(ranked from 1 slot on; a published report needs 8)", text.splitlines()[0])
        self.assertEqual(cell(text, "eta", "First answer rank")[-1:], "?")       # ranked, and no interval says whether the place means anything
        self.assertNotIn("ranked from", build(made=made).splitlines()[0])


class Unprotected(unittest.TestCase):
    """Fourth code review: lines of the report that state a guarantee and that no test noticed when changed."""

    @staticmethod
    def count(text, start):
        line = next(l for l in text.splitlines() if l.startswith(start))
        return tuple(int(n) for n in re.findall(r"(\d+) of (\d+)", line)[0])

    def test_the_checks_say_when_one_endpoint_was_sent_another_request(self):
        start = "- same request to every endpoint of a model, but for the opening reference:"
        same, groups = self.count(build(), start)
        self.assertEqual(same, groups)
        odd = [dict(r, request_sha="another") if r["tag"] == "beta/fp8" and r["slot"] == S[1] else r for r in rows()]
        self.assertEqual(self.count(build(odd), start), (groups - 1, groups))

    def test_the_checks_say_when_another_provider_served_a_reply(self):
        start = "- served by the pinned provider:"
        pinned, replies = self.count(build(), start)
        self.assertEqual(pinned, replies)
        moved, done = [], False
        for r in rows():
            if r["tag"] == "beta/fp8" and r["slot"] == S[1] and not done:
                r, done = dict(r, served_elsewhere=True, served_by="Gamma"), True
            moved.append(r)
        text = build(moved)
        self.assertEqual(self.count(text, start), (replies - 1, replies))
        self.assertIn("a/m `beta/fp8` served by Gamma (1)", text)

    def test_a_line_of_a_rows_file_that_cannot_be_read_is_said_and_its_slot_left_out(self):
        root = tempfile.mkdtemp()
        folder = write_slot(root)
        with open(os.path.join(folder, "rows.jsonl"), "a") as f:
            f.write('{"slot": "cut sho\n')
        _, made = report.load([folder])
        self.assertEqual(made[0]["unreadable_rows"], 1)
        self.assertNotIn("unreadable_rows", report.load([write_slot(tempfile.mkdtemp())])[1][0])
        made = [dict(m, unreadable_rows=2) if m["slot"] == S[1] else m for m in manifests()]
        self.assertIn("- `%s`: left out: 2 lines of its rows file cannot be read" % S[1], build(made=made))

    def test_a_line_of_a_rows_file_that_is_no_row_is_counted_as_one_that_cannot_be_read(self):
        """A line that is good JSON and no object (a list, a number, a text) is not a row either: it must not reach the
        tables as one, nor stop the report with an error."""
        clean_rows, _ = report.load([write_slot(tempfile.mkdtemp())])
        folder = write_slot(tempfile.mkdtemp())
        with open(os.path.join(folder, "rows.jsonl"), "a") as f:
            f.write('[1]\n7\n"text"\nnull\n')
        loaded, made = report.load([folder])
        self.assertEqual(made[0]["unreadable_rows"], 4)
        self.assertEqual(len(loaded), len(clean_rows))
        self.assertTrue(all(isinstance(r, dict) for r in loaded))


class Window(unittest.TestCase):
    def test_a_result_is_called_partial_until_the_window_is_over_and_every_due_hour_is_counted(self):
        """Method review: after 4 of 28 slots the title carried no flag and the slots to come were not listed."""
        text = build()
        self.assertIn("(partial: 12 of 15 due hours counted so far; 3 hours of the window have passed with no line in the hours log)", text.splitlines()[0])
        self.assertIn("- window: 48 hours from `2027-01-11T00`; 36 have passed and 12 are to come. The hours log holds 33 of the hours that have "
                      "passed; 15 of those were due and 12 of the due hours have a counted slot. Whether an hour with no line was due is not known.", text)
        self.assertIn("- due hours with no counted slot (3): `%s` (void), `%s` (void), `%s` (the hours log says no slot started and gives no "
                      "reason)" % (DEAD, SLEPT, NEVER), text)
        self.assertIn("- hours of the window that have passed with no line in the hours log (3): `%s` to `%s`, `%s`" % tuple(SILENT), text)

    def test_a_window_that_is_over_with_every_due_hour_counted_and_every_hour_checked_is_not_partial(self):
        log = [hour_line(h, due=h in S) for h in WINDOW if h not in (DEAD, SLEPT, NEVER)] + [hour_line(h, due=False) for h in (DEAD, SLEPT, NEVER)]
        made = [m for m in manifests() if m["slot"] in S]
        text = build(made=made, hours=log, now="2027-01-13T00")
        self.assertEqual(text.splitlines()[0], "# Results" + UNASKED)
        self.assertIn("48 have passed and 0 are to come. The hours log holds 48 of the hours that have passed; 12 of those were due and 12 of the due "
                      "hours have a counted slot.", text)
        self.assertNotIn("due hours with no counted slot", text)
        early = build(made=made, hours=log, now=WINDOW[47])                     # the last hour of the window is still running
        self.assertIn("(partial: 12 of 12 due hours counted so far)", early.splitlines()[0])
        gap = build(made=made, hours=[l for l in log if l["hour"] != WINDOW[40]], now="2027-01-13T00")   # an hour nobody checked may have been due
        self.assertEqual(gap.splitlines()[0], "# Results (partial: 12 of 12 due hours counted; 1 hour of the window has passed with no line in "
                                              "the hours log; the window is over)" + UNASKED)
        lost = build(made=made[1:], hours=log, now="2027-01-13T00")             # the window is over and one due hour has no slot: partial for good
        self.assertIn("(partial: 11 of 12 due hours counted; the window is over)", lost.splitlines()[0])     # nothing more is to come: not "so far"
        self.assertNotIn("so far", lost.splitlines()[0])
        self.assertIn("- due hours with no counted slot (1): `%s` (the hours log says no slot started and gives no reason)" % S[0], lost)

    def test_a_due_hour_with_no_counted_slot_is_listed_with_what_the_log_says_of_it(self):
        """Fourth code review (C4, C5): a slot's folder was deleted, or its hour was refused with an error, and the report
        said "never run" although the hours log showed a slot that started and ended, or the reason for the refusal."""
        refused, ended, cut, bare = S[0], S[1], S[2], S[3]
        log = []
        for line in LOG:
            if line["hour"] == refused:
                line = dict(line, started=False, error="OPENROUTER_API_KEY is not set")
            elif line["hour"] in (ended, cut):
                line = dict(line, started=True, error=None)
            log.append(line)
        log.append(dict(next(l for l in log if l["hour"] == ended), finished=True, finished_utc=ended + ":40:00Z", manifest_sha256="ab" * 32,
                        rows_sha256="cd" * 32))
        text = build(made=[m for m in manifests() if m["slot"] not in (refused, ended, cut, bare)], hours=log)
        self.assertIn("`%s` (the hours log says no slot started: OPENROUTER_API_KEY is not set)" % refused, text)
        self.assertIn("`%s` (the hours log says a slot started and ended; no folder for it was given)" % ended, text)
        self.assertIn("`%s` (the hours log says a slot started and has no closing line for it; no folder for it was given)" % cut, text)
        self.assertIn("`%s` (the hours log says no slot started and gives no reason)" % bare, text)
        self.assertNotIn("never run", text)

    def test_a_model_of_the_protocol_that_has_no_counted_rows_is_named_at_the_top(self):
        """Fourth code review (H5a): a model was added to the protocol, never measured, and the report had not a word on it."""
        wider = dict(PROTOCOL, models=list(PROTOCOL["models"]) + [dict(PROTOCOL["models"][0], id="z/never")])
        top = build(protocol=wider).split("## Where the operator's endpoints stand")[0]
        self.assertIn("Models: %d of the protocol's %d have counted rows; none for `z/never`." % (len(PROTOCOL["models"]), len(PROTOCOL["models"]) + 1)
                      if len(PROTOCOL["models"]) != 1 else "Models: 1 of the protocol's 2 has counted rows; none for `z/never`.", top)
        self.assertNotIn("Models:", build().split("## Where the operator's endpoints stand")[0])

    def test_without_an_hours_log_every_hour_that_has_passed_is_listed_as_not_checked_and_no_slot_is_counted(self):
        verified = dict(passed(manifests()), **{S[0]: dict(passed(manifests())[S[0]], draw="failed: there is no hours log to hold the slot against")})
        text = build(hours=None, verified=verified)
        self.assertIn("(partial: 0 of 0 due hours counted so far; 36 hours of the window have passed with no line in the hours log)", text.splitlines()[0])
        self.assertIn("- hours of the window that have passed with no line in the hours log (36): `2027-01-11T00` to `2027-01-12T11`", text)
        self.assertIn("- `%s`: left out: check of the saved files: draw: failed: there is no hours log to hold the slot against" % S[0], text)

    def test_a_line_of_the_hours_log_that_does_not_hold_counts_as_no_line_and_is_listed(self):
        log = [dict(l, due=False) if l["hour"] == NEVER else l for l in LOG]
        text = build(hours=log)
        self.assertIn("partial: 12 of 14 due hours counted so far; 4 hours of the window have passed with no line in the hours log", text.splitlines()[0])
        self.assertIn("- lines of the hours log that do not hold (1): `%s`: what it says of the draw is not what its salt draws" % NEVER, text)

    def test_a_slot_that_is_not_a_pilot_and_lies_outside_the_window_is_left_out(self):
        late = "2027-02-01T00"
        made = manifests() + [manifest(late)]
        text = build(rows() + [row("alpha", price_ratio=1.0, slot=late, **MORE)], made=[dict(m, requests=1) if m["slot"] == late else m for m in made])
        self.assertIn("- `%s`: left out: its hour is not in the protocol's window" % late, text)
        self.assertIn("12 slots counted, 2 void, 1 left out for another reason", text)
        none = build(protocol=dict(PROTOCOL, window=None))
        self.assertIn("left out: the protocol states no window", none)
        self.assertIn("0 slots counted", none)
        old = build(protocol=dict(PROTOCOL, window=["2026-12-17", "2026-12-23"]))     # version 3 kept the ranking's days under this name
        self.assertIn("left out: the protocol states no window", old)

    def test_pilots_are_not_drawn_and_are_never_counted_beside_slots_that_are_not_pilots(self):
        made = [dict(m, pilot=True, draw=None) for m in manifests()]
        text = build(made=made)
        self.assertNotIn("partial", text.splitlines()[0])
        self.assertNotIn("- window:", text)
        mixed = [dict(m, pilot=True, draw=None) if m["slot"] == S[2] else m for m in manifests()]
        text = build(made=mixed)
        self.assertIn("- `%s`: left out: a pilot is a trial, and is never counted beside slots that are not pilots" % S[2], text)
        self.assertNotIn("pilot: a trial, not part", text.splitlines()[0])


UNASKED = " (the beacon was not asked: which hours were due rests on the saved files alone)"


def beacon_of(lines):
    """A stand-in for the beacon that gives, for each round, the signature of the line given for it."""
    by_round = {line["round"]: line for line in lines}

    def get(url):
        line = by_round[int(url.rsplit("/", 1)[1])]
        return {"round": line["round"], "signature": line["signature"], "randomness": line["salt"]}
    return get


def lost_line(hour):
    """The line the runner writes for an hour whose draw it could not fetch."""
    return {"hour": hour, "round": run.beacon_round(hour), "signature": None, "salt": None, "value": None, "of": 12, "due": None,
            "checked_utc": hour + ":00:02Z", "in_window": True, "started": False, "error": "the randomness beacon could not be reached (URLError)"}


class Beacon(unittest.TestCase):
    """Fourth code review (C1): a made-up signature can call a due hour "not due" and pass every check that needs no network. The
    report never asked the beacon and was titled `# Results` all the same. Now it asks on request, and says in its title when it did not."""

    def setUp(self):
        self.made = [m for m in manifests() if m["slot"] in S]
        self.log = [hour_line(h, due=h in S) for h in WINDOW]             # a window that is over, with every due hour counted
        self.over = "2027-01-13T00"

    def held(self, made=None):
        """What `verify.slot` answers with the beacon asked: every slot's saved signature is the beacon's own."""
        return {slot: dict(result, beacon="ok: the beacon gives the saved signature for round 1") for slot, result in passed(made or self.made).items()}

    def test_results_made_without_asking_the_beacon_say_so_in_the_title_and_results_that_asked_do_not(self):
        plain = build(made=self.made, hours=self.log, now=self.over)
        self.assertEqual(plain.splitlines()[0], "# Results" + UNASKED)
        self.assertIn("- the beacon was not asked here: that the saved signatures are the beacon's own, and so which hours were due and what each "
                      "slot's salt was, is checked by making this report with `--beacon`, or by `python3 -m provbench.verify <data folder> --beacon`, "
                      "for every slot and every line of the hours log.", plain)
        asked = report.asked(self.log, PROTOCOL, beacon_of(self.log))
        self.assertEqual(asked, {"lines": 48, "bad": [], "due": [], "quiet": [], "unreached": None})
        text = build(made=self.made, hours=self.log, now=self.over, beacon=asked, verified=self.held())
        self.assertEqual(text.splitlines()[0], "# Results")
        self.assertIn("- the beacon was asked: the signature of each of the 48 lines of the hours log that carry one, and of each of the 12 "
                      "counted slots, is the beacon's own for that round. The hour a slot says it started in is the measuring machine's own record.", text)
        self.assertNotIn("the beacon was not asked", text)

    def test_the_beacon_asked_about_the_log_and_not_about_every_counted_slot_is_said_in_the_title(self):
        asked = report.asked(self.log, PROTOCOL, beacon_of(self.log))
        held = self.held()
        del held[S[0]]["beacon"]
        text = build(made=self.made, hours=self.log, now=self.over, beacon=asked, verified=held)
        self.assertEqual(text.splitlines()[0], "# Results (the beacon was not asked about 1 of the 12 counted slots)")

    def test_a_line_with_a_signature_the_beacon_never_gave_counts_as_no_line_once_the_beacon_is_asked(self):
        quiet = next(h for h in WINDOW if h not in S)
        true = [hour_line(h, due=h in S + [quiet]) for h in WINDOW]         # by the beacon the hour was due
        log = [forged_line(quiet) if l["hour"] == quiet else l for l in true]          # and the log calls it not due, with a made-up signature
        blind = build(made=self.made, hours=log, now=self.over)
        self.assertEqual(blind.splitlines()[0], "# Results" + UNASKED)        # nothing in the saved files shows it
        asked = report.asked(log, PROTOCOL, beacon_of(true))
        text = build(made=self.made, hours=log, now=self.over, beacon=asked, verified=self.held())
        self.assertEqual(text.splitlines()[0], "# Results (partial: 12 of 12 due hours counted; 1 hour of the window has passed with no line in "
                                               "the hours log; the window is over)")
        self.assertIn("- lines of the hours log that do not hold (1): `%s`: the beacon's signature for round %d is not the line's" % (
            quiet, run.beacon_round(quiet)), text)
        self.assertIn("- the beacon was asked: 1 of the 48 lines of the hours log that carry a signature has one the beacon never gave", text)

    def test_an_hour_whose_draw_was_not_fetched_is_settled_by_the_beacons_own_round(self):
        lost = next(h for h in WINDOW if h not in S)
        log = [lost_line(lost) if l["hour"] == lost else l for l in self.log]
        blind = build(made=self.made, hours=log, now=self.over)
        self.assertIn("(partial: 12 of 12 due hours counted; 1 hour of the window has passed with no line in the hours log; the window is over)",
                      blind.splitlines()[0])                                  # without the beacon nobody knows whether it was due
        was_due = [hour_line(h, due=h in S + [lost]) for h in WINDOW]
        text = build(made=self.made, hours=log, now=self.over, beacon=report.asked(log, PROTOCOL, beacon_of(was_due)), verified=self.held())
        self.assertEqual(text.splitlines()[0], "# Results (partial: 12 of 13 due hours counted; the window is over)")
        self.assertIn("- hours the log has no draw for, which the beacon's own rounds make due (1): `%s`: the log has no draw for this hour, and "
                      "the beacon's round %d makes it due: a slot that was never run" % (lost, run.beacon_round(lost)), text)
        self.assertIn("- due hours with no counted slot (1): `%s` (the hours log says no slot started: the randomness beacon could not be "
                      "reached (URLError))" % lost, text)
        text = build(made=self.made, hours=log, now=self.over, beacon=report.asked(log, PROTOCOL, beacon_of(self.log)), verified=self.held())
        self.assertEqual(text.splitlines()[0], "# Results")                 # the beacon's round says the hour was not due: nothing is missing
        self.assertIn("- hours the log has no draw for, which the beacon's own rounds say were not due (1): `%s`" % lost, text)
        self.assertIn("48 have passed and 0 are to come. The hours log holds 47 of the hours that have passed and the beacon's own rounds "
                      "settle 1 more; 12 of those were due and 12 of the due hours have a counted slot.", text)

    def test_a_beacon_that_cannot_be_reached_leaves_the_title_saying_so(self):
        def down(url):
            raise OSError("no network")
        asked = report.asked(self.log, PROTOCOL, down)
        self.assertEqual(asked, {"lines": 0, "bad": [], "due": [], "quiet": [], "unreached": "the beacon could not be reached (OSError)"})
        text = build(made=self.made, hours=self.log, now=self.over, beacon=asked)
        self.assertEqual(text.splitlines()[0], "# Results (the beacon did not answer for every line: which hours were due rests on the saved files alone)")
        self.assertIn("- the beacon was asked and the asking stopped: the beacon could not be reached (OSError). Until it has answered for every "
                      "line, which hours were due and what each slot's salt was rests on the saved signatures.", text)

    def test_what_the_beacon_answered_before_it_stopped_answering_is_still_used(self):
        first = WINDOW[0]
        true = [hour_line(h, due=h in S + [first]) for h in WINDOW]
        log = [forged_line(first) if l["hour"] == first else l for l in true]
        real, calls = beacon_of(true), []

        def get(url):
            calls.append(url)
            if len(calls) > 5:
                raise OSError("no network")
            return real(url)
        asked = report.asked(log, PROTOCOL, get)
        self.assertEqual((asked["lines"], len(asked["bad"]), asked["unreached"]), (5, 1, "the beacon could not be reached (OSError)"))
        text = build(made=self.made, hours=log, now=self.over, beacon=asked, verified=self.held())
        self.assertEqual(text.splitlines()[0], "# Results (partial: 12 of 12 due hours counted; 1 hour of the window has passed with no line in the "
                                               "hours log; the window is over) (the beacon did not answer for every line: which hours were due rests "
                                               "on the saved files alone)")
        self.assertIn("- lines of the hours log that do not hold (1): `%s`: the beacon's signature for round %d is not the line's" % (
            first, run.beacon_round(first)), text)
        self.assertIn("- the beacon was asked and the asking stopped: the beacon could not be reached (OSError). It had answered for 5 lines of the "
                      "hours log, 1 of which has a signature the beacon never gave (listed above). Until it has answered for every line, which hours "
                      "were due and what each slot's salt was rests on the saved signatures.", text)

    def test_a_pilot_report_is_a_trial_and_its_title_says_nothing_of_the_beacon(self):
        made = [manifest(S[0], pilot=True)]
        text = build(made=made, hours=None)
        self.assertNotIn("beacon", text.splitlines()[0])
        self.assertIn("- the beacon was not asked here", text)


class Fingerprints(unittest.TestCase):
    def test_a_slot_measured_by_other_code_protocol_or_document_is_left_out_and_listed_with_the_reason(self):
        """Version 3 put "(mixed ...)" in the title and pooled the rows all the same; a second document fingerprint raised no flag at all."""
        for key, word in (("code_sha", "code"), ("protocol_sha", "protocol"), ("document_sha", "document")):
            made = [dict(m, **{key: "beef" * 16}) if m["slot"] == S[3] else m for m in manifests()]
            text = build(made=made)
            self.assertIn("- `%s`: left out: measured by other files than this report is made from (%s `beefbeefbeef`, here `" % (S[3], word), text)
            self.assertIn("11 slots counted, 2 void, 1 left out for another reason", text)
            self.assertEqual(cell(text, "alpha", "Answered"), "11 of 11; 1 set aside")
            self.assertNotIn("mixed", text.splitlines()[0])
        absent = [{k: v for k, v in m.items() if k != "document_sha"} if m["slot"] == S[3] else m for m in manifests()]
        self.assertIn("(document not recorded, here `", build(made=absent))

    def test_a_report_given_another_protocol_than_the_slots_were_measured_with_counts_none_of_them(self):
        """Code review: a report made with a protocol that lists 3 models instead of 12 dropped 9 model sections without a word."""
        text = build(protocol=dict(PROTOCOL, models=[{"id": "a/m", "rank": 1}, {"id": "b/m", "rank": 2}]), made=manifests())
        self.assertIn("0 slots counted, 2 void, 12 left out for another reason", text)
        self.assertIn("0 attempts in 0 counted slots", text)
        self.assertNotIn("## a/m", text)

    def test_a_pilot_run_on_the_protocols_first_models_is_counted_as_the_checks_accept_it_and_the_report_says_which_cut(self):
        """The check of the saved files accepts a pilot measured under the protocol cut to its first models; the report left
        the same pilot out as measured by other files unless it was told to accept any fingerprint at all."""
        wide = dict(PROTOCOL, models=list(PROTOCOL["models"]) + [dict(PROTOCOL["models"][0], id="y/never"), dict(PROTOCOL["models"][0], id="z/never")])
        first, two = (run._sha(dict(wide, models=wide["models"][:n])) for n in (1, 2))
        pilots = lambda sha: [dict(m, pilot=True, draw=None, protocol_sha=sha) for m in manifests(wide)]
        for sha, words in ((first, "model"), (two, "2 models")):
            text = build(made=pilots(sha), protocol=wide)
            self.assertIn("12 slots counted", text)
            self.assertNotIn("includes slots measured by other", text.splitlines()[0])
            self.assertIn("Measured by measuring code `%s`, protocol `%s`, protocol document `%s`: the files this report was made from, with the "
                          "protocol (`%s` here) cut to its first %s, as a pilot may be run." % (
                              run.code_sha()[:12], sha[:12], run.document_sha()[:12], run._sha(wide)[:12], words), text)
            self.assertIn("- `%s`: counted; " % S[3], text)
        published = [dict(m, protocol_sha=first) if m["slot"] == S[3] else m for m in manifests(wide)]
        self.assertIn("- `%s`: left out: measured by other files" % S[3], build(made=published, protocol=wide))     # a cut is for a pilot only
        tail = run._sha(dict(wide, models=wide["models"][1:]))                                                    # not its first models
        for other in (tail, "feed" * 16):
            self.assertIn("0 slots counted", build(made=pilots(other), protocol=wide))
        whole = build(made=pilots(run._sha(wide)), protocol=wide)
        self.assertIn("12 slots counted", whole)
        self.assertIn(": the files this report was made from, as for every counted slot.", whole)

    def test_a_pilot_report_may_be_told_to_accept_other_fingerprints_and_then_says_so_in_its_title(self):
        made = [dict(m, pilot=True, draw=None, code_sha="beef" * 16) for m in manifests()]
        self.assertIn("0 slots counted", build(made=made))
        text = build(made=made, other_fingerprints=True)
        self.assertIn("(includes slots measured by other code, protocol or document than the files this report was made from)", text.splitlines()[0])
        self.assertIn("12 slots counted", text)
        self.assertIn("Measured by measuring code `beefbeefbeef`, protocol `%s`, protocol document `%s`. The files this report was made from are "
                      "measuring code `%s`, protocol `%s`, protocol document `%s`: not the same files, which only a pilot report accepts." % (
                          run._sha(PROTOCOL)[:12], run.document_sha()[:12], run.code_sha()[:12], run._sha(PROTOCOL)[:12], run.document_sha()[:12]), text)
        self.assertIn("- `%s`: counted; " % S[3], text)
        published = [dict(m, code_sha="beef" * 16) if m["slot"] == S[3] else m for m in manifests()]
        text = build(made=published, other_fingerprints=True)                  # the flag does nothing for a slot that is not a pilot
        self.assertIn("- `%s`: left out: measured by other files" % S[3], text)
        self.assertNotIn("includes slots measured by other", text.splitlines()[0])


class Verified(unittest.TestCase):
    def test_a_slot_whose_saved_files_do_not_pass_the_checks_is_left_out_and_listed_with_the_reason(self):
        verified = passed(manifests())
        verified[S[1]] = dict(verified[S[1]], rows="failed: rows.jsonl has the digest 0123456789ab and the manifest states abababababab")
        verified[S[2]] = dict(verified[S[2]], rows="no digest: the manifest states none, so nothing shows the rows are the ones the slot wrote")
        text = build(verified=verified)
        self.assertIn("- `%s`: left out: check of the saved files: rows: failed: rows.jsonl has the digest 0123456789ab" % S[1], text)
        self.assertIn("- `%s`: left out: check of the saved files: rows: no digest" % S[2], text)
        self.assertIn("10 slots counted, 2 void, 2 left out for another reason", text)
        self.assertEqual(cell(text, "alpha/fast", "Answered"), "10 of 10")

    def test_the_report_says_that_it_did_not_ask_the_beacon_and_how_a_reader_does(self):
        """A made-up signature passes every check that needs no network, and could make any hour "not due". The report never asks the
        network, so it must say what rests on the saved signatures until someone has asked the beacon."""
        text = build()
        self.assertIn("- the beacon was not asked here: that the saved signatures are the beacon's own, and so which hours were due and what each "
                      "slot's salt was, is checked by making this report with `--beacon`, or by `python3 -m provbench.verify <data folder> --beacon`, "
                      "for every slot and every line of the hours log. The hour a slot says it started in is the measuring machine's own record.", text)
        told = dict(passed(manifests()))
        for slot in told:
            told[slot] = dict(told[slot], beacon="ok: the beacon gives the saved signature for round 1")
        self.assertIn("- the beacon was not asked here", build(verified=told))        # the hours log's lines were still not held against it

    def test_a_slot_that_is_not_a_pilot_and_was_not_checked_at_all_is_not_counted(self):
        text = build(verified={})
        self.assertIn("0 slots counted", text)
        self.assertIn("left out: check of the saved files: its saved files were not checked", text)

    def test_a_pilot_is_kept_out_by_a_failed_check_and_what_could_not_be_checked_is_listed_beside_it(self):
        made = [dict(m, pilot=True, draw=None) for m in manifests()]
        verified = passed(made)
        for slot in S:
            verified[slot] = dict(verified[slot], rows="no digest: the manifest states none", draw="not checked: a pilot is not drawn")
        verified[S[4]]["salt"] = "failed: the salt is not the SHA-256 of the saved signature"
        text = build(made=made, verified=verified)
        self.assertIn("- `%s`: left out: check of the saved files: salt: failed: the salt is not the SHA-256 of the saved signature" % S[4], text)
        self.assertIn("- `%s`: counted; 4 requests, $0.12; salt from beacon round %d; rows: no digest: the manifest states none; draw: not checked: a "
                      "pilot is not drawn" % (S[5], manifest(S[5])["salt"]["round"]), text)
        self.assertIn("11 slots counted", text)

    def test_a_slot_whose_own_record_does_not_hold_together_is_not_counted(self):
        def lines(change):
            return build(made=[change(m) if m["slot"] == S[3] else m for m in manifests()])
        self.assertIn("- `%s`: void: the slot did not finish (running)" % S[3], lines(lambda m: dict(m, state="running", void=[])))
        short = lines(lambda m: dict(m, requests=m["requests"] + 2))
        self.assertIn("- `%s`: left out: its folder holds 4 rows and its manifest states 6 requests" % S[3], short)
        self.assertIn("11 slots counted, 2 void, 1 left out", short)
        twice = build(made=manifests() + [manifest(S[3])])
        self.assertEqual(twice.count("- `%s`: left out: 2 folders hold this slot, and a slot is run once" % S[3]), 2)

    def test_a_manifest_with_no_state_is_not_complete(self):
        """Code review: a manifest with `state` removed was counted; the first trial's manifest has none."""
        made = [{k: v for k, v in m.items() if k not in ("state", "void")} if m["slot"] == S[3] else m for m in manifests()]
        text = build(made=made)
        self.assertIn("- `%s`: void: its manifest has no state, so nothing says the slot finished" % S[3], text)
        self.assertIn("11 slots counted, 3 void", text)

    def test_a_reply_served_on_the_paying_accounts_own_provider_key_is_listed_and_its_slot_is_left_out(self):
        """Code review: with `byok` true on every reply of one provider the report came out byte for byte the same."""
        given = [dict(r, byok=r["tag"] == "alpha/fast" and r["slot"] == S[2]) for r in rows()]
        text = build(given)
        self.assertIn("- `%s`: left out: 1 reply was served on a provider key of the paying account's own" % S[2], text)
        self.assertIn("- replies served on a provider key of the paying account's own, in every slot given, counted or not: 1 of 57 replies that say "
                      "which key served them. A slot that holds one is left out of the tables.", text)
        self.assertIn("  - a/m `alpha/fast` (operator) in `%s` (1)" % S[2], text)
        self.assertEqual(cell(text, "alpha/fast", "Answered"), "11 of 11")
        self.assertIn("counted or not: 0 of 0 replies that say which key served them; 57 replies do not say.", build())   # older rows: not stated,
        one = [dict(r, byok=False) for r in rows()][:-1] + [rows()[-1]]                # and never counted as passed
        self.assertIn("counted or not: 0 of 56 replies that say which key served them; 1 reply does not say.", build(one))


class Endpoints(unittest.TestCase):
    def test_each_endpoint_shows_in_how_many_counted_slots_it_was_listed_and_what_became_of_every_request(self):
        given = rows()
        given += [row("gamma", "no_answer_length", finish="length", price_ratio=None, slot=S[1], **MORE),
                  row("gamma", "cut_off", finish="length", price_ratio=None, slot=S[1], **MORE),
                  row("gamma", "cut_off", finish=None, price_ratio=None, slot=S[1], **MORE),
                  row("gamma", "out_of_time", charged=None, price_ratio=None, slot=S[1], **MORE),
                  row("gamma", "router_refused", charged=None, price_ratio=None, slot=S[1], detail="the listing showed the endpoint as not available", **MORE),
                  row("gamma", label="tool_call", correct=False, price_ratio=1.0, slot=S[1], **MORE)]
        made = [dict(m, order={"a/m": [t for t in LISTED if t != "gamma"]}) if m["slot"] in S[4:] else m for m in manifests(given=given)]
        text = build(given, made=made)
        section = "### Endpoints: where each was listed, and what became of every request"
        got = {name: cell(text, "gamma", name, section) for name in ("Listed in", "Requests", "Good answers", "Wrong answers", "Rate-limited",
                                                                    "Ended at the output limit", "Out of time", "Other failures", "Set aside")}
        self.assertEqual(got, {"Listed in": "4 of 12 slots", "Requests": "9", "Good answers": "0", "Wrong answers": "1", "Rate-limited": "3",
                               "Ended at the output limit": "2", "Out of time": "1", "Other failures": "1", "Set aside": "1"})
        self.assertEqual(cell(text, "alpha", "Listed in", section), "12 of 12 slots")
        self.assertEqual((cell(text, "alpha", "Requests", section), cell(text, "alpha", "Set aside", section)), ("13", "1"))
        self.assertEqual(cell(text, "epsilon", "Set aside", section), "2")
        self.assertIn("Every request of a counted slot is in exactly one of the columns", text)

    def test_a_manifest_that_does_not_say_which_endpoints_were_listed_counts_the_slots_an_endpoint_has_rows_in(self):
        made = [{k: v for k, v in m.items() if k != "order"} for m in manifests()]
        text = build(made=made)
        self.assertEqual(cell(text, "eta", "Listed in", "### Endpoints: where each was listed, and what became of every request"), "2 of 12 slots")


class Limits(unittest.TestCase):
    def given(self):
        out = rows()
        for s in S:
            out += [row("alpha", label="tool_call", correct=True, first=0.10, price_ratio=1.0, slot=s, variant="fp8", **MORE),
                    row("alpha/fast", label="tool_call", correct=True, first=0.15, price_ratio=1.0, slot=s, variant="fp4", **MORE),
                    row("beta/fp8", label="tool_call", correct=s != S[0], first=0.30, price_ratio=1.0, slot=s, variant="fp8", **MORE),
                    row("theta", label="tool_call", correct=True, first=0.45, price_ratio=1.0, slot=s, **MORE),
                    row("iota", label="tool_call", correct=True, first=0.65, price_ratio=1.0, slot=s, variant="fp4", **MORE),
                    row("beta/fp8", label="ledger", correct=s in S[:3], price_ratio=1.0, slot=s, variant="fp8", **MORE)]
        return out

    def test_the_share_right_on_each_graded_workload_is_counted_from_the_rows_and_nothing_is_asserted(self):
        """Version 3 printed "nearly every endpoint gets them right" above a slot in which 147 of 668 structured replies were wrong."""
        text = build(self.given())
        self.assertNotIn("nearly every endpoint", text.lower())
        self.assertIn("- Attempts with the right answer, by graded workload: Tool call 59 of 60 (98%); Ledger 3 of 12 (25%; of its 9 wrong answers 0 "
                      "were not JSON). Where nearly all are right, a workload cannot show", text)

    def test_how_many_endpoints_carry_each_variant_label_is_printed_for_the_operator_and_for_the_others(self):
        text = build(self.given())
        self.assertIn("- Variant labels, as the router gives them: the operator's 2 endpoints: fp4 1, fp8 1; the 7 other endpoints: fp4 1, fp8 1, no label 5.",
                      text)
        pilot = build(self.given(), made=[dict(m, pilot=True, operator=None, draw=None) for m in manifests(given=self.given())])
        self.assertIn("- Variant labels, as the router gives them: all 9 endpoints (the operator is not stated): fp4 2, fp8 2, no label 5.", pilot)

    def test_the_first_token_resolution_is_computed_per_table_and_set_against_network_distance(self):
        """Data review: the operator's standing on first token did not survive a tenth of a second added to its times."""
        text = build(self.given())
        # tool call: five ranked, top quarter is place 1 alone, so no gap; chat: four ranked (alpha/fast 0.21, alpha 0.41, theta 0.50, beta 0.91): place 1 alone
        self.assertIn("- First token: shown, never ranked. There is one measuring place, the operator chose it, and from one place most of this "
                      "time is the distance to an endpoint's servers. No table has enough endpoints for that quarter to hold more than one, so how "
                      "close the shortest times lie cannot be given.", text)
        wide = self.given()
        for i, first in enumerate((0.12, 0.2, 0.25, 0.3, 0.7, 0.8, 0.9, 1.0)):
            wide += [row("m%d" % i, label="long_context", first=first, price_ratio=1.0, slot=s, **MORE) for s in S]
        text = build(wide)
        self.assertIn("The gap between the shortest and the longest time inside the quarter of a table's endpoints with the shortest times is "
                      "0.08 s at the median over the 1 table where that quarter holds more than one endpoint; by workload: Long context, first turn "
                      "0.08 s (1 table). Gaps below about 0.2 second are within what that distance alone produces, so they are not a difference "
                      "between providers.", text)
        for i, first in enumerate((0.1, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9, 1.0)):
            wide += [row("n%d" % i, label="cached_turn", first=first, price_ratio=1.0, slot=s, **MORE) for s in S]
        self.assertIn("is 0.19 s at the median over the 2 tables where that quarter holds more than one endpoint; by workload: Long context, first "
                      "turn 0.08 s (1 table); Long context, later turns 0.30 s (1 table).", build(wide))

    def test_the_other_limits_are_stated(self):
        text = build(self.given())
        self.assertIn("## Limits", text)
        self.assertIn("the slot is the unit", text)
        self.assertIn("- A slot is a few requests per endpoint in one hour (at the median per endpoint and slot: Short chat 1; Tool call 1; Ledger 1), and "
                      "they share that hour's load: the slot is the unit. Ranks are given only from 8 slots on, and a 95% interval, from resampling "
                      "slots, only from 8 slots on; a difference inside the intervals is not a difference.", text)
        three = build(self.given() + [row("alpha", price_ratio=1.0, slot=s, variant="fp8", **MORE) for s in S for _ in range(2)]
                      + [row("beta/fp8", price_ratio=1.0, slot=s, variant="fp8", **MORE) for s in S for _ in range(2)]
                      + [row("alpha/fast", price_ratio=1.0, slot=s, variant="fp4", **MORE) for s in S for _ in range(2)]
                      + [row("theta", price_ratio=1.0, slot=s, **MORE) for s in S for _ in range(2)])
        self.assertIn("(at the median per endpoint and slot: Short chat 3; Tool call 1; Ledger 1)", three)
        self.assertIn("Ranks are given only from 8 slots on", text)
        self.assertIn("one slot more or less can move it", text)


class Shares(unittest.TestCase):
    def given(self):
        out = rows()
        for s in S:
            out += [row("alpha", label="schema_only", correct=s in S[:6], first=0.1, charged=0.0001, price_ratio=1.0, slot=s, variant="fp8", **MORE),
                    row("beta/fp8", label="schema_only", correct=True, first=9.0, charged=0.5, price_ratio=1.0, slot=s, variant="fp8", **MORE),
                    row("theta", label="schema_only", correct=False, first=0.01, price_ratio=1.0, slot=s, **MORE),
                    row("alpha", label="ledger", correct=True, price_ratio=1.0, slot=s, variant="fp8", **MORE),
                    row("alpha", label="long_answer", first=0.3, last=30.0, price_ratio=1.0, slot=s, variant="fp8", **MORE)]
        out += [row("gamma", "timeout", label="schema_only", price_ratio=None, slot=S[0], **MORE)]
        return out

    def test_right_answers_are_pooled_by_variant_label_for_each_model(self):
        """The fourth method review: nearly every endpoint answers right, so no table showed what a variant costs. In the fourth trial
        the ledger was wrong 3 times in 39 on 4-bit labels and 0 times in 75 on 8-bit ones, and the report did not say so."""
        lines = build(self.given()).splitlines()
        at = lines.index("### Right answers by variant label")
        self.assertGreater(at, lines.index("### Ledger"))
        self.assertIn("pooled over the endpoints that carry one variant label", lines[at + 2])
        self.assertIn("no rank is given", lines[at + 2])
        table = [l for l in lines[at:at + 12] if l.startswith("| ")]
        self.assertEqual(table[0], "| Variant | Endpoints | Schema only | Ledger |")
        self.assertEqual(table[1:3], ["| fp4 | 1 | - | - |", "| fp8 | 2 | 18 of 24 | 12 of 12 |"])     # in the order of the labels, never of a share
        self.assertTrue(table[3].startswith("| none given | ") and table[3].endswith(" | 0 of 13 | - |"), table[3])   # twelve wrong and one that timed out
        self.assertEqual(len(table), 4)
        self.assertNotIn("### Right answers by variant label", build())                # nothing graded: no table

    def test_schema_only_and_ledger_have_their_own_tables_with_a_plain_title_and_what_each_tests(self):
        text = build(self.given())
        lines = text.splitlines()
        at = lines.index("### Schema only")
        shown = (" Shown by the share of right answers only, most right first; it feeds no time and no cost rank. The answer must be bare JSON: "
                 "\"Wrong: not JSON\" counts the answers that were not, apart from the answers whose JSON held a wrong value or had the wrong shape, "
                 "so that a miss of form is not read as a wrong value.")
        self.assertEqual(lines[at + 2], "What it tests: the allowed values and what each of them means are given only in the schema passed beside the "
                                        "messages, and nowhere in the messages. It therefore shows whether the endpoint lets the model see the schema." + shown)
        at = lines.index("### Ledger")
        self.assertEqual(lines[at + 2], "What it tests: exact arithmetic over a ledger of 24 lines given in the message." + shown)
        self.assertEqual(workloads.LEDGER_LINES, 24)                           # the sentence takes the number from the workload itself
        self.assertEqual(tuple(label for label, _, _ in report.SHARES), analyze.BY_SHARE)

    def test_they_are_sorted_by_the_share_of_right_answers_and_show_no_time_and_no_cost(self):
        text = build(self.given())
        self.assertEqual(order(text, "### Schema only"), ["`beta/fp8`", "`alpha` (operator)", "`gamma`", "`theta`"])      # slow and dear and right comes first
        lines = text.splitlines()
        head = next(l for l in lines[lines.index("### Schema only"):] if l.startswith("| Endpoint"))
        self.assertEqual(head, "| Endpoint | Provider | Variant | Tier | Slots | Right | Right, 95% | Wrong: not JSON | Wrong: other | Answered |")
        low, high = analyze.interval(analyze.cells(self.given())[("a/m", "alpha", "schema_only")], "correct")     # from resampling its twelve slots
        self.assertEqual((cell(text, "alpha", "Right", "### Schema only"), cell(text, "alpha", "Right, 95%", "### Schema only")),
                         ("6 of 12", "%d%% to %d%%" % (round(100 * low), round(100 * high))))
        self.assertTrue(0 < low < 0.5 < high < 1, (low, high))
        self.assertEqual((cell(text, "gamma", "Right", "### Schema only"), cell(text, "gamma", "Right, 95%", "### Schema only")), ("0 of 1", "-"))
        self.assertNotIn("| First token", head)

    def test_a_wrong_answer_that_is_not_json_is_counted_apart_from_one_with_a_wrong_value(self):
        """The ledger is plain chat: a right sum wrapped in a sentence is "not JSON", which is a miss of form and not of arithmetic."""
        given = self.given()
        for i, s in enumerate(S):
            detail = None if i < 3 else ("not JSON" if i < 7 else "value: total should be 1204.50, got 1204.05")
            given.append(row("beta/fp8", label="ledger", correct=i < 3, detail=detail, price_ratio=1.0, slot=s, variant="fp8", **MORE))
        given.append(row("beta/fp8", "timeout", label="ledger", correct=False, price_ratio=None, slot=S[0], variant="fp8", **MORE))
        text = build(given)
        self.assertEqual([cell(text, "beta/fp8", name, "### Ledger") for name in ("Right", "Wrong: not JSON", "Wrong: other", "Answered")],
                         ["3 of 13", "4", "5", "12 of 13"])
        self.assertEqual([cell(text, "alpha", name, "### Ledger") for name in ("Right", "Wrong: not JSON", "Wrong: other")], ["12 of 12", "0", "0"])
        self.assertIn("Ledger 15 of 25 (60%; of its 9 wrong answers 4 were not JSON)", text)
        self.assertIn("Schema only 18 of 37 (49%; of its 18 wrong answers 0 were not JSON)", text)

    def test_the_long_answer_shows_first_token_and_is_ranked_on_first_answer_total_time_speed_and_cost(self):
        text = build(self.given())
        lines = text.splitlines()
        head = next(l for l in lines[lines.index("### Long answer"):] if l.startswith("| Endpoint"))
        self.assertEqual(head, "| Endpoint | Provider | Variant | Tier | Slots | Answered | Answered, 95% | Correct | Correct, 95% | First token, s | "
                               "First answer, s | First answer rank | Total, s | Total rank | Characters/s, whole request | Speed rank | "
                               "Characters/s after the first piece | "
                               "$ per good answer | Cost rank | Cached share | Thinking, characters |")
        self.assertEqual(lines[lines.index("### Long answer") + 2], "What it asks: a reply of about %d words; a reply of fewer than %d words is not a good "
                         "answer." % (workloads.LONG_WORDS, workloads.LONG_MIN_WORDS))
        self.assertEqual((workloads.LONG_WORDS, workloads.LONG_MIN_WORDS), (900, 360))

    def test_a_label_the_report_has_no_table_for_is_named_and_never_dropped_without_a_word(self):
        text = build(rows() + [row("alpha", label="brand_new", price_ratio=1.0, slot=S[0], variant="fp8", **MORE)])
        self.assertIn("Rows with a label this report has no table for: brand_new (1 row).", text)

    def test_rows_of_a_model_the_protocol_does_not_list_are_named_and_never_dropped_without_a_word(self):
        """Code review: a report given a protocol that lists fewer models dropped the others' sections without a word. The fingerprint
        check now keeps such slots out; a pilot that accepts other fingerprints still has to say which rows it shows in no table."""
        given = rows() + [dict(row("alpha", price_ratio=1.0, slot=S[0], variant="fp8", **MORE), model="b/other")] * 2
        made = [dict(m, pilot=True, draw=None) for m in manifests(given=given)]
        text = build(given, made=made)
        self.assertIn("Rows of a model the protocol does not list, shown in no table: b/other (2 rows).", text)
        self.assertNotIn("## b/other", text)
        self.assertNotIn("Rows of a model the protocol does not list", build())


class Checks(unittest.TestCase):
    def test_what_the_reader_must_know_about_the_rows_is_under_checks(self):
        more = rows()
        warm = row("alpha", price_ratio=1.0, slot=S[0], variant="fp8", **MORE)
        warm["usage"] = dict(warm["usage"], cached=900)
        more += [warm, row("beta/fp8", "unreadable", correct=False, price_ratio=None, slot=S[0], variant="fp8", detail="ValueError: bad", **MORE),
                 row("gamma", "router_refused", charged=None, price_ratio=None, slot=S[0], **MORE,
                     detail="the router's listing showed the endpoint as not available (status -5)"),
                 row("alpha/fast", price_ratio=1.0, slot=S[0], variant="fp16", **MORE),
                 row("beta/fp8", label="tool_call", correct=True, extra_calls=1, price_ratio=1.0, slot=S[0], variant="fp8", **MORE)]
        text = build(more)
        self.assertIn("- first requests of a session whose reply reported prompt tokens read from a cache: 1 of ", text)
        self.assertIn("In 1 of them more than half of the prompt was reported as read from the cache", text)
        self.assertIn("  - a/m `alpha` (operator) (1, 1 over half of the prompt)", text)
        self.assertIn("- replies the measuring code could not read: 1.", text)
        self.assertIn("  - a/m `beta/fp8` (1)", text)
        self.assertIn("  - a/m `gamma`: the router's listing showed the endpoint as not available (status -5) (1)", text)
        self.assertIn("- endpoints whose variant or tier label the router changed between requests (", text)
        self.assertIn("  - a/m `alpha/fast` (operator): fp16, fp4", text)
        self.assertIn("- right tool calls that also called another tool that was offered: 1. They count as right.", text)

    def test_a_few_cached_tokens_on_a_first_request_are_told_apart_from_a_prompt_that_was_mostly_cached(self):
        few = row("alpha", price_ratio=1.0, slot=S[0], variant="fp8", **MORE)
        few["usage"] = dict(few["usage"], prompt=1000, cached=16)
        most = row("beta/fp8", price_ratio=1.0, slot=S[0], variant="fp8", **MORE)
        most["usage"] = dict(most["usage"], prompt=1000, cached=999)
        text = build(rows() + [few, most])
        self.assertIn("read from a cache: 2 of ", text)
        self.assertIn("In 1 of them more than half of the prompt was reported as read from the cache", text)
        self.assertIn("  - a/m `alpha` (operator) (1)", text)
        self.assertIn("  - a/m `beta/fp8` (1, 1 over half of the prompt)", text)
        plain = build()
        self.assertIn("- replies the measuring code could not read: 0.", plain)
        self.assertNotIn("label the router changed", plain)

    def test_a_usage_figure_that_a_later_usage_object_lowered_is_counted_and_named(self):
        """The stream reader keeps the larger figure when a later usage object of one reply states less; the reader is told how often."""
        head = "- replies in which a later usage object stated less than an earlier one (the larger figure is kept): "
        low = dict(row("beta/fp8", price_ratio=1.0, slot=S[0], variant="fp8", **MORE), usage_objects=2, usage_lowered=["completion", "charged_usd"])
        given = [dict(r, usage_objects=1, usage_lowered=[]) for r in rows()] + [low, dict(low), dict(low, tag="theta", variant="unknown", usage_lowered=["cached"])]
        text = build(given)
        self.assertIn(head + "3 of 61 requests whose row states it.", text)
        self.assertIn("  - a/m `beta/fp8`: completion, charged_usd (2)", text)
        self.assertIn("  - a/m `theta`: cached (1)", text)
        self.assertIn(head + "0 of 0 requests whose row states it; 58 requests' rows do not state it.", build())     # older rows: not stated
        self.assertIn(head + "1 of 1 requests whose row states it; 58 requests' rows do not state it.", build(rows() + [low]))

    def test_an_empty_reply_that_was_not_a_stream_is_counted_and_named(self):
        head = "- empty replies that were not a stream (HTTP 200 with one whole JSON body, or some other form): "

        def empty(tag, **more):
            return dict(row(tag, "empty", price_ratio=None, slot=S[0], **MORE), **more)
        text = build(rows() + [empty("gamma", reply_form="json"), empty("gamma", reply_form="json"), empty("eta", reply_form="other"),
                               empty("zeta/flex", reply_form="stream"), empty("zeta/flex", reply_form=None), empty("theta"),
                               dict(row("alpha", price_ratio=1.0, slot=S[0], variant="fp8", **MORE), reply_form="json")])
        self.assertIn(head + "3 of 5 empty replies whose row states the form; 1 empty reply's row does not state it.", text)
        self.assertIn("  - a/m `eta`: other (1)", text)
        self.assertIn("  - a/m `gamma`: json (2)", text)
        self.assertNotIn("  - a/m `alpha` (operator): json", text)                         # a reply that answered is not an empty one
        self.assertIn(head + "0 of 0 empty replies whose row states the form.", build())

    def test_an_answer_nobody_graded_is_not_shown_as_a_wrong_one(self):
        """Second and third trial pooled: the second graded no chat, the third did. The operator's chats of the second trial showed as
        14 wrong answers in the count of right answers."""
        given = [dict(r, correct=True) if r["slot"] in S[:6] and r["outcome"] == "answered" else r for r in rows()]
        text = build(given)
        self.assertEqual(cell(text, "alpha/fast", "Correct"), "6 of 6")
        self.assertEqual(cell(text, "gamma", "Correct"), "0 of 3")                 # three refusals: attempts that were not right
        self.assertIn("- Attempts with the right answer, where there is one: the operator's 12 of 12; all others 16 of 19.", text)
        self.assertIn("- Attempts with the right answer, by graded workload: Short chat 28 of 31 (90%).", text)
        self.assertIn("\"Correct\" counts the attempts whose answer was right, over every attempt but an answer that carries no verdict", text)
        self.assertNotIn("Both are counts over all attempts", text)

    def test_a_cost_that_rests_on_an_estimate_says_so(self):
        text = build(rows() + [row("iota", charged=None, price_ratio=None, slot=s, **MORE) for s in S])
        self.assertTrue(cell(text, "iota", "$ per good answer").split(" [")[0].endswith(" (est.)"))
        self.assertIn("estimated from the listed price", cell(text, "iota", "Cost rank"))

    def test_what_the_manifests_state_about_the_run_is_printed_and_a_missing_key_reads_as_not_stated(self):
        text = build()
        self.assertIn("- seconds waited between the turns of one session: 2.0; seconds one endpoint may use in a slot: 600 (both from the manifests).", text)
        self.assertIn("- listing entries that were left out of a slot: none.", text)
        self.assertIn("- moments at which requests to several providers failed in transport at once: none.", text)
        more = [dict(m, dropped_endpoints=[{"model": "a/m", "why": "no tag"}]) if m["slot"] == S[0] else m for m in manifests()]
        text = build(made=more)
        self.assertIn("- listing entries that were left out of a slot: 1.", text)
        self.assertIn("  - `%s` a/m: no tag" % S[0], text)
        self.assertIn("- endpoints a slot did not reach before its starting time was over (set aside; the order is drawn, so which ones is chance): "
                      "not stated in 12 slots.", text)
        # a slot in which the measuring machine's own connection broke is void, so no counted slot ever holds such a moment
        cut = [dict(m, transport_bursts=[{"at_utc": S[0] + ":03:10Z", "requests": 9, "providers": 5}]) if m["slot"] == S[0] else m for m in manifests()]
        text = build(made=cut)
        self.assertIn("- `%s`: void: the measuring machine's own connection broke (9 requests to 5 providers failed by a transport error within 2 seconds, "
                      "at %s:03:10Z)" % (S[0], S[0]), text)
        self.assertIn("- moments at which requests to several providers failed in transport at once: none.", text)
        late = [dict(m, not_reached=[{"model": "a/m", "tag": "gamma"}] if m["slot"] == S[1] else []) for m in manifests()]
        text = build(made=late)
        self.assertIn("- endpoints a slot did not reach before its starting time was over (set aside; the order is drawn, so which ones is chance): 1.", text)
        self.assertIn("  - `%s` a/m `gamma`" % S[1], text)
        self.assertNotIn("- how often an endpoint's turn came too late", text)      # these manifests do not state the order of endpoints: nothing to count against
        # An endpoint not reached is set aside, so the report says how often that fell on the operator's endpoints and how often on everyone else's.
        jobs = [["a/m", tag] for tag in LISTED]
        late = [dict(m, jobs=jobs, not_reached=[{"model": "a/m", "tag": "gamma"}, {"model": "a/m", "tag": "alpha/fast"}] if m["slot"] == S[1] else
                     [{"model": "a/m", "tag": "alpha"}] if m["slot"] == S[2] else []) for m in manifests()]
        text = build(made=late)
        self.assertIn("- how often an endpoint's turn came too late, of the times one was due to be started in the 12 slots whose manifests state the order: "
                      "the operator's endpoints 2 of 24 (8.3%); every other endpoint 1 of 72 (1.4%).", text)
        nobody = dict(PROTOCOL, operator={"name": "Nobody Ltd", "tags": []})
        text = build(made=[dict(m, operator=nobody["operator"], protocol_sha=run._sha(nobody)) for m in late], protocol=nobody)
        self.assertIn("- how often an endpoint's turn came too late, of the times one was due to be started in the 12 slots whose manifests state the order: "
                      "3 of 96 (3.1%); none of these endpoints is the operator's.", text)
        old = [{k: v for k, v in m.items() if k not in ("turn_gap", "endpoint_budget", "dropped_endpoints", "transport_bursts")} for m in manifests()]
        text = build(made=old)
        self.assertIn("- seconds waited between the turns of one session: not stated; seconds one endpoint may use in a slot: not stated (both from the "
                      "manifests).", text)
        self.assertIn("- listing entries that were left out of a slot: not stated in 12 slots.", text)
        self.assertIn("- moments at which requests to several providers failed in transport at once: not stated in 12 slots.", text)


class Load(unittest.TestCase):
    def run_main(self, *argv, get=None):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = report.main(list(argv), now="2027-01-12T00", get=get)     # the hour after the last one of the window these slots lie in
        return code, out.getvalue() + err.getvalue()

    def protocol(self, root, protocol=BASE):
        path = os.path.join(root, "protocol.json")
        with open(path, "w") as f:
            json.dump(protocol, f)
        return path

    def test_a_slot_folder_is_loaded_even_when_its_run_left_no_manifest(self):
        data = tempfile.mkdtemp()
        for name, with_manifest in (("2026-12-27T00", True), ("2026-12-27T12", False)):
            os.makedirs(os.path.join(data, name))
            with open(os.path.join(data, name, "rows.jsonl"), "w") as f:
                f.write(json.dumps(row("alpha", slot=name, **MORE)) + "\n")
            if with_manifest:
                with open(os.path.join(data, name, "manifest.json"), "w") as f:
                    json.dump(manifest(name, pilot=True), f)
        got_rows, made = report.load(report.folders(data))
        self.assertEqual(len(got_rows), 2)
        lost = next(m for m in made if m["slot"] == "2026-12-27T12")
        self.assertEqual(lost["state"], "unknown")
        self.assertIn("no manifest", lost["void"][0])
        self.assertEqual(report.folders(os.path.join(data, "2026-12-27T00")), [os.path.join(data, "2026-12-27T00")])

    def test_a_manifest_that_does_not_name_its_slot_is_named_by_its_folder(self):
        """A manifest somebody cut short must be listed with what is wrong with it, not stop the report with an error."""
        data = tempfile.mkdtemp()
        os.makedirs(os.path.join(data, "2026-12-27T00"))
        with open(os.path.join(data, "2026-12-27T00", "rows.jsonl"), "w") as f:
            f.write(json.dumps(row("alpha", slot="2026-12-27T00", **MORE)) + "\n")
        with open(os.path.join(data, "2026-12-27T00", "manifest.json"), "w") as f:
            json.dump({"pilot": True}, f)
        made = report.load(report.folders(data))[1]
        self.assertEqual([m["slot"] for m in made], ["2026-12-27T00"])
        out = os.path.join(data, "out.md")
        code, said = self.run_main("--protocol", self.protocol(data), "--data", data, "--out", out)
        self.assertEqual(code, 0, said)
        with open(out) as f:
            self.assertIn("- `2026-12-27T00`: void: its manifest has no state, so nothing says the slot finished", f.read())

    def test_main_checks_the_saved_files_reads_the_hours_log_and_writes_the_tables_twice(self):
        root = tempfile.mkdtemp()
        data = os.path.join(root, "slots")
        os.makedirs(data)
        write_slot(data)
        write_slot(data, slot="2027-01-11T09")
        with open(os.path.join(data, "hours.jsonl"), "a") as f:
            f.write(json.dumps(hour_line("2027-01-11T11")) + "\n")           # a due hour that was never run
        out = os.path.join(root, "out.md")
        code, said = self.run_main("--protocol", self.protocol(root), "--data", data, "--out", out)
        self.assertEqual(code, 0, said)
        with open(out) as f, open(os.path.join(root, "out-with-void.md")) as g:      # the same tables a second time, void slots included
            plain, whole = f.read(), g.read()
        self.assertIn("partial: 2 of 3 due hours counted", plain.splitlines()[0])
        self.assertIn("2 slots counted, 0 void, 0 left out for another reason", plain)
        self.assertIn("- `2027-01-11T05`: counted; ", plain)
        self.assertIn("- due hours with no counted slot (1): `2027-01-11T11` (the hours log says no slot started and gives no reason)", plain)
        self.assertIn("Operator: Alpha Inc.", plain)
        self.assertNotIn("includes void slots", plain.splitlines()[0])
        self.assertIn("includes void slots", whole.splitlines()[0])
        edit(os.path.join(data, "2027-01-11T09"), "rows.jsonl", lambda rows: [r.update(first_token=0.001) for r in rows if r["tag"] == "alpha"])
        self.assertEqual(self.run_main("--protocol", self.protocol(root), "--data", data, "--out", out)[0], 0)
        with open(out) as f, open(os.path.join(root, "out-with-void.md")) as g:
            plain, whole = f.read(), g.read()
        self.assertIn("- `2027-01-11T09`: left out: check of the saved files: rows: failed: rows.jsonl has the digest ", plain)
        self.assertIn("1 slot counted, 0 void, 1 left out for another reason", plain)
        self.assertIn("1 slot counted, 0 void, 1 left out for another reason", whole)     # altered rows are in no table, the diagnostic one included

    def test_main_asks_the_beacon_on_request_about_every_slot_and_every_line_of_the_hours_log(self):
        """Fourth code review (C1). The network is asked only with `--beacon`; a test gives a stand-in for it."""
        root = tempfile.mkdtemp()
        data = os.path.join(root, "slots")
        os.makedirs(data)
        write_slot(data)
        out, argv = os.path.join(root, "out.md"), ("--protocol", self.protocol(root), "--data", data, "--out", os.path.join(root, "out.md"))
        self.assertEqual(self.run_main(*argv)[0], 0)
        with open(out) as f:
            self.assertIn(UNASKED, f.read().splitlines()[0])
        with open(os.path.join(data, "hours.jsonl")) as f:
            lines = [json.loads(line) for line in f if line.strip()]
        code, said = self.run_main(*argv + ("--beacon",), get=beacon_of(lines))
        self.assertEqual(code, 0, said)
        with open(out) as f:
            text = f.read()
        self.assertNotIn("beacon was not asked", text)
        self.assertIn("- the beacon was asked: the signature of each of the ", text)
        self.assertIn("- `2027-01-11T05`: counted; ", text)
        self.assertEqual(self.run_main(*argv + ("--beacon",), get=lambda url: {"round": int(url.rsplit("/", 1)[1]), "signature": "ab" * 48})[0], 0)
        with open(out) as f:
            text = f.read()
        self.assertIn("- `2027-01-11T05`: left out: check of the saved files: beacon: failed: the beacon's signature for round ", text)
        self.assertIn("has one the beacon never gave", text)

    def test_main_refuses_a_published_report_that_names_no_operator_and_a_pilot_flag_for_slots_that_are_not_pilots(self):
        root = tempfile.mkdtemp()
        data = os.path.join(root, "slots")
        os.makedirs(data)
        silent = dict(BASE, operator=None)
        write_slot(data, protocol=silent)
        out = os.path.join(root, "out.md")
        code, said = self.run_main("--protocol", self.protocol(root, silent), "--data", data, "--out", out)
        self.assertEqual(code, 0, said)          # no slot that is not a pilot runs under a protocol that names no operator: the slot is not counted at all
        with open(out) as f:
            text = f.read()
        self.assertIn("- `2027-01-11T05`: left out: check of the saved files: protocol: failed: ", text)
        self.assertIn("no slot that is not a pilot runs under that protocol: the protocol does not name its operator", text)
        root = tempfile.mkdtemp()                # a manifest that names no operator, under a protocol that names one
        data = os.path.join(root, "slots")
        os.makedirs(data)
        write_slot(data, fix=lambda m: m.pop("operator"))
        out = os.path.join(root, "out.md")
        code, said = self.run_main("--protocol", self.protocol(root), "--data", data, "--out", out)
        self.assertEqual(code, 2)
        self.assertIn("refused: ", said)
        self.assertIn("names no operator", said)
        self.assertFalse(os.path.exists(out))
        named = tempfile.mkdtemp()
        write_slot(named)
        code, said = self.run_main("--protocol", self.protocol(named), "--data", named, "--out", os.path.join(named, "out.md"), "--minimum", "1")
        self.assertEqual(code, 2)
        self.assertIn("for a pilot report only", said)

    def test_a_pilot_report_of_a_slot_from_an_older_version_can_be_made_and_says_what_it_is(self):
        """The trial slots were made by version 3: no operator, no digest, no draw, other code. They must still load."""
        root = tempfile.mkdtemp()
        old = dict(BASE, operator=None)
        folder = write_slot(root, pilot=True, protocol=old, log=False)

        def age(m):
            for key in ("rows_sha256", "draw", "turn_gap", "endpoint_budget", "dropped_endpoints", "transport_bursts"):
                m.pop(key)
            m.update(code_sha="beef" * 16, operator=None)
        edit(folder, "manifest.json", age)
        edit(folder, "rows.jsonl", lambda rows: [r.pop("byok") for r in rows])
        out = os.path.join(root, "out.md")
        code, said = self.run_main("--protocol", self.protocol(root, old), "--data", folder, "--out", out)
        self.assertEqual(code, 0, said)
        with open(out) as f:
            self.assertIn("0 slots counted, 0 void, 1 left out for another reason", f.read())
        code, said = self.run_main("--protocol", self.protocol(root, old), "--data", folder, "--out", out, "--other-fingerprints", "--minimum", "1",
                                   "--operator-tag", "alpha")
        self.assertEqual(code, 0, said)
        with open(out) as f:
            text = f.read()
        title = text.splitlines()[0]
        for said in ("pilot: a trial, not part of any published result", "operator's endpoints marked by a tag given by hand", "ranked from 1 slot on",
                     "includes slots measured by other code, protocol or document"):
            self.assertIn(said, title)
        self.assertIn("1 slot counted", text)
        self.assertIn("rows: no digest", text)
        self.assertIn("requests: not checked: the slot was measured by other code", text)
        self.assertIn("not stated in 1 slot", text)
        self.assertEqual(order(text)[:2], ["`alpha` (operator)", "`alpha/fast` (operator)"])


if __name__ == "__main__":
    unittest.main()
