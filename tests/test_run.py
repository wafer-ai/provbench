import copy
import datetime
import hashlib
import io
import json
import os
import shutil
import tempfile
import threading
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

from provbench import run, universe, verify, workloads
from tests import answers

LISTING = {"data": {"id": "a/m", "endpoints": [
    {"provider_name": "Alpha", "tag": "alpha", "quantization": "fp8", "status": 0,
     "pricing": {"prompt": "0.000001", "completion": "0.000002", "input_cache_read": "0.0000001"},
     "supported_parameters": ["tools", "tool_choice", "structured_outputs", "response_format"]},
    {"provider_name": "Alpha", "tag": "alpha/turbo", "quantization": "fp4", "status": 0,
     "pricing": {"prompt": "0.000002", "completion": "0.000004"}, "supported_parameters": ["tools", "structured_outputs"]},
    {"provider_name": "Beta", "tag": "beta", "quantization": "unknown", "status": 0,
     "pricing": {"prompt": "0.0000005", "completion": "0.000001"}, "supported_parameters": []},
]}}
# the same three endpoints and two more, of two more providers
WIDE = {"data": {"id": "a/m", "endpoints": LISTING["data"]["endpoints"] + [
    {"provider_name": name, "tag": tag, "quantization": "fp8", "status": 0, "pricing": {"prompt": "0.000001", "completion": "0.000002"},
     "supported_parameters": ["tools", "structured_outputs"]} for name, tag in (("Tau", "t"), ("Chi", "x"))]}}
PROVIDERS = {"alpha": "Alpha", "alpha/turbo": "Alpha", "beta": "Beta", "t": "Tau", "x": "Chi"}
# a frozen protocol as the freeze writes one: released on a day, with the window that day gives and the draw of one hour in twelve.
# The stand-in salt "m" draws a number 12 divides, so its hour is a slot; "k" draws one it does not.
PROTOCOL = {"version": 4, "status": "frozen", "router": "http://router.test/api/v1", "models": [{"id": "a/m"}], "parallel": 2,
            "operator": {"name": "Alpha Labs", "tags": ["alpha"]}, "release_day": "2026-12-07", "window": {"first_hour": "2026-12-21T00", "hours": 336}, "draw_of": 12,
            "vantage": "a test bench in a made-up place", "max_usd_per_slot": 50.0, "limits": {"connect": 1, "idle": 1, "deadline": 2}}
SLOT = "2026-12-25T01"
HOUR = 1798160400  # 2026-12-25T01:00:00Z
SALT = {"value": "m", "round": 7, "signature": "sig", "source": "test beacon"}
answers.SALTS += (SALT["value"],)                                   # the stand-in endpoints look their right answers up by salt: this one is added to those they know
IDLE = dict(SALT, value="k")                                        # a salt under which the hour is not a slot
# the same protocol released a week later, so that its window opens three days after SLOT, and released two weeks earlier, so that it ended four days before
LATER = dict(PROTOCOL, release_day="2026-12-14", window={"first_hour": "2026-12-28T00", "hours": 336})
EARLIER = dict(PROTOCOL, release_day="2026-11-23", window={"first_hour": "2026-12-07T00", "hours": 336})
PER_ENDPOINT = sum(len(workloads.build(n, 0, "s", "t", model="a/m", salt=SALT["value"])) * workloads.REPEATS[n] for n in workloads.NAMES)
NEEDY = [n for n in workloads.NAMES if workloads.needs(n)]          # the workloads an endpoint that lists no feature is not sent
PLAIN = [n for n in workloads.NAMES if workloads.needs(n) is None]
with open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "protocol.json")) as _f:
    REAL = json.load(_f)                                            # the protocol in this repository: a real slot runs under its limits


def turns_of(tag, name, repeat=0):
    return workloads.build(name, repeat, SLOT, tag, model="a/m", salt=SALT["value"])


def cells_of(tag, names=None):
    """The turns of every repeat of every workload an endpoint is sent, in the order they are sent."""
    return [turns_of(tag, n, rep) for n in (names or workloads.NAMES) for rep in range(workloads.REPEATS[n])]


