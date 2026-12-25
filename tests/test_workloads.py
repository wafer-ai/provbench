import hashlib
import json
import re
import unittest

from provbench import workloads

KW = {"slot": "s1", "tag": "x", "model": "a/m", "salt": "k"}


def turn_of(name, kind, **over):
    """The turn of one kind of tool call or structured output, whichever repeat of the slot it falls on."""
    kw = dict(KW, **over)
    turns = [workloads.build(name, r, **kw)[0] for r in range(workloads.REPEATS[name])]
    kinds = workloads.TOOL_KINDS if name == "tool_call" else workloads.JSON_KINDS
    return next(t for t in turns if kinds[t["case"]] == kind)


def right_call(turn):
    """The arguments the request asks for, built from what the grader expects."""
    args = {}
    for path, value in list(turn["expect"].get("values", {}).items()) + list(turn["expect"].get("places", {}).items()):
        at, keys = args, path.split(".")
        for key in keys[:-1]:
            at = at.setdefault(key, {})
        at[keys[-1]] = value
    return args


def call(turn, args, name=None):
    return {"text": "", "tools": [{"name": name or turn["expect"]["tool"], "arguments": json.dumps(args)}]}


def right_object(turn):
    obj = dict(turn["expect"]["values"])
    for path, (name, amount, want) in turn["expect"].get("pairs", {}).items():
        obj[path] = [{name: k, amount: v} for k, v in want.items()]
    for path in turn["expect"].get("sentences", {}):
        obj[path] = "Users cannot sign in."
    return obj


def say(obj):
    return {"text": json.dumps(obj), "tools": []}


def bare(name, repeat, **over):
    """One repeat's turns as text with the endpoint's own reference taken out: what every endpoint of the slot is sent."""
    kw = dict(KW, **over)
    mark = workloads.nonce(kw["slot"], kw["tag"], name, repeat, model=kw["model"], salt=kw["salt"])
    text = json.dumps(workloads.build(name, repeat, **kw), sort_keys=True)
    assert len(mark) == 16 and mark in text
    return text.replace(mark, "")


def read_ledger(turn):
    """The ledger and what is asked about it, read back from the message the endpoint is sent and from nothing else."""
    said = turn["messages"][-1]["content"]
    lines = [(code, int(quantity), int(price), category) for code, quantity, price, category
             in re.findall(r"^\d\d \| (\S+) \| quantity (\d+) \| unit price (\d+) cents \| (\w+)$", said, re.M)]
    return lines, re.search(r"in category \"(\w+)\"", said).group(1), int(re.search(r"quantity greater than (\d+)", said).group(1))


def prime(n):
    return n > 1 and all(n % d for d in range(2, int(n ** 0.5) + 1))


