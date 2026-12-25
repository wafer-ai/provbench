import json
import unittest

from provbench import stream


def sse(t, obj):
    return (t, "data: " + (obj if isinstance(obj, str) else json.dumps(obj)))


def delta(**d):
    return {"choices": [{"delta": d}]}


class Consume(unittest.TestCase):
    def test_keep_alive_lines_role_only_and_empty_chunks_are_not_a_first_token(self):
        got = stream.consume([(0.10, ": OPENROUTER PROCESSING"), sse(0.20, delta(role="assistant")), sse(0.25, delta(content="")),
                              sse(0.40, delta(content="Hello")), sse(0.90, delta(content=" there")),
                              sse(0.95, {"choices": [{"delta": {}, "finish_reason": "stop"}]}), sse(1.00, "[DONE]")])
        self.assertEqual(got["first_byte"], 0.10)
        self.assertEqual(got["first_token"], 0.40)
        self.assertEqual(got["first_answer"], 0.40)
        self.assertEqual(got["last_token"], 0.90)
        self.assertEqual(got["closed"], 1.00)
        self.assertEqual(got["text"], "Hello there")
        self.assertEqual(got["finish"], "stop")
        self.assertEqual(got["chunks"], 2)

    def test_thinking_is_a_first_token_but_not_a_first_answer_and_is_kept_apart(self):
        got = stream.consume([sse(0.3, delta(reasoning="Let me think")), sse(0.6, delta(reasoning_content=" more")),
                              sse(2.0, delta(content="Answer")), sse(2.1, "[DONE]")])
        self.assertEqual((got["first_token"], got["first_reasoning"], got["first_answer"]), (0.3, 0.3, 2.0))
        self.assertEqual(got["reasoning_chars"], len("Let me think more"))
        self.assertEqual(got["text"], "Answer")

    def test_a_tool_call_is_an_answer_and_its_arguments_are_joined_in_order(self):
        got = stream.consume([sse(0.5, delta(tool_calls=[{"index": 0, "function": {"name": "get_weather", "arguments": "{\"city\":"}}])),
                              sse(0.7, delta(tool_calls=[{"index": 0, "function": {"arguments": " \"Lisbon\"}"}}])),
                              sse(0.8, {"choices": [{"delta": {}, "finish_reason": "tool_calls"}]})])
        self.assertEqual(got["tool"], {"name": "get_weather", "arguments": "{\"city\": \"Lisbon\"}"})
        self.assertEqual((got["first_answer"], got["first_tool"], got["last_token"]), (0.5, 0.5, 0.7))
        self.assertEqual(got["closed"], None)

    def test_usage_and_charge_are_kept_exactly_as_reported(self):
        got = stream.consume([sse(0.4, delta(content="x")), sse(0.5, {"choices": [], "usage": {
            "prompt_tokens": 1200, "completion_tokens": 300, "cost": 0.0042,
            "prompt_tokens_details": {"cached_tokens": 1000}, "completion_tokens_details": {"reasoning_tokens": 250}}})])
        self.assertEqual(got["usage"], {"prompt": 1200, "cached": 1000, "completion": 300, "reasoning": 250})
        self.assertEqual(got["charged_usd"], 0.0042)

    def test_missing_usage_stays_unknown_and_is_never_estimated(self):
        got = stream.consume([sse(0.4, delta(content="x"))])
        self.assertEqual(got["usage"], {"prompt": None, "cached": None, "completion": None, "reasoning": None})
        self.assertEqual(got["charged_usd"], None)

    def test_an_error_inside_a_stream_that_answered_200_is_recorded(self):
        got = stream.consume([sse(0.4, delta(content="par")), sse(0.6, {"error": {"code": 502, "message": "upstream closed"}})])
        self.assertEqual(got["stream_error"], {"code": 502, "message": "upstream closed"})
        self.assertEqual(got["text"], "par")

    def test_the_provider_and_tier_that_served_the_reply_are_read_from_the_stream(self):
        got = stream.consume([sse(0.4, dict(delta(content="x"), provider="Together", service_tier="flex"))])
        self.assertEqual(got["served_by"], "Together")
        self.assertEqual(got["served_tier"], "flex")
        self.assertEqual(stream.consume([sse(0.4, dict(delta(content="x"), service_tier=None))])["served_tier"], None)

    def test_the_time_of_every_chunk_is_kept(self):
        got = stream.consume([sse(0.3, delta(reasoning="a")), sse(0.5, delta(content="b")), sse(0.9, delta(content="c")), sse(1.0, "[DONE]")])
        self.assertEqual(got["times"], [0.3, 0.5, 0.9])


