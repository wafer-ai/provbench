import copy
import datetime
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

from provbench import analyze, freeze, report, run

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RANKING = {"meta": {"as_of": "2026-12-24T23:35:44Z", "start_date": "2026-12-17", "end_date": "2026-12-18"}, "data": [
    {"date": "2026-12-17", "model_permaslug": "lab/open-big-20261214", "total_tokens": "100"},
    {"date": "2026-12-18", "model_permaslug": "lab/open-big-20261214", "total_tokens": "150"},
    {"date": "2026-12-17", "model_permaslug": "lab/closed", "total_tokens": "900"},
    {"date": "2026-12-17", "model_permaslug": "lab/open-small", "total_tokens": "40"},
    {"date": "2026-12-17", "model_permaslug": "lab/open-mid", "total_tokens": "50"},
    {"date": "2026-12-18", "model_permaslug": "lab/open-mid", "total_tokens": "60"},
    {"date": "2026-12-18", "model_permaslug": "lab/open-small", "total_tokens": "10"},
    {"date": "2026-12-18", "model_permaslug": "lab/gone", "total_tokens": "70"},
]}
MODELS = {"data": [
    {"id": "lab/open-big:batch", "canonical_slug": "lab/open-big-20261214", "is_open_weight": True, "name": "Open Big (batch)"},
    {"id": "lab/open-big", "canonical_slug": "lab/open-big-20261214", "is_open_weight": True, "name": "Open Big"},
    {"id": "lab/open-big:tee", "canonical_slug": "lab/open-big-20261214", "is_open_weight": True, "name": "Open Big (tee)"},
    {"id": "lab/closed", "canonical_slug": "lab/closed", "is_open_weight": False, "name": "Closed"},
    {"id": "lab/open-small", "canonical_slug": "lab/open-small", "is_open_weight": True, "name": "Open Small"},
    {"id": "lab/open-mid", "canonical_slug": "lab/open-mid", "is_open_weight": True, "name": "Open Mid"},
]}
DAILY = (("lab/open-big-20261214", 100), ("lab/closed", 900), ("lab/open-mid", 50), ("lab/open-small", 40))
FROZEN = ["--release-day", "2026-12-20", "--operator-name", "Alpha Labs", "--operator-tag", "alpha", "--operator-tag", "alpha-cloud",
          "--vantage", "a rented server in a made-up city", "--max-usd-per-slot", "80"]
VANTAGE = "a cloud server in the western United States (AWS us-west-2, Oregon), clock on UTC"    # where the published slots are measured from
SAVED = ["--ranking", os.path.join(HERE, "data", "freeze", "rankings-daily-2026-12-17_2026-12-23.json"),
         "--models", os.path.join(HERE, "data", "freeze", "models-2026-12-24.json")]


def week(start="2026-12-12", days=7, as_of="2026-12-19T08:00:00Z"):
    """A ranking file that names the same four models on each of `days` days from `start`, fetched at `as_of`."""
    first = datetime.date.fromisoformat(start)
    dates = [(first + datetime.timedelta(days=d)).isoformat() for d in range(days)]
    return {"meta": {"as_of": as_of, "start_date": dates[0], "end_date": dates[-1]},
            "data": [{"date": day, "model_permaslug": slug, "total_tokens": str(tokens)} for day in dates for slug, tokens in DAILY]}


def frozen_without(flag):
    """The flags of a frozen protocol with every use of one flag, and its value, taken out."""
    out, skip = [], False
    for word in FROZEN:
        if skip or word == flag:
            skip = not skip
            continue
        out.append(word)
    return out


def with_value(flag, value):
    """The flags of a frozen protocol with the first value of one flag replaced."""
    out = list(FROZEN)
    out[out.index(flag) + 1] = value
    return out