def stamp(seconds):
    return datetime.datetime.fromtimestamp(seconds, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def sse(obj):
    return "data: " + (obj if isinstance(obj, str) else json.dumps(obj))


def reply(body, served="Alpha", cost=0.001, tier=None):
    """What a healthy endpoint streams back for a request: the right answer for each kind of request, under the id the
    router gives every reply, which carries the router's clock in whole seconds."""
    delta = answers.delta(body)
    usage = {"prompt_tokens": 1000, "completion_tokens": 100, "cost": cost, "prompt_tokens_details": {"cached_tokens": 0}}
    first = {"id": "gen-%d-Ab3dEf" % int(run._seconds(run._utc_ms())), "provider": served, "choices": [{"delta": delta}]}
    if tier:
        first["service_tier"] = tier
    return [(0.2, sse(first)), (0.9, sse({"choices": [{"delta": {"content": " "}}]})),
            (1.0, sse({"choices": [{"delta": {}, "finish_reason": "stop"}], "usage": usage})), (1.0, sse("[DONE]"))]


def came(status, lines=(), failure=None, error_body=None, retry_after=None):
    """What the client hands back for one request."""
    return {"status": status, "failure": failure, "lines": list(lines), "connected": None if failure == "connect" else 0.05,
            "error_body": error_body, "retry_after": retry_after}


def plain(url, key, body, connect=None, idle=None, deadline=None):
    """An endpoint that streams the same words to every request: enough for a slot to run, whatever the model or the salt."""
    usage = {"prompt_tokens": 1000, "completion_tokens": 100, "cost": 0.001}
    return came(200, [(0.2, sse({"provider": "Alpha", "choices": [{"delta": {"content": "word " * 250}}]})),
                      (1.0, sse({"choices": [{"delta": {}, "finish_reason": "stop"}], "usage": usage})), (1.0, sse("[DONE]"))])


class Fake:
    def __init__(self, refuse=(), served=None, cost=0.001, tiers=None):
        self.calls, self.lock, self.refuse, self.served, self.cost, self.tiers = [], threading.Lock(), refuse, served or {}, cost, tiers or {}

    def __call__(self, url, key, body, connect=None, idle=None, deadline=None):
        tag = body["provider"]["only"][0]
        with self.lock:
            self.calls.append({"url": url, "key": key, "body": body, "tag": tag})
        if tag in self.refuse:
            return came(429, retry_after="3", error_body=json.dumps(
                {"error": {"code": 429, "message": "rate limited upstream", "metadata": {"provider_name": "Alpha"}}}))
        return came(200, reply(body, self.served.get(tag, PROVIDERS[tag]), self.cost, self.tiers.get(tag)))


class Plan(unittest.TestCase):
    def test_the_plan_lists_every_endpoint_and_request_and_marks_what_an_endpoint_does_not_offer(self):
        plan = run.plan(PROTOCOL, {"a/m": LISTING}, SLOT, SALT["value"])
        model = plan["models"][0]
        self.assertEqual([e["tag"] for e in model["endpoints"]], [r["tag"] for r in universe.order(universe.endpoints(LISTING), "%s|%s|a/m" % (SALT["value"], SLOT))])
        self.assertEqual(sorted(e["tag"] for e in model["endpoints"]), ["alpha", "alpha/turbo", "beta"])
        not_offered = sorted((c["tag"], c["workload"]) for c in model["cells"] if c["skip"])
        self.assertEqual(not_offered, sorted([("beta", name) for name in NEEDY for _ in range(workloads.REPEATS[name])]))
        self.assertTrue(all(c["skip"] == "not offered" for c in model["cells"] if c["skip"]))
        self.assertEqual(plan["requests"], 2 * PER_ENDPOINT + sum(len(turns) for turns in cells_of("beta", PLAIN)))
        self.assertGreater(plan["upper_usd"], plan["likely_usd"])
        self.assertGreater(plan["likely_usd"], 0)

    def test_the_jobs_of_a_slot_are_every_endpoint_of_every_model_in_one_order_drawn_from_the_salt(self):
        protocol = dict(PROTOCOL, models=[{"id": "a/m"}, {"id": "b/m"}])
        listings = {"a/m": LISTING, "b/m": LISTING}
        jobs = [tuple(j) for j in run.plan(protocol, listings, SLOT, SALT["value"])["jobs"]]
        self.assertEqual(sorted(jobs), sorted((m, t) for m in ("a/m", "b/m") for t in ("alpha", "alpha/turbo", "beta")))
        # how a reader rebuilds it: the models, each named once per endpoint, are shuffled by the salt and the slot; each
        # place then takes the next endpoint of its model, in that model's own drawn order
        places = universe.order(["a/m"] * 3 + ["b/m"] * 3, SALT["value"] + "|" + SLOT)
        own = {m: [r["tag"] for r in universe.order(universe.endpoints(LISTING), "%s|%s|%s" % (SALT["value"], SLOT, m))] for m in ("a/m", "b/m")}
        self.assertEqual(jobs, [(m, own[m].pop(0)) for m in places])
        self.assertEqual(jobs, [tuple(j) for j in run.plan(protocol, listings, SLOT, SALT["value"])["jobs"]])
        orders = {tuple(tuple(j) for j in run.plan(protocol, listings, SLOT, "salt-%d" % i)["jobs"]) for i in range(30)}
        self.assertGreater(len(orders), 20)
        self.assertEqual({o[0][0] for o in orders}, {"a/m", "b/m"})   # no model always goes first

    def test_a_listed_endpoint_that_cannot_be_measured_is_in_the_plan_as_dropped_with_the_reason(self):
        listing = copy.deepcopy(LISTING)
        listing["data"]["endpoints"].append({"provider_name": "Gamma", "pricing": {"prompt": "0.000001", "completion": "0.000002"}})
        plan = run.plan(PROTOCOL, {"a/m": listing}, SLOT, SALT["value"])
        self.assertEqual(sorted(e["tag"] for e in plan["models"][0]["endpoints"]), ["alpha", "alpha/turbo", "beta"])
        self.assertEqual([sorted(d) for d in plan["dropped"]], [["model", "why"]])
        self.assertEqual(plan["dropped"][0]["model"], "a/m")
        self.assertIn("no tag", plan["dropped"][0]["why"])
        self.assertIn("Gamma", plan["dropped"][0]["why"])
        self.assertEqual(run.plan(PROTOCOL, {"a/m": LISTING}, SLOT, SALT["value"])["dropped"], [])


class Attempt(unittest.TestCase):
    def setUp(self):
        self.rows = universe.endpoints(LISTING)

    def down(self, tag, status):
        """The endpoints as listed, with one of them shown by the listing with another status."""
        listing = copy.deepcopy(LISTING)
        next(e for e in listing["data"]["endpoints"] if e["tag"] == tag)["status"] = status
        return universe.endpoints(listing)

    def one(self, tag, workload="tool_call", fake=None, rows=None):
        rows = rows or self.rows
        turn = workloads.build(workload, 0, "s1", tag, model="a/m", salt=SALT["value"])[0]
        return run.attempt(PROTOCOL, "a/m", next(r for r in rows if r["tag"] == tag), rows, workload, 0, 0, turn, "s1", fake or Fake(), "sk-secret", SALT["value"])

    def refusal(self, status, body=None, failure=None):
        text = json.dumps(body) if isinstance(body, dict) else body
        return lambda *a, **k: came(status, failure=failure, error_body=text)

    def streams(self, lines):
        return lambda *a, **k: came(200, lines)

    def test_an_attempt_becomes_one_row_with_everything_the_analysis_needs(self):
        fake = Fake()
        row = self.one("alpha/turbo", fake=fake)
        self.assertEqual((row["slot"], row["model"], row["tag"], row["provider"], row["variant"]), ("s1", "a/m", "alpha/turbo", "Alpha", "fp4"))
        self.assertEqual((row["workload"], row["repeat"], row["turn"], row["label"]), ("tool_call", 0, 0, "tool_call"))
        self.assertEqual((row["outcome"], row["correct"], row["status"]), ("answered", True, 200))
        self.assertEqual((row["first_answer"], row["last_token"], row["charged_usd"]), (0.2, 0.9, 0.001))
        self.assertEqual(row["price"], {"input": 2.0, "cached": 2.0, "output": 4.0})
        self.assertEqual(row["served_elsewhere"], False)
        self.assertEqual(row["price_ratio"], round(0.001 / ((1000 * 2.0 + 100 * 4.0) / 1e6), 4))
        self.assertNotIn("sk-secret", json.dumps(row))
        sent = fake.calls[0]
        self.assertEqual(sent["url"], "http://router.test/api/v1/chat/completions")
        self.assertEqual(sent["body"]["provider"], {"only": ["alpha/turbo"], "allow_fallbacks": False})
        self.one("alpha", fake=fake)
        self.assertEqual(fake.calls[1]["body"]["provider"], {"only": ["alpha"], "ignore": ["alpha/turbo"], "allow_fallbacks": False})
        self.assertEqual(self.one("alpha")["usage"]["prompt"], 1000)

    def test_the_request_fingerprint_is_the_same_for_every_endpoint_of_a_cell_and_differs_between_cells(self):
        a, b = self.one("alpha"), self.one("alpha/turbo")
        self.assertEqual(a["request_sha"], b["request_sha"])
        self.assertNotEqual(a["request_sha"], self.one("alpha", "chat_short")["request_sha"])
        self.assertEqual(len(a["request_sha"]), 64)

    def test_a_refusal_is_a_row_too_and_keeps_what_the_router_said_about_who_refused(self):
        row = self.one("alpha", fake=Fake(refuse=("alpha",)))
        self.assertEqual((row["outcome"], row["status"], row["correct"]), ("rate_limited", 429, False))
        self.assertEqual(row["refused_by"], "Alpha")
        self.assertIn("rate limited upstream", row["error_body"])

    def test_a_request_the_paying_accounts_own_settings_block_is_not_the_endpoints_failure(self):
        blocked = {"error": {"code": 404, "message": "0 endpoints out of 1 requested are available", "metadata": {
            "ineligibility_reasons": [{"reason": "paid-model-training-violation-by-account", "endpoint_count": 1}],
            "failed_routing_step": "Filter by Guardrails"}}}
        row = self.one("alpha", fake=self.refusal(404, blocked))
        self.assertEqual(row["outcome"], "account_policy")
        self.assertEqual(row["detail"], "paid-model-training-violation-by-account")

    def test_a_request_made_while_the_measuring_machine_was_suspended_is_not_the_endpoints_result(self):
        wall, mono = iter([1000.0, 2990.0]), iter([50.0, 62.0])
        with mock.patch.object(run, "_wall", lambda: next(wall)), mock.patch.object(run, "_mono", lambda: next(mono)):
            row = self.one("alpha")
        self.assertEqual(row["outcome"], "client_suspended")
        self.assertAlmostEqual(row["clock_gap"], 1978.0)
        self.assertIsNone(row["correct"])
        row = self.one("alpha")
        self.assertEqual(row["outcome"], "answered")
        self.assertLess(abs(row["clock_gap"]), 1.0)

    def test_a_row_says_how_long_its_request_took_and_what_the_listing_said_of_its_endpoint(self):
        wall, mono = iter([1000.0, 1012.5]), iter([50.0, 62.5])
        with mock.patch.object(run, "_wall", lambda: next(wall)), mock.patch.object(run, "_mono", lambda: next(mono)):
            row = self.one("alpha")
        self.assertEqual((row["elapsed"], row["clock_gap"], row["router_status"]), (12.5, 0.0, 0))
        self.assertEqual(self.one("beta", "chat_short", rows=self.down("beta", -5))["router_status"], -5)

        def broken(*a, **k):
            raise ValueError("boom")
        self.assertIsNone(self.one("alpha", fake=broken)["elapsed"])

    def test_a_long_refusal_is_kept_whole_enough_to_read_its_reason(self):
        body = {"error": {"code": 404, "message": "x" * 2500, "metadata": {"ineligibility_reasons": [{"reason": "paid-model-training-violation-by-account"}]}}}
        row = self.one("alpha", fake=self.refusal(404, body))
        self.assertEqual(row["outcome"], "account_policy")
        self.assertIn("ineligibility_reasons", row["error_body"])

    def test_a_reply_from_another_tier_than_the_listed_one_is_flagged_and_the_plain_tier_goes_by_several_names(self):
        self.assertEqual(self.one("beta", "chat_short", Fake())["tier_differs"], False)
        self.assertEqual(self.one("beta", "chat_short", Fake(tiers={"beta": "default"}))["tier_differs"], False)
        self.assertEqual(self.one("beta", "chat_short", Fake(tiers={"beta": "standard"}))["tier_differs"], False)
        self.assertEqual(self.one("beta", "chat_short", Fake(tiers={"beta": "flex"}))["tier_differs"], True)

    def test_only_the_routers_own_structured_refusal_of_the_paying_account_is_the_accounts_and_a_bare_page_is_the_endpoints(self):
        for status, message in ((401, "No auth credentials found"), (402, "Insufficient credits"), (403, "Key limit exceeded")):
            row = self.one("alpha", fake=self.refusal(status, {"error": {"code": status, "message": message}}))
            self.assertEqual((row["outcome"], row["correct"]), ("account_refused", None), status)
            for page in ("<html><body><h1>%d Forbidden</h1></body></html>" % status, "", None, "[]", '{"detail": "Forbidden"}', '{"error": "Forbidden"}'):
                row = self.one("alpha", fake=self.refusal(status, page))
                self.assertEqual((row["outcome"], row["correct"]), ("rejected", False), (status, page))
                self.assertIn("HTTP %d" % status, row["detail"])
        named = {"error": {"code": 403, "message": "input was flagged", "metadata": {"provider_name": "Alpha", "reasons": ["x"]}}}
        row = self.one("alpha", fake=self.refusal(403, named))
        self.assertEqual((row["outcome"], row["correct"], row["refused_by"]), ("rejected", False, "Alpha"))

    def test_failing_to_reach_the_router_at_all_is_not_the_endpoints_failure(self):
        row = self.one("alpha", fake=self.refusal(None, failure="connect"))
        self.assertEqual((row["outcome"], row["correct"]), ("client_failure", None))
        self.assertEqual(self.one("alpha", fake=self.refusal(None, failure="transport"))["outcome"], "transport_error")

    def test_any_reason_that_is_the_paying_accounts_own_setting_sets_a_request_aside_alone_or_among_others(self):
        def blocked(*reasons):
            return self.refusal(404, {"error": {"code": 404, "message": "none", "metadata": {"ineligibility_reasons": list(reasons)}}})
        for reason in ("paid-model-training-violation-by-account", "provider-ignored-by-account", "zero-data-retention-violation-by-account"):
            row = self.one("alpha", fake=blocked({"reason": reason}))
            self.assertEqual((row["outcome"], row["correct"], row["detail"]), ("account_policy", None, reason))
        linked = {"reason": "max-price-exceeded", "configure_url": "https://router.test/settings/privacy"}
        self.assertEqual(self.one("alpha", fake=blocked(linked))["outcome"], "account_policy")
        mixed = self.one("alpha", fake=blocked({"reason": "provider-unavailable"}, {"reason": "provider-ignored-by-account"}))
        self.assertEqual((mixed["outcome"], mixed["detail"]), ("account_policy", "provider-unavailable, provider-ignored-by-account"))

    UNNAMED = [(502, "<html><body><h1>502 Bad Gateway</h1></body></html>"), (524, "<html><body>A timeout occurred</body></html>"), (504, ""), (504, None),
               (503, {"error": {"code": 503, "message": "No instances available"}}),
               (408, {"error": {"code": 408, "message": "Upstream request timed out"}}),
               (404, {"error": {"code": 404, "message": "No allowed providers are available for the selected model.", "metadata": {"available_providers": ["x"]}}}),
               (404, {"error": {"code": 404, "message": "none", "metadata": {"ineligibility_reasons": [{"reason": "provider-unavailable"}]}}}),
               (429, {"error": {"code": 429, "message": "Rate limit exceeded: requests per minute"}}),
               (400, {"error": {"code": 400, "message": "invalid request"}}),
               (502, {"error": {"code": 502, "message": "Provider returned error", "metadata": {"provider_name": ["Alpha"]}}}),
               (404, "[1, 2]")]

    def test_a_reply_that_is_not_a_200_and_names_no_provider_counts_against_the_endpoint_the_request_was_pinned_to(self):
        for status, body in self.UNNAMED:
            row = self.one("alpha", fake=self.refusal(status, body))
            self.assertEqual((row["outcome"], row["correct"], row["refused_by"]), ("rejected", False, None), (status, body))
            self.assertIn("named no provider", row["detail"])
            self.assertIn("HTTP %d" % status, row["detail"])
        named = {"error": {"code": 429, "message": "Provider returned error", "metadata": {"provider_name": "Alpha"}}}
        self.assertEqual(self.one("alpha", fake=self.refusal(429, named))["outcome"], "rate_limited")
        named = {"error": {"code": 502, "message": "Provider returned error", "metadata": {"provider_name": "Alpha"}}}
        row = self.one("alpha", fake=self.refusal(502, named))
        self.assertEqual((row["outcome"], row["correct"]), ("server_error", False))

    def test_such_a_reply_is_set_aside_only_for_an_endpoint_the_listing_showed_as_not_available_when_the_slot_started(self):
        down = self.down("beta", -5)
        for status, body in self.UNNAMED:
            row = self.one("beta", "chat_short", fake=self.refusal(status, body), rows=down)
            self.assertEqual((row["outcome"], row["correct"]), ("router_refused", None), (status, body))
            self.assertIn("named no provider", row["detail"])
            self.assertIn("HTTP %d" % status, row["detail"])
            self.assertIn("status -5", row["detail"])
        # what the provider itself refused is its own, listed as available or not
        named = {"error": {"code": 502, "message": "Provider returned error", "metadata": {"provider_name": "Beta"}}}
        row = self.one("beta", "chat_short", fake=self.refusal(502, named), rows=down)
        self.assertEqual((row["outcome"], row["correct"]), ("server_error", False))
        # the paying account's refusal stays the account's
        row = self.one("beta", "chat_short", fake=self.refusal(402, {"error": {"code": 402, "message": "Insufficient credits"}}), rows=down)
        self.assertEqual(row["outcome"], "account_refused")
        # only a number below 0 means "not available"
        for status in (0, 1, None, "down", "-5", True):
            row = self.one("beta", "chat_short", fake=self.refusal(502, None), rows=self.down("beta", status))
            self.assertEqual((row["outcome"], row["correct"]), ("rejected", False), status)
        self.assertEqual(self.one("beta", "chat_short", fake=self.refusal(502, None), rows=self.down("beta", -2))["outcome"], "router_refused")

    def test_a_named_provider_is_recognised_in_a_refusal_too_long_to_be_kept_whole(self):
        whole = json.dumps({"error": {"code": 502, "message": "Provider returned error", "metadata": {"raw": "x" * 200000, "provider_name": "Alpha"}}})
        cut = whole[:65536] + "\n[130000 bytes left out]\n" + whole[-8192:]
        with self.assertRaises(ValueError):
            json.loads(cut)
        row = self.one("alpha", fake=self.refusal(502, cut))
        self.assertEqual((row["outcome"], row["correct"], row["refused_by"]), ("server_error", False, "Alpha"))
        early = json.dumps({"error": {"code": 502, "metadata": {"provider_name": "Alpha", "raw": "x" * 200000}}})[:65536]
        self.assertEqual(self.one("alpha", fake=self.refusal(502, early))["refused_by"], "Alpha")
        # the name is the router's own field: text the provider wrote inside its error does not count
        inner = json.dumps({"error": {"code": 502, "message": "x" * 70000, "metadata": {"raw": json.dumps({"provider_name": "Beta"})}}})[-8192:]
        self.assertIn("provider_name", inner)
        row = self.one("alpha", fake=self.refusal(502, inner))
        self.assertEqual((row["outcome"], row["refused_by"]), ("rejected", None))

    def test_a_refusal_whose_text_ran_into_a_limit_is_a_timeout_and_keeps_its_status_and_what_arrived(self):
        row = self.one("beta", "chat_short", fake=self.refusal(503, "<html>upstream", failure="timeout"))
        self.assertEqual((row["outcome"], row["correct"], row["status"], row["failure"], row["error_body"]),
                         ("timeout", False, 503, "timeout", "<html>upstream"))

    def test_a_reply_the_measuring_code_cannot_read_or_grade_is_kept_whole_and_counted_against_the_endpoint_not_the_slot(self):
        def boom(*a, **k):
            raise RecursionError("too deep")
        with mock.patch.object(workloads, "check", boom):
            row = self.one("alpha")
        self.assertEqual((row["outcome"], row["correct"], row["status"]), ("unreadable", False, 200))
        self.assertIn("RecursionError: too deep", row["detail"])
        self.assertTrue(row["tools"] and row["charged_usd"] == 0.001)
        self.assertIn("tool_calls", row["raw"])
        with mock.patch.object(run.stream, "consume", boom):
            row = self.one("alpha")
        self.assertEqual((row["outcome"], row["correct"], row["status"]), ("unreadable", False, 200))
        self.assertIn("tool_calls", row["raw"])
        self.assertNotIn("sk-secret", json.dumps(row))
        self.assertEqual((row["tag"], row["label"], row["text"]), ("alpha", "tool_call", ""))

    def test_the_raw_lines_are_kept_on_a_reply_that_reads_as_empty_or_as_thinking_only_and_on_no_reply_that_was_answered(self):
        nothing = [(0.3, sse({"provider": "Alpha", "note": "for org_1A2bABCDEFGHIJ1234567890 with Bearer sk-secret", "choices": [{"delta": {}}]})),
                   (0.5, sse({"choices": [{"delta": {}, "finish_reason": "stop"}]})), (0.5, sse("[DONE]"))]
        row = self.one("alpha", "chat_short", fake=self.streams(nothing))
        self.assertEqual(row["outcome"], "empty")
        self.assertEqual(row["raw"].splitlines()[-1], "data: [DONE]")
        self.assertIn('"finish_reason": "stop"', row["raw"])
        self.assertNotIn("sk-secret", row["raw"])
        self.assertNotIn("org_1A2b", row["raw"])
        thought = [(0.2, sse({"choices": [{"delta": {"reasoning": "Let me check the register."}}]})), (0.5, sse({"choices": [{"delta": {}, "finish_reason": "stop"}]})),
                   (0.5, sse("[DONE]"))]
        row = self.one("alpha", "chat_short", fake=self.streams(thought))
        self.assertEqual(row["outcome"], "thinking_only")
        self.assertIn("Let me check the register.", row["raw"])
        self.assertEqual(run.RAW_KEPT, ("unreadable", "empty", "thinking_only"))
        self.assertIsNone(self.one("alpha")["raw"])
        self.assertIsNone(self.one("alpha", fake=self.refusal(502, None))["raw"])

    def test_the_raw_lines_kept_are_at_most_twenty_thousand_characters_and_the_cut_never_leaves_part_of_the_key(self):
        long = [(0.3, sse({"choices": [{"delta": {}}], "pad": "x" * 19960 + " sk-secret " + "y" * 30000})), (0.5, sse("[DONE]"))]
        row = self.one("alpha", "chat_short", fake=self.streams(long))
        self.assertEqual((row["outcome"], len(row["raw"]), run.RAW_CHARS), ("empty", 20000, 20000))
        self.assertNotIn("sk-s", row["raw"])

    def test_calls_to_other_offered_tools_beside_the_right_one_are_copied_from_the_verdict_onto_the_row(self):
        verdict = {"answered": True, "correct": True, "detail": None, "extra_calls": 2}
        with mock.patch.object(workloads, "check", lambda turn, reply: dict(verdict)):
            row = self.one("alpha")
        self.assertEqual((row["outcome"], row["correct"], row["extra_calls"]), ("answered", True, 2))
        self.assertEqual((self.one("alpha")["outcome"], self.one("alpha")["extra_calls"]), ("answered", None))
        self.assertIsNone(self.one("alpha", fake=self.refusal(502, None))["extra_calls"])

    def test_counts_and_a_charge_sent_as_text_or_as_not_a_number_never_break_the_row(self):
        def odd(usage):
            def send(url, key, body, **k):
                return came(200, reply(body)[:2] + [(1.0, sse({"choices": [{"delta": {}, "finish_reason": "stop"}], "usage": usage})), (1.0, sse("[DONE]"))])
            return send
        for usage in ({"prompt_tokens": "1000", "completion_tokens": "100", "cost": "0.001"}, {"prompt_tokens": 1000, "completion_tokens": 100, "cost": float("nan")},
                      {"prompt_tokens": None, "completion_tokens": [1], "cost": -4}):
            row = self.one("alpha", fake=odd(usage))
            self.assertEqual((row["outcome"], row["correct"], row["charged_usd"], row["price_ratio"]), ("answered", True, None, None), usage)

    def test_a_row_keeps_what_ties_it_to_the_routers_own_record_and_when_it_was_sent_and_answered(self):
        def send(url, key, body, **k):
            lines = reply(body)
            first = json.loads(lines[0][1][6:])
            first["id"] = "gen-1766600000-abc"
            usage = json.loads(lines[2][1][6:])
            usage["usage"]["is_byok"] = False
            return dict(came(200, [(0.2, sse(first)), lines[1], (1.0, sse(usage)), lines[3]]), responded=0.11)
        row = self.one("alpha", fake=send)
        self.assertEqual((row["generation_id"], row["byok"], row["responded"]), ("gen-1766600000-abc", False, 0.11))
        self.assertRegex(row["started_utc"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z$")
        named = json.dumps({"error": {"metadata": {"provider_name": "Alpha"}}})
        late = self.one("alpha", fake=lambda *a, **k: dict(came(429, error_body=named), responded=0.4))
        self.assertEqual((late["outcome"], late["responded"]), ("rate_limited", 0.4))
        self.assertGreater(row["listed_usd"], 0)

    def test_a_fault_in_the_measuring_code_is_a_row_and_never_loses_the_slot(self):
        def broken(*a, **k):
            raise ValueError("boom")
        row = self.one("alpha", fake=broken)
        self.assertEqual((row["outcome"], row["correct"], row["tag"], row["label"]), ("harness_error", None, "alpha", "tool_call"))
        self.assertIn("ValueError: boom", row["detail"])
        self.assertEqual(row["usage"]["prompt"], None)

    def test_the_paying_accounts_id_is_never_saved_under_any_of_the_three_names_it_goes_by_nor_where_the_router_puts_it(self):
        for name in ("org_1A2bABCDEFGHIJ1234567890", "user_2abCDEFGHIJ1234567890", "key_9zYXWVUT87654321abc"):
            body = {"error": {"code": 404, "message": "account %s may not use this endpoint" % name, "metadata": {"available_providers": ["x"]}}}
            row = self.one("alpha", fake=self.refusal(404, body))
            self.assertNotIn(name[:9], json.dumps(row), name)
            self.assertIn("account [account] may not", row["error_body"])
        # the router gives the paying account's id as `user_id`: its value is taken out whatever it looks like
        body = {"error": {"code": 404, "message": "none", "metadata": {"available_providers": ["x"]}}, "user_id": "acct-77aa88bb99"}
        row = self.one("alpha", fake=self.refusal(404, body))
        self.assertNotIn("77aa88", json.dumps(row))
        self.assertIn('"user_id": "[account]"', row["error_body"])

    def test_the_key_is_never_saved_whatever_text_it_turns_up_in(self):
        def leaks(*a, **k):
            raise ValueError("could not send the header Authorization: Bearer sk-secret")
        row = self.one("alpha", fake=leaks)
        self.assertEqual(row["outcome"], "harness_error")
        self.assertIn("Bearer [key]", row["detail"])
        self.assertNotIn("sk-secret", json.dumps(row))
        echoed = {"error": {"code": 502, "message": "the upstream rejected key sk-secret", "metadata": {"provider_name": "Alpha"}}}
        row = self.one("alpha", fake=self.refusal(502, echoed))
        self.assertIn("rejected key [key]", row["error_body"])
        self.assertNotIn("sk-secret", json.dumps(row))
        row = self.one("alpha", "chat_short", fake=self.streams([(0.2, sse({"error": {"code": 500, "message": "upstream saw Bearer sk-secret"}}))]))
        self.assertEqual(row["outcome"], "stream_error")
        self.assertIn("Bearer [key]", row["stream_error"]["message"])
        self.assertNotIn("sk-secret", json.dumps(row))

    def test_the_thinking_text_is_saved_with_the_reply(self):
        def thinks(url, key, body, **k):
            return came(200, [(0.2, sse({"choices": [{"delta": {"reasoning": "Let me check the register."}}]}))] + reply(body))
        row = self.one("alpha", "chat_short", fake=thinks)
        self.assertEqual((row["reasoning"], row["reasoning_chars"]), ("Let me check the register.", 26))

    def test_the_fingerprint_saved_with_a_slot_covers_the_files_that_measure_and_the_ones_that_only_read_have_their_own(self):
        here = {n for n in os.listdir(os.path.dirname(run.__file__)) if n.endswith(".py") and n != "__init__.py"}
        # no file of the code is in neither fingerprint, but the one that copies saved files to the public branch: it makes no row and no table (tests/test_publish.py)
        self.assertEqual(set(run.MEASURING) | set(run.ANALYSIS) | {"publish.py"}, here)
        self.assertFalse(set(run.MEASURING) & set(run.ANALYSIS))
        self.assertEqual({"client.py", "run.py", "stream.py", "universe.py", "workloads.py"}, set(run.MEASURING))
        self.assertEqual({"analyze.py", "freeze.py", "report.py", "standing.py", "verify.py"}, set(run.ANALYSIS))
        self.assertEqual((len(run.code_sha()), len(run.analysis_sha()), len(run.document_sha())), (64, 64, 64))
        self.assertNotEqual(run.code_sha(), run.analysis_sha())

    def test_the_request_cannot_be_built_without_the_slots_salt(self):
        turn = workloads.build("tool_call", 0, "s1", "alpha", model="a/m", salt="other")[0]
        fake = Fake()
        run.attempt(PROTOCOL, "a/m", self.rows[0], self.rows, "tool_call", 0, 0, turn, "s1", fake, "sk-secret", "other")
        self.one("alpha", fake=fake)
        self.assertNotEqual(fake.calls[0]["body"]["messages"][0]["content"], fake.calls[1]["body"]["messages"][0]["content"])

    def test_a_reply_served_by_another_provider_than_the_pinned_one_is_flagged(self):
        self.assertEqual(self.one("beta", "chat_short", Fake(served={"beta": "Gamma"}))["served_elsewhere"], True)


class Virtual:
    """A clock for a made-up slot: every worker has its own time, which moves only when that worker waits for a reply or
    sleeps. The slot has run for as long as its busiest worker."""

    def __init__(self):
        self.local, self.lock, self.latest = threading.local(), threading.Lock(), 0.0

    def now(self):
        return getattr(self.local, "t", 0.0)

    def advance(self, seconds):
        self.local.t = self.now() + seconds
        with self.lock:
            self.latest = max(self.latest, self.local.t)


class Slot(unittest.TestCase):
    def setUp(self):
        self.slept = []
        clock = mock.patch.object(run, "_utc", lambda: "2026-12-25T01:00:30Z")  # a published slot starts as its hour begins or not at all
        clock.start()
        self.addCleanup(clock.stop)

    def go(self, fake, protocol=PROTOCOL, listing=LISTING, **more):
        out = tempfile.mkdtemp()
        more.setdefault("sleep", lambda seconds: self.slept.append(seconds))
        result = run.run_slot(protocol, {"a/m": listing}, SLOT, "sk-secret", out, SALT, send=fake, **more)
        with open(os.path.join(out, SLOT, "rows.jsonl")) as f:
            rows = [json.loads(line) for line in f]
        with open(os.path.join(out, SLOT, "manifest.json")) as f:
            manifest = json.load(f)
        return result, rows, manifest, out

    def test_a_slot_runs_every_planned_request_once_and_saves_rows_and_a_manifest(self):
        fake = Fake()
        result, rows, manifest, out = self.go(fake)
        plan = run.plan(PROTOCOL, {"a/m": LISTING}, SLOT, SALT["value"])
        self.assertEqual(len(rows), plan["requests"])
        self.assertEqual(len(fake.calls), plan["requests"])
        self.assertEqual(len({(r["tag"], r["workload"], r["repeat"], r["turn"]) for r in rows}), plan["requests"])
        self.assertTrue(all(r["outcome"] == "answered" for r in rows))
        self.assertTrue(all(r["correct"] in (True, None) for r in rows))
        self.assertEqual(sorted(set((n["tag"], n["workload"], n["why"]) for n in manifest["not_run"])), sorted(("beta", name, "not offered") for name in NEEDY))
        self.assertEqual(manifest["slot"], SLOT)
        self.assertAlmostEqual(manifest["charged_usd"], 0.001 * plan["requests"])
        self.assertEqual(manifest["order"]["a/m"], [e["tag"] for e in plan["models"][0]["endpoints"]])
        self.assertTrue(os.path.exists(os.path.join(out, SLOT, "listings", "a__m.json")))
        self.assertNotIn("sk-secret", json.dumps(manifest) + json.dumps(rows))
        self.assertEqual((manifest["code_sha"], manifest["document_sha"]), (run.code_sha(), run.document_sha()))
        self.assertEqual(result, manifest)

    def test_the_manifest_says_who_runs_the_slot_under_which_limits_and_carries_the_digest_of_the_rows_and_listings(self):
        listing = copy.deepcopy(LISTING)
        listing["data"]["endpoints"].append({"provider_name": "Gamma", "pricing": {"prompt": "0.000001", "completion": "0.000002"}})
        _, rows, manifest, out = self.go(Fake(), listing=listing)
        with open(os.path.join(out, SLOT, "rows.jsonl"), "rb") as f:
            self.assertEqual(manifest["rows_sha256"], hashlib.sha256(f.read()).hexdigest())
        with open(os.path.join(out, SLOT, "listings", "a__m.json"), "rb") as f:
            self.assertEqual(manifest["listings_sha256"], {"a/m": hashlib.sha256(f.read()).hexdigest()})
        self.assertEqual(manifest["operator"], {"name": "Alpha Labs", "tags": ["alpha"]})
        self.assertEqual((manifest["turn_gap"], manifest["endpoint_budget"], manifest["endpoint_hangs"]), (run.TURN_GAP, run.ENDPOINT_BUDGET, run.ENDPOINT_HANGS))
        self.assertEqual([(d["model"], "no tag" in d["why"], sorted(d)) for d in manifest["dropped_endpoints"]], [("a/m", True, ["model", "why"])])
        self.assertEqual(manifest["transport_bursts"], [])
        self.assertEqual(manifest["draw"], {"round": 7, "value": int(hashlib.sha256(("due|" + SALT["value"]).encode()).hexdigest()[:8], 16), "of": 12})
        self.assertEqual((manifest["started_utc"], manifest["first_request_utc"]), ("2026-12-25T01:00:30Z", "2026-12-25T01:00:30Z"))
        self.assertEqual(manifest["void"], [])
        stated = dict(PROTOCOL, turn_gap=0.5, endpoint_budget=600, endpoint_hangs=2)
        _, _, other, _ = self.go(Fake(), protocol=stated)
        self.assertEqual((other["turn_gap"], other["endpoint_budget"], other["endpoint_hangs"], other["dropped_endpoints"]), (0.5, 600.0, 2, []))
        _, _, trial, _ = self.go(Fake(), pilot=True)
        self.assertIsNone(trial["draw"])

    def test_the_turns_of_a_session_reach_an_endpoint_in_order_one_at_a_time(self):
        fake = Fake()
        self.go(fake)
        for tag in ("alpha", "alpha/turbo", "beta"):
            asks = [c["body"]["messages"][-1]["content"] for c in fake.calls if c["tag"] == tag and "register below" in c["body"]["messages"][0]["content"]]
            want = [t["messages"][-1]["content"] for rep in range(workloads.REPEATS["long_session"]) for t in turns_of(tag, "long_session", rep)]
            self.assertEqual(asks, want)

    def test_between_the_turns_of_one_session_the_runner_waits_the_stated_gap(self):
        events = []

        class Notes(Fake):
            def __call__(inner, url, key, body, **k):
                events.append(("sent", body["provider"]["only"][0], body["messages"][-1]["content"]))
                return Fake.__call__(inner, url, key, body, **k)

        _, rows, manifest, _ = self.go(Notes(), protocol=dict(PROTOCOL, parallel=1), sleep=lambda s: events.append(("slept", s)))
        self.assertEqual((manifest["turn_gap"], run.TURN_GAP), (2.0, 2.0))
        want = []   # with one worker the endpoints run one after another: before every turn of a session but its first, a wait
        for tag in manifest["order"]["a/m"]:
            for turns in cells_of(tag, PLAIN if tag == "beta" else None):
                for i, turn in enumerate(turns):
                    want += ([("slept", 2.0)] if i else []) + [("sent", tag, turn["messages"][-1]["content"])]
        self.assertEqual(events, want)
        self.assertGreater(events.count(("slept", 2.0)), 0)
        self.go(Fake(), protocol=dict(PROTOCOL, turn_gap=0.5))
        self.assertEqual(set(self.slept), {0.5})

    def test_a_slot_that_already_has_a_folder_is_never_run_again(self):
        fake = Fake()
        _, _, _, out = self.go(fake)
        with self.assertRaises(run.Refused):
            run.run_slot(PROTOCOL, {"a/m": LISTING}, SLOT, "sk-secret", out, SALT, send=fake)

    def test_when_the_spending_limit_is_reached_the_rest_is_recorded_as_not_run_and_is_not_a_failure(self):
        fake = Fake(cost=0.5)
        protocol = dict(PROTOCOL, max_usd_per_slot=3.0)
        result, rows, manifest, _ = self.go(fake, protocol=protocol)
        plan = run.plan(protocol, {"a/m": LISTING}, SLOT, SALT["value"])
        self.assertLess(len(rows), plan["requests"])
        self.assertTrue(all(r["outcome"] == "answered" for r in rows))
        self.assertTrue(any(n["why"] == "spending limit" for n in manifest["not_run"]))
        self.assertLessEqual(manifest["charged_usd"], 3.0 + 0.5 * PROTOCOL["parallel"] * 3)
        self.assertEqual((manifest["stopped"], manifest["max_usd"]), ("spending limit", 3.0))
        self.assertIn("spending limit", " ".join(manifest["void"]))

    def test_the_manifest_is_written_before_the_first_request_and_says_how_the_slot_ended(self):
        seen, out = [], tempfile.mkdtemp()

        class Watch(Fake):
            def __call__(inner, url, key, body, **k):
                if not seen:
                    with open(os.path.join(out, SLOT, "manifest.json")) as f:
                        seen.append(json.load(f))
                return Fake.__call__(inner, url, key, body, **k)

        run.run_slot(dict(PROTOCOL, parallel=1), {"a/m": LISTING}, SLOT, "sk-secret", out, SALT, send=Watch(), sleep=lambda s: None)
        self.assertEqual((seen[0]["state"], seen[0]["salt"], seen[0]["requests"], seen[0]["rows_sha256"]), ("running", SALT, 0, None))
        self.assertIn("did not finish", " ".join(seen[0]["void"]))
        with open(os.path.join(out, SLOT, "manifest.json")) as f:
            done = json.load(f)
        self.assertEqual((done["state"], done["void"], done["error"]), ("complete", [], None))
        self.assertEqual(seen[0]["jobs"], done["jobs"])

    def test_a_slot_that_dies_keeps_its_rows_and_a_manifest_that_says_so(self):
        out, calls = tempfile.mkdtemp(), []
        real = run.attempt

        def dies(*a, **k):
            calls.append(1)
            if len(calls) == 4:
                raise KeyboardInterrupt()
            return real(*a, **k)

        with mock.patch.object(run, "attempt", dies), self.assertRaises(KeyboardInterrupt):
            run.run_slot(dict(PROTOCOL, parallel=1), {"a/m": LISTING}, SLOT, "sk-secret", out, SALT, send=Fake(), sleep=lambda s: None)
        with open(os.path.join(out, SLOT, "manifest.json")) as f:
            manifest = json.load(f)
        with open(os.path.join(out, SLOT, "rows.jsonl"), "rb") as f:
            saved = f.read()
        self.assertEqual((manifest["state"], manifest["requests"], len(saved.splitlines())), ("failed", 3, 3))
        self.assertIn("KeyboardInterrupt", manifest["error"])
        self.assertIn("did not finish", manifest["void"][0])
        self.assertEqual(manifest["rows_sha256"], hashlib.sha256(saved).hexdigest())

    def test_the_salt_decides_the_order_and_is_saved_with_the_slot(self):
        _, _, manifest, _ = self.go(Fake())
        self.assertEqual(manifest["salt"], SALT)
        self.assertEqual(manifest["order"]["a/m"], [r["tag"] for r in universe.order(universe.endpoints(LISTING), "%s|%s|a/m" % (SALT["value"], SLOT))])
        self.assertEqual(manifest["jobs"], [["a/m", tag] for tag in manifest["order"]["a/m"]])
        orders = {tuple(e["tag"] for e in run.plan(PROTOCOL, {"a/m": LISTING}, SLOT, "salt-%d" % i)["models"][0]["endpoints"]) for i in range(30)}
        self.assertGreater(len(orders), 3)

    def test_every_endpoint_of_every_model_is_started_in_the_one_drawn_order_saved_with_the_slot(self):
        calls, lock = [], threading.Lock()

        def send(url, key, body, **k):
            with lock:
                calls.append((body["model"], body["provider"]["only"][0]))
            return plain(url, key, body)

        protocol, out = dict(PROTOCOL, models=[{"id": "a/m"}, {"id": "b/m"}], parallel=1), tempfile.mkdtemp()
        manifest = run.run_slot(protocol, {"a/m": LISTING, "b/m": LISTING}, SLOT, "sk-secret", out, SALT, send=send, sleep=lambda s: None)
        firsts = []
        for call in calls:
            if call not in firsts:
                firsts.append(call)
        self.assertEqual([list(c) for c in firsts], manifest["jobs"])
        self.assertEqual(manifest["jobs"], run.plan(protocol, {"a/m": LISTING, "b/m": LISTING}, SLOT, SALT["value"])["jobs"])
        self.assertEqual(len(manifest["jobs"]), 6)
        for model in ("a/m", "b/m"):
            self.assertEqual(manifest["order"][model], [tag for m, tag in manifest["jobs"] if m == model])

    def test_all_models_share_one_pool_so_an_endpoint_that_is_slow_on_one_model_does_not_hold_back_the_next_model(self):
        reached, waited = threading.Event(), []

        def send(url, key, body, **k):
            if body["model"] == "b/m":
                reached.set()
            elif body["provider"]["only"][0] == "alpha" and not waited:
                waited.append(reached.wait(5))   # this endpoint of the first model answers only once the second model is being served
            return plain(url, key, body)

        protocol = dict(PROTOCOL, models=[{"id": "a/m"}, {"id": "b/m"}], parallel=2)
        run.run_slot(protocol, {"a/m": LISTING, "b/m": LISTING}, SLOT, "sk-secret", tempfile.mkdtemp(), SALT, send=send, sleep=lambda s: None)
        self.assertEqual(waited, [True])

    def clocked(self, protocol, took, listing=LISTING, **more):
        """A slot on a made-up clock, stamped as started at the last allowed second, 120 s into its hour. `took(tag, n,
        used)` says what an endpoint does with the n-th request it is sent, counted from 0, `used` seconds after its
        first: the seconds after which it answers; None when it lets the request run to the deadline and never
        answers; or ("busy", seconds, wait) when it says after `seconds` that it is rate-limited and asks to be left
        alone for `wait` seconds. Returns the stand-in endpoint, the rows and the manifest."""
        clock, deadline, first = Virtual(), protocol["limits"]["deadline"], {}

        class Clocked(Fake):
            def __call__(inner, url, key, body, **k):
                tag = body["provider"]["only"][0]
                with inner.lock:
                    n = sum(1 for c in inner.calls if c["tag"] == tag)
                    first.setdefault(tag, clock.now())
                what = took(tag, n, clock.now() - first[tag])
                if what is None or isinstance(what, tuple):
                    clock.advance(deadline if what is None else what[1])
                    with inner.lock:
                        inner.calls.append({"tag": tag, "body": body})
                    if what is None:
                        return dict(came(200, [(1.0, ": keep-alive")], failure="timeout"), responded=0.3)
                    return came(429, retry_after=str(what[2]), error_body=json.dumps(
                        {"error": {"code": 429, "message": "rate limited upstream", "metadata": {"provider_name": PROVIDERS[tag]}}}))
                clock.advance(what)
                return Fake.__call__(inner, url, key, body, **k)

        fake = Clocked()
        with mock.patch.object(run, "_mono", clock.now), mock.patch.object(run, "_wall", clock.now), \
                mock.patch.object(run, "_utc", lambda: stamp(HOUR + run.START_WITHIN + clock.latest)):
            _, rows, manifest, _ = self.go(fake, protocol=protocol, listing=listing, sleep=clock.advance, **more)
        return fake, rows, manifest

    def timed(self, protocol, alpha):
        """A slot on the made-up clock in which the endpoint `alpha` does with its n-th request what `alpha(n)` says
        and every other endpoint answers each request in one second."""
        return self.clocked(protocol, lambda tag, n, used: alpha(n) if tag == "alpha" else 1.0)

    def real(self, **changes):
        """The test protocol under the limits a real slot runs under: those of the protocol in this repository."""
        return dict(PROTOCOL, limits=REAL["limits"], endpoint_budget=REAL["endpoint_budget"], endpoint_hangs=REAL["endpoint_hangs"], **changes)

    def test_an_endpoint_that_hangs_on_every_request_is_sent_three_and_holds_one_worker_for_3_x_300_seconds_while_the_others_go_on(self):
        """Before: the requests to such an endpoint each ran to the 300 s limit, one after another, and every model
        waited for the slowest of its endpoints: 14 x 300 = 4,200 s for one model alone, so the slot ran past its hour
        and was void for every endpoint.
        Now: once 3 requests in a row (`endpoint_hangs`) have ended at the idle or the deadline limit, the endpoint's
        other requests are not sent; each is a row with the outcome `out_of_time`. The endpoint holds one worker for
        3 x 300 = 900 s, and the other workers go on with every other endpoint of every model."""
        hangs, deadline = REAL["endpoint_hangs"], REAL["limits"]["deadline"]
        self.assertEqual((hangs, deadline, run.ENDPOINT_HANGS, run.START_WITHIN), (3, 300, 3, 120))
        fake, rows, manifest = self.timed(self.real(), lambda n: None)
        mine = [r for r in rows if r["tag"] == "alpha"]
        self.assertEqual(sum(1 for c in fake.calls if c["tag"] == "alpha"), hangs)
        self.assertEqual([r["outcome"] for r in mine].count("timeout"), hangs)
        self.assertEqual([r["outcome"] for r in mine].count("out_of_time"), PER_ENDPOINT - hangs)
        self.assertTrue(all(r["outcome"] == "answered" for r in rows if r["tag"] != "alpha"))
        took = run._seconds(manifest["finished_utc"]) - HOUR - run.START_WITHIN   # the busiest worker: this endpoint, and at most the two others before it
        self.assertTrue(hangs * deadline <= took <= hangs * deadline + 60, took)
        self.assertEqual((manifest["void"], manifest["outcomes"]["out_of_time"], manifest["not_reached"]), ([], PER_ENDPOINT - hangs, []))

    def test_no_endpoint_is_started_after_second_1680_of_the_hour_so_a_slot_ends_inside_its_hour_whatever_its_endpoints_do(self):
        """A slot that ran past its hour was void, for every endpoint: one slow hour or one slow endpoint could throw a
        slot away, and the slow hours were the ones thrown away. Now a slot ends inside its hour by construction.
        A started endpoint can run for at most its budget and one request: 1,500 + 300 = 1,800 s. (The budget is looked
        at after any pause or gap and just before each request, and nothing is waited for after an endpoint's last
        request.) So no endpoint is started later than 3,600 - 1,800 - 120 = 1,680 s after the hour began
        (`endpoint_start_by`, derived from the other numbers, with 120 s of margin), and whatever was started has ended
        by second 3,480. An endpoint whose turn had not come by then is sent nothing: each of its requests is a row
        with the outcome `not_reached`, set aside, because which endpoints come last is drawn from the salt.
        Here one worker serves five endpoints. The first answers everything in just under its budget and ends at about
        second 1,620 of the hour. The second is started then, uses its whole budget and lets its last request run to
        the limit: it ends just before second 3,480. The other three are not reached. The slot is complete, not void."""
        budget, deadline = REAL["endpoint_budget"], REAL["limits"]["deadline"]
        self.assertEqual((run.MARGIN, run.start_by(self.real()), REAL["endpoint_start_by"]), (120, 1680, 1680))
        self.assertEqual(run.start_by(self.real()), 3600 - (budget + deadline) - run.MARGIN)
        jobs = [tag for _, tag in run.plan(self.real(), {"a/m": WIDE}, SLOT, SALT["value"])["jobs"]]
        edge = budget - 1.0

        def took(tag, n, used):
            if used < edge:
                return min(290.0, edge - used)             # answers, and has used all but a second of its budget after a while
            return 0.0 if tag == jobs[0] else None         # then the first answers at once; every other lets the request run to the limit

        fake, rows, manifest = self.clocked(self.real(parallel=1), took, listing=WIDE)
        by = {tag: [r for r in rows if r["tag"] == tag] for tag in jobs}
        self.assertEqual({r["outcome"] for r in by[jobs[0]]} - {"answered", "out_of_time"}, set())
        self.assertEqual([r["outcome"] for r in by[jobs[1]] if r["status"] is not None][-1], "timeout")     # its last request hung
        self.assertEqual({r["outcome"] for r in by[jobs[1]]} - {"answered", "timeout", "out_of_time"}, set())
        for tag in jobs[2:]:
            self.assertEqual(({r["outcome"] for r in by[tag]}, {r["correct"] for r in by[tag]}), ({"not_reached"}, {None}), tag)
            self.assertEqual(len(by[tag]), sum(len(turns) for turns in cells_of(tag, PLAIN if tag == "beta" else None)), tag)   # every request it would have been sent
            self.assertTrue(all("1680" in r["detail"] for r in by[tag]), tag)
        self.assertEqual({c["tag"] for c in fake.calls}, set(jobs[:2]))
        self.assertEqual(manifest["not_reached"], [{"model": "a/m", "tag": tag} for tag in jobs[2:]])
        self.assertEqual(manifest["outcomes"]["not_reached"], sum(len(by[tag]) for tag in jobs[2:]))
        ended = run._seconds(manifest["finished_utc"]) - HOUR
        self.assertTrue(3000 < ended <= 3600 - run.MARGIN, ended)
        self.assertEqual((manifest["state"], manifest["void"], manifest["endpoint_start_by"]), ("complete", [], 1680))
        self.assertIn("3 of 5 endpoints not reached", run._summary(SLOT, manifest))
        self.assertNotIn("not reached", run._summary(SLOT, dict(manifest, not_reached=[])))
        self.assertEqual((len(rows), manifest["requests"]), (manifest["planned_requests"], manifest["planned_requests"]))

    def test_a_slot_whose_every_endpoint_uses_its_whole_budget_and_hangs_on_its_last_request_still_ends_inside_its_hour(self):
        """Such an endpoint holds its worker for 1,500 + 300 s. A slot's first request leaves at second 120 at the
        latest, so the worker is free again at about second 1,920: after second 1,680, and it starts on nothing more.
        Every worker is in the same position, so the slot ends about 1,920 s into its hour, however many workers
        and endpoints there are. (The test before this one has the later end: an endpoint started just before second
        1,680.) Here one worker and five endpoints."""
        budget, deadline = REAL["endpoint_budget"], REAL["limits"]["deadline"]
        jobs = [tag for _, tag in run.plan(self.real(), {"a/m": WIDE}, SLOT, SALT["value"])["jobs"]]
        fake, rows, manifest = self.clocked(self.real(parallel=1), lambda tag, n, used: min(290.0, budget - 1.0 - used) if used < budget - 1.0 else None,
                                            listing=WIDE)
        first = [r["outcome"] for r in rows if r["tag"] == jobs[0]]
        self.assertEqual(([o for o in first if o != "out_of_time"][-1], first[-1]), ("timeout", "out_of_time"))
        self.assertEqual({c["tag"] for c in fake.calls}, {jobs[0]})
        self.assertEqual(manifest["not_reached"], [{"model": "a/m", "tag": tag} for tag in jobs[1:]])
        ended = run._seconds(manifest["finished_utc"]) - HOUR
        self.assertTrue(run.START_WITHIN + budget + deadline - 5 < ended <= run.START_WITHIN + budget + deadline < 3600, ended)
        self.assertEqual((manifest["state"], manifest["void"]), ("complete", []))

    def test_a_request_to_an_endpoint_that_was_not_reached_is_a_row_like_any_other_with_no_timings_and_is_set_aside(self):
        jobs = [tag for _, tag in run.plan(self.real(), {"a/m": WIDE}, SLOT, SALT["value"])["jobs"]]
        fake, rows, manifest = self.clocked(self.real(parallel=1), lambda tag, n, used: 290.0, listing=WIDE)
        sent = {(r["workload"], r["repeat"], r["turn"]): r for r in rows if r["tag"] == jobs[0]}
        late = [r for r in rows if r["outcome"] == "not_reached"]
        self.assertEqual({r["tag"] for r in late}, set(jobs[1:]))        # the first held the one worker for its 1,500 s and a request more
        for r in late:
            self.assertEqual(sorted(r), sorted(sent[("chat_short", 0, 0)]))
            self.assertEqual((r["slot"], r["model"], r["provider"], r["router_status"]), (SLOT, "a/m", PROVIDERS[r["tag"]], 0))
            self.assertEqual((r["correct"], r["status"], r["failure"], r["connected"], r["responded"], r["first_token"], r["last_token"], r["elapsed"], r["charged_usd"]),
                             (None, None, None, None, None, None, None, None, None))
            self.assertIn("before this endpoint's turn came", r["detail"])
            twin = sent.get((r["workload"], r["repeat"], r["turn"]))
            if twin:
                self.assertEqual((r["request_sha"], r["case"], r["max_tokens"]), (twin["request_sha"], twin["case"], twin["max_tokens"]))
        self.assertEqual({r["label"] for r in late if r["workload"] == "long_session"}, {"long_context"})
        self.assertEqual((manifest["void"], manifest["charged_usd"] > 0, manifest["stopped"]), ([], True, None))

    def test_the_time_for_starting_on_endpoints_counts_from_the_beginning_of_the_hour_not_from_the_first_request(self):
        """The slot's first request is sent 120 s into the hour. The first endpoint holds the one worker for about
        1,600 s, so the second one's turn comes about 1,720 s into the hour: after second 1,680, though fewer than
        1,680 s after the first request. It is not reached."""
        jobs = [tag for _, tag in run.plan(self.real(), {"a/m": LISTING}, SLOT, SALT["value"])["jobs"]]
        fake, rows, manifest = self.clocked(self.real(parallel=1), lambda tag, n, used: 200.0)
        ended = max(run._seconds(r["started_utc"]) for r in rows) and run._seconds(manifest["finished_utc"]) - HOUR
        self.assertTrue(1680 < ended < 1680 + run.START_WITHIN, ended)
        self.assertEqual({c["tag"] for c in fake.calls}, {jobs[0]})
        self.assertEqual(manifest["not_reached"], [{"model": "a/m", "tag": tag} for tag in jobs[1:]])

    def test_the_endpoints_not_reached_are_always_the_last_of_the_drawn_order(self):
        """Which endpoints are not reached must not be anybody's choice, so a reader can check it: they are the last
        ones of the order drawn from the salt. That needs the clock to be read for each endpoint in that order. Before,
        each worker read the clock for itself after taking its endpoint, so one that was slow to read it could find its
        time over while the endpoint after it had already been started. Here the first reading a worker makes takes
        0.3 s to come back, and every reading is 1,000 s after the one before."""
        main, guard, seen, tick = threading.current_thread(), threading.Lock(), [], [0.0]

        def clock():
            with guard:
                slow = threading.current_thread() is not main and not seen
                if slow:
                    seen.append(True)
            if slow:
                time.sleep(0.3)
            with guard:
                tick[0] += 1000.0
                return tick[0]

        with mock.patch.object(run, "_mono", clock):
            _, rows, manifest, _ = self.go(Fake(), protocol=self.real(parallel=2))
        jobs = [{"model": model, "tag": tag} for model, tag in manifest["jobs"]]
        missed = manifest["not_reached"]
        self.assertTrue(0 < len(missed) < len(jobs), missed)
        self.assertEqual(missed, jobs[len(jobs) - len(missed):])
        self.assertEqual({r["tag"] for r in rows if r["outcome"] == "not_reached"}, {m["tag"] for m in missed})

    def test_a_started_endpoint_runs_for_at_most_its_budget_and_one_request_because_nothing_is_waited_for_after_its_last(self):
        """An endpoint that says it is rate-limited is left alone for the time it asks, up to 30 s, before its next
        request. Before, that wait came straight after the refusal, also after the last request an endpoint is sent,
        so an endpoint could hold its worker for its budget, one request and 30 s more. Now the wait comes before the
        next request and before the budget is looked at, and there is none when no request follows."""
        budget, deadline = REAL["endpoint_budget"], REAL["limits"]["deadline"]
        edge = budget - 1.0

        def took(tag, n, used):
            return min(290.0, edge - used) if used < edge else ("busy", deadline - 0.5, 30)

        only = {"data": {"id": "a/m", "endpoints": LISTING["data"]["endpoints"][:1]}}
        fake, rows, manifest = self.clocked(self.real(parallel=1), took, listing=only)
        self.assertEqual([r["outcome"] for r in rows if r["status"] is not None][-1], "rate_limited")
        self.assertEqual(rows[-1]["outcome"], "out_of_time")
        ran = run._seconds(manifest["finished_utc"]) - HOUR - run.START_WITHIN
        self.assertTrue(budget + deadline - 5 < ran <= budget + deadline, ran)

    def test_a_protocol_whose_numbers_do_not_leave_a_slot_inside_its_hour_is_refused(self):
        self.assertEqual(run.start_by(PROTOCOL), 3600 - (run.ENDPOINT_BUDGET + PROTOCOL["limits"]["deadline"]) - run.MARGIN)
        self.assertEqual(run.start_by(dict(PROTOCOL, endpoint_budget=600.0)), 3600 - 602 - 120)
        wrong = [dict(PROTOCOL, endpoint_budget=3400.0),                                  # 3,400 + 2 + 120 leaves 78 s, less than the 120 a slot may take to start
                 dict(self.real(), endpoint_budget=3060.0),                               # 3,060 + 300 + 120 leaves exactly the 120
                 dict(self.real(), limits=dict(REAL["limits"], deadline=2000)),
                 dict(PROTOCOL, endpoint_budget=0), dict(PROTOCOL, endpoint_budget="long"), dict(PROTOCOL, limits={"deadline": -1}),
                 dict(self.real(), endpoint_start_by=1700),                               # states another moment than its numbers give
                 dict(PROTOCOL, endpoint_start_by=1680)]
        for protocol in wrong:
            with self.assertRaises(run.Refused, msg=protocol.get("endpoint_budget")):
                run.start_by(protocol)
            self.assertIn("hour", run.unfrozen(protocol))
            for more in ({}, {"pilot": True, "max_usd": 5.0}):
                fake, out = Fake(), tempfile.mkdtemp()
                with self.assertRaises(run.Refused):
                    run.run_slot(protocol, {"a/m": LISTING}, SLOT, "sk-secret", out, SALT, send=fake, **more)
                self.assertEqual((fake.calls, os.listdir(out)), ([], []))
        self.assertIsNone(run.unfrozen(dict(self.real(), endpoint_start_by=1680)))

    def test_a_pilot_counts_the_time_for_starting_endpoints_from_its_own_first_request_not_from_the_hour(self):
        with mock.patch.object(run, "_utc", lambda: stamp(HOUR + 3000)):                 # fifty minutes into the hour
            _, rows, manifest, _ = self.go(Fake(), pilot=True, max_usd=5.0)
        self.assertEqual((manifest["not_reached"], manifest["void"], len(rows)), ([], [], manifest["planned_requests"]))
        self.assertEqual(manifest["endpoint_start_by"], run.start_by(PROTOCOL))

    def test_two_requests_in_a_row_at_the_limit_do_not_end_an_endpoints_slot_and_an_answer_starts_the_count_again(self):
        """An endpoint that lets its 1st, 2nd, 4th and 5th request run to the limit never does so three times in a row,
        and 4 x 300 s is inside its 1,500 s: it is sent everything. One that goes on like that has used its 1,500 s
        with its fifth such request (5 x 300 s), and is sent nothing after it."""
        fake, rows, manifest = self.timed(self.real(), lambda n: None if n in (0, 1, 3, 4) else 1.0)
        mine = [r["outcome"] for r in rows if r["tag"] == "alpha"]
        self.assertEqual((mine.count("timeout"), mine.count("answered"), len(mine)), (4, PER_ENDPOINT - 4, PER_ENDPOINT))
        self.assertEqual(manifest["void"], [])
        fake, rows, manifest = self.timed(self.real(), lambda n: 1.0 if n % 3 == 2 else None)
        mine = [r for r in rows if r["tag"] == "alpha"]
        self.assertEqual([r["outcome"] for r in mine], ["timeout", "timeout", "answered", "timeout", "timeout", "answered", "timeout"]
                         + ["out_of_time"] * (PER_ENDPOINT - 7))
        self.assertTrue(all("1500" in r["detail"] for r in mine[7:]))
        self.assertEqual(manifest["void"], [])

    def test_an_endpoint_that_answers_but_takes_nearly_the_whole_limit_every_time_stops_being_sent_requests_after_its_1500_seconds(self):
        """The rule of three catches an endpoint that never answers. One that answers every request just inside the
        limit would still hold a worker for 14 x 300 s. So a request is sent only while the endpoint has used less than
        `endpoint_budget` seconds of the slot, pauses and gaps included: the last request sent can start just before
        1,500 s and run for 300 s, so one endpoint holds a worker for at most 1,800 s. The 1,500 s are 1.6 times what
        the slowest endpoint of the third trial that answered every request is projected to need for version 4's
        requests when its two long requests use their whole token limits (951 s)."""
        budget, deadline = REAL["endpoint_budget"], REAL["limits"]["deadline"]
        self.assertEqual((budget, run.ENDPOINT_BUDGET), (1500.0, 1500.0))
        self.assertGreater(budget / 951, 1.5)
        fake, rows, manifest = self.timed(self.real(), lambda n: 290.0)
        sent, used = 0, 0.0   # what the rule gives: every request takes 290 s, and a turn of a session waits for the gap first
        for turns in cells_of("alpha"):
            for i, _ in enumerate(turns):
                if used < budget:
                    sent, used = sent + 1, used + (run.TURN_GAP if i else 0.0) + 290.0
        self.assertLess(sent, PER_ENDPOINT)
        self.assertLessEqual(used, budget + deadline)
        mine = [r for r in rows if r["tag"] == "alpha"]
        self.assertEqual([r["outcome"] for r in mine], ["answered"] * sent + ["out_of_time"] * (PER_ENDPOINT - sent))
        self.assertTrue(all("1500" in r["detail"] for r in mine[sent:]))
        took = run._seconds(manifest["finished_utc"]) - HOUR - run.START_WITHIN
        self.assertTrue(used <= took <= used + 60, took)
        self.assertEqual(manifest["void"], [])

    def test_a_request_that_was_not_sent_is_a_row_like_any_other_with_no_timings_and_counts_against_its_endpoint(self):
        fake, rows, manifest = self.timed(self.real(), lambda n: None)
        late = [r for r in rows if r["outcome"] == "out_of_time"]
        self.assertEqual(({r["tag"] for r in late}, len(late)), ({"alpha"}, PER_ENDPOINT - run.ENDPOINT_HANGS))
        self.assertEqual((len(rows), manifest["requests"]), (manifest["planned_requests"], manifest["planned_requests"]))
        turbo = {(r["workload"], r["repeat"], r["turn"]): r for r in rows if r["tag"] == "alpha/turbo"}
        for r in late:
            twin = turbo[(r["workload"], r["repeat"], r["turn"])]
            self.assertEqual(sorted(r), sorted(twin))
            self.assertEqual((r["slot"], r["model"], r["provider"], r["variant"], r["price"], r["router_status"]),
                             (SLOT, "a/m", "Alpha", "fp8", {"input": 1.0, "cached": 0.1, "output": 2.0}, 0))
            self.assertEqual((r["request_sha"], r["case"], r["max_tokens"]), (twin["request_sha"], twin["case"], twin["max_tokens"]))
            self.assertEqual((r["correct"], r["status"], r["failure"], r["connected"], r["responded"], r["first_token"], r["last_token"], r["elapsed"], r["charged_usd"]),
                             (False, None, None, None, None, None, None, None, None))
            self.assertIn("3 requests in a row", r["detail"])
            self.assertRegex(r["started_utc"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z$")
        session = [r["label"] for r in late if r["workload"] == "long_session"]
        self.assertEqual((len(session), set(session)), (len(turns_of("alpha", "long_session")), {"long_context"}))   # no turn was answered: nothing was cached
        self.assertEqual(manifest["void"], [])

    def test_when_the_router_refuses_the_paying_account_the_slot_stops_and_is_void(self):
        class NoCredit(Fake):
            def __call__(inner, url, key, body, **k):
                with inner.lock:
                    inner.calls.append({"tag": body["provider"]["only"][0]})
                    n = len(inner.calls)
                if n >= 3:
                    return came(402, error_body=json.dumps({"error": {"code": 402, "message": "Insufficient credits"}}))
                return Fake.__call__(Fake(), url, key, body, **k)

        _, rows, manifest, _ = self.go(NoCredit())
        plan = run.plan(PROTOCOL, {"a/m": LISTING}, SLOT, SALT["value"])
        self.assertLess(len(rows), plan["requests"])
        self.assertLessEqual(sum(1 for r in rows if r["outcome"] == "account_refused"), PROTOCOL["parallel"])
        self.assertEqual(manifest["stopped"], "the router refused the paying account")
        self.assertTrue(any(n["why"] == "the router refused the paying account" for n in manifest["not_run"]))
        self.assertIn("refused the paying account", " ".join(manifest["void"]))

    def test_one_endpoint_answering_with_a_bare_refusal_page_neither_stops_the_slot_nor_voids_it(self):
        class Page(Fake):
            def __call__(inner, url, key, body, **k):
                if body["provider"]["only"][0] == "beta":
                    return came(403, error_body="<html><body><h1>403 Forbidden</h1></body></html>")
                return Fake.__call__(inner, url, key, body, **k)

        _, rows, manifest, _ = self.go(Page())
        self.assertEqual(len(rows), manifest["planned_requests"])
        self.assertEqual({r["outcome"] for r in rows if r["tag"] == "beta"}, {"rejected"})
        self.assertTrue(all(r["outcome"] == "answered" for r in rows if r["tag"] != "beta"))
        self.assertEqual((manifest["stopped"], manifest["void"]), (None, []))

    def test_a_suspension_voids_the_slot(self):
        wall, mono, ticks = [1000.0], [50.0], []

        def walls():
            ticks.append(1)
            wall[0] += 900.0 if len(ticks) == 4 else 0.5
            return wall[0]

        def monos():
            mono[0] += 0.5
            return mono[0]

        with mock.patch.object(run, "_wall", walls), mock.patch.object(run, "_mono", monos):
            _, rows, manifest, _ = self.go(Fake())
        self.assertGreaterEqual(sum(1 for r in rows if r["outcome"] == "client_suspended"), 1)
        self.assertIn("suspended", " ".join(manifest["void"]))

    def session(self, rows, tag):
        return [(r["turn"], r["label"], r["outcome"]) for r in sorted(rows, key=lambda r: r["turn"]) if r["tag"] == tag and r["workload"] == "long_session"]

    def first_turn_of_the_session(self, fake, body):
        """Whether this is the first request of the long session that this stand-in sees for its endpoint."""
        tag = body["provider"]["only"][0]
        return "register below" in body["messages"][0]["content"] and not any(
            c["tag"] == tag and "register below" in c["body"]["messages"][0]["content"] for c in fake.calls)

    def test_a_later_turn_is_only_called_cached_when_the_endpoint_answered_an_earlier_turn_of_the_session(self):
        test = self

        class FirstRefused(Fake):
            def __call__(inner, url, key, body, **k):
                if body["provider"]["only"][0] == "beta" and test.first_turn_of_the_session(inner, body):
                    with inner.lock:
                        inner.calls.append({"tag": "beta", "body": body})
                    return came(429, retry_after="1", error_body=json.dumps({"error": {"metadata": {"provider_name": "Beta"}}}))
                return Fake.__call__(inner, url, key, body, **k)

        _, rows, _, _ = self.go(FirstRefused())
        labels = [t["label"] for t in turns_of("beta", "long_session")]
        self.assertEqual((labels[0], set(labels[1:])), ("long_context", {"cached_turn"}))
        self.assertEqual(self.session(rows, "beta"), [(0, "long_context", "rate_limited"), (1, "long_context", "answered")] + [
            (i, "cached_turn", "answered") for i in range(2, len(labels))])
        self.assertEqual(self.session(rows, "alpha"), [(0, "long_context", "answered")] + [(i, "cached_turn", "answered") for i in range(1, len(labels))])

    def test_a_turn_that_began_and_was_cut_off_does_not_make_the_next_turn_a_cached_one(self):
        test = self

        class FirstCut(Fake):
            def __call__(inner, url, key, body, **k):
                first = body["provider"]["only"][0] == "beta" and test.first_turn_of_the_session(inner, body)
                got = Fake.__call__(inner, url, key, body, **k)
                if first:
                    got["lines"] = got["lines"][:2]   # the reply began, and the stream ended without finishing
                return got

        _, rows, _, _ = self.go(FirstCut())
        got = self.session(rows, "beta")
        self.assertEqual(got[0], (0, "long_context", "cut_off"))
        self.assertIsNotNone(next(r for r in rows if r["tag"] == "beta" and r["workload"] == "long_session" and r["turn"] == 0)["first_token"])
        self.assertEqual(got[1], (1, "long_context", "answered"))
        self.assertEqual({label for _, label, _ in got[2:]}, {"cached_turn"})

    def test_failing_to_reach_the_router_voids_the_slot(self):
        class Unreachable(Fake):
            def __call__(inner, url, key, body, **k):
                if body["provider"]["only"][0] == "beta" and "tools" not in body:
                    return came(None, failure="connect")
                return Fake.__call__(inner, url, key, body, **k)

        _, rows, manifest, _ = self.go(Unreachable())
        self.assertGreaterEqual(sum(1 for r in rows if r["outcome"] == "client_failure"), 1)
        self.assertIn("could not reach the router", " ".join(manifest["void"]))

    def test_many_requests_to_several_providers_cut_within_two_seconds_are_the_measuring_sides_break_and_one_providers_cuts_are_its_own(self):
        def cut(at, provider, elapsed=1.0, failure="transport"):
            return {"failure": failure, "started_utc": "2026-12-25T01:10:%06.3fZ" % at, "elapsed": elapsed, "provider": provider}
        five = [cut(0.0, "A"), cut(0.4, "A"), cut(0.9, "B"), cut(1.5, "C"), cut(2.0, "C")]
        self.assertEqual((run.BURST_REQUESTS, run.BURST_PROVIDERS, run.BURST_SECONDS), (5, 3, 2.0))
        self.assertEqual(run.transport_bursts(five), [{"at_utc": "2026-12-25T01:10:01.000Z", "requests": 5, "providers": 3}])
        self.assertEqual(run.transport_bursts(reversed(five)), run.transport_bursts(five))
        self.assertEqual(run.transport_bursts(five[:4]), [])                                                                 # four requests
        self.assertEqual(run.transport_bursts([dict(r, provider="A" if r["provider"] == "C" else r["provider"]) for r in five]), [])   # two providers
        self.assertEqual(run.transport_bursts(five[:4] + [cut(2.1, "C")]), [])                                               # the fifth broke 2.1 s after the first
        self.assertEqual(run.transport_bursts([dict(r, failure="timeout") for r in five]), [])                               # silence is not a cut connection
        self.assertEqual(run.transport_bursts([dict(r, failure=None) for r in five]), [])
        self.assertEqual(run.transport_bursts([dict(r, elapsed=None) for r in five]), [])
        # what counts is the moment a request broke, not the moment it was sent
        apart = [cut(0.0, "A", 20.0), cut(5.0, "A", 15.0), cut(10.0, "B", 10.5), cut(15.0, "C", 5.2), cut(19.0, "D", 1.9)]
        self.assertEqual(run.transport_bursts(apart), [{"at_utc": "2026-12-25T01:10:20.000Z", "requests": 5, "providers": 4}])
        self.assertEqual(run.transport_bursts([cut(0.0, "A"), cut(0.1, "B"), cut(0.2, "C"), cut(0.3, "D"), cut(0.4, "E"), cut(5.0, "A")]),
                         [{"at_utc": "2026-12-25T01:10:01.000Z", "requests": 5, "providers": 5}])
        twice = five + [cut(30.0 + r, p) for r, p in ((0.0, "A"), (0.1, "B"), (0.2, "C"), (0.3, "D"), (0.4, "E"), (0.5, "F"))]
        self.assertEqual([(b["requests"], b["providers"]) for b in run.transport_bursts(twice)], [(5, 3), (6, 6)])
        base = {"slot": SLOT, "state": "complete", "outcomes": {"answered": 90, "transport_error": 5}, "pilot": False,
                "started_utc": "2026-12-25T01:00:40Z", "finished_utc": "2026-12-25T01:22:10Z"}
        self.assertEqual(run.voids(dict(base, transport_bursts=[])), [])
        self.assertEqual(run.voids(base), [])
        why = run.voids(dict(base, transport_bursts=run.transport_bursts(twice)))
        self.assertEqual(len(why), 1)
        self.assertIn("own connection broke (5 requests to 3 providers failed by a transport error within 2 seconds", why[0])
        self.assertIn("1 more", why[0])

    def test_a_break_of_the_measuring_machines_own_connection_is_recorded_voids_the_slot_and_can_be_worked_out_again_from_the_rows(self):
        class Blip(Fake):
            def __call__(inner, url, key, body, **k):
                tag = body["provider"]["only"][0]
                with inner.lock:
                    first = not any(c["tag"] == tag for c in inner.calls)
                    if first:
                        inner.calls.append({"tag": tag, "body": body})
                if first:
                    return came(200, [(0.2, ": keep-alive")], failure="transport")   # every request in flight is cut at the same moment
                return Fake.__call__(inner, url, key, body, **k)

        _, rows, manifest, _ = self.go(Blip(), protocol=dict(PROTOCOL, parallel=5), listing=WIDE)
        cut = [r for r in rows if r["failure"] == "transport"]
        self.assertEqual((len(cut), {r["outcome"] for r in cut}, len({r["provider"] for r in cut})), (5, {"transport_error"}, 4))
        self.assertEqual([(b["requests"], b["providers"]) for b in manifest["transport_bursts"]], [(5, 4)])
        self.assertRegex(manifest["transport_bursts"][0]["at_utc"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z$")
        self.assertEqual(run.transport_bursts(rows), manifest["transport_bursts"])
        self.assertIn("own connection broke", " ".join(manifest["void"]))

        class Flaky(Fake):
            def __call__(inner, url, key, body, **k):
                if PROVIDERS[body["provider"]["only"][0]] == "Alpha":
                    return came(None, failure="transport")
                return Fake.__call__(inner, url, key, body, **k)

        _, rows, manifest, _ = self.go(Flaky(), protocol=dict(PROTOCOL, parallel=5), listing=WIDE)
        self.assertEqual({r["outcome"] for r in rows if r["provider"] == "Alpha"}, {"transport_error"})
        self.assertGreater(sum(1 for r in rows if r["failure"] == "transport"), run.BURST_REQUESTS)
        self.assertEqual((manifest["transport_bursts"], manifest["void"]), ([], []))

    def test_one_endpoints_unreadable_replies_never_void_a_slot_but_many_endpoints_at_once_do(self):
        def breaks(tags):
            class Breaks(Fake):
                def __call__(inner, url, key, body, **k):
                    got = Fake.__call__(inner, url, key, body, **k)
                    if body["provider"]["only"][0] in tags and "response_format" in body:
                        got["lines"] = [(0.2, sse({"choices": [{"delta": {"content": "{"}}]}))] + got["lines"][1:]
                    return got
            return Breaks()

        real = workloads.check

        def check(turn, reply):
            if reply.get("text", "").startswith("{ "):
                raise RecursionError("too deep")
            return real(turn, reply)

        with mock.patch.object(workloads, "check", check):
            _, rows, manifest, _ = self.go(breaks(("alpha",)))
        bad = [r for r in rows if r["outcome"] == "unreadable"]
        structured = sum(1 for turns in cells_of("alpha") for turn in turns if "response_format" in turn)
        self.assertEqual(({r["tag"] for r in bad}, len(bad)), ({"alpha"}, structured))
        self.assertTrue(all(r["raw"] for r in bad))
        self.assertEqual(manifest["void"], [])
        self.assertEqual(manifest["unreadable_providers"], ["Alpha"])
        many = {"answered": 94, "unreadable": 6}
        self.assertIn("could not read 6 of 100 replies from 3 providers", " ".join(run.voids(dict(manifest, outcomes=many, unreadable_providers=["A", "B", "C"]))))
        self.assertEqual(run.voids(dict(manifest, outcomes=many, unreadable_providers=["A", "B"])), [])
        self.assertEqual(run.voids(dict(manifest, outcomes={"answered": 95, "unreadable": 5}, unreadable_providers=["A", "B", "C"])), [])

    def test_a_charge_nobody_reported_still_counts_towards_the_spending_limit_at_the_listed_price(self):
        class NoCharge(Fake):
            def __call__(inner, url, key, body, **k):
                got = Fake.__call__(inner, url, key, body, **k)
                usage = {"prompt_tokens": 1000000, "completion_tokens": 100000, "cost": float("nan")}
                got["lines"] = got["lines"][:2] + [(1.0, sse({"choices": [{"delta": {}, "finish_reason": "stop"}], "usage": usage})), (1.0, sse("[DONE]"))]
                return got

        protocol = dict(PROTOCOL, max_usd_per_slot=3.0)
        _, rows, manifest, _ = self.go(NoCharge(), protocol=protocol)
        plan = run.plan(protocol, {"a/m": LISTING}, SLOT, SALT["value"])
        self.assertLess(len(rows), plan["requests"])
        self.assertEqual(manifest["stopped"], "spending limit")
        self.assertTrue(all(r["charged_usd"] is None for r in rows))
        self.assertGreater(manifest["spent_usd"], 3.0)
        self.assertEqual(manifest["charged_usd"], 0.0)

    def test_a_reply_that_reports_neither_a_charge_nor_its_tokens_counts_for_the_most_its_request_could_cost(self):
        """The last step of the spending count. A reply came and nobody said what it cost or how many tokens it used: it
        counts for its whole request at the listed price with its output limit used in full. A request that brought no
        reply counts for nothing. Without this an endpoint that reports nothing would never move the limit."""
        class Silent(Fake):
            def __call__(inner, url, key, body, **k):
                got = Fake.__call__(inner, url, key, body, **k)
                got["lines"] = got["lines"][:2] + [(1.0, sse({"choices": [{"delta": {}, "finish_reason": "stop"}]})), (1.0, sse("[DONE]"))]
                return got

        plan = run.plan(PROTOCOL, {"a/m": LISTING}, SLOT, SALT["value"])
        _, rows, manifest, _ = self.go(Silent())
        self.assertEqual(len(rows), plan["requests"])
        self.assertTrue(all(r["status"] == 200 and r["charged_usd"] is None and r["listed_usd"] is None for r in rows))
        self.assertEqual(manifest["charged_usd"], 0.0)
        self.assertAlmostEqual(manifest["spent_usd"], plan["upper_usd"], places=3)       # every request at the most it could cost: the plan's upper figure
        self.assertGreater(manifest["spent_usd"], 0.01)
        _, rows, manifest, _ = self.go(Silent(), pilot=True, max_usd=plan["upper_usd"] / 2)
        self.assertEqual(manifest["stopped"], "spending limit")                           # so such replies do reach the limit
        self.assertLess(len(rows), plan["requests"])
        row, turn = universe.endpoints(LISTING)[0], turns_of("alpha", "chat_short")[0]
        most = run._cost(row, [turn], 1.0)
        self.assertGreater(most, 0)
        self.assertEqual(run._spent({"status": 200, "charged_usd": None, "listed_usd": None}, row, turn), most)
        self.assertEqual(run._spent({"status": 200, "charged_usd": float("nan"), "listed_usd": True}, row, turn), most)
        self.assertEqual(run._spent({"status": 429, "charged_usd": None, "listed_usd": None}, row, turn), 0.0)      # refused: nothing was made
        self.assertEqual(run._spent({"status": None, "failure": "connect", "charged_usd": None, "listed_usd": None}, row, turn), 0.0)
        self.assertEqual(run._spent({"status": 200, "charged_usd": None, "listed_usd": 0.25}, row, turn), 0.25)   # the listed price of the tokens, when they are reported
        self.assertEqual(run._spent({"status": 200, "charged_usd": 0.5, "listed_usd": 0.25}, row, turn), 0.5)     # the charge, when there is one

    def test_the_number_of_workers_is_one_constant_which_is_the_frozen_protocol_s(self):
        """A protocol that states no `parallel` gets the same pool the frozen protocol states, in the manifest and in the pool itself."""
        from provbench import freeze
        self.assertEqual((run.PARALLEL, REAL["parallel"]), (freeze.PARALLEL, freeze.PARALLEL))
        made = []

        class Pool(run.ThreadPoolExecutor):
            def __init__(inner, max_workers=None, **more):
                made.append(max_workers)
                super().__init__(max_workers=max_workers, **more)

        unstated = {k: v for k, v in PROTOCOL.items() if k != "parallel"}
        with mock.patch.object(run, "ThreadPoolExecutor", Pool):
            _, rows, manifest, _ = self.go(Fake(), protocol=unstated)
            self.assertEqual((manifest["parallel"], made), (run.PARALLEL, [run.PARALLEL]))
            _, rows, manifest, _ = self.go(Fake(), protocol=dict(PROTOCOL, parallel=3))
            self.assertEqual((manifest["parallel"], made), (3, [run.PARALLEL, 3]))

    def test_a_published_slot_is_void_when_it_started_late_or_ran_past_its_hour_and_a_trial_is_not(self):
        base = {"slot": SLOT, "state": "complete", "outcomes": {"answered": 9}, "pilot": False,
                "started_utc": "2026-12-25T01:00:40Z", "finished_utc": "2026-12-25T01:22:10Z"}
        self.assertEqual(run.voids(base), [])
        self.assertIn("started 180 seconds after its hour began", " ".join(run.voids(dict(base, started_utc="2026-12-25T01:03:00Z"))))
        self.assertIn("past its hour", " ".join(run.voids(dict(base, finished_utc="2026-12-25T02:00:05Z"))))
        self.assertIn("another hour", " ".join(run.voids(dict(base, started_utc="2026-12-25T00:59:58Z"))))
        self.assertEqual(run.voids(dict(base, pilot=True, started_utc="2026-12-25T01:42:06Z", finished_utc="2026-12-25T02:10:00Z")), [])
        self.assertIn("did not finish", " ".join(run.voids(dict(base, state="running", finished_utc=None))))
        self.assertEqual(run.voids(dict(base, started_utc="2026-12-25T01:00:40.250Z")), [])
        # the command may be stamped in time and its first request still leave late: that is void as well
        self.assertEqual(run.voids(dict(base, first_request_utc="2026-12-25T01:02:00Z")), [])
        self.assertIn("started 125 seconds after its hour began", " ".join(run.voids(dict(base, first_request_utc="2026-12-25T01:02:05Z"))))
        self.assertIn("another hour", " ".join(run.voids(dict(base, first_request_utc="2026-12-25T02:00:01Z"))))

    def test_a_slot_that_is_not_a_pilot_cannot_start_unless_the_protocol_is_frozen_with_everything_stated(self):
        self.assertIsNone(run.unfrozen(PROTOCOL))
        unstated = [("status", "draft"), ("operator", None), ("operator", {"name": "Alpha Labs", "tags": []}), ("operator", {"name": "", "tags": ["alpha"]}),
                    ("operator", "Alpha Labs"), ("window", None), ("window", {"first_hour": "soon", "hours": 336}), ("window", {"first_hour": "2026-12-21T00"}),
                    ("vantage", None), ("vantage", ""), ("max_usd_per_slot", None), ("max_usd_per_slot", 0), ("draw_of", None), ("draw_of", 0)]
        for name, value in unstated:
            protocol, fake, out = dict(PROTOCOL, **{name: value}), Fake(), tempfile.mkdtemp()
            self.assertIn(name.split("_")[0], run.unfrozen(protocol), (name, value))
            with self.assertRaises(run.Refused, msg=(name, value)):
                run.run_slot(protocol, {"a/m": LISTING}, SLOT, "sk-secret", out, SALT, send=fake)
            self.assertEqual((fake.calls, os.listdir(out)), ([], []))
        draft = dict(PROTOCOL, status="draft", operator=None, window=None, max_usd_per_slot=None)
        _, rows, trial, _ = self.go(Fake(), protocol=draft, pilot=True, max_usd=5.0)
        self.assertEqual((trial["pilot"], trial["void"], trial["max_usd"], len(rows)), (True, [], 5.0, trial["planned_requests"]))

    def test_a_frozen_protocol_states_the_window_its_release_day_gives_and_the_one_draw(self):
        """Forgery H2: a window shortened, or moved, so that a bad hour lies outside it; a draw of one hour in 24. Neither
        is a choice: the window is the 14 days that begin at 00:00 UTC on the first Monday at least 14 days after the day
        the protocol was released, and one hour in 12 is a slot. The freeze writes that; the runner did not ask whether a
        protocol that says "frozen" still states it. The freeze reads this file, so its rule is stated here a second
        time: the two are held equal."""
        from provbench import freeze
        self.assertEqual((run.NOTICE_DAYS, run.WINDOW_DAYS, run.DRAW_OF), (freeze.NOTICE_DAYS, freeze.DAYS, freeze.DRAW_OF))
        self.assertEqual((run.NOTICE_DAYS, run.WINDOW_DAYS, run.DRAW_OF, REAL["draw_of"]), (14, 14, 12, 12))
        for i in range(800):                                                      # every day of the week, over the end of a month, of a year and of a leap February
            day = (datetime.date(2026, 11, 1) + datetime.timedelta(days=i)).isoformat()
            self.assertEqual(run.first_hour(day), freeze.first_hour(day), day)
        self.assertEqual([run.first_hour(day) for day in ("2026-12-07", "2026-12-08", "2026-12-01", "soon", None, "2026-13-01", "2026-12-07T00")],
                         ["2026-12-21T00", "2026-12-28T00", "2026-12-21T00", None, None, None, None])
        self.assertEqual((PROTOCOL["release_day"], PROTOCOL["window"], PROTOCOL["draw_of"]), ("2026-12-07", {"first_hour": "2026-12-21T00", "hours": 336}, 12))
        self.assertIsNone(run.unfrozen(PROTOCOL))
        rule = "336 hours from 2026-12-21T00, the 14 days that begin at 00:00 UTC on the first Monday at least 14 days after 2026-12-07"
        wrong = [({"window": {"first_hour": "2026-12-21T00", "hours": 320}}, "the protocol's window (320 hours from 2026-12-21T00) is not the one its release day gives: " + rule),
                 ({"window": {"first_hour": "2026-12-28T00", "hours": 336}}, "the protocol's window (336 hours from 2026-12-28T00) is not the one its release day gives: " + rule),
                 ({"window": {"first_hour": "2026-12-21T01", "hours": 336}}, "the protocol's window (336 hours from 2026-12-21T01) is not the one its release day gives: " + rule),
                 ({"window": {"first_hour": "2026-12-21T00", "hours": 337}}, "the protocol's window (337 hours from 2026-12-21T00) is not the one its release day gives: " + rule),
                 ({"release_day": "2026-12-08"}, "the protocol's window (336 hours from 2026-12-21T00) is not the one its release day gives: 336 hours from 2026-12-28T00, "
                                                 "the 14 days that begin at 00:00 UTC on the first Monday at least 14 days after 2026-12-08"),
                 ({"release_day": None}, "the protocol does not state the day it was released (`release_day`), which fixes its window"),
                 ({"release_day": "soon"}, "the protocol does not state the day it was released (`release_day`), which fixes its window"),
                 ({"draw_of": 24}, "the protocol draws one hour in 24 (`draw_of`), and one hour in 12 is a slot"),
                 ({"draw_of": 1}, "the protocol draws one hour in 1 (`draw_of`), and one hour in 12 is a slot")]
        for change, why in wrong:
            protocol, fake, out = dict(PROTOCOL, **change), Fake(), tempfile.mkdtemp()
            self.assertEqual(run.unfrozen(protocol), why)
            with self.assertRaises(run.Refused) as caught:                        # no slot runs under it, and the hourly command writes no line
                run.run_slot(protocol, {"a/m": LISTING}, SLOT, "sk-secret", out, SALT, send=fake)
            self.assertEqual(str(caught.exception), why)
            with self.assertRaises(run.Refused) as caught:
                run.hourly(protocol, out, "sk-secret", salt=lambda hour: SALT, listing=lambda router, model: LISTING, credit=lambda router, key: 100.0, send=fake)
            self.assertEqual(str(caught.exception), why)
            self.assertEqual((fake.calls, os.listdir(out)), ([], []))
        # a trial is not held to it: a pilot runs under a draft, which has neither a release day nor a window
        _, rows, trial, _ = self.go(Fake(), protocol=dict(PROTOCOL, status="draft", release_day=None, window=None, draw_of=24), pilot=True, max_usd=5.0)
        self.assertEqual((trial["pilot"], trial["void"], len(rows)), (True, [], trial["planned_requests"]))

    def refused(self, why, protocol=PROTOCOL, salt=SALT, **more):
        """A slot that must be refused: nothing is sent and nothing is written. Fails when it ran."""
        fake, out = Fake(), tempfile.mkdtemp()
        with self.assertRaises(run.Refused) as caught:
            run.run_slot(protocol, {"a/m": LISTING}, SLOT, "sk-secret", out, salt, send=fake, **more)
        self.assertIn(why, str(caught.exception))
        self.assertEqual((fake.calls, os.listdir(out)), ([], []))

    def test_a_slot_that_is_not_a_pilot_runs_only_in_an_hour_that_the_draw_made_a_slot_and_that_is_inside_the_window(self):
        self.assertEqual((run.due(SALT, 12), run.due(IDLE, 12)), (True, False))
        self.refused("not a slot", salt=IDLE)
        self.assertEqual((run.unfrozen(LATER), run.unfrozen(EARLIER)), (None, None))
        self.refused("window", protocol=LATER)                                         # the window opens three days after this hour
        self.refused("window", protocol=EARLIER)                                       # the window ended four days before it
        # the window's first and its last hour are in it; the hour before and the hour after are not
        self.assertEqual([bool(run.in_window(PROTOCOL, hour)) for hour in ("2026-12-20T23", "2026-12-21T00", "2027-01-03T23", "2027-01-04T00")], [False, True, True, False])
        _, _, edge, _ = self.go(Fake())
        self.assertEqual(edge["void"], [])
        trial = run.run_slot(PROTOCOL, {"a/m": LISTING}, SLOT, "sk-secret", tempfile.mkdtemp(), IDLE, send=Fake(), pilot=True, max_usd=5.0, sleep=lambda seconds: None)
        self.assertEqual((trial["draw"], trial["void"]), (None, []))

    def test_the_spending_limit_of_a_slot_is_the_protocols_and_must_cover_the_most_the_slot_can_cost(self):
        upper = run.plan(PROTOCOL, {"a/m": LISTING}, SLOT, SALT["value"])["upper_usd"]
        self.assertGreater(upper, 0.01)
        self.refused("can cost", protocol=dict(PROTOCOL, max_usd_per_slot=upper - 0.01))
        _, _, enough, _ = self.go(Fake(), protocol=dict(PROTOCOL, max_usd_per_slot=upper))
        self.assertEqual((enough["max_usd"], enough["void"]), (upper, []))
        self.refused("cannot be set", max_usd=40.0)
        _, _, same, _ = self.go(Fake(), max_usd=50.0)
        self.assertEqual(same["max_usd"], 50.0)

    def test_the_start_is_stamped_when_the_command_starts_and_a_first_request_that_would_leave_late_is_never_sent(self):
        self.assertIsNone(run.late(SLOT, "2026-12-25T01:02:00Z"))
        self.assertIn("began 121 seconds ago", run.late(SLOT, "2026-12-25T01:02:01Z"))
        self.assertIn("not the current hour", run.late(SLOT, "2026-12-25T02:00:10Z"))
        self.assertIn("not the current hour", run.late(SLOT, "2026-12-25T00:59:59Z"))
        _, _, manifest, _ = self.go(Fake(), started="2026-12-25T01:00:02Z")
        self.assertEqual((manifest["started_utc"], manifest["first_request_utc"], manifest["void"]), ("2026-12-25T01:00:02Z", "2026-12-25T01:00:30Z", []))
        with mock.patch.object(run, "_utc", lambda: "2026-12-25T01:02:25Z"):   # the command started in time; what came before the first request took it past 120 s
            self.refused("began 145 seconds ago", started="2026-12-25T01:01:59Z")
            _, rows, trial, _ = self.go(Fake(), pilot=True)
        self.assertEqual((len(rows), trial["void"]), (trial["planned_requests"], []))

    def test_a_fault_in_the_measuring_code_voids_the_slot(self):
        class Breaks(Fake):
            def __call__(inner, url, key, body, **k):
                if body["provider"]["only"][0] == "beta":
                    raise ValueError("boom")
                return Fake.__call__(inner, url, key, body, **k)

        _, rows, manifest, _ = self.go(Breaks())
        self.assertEqual({r["outcome"] for r in rows if r["tag"] == "beta"}, {"harness_error"})
        self.assertIn("measuring code", " ".join(manifest["void"]))

    def test_requests_the_paying_accounts_settings_block_void_a_published_slot_but_not_a_trial(self):
        blocked = json.dumps({"error": {"code": 404, "message": "none", "metadata": {"ineligibility_reasons": [{"reason": "paid-model-training-violation-by-account"}]}}})

        class Policy(Fake):
            def __call__(inner, url, key, body, **k):
                if body["provider"]["only"][0] == "beta":
                    return came(404, error_body=blocked)
                return Fake.__call__(inner, url, key, body, **k)

        _, _, published, _ = self.go(Policy())
        self.assertIn("settings", " ".join(published["void"]))
        _, _, trial, _ = self.go(Policy(), pilot=True)
        self.assertEqual(trial["void"], [])

    def test_an_endpoint_that_rate_limits_is_left_alone_for_the_time_it_asks_before_its_next_request(self):
        _, rows, manifest, _ = self.go(Fake(refuse=("alpha",)))
        limited = [r for r in rows if r["outcome"] == "rate_limited"]
        self.assertEqual((len(limited), self.slept.count(3.0)), (PER_ENDPOINT, PER_ENDPOINT - 1))    # before each next request: none after its last
        self.assertEqual(set(self.slept), {3.0, run.TURN_GAP})
        self.assertEqual(run.pause("900"), run.LONGEST_PAUSE)
        self.assertEqual(run.pause(None), run.PAUSE_AFTER_429)
        self.assertEqual(run.pause("soon"), run.PAUSE_AFTER_429)
        self.assertEqual(manifest["void"], [])

    def test_a_rate_limit_that_names_no_provider_counts_against_the_endpoint_and_still_gets_its_pause(self):
        class Unnamed(Fake):
            def __call__(inner, url, key, body, **k):
                if body["provider"]["only"][0] == "beta":
                    return came(429, retry_after="7", error_body=json.dumps({"error": {"code": 429, "message": "Rate limit exceeded"}}))
                return Fake.__call__(inner, url, key, body, **k)

        _, rows, manifest, _ = self.go(Unnamed())
        mine = [r for r in rows if r["tag"] == "beta"]
        self.assertEqual(({r["outcome"] for r in mine}, {r["correct"] for r in mine}), ({"rejected"}, {False}))
        self.assertEqual(self.slept.count(7.0), len(mine) - 1)
        self.assertEqual(manifest["void"], [])

    def test_endpoints_a_reply_cannot_tell_apart_and_where_the_slot_ran_are_saved(self):
        _, _, manifest, _ = self.go(Fake())
        self.assertEqual(manifest["look_alikes"], {"a/m": []})
        self.assertIn("utc_offset_hours", manifest["vantage"])
        self.assertEqual(manifest["vantage"]["stated"], "a test bench in a made-up place")


def signed(due=True, of=12):
    """A salt as the beacon gives one, the SHA-256 of a signature, under which the hour is, or is not, a slot when one
    hour in `of` is. The verifier works the salt out again from the signature, so this one holds under it."""
    for i in range(256):
        signature = ("%02x" % i) * 48
        value = hashlib.sha256(bytes.fromhex(signature)).hexdigest()
        if run.due({"value": value}, of) == due:
            return {"value": value, "round": run.beacon_round(SLOT), "signature": signature, "source": "test beacon"}


def salt_for(due, of=12):
    """A made-up salt under which the hour is, or is not, a slot when one hour in `of` is."""
    for i in range(10000):
        value = hashlib.sha256(b"%d" % i).hexdigest()
        if (int(hashlib.sha256(("due|" + value).encode()).hexdigest()[:8], 16) % of == 0) == due:
            return {"value": value, "round": run.beacon_round(SLOT), "signature": "sig-%d" % i, "source": "test beacon"}


class Hours(unittest.TestCase):
    """The command that is started every hour: one line per hour in the log of hours, and a slot only when the draw says so."""

    def setUp(self):
        self.now, self.out, self.fake = [HOUR + 7], tempfile.mkdtemp(), Fake()
        clock = mock.patch.object(run, "_utc", lambda: stamp(self.now[0]))
        clock.start()
        self.addCleanup(clock.stop)
        self.salt = dict(SALT, round=run.beacon_round(SLOT))

    def hourly(self, protocol=PROTOCOL, key="sk-secret", **more):
        more.setdefault("salt", lambda hour: self.salt)
        more.setdefault("listing", lambda router, model: LISTING)
        more.setdefault("credit", lambda router, key: 100.0)
        more.setdefault("send", self.fake)
        more.setdefault("sleep", lambda seconds: None)
        return run.hourly(protocol, self.out, key, **more)

    def log(self):
        path = os.path.join(self.out, "hours.jsonl")
        if not os.path.exists(path):
            return None
        with open(path) as f:
            return [json.loads(line) for line in f]

    def nothing_ran(self):
        self.assertEqual((self.fake.calls, os.path.exists(os.path.join(self.out, SLOT))), ([], False))

    def test_an_hour_is_a_slot_when_the_public_draw_says_so_which_is_one_hour_in_twelve(self):
        salts = [{"value": hashlib.sha256(b"hour %d" % i).hexdigest(), "round": 100 + i, "signature": "s"} for i in range(2400)]
        for salt in salts[:50]:
            value = int(hashlib.sha256(("due|" + salt["value"]).encode()).hexdigest()[:8], 16)
            self.assertEqual(run.draw(salt, 12), {"round": salt["round"], "value": value, "of": 12})
            self.assertEqual(run.due(salt, 12), value % 12 == 0)
        self.assertTrue(140 < sum(run.due(salt, 12) for salt in salts) < 260)   # 200 expected of 2,400
        self.assertTrue(all(run.due(salt, 1) for salt in salts[:50]))
        self.assertEqual((run.due(salt_for(True), 12), run.due(salt_for(False), 12)), (True, False))
        self.assertEqual(REAL["draw_of"], 12)

    def test_an_hour_that_is_not_due_gets_its_line_in_the_log_and_nothing_else_happens(self):
        self.salt, asked = salt_for(False), []
        line, manifest = self.hourly(dict(PROTOCOL, draw_of=12), listing=lambda router, model: asked.append(model), credit=lambda router, key: asked.append("credit"))
        value = int(hashlib.sha256(("due|" + self.salt["value"]).encode()).hexdigest()[:8], 16)
        self.assertEqual(line, {"hour": SLOT, "round": run.beacon_round(SLOT), "signature": self.salt["signature"], "salt": self.salt["value"], "value": value,
                                "of": 12, "due": False, "checked_utc": stamp(HOUR + 7), "in_window": True, "started": False, "error": None})
        self.assertNotEqual(value % 12, 0)
        self.assertEqual((manifest, asked, self.log()), (None, [], [line]))
        self.nothing_ran()

    def test_a_due_hour_inside_the_window_gets_its_line_and_its_slot_and_the_manifest_carries_the_draw(self):
        line, manifest = self.hourly()
        value = int(hashlib.sha256(("due|" + SALT["value"]).encode()).hexdigest()[:8], 16)
        self.assertEqual(line, {"hour": SLOT, "round": run.beacon_round(SLOT), "signature": "sig", "salt": SALT["value"], "value": value, "of": 12, "due": True,
                                "checked_utc": stamp(HOUR + 7), "in_window": True, "started": True, "error": None})
        self.assertEqual((self.log()[0], len(self.log())), (line, 2))
        self.assertEqual(manifest["draw"], {"round": run.beacon_round(SLOT), "value": value, "of": 12})
        self.assertNotEqual(value, value % 12)                                 # the number drawn is written, not its remainder
        self.assertEqual((manifest["pilot"], manifest["started_utc"], manifest["max_usd"], manifest["void"]), (False, stamp(HOUR + 7), 50.0, []))
        self.assertEqual((manifest["requests"], len(self.fake.calls)), (manifest["planned_requests"], manifest["planned_requests"]))
        with open(os.path.join(self.out, SLOT, "manifest.json")) as f:
            self.assertEqual(json.load(f), manifest)

    def test_a_slot_runs_for_a_draw_of_one_in_twelve_when_the_hours_salt_is_due(self):
        self.salt = salt_for(True)
        line, manifest = self.hourly(dict(PROTOCOL, draw_of=12), send=plain)
        self.assertEqual((line["due"], line["started"], line["value"] % 12, manifest["draw"]["of"]), (True, True, 0, 12))
        drawn = int(hashlib.sha256(("due|" + self.salt["value"]).encode()).hexdigest()[:8], 16)
        self.assertGreater(drawn, 11)                                          # the number itself, of which 0 is only the remainder
        self.assertEqual((line["value"], line["of"], manifest["draw"]["value"]), (drawn, 12, drawn))
        self.assertEqual((manifest["requests"], manifest["void"]), (manifest["planned_requests"], []))

    def test_the_line_is_in_the_log_before_the_first_request_so_a_slot_that_dies_has_left_its_trace(self):
        seen = []

        def send(url, key, body, **k):
            seen.append(self.log())
            raise KeyboardInterrupt()

        with self.assertRaises(KeyboardInterrupt):
            self.hourly(dict(PROTOCOL, parallel=1), send=send)
        self.assertEqual([(line["hour"], line["started"]) for line in seen[0]], [(SLOT, True)])
        with open(os.path.join(self.out, SLOT, "manifest.json"), "rb") as f:
            left = f.read()
        after = self.log()
        self.assertEqual((after[:1], len(after)), (seen[0], 2))
        self.assertEqual((json.loads(left)["state"], after[1]["hour"], after[1]["finished"], after[1]["manifest_sha256"]),
                         ("failed", SLOT, True, hashlib.sha256(left).hexdigest()))     # what it left is digested as it was left

    def test_a_due_hour_outside_the_window_is_logged_and_not_run(self):
        line, manifest = self.hourly(LATER)
        self.assertEqual((line["due"], line["in_window"], line["started"], line["error"], manifest), (True, False, False, None, None))
        self.assertEqual(self.log(), [line])
        self.nothing_ran()

    def test_a_draw_that_could_not_be_fetched_is_logged_with_its_error_and_whether_the_hour_was_due_stays_unknown(self):
        def no_beacon(hour):
            raise run.Refused("the randomness beacon has no round for slot %s yet, or could not be reached (URLError)" % hour)
        line, manifest = self.hourly(salt=no_beacon)
        self.assertEqual(line, {"hour": SLOT, "round": run.beacon_round(SLOT), "signature": None, "salt": None, "value": None, "of": 12, "due": None,
                                "checked_utc": stamp(HOUR + 7), "in_window": True, "started": False,
                                "error": "the randomness beacon has no round for slot %s yet, or could not be reached (URLError)" % SLOT})
        self.assertEqual((manifest, self.log()), (None, [line]))
        self.nothing_ran()

    def test_a_beacon_reply_whose_salt_is_not_the_hash_of_its_signature_is_a_failed_fetch_and_no_slot_starts(self):
        forged = {"round": run.beacon_round(SLOT), "randomness": hashlib.sha256(b"picked").hexdigest(), "signature": "8f" * 48}
        line, manifest = self.hourly(salt=lambda hour: run.fetch_salt(hour, get=lambda url: forged))
        self.assertEqual((line["due"], line["salt"], line["value"], line["started"], manifest), (None, None, None, False, None))
        self.assertIn("signature", line["error"])
        self.assertEqual(self.log(), [line])
        self.nothing_ran()

    def test_an_hour_never_gets_two_lines_and_a_slot_the_log_shows_as_started_is_never_run_again_even_with_its_folder_gone(self):
        first, _ = self.hourly()
        sent, whole = len(self.fake.calls), self.log()
        self.assertEqual(whole[0], first)
        with self.assertRaises(run.Refused) as caught:
            self.hourly()
        self.assertIn("already has a line", str(caught.exception))
        shutil.rmtree(os.path.join(self.out, SLOT))   # the result is thrown away for a second try
        self.now[0] = HOUR + 60
        with self.assertRaises(run.Refused):
            self.hourly()
        with self.assertRaises(run.Refused) as caught:
            run.run_slot(PROTOCOL, {"a/m": LISTING}, SLOT, "sk-secret", self.out, self.salt, send=self.fake)
        self.assertIn("log of hours", str(caught.exception))
        with self.assertRaises(run.Refused):
            run.run_slot(PROTOCOL, {"a/m": LISTING}, SLOT, "sk-secret", self.out, self.salt, send=self.fake, pilot=True, max_usd=5.0)
        with self.assertRaises(run.Refused):
            run.log_hour(self.out, dict(first, started=False))
        self.assertEqual((self.log(), len(self.fake.calls), os.path.exists(os.path.join(self.out, SLOT))), (whole, sent, False))

    def test_when_a_slot_ends_its_hour_gets_a_closing_line_with_the_digests_of_its_manifest_and_rows_and_nothing_before_it_changes(self):
        """Before, nothing outside a slot's folder said what its manifest held when the slot ended, so the manifest
        could be changed afterwards and nothing would show it. The log of hours is only ever added to: the closing line
        is a second line for the hour, and the bytes before it are the bytes that were there."""
        path = os.path.join(self.out, "hours.jsonl")
        self.now[0], self.salt = HOUR - 3600 + 5, salt_for(False)
        self.hourly(dict(PROTOCOL, draw_of=12))
        with open(path, "rb") as f:
            earlier = f.read()
        self.now[0], self.salt = HOUR + 7, salt_for(True)
        line, manifest = self.hourly(dict(PROTOCOL, draw_of=12), send=plain)
        with open(path, "rb") as f:
            whole = f.read()
        self.assertEqual((whole[:len(earlier)], whole.count(b"\n")), (earlier, 3))
        digest = {}
        for name in ("manifest.json", "rows.jsonl"):
            with open(os.path.join(self.out, SLOT, name), "rb") as f:
                digest[name] = hashlib.sha256(f.read()).hexdigest()
        self.assertEqual(self.log()[1:], [line, dict(line, finished=True, finished_utc=stamp(HOUR + 7),     # the hour's line again, and four keys more
                                                     manifest_sha256=digest["manifest.json"], rows_sha256=digest["rows.jsonl"])])
        self.assertEqual(manifest["rows_sha256"], digest["rows.jsonl"])

    def test_every_line_written_for_a_slot_holds_under_the_verifier_and_the_slot_passes_its_checks(self):
        """The runner and the verifier are written apart; this holds one against the other. Each line of the log must
        hold by itself (its round is its hour's, its salt is what its signature gives, its draw is what the salt
        draws), so the closing line repeats what the hour drew. The slot's saved files then pass the checks that need
        no network: the rows are the digested ones, every request can be built again from the rows, the salt is the
        signature's, and the hour was due."""
        self.salt = signed()
        with mock.patch.object(run, "_utc_ms", lambda: stamp(self.now[0])[:-1] + ".000Z"):      # the rows are stamped by the clock the hour is told by
            self.hourly()
        log = self.log()
        self.assertEqual([verify.hour_line(line, PROTOCOL["draw_of"]) for line in log], [None, None])
        self.assertEqual(verify.hours(log, PROTOCOL), ({SLOT: log[0]}, []))
        result = verify.slot(os.path.join(self.out, SLOT), PROTOCOL, log)
        self.assertEqual({check: result[check].split(":")[0] for check in verify.CHECKS}, {check: "ok" for check in verify.CHECKS}, result)
        self.assertEqual(verify.objections(result, False), [])
        self.assertRegex(result["ids"], r"^ok: (\d+) of \1 rows whose reply began carry a router id whose time lies inside their own request's span and inside the slot's hour$")
        self.assertEqual(result["closing"], "ok: the hours log's closing line states the digests of the manifest and the rows as they are")
        self.assertEqual(result["reach"], "ok: the endpoints were started in the order the salt draws, and every one of the %d was started" % len(run.plan(
            PROTOCOL, {m["id"]: LISTING for m in PROTOCOL["models"]}, SLOT, self.salt["value"])["jobs"]))

    def test_endpoints_a_slot_did_not_reach_pass_the_verifier_as_the_runner_writes_them(self):
        """The same, for a slot that ran out of time for starting on endpoints: what the runner writes for the endpoints
        it did not reach is what the verifier holds to be the last of the drawn order."""
        self.salt = signed()
        protocol = dict(PROTOCOL, parallel=1)
        cutoff = run.start_by(protocol)
        planned = run.plan(protocol, {m["id"]: LISTING for m in protocol["models"]}, SLOT, self.salt["value"])
        model, tag = planned["jobs"][0]
        cells = next(e["cells"] for e in planned["models"] if e["model"] == model)
        first = sum(len(workloads.build(c["workload"], c["repeat"], SLOT, tag, model=model, salt=self.salt["value"])) for c in cells if c["tag"] == tag and not c["skip"])
        at, sent = {"t": 7.0}, {"n": 0}

        def send(*a, **k):                # the first endpoint's requests take no time; once its last is answered, the time for starting on endpoints is over
            try:
                return self.fake(*a, **k)
            finally:
                sent["n"] += 1
                if sent["n"] == first:
                    at["t"] = cutoff + 30.0
        with mock.patch.object(run, "_mono", lambda: 1000.0 + at["t"]), mock.patch.object(run, "_utc_ms", lambda: stamp(HOUR + at["t"])[:-1] + ".000Z"):
            _, manifest = self.hourly(protocol, send=send)
        jobs = manifest["jobs"]
        self.assertEqual(manifest["not_reached"], [{"model": m, "tag": t} for m, t in jobs[1:]])
        self.assertGreater(len(jobs), 1)
        self.assertEqual((sent["n"], manifest["outcomes"].get("not_reached")), (first, manifest["planned_requests"] - first))
        result = verify.slot(os.path.join(self.out, SLOT), protocol, self.log())
        self.assertEqual(result["reach"], "ok: the endpoints were started in the order the salt draws; %d of the %d %s not reached, the last of that order, and "
                                          "the pool's 1 worker was on another endpoint when the time for starting on endpoints was over" % (
            len(jobs) - 1, len(jobs), "was" if len(jobs) == 2 else "were"))
        self.assertEqual((result["rows"], result["closing"].split(":")[0], result["requests"].split(":")[0]), ("ok", "ok", "ok"))

    def test_a_pool_of_two_that_ran_out_of_time_with_both_workers_busy_passes_the_verifier_as_the_runner_writes_it(self):
        """The verifier lets an endpoint be "not reached" only when every worker of the pool was on another endpoint when
        the time for starting was over. This is the runner itself with two workers: both are held on the last request of
        their first endpoint until that time is over, so the third endpoint is not reached, and the rows say why."""
        self.salt = signed()
        protocol = dict(PROTOCOL, parallel=2)
        cutoff = run.start_by(protocol)
        planned = run.plan(protocol, {m["id"]: LISTING for m in protocol["models"]}, SLOT, self.salt["value"])
        cells = planned["models"][0]["cells"]
        last = {tag: sum(len(workloads.build(c["workload"], c["repeat"], SLOT, tag, model=model, salt=self.salt["value"])) for c in cells if c["tag"] == tag and not c["skip"])
                for model, tag in planned["jobs"][:2]}
        at, sent, lock = {"t": 7.0}, {}, threading.Lock()
        both = threading.Barrier(2, action=lambda: at.update(t=cutoff + 30.0))    # once both are on their last request, the time for starting on endpoints is over

        def send(url, key, body, **k):
            tag = body["provider"]["only"][0]
            with lock:
                sent[tag] = sent.get(tag, 0) + 1
                held = sent[tag] == last.get(tag)
            if held:
                both.wait(timeout=30)
            return self.fake(url, key, body, **k)
        with mock.patch.object(run, "_mono", lambda: 1000.0 + at["t"]), mock.patch.object(run, "_utc_ms", lambda: stamp(HOUR + at["t"])[:-1] + ".000Z"):
            _, manifest = self.hourly(protocol, send=send)
        jobs = manifest["jobs"]
        self.assertEqual((len(jobs), manifest["parallel"], manifest["not_reached"]), (3, 2, [{"model": jobs[2][0], "tag": jobs[2][1]}]))
        result = verify.slot(os.path.join(self.out, SLOT), protocol, self.log())
        self.assertEqual(result["reach"], "ok: the endpoints were started in the order the salt draws; 1 of the 3 was not reached, the last of that order, and all of "
                                          "the pool's 2 workers were on other endpoints when the time for starting on endpoints was over")
        self.assertEqual((result["rows"], result["closing"].split(":")[0], result["requests"].split(":")[0]), ("ok", "ok", "ok"))

    def test_an_hour_has_one_line_for_what_it_drew_and_at_most_one_for_how_its_slot_ended(self):
        first, _ = self.hourly()
        whole = self.log()
        self.assertEqual(["finished" in h for h in whole], [False, True])
        self.assertEqual(run.logged(self.out, SLOT), first)                    # the hour's line is the one that says what was drawn
        self.assertEqual(run.hours(self.out), whole)
        with self.assertRaises(run.Refused):
            run.log_finish(self.out, SLOT)
        with self.assertRaises(run.Refused):
            run.log_hour(self.out, first)
        self.assertEqual(self.log(), whole)

    def test_the_log_of_hours_grows_by_one_line_an_hour_and_one_more_when_a_slot_ends_and_is_read_back_whole(self):
        for i, due in enumerate((False, False, True)):
            self.now[0] = HOUR + 3600 * i + 5
            self.salt = dict(salt_for(due), round=1000 + i)
            self.hourly(dict(PROTOCOL, draw_of=12), send=plain)
        hours = ["2026-12-25T01", "2026-12-25T02", "2026-12-25T03", "2026-12-25T03"]
        self.assertEqual([(h["hour"], h.get("due"), h.get("started"), h.get("finished")) for h in run.hours(self.out)],
                         list(zip(hours, (False, False, True, True), (False, False, True, True), (None, None, None, True))))
        self.assertEqual(run.hours(self.out), self.log())
        self.assertEqual(run.logged(self.out, hours[2])["round"], 1002)
        self.assertEqual(run.logged(self.out, hours[1])["round"], 1001)
        self.assertIsNone(run.logged(self.out, "2026-12-25T04"))
        self.assertEqual(run.hours(tempfile.mkdtemp()), [])
        with open(os.path.join(self.out, "hours.jsonl"), "a") as f:
            f.write('{"hour": "2026-12-25T04", "round": 7, "sig')   # a line torn by a crash is still that hour's line, and nothing may run
        self.assertEqual(run.logged(self.out, "2026-12-25T04")["started"], True)
        self.now[0] = HOUR + 3600 * 4 + 5
        self.hourly(dict(PROTOCOL, draw_of=12), salt=lambda hour: dict(salt_for(False), round=1004))
        self.assertEqual([h["hour"] for h in run.hours(self.out)], hours + ["2026-12-25T04", "2026-12-25T05"])

    def test_a_listing_that_cannot_be_fetched_is_recorded_in_the_log_instead_of_leaving_nothing(self):
        def dropped(router, model):
            raise OSError("HTTP Error 404: Not Found")
        line, manifest = self.hourly(listing=dropped)
        self.assertEqual((line["due"], line["started"], manifest), (True, False, None))
        self.assertIn("listing of a/m could not be fetched (OSError: HTTP Error 404: Not Found)", line["error"])
        self.assertEqual(self.log(), [line])
        self.nothing_ran()

    def test_a_listing_that_is_not_a_listing_is_recorded_too(self):
        line, _ = self.hourly(listing=lambda router, model: ["not", "a", "listing"])
        self.assertEqual((line["started"], self.log()), (False, [line]))
        self.assertIn("listing of a/m", line["error"])
        self.nothing_ran()

    def test_a_slot_that_would_start_late_writes_no_rows_spends_nothing_and_the_log_says_why(self):
        self.now[0] = HOUR + 100           # the command starts 100 s into the hour, in time

        def slow(router, model):
            self.now[0] = HOUR + 121       # and the router's listing takes it past the 120 s
            return LISTING

        line, manifest = self.hourly(listing=slow)
        self.assertEqual((line["due"], line["started"], line["checked_utc"], manifest), (True, False, stamp(HOUR + 100), None))
        self.assertIn("began 121 seconds ago", line["error"])
        self.assertEqual(self.log(), [line])
        self.nothing_ran()

    def test_the_command_started_late_still_logs_the_hours_draw(self):
        self.now[0] = HOUR + 1500
        line, _ = self.hourly()
        self.assertEqual((line["due"], line["started"], self.log()), (True, False, [line]))
        self.assertIn("began 1500 seconds ago", line["error"])
        self.nothing_ran()

    def test_under_a_protocol_that_is_not_frozen_the_hourly_command_does_nothing_at_all(self):
        asked = []
        for change in ({"status": "draft"}, {"operator": None}, {"window": None}, {"vantage": None}, {"max_usd_per_slot": None}):
            with self.assertRaises(run.Refused):
                self.hourly(dict(PROTOCOL, **change), salt=lambda hour: asked.append(hour))
        self.assertEqual((asked, self.log()), ([], None))
        self.nothing_ran()

    def test_a_spending_limit_below_what_the_slot_can_cost_is_recorded_and_nothing_is_sent(self):
        upper = run.plan(PROTOCOL, {"a/m": LISTING}, SLOT, SALT["value"])["upper_usd"]
        line, manifest = self.hourly(dict(PROTOCOL, max_usd_per_slot=upper / 2))
        self.assertEqual((line["due"], line["started"], manifest), (True, False, None))
        self.assertIn("can cost", line["error"])
        self.assertEqual(self.log(), [line])
        self.nothing_ran()

    def test_a_missing_key_or_an_account_that_does_not_hold_the_spending_limit_is_recorded_and_nothing_is_sent(self):
        line, _ = self.hourly(key=None)
        self.assertIn("OPENROUTER_API_KEY is not set", line["error"])
        self.nothing_ran()
        for left, floor, why in ((49.0, 0.0, "of $49.00 is too low"), (None, 0.0, "could not be read"), (55.0, 10.0, "of $55.00 is too low")):
            self.out = tempfile.mkdtemp()
            line, manifest = self.hourly(credit=lambda router, key: left, floor_usd=floor)
            self.assertEqual((line["due"], line["started"], manifest, self.log()), (True, False, None, [line]))
            self.assertIn(why, line["error"])
            self.nothing_ran()
        self.out = tempfile.mkdtemp()
        line, manifest = self.hourly(credit=lambda router, key: 60.0, floor_usd=10.0)
        self.assertEqual((line["started"], manifest["void"]), (True, []))

    def test_a_pilot_ignores_the_draw_and_leaves_the_log_of_hours_alone(self):
        value = int(hashlib.sha256(("due|" + SALT["value"]).encode()).hexdigest()[:8], 16)
        protocol = dict(PROTOCOL, status="draft", operator=None, window=None, max_usd_per_slot=None, draw_of=next(n for n in range(2, 50) if value % n))
        manifest = run.run_slot(protocol, {"a/m": LISTING}, SLOT, "sk-secret", self.out, SALT, send=self.fake, max_usd=5.0, pilot=True, sleep=lambda s: None)
        self.assertEqual((manifest["pilot"], manifest["draw"], manifest["void"], self.log()), (True, None, [], None))

    def main(self, *argv):
        """The command line, with every way out of the machine shut: returns its exit code and what it printed."""
        def shut(*a, **k):
            raise AssertionError("the command line reached for the network")
        said = io.StringIO()
        with mock.patch.object(run, "fetch_listing", shut), mock.patch.object(run, "_get", shut), mock.patch.object(run, "balance", shut), \
                mock.patch.object(run.client, "send", shut), redirect_stdout(said), redirect_stderr(said):
            code = run.main(list(argv))
        return code, said.getvalue()

    def test_the_command_line_has_one_way_to_a_published_slot_and_it_takes_no_hour_no_limit_and_no_part_of_the_protocol(self):
        for more, why in ((["--slot", SLOT], "--slot"), (["--max-usd", "40"], "--max-usd"), (["--models", "1"], "--models")):
            code, said = self.main("run", "--out", self.out, *more)
            self.assertEqual(code, 2)
            self.assertIn(why, said)
        code, said = self.main("run", "--pilot", "--out", self.out)
        self.assertEqual(code, 2)
        self.assertIn("--max-usd", said)
        code, said = self.main("run", "--out", self.out)   # the protocol in this repository is a draft: nothing can start under it
        self.assertEqual(code, 2)
        self.assertIn("not frozen", said)
        self.assertEqual((REAL["status"], self.log()), ("draft", None))

    def test_the_hourly_command_hands_the_protocol_the_folder_and_the_key_to_the_hours_check_and_says_what_it_did(self):
        path = os.path.join(self.out, "protocol.json")
        with open(path, "w") as f:
            json.dump(PROTOCOL, f)
        not_due = {"hour": SLOT, "value": 31, "of": 12, "due": False, "in_window": True, "started": False, "error": None}
        cases = [((not_due, None), 0, "not a slot"), ((dict(not_due, due=None, value=None, error="no round"), None), 2, "no round"),
                 ((dict(not_due, due=True, value=24, error="began 300 seconds ago"), None), 2, "began 300 seconds ago"),
                 ((dict(not_due, due=True, value=24, in_window=False), None), 0, "outside the window"),
                 ((dict(not_due, due=True, value=24, started=True), {"requests": 40, "planned_requests": 40, "charged_usd": 0.04, "outcomes": {"answered": 40},
                                                                   "stopped": None, "void": []}), 0, "40 of 40 requests")]
        for result, code, words in cases:
            calls = []

            def hourly(protocol, out, key, floor_usd=0.0):
                calls.append((protocol, out, key, floor_usd))
                return result

            with mock.patch.object(run, "hourly", hourly), mock.patch.dict(os.environ, {"OPENROUTER_API_KEY": "sk-secret"}):
                got, said = self.main("run", "--protocol", path, "--out", self.out, "--floor-usd", "5")
            self.assertEqual((got, calls), (code, [(PROTOCOL, self.out, "sk-secret", 5.0)]), words)
            self.assertIn(words, said)
            self.assertNotIn("sk-secret", said)


class Beacon(unittest.TestCase):
    def test_a_slot_takes_its_salt_from_the_first_beacon_round_made_once_its_hour_began(self):
        genesis, period = run.BEACON["genesis"], run.BEACON["period"]
        n = run.beacon_round(SLOT)
        self.assertGreaterEqual(genesis + (n - 1) * period, HOUR)
        self.assertLess(genesis + (n - 2) * period, HOUR)
        self.assertEqual(run.beacon_round("2026-12-25T02") - n, 3600 // period)

    def test_a_slot_that_has_only_just_begun_waits_for_its_round_and_gives_up_after_a_while(self):
        tries, naps = [], []

        def fetch(slot):
            tries.append(slot)
            if len(tries) < 4:
                raise run.Refused("no round yet")
            return SALT

        self.assertEqual(run.wait_for_salt(SLOT, fetch=fetch, sleep=naps.append, clock=lambda: 0.0), SALT)
        self.assertEqual((len(tries), naps), (4, [5.0, 5.0, 5.0]))
        ticks = iter(range(0, 1000, 30))

        def never(slot):
            raise run.Refused("no round yet")
        with self.assertRaises(run.Refused):
            run.wait_for_salt(SLOT, fetch=never, sleep=lambda s: None, clock=lambda: float(next(ticks)))

    def test_the_salt_is_the_rounds_randomness_and_a_wrong_or_missing_round_is_refused(self):
        n = run.beacon_round(SLOT)
        signature = "8f" * 48
        randomness = hashlib.sha256(bytes.fromhex(signature)).hexdigest()
        asked = []

        def get(url):
            asked.append(url)
            return {"round": n, "randomness": randomness, "signature": signature}

        salt = run.fetch_salt(SLOT, get=get)
        self.assertEqual((salt["value"], salt["round"], salt["signature"]), (randomness, n, signature))
        self.assertTrue(asked[0].endswith("/public/%d" % n) and run.BEACON["chain"] in asked[0])
        with self.assertRaises(run.Refused):
            run.fetch_salt(SLOT, get=lambda url: {"round": n + 1, "randomness": randomness, "signature": signature})
        with self.assertRaises(run.Refused):
            run.fetch_salt(SLOT, get=lambda url: {"round": n, "randomness": "short", "signature": signature})

        def missing(url):
            raise OSError("HTTP Error 404")
        with self.assertRaises(run.Refused):
            run.fetch_salt(SLOT, get=missing)

    def test_a_salt_that_is_not_the_hash_of_the_rounds_signature_is_refused(self):
        n = run.beacon_round(SLOT)
        randomness = hashlib.sha256(bytes.fromhex("8f" * 48)).hexdigest()
        for signature in ("8e" * 48, "not hex", "", None):
            with self.assertRaises(run.Refused, msg=signature):
                run.fetch_salt(SLOT, get=lambda url: {"round": n, "randomness": randomness, "signature": signature})


if __name__ == "__main__":
    unittest.main()