class Outcome(unittest.TestCase):
    def test_outcomes_are_named_and_every_attempt_gets_exactly_one(self):
        base = {"text": "ok", "tool": None, "stream_error": None, "finish": "stop", "first_answer": 0.4}
        self.assertEqual(stream.outcome(200, None, base), "answered")
        self.assertEqual(stream.outcome(429, None, None), "rate_limited")
        self.assertEqual(stream.outcome(503, None, None), "server_error")
        self.assertEqual(stream.outcome(400, None, None), "rejected")
        self.assertEqual(stream.outcome(None, "timeout", None), "timeout")
        self.assertEqual(stream.outcome(None, "transport", None), "transport_error")
        self.assertEqual(stream.outcome(200, None, dict(base, stream_error={"code": 502, "message": "x"})), "stream_error")
        self.assertEqual(stream.outcome(200, None, dict(base, text="", first_answer=None, finish="length")), "no_answer_length")
        self.assertEqual(stream.outcome(200, None, dict(base, text="", first_answer=None, finish="stop")), "empty")
        self.assertEqual(stream.outcome(200, "timeout", dict(base, text="par")), "timeout")


    def test_what_is_our_own_fault_gets_its_own_name_and_is_never_the_endpoints_failure(self):
        for status in (401, 402, 403):
            self.assertEqual(stream.outcome(status, None, None), "account_refused")
        self.assertEqual(stream.outcome(None, "connect", None), "client_failure")
        self.assertEqual(stream.outcome(404, None, None), "rejected")

    def test_a_reply_that_was_cut_off_did_not_answer(self):
        base = {"text": "word " * 200, "tool": None, "stream_error": None, "first_answer": 0.4}
        for finish in ("length", None, "error", "content_filter"):
            self.assertEqual(stream.outcome(200, None, dict(base, finish=finish)), "cut_off", finish)
        for finish in ("stop", "tool_calls"):
            self.assertEqual(stream.outcome(200, None, dict(base, finish=finish)), "answered")

    def test_a_line_that_cannot_be_read_never_raises_and_is_recorded(self):
        for bad in ("null", "5", "[1]", json.dumps({"choices": {"delta": {"content": "x"}}}), json.dumps({"choices": [None]}),
                    json.dumps({"choices": [{"delta": None}]}), json.dumps({"choices": [{"delta": {"tool_calls": [None]}}]}),
                    json.dumps({"usage": "none", "choices": []})):
            got = stream.consume([sse(0.2, bad), sse(0.4, delta(content="ok"))])
            self.assertEqual(got["text"], "ok", bad)
        self.assertEqual(stream.consume([sse(0.2, "null")])["stream_error"]["code"], "unreadable")
        self.assertEqual(stream.outcome(200, None, stream.consume([sse(0.2, "[1]"), sse(0.4, delta(content="ok")), sse(0.5, {"choices": [{"delta": {}, "finish_reason": "stop"}]})])), "stream_error")

    def test_content_sent_as_parts_and_tool_arguments_sent_as_an_object_are_read(self):
        got = stream.consume([sse(0.3, delta(content=[{"type": "text", "text": "Hel"}, {"type": "text", "text": "lo"}])),
                              sse(0.5, delta(tool_calls=[{"index": 0, "function": {"name": "f", "arguments": {"city": "Lisbon"}}}]))])
        self.assertEqual(got["text"], "Hello")
        self.assertEqual(json.loads(got["tool"]["arguments"]), {"city": "Lisbon"})

    def test_thinking_text_is_kept_so_a_reply_with_no_answer_can_be_read_afterwards(self):
        got = stream.consume([sse(0.3, delta(reasoning="Let me think")), sse(0.6, delta(reasoning_content=" more"))])
        self.assertEqual((got["reasoning"], got["reasoning_chars"], got["text"]), ("Let me think more", 17, ""))
        both = stream.consume([sse(0.3, delta(reasoning="same", reasoning_content="same"))])
        self.assertEqual((both["reasoning"], both["reasoning_chars"]), ("same", 4))


    def test_the_size_of_the_first_piece_is_kept_so_speed_can_be_timed_from_the_first_piece_on(self):
        got = stream.consume([sse(0.3, delta(reasoning="abcd")), sse(0.5, delta(content="efghij")), sse(0.9, delta(content="kl"))])
        self.assertEqual((got["first_chars"], got["chars"]), (4, 12))
        tool = stream.consume([sse(0.5, delta(tool_calls=[{"index": 0, "function": {"name": "f", "arguments": "{\"a\":"}}])),
                               sse(0.7, delta(tool_calls=[{"index": 0, "function": {"arguments": "1}"}}]))])
        self.assertEqual((tool["first_chars"], tool["chars"]), (5, 7))
        self.assertEqual((stream.consume([])["first_chars"], stream.consume([])["chars"]), (0, 0))

    def test_every_tool_call_is_kept_whatever_its_place_in_the_stream(self):
        call = lambda index, name, args, **more: dict({"index": index, "function": {"name": name, "arguments": args}}, **more)  # noqa: E731
        two = stream.consume([sse(0.5, delta(tool_calls=[call(0, "get_weather", "{\"city\": \"Lisbon\"}")])),
                              sse(0.6, delta(tool_calls=[call(1, "get_time", "{\"id\": \"x\"}")]))])
        self.assertEqual(two["tools"], [{"name": "get_weather", "arguments": "{\"city\": \"Lisbon\"}"}, {"name": "get_time", "arguments": "{\"id\": \"x\"}"}])
        self.assertEqual(two["tool"], two["tools"][0])
        late = stream.consume([sse(0.5, delta(tool_calls=[call(1, "get_weather", "{}")]))])
        self.assertEqual((late["tools"], late["first_answer"]), ([{"name": "get_weather", "arguments": "{}"}], 0.5))
        bare = stream.consume([sse(0.5, delta(tool_calls=[{"id": "a", "function": {"name": "f", "arguments": "{\"a\":"}}])),
                               sse(0.6, delta(tool_calls=[{"function": {"arguments": "1}"}}])),
                               sse(0.7, delta(tool_calls=[{"id": "b", "function": {"name": "g", "arguments": "{}"}}]))])
        self.assertEqual(bare["tools"], [{"name": "f", "arguments": "{\"a\":1}"}, {"name": "g", "arguments": "{}"}])
        named = stream.consume([sse(0.5, delta(tool_calls=[{"function": {"name": "f", "arguments": "{}"}}])),
                                sse(0.6, delta(tool_calls=[{"function": {"name": "g", "arguments": "{}"}}]))])
        self.assertEqual([c["name"] for c in named["tools"]], ["f", "g"])
        self.assertEqual((stream.consume([])["tools"], stream.consume([])["tool"]), ([], None))

    def test_a_data_line_that_is_not_json_is_a_stream_error_and_never_dropped_in_silence(self):
        got = stream.consume([sse(0.2, delta(content="Hel")), (0.3, 'data: {"choices": [{"delta": {"content": "lo wor'), sse(0.4, delta(content="ld")),
                              sse(0.5, {"choices": [{"delta": {}, "finish_reason": "stop"}]})])
        self.assertEqual(got["stream_error"]["code"], "unreadable")
        self.assertEqual(got["text"], "Helld")
        self.assertEqual(stream.outcome(200, None, got), "stream_error")

    def test_white_space_alone_is_not_a_first_token(self):
        got = stream.consume([sse(0.05, delta(content="\n")), sse(0.06, delta(reasoning="  ")), sse(4.0, delta(content="Hello")), sse(4.5, delta(content=" there"))])
        self.assertEqual((got["first_token"], got["first_answer"], got["last_token"]), (4.0, 4.0, 4.5))
        self.assertEqual((got["first_chars"], got["chars"], got["chunks"]), (8, 14, 4))
        only = stream.consume([sse(0.05, delta(content="\n \n"))])
        self.assertEqual((only["first_token"], only["first_answer"]), (None, None))
        name = stream.consume([sse(0.3, delta(tool_calls=[{"index": 0, "function": {"name": "f", "arguments": ""}}]))])
        self.assertEqual(name["first_token"], 0.3)

    def test_the_size_of_every_piece_is_kept_beside_its_time(self):
        got = stream.consume([sse(0.3, delta(reasoning="abcd")), sse(0.5, delta(content="efghij")), sse(0.9, delta(content="kl"))])
        self.assertEqual((got["times"], got["sizes"]), ([0.3, 0.5, 0.9], [4, 6, 2]))

    def test_thinking_sent_only_as_reasoning_details_is_read_and_the_same_text_is_counted_once(self):
        got = stream.consume([sse(0.3, delta(reasoning_details=[{"type": "reasoning.text", "text": "Let me"}, {"type": "reasoning.encrypted", "data": "zz"}])),
                              sse(0.5, delta(reasoning=" think", reasoning_details=[{"type": "reasoning.text", "text": " think"}]))])
        self.assertEqual((got["reasoning"], got["first_token"], got["first_reasoning"]), ("Let me think", 0.3, 0.3))

    def test_a_reply_that_only_thought_is_named_for_what_it_did(self):
        base = {"text": "", "tool": None, "stream_error": None, "finish": "stop", "first_answer": None}
        self.assertEqual(stream.outcome(200, None, dict(base, reasoning="The customer wants a refund, so")), "thinking_only")
        self.assertEqual(stream.outcome(200, None, dict(base, reasoning="  ")), "empty")
        self.assertEqual(stream.outcome(200, None, dict(base, reasoning="x", finish="length")), "no_answer_length")

    def test_a_count_or_a_charge_that_is_not_a_plain_number_stays_unknown(self):
        for bad in ("12", True, float("nan"), float("inf"), None, [1], {"n": 1}):
            got = stream.consume([sse(0.2, {"choices": [], "usage": {"prompt_tokens": bad, "completion_tokens": bad, "cost": bad,
                                                               "prompt_tokens_details": {"cached_tokens": bad}, "completion_tokens_details": {"reasoning_tokens": bad}}})])
            self.assertEqual((got["usage"], got["charged_usd"]), ({"prompt": None, "cached": None, "completion": None, "reasoning": None}, None), repr(bad))
            self.assertIsNone(got["stream_error"], repr(bad))

    def test_the_routers_own_id_for_the_reply_and_whose_provider_key_paid_are_kept(self):
        got = stream.consume([sse(0.2, dict(delta(content="ok"), id="gen-1766600000-abc")), sse(0.3, dict(delta(content="!"), id="gen-other")),
                              sse(0.4, {"choices": [], "usage": {"prompt_tokens": 5, "completion_tokens": 2, "cost": 0.001, "is_byok": False}})])
        self.assertEqual((got["generation_id"], got["byok"]), ("gen-1766600000-abc", False))
        self.assertEqual((stream.consume([])["generation_id"], stream.consume([])["byok"]), (None, None))


