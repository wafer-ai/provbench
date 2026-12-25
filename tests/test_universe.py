import unittest

from provbench import universe

LISTING = {"data": {"id": "lab/model", "endpoints": [
    {"provider_name": "Alpha", "tag": "alpha/us", "quantization": "mxfp4", "status": 0, "service_tier": None,
     "pricing": {"prompt": "0.00000054", "completion": "0.0000081", "input_cache_read": "0.000000117"},
     "supported_parameters": ["tools", "tool_choice", "response_format", "structured_outputs"]},
    {"provider_name": "Alpha", "tag": "alpha/mxfp4", "quantization": "mxfp4", "status": 0, "service_tier": None,
     "pricing": {"prompt": "0.0000018", "completion": "0.000009", "input_cache_read": "0.00000018"},
     "supported_parameters": ["tools", "tool_choice"]},
    {"provider_name": "Beta", "tag": "beta", "quantization": "unknown", "status": 0, "service_tier": None,
     "pricing": {"prompt": "0.000002", "completion": "0.00001"}, "supported_parameters": ["tools"]},
    {"provider_name": "Gamma", "tag": "gamma/spot", "quantization": "unknown", "status": -2, "service_tier": "flex",
     "pricing": {"prompt": "0.000001", "completion": "0.000005"}, "supported_parameters": []},
]}}


PINNED_DRAWS = ([5, 9, 3, 7, 8, 6, 2, 0, 4, 1], "b", [34, 3, 31, 14], 5)   # the same on every Python