class Requests(unittest.TestCase):
    def test_every_endpoint_of_a_slot_gets_the_same_request_but_for_its_own_opening_line(self):
        a = workloads.build("chat_short", 0, slot="s1", tag="wafer/us", model="a/m", salt="k")
        b = workloads.build("chat_short", 0, slot="s1", tag="together", model="a/m", salt="k")
        self.assertNotEqual(a[0]["messages"], b[0]["messages"])
        strip = lambda turns, nonce: json.dumps(turns[0]["messages"]).replace(nonce, "")  # noqa: E731
        self.assertEqual(strip(a, workloads.nonce("s1", "wafer/us", "chat_short", 0, model="a/m", salt="k")),
                         strip(b, workloads.nonce("s1", "together", "chat_short", 0, model="a/m", salt="k")))
        self.assertEqual({k: v for k, v in a[0].items() if k != "messages"}, {k: v for k, v in b[0].items() if k != "messages"})

    def test_the_reference_also_opens_the_tool_block_and_names_the_schema_so_neither_is_shared_between_endpoints(self):
        for name, part in (("tool_call", "tools"), ("json_schema", "response_format")):
            for repeat in range(workloads.REPEATS[name]):
                a = workloads.build(name, repeat, slot="s1", tag="p/one", model="a/m", salt="k")[0]
                b = workloads.build(name, repeat, slot="s1", tag="p/two", model="a/m", salt="k")[0]
                mark_a = workloads.nonce("s1", "p/one", name, repeat, model="a/m", salt="k")
                mark_b = workloads.nonce("s1", "p/two", name, repeat, model="a/m", salt="k")
                self.assertIn(mark_a, json.dumps(a[part])[:160], name)
                self.assertNotEqual(a[part], b[part], name)
                self.assertEqual(json.dumps(a, sort_keys=True).replace(mark_a, ""), json.dumps(b, sort_keys=True).replace(mark_b, ""), name)
        first = workloads.build("tool_call", 0, **KW)[0]["tools"][0]["function"]["description"]
        self.assertTrue(first.startswith("Session reference: " + workloads.nonce("s1", "x", "tool_call", 0, model="a/m", salt="k")))

    def test_the_chat_request_is_one_short_brief_about_one_incident_and_asks_for_a_reply_long_enough_to_time(self):
        turn = workloads.build("chat_short", 0, **KW)[0]
        ask = turn["messages"][-1]["content"]
        self.assertLess(len(json.dumps(turn["messages"])), 1500)
        for field in ("Customer:", "Product:", "Problem:", "Cause:", "Fix:", "What they should do:"):
            self.assertEqual(ask.count(field), 1, field)
        self.assertIn("about 400 words", ask)
        self.assertEqual(turn["expect"]["min_words"], 160)
        briefs = {workloads.build("chat_short", 0, slot="slot-%d" % i, tag="x", model="a/m", salt="k")[0]["messages"][-1]["content"] for i in range(12)}
        self.assertGreater(len(briefs), 6)

    def test_the_opening_line_is_new_for_every_endpoint_slot_and_repeat_and_always_as_long(self):
        seen = {workloads.nonce(s, t, "long_session", r, model="a/m", salt="k") for s in ("s1", "s2") for t in ("wafer", "wafer/us", "together") for r in (0, 1)}
        self.assertEqual(len(seen), 12)
        self.assertEqual({len(n) for n in seen}, {16})

    def test_the_opening_line_is_also_new_for_every_model_so_one_models_request_is_never_served_from_anothers_cache(self):
        a = workloads.build("long_session", 0, slot="s1", tag="p/fp8", model="a/m", salt="k")
        b = workloads.build("long_session", 0, slot="s1", tag="p/fp8", model="a/m-2", salt="k")
        self.assertNotEqual(a[0]["messages"][0]["content"][:40], b[0]["messages"][0]["content"][:40])
        self.assertNotEqual(workloads.nonce("s1", "p", "chat_short", 0, model="a/m", salt="k"),
                            workloads.nonce("s1", "p", "chat_short", 0, model="b/m", salt="k"))

    def test_nothing_about_a_request_can_be_worked_out_without_the_slots_salt(self):
        for name in workloads.NAMES:
            a = workloads.build(name, 0, slot="s1", tag="x", model="a/m", salt="k1")
            b = workloads.build(name, 0, slot="s1", tag="x", model="a/m", salt="k2")
            self.assertNotEqual(a[0]["messages"][0]["content"], b[0]["messages"][0]["content"], name)
        asks = {workloads.build("long_session", 0, slot="s1", tag="x", model="a/m", salt="k%d" % i)[0]["messages"][-1]["content"] for i in range(8)}
        self.assertEqual(len(asks), 8)
        with self.assertRaises(TypeError):
            workloads.build("chat_short", 0, "s1", "x")

    def test_the_tool_and_structured_output_requests_are_made_from_the_salt_too_so_no_answer_can_be_prepared(self):
        for name, kinds in (("tool_call", workloads.TOOL_KINDS), ("json_schema", workloads.JSON_KINDS)):
            for kind in kinds:
                asks, wants = set(), set()
                for i in range(40):
                    turn = turn_of(name, kind, salt="salt-%d" % i)
                    asks.add(turn["messages"][-1]["content"])
                    wants.add(json.dumps({k: v for k, v in turn["expect"].items() if k != "schema"}, sort_keys=True))
                self.assertGreater(len(asks), 12, kind)
                self.assertGreater(len(wants), 3, kind)
        orders = {json.dumps([t["function"]["name"] for t in turn_of("tool_call", "orders", salt="salt-%d" % i)["tools"]]) for i in range(20)}
        self.assertGreater(len(orders), 10)

    def test_a_request_is_the_same_when_built_again(self):
        for name in workloads.NAMES:
            self.assertEqual(workloads.build(name, 1, slot="s1", tag="together", model="a/m", salt="k"), workloads.build(name, 1, slot="s1", tag="together", model="a/m", salt="k"))

    def test_the_long_session_is_three_turns_on_one_long_document_each_asking_for_a_different_record(self):
        turns = workloads.build("long_session", 0, slot="s1", tag="together", model="a/m", salt="k")
        self.assertEqual(len(turns), 3)
        first = turns[0]["messages"][0]["content"]
        self.assertGreater(len(first), 30000)
        self.assertTrue(all(t["messages"][0]["content"] == first for t in turns))
        self.assertEqual(len({t["expect"]["contains"] for t in turns}), 3)
        self.assertTrue(all(t["expect"]["contains"] in first for t in turns))
        self.assertEqual([t["label"] for t in turns], ["long_context", "cached_turn", "cached_turn"])

    def test_no_request_sets_a_sampling_thinking_tier_or_session_option(self):
        for name in workloads.NAMES:
            for repeat in range(workloads.REPEATS[name]):
                for turn in workloads.build(name, repeat, **KW):
                    body = workloads.body(turn, "author/model", {"only": ["x"], "allow_fallbacks": False})
                    self.assertEqual(body["model"], "author/model")
                    self.assertEqual(body["stream"], True)
                    self.assertEqual(body["provider"], {"only": ["x"], "allow_fallbacks": False})
                    self.assertFalse({"reasoning", "reasoning_effort", "thinking", "service_tier", "session_id", "user", "temperature",
                                      "top_p", "seed"} & set(body))

    def test_every_slot_runs_every_kind_of_tool_call_and_structured_output_once_and_the_same_for_every_endpoint(self):
        slots = ["2026-12-%02dT%02d" % (d, h) for d in range(1, 15) for h in (3, 15)]
        for name, kinds in (("tool_call", workloads.TOOL_KINDS), ("json_schema", workloads.JSON_KINDS)):
            self.assertEqual(workloads.REPEATS[name], len(kinds))
            firsts = set()
            for slot in slots:
                cases = [workloads.build(name, r, slot, "x", model="a/m", salt="k")[0]["case"] for r in range(workloads.REPEATS[name])]
                self.assertEqual(sorted(cases), list(range(len(kinds))), slot)
                firsts.add(cases[0])
            self.assertEqual(firsts, set(range(len(kinds))))
            for slot in slots[:6]:
                self.assertEqual(workloads.build(name, 0, slot, "a", model="a/m", salt="k")[0]["case"], workloads.build(name, 0, slot, "b/c", model="a/m", salt="k")[0]["case"])

    def test_a_structured_output_request_says_in_its_message_everything_the_right_answer_needs(self):
        for i in range(30):
            turn = turn_of("json_schema", "triage", salt="salt-%d" % i)
            said = turn["messages"][-1]["content"]
            for category in turn["expect"]["schema"]["properties"]["category"]["enum"]:
                self.assertIn(category, said)
            turn = turn_of("json_schema", "invoice", salt="salt-%d" % i)
            said = turn["messages"][-1]["content"]
            self.assertIn(turn["expect"]["values"]["vendor"], said)
            self.assertIn(turn["expect"]["values"]["currency"], said)
            for item in turn["expect"]["pairs"]["line_items"][2]:
                self.assertIn(item, said)

    def test_the_schema_only_request_gives_what_its_values_mean_in_the_schema_alone(self):
        self.assertEqual(workloads.REPEATS["schema_only"], 1)
        self.assertEqual(workloads.needs("schema_only"), "json_schema")
        rights, places, codes_seen = set(), set(), set()
        for i in range(60):
            (turn,) = workloads.build("schema_only", 0, **dict(KW, salt="salt-%d" % i))
            self.assertEqual(turn["label"], "schema_only")
            schema = turn["response_format"]["json_schema"]["schema"]
            queue = schema["properties"]["queue"]
            codes, right = queue["enum"], turn["expect"]["values"]["queue"]
            self.assertEqual(len(set(codes)), workloads.QUEUES)
            self.assertEqual(schema["required"], ["queue"])
            self.assertIn(right, codes)
            for code in codes:
                self.assertIn(code + ": ", queue["description"])
                for message in turn["messages"]:
                    self.assertNotIn(code, message["content"])
            for message in turn["messages"]:
                for _, meaning in workloads.queue_meanings(turn):
                    self.assertNotIn(meaning, message["content"])
            self.assertEqual(sorted(code for code, _ in workloads.queue_meanings(turn)), sorted(codes))
            rights.add(dict(workloads.queue_meanings(turn))[right])
            places.add(codes.index(right))
            codes_seen.update(codes)
        self.assertEqual(len(rights), workloads.QUEUES)
        self.assertEqual(places, set(range(workloads.QUEUES)))
        self.assertGreater(len(codes_seen), 200)
        one = workloads.build("schema_only", 0, "s1", "a", model="a/m", salt="k")[0]
        other = workloads.build("schema_only", 0, "s1", "b/c", model="b/n", salt="k")[0]
        self.assertEqual(one["expect"], other["expect"])
        self.assertEqual(one["messages"][-1], other["messages"][-1])

    def test_the_short_chat_is_sent_three_times_a_slot_each_about_another_incident(self):
        self.assertEqual(workloads.REPEATS["chat_short"], 3)
        asks = {workloads.build("chat_short", r, **KW)[0]["messages"][-1]["content"] for r in range(3)}
        self.assertEqual(len(asks), 3)

    def test_the_tool_asked_for_is_not_always_the_first_one_offered(self):
        places = {[t["function"]["name"] for t in turn_of("tool_call", "weather", salt="salt-%d" % i)["tools"]].index("get_weather") for i in range(30)}
        self.assertEqual(places, {0, 1})

    def test_tool_and_schema_requests_say_which_feature_they_need(self):
        self.assertEqual(workloads.needs("tool_call"), "tools")
        self.assertEqual(workloads.needs("json_schema"), "json_schema")
        self.assertEqual(workloads.needs("schema_only"), "json_schema")
        self.assertEqual(workloads.needs("chat_short"), None)
        self.assertEqual(workloads.needs("long_session"), None)

    def test_the_workloads_their_repeats_and_the_labels_of_their_rows_are_the_ones_agreed(self):
        self.assertEqual(workloads.NAMES, ["chat_short", "long_session", "tool_call", "json_schema", "schema_only", "long_answer", "ledger"])
        # The ledger runs three times a slot since the fourth trial: once per endpoint, 211 answers could not show what a variant costs in
        # right answers (wrong 3 times in 39 on 4-bit labels, 0 in 75 on 8-bit ones: too few to tell from chance).
        self.assertEqual(workloads.REPEATS, {"chat_short": 3, "long_session": 1, "tool_call": 3, "json_schema": 2, "schema_only": 1, "long_answer": 1, "ledger": 3})
        labels = [turn["label"] for name in workloads.NAMES for turn in workloads.build(name, 0, **KW)]
        self.assertEqual(labels, ["chat_short", "long_context", "cached_turn", "cached_turn", "tool_call", "json_schema", "schema_only", "long_answer", "ledger"])

    def test_every_request_carries_its_workloads_output_limit(self):
        # The fourth trial: 49 of 624 short chats and 18 of 208 long answers ended at the old limits (4,000 and 8,000), by chance per
        # request, which emptied whole tables under the nine-in-ten rule; none of the operator's 38 chats did. Both limits are doubled.
        self.assertEqual(workloads.MAX_TOKENS, {"chat_short": 8000, "long_session": 2000, "tool_call": 2000, "json_schema": 3000, "schema_only": 3000,
                                                "long_answer": 16000, "ledger": 12000})
        for name in workloads.NAMES:
            for repeat in range(workloads.REPEATS[name]):
                for turn in workloads.build(name, repeat, **KW):
                    self.assertEqual(turn["max_tokens"], workloads.MAX_TOKENS[name], name)
                    self.assertEqual(workloads.body(turn, "a/m", {"only": ["x"]})["max_tokens"], workloads.MAX_TOKENS[name], name)

    def test_what_every_request_asks_is_drawn_from_the_salt_and_not_only_its_opening_reference(self):
        for name in workloads.NAMES:
            for repeat in range(workloads.REPEATS[name]):
                asked = {bare(name, repeat, salt="salt-%d" % i) for i in range(12)}
                self.assertGreater(len(asked), 6, name)
        chats = {workloads.build("chat_short", 0, **dict(KW, salt="salt-%d" % i))[0]["messages"][-1]["content"] for i in range(12)}
        self.assertGreater(len(chats), 6)

    def test_every_request_is_the_same_for_every_endpoint_and_model_but_for_its_reference_of_sixteen_characters(self):
        for name in workloads.NAMES:
            for repeat in range(workloads.REPEATS[name]):
                self.assertEqual(bare(name, repeat, tag="alpha"), bare(name, repeat, tag="beta/fp8", model="b/n"), name)
                self.assertNotEqual(workloads.build(name, repeat, **dict(KW, tag="alpha")), workloads.build(name, repeat, **dict(KW, tag="beta/fp8")), name)

    def test_which_case_a_slot_runs_first_is_drawn_from_the_salt(self):
        for name, kinds in (("tool_call", workloads.TOOL_KINDS), ("json_schema", workloads.JSON_KINDS)):
            firsts = {workloads.build(name, 0, **dict(KW, salt="salt-%d" % i))[0]["case"] for i in range(40)}
            self.assertEqual(firsts, set(range(len(kinds))), name)

    def test_no_request_uses_a_part_of_pythons_generator_that_may_change_between_versions(self):
        import random

        def no(*a, **k):
            raise AssertionError("a request was drawn with a part of Python's generator that may change")
        saved = {name: getattr(random.Random, name) for name in ("shuffle", "choice", "sample", "randrange", "randint", "choices", "getrandbits", "randbytes")}
        try:
            for name in saved:
                setattr(random.Random, name, no)
            for name in workloads.NAMES:
                for repeat in range(workloads.REPEATS[name]):
                    workloads.build(name, repeat, "2027-01-11T05", "alpha/fp8", model="a/m", salt="5f" * 32)
        finally:
            for name, real in saved.items():
                setattr(random.Random, name, real)

    def test_the_requests_are_the_same_on_every_version_of_python(self):
        text = json.dumps([workloads.build(name, repeat, "2027-01-11T05", "alpha/fp8", model="a/m", salt="5f" * 32)
                           for name in workloads.NAMES for repeat in range(workloads.REPEATS[name])], sort_keys=True)
        self.assertEqual(hashlib.sha256(text.encode()).hexdigest(), "b06d1ff0c11a42c8fc4050175b68a2507e6b767d8d6561057953879c6781d2c8")

    def test_the_long_answer_request_is_one_brief_drawn_from_the_salt_that_asks_for_about_900_words_of_prose(self):
        (turn,) = workloads.build("long_answer", 0, **KW)
        self.assertEqual((turn["label"], turn["max_tokens"], turn["expect"]), ("long_answer", 16000, {"min_words": 360}))
        # the same share of the length asked for as the short chat's floor, a rule that stood before the long answer was added
        self.assertEqual(workloads.LONG_MIN_WORDS * workloads.CHAT_WORDS, workloads.MIN_WORDS * workloads.LONG_WORDS)
        self.assertEqual(sorted(turn), ["expect", "label", "max_tokens", "messages"])
        self.assertEqual(workloads.needs("long_answer"), None)
        system, ask = turn["messages"][0]["content"], turn["messages"][-1]["content"]
        self.assertTrue(system.startswith("Session reference: %s\n\n" % workloads.nonce("s1", "x", "long_answer", 0, model="a/m", salt="k")))
        self.assertIn("no headings and no lists", system)
        self.assertIn("about 900 words", ask)
        for field in ("Subject:", "Reader:", "Cover, in this order:", "Facts to use:"):
            self.assertEqual(ask.count(field), 1, field)
        self.assertLess(len(json.dumps(turn["messages"])), 1200)
        briefs = [workloads.build("long_answer", 0, **dict(KW, salt="salt-%d" % i))[0]["messages"][-1]["content"] for i in range(200)]
        self.assertEqual(len(set(briefs)), 200)
        for field in ("Subject:", "Reader:", "Cover, in this order:", "Facts to use:"):
            self.assertGreater(len({re.search(field + " (.*)", brief).group(1) for brief in briefs}), 5, field)
        self.assertGreater(len({re.search(r"Facts to use: (.*)", brief).group(1) for brief in briefs}), 150)

    def test_the_ledger_request_is_plain_chat_that_says_in_its_message_everything_the_right_answer_needs(self):
        self.assertEqual(workloads.needs("ledger"), None)
        (turn,) = workloads.build("ledger", 0, **KW)
        self.assertEqual((turn["label"], turn["max_tokens"]), ("ledger", 12000))
        self.assertEqual(sorted(turn), ["expect", "label", "max_tokens", "messages"])
        self.assertEqual(sorted(workloads.body(turn, "a/m", {"only": ["x"]})), ["max_tokens", "messages", "model", "provider", "stream", "stream_options", "usage"])
        system, said = turn["messages"][0]["content"], turn["messages"][-1]["content"]
        self.assertEqual(system, "Session reference: %s\n\nReply with JSON only." % workloads.nonce("s1", "x", "ledger", 0, model="a/m", salt="k"))
        self.assertEqual(sorted(turn["expect"]["values"]), ["category_total_cents", "largest_line", "lines_above"])
        for key in turn["expect"]["values"]:
            self.assertEqual(said.count("\"%s\"" % key), 1, key)
        self.assertIn("quantity times its unit price", said)
        self.assertIn("no code fence", said)
        self.assertEqual(said.count("in the whole ledger"), 2)
        self.assertEqual(len(read_ledger(turn)[0]), 24)

    def test_the_right_answer_to_the_ledger_is_what_a_sum_made_again_from_the_message_alone_gives(self):
        named, places, counts, largest = set(), set(), set(), set()
        for i in range(300):
            (turn,) = workloads.build("ledger", 0, **dict(KW, salt="salt-%d" % i))
            lines, category, above = read_ledger(turn)
            self.assertEqual(len(lines), 24, i)
            total, top, top_code, over = 0, -1, None, 0
            for code, quantity, price, kind in lines:
                total += quantity * price if kind == category else 0
                over += 1 if quantity > above else 0
                if quantity * price > top:
                    top, top_code = quantity * price, code
            self.assertEqual(turn["expect"]["values"], {"category_total_cents": total, "largest_line": top_code, "lines_above": over}, i)
            named.add(category)
            places.add([code for code, _, _, _ in lines].index(top_code))
            counts.add(over)
            largest.add(top_code)
        self.assertEqual(len(named), 4)
        self.assertGreater(len(places), 20)
        self.assertGreater(len(counts), 8)
        self.assertGreater(len(largest), 290)

    def test_no_two_lines_of_a_ledger_can_tie_and_no_quantity_sits_on_the_threshold_asked_about(self):
        for i in range(300):
            (turn,) = workloads.build("ledger", 0, **dict(KW, salt="salt-%d" % i))
            lines, category, above = read_ledger(turn)
            codes, quantities, prices, kinds = zip(*lines)
            self.assertEqual(len(set(codes)), 24, i)
            # every unit price is another prime number and larger than any quantity: no two products of a quantity and a price are equal
            self.assertTrue(all(prime(p) for p in prices), i)
            self.assertEqual(len(set(prices)), 24, i)
            self.assertLess(max(quantities), min(prices), i)
            self.assertGreater(min(quantities), 1, i)
            self.assertEqual(len({q * p for q, p in zip(quantities, prices)}), 24, i)
            self.assertNotIn(above, quantities, i)
            self.assertLessEqual(len(set(kinds)), 4, i)
            self.assertGreaterEqual(min(kinds.count(kind) for kind in set(kinds)), 3, i)
            self.assertEqual(len(set(kinds)), 4, i)
            self.assertIn(category, kinds, i)

    def test_the_three_ledgers_of_a_slot_are_three_different_ledgers(self):
        made = [workloads.build("ledger", repeat, "s1", "alpha", model="a/m", salt="k")[0] for repeat in range(workloads.REPEATS["ledger"])]
        self.assertEqual(len(made), 3)
        self.assertEqual(len({json.dumps(m["expect"]["values"], sort_keys=True) for m in made}), 3)
        self.assertEqual(len({m["messages"][-1]["content"] for m in made}), 3)

    def test_the_ledger_is_the_same_for_every_endpoint_and_model_of_a_slot_and_another_in_every_slot(self):
        one = workloads.build("ledger", 0, "s1", "alpha", model="a/m", salt="k")[0]
        other = workloads.build("ledger", 0, "s1", "beta/fp8", model="b/n", salt="k")[0]
        self.assertEqual((one["expect"], one["messages"][-1]), (other["expect"], other["messages"][-1]))
        self.assertNotEqual(one["messages"][0], other["messages"][0])
        for change in ({"salt": "k2"}, {"slot": "s2"}):
            moved = workloads.build("ledger", 0, **dict(KW, **change))[0]
            self.assertNotEqual(moved["messages"][-1], one["messages"][-1], change)
            self.assertNotEqual(moved["expect"]["values"], one["expect"]["values"], change)