STOP = {"choices": [{"delta": {}, "finish_reason": "stop"}]}
FULL = {"prompt_tokens": 1200, "completion_tokens": 300, "cost": 0.5, "prompt_tokens_details": {"cached_tokens": 1000},
        "completion_tokens_details": {"reasoning_tokens": 250}}
COUNTED = {"prompt": 1200, "cached": 1000, "completion": 300, "reasoning": 250}


def usages(*objects):
    return stream.consume([sse(0.4, delta(content="x"))] + [sse(0.5 + i / 10, {"choices": [], "usage": u}) for i, u in enumerate(objects)])


class NothingVisible(unittest.TestCase):
    UNSEEN = ("\u200b", "\ufeff", "\u200b\u200c\u200d\u2060", "\ufeff \n\t", "\u00ad", "\ufe0f", "\u200e\u202a\u202c", "\x00\x1f\x7f", "\u2800\u3164",
              "\ud800", "\U000e0001\U000e007f", "\u00a0\u3000\u2028")

    def test_a_piece_of_text_that_shows_nothing_is_neither_the_first_token_nor_the_first_answer(self):
        for unseen in self.UNSEEN:
            got = stream.consume([sse(0.05, delta(content=unseen)), sse(0.06, delta(reasoning=unseen)), sse(4.0, delta(reasoning="Let me see.")),
                                  sse(9.0, delta(content="Hello")), sse(9.5, delta(content=" there"))])
            self.assertEqual((got["first_token"], got["first_reasoning"], got["first_answer"]), (4.0, 4.0, 9.0), ascii(unseen))
            self.assertEqual((got["text"], got["chunks"], got["last_token"]), (unseen + "Hello there", 5, 9.5), ascii(unseen))
            self.assertEqual(got["first_chars"], 2 * len(unseen) + len("Let me see."), ascii(unseen))

    def test_a_piece_that_shows_anything_beside_what_cannot_be_seen_is_a_first_token(self):
        for shown in ("\u200bH", "\ufeff.", " \u200d7", "\u200b\u00e9", "\ufeff\u4f60", "\u200b\U0001f600", "-"):
            got = stream.consume([sse(0.3, delta(content=shown)), sse(4.0, delta(content="Hello"))])
            self.assertEqual((got["first_token"], got["first_answer"]), (0.3, 0.3), ascii(shown))
            thought = stream.consume([sse(0.3, delta(reasoning=shown)), sse(4.0, delta(content="Hello"))])
            self.assertEqual((thought["first_token"], thought["first_reasoning"], thought["first_answer"]), (0.3, 0.3, 4.0), ascii(shown))

    def test_a_tool_call_piece_with_neither_a_name_nor_arguments_is_neither_the_first_token_nor_an_answer(self):
        real = {"index": 0, "function": {"name": "get_weather", "arguments": "{\"city\": \"Lisbon\"}"}}
        headers = ({"index": 0, "id": "call_1", "type": "function", "function": {"name": "", "arguments": ""}}, {"index": 0}, {"index": 0, "function": {}},
                   {"index": 0, "id": "call_1", "function": {"name": None, "arguments": None}}, {"index": 0, "function": {"arguments": " \n"}})
        hidden = stream.consume([sse(0.05, delta(tool_calls=[{"index": 0, "function": {"name": "\u200b", "arguments": "\ufeff"}}])), sse(4.0, delta(tool_calls=[real]))])
        self.assertEqual((hidden["first_token"], hidden["first_answer"], hidden["first_tool"]), (4.0, 4.0, 4.0))
        for header in headers:
            got = stream.consume([sse(0.05, delta(tool_calls=[header])), sse(4.0, delta(tool_calls=[real])),
                                  sse(4.1, {"choices": [{"delta": {}, "finish_reason": "tool_calls"}]})])
            self.assertEqual((got["first_token"], got["first_answer"], got["first_tool"]), (4.0, 4.0, 4.0), header)
            self.assertEqual((len(got["tools"]), got["tools"][0]["name"]), (1, "get_weather"), header)
            self.assertEqual(json.loads(got["tools"][0]["arguments"]), {"city": "Lisbon"}, header)
            alone = stream.consume([sse(0.05, delta(tool_calls=[header])), sse(0.1, {"choices": [{"delta": {}, "finish_reason": "tool_calls"}]})])
            self.assertEqual((alone["first_token"], alone["first_answer"], alone["first_tool"]), (None, None, None), header)
            self.assertEqual(stream.outcome(200, None, alone), "empty", header)

    def test_a_tool_call_piece_with_a_name_or_with_arguments_is_a_first_token(self):
        for piece in ({"index": 0, "function": {"name": "f"}}, {"index": 0, "function": {"name": "f", "arguments": ""}}, {"index": 0, "function": {"arguments": "{"}},
                      {"index": 0, "function": {"arguments": {"a": 1}}}):
            got = stream.consume([sse(0.3, delta(tool_calls=[piece]))])
            self.assertEqual((got["first_token"], got["first_answer"], got["first_tool"]), (0.3, 0.3, 0.3), piece)

    def test_a_tool_call_piece_that_shows_nothing_is_still_kept_among_the_pieces_so_the_row_shows_that_it_came(self):
        got = stream.consume([sse(0.05, delta(tool_calls=[{"index": 0, "function": {"arguments": ""}}])),
                              sse(4.0, delta(tool_calls=[{"index": 0, "function": {"name": "f", "arguments": "{}"}}]))])
        self.assertEqual((got["chunks"], got["times"], got["sizes"], got["first_token"], got["first_chars"]), (2, [0.05, 4.0], [0, 2], 4.0, 2))

    def test_thinking_that_shows_nothing_is_not_thinking_only(self):
        got = stream.consume([sse(0.3, delta(reasoning="\u200b\ufeff")), sse(0.4, STOP)])
        self.assertEqual((got["first_token"], got["first_reasoning"]), (None, None))
        self.assertEqual(stream.outcome(200, None, got), "empty")
        self.assertEqual(stream.outcome(200, None, stream.consume([sse(0.3, delta(reasoning=".")), sse(0.4, STOP)])), "thinking_only")


