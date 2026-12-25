"""Which endpoints are measured: every one the router lists for a model, each as its own row.

Nothing here chooses. No provider is left out, no two endpoints of one provider are merged, and no endpoint stands in for
another. The router's own labels (tag, variant, tier, status) are carried unchanged so a reader can see what was compared.
"""
import hashlib
import random

FEATURES = {"tools": ("tools",), "json_schema": ("structured_outputs",)}


class Draws(random.Random):
    """A seeded generator whose every draw is made from `random()` alone. Python promises that `random()` gives the same
    numbers for the same seed on every version; how its other methods use those numbers may change. Whatever is drawn
    here (the text of a request, the order endpoints are started in) must come out the same on any Python for as long as
    someone wants to check a saved slot, so nothing here uses those other methods."""

    def _below(self, n):
        return int(self.random() * n)

    def randrange(self, start, stop=None, step=1):
        if stop is None:
            start, stop = 0, start
        return range(start, stop, step)[self._below(len(range(start, stop, step)))]

    def choice(self, seq):
        return seq[self._below(len(seq))]

    def shuffle(self, x):
        for i in range(len(x) - 1, 0, -1):
            j = self._below(i + 1)
            x[i], x[j] = x[j], x[i]

    def sample(self, population, k):
        n = len(population)
        if not 0 <= k <= n:
            raise ValueError("a sample larger than what it is drawn from")
        moved, out = {}, []
        for i in range(k):
            j = self._below(n - i)
            out.append(population[moved.get(j, j)])
            moved[j] = moved.get(n - i - 1, n - i - 1)
        return out

    def choices(self, population, k):
        return [population[self._below(len(population))] for _ in range(k)]


def _per_million(value):
    return round(float(value) * 1e6, 6)


def _sorted(listing):
    """The entries of a listing as (the entries that can be measured, the others with the reason each cannot). A
    request is pinned to an endpoint by its tag, so an entry with no tag cannot be sent anything, and of two entries
    with one tag only the first can be told from the other."""
    good, bad, seen = [], [], set()
    for e in (listing.get("data") or {}).get("endpoints") or []:
        tag = e.get("tag") if isinstance(e, dict) else None
        if not isinstance(e, dict):
            bad.append({"why": "the listing has an entry that is not an endpoint (%.80r)" % (e,)})
        elif not (isinstance(tag, str) and tag):
            bad.append({"why": "the listing has an endpoint with no tag (provider %s, variant %s): no request can be pinned to it"
                               % (e.get("provider_name"), e.get("quantization"))})
        elif tag in seen:
            bad.append({"why": "the listing has the tag %s twice: the second entry cannot be told from the first" % tag})
        else:
            seen.add(tag)
            good.append(e)
    return good, bad


def dropped(listing):
    """The entries of the router's listing that are not measured, each as {"why": the reason}. `endpoints` leaves them
    out; here they are named, so that no listed endpoint goes missing without a word."""
    return _sorted(listing)[1]


def endpoints(listing):
    """One row per endpoint in the router's listing for a model that can be measured, sorted by tag."""
    out = []
    for e in _sorted(listing)[0]:
        price = e.get("pricing") or {}
        prompt = price.get("prompt")
        out.append({
            "tag": e["tag"],
            "provider": e.get("provider_name"),
            "variant": e.get("quantization"),
            "tier": e.get("service_tier"),
            "router_status": e.get("status"),
            "context_length": e.get("context_length"),
            "supported_parameters": sorted(e.get("supported_parameters") or []),
            "price": {"input": _per_million(prompt or 0),
                      "cached": _per_million(price.get("input_cache_read") or prompt or 0),
                      "output": _per_million(price.get("completion") or 0)},
        })
    return sorted(out, key=lambda r: r["tag"])


def pin(row, rows):
    """The routing instruction that sends a request to this endpoint and nowhere else. The router treats a tag as also
    naming every more specific tag under it ("p" also means "p/us"), so those are shut out by name. A less specific tag
    is never shut out: doing so would shut out this endpoint too. Fallback to any other endpoint is forbidden."""
    under = sorted(r["tag"] for r in rows if r["tag"].startswith(row["tag"] + "/"))
    out = {"only": [row["tag"]]}
    if under:
        out["ignore"] = under
    out["allow_fallbacks"] = False
    return out


def supports(row, feature):
    """Whether the router lists a feature for this endpoint. A cell that needs a feature the endpoint does not list is
    recorded as unsupported; it is never dropped from the tables."""
    if feature is None:
        return True
    return any(p in row["supported_parameters"] for p in FEATURES[feature])


def siblings(rows):
    """Groups of endpoints that share a provider name, a tier and every price. A reply names the provider, the tier and
    the charge, so within such a group it cannot show which endpoint served it: the pin is the only evidence."""
    groups = {}
    for r in rows:
        key = (r["provider"], r["tier"], r["price"]["input"], r["price"]["cached"], r["price"]["output"])
        groups.setdefault(key, []).append(r["tag"])
    return sorted(sorted(tags) for tags in groups.values() if len(tags) > 1)


def order(rows, slot):
    """The order endpoints are started in for one slot: a shuffle seeded by the slot's own name, so no endpoint is
    always first and anyone can reproduce the order."""
    seed = int(hashlib.sha256(("order|" + slot).encode()).hexdigest()[:16], 16)
    out = list(rows)
    Draws(seed).shuffle(out)
    return out