class Freeze(unittest.TestCase):
    def test_models_are_the_open_weight_ones_with_the_most_tokens_over_the_window_in_order(self):
        got = freeze.models(RANKING, MODELS, top=2)
        self.assertEqual([(m["id"], m["rank"], m["tokens"]) for m in got["models"]], [("lab/open-big", 1, 250), ("lab/open-mid", 2, 110)])
        self.assertEqual(got["models"][0]["permaslug"], "lab/open-big-20261214")

    def test_a_model_is_its_plain_listing_never_one_of_its_special_variants(self):
        got = freeze.models(RANKING, MODELS, top=2)
        self.assertEqual(got["models"][0]["id"], "lab/open-big")
        self.assertEqual(got["models"][0]["name"], "Open Big")

    def test_what_was_left_out_and_why_is_written_down(self):
        got = freeze.models(RANKING, MODELS, top=2)
        self.assertEqual([(x["permaslug"], x["tokens"], x["why"]) for x in got["left_out"]],
                         [("lab/closed", 900, "not open-weight"), ("lab/gone", 70, "not in the router's model list"),
                          ("lab/open-small", 50, "below the top 2")])

    def test_tokens_routed_to_a_special_listing_count_for_the_model(self):
        ranking = {"meta": {}, "data": [
            {"date": "d1", "model_permaslug": "lab/open-small:free", "total_tokens": "500"},
            {"date": "d1", "model_permaslug": "lab/open-small", "total_tokens": "40"},
            {"date": "d1", "model_permaslug": "lab/open-mid", "total_tokens": "60"},
            {"date": "d1", "model_permaslug": "other", "total_tokens": "99999"}]}
        got = freeze.models(ranking, MODELS, top=1)
        self.assertEqual([(m["id"], m["tokens"]) for m in got["models"]], [("lab/open-small", 540)])
        self.assertNotIn("other", [x["permaslug"] for x in got["left_out"]])

    def test_a_model_that_the_published_ranking_cannot_tell_from_the_last_place_is_measured_too(self):
        # the ranking names only the largest models of each day; on a day a model is not named it may have had anything
        # up to that day's smallest named amount
        ranking = {"meta": {}, "data": [
            {"date": "d1", "model_permaslug": "lab/open-big-20261214", "total_tokens": "1000"},
            {"date": "d1", "model_permaslug": "lab/open-mid", "total_tokens": "100"},
            {"date": "d1", "model_permaslug": "lab/closed", "total_tokens": "90"},
            {"date": "d2", "model_permaslug": "lab/open-big-20261214", "total_tokens": "1000"},
            {"date": "d2", "model_permaslug": "lab/open-small", "total_tokens": "80"},
            {"date": "d2", "model_permaslug": "lab/closed", "total_tokens": "30"}]}
        got = freeze.models(ranking, MODELS, top=2)
        # open-mid: 100 seen, at most 130; open-small: 80 seen, at most 170: either could be second
        self.assertEqual([(m["id"], m["tokens"], m["tokens_at_most"]) for m in got["models"]],
                         [("lab/open-big", 2000, 2240), ("lab/open-mid", 100, 130), ("lab/open-small", 80, 170)])
        # open-big has three listings: on each day the two not named may each have been just under the smallest named
        self.assertEqual(got["models"][2]["why"][:36], "cannot be told apart from place 2 by")
        self.assertEqual(got["undecided"], 1)
        clear = freeze.models(ranking, MODELS, top=1)
        self.assertEqual(([m["id"] for m in clear["models"]], clear["undecided"]), (["lab/open-big"], 0))

    def test_a_ranking_that_cannot_rule_out_a_model_it_never_names_is_refused(self):
        ranking = {"meta": {}, "data": [
            {"date": "d1", "model_permaslug": "lab/open-big-20261214", "total_tokens": "100"},
            {"date": "d1", "model_permaslug": "lab/closed", "total_tokens": "90"},
            {"date": "d2", "model_permaslug": "lab/closed", "total_tokens": "95"},
            {"date": "d2", "model_permaslug": "lab/open-mid", "total_tokens": "94"}]}
        with self.assertRaises(ValueError):
            freeze.models(ranking, MODELS, top=2)   # open-small is never named, and could have had up to 90 + 94

    def test_the_source_is_cited_with_its_own_date(self):
        got = freeze.models(RANKING, MODELS, top=2)
        self.assertEqual(got["source"], "Source: OpenRouter (openrouter.ai/rankings), as of 2026-12-24T23:35:44Z")
        self.assertEqual(got["window"], ["2026-12-17", "2026-12-18"])

    def test_the_ranking_window_is_fixed_by_the_day_the_protocol_is_released_and_is_never_picked(self):
        self.assertEqual(freeze.window_for("2026-12-25"), ["2026-12-17", "2026-12-23"])      # the seven full days that end two days before
        self.assertEqual(freeze.window_for("2027-03-01"), ["2027-02-21", "2027-02-27"])

    def test_the_first_hour_is_midnight_utc_on_the_first_monday_at_least_14_days_after_the_release_day(self):
        """Before, the first day of the measurement was typed on the command line, and choosing it chose the model list."""
        self.assertEqual(freeze.NOTICE_DAYS, 14)
        self.assertEqual(freeze.first_hour("2026-12-25"), "2027-01-11T00")     # a Friday: 14 days later is Friday 8 January, the Monday after is the 11th
        self.assertEqual(freeze.first_hour("2026-12-28"), "2027-01-11T00")     # a Monday: exactly 14 days later is a Monday
        self.assertEqual(freeze.first_hour("2026-12-29"), "2027-01-18T00")     # a Tuesday: 14 days later is a Tuesday, so the Monday after
        self.assertEqual(freeze.first_hour("2026-12-27"), "2027-01-11T00")     # a Sunday: 14 days later is a Sunday, so the next day
        day = datetime.date(2026, 12, 1)
        for d in range(60):
            released = day + datetime.timedelta(days=d)
            first = datetime.datetime.strptime(freeze.first_hour(released.isoformat()), "%Y-%m-%dT%H")
            self.assertEqual((first.weekday(), first.hour), (0, 0), released)
            self.assertIn((first.date() - released).days, range(14, 21), released)

    def write(self, flags, ranking=None, models=MODELS, top=2):
        """Runs the freeze on a ranking and a model list. Returns the protocol it wrote and what it printed; raises
        SystemExit, as the command does, when it refuses."""
        folder = tempfile.mkdtemp()
        for name, value in (("ranking.json", week() if ranking is None else ranking), ("models.json", models)):
            with open(os.path.join(folder, name), "w") as f:
                json.dump(value, f)
        out, said = os.path.join(folder, "protocol.json"), io.StringIO()
        with mock.patch.object(freeze, "TOP", top), redirect_stdout(said), redirect_stderr(said):
            try:
                freeze.main(["--ranking", os.path.join(folder, "ranking.json"), "--models", os.path.join(folder, "models.json"), "--out", out] + list(flags))
            except SystemExit:
                self.assertFalse(os.path.exists(out), "a refused freeze wrote a protocol")
                raise SystemExit(said.getvalue())
        with open(out) as f:
            return json.load(f), said.getvalue()

    def refused(self, why, flags, **more):
        with self.assertRaises(SystemExit, msg=(why, flags)) as caught:
            self.write(flags, **more)
        self.assertIn(why, str(caught.exception))

    def test_the_size_of_the_list_and_the_length_of_the_measurement_are_constants_and_cannot_be_typed(self):
        """Before, ten models and fourteen days were the defaults of --top and --days, and --first-day was free."""
        self.assertEqual((freeze.TOP, freeze.DAYS, freeze.DRAW_OF), (10, 14, 12))
        for flag, value in (("--top", "2"), ("--days", "3"), ("--first-day", "2026-12-20"), ("--slots-may-be-missing", "1"), ("--hours", "24"),
                            ("--draw-of", "2"), ("--operator", "Alpha Labs")):
            self.refused(flag, [flag, value])
        p, _ = self.write([], top=freeze.TOP)
        self.assertIn("the 10 open-weight models", p["model_rule"])

    def test_a_frozen_protocol_states_its_operator_and_tags_its_vantage_its_spending_limit_and_its_window_of_hours(self):
        p, said = self.write(FROZEN)
        self.assertEqual((p["version"], p["status"], p["release_day"]), (5, "frozen", "2026-12-20"))
        self.assertEqual(p["operator"], {"name": "Alpha Labs", "tags": ["alpha", "alpha-cloud"]})
        self.assertEqual((p["vantage"], p["max_usd_per_slot"]), ("a rented server in a made-up city", 80.0))
        self.assertEqual(p["ranking_window"], ["2026-12-12", "2026-12-18"])
        self.assertEqual(p["window"], {"first_hour": "2027-01-04T00", "hours": 14 * 24})    # 20 December is a Sunday; 14 days later is Sunday 3 January
        self.assertEqual((p["draw_of"], p["start_within_seconds"]), (12, run.START_WITHIN))
        self.assertEqual((p["turn_gap"], p["endpoint_hangs"], p["endpoint_budget"]), (run.TURN_GAP, run.ENDPOINT_HANGS, run.ENDPOINT_BUDGET))
        self.assertEqual((p["turn_gap"], p["endpoint_hangs"], p["endpoint_budget"], p["parallel"]), (2.0, 3, 1500.0, 48))
        self.assertEqual((p["endpoint_start_by"], run.start_by(p)), (1680, 1680))            # 3,600 - (1,500 + 300) - 120: derived, not typed
        self.assertIn("%d seconds of margin" % run.MARGIN, p["endpoint_start_rule"])
        self.assertEqual(p["limits"], {"connect": 15, "idle": 90, "deadline": 300})
        # The fourth method review: the rules that turn rows into ranks lived in the analysis code alone, where they could be changed once
        # results were in, and "minimum_attempts" was read by no code. The freeze writes the rules and the analysis code's fingerprint.
        self.assertNotIn("minimum_attempts", p)
        self.assertEqual(p["scoring"], analyze.scoring())
        self.assertEqual(p["analysis_code"], report.analysis_sha())
        self.assertEqual([m["id"] for m in p["models"]], ["lab/open-big", "lab/open-mid"])
        for gone in ("schedule", "schedule_rule", "slots_may_be_missing"):
            self.assertNotIn(gone, p)
        for rule in ("ranking_window_rule", "window_rule", "hours_rule", "endpoint_time_rule", "salt_rule", "model_rule", "endpoint_rule"):
            self.assertIsInstance(p[rule], str, rule)
        self.assertIn("first Monday at least 14 days after", p["window_rule"])
        self.assertIn("frozen", said)
        self.assertIsNone(run.unfrozen(p))                                                  # the runner starts slots under it

    def test_a_protocol_cannot_be_frozen_with_its_operator_its_tags_its_vantage_or_its_spending_limit_left_out_or_blank(self):
        for flag in ("--operator-name", "--operator-tag", "--vantage", "--max-usd-per-slot"):
            self.refused(flag, frozen_without(flag))
        for flag, value in (("--operator-name", " "), ("--operator-tag", ""), ("--operator-tag", "alpha beta"), ("--vantage", "  "),
                            ("--max-usd-per-slot", "0"), ("--max-usd-per-slot", "-5"), ("--max-usd-per-slot", "nan"), ("--max-usd-per-slot", "inf")):
            self.refused(flag, with_value(flag, value))

    def test_a_protocol_with_no_release_day_is_a_draft_and_no_slot_runs_under_it(self):
        draft, said = self.write([])
        self.assertEqual((draft["version"], draft["status"], draft["release_day"], draft["window"], draft["operator"], draft["max_usd_per_slot"], draft["vantage"]),
                         (5, "draft", None, None, None, None, None))
        self.assertIn("draft", said)
        self.assertIn("not frozen", run.unfrozen(draft))
        noted, _ = self.write(frozen_without("--release-day"))
        self.assertEqual((noted["status"], noted["window"], noted["operator"]["tags"]), ("draft", None, ["alpha", "alpha-cloud"]))

    def test_a_ranking_window_other_than_the_rules_cannot_be_frozen(self):
        self.refused("2026-12-13 to 2026-12-19", with_value("--release-day", "2026-12-21"))
        self.refused("2026-12-11 to 2026-12-17", with_value("--release-day", "2026-12-19"))
        self.refused("--release-day", with_value("--release-day", "next week"))

    def test_the_ranking_must_have_been_fetched_after_its_last_day_and_no_earlier_than_the_day_before_the_release(self):
        """The release day follows from the ranking file: its window ends two days before, and its own date of fetching
        is the release day or the day before. An old ranking cannot be frozen under a later day, nor a later day's
        ranking under an earlier one."""
        for as_of in ("2026-12-19T00:00:00Z", "2026-12-19T23:59:59Z", "2026-12-20T00:00:01Z", "2026-12-20T23:59:59.999Z"):
            self.assertEqual(self.write(FROZEN, ranking=week(as_of=as_of))[0]["status"], "frozen", as_of)
        for as_of in ("2026-12-18T23:59:59Z", "2026-12-21T00:00:00Z", "2027-01-03T12:00:00Z", None, "yesterday"):
            self.refused("fetched", FROZEN, ranking=week(as_of=as_of))
        self.assertEqual(self.write([], ranking=week(as_of="2027-01-03T12:00:00Z"))[0]["status"], "draft")    # a draft may be made later
        self.refused("fetched", [], ranking=week(as_of="2026-12-18T12:00:00Z"))                               # but not from a day still running

    def test_the_rows_of_the_ranking_are_checked_against_the_window_it_states(self):
        """Before, the window was read from the file's own header and the dates of the rows were never looked at."""
        self.assertIsNone(freeze.uncovered(week()))
        outside = week()
        outside["data"].append({"date": "2026-12-19", "model_permaslug": "lab/open-small", "total_tokens": "999999"})
        early = week()
        early["data"].append({"date": "2026-12-11", "model_permaslug": "lab/open-small", "total_tokens": "999999"})
        gap = week()
        gap["data"] = [row for row in gap["data"] if row["date"] != "2026-12-15"]
        twice = week()
        twice["data"].append(dict(twice["data"][2]))
        undated = week()
        undated["data"][0] = {k: v for k, v in undated["data"][0].items() if k != "date"}
        for why, ranking in (("2026-12-19", outside), ("2026-12-11", early), ("2026-12-15", gap), ("twice", twice), ("date", undated),
                             ("window", dict(week(), meta={"as_of": "2026-12-19T08:00:00Z"})),
                             ("window", dict(week(), meta={"as_of": "2026-12-19T08:00:00Z", "start_date": "2026-12-18", "end_date": "2026-12-12"})),
                             ("window", dict(week(), meta={"as_of": "2026-12-19T08:00:00Z", "start_date": "12 Dec", "end_date": "18 Dec"}))):
            self.assertIn(why, freeze.uncovered(ranking), why)
            self.refused(why, FROZEN, ranking=ranking)
            self.refused(why, [], ranking=ranking)                                          # nor does a draft come from such a file
        short = week(start="2026-12-14", days=5)
        self.assertIsNone(freeze.uncovered(short))                                          # it covers what it states
        self.refused("2026-12-12 to 2026-12-18", FROZEN, ranking=short)                     # and what it states is not the rule's window

    def test_every_model_left_out_is_listed_however_many(self):
        many = week()
        many["data"] += [{"date": "2026-12-17", "model_permaslug": "closed/m%d" % i, "total_tokens": 10 + i} for i in range(60)]
        p, _ = self.write([], ranking=many)
        self.assertGreaterEqual(len(p["left_out"]), 60)
        self.assertIn("cannot be measured", p["model_rule"])

    def test_the_protocol_in_this_repository_is_what_the_freeze_writes_from_the_saved_inputs(self):
        """Anyone can make `protocol.json` again from `data/freeze/`: it is a draft of version 4, its operator and
        window not yet stated, and nothing in it was typed by hand but where it is measured from."""
        out = os.path.join(tempfile.mkdtemp(), "protocol.json")
        with redirect_stdout(io.StringIO()):
            freeze.main(SAVED + ["--vantage", VANTAGE, "--out", out])
        with open(out, "rb") as f, open(os.path.join(HERE, "protocol.json"), "rb") as g:
            made, kept = f.read(), g.read()
        self.assertEqual(made, kept)
        p = json.loads(kept)
        self.assertEqual((p["version"], p["status"], p["operator"], p["window"], p["release_day"], p["max_usd_per_slot"]), (5, "draft", None, None, None, None))
        self.assertEqual((p["ranking_window"], len(p["models"]), p["undecided"]), (["2026-12-17", "2026-12-23"], 12, 2))
        self.assertEqual((p["draw_of"], p["turn_gap"], p["endpoint_hangs"], p["endpoint_budget"], p["parallel"]), (12, 2.0, 3, 1500.0, 48))
        self.assertEqual((p["endpoint_start_by"], run.start_by(p)), (1680, 1680))

    def test_the_pool_is_the_smallest_that_is_sure_to_start_every_endpoint_of_the_third_trial_in_time_and_is_not_above_64(self):
        """Whatever the order, the last endpoint of a slot is started no later than all the work divided by the
        workers, because no worker is idle before that. A slot that takes its whole 120 s to start has
        1,680 - 120 = 1,560 s in which to start endpoints.
        The third trial's 372 endpoints, sent this version's requests at the speeds they showed, are 39,801 s of work
        (long answer 2.25 times the tokens of their chat, ledger 4,000 tokens): 829 s in a pool of 48, about half the
        time there is. Were every long answer to run to its 8,000 tokens and every ledger to its 12,000, the work is
        69,671 s: 1,451 s in a pool of 48, still in time; 1,742 s in a pool of 40, not in time. So 48, of the sizes
        that are a multiple of 8. A larger pool puts more requests in flight at once from one machine, which nothing
        measured so far covers; the trials ran 16."""
        with open(os.path.join(HERE, "protocol.json")) as f:
            p = json.load(f)
        room = run.start_by(p) - run.START_WITHIN
        self.assertEqual((room, p["parallel"], freeze.PARALLEL), (1560, 48, 48))
        self.assertLess(39801 / freeze.PARALLEL, 0.55 * room)
        self.assertLess(69671 / freeze.PARALLEL, room)
        self.assertGreater(69671 / (freeze.PARALLEL - 8), room)
        self.assertLessEqual(freeze.PARALLEL, 64)

    def test_the_saved_inputs_freeze_under_the_one_release_day_they_allow(self):
        out = os.path.join(tempfile.mkdtemp(), "protocol.json")
        with redirect_stdout(io.StringIO()):
            freeze.main(SAVED + with_value("--release-day", "2026-12-25") + ["--out", out])
        with open(out) as f:
            p = json.load(f)
        self.assertEqual((p["status"], p["window"]), ("frozen", {"first_hour": "2027-01-11T00", "hours": 336}))
        self.assertIsNone(run.unfrozen(p))
        for day in ("2026-12-24", "2026-12-26"):
            with self.assertRaises(SystemExit), redirect_stderr(io.StringIO()):
                freeze.main(SAVED + with_value("--release-day", day) + ["--out", out])

    def test_a_model_list_is_never_changed_by_the_flags_that_freeze_it(self):
        draft, _ = self.write([])
        frozen, _ = self.write(FROZEN)
        same = ("models", "left_out", "undecided", "ranking_window", "source", "model_rule")
        self.assertEqual({k: draft[k] for k in same}, {k: copy.deepcopy(frozen[k]) for k in same})


if __name__ == "__main__":
    unittest.main()