class Usage(unittest.TestCase):
    def test_one_usage_object_is_counted_as_one_and_none_as_none(self):
        self.assertEqual((usages(FULL)["usage_objects"], usages(FULL)["usage_lowered"]), (1, []))
        self.assertEqual((usages()["usage_objects"], usages()["usage_lowered"]), (0, []))
        self.assertEqual((usages(None, None)["usage_objects"], usages(None, None)["usage"]["prompt"]), (0, None))

    def test_a_later_usage_object_never_takes_away_what_an_earlier_one_reported(self):
        for later in ({}, {"prompt_tokens": 1200, "completion_tokens": 300}, {"cost": None, "prompt_tokens_details": None}, {"cost": "0.1", "prompt_tokens": True}):
            got = usages(FULL, later)
            self.assertEqual((got["usage"], got["charged_usd"]), (COUNTED, 0.5), later)
            self.assertEqual((got["usage_objects"], got["usage_lowered"]), (2, []), later)

    def test_a_later_usage_object_fills_what_an_earlier_one_left_out(self):
        got = usages({"prompt_tokens": 1200, "prompt_tokens_details": {"cached_tokens": 1000}},
                     {"completion_tokens": 300, "cost": 0.5, "completion_tokens_details": {"reasoning_tokens": 250}})
        self.assertEqual((got["usage"], got["charged_usd"], got["usage_objects"], got["usage_lowered"]), (COUNTED, 0.5, 2, []))
        late = usages({}, FULL)
        self.assertEqual((late["usage"], late["charged_usd"], late["usage_objects"]), (COUNTED, 0.5, 2))

    def test_a_smaller_charge_or_count_that_comes_later_does_not_replace_the_larger_and_the_row_says_it_came(self):
        got = usages(FULL, dict(FULL, cost=0.007))
        self.assertEqual((got["charged_usd"], got["usage"], got["usage_objects"], got["usage_lowered"]), (0.5, COUNTED, 2, ["charged_usd"]))
        got = usages(FULL, {"prompt_tokens": 12, "completion_tokens": 3, "cost": 0.0, "prompt_tokens_details": {"cached_tokens": 0},
                            "completion_tokens_details": {"reasoning_tokens": 0}}, FULL)
        self.assertEqual((got["charged_usd"], got["usage"], got["usage_objects"]), (0.5, COUNTED, 3))
        self.assertEqual(got["usage_lowered"], ["cached", "charged_usd", "completion", "prompt", "reasoning"])

    def test_counts_that_grow_from_one_usage_object_to_the_next_end_at_the_last_and_nothing_is_flagged(self):
        got = usages({"prompt_tokens": 1200, "completion_tokens": 10, "cost": 0.01}, {"prompt_tokens": 1200, "completion_tokens": 120, "cost": 0.2}, FULL)
        self.assertEqual((got["usage"], got["charged_usd"], got["usage_objects"], got["usage_lowered"]), (COUNTED, 0.5, 3, []))

    def test_a_reply_once_reported_as_run_on_the_paying_accounts_own_provider_key_stays_so(self):
        self.assertEqual(usages({"is_byok": True}, {"is_byok": False})["byok"], True)
        self.assertEqual(usages({"is_byok": False}, {"is_byok": True})["byok"], True)
        self.assertEqual(usages({"is_byok": False}, {})["byok"], False)
        self.assertEqual(usages({"is_byok": True}, {"is_byok": "no"})["byok"], True)