class Universe(unittest.TestCase):
    def test_every_listed_endpoint_is_a_row_and_none_is_chosen_or_merged(self):
        rows = universe.endpoints(LISTING)
        self.assertEqual([r["tag"] for r in rows], ["alpha/mxfp4", "alpha/us", "beta", "gamma/spot"])
        self.assertEqual([r["provider"] for r in rows], ["Alpha", "Alpha", "Beta", "Gamma"])
        self.assertEqual(universe.dropped(LISTING), [])

    def test_a_row_carries_the_routers_own_labels_unchanged(self):
        row = next(r for r in universe.endpoints(LISTING) if r["tag"] == "alpha/us")
        self.assertEqual(row["variant"], "mxfp4")
        self.assertEqual(row["tier"], None)
        self.assertEqual(row["router_status"], 0)
        self.assertEqual(next(r for r in universe.endpoints(LISTING) if r["tag"] == "gamma/spot")["tier"], "flex")

    def test_prices_are_dollars_per_million_and_a_missing_cache_price_is_the_input_price(self):
        rows = {r["tag"]: r for r in universe.endpoints(LISTING)}
        self.assertEqual(rows["alpha/us"]["price"], {"input": 0.54, "cached": 0.117, "output": 8.1})
        self.assertEqual(rows["beta"]["price"], {"input": 2.0, "cached": 2.0, "output": 10.0})

    def test_the_pin_names_one_endpoint_shuts_out_only_the_more_specific_ones_and_forbids_fallback(self):
        listing = {"data": {"endpoints": [{"provider_name": "P", "tag": t, "pricing": {"prompt": "0.000001", "completion": "0.000001"}}
                                          for t in ("p", "p/us", "p/us/spot", "p/fast", "pq/us")]}}
        rows = universe.endpoints(listing)
        pin = lambda tag: universe.pin(next(r for r in rows if r["tag"] == tag), rows)
        self.assertEqual(pin("p"), {"only": ["p"], "ignore": ["p/fast", "p/us", "p/us/spot"], "allow_fallbacks": False})
        self.assertEqual(pin("p/us"), {"only": ["p/us"], "ignore": ["p/us/spot"], "allow_fallbacks": False})
        self.assertEqual(pin("p/us/spot"), {"only": ["p/us/spot"], "allow_fallbacks": False})
        self.assertEqual(pin("p/fast"), {"only": ["p/fast"], "allow_fallbacks": False})
        self.assertEqual(pin("pq/us"), {"only": ["pq/us"], "allow_fallbacks": False})

    def test_an_endpoint_that_does_not_list_a_feature_is_marked_unsupported_not_dropped(self):
        rows = {r["tag"]: r for r in universe.endpoints(LISTING)}
        self.assertEqual(universe.supports(rows["alpha/us"], "tools"), True)
        self.assertEqual(universe.supports(rows["beta"], "json_schema"), False)
        self.assertEqual(universe.supports(rows["alpha/us"], "json_schema"), True)
        self.assertEqual(universe.supports(rows["gamma/spot"], "tools"), False)
        self.assertEqual(universe.supports(rows["gamma/spot"], None), True)

    def test_every_draw_rests_on_the_one_part_of_pythons_generator_that_is_promised_not_to_change(self):
        """Python promises that `random()` gives the same numbers for the same seed on every version, and nothing more:
        how `shuffle`, `choice`, `sample` and `randrange` use those numbers may change. A request that could not be
        rebuilt on a later Python could not be checked, so every draw is made here from `random()` alone."""
        import random
        draws = universe.Draws(7)
        plain = random.Random(7)
        self.assertEqual([draws.random() for _ in range(3)], [plain.random() for _ in range(3)])

        def no(*a, **k):
            raise AssertionError("a draw used a part of Python's generator that may change")
        saved = {name: getattr(random.Random, name) for name in ("shuffle", "choice", "sample", "randrange", "randint", "choices", "getrandbits", "randbytes")}
        try:
            for name in saved:
                setattr(random.Random, name, no)
            d = universe.Draws(11)
            items = list(range(20))
            d.shuffle(items)
            got = (items, d.choice("abcdef"), d.sample(range(100, 200), 5), d.randrange(3, 13), d.randrange(0, 60, 5), d.randrange(9))
            order = [r["tag"] for r in universe.order(universe.endpoints(LISTING), "2026-12-25T01")]
        finally:
            for name, real in saved.items():
                setattr(random.Random, name, real)
        self.assertEqual(sorted(got[0]), list(range(20)))
        self.assertNotEqual(got[0], list(range(20)))
        self.assertIn(got[1], "abcdef")
        self.assertEqual((len(set(got[2])), all(100 <= n < 200 for n in got[2])), (5, True))
        self.assertTrue(3 <= got[3] < 13 and got[4] in range(0, 60, 5) and 0 <= got[5] < 9)
        self.assertEqual(sorted(order), sorted(r["tag"] for r in universe.endpoints(LISTING)))
        # the same seed gives the same draws, pinned here so that a change on any Python shows
        d = universe.Draws(2027)
        items = list(range(10))
        d.shuffle(items)
        self.assertEqual((items, d.choice("abcdef"), d.sample(range(50), 4), d.randrange(3, 13)), PINNED_DRAWS)

    def test_the_order_of_a_slot_is_shuffled_by_its_own_seed_and_is_the_same_when_repeated(self):
        rows = universe.endpoints(LISTING)
        a = [r["tag"] for r in universe.order(rows, "2026-12-25T01")]
        b = [r["tag"] for r in universe.order(rows, "2026-12-25T01")]
        others = {tuple(r["tag"] for r in universe.order(rows, "slot-%d" % i)) for i in range(40)}
        self.assertEqual(a, b)
        self.assertEqual(sorted(a), sorted(r["tag"] for r in rows))
        self.assertGreater(len(others), 5)
        self.assertGreater(len({o[0] for o in others}), 2)

    def test_structured_output_is_sent_only_where_the_router_lists_it_by_that_name(self):
        self.assertEqual(universe.supports({"supported_parameters": ["response_format", "tools"]}, "json_schema"), False)
        self.assertEqual(universe.supports({"supported_parameters": ["structured_outputs"]}, "json_schema"), True)

    def test_endpoints_that_a_reply_cannot_tell_apart_are_found(self):
        price = {"input": 1.0, "cached": 0.1, "output": 2.0}
        rows = [{"tag": "p/us", "provider": "P", "tier": None, "price": price}, {"tag": "p/fp8", "provider": "P", "tier": None, "price": dict(price)},
                {"tag": "p/fast", "provider": "P", "tier": "priority", "price": price}, {"tag": "q", "provider": "Q", "tier": None, "price": price},
                {"tag": "p/cheap", "provider": "P", "tier": None, "price": dict(price, output=1.0)}]
        self.assertEqual(universe.siblings(rows), [["p/fp8", "p/us"]])

    def test_an_endpoint_with_no_tag_cannot_be_pinned_so_it_is_left_out_and_named_with_the_reason(self):
        """A request reaches one endpoint by its tag alone. An entry without one was skipped without a word; kept as a
        row it would be pinned to nothing. It is left out of the rows and named, so a reader sees it was listed."""
        entry = LISTING["data"]["endpoints"][2]
        for tag in (None, "", 0, ["beta"]):
            listing = {"data": {"endpoints": LISTING["data"]["endpoints"] + [dict(entry, provider_name="Delta", quantization="fp8", tag=tag)]}}
            self.assertEqual([r["tag"] for r in universe.endpoints(listing)], ["alpha/mxfp4", "alpha/us", "beta", "gamma/spot"], tag)
            self.assertEqual(len(universe.dropped(listing)), 1, tag)
            self.assertEqual(sorted(universe.dropped(listing)[0]), ["why"], tag)
            for part in ("no tag", "Delta", "fp8"):
                self.assertIn(part, universe.dropped(listing)[0]["why"], tag)
        missing = {"data": {"endpoints": [{k: v for k, v in entry.items() if k != "tag"}]}}
        self.assertEqual((universe.endpoints(missing), len(universe.dropped(missing))), ([], 1))

    def test_a_tag_listed_twice_is_one_row_and_the_second_entry_is_named_as_left_out(self):
        """Two entries with one tag cannot be told apart by any request. Before, both became rows and the endpoint was
        sent everything twice under one name."""
        entry = LISTING["data"]["endpoints"][2]
        listing = {"data": {"endpoints": LISTING["data"]["endpoints"] + [dict(entry, quantization="fp4")]}}
        rows = universe.endpoints(listing)
        self.assertEqual([r["tag"] for r in rows], ["alpha/mxfp4", "alpha/us", "beta", "gamma/spot"])
        self.assertEqual(next(r for r in rows if r["tag"] == "beta")["variant"], "unknown")    # the first entry is the row
        self.assertEqual(len(universe.dropped(listing)), 1)
        for part in ("beta", "twice"):
            self.assertIn(part, universe.dropped(listing)[0]["why"])

    def test_an_entry_that_is_not_an_endpoint_is_named_as_left_out_and_does_not_break_the_listing(self):
        listing = {"data": {"endpoints": LISTING["data"]["endpoints"] + ["beta", None]}}
        self.assertEqual(len(universe.endpoints(listing)), 4)
        self.assertEqual(len(universe.dropped(listing)), 2)
        self.assertEqual(universe.dropped({"data": {"endpoints": None}}), [])
        self.assertEqual(universe.dropped({}), [])


if __name__ == "__main__":
    unittest.main()