class Checks(unittest.TestCase):
    def test_a_chat_reply_is_right_only_as_real_text_of_the_length_asked_for(self):
        turn = workloads.build("chat_short", 0, **KW)[0]
        self.assertEqual(workloads.check(turn, {"text": "word " * 200, "tools": []}), {"answered": True, "correct": True, "detail": None})
        for short in ("  ", "Sure.", "word " * 100):
            got = workloads.check(turn, {"text": short, "tools": []})
            self.assertEqual((got["answered"], got["correct"]), (False, False), short[:10])

    def test_a_reply_that_carries_the_models_control_markup_is_wrong(self):
        chat = workloads.build("chat_short", 0, **KW)[0]
        for leak in ("</arg_value></tool_call>", "<think>the customer is upset</think>", "<|im_end|>", "<｜end▁of▁sentence｜>", "[TOOL_CALLS]"):
            got = workloads.check(chat, {"text": "word " * 200 + leak, "tools": []})
            self.assertEqual((got["answered"], got["correct"]), (True, False), leak)
            self.assertIn("markup", got["detail"])
        self.assertEqual(workloads.check(chat, {"text": "word " * 200 + "Use the <b>Export</b> button, then x < y > z.", "tools": []})["correct"], True)
        record = workloads.build("long_session", 0, **KW)[0]
        self.assertEqual(workloads.check(record, {"text": record["expect"]["contains"] + "</tool_call>", "tools": []})["correct"], False)
        weather = turn_of("tool_call", "weather")
        self.assertEqual(workloads.check(weather, dict(call(weather, right_call(weather)), text="<tool_call>get_weather"))["correct"], False)
        self.assertEqual(workloads.check(weather, dict(call(weather, right_call(weather)), text="Let me check that for you."))["correct"], True)

    def test_a_long_context_reply_is_correct_only_when_it_gives_the_record_asked_for(self):
        turn = workloads.build("long_session", 0, **KW)[1]
        want = turn["expect"]["contains"]
        self.assertEqual(workloads.check(turn, {"text": "The code is %s." % want, "tool": None}), {"answered": True, "correct": True, "detail": None})
        got = workloads.check(turn, {"text": "The code is QX-00000.", "tool": None})
        self.assertEqual((got["answered"], got["correct"]), (True, False))

    def test_a_long_context_reply_that_names_other_records_too_is_wrong(self):
        turn = workloads.build("long_session", 0, **KW)[1]
        want = turn["expect"]["contains"]
        dump = "Let me look. QX-00001 is Harbor. QX-00002 is Cinder. The answer: %s" % want
        self.assertEqual(workloads.check(turn, {"text": dump, "tool": None})["correct"], False)
        self.assertEqual(workloads.check(turn, {"text": want + "0", "tool": None})["correct"], False)
        self.assertEqual(workloads.check(turn, {"text": "`%s`" % want, "tool": None})["correct"], True)

    def test_a_tool_call_must_name_the_right_tool_parse_fit_the_schema_and_carry_the_values_asked_for(self):
        for kind in workloads.TOOL_KINDS:
            turn = turn_of("tool_call", kind)
            self.assertEqual(workloads.check(turn, call(turn, right_call(turn))), {"answered": True, "correct": True, "detail": None}, kind)
        turn = turn_of("tool_call", "weather")
        args = right_call(turn)
        other = "fahrenheit" if args["unit"] == "celsius" else "celsius"
        cases = {
            "no tool call": {"text": "It is sunny.", "tools": []},
            "wrong tool": call(turn, {"id": "x"}, name="get_time"),
            "arguments are not JSON": {"text": "", "tools": [{"name": "get_weather", "arguments": "{city: Lisbon"}]},
            "schema": call(turn, dict(args, unit="kelvin")),
            "value": call(turn, dict(args, unit=other)),
        }
        for why, reply in cases.items():
            got = workloads.check(turn, reply)
            self.assertEqual(got["correct"], False, why)
            self.assertIn(why.split()[0], got["detail"], why)

    def test_the_right_call_made_once_is_right_and_a_call_to_another_offered_tool_beside_it_is_counted_apart(self):
        turn = turn_of("tool_call", "weather")
        one = {"name": "get_weather", "arguments": json.dumps(right_call(turn))}
        offered = next(t["function"]["name"] for t in turn["tools"] if t["function"]["name"] != "get_weather")
        other = {"name": offered, "arguments": "{\"id\": \"x\"}"}
        self.assertEqual(workloads.check(turn, {"text": "", "tools": [one]}), {"answered": True, "correct": True, "detail": None})
        for calls in ([one, other], [other, one], [other, one, other]):
            got = workloads.check(turn, {"text": "", "tools": calls})
            self.assertEqual((got["correct"], got["detail"], got["extra_calls"]), (True, None, len(calls) - 1))
        got = workloads.check(turn, {"text": "", "tools": [one, one]})
        self.assertEqual((got["correct"], got["detail"]), (False, "2 calls to get_weather where one was asked for"))
        got = workloads.check(turn, {"text": "", "tools": [one, {"name": "not_a_tool", "arguments": "{}"}]})
        self.assertEqual((got["correct"], got["detail"]), (False, "a call to a tool that was not offered: not_a_tool"))
        got = workloads.check(turn, {"text": "", "tools": [other]})
        self.assertEqual((got["correct"], got["detail"]), (False, "wrong tool: %s" % offered))
        self.assertEqual(workloads.check(turn, {"text": "", "tool": one})["correct"], True)
        self.assertEqual(workloads.check(turn, {"text": "", "tool": None})["detail"], "no tool call")

    def test_a_place_is_the_name_asked_for_alone_or_with_its_region(self):
        turn = turn_of("tool_call", "weather")
        args = right_call(turn)
        city = args["city"]
        for good in (city, city.upper(), " %s " % city, "%s, Portugal" % city):
            self.assertEqual(workloads.check(turn, call(turn, dict(args, city=good)))["correct"], True, good)
        for bad in ("Not " + city, city + "ville", "Near %s" % city, ",%s" % city, ": %s" % city, city + " 2", ""):
            self.assertEqual(workloads.check(turn, call(turn, dict(args, city=bad)))["correct"], False, bad)

    def test_a_place_given_with_its_region_and_its_country_is_the_place_asked_for(self):
        turn = turn_of("tool_call", "weather")
        args = right_call(turn)
        city = args["city"]
        for good in ("%s, Uusimaa, Finland" % city, "%s,Uusimaa,Finland" % city, "%s, Regi\u00f3n Metropolitana, Chile" % city, "%s, \u00cele-de-France" % city,
                     "%s, Vi\u1ec7t Nam" % city, "%s, St. John's, N.L." % city, "%s, D.C." % city):
            self.assertEqual(workloads.check(turn, call(turn, dict(args, city=good)))["correct"], True, good)
        for bad in ("%s, Uusimaa, Finland, Europe" % city, "%s, 2" % city, "%s, , Finland" % city, "%s," % city, "%s, Finland," % city, "%s; Finland" % city,
                    "%s, Finland (capital)" % city, "%s, ." % city, "%s, -" % city, "%s, Finland and Oslo, Norway, too" % city, "%s Finland" % city,
                    "Finland, %s" % city, "%s, 12 Main Street" % city, "%s, Zone 4" % city, "%s, Finland 00100" % city, "%s, Finland / Oslo" % city):
            self.assertEqual(workloads.check(turn, call(turn, dict(args, city=bad)))["correct"], False, bad)

    def test_a_place_or_a_title_with_a_full_stop_added_is_not_the_value_asked_for(self):
        weather, ticket = turn_of("tool_call", "weather"), turn_of("tool_call", "ticket")
        place, opened = right_call(weather), right_call(ticket)
        self.assertEqual(workloads.check(weather, call(weather, dict(place, city=place["city"] + ".")))["correct"], False)
        self.assertEqual(workloads.check(ticket, call(ticket, dict(opened, title=opened["title"] + ".")))["correct"], False)
        self.assertEqual(workloads.check(ticket, call(ticket, dict(opened, title="'%s'" % opened["title"])))["correct"], False)
        self.assertEqual(workloads.check(ticket, call(ticket, dict(opened, title=opened["title"].upper())))["correct"], True)

    def test_an_identifier_a_name_a_title_and_tags_must_match_exactly(self):
        turn = turn_of("tool_call", "orders")
        args = right_call(turn)
        self.assertEqual(workloads.check(turn, call(turn, dict(args, limit=float(args["limit"]))))["correct"], True)
        self.assertEqual(workloads.check(turn, call(turn, dict(args, customer_id=args["customer_id"] + "0")))["correct"], False)
        self.assertEqual(workloads.check(turn, call(turn, dict(args, limit=args["limit"] + 0.5)))["correct"], False)
        self.assertEqual(workloads.check(turn, call(turn, dict(args, limit=args["limit"] + 1)))["correct"], False)
        ticket = turn_of("tool_call", "ticket")
        good = right_call(ticket)
        last = good["assignee"]["name"].split()[1]
        self.assertEqual(workloads.check(ticket, call(ticket, dict(good, tags=[t.upper() for t in reversed(good["tags"])])))["correct"], True)
        wrong = {
            "another first name": dict(good, assignee=dict(good["assignee"], name="Bob " + last)),
            "the family name alone": dict(good, assignee=dict(good["assignee"], name=last)),
            "a longer name": dict(good, assignee=dict(good["assignee"], name=good["assignee"]["name"] + "e")),
            "a title with more in it": dict(good, title="Re: " + good["title"]),
            "a tag in the plural": dict(good, tags=[good["tags"][0] + "s", good["tags"][1]]),
            "a third tag": dict(good, tags=good["tags"] + ["extra"]),
            "tags that are not text": dict(good, tags=[1, {"a": 2}]),
        }
        for why, args in wrong.items():
            got = workloads.check(ticket, call(ticket, args))
            self.assertEqual((got["correct"], got["detail"][:5] in ("value", "schem")), (False, True), why)

    def test_a_long_answer_is_right_only_as_text_of_at_least_360_words(self):
        (turn,) = workloads.build("long_answer", 0, **KW)
        self.assertEqual(workloads.check(turn, {"text": "word " * 360, "tools": []}), {"answered": True, "correct": True, "detail": None})
        self.assertEqual(workloads.check(turn, {"text": "word\n\n" * 900, "tools": []})["correct"], True)
        for short in ("", "Sure.", "word " * 200, "word " * 359):
            got = workloads.check(turn, {"text": short, "tools": []})
            self.assertEqual((got["answered"], got["correct"]), (False, False), len(short))
        self.assertEqual(workloads.check(turn, {"text": "word " * 359, "tools": []})["detail"], "359 words where at least 360 were asked for")
        leaked = workloads.check(turn, {"text": "word " * 700 + "</think>", "tools": []})
        self.assertEqual((leaked["answered"], leaked["correct"]), (True, False))

    def test_a_ledger_reply_is_right_only_as_the_json_object_with_all_three_values_exactly_right(self):
        (turn,) = workloads.build("ledger", 0, **KW)
        good = dict(turn["expect"]["values"])
        total, code, count = good["category_total_cents"], good["largest_line"], good["lines_above"]
        other = next(c for c, _, _, _ in read_ledger(turn)[0] if c != code)
        self.assertEqual(workloads.check(turn, say(good)), {"answered": True, "correct": True, "detail": None})
        for fine in (dict(good, category_total_cents=float(total)), dict(good, largest_line=code.lower()), dict(reversed(list(good.items())))):
            self.assertEqual(workloads.check(turn, say(fine))["correct"], True, fine)
        wrong = {
            "a cent too many": dict(good, category_total_cents=total + 1), "a cent too few": dict(good, category_total_cents=total - 1),
            "the total in dollars": dict(good, category_total_cents=total / 100.0), "the total as text": dict(good, category_total_cents=str(total)),
            "half a cent off": dict(good, category_total_cents=total + 0.5), "no total": dict(good, category_total_cents=None),
            "another line": dict(good, largest_line=other), "the code with more": dict(good, largest_line=code + " (line 3)"),
            "the code as a number": dict(good, largest_line=int(code.split("-")[1])),
            "one line too many": dict(good, lines_above=count + 1), "one line too few": dict(good, lines_above=count - 1),
            "the count as text": dict(good, lines_above=str(count)), "the count as a truth value": dict(good, lines_above=True),
            "a key left out": {k: v for k, v in good.items() if k != "lines_above"}, "a key added": dict(good, note="checked twice"),
        }
        for why, obj in wrong.items():
            got = workloads.check(turn, say(obj))
            self.assertEqual((got["answered"], got["correct"], got["detail"][:5] in ("value", "schem")), (True, False, True), why)
        self.assertEqual(workloads.check(turn, {"text": "", "tools": []}), {"answered": False, "correct": False, "detail": "no text"})

    def test_a_ledger_reply_is_read_as_structured_output_is_white_space_around_it_and_nothing_else(self):
        (turn,) = workloads.build("ledger", 0, **KW)
        invoice = turn_of("json_schema", "invoice")
        for request, good in ((turn, dict(turn["expect"]["values"])), (invoice, right_object(invoice))):
            text = json.dumps(good)
            for fine in (text, "\n  %s \n" % text, json.dumps(good, indent=2), "\t" + text):
                self.assertEqual(workloads.check(request, {"text": fine, "tools": []})["correct"], True, fine[:20])
            for bad in ("```json\n%s\n```" % text, "```\n%s\n```" % text, "Here is the result: " + text, text + " Done.", "[%s]" % text, text + text,
                        "\ufeff" + text, json.dumps(text)):
                got = workloads.check(request, {"text": bad, "tools": []})
                self.assertEqual((got["answered"], got["correct"]), (True, False), bad[:20])
        self.assertEqual(workloads.check(turn, {"text": "<think>sum the lines</think>" + json.dumps(turn["expect"]["values"]), "tools": []})["detail"], "not JSON")
        marked = dict(turn["expect"]["values"], largest_line="<|im_end|>")
        self.assertEqual(workloads.check(turn, say(marked))["correct"], False)

    def test_an_amount_is_right_to_the_cent_and_wrong_a_cent_off(self):
        turn = turn_of("json_schema", "invoice")
        good = right_object(turn)
        first, rest = good["line_items"][0], good["line_items"][1:]
        for off in (0.01, -0.01, 0.006, -0.006, 0.02, 0.1, 0.49, -0.49):
            self.assertEqual(workloads.check(turn, say(dict(good, total=good["total"] + off)))["correct"], False, off)
            self.assertEqual(workloads.check(turn, say(dict(good, line_items=[dict(first, amount=first["amount"] + off)] + rest)))["correct"], False, off)
        for noise in (0.0, 1e-9, -1e-9, 0.004, -0.004):
            self.assertEqual(workloads.check(turn, say(dict(good, total=good["total"] + noise)))["correct"], True, noise)
            self.assertEqual(workloads.check(turn, say(dict(good, line_items=[dict(first, amount=first["amount"] + noise)] + rest)))["correct"], True, noise)

    def test_structured_output_must_parse_and_fit_the_schema_and_values(self):
        turn = turn_of("json_schema", "invoice")
        good = right_object(turn)
        self.assertEqual(workloads.check(turn, say(good)), {"answered": True, "correct": True, "detail": None})
        self.assertEqual(workloads.check(turn, {"text": "```json\n%s\n```" % json.dumps(good), "tools": []})["correct"], False)
        self.assertEqual(workloads.check(turn, say(dict(good, total=str(good["total"]))))["correct"], False)
        self.assertEqual(workloads.check(turn, say(dict(good, extra=1)))["correct"], False)
        self.assertEqual(workloads.check(turn, say(dict(good, total=good["total"] + 1)))["correct"], False)

    def test_a_schema_only_reply_is_right_only_with_the_queue_the_schema_says_handles_the_message(self):
        (turn,) = workloads.build("schema_only", 0, **KW)
        right = turn["expect"]["values"]["queue"]
        self.assertEqual(workloads.check(turn, say({"queue": right})), {"answered": True, "correct": True, "detail": None})
        for code in turn["expect"]["schema"]["properties"]["queue"]["enum"]:
            if code != right:
                self.assertEqual(workloads.check(turn, say({"queue": code}))["correct"], False)
        self.assertEqual(workloads.check(turn, say({"queue": "billing"}))["correct"], False)
        self.assertEqual(workloads.check(turn, say({"queue": right, "urgent": True}))["correct"], False)

    def test_an_invoice_must_name_the_vendor_exactly_and_give_each_line_its_own_amount(self):
        turn = turn_of("json_schema", "invoice")
        good = right_object(turn)
        vendor, lines = good["vendor"], good["line_items"]
        for bad in ("," + vendor, ": " + vendor, vendor + " Ltd", vendor.split()[0], ""):
            self.assertEqual(workloads.check(turn, say(dict(good, vendor=bad)))["correct"], False, bad)
        self.assertEqual(workloads.check(turn, say(dict(good, vendor=vendor.upper())))["correct"], True)
        self.assertEqual(workloads.check(turn, say(dict(good, line_items=list(reversed(lines)))))["correct"], True)
        swapped = [dict(lines[0], amount=lines[1]["amount"]), dict(lines[1], amount=lines[0]["amount"]), lines[2]]
        got = workloads.check(turn, say(dict(good, line_items=swapped)))
        self.assertEqual((got["correct"], got["detail"][:5]), (False, "value"))
        self.assertEqual(workloads.check(turn, say(dict(good, line_items=lines[:2])))["correct"], False)
        self.assertEqual(workloads.check(turn, say(dict(good, line_items=lines + [lines[0]])))["correct"], False)
        renamed = [dict(lines[0], description="Something else")] + lines[1:]
        self.assertEqual(workloads.check(turn, say(dict(good, line_items=renamed)))["correct"], False)

    def test_a_summary_is_right_as_real_text_with_nothing_of_the_surrounding_json_left_in_it(self):
        turn = turn_of("json_schema", "triage")
        good = right_object(turn)
        for fine in ("Users cannot sign in.", "No user has been able to sign in since 09:10", "Users report \"cannot sign in\"",
                     "Ningún usuario puede iniciar sesión."):
            self.assertEqual(workloads.check(turn, say(dict(good, summary=fine)))["correct"], True, fine)
        for bad in (".....", "Users cannot sign in and the status page is green },", "Outage.", "", "Users cannot sign in\"", "Users cannot sign in {",
                    "Users cannot sign in:", "Users cannot sign in <|im_end|>"):
            got = workloads.check(turn, say(dict(good, summary=bad)))
            self.assertEqual(got["correct"], False, bad)
        self.assertEqual(workloads.check(turn, say(dict(good, urgent=not good["urgent"])))["correct"], False)
        self.assertEqual(workloads.check(turn, say(dict(good, category="other" if good["category"] != "other" else "billing")))["correct"], False)

    def test_the_schema_checker_knows_types_required_enum_arrays_and_closed_objects(self):
        s = {"type": "object", "required": ["a"], "additionalProperties": False,
             "properties": {"a": {"type": "integer"}, "b": {"type": "array", "items": {"type": "string", "enum": ["x", "y"]}}}}
        self.assertEqual(workloads.fits({"a": 1, "b": ["x"]}, s), None)
        self.assertEqual(workloads.fits({"a": 5.0}, s), None)
        self.assertIn("a", workloads.fits({"b": []}, s))
        self.assertIn("integer", workloads.fits({"a": 1.5}, s))
        self.assertIn("integer", workloads.fits({"a": True}, s))
        self.assertIn("z", workloads.fits({"a": 1, "b": ["z"]}, s))
        self.assertIn("c", workloads.fits({"a": 1, "c": 2}, s))

    def test_no_reply_can_make_the_grader_raise(self):
        orders, invoice, triage = turn_of("tool_call", "orders"), turn_of("json_schema", "invoice"), turn_of("json_schema", "triage")
        args, good = right_call(orders), right_object(invoice)
        hostile = ["1e999", "-1e999", "NaN", "Infinity", "1" + "0" * 400, "1" + "0" * 5000, "[" * 100000, "{\"a\":" * 50000, "null", "[]", "\"x\"", "\u0000"]
        for value in hostile:
            text = json.dumps(dict(args, limit="@")).replace("\"@\"", value)
            got = workloads.check(orders, {"text": "", "tools": [{"name": "search_orders", "arguments": text}]})
            self.assertEqual(got["correct"], False, value[:20])
            text = json.dumps(dict(good, total="@")).replace("\"@\"", value)
            self.assertEqual(workloads.check(invoice, {"text": text, "tools": []})["correct"], False, value[:20])
            self.assertEqual(workloads.check(triage, {"text": value, "tools": []})["correct"], False, value[:20])
        for number in (float("inf"), float("nan"), 10 ** 400):
            self.assertIsNotNone(workloads.fits({"a": number}, {"type": "object", "properties": {"a": {"type": "integer"}}}) if number != 10 ** 400 else "an integer of any size is an integer")
        self.assertIsNotNone(workloads.fits(float("inf"), {"type": "number"}))
        self.assertIsNotNone(workloads.fits(float("nan"), {"type": "number"}))
        self.assertEqual(workloads.check(orders, {"text": "", "tools": [{"name": "search_orders", "arguments": None}]})["correct"], False)
        self.assertEqual(workloads.check(orders, {"text": "", "tools": [{"name": None, "arguments": "{}"}]})["correct"], False)
        self.assertEqual(workloads.check(orders, {"text": "", "tools": [None]})["correct"], False)


if __name__ == "__main__":
    unittest.main()