class Thinking(unittest.TestCase):
    def test_thinking_sent_under_two_names_in_one_piece_is_one_text_even_when_the_two_differ(self):
        got = stream.consume([sse(0.3, delta(reasoning=" think", reasoning_content="think"))])
        self.assertEqual((got["reasoning"], got["reasoning_chars"], got["chars"], got["sizes"]), (" think", 6, 6, [6]))
        other = stream.consume([sse(0.3, delta(reasoning="think", reasoning_content=" think"))])
        self.assertEqual((other["reasoning"], other["reasoning_chars"]), (" think", 6))
        three = stream.consume([sse(0.3, delta(reasoning="Let me", reasoning_content="Let me ", reasoning_details=[{"type": "reasoning.text", "text": "Let"}]))])
        self.assertEqual((three["reasoning"], three["reasoning_chars"], three["chars"]), ("Let me ", 7, 7))

    def test_of_two_names_as_long_as_each_other_the_first_is_read(self):
        got = stream.consume([sse(0.3, delta(reasoning="abc", reasoning_content="xyz", reasoning_details=[{"type": "reasoning.text", "text": "klm"}]))])
        self.assertEqual(got["reasoning"], "abc")

    def test_thinking_that_comes_under_another_name_in_each_piece_is_still_joined(self):
        got = stream.consume([sse(0.3, delta(reasoning="Let me")), sse(0.4, delta(reasoning_content=" think")),
                              sse(0.5, delta(reasoning_details=[{"type": "reasoning.text", "text": " again"}]))])
        self.assertEqual((got["reasoning"], got["reasoning_chars"]), ("Let me think again", 18))


class NotAStream(unittest.TestCase):
    WHOLE = {"id": "gen-9", "provider": "Alpha", "service_tier": "flex",
             "choices": [{"index": 0, "message": {"role": "assistant", "content": "word " * 300}, "finish_reason": "stop"}],
             "usage": {"prompt_tokens": 50, "completion_tokens": 400, "cost": 0.02, "is_byok": False}}

    def bodies(self, obj):
        yield [(0.8, json.dumps(obj))]
        yield [(0.8 + i / 1000, line) for i, line in enumerate(json.dumps(obj, indent=2).splitlines())]
        yield [(0.1, ": OPENROUTER PROCESSING"), (0.2, ""), (0.8, json.dumps(obj))]

    def test_a_reply_that_is_one_json_object_and_no_stream_is_no_answer_and_the_row_says_what_it_was(self):
        for lines in self.bodies(self.WHOLE):
            got = stream.consume(lines)
            self.assertEqual(got["reply_form"], "json")
            self.assertEqual((got["text"], got["first_token"], got["first_answer"], got["last_token"], got["finish"], got["chunks"]), ("", None, None, None, None, 0))
            self.assertEqual(got["first_byte"], lines[0][0])
            self.assertIsNone(got["stream_error"])
            self.assertEqual(stream.outcome(200, None, got), "empty")

    def test_what_such_a_reply_was_charged_and_who_served_it_are_kept(self):
        for lines in self.bodies(self.WHOLE):
            got = stream.consume(lines)
            self.assertEqual((got["charged_usd"], got["usage"], got["usage_objects"]), (0.02, {"prompt": 50, "cached": None, "completion": 400, "reasoning": None}, 1))
            self.assertEqual((got["served_by"], got["served_tier"], got["generation_id"], got["byok"]), ("Alpha", "flex", "gen-9", False))

    def test_such_a_reply_is_empty_whatever_it_says_about_how_it_ended(self):
        for finish in ("length", "tool_calls", "content_filter", None):
            whole = dict(self.WHOLE, choices=[{"message": {"content": "word " * 300, "reasoning": "Let me think."}, "finish_reason": finish}])
            got = stream.consume([(0.8, json.dumps(whole))])
            self.assertEqual((stream.outcome(200, None, got), got["finish"], got["reasoning"]), ("empty", None, ""), finish)

    def test_a_reply_that_is_one_json_error_object_is_a_stream_error_with_what_it_said(self):
        for lines in self.bodies({"error": {"code": 502, "message": "upstream closed"}, "user_id": "u"}):
            got = stream.consume(lines)
            self.assertEqual((got["reply_form"], got["stream_error"]), ("json", {"code": 502, "message": "upstream closed"}))
            self.assertEqual(stream.outcome(200, None, got), "stream_error")

    def test_a_reply_that_is_neither_a_stream_nor_one_json_object_is_empty_and_the_row_says_so(self):
        for body in ("<html><body>Bad gateway</body></html>", "[1, 2]", "\"ok\"", "5", "{\"choices\": [", "event: message", "OK"):
            got = stream.consume([(0.3, body)])
            self.assertEqual((got["reply_form"], got["stream_error"], got["first_byte"], got["text"]), ("other", None, 0.3, ""), body)
            self.assertEqual(stream.outcome(200, None, got), "empty", body)
        hostile = stream.consume([(0.3, json.dumps({"usage": {"prompt_tokens_details": 5, "cost": [1]}, "provider": {"a": 1}, "error": "x", "choices": "none"}))])
        self.assertEqual((hostile["reply_form"], hostile["charged_usd"], stream.outcome(200, None, hostile)), ("json", None, "empty"))
        deep = stream.consume([(0.3, "[" * 100000)])
        self.assertEqual((deep["reply_form"], stream.outcome(200, None, deep)), ("other", "empty"))

    def test_a_stream_says_it_is_one_and_a_reply_with_no_line_says_nothing(self):
        self.assertEqual(stream.consume([sse(0.4, delta(content="Hello")), sse(0.5, STOP)])["reply_form"], "stream")
        self.assertEqual(stream.consume([(0.2, "{\"stray\": 1}"), sse(0.4, delta(content="Hello")), sse(0.5, STOP)])["reply_form"], "stream")
        self.assertEqual(stream.consume([sse(0.4, "{not json")])["reply_form"], "stream")
        self.assertEqual(stream.consume([sse(0.4, "[DONE]")])["reply_form"], "stream")
        self.assertEqual(stream.consume([])["reply_form"], None)
        self.assertEqual(stream.consume([(0.1, ": OPENROUTER PROCESSING"), (0.2, "  ")])["reply_form"], None)

    def test_a_stray_line_in_a_stream_is_not_read_as_the_reply(self):
        stray = {"usage": {"cost": 9.0}, "provider": "Gamma", "error": {"code": 1, "message": "no"}}
        got = stream.consume([(0.2, json.dumps(stray)), sse(0.4, dict(delta(content="Hello"), provider="Alpha")), sse(0.5, STOP)])
        self.assertEqual((got["charged_usd"], got["served_by"], got["stream_error"], got["usage_objects"]), (None, "Alpha", None, 0))

    def test_a_byte_order_mark_before_the_first_line_is_passed_over_as_the_event_stream_format_says(self):
        got = stream.consume([(0.3, "\ufeff" + sse(0.3, dict(delta(content="Hello"), provider="Alpha"))[1]), sse(0.5, delta(content=" there")), sse(0.6, STOP)])
        self.assertEqual((got["text"], got["first_token"], got["served_by"], got["reply_form"]), ("Hello there", 0.3, "Alpha", "stream"))
        whole = stream.consume([(0.3, "\ufeff" + json.dumps(self.WHOLE))])
        self.assertEqual((whole["reply_form"], whole["charged_usd"]), ("json", 0.02))
        later = stream.consume([sse(0.3, delta(content="Hello")), (0.5, "\ufeff" + sse(0.5, delta(content=" there"))[1]), sse(0.6, STOP)])
        self.assertEqual(later["text"], "Hello")

    def test_keep_alive_comments_and_the_other_lines_of_an_event_stream_are_no_error(self):
        got = stream.consume([(0.10, ": OPENROUTER PROCESSING"), (0.15, "event: message"), sse(0.40, delta(content="Hello")), (0.45, "id: 7"),
                              (0.50, "retry: 3000"), (0.60, ": OPENROUTER PROCESSING"), sse(0.90, delta(content=" there")), sse(0.95, STOP), sse(1.00, "[DONE]")])
        self.assertIsNone(got["stream_error"])
        self.assertEqual((got["text"], got["reply_form"], stream.outcome(200, None, got)), ("Hello there", "stream", "answered"))


class Calls(unittest.TestCase):
    def test_one_call_sent_without_an_index_in_pieces_that_each_carry_its_name_is_one_call(self):
        same_id = stream.consume([sse(0.5, delta(tool_calls=[{"id": "a", "function": {"name": "f", "arguments": "{\"a\":"}}])),
                                  sse(0.6, delta(tool_calls=[{"id": "a", "function": {"name": "f", "arguments": "1}"}}]))])
        self.assertEqual(same_id["tools"], [{"name": "f", "arguments": "{\"a\":1}"}])
        whole_twice = stream.consume([sse(0.5, delta(tool_calls=[{"id": "a", "function": {"name": "f", "arguments": "{\"a\":1}"}}])),
                                      sse(0.6, delta(tool_calls=[{"id": "a", "function": {"name": "f", "arguments": ""}}]))])
        self.assertEqual(whole_twice["tools"], [{"name": "f", "arguments": "{\"a\":1}"}])
        no_id = stream.consume([sse(0.5, delta(tool_calls=[{"function": {"name": "f", "arguments": "{\"a\":"}}])),
                                sse(0.6, delta(tool_calls=[{"function": {"name": "f", "arguments": "1}"}}]))])
        self.assertEqual(no_id["tools"], [{"name": "f", "arguments": "{\"a\":1}"}])

    def test_two_whole_calls_to_one_tool_sent_without_an_index_stay_two_calls(self):
        no_id = stream.consume([sse(0.5, delta(tool_calls=[{"function": {"name": "f", "arguments": "{\"a\":1}"}}])),
                                sse(0.6, delta(tool_calls=[{"function": {"name": "f", "arguments": "{\"a\":2}"}}]))])
        self.assertEqual(no_id["tools"], [{"name": "f", "arguments": "{\"a\":1}"}, {"name": "f", "arguments": "{\"a\":2}"}])
        ids = stream.consume([sse(0.5, delta(tool_calls=[{"id": "a", "function": {"name": "f", "arguments": "{\"a\":"}}])),
                              sse(0.6, delta(tool_calls=[{"id": "b", "function": {"name": "f", "arguments": "{\"a\":2}"}}]))])
        self.assertEqual(ids["tools"], [{"name": "f", "arguments": "{\"a\":"}, {"name": "f", "arguments": "{\"a\":2}"}])
        other_name = stream.consume([sse(0.5, delta(tool_calls=[{"function": {"name": "f", "arguments": "{\"a\":"}}])),
                                     sse(0.6, delta(tool_calls=[{"function": {"name": "g", "arguments": "{}"}}]))])
        self.assertEqual([c["name"] for c in other_name["tools"]], ["f", "g"])

    def test_a_call_sent_in_pieces_and_then_whole_again_is_joined_as_a_caller_who_joins_the_pieces_would_join_it(self):
        call = lambda args, name=None: delta(tool_calls=[{"index": 0, "function": dict({"arguments": args}, **({"name": name} if name else {}))}])  # noqa: E731
        got = stream.consume([sse(0.5, call("{\"city\":", "get_weather")), sse(0.6, call(" \"Lisbon\"}")), sse(0.7, call("{\"city\": \"Lisbon\"}", "get_weather"))])
        self.assertEqual(got["tools"], [{"name": "get_weather", "arguments": "{\"city\": \"Lisbon\"}{\"city\": \"Lisbon\"}"}])


if __name__ == "__main__":
    unittest.main()
