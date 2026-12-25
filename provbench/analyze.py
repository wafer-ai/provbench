"""Turns attempt rows into the published numbers. Nothing here chooses what to show.

Every attempt is counted. Each endpoint is its own row, named by the router's tag. The unit of evidence is the slot: the
requests of one slot share that hour's load, so they are one observation of the endpoint, not several. A measure gets
one value per slot: the median over that slot's attempts with a failure counted as the worst possible result, so an
endpoint cannot look faster by failing its slow requests. A wrong answer, where there is a right one, is a failure too:
a fast wrong answer is worth nothing. The cell's value is the median of those values over its slots. Between two middle
values the worse one stands, in a slot and across slots: nothing is averaged. Intervals come from resampling slots, and
none is given beside a handful of slots. An endpoint is ranked only when nine in ten of its attempts were good answers
and it has a value. No name of any company appears in this code.
"""
import hashlib
import math

from . import universe

LOWER = ("first_token", "first_answer", "total_time", "usd_per_answer")
TIMED = ("first_token", "first_answer", "total_time", "gen_speed", "output_speed", "decode_speed", "chars_per_s")
BY_SLOT = TIMED + ("usd_per_answer",)     # the measures that get one value per slot
# What each workload's table shows, in the order of its columns. Speed is given only where the reply is long enough to
# time it; on a reply of a few words it would only repeat the wait for the first token. The ranked speed is characters
# per second over the whole request (thinking and answer, from the moment the request is sent to the last piece).
RANKED = {"chat_short": ("first_token", "first_answer", "total_time", "chars_per_s", "gen_speed", "usd_per_answer"),
          "long_context": ("first_token", "first_answer", "total_time", "usd_per_answer"),
          "cached_turn": ("first_token", "first_answer", "total_time", "usd_per_answer"),
          "tool_call": ("first_token", "first_answer", "total_time", "usd_per_answer"),
          "json_schema": ("first_token", "first_answer", "total_time", "usd_per_answer"),
          "long_answer": ("first_token", "first_answer", "total_time", "chars_per_s", "gen_speed", "usd_per_answer")}
# Measures a table shows with their value and never ranks, each with the kind of reason and the sentence for it.
# First token: from one measuring place it is mostly the distance to the endpoint's servers, and the operator chose the
# place, so a rank on it would rank that choice. The rate after the first piece: an endpoint that holds a reply back and
# then sends it in a burst scores high on it while its customer waited longer.
SHOWN_ONLY = {"first_token": ("one measuring place", "shown, not ranked: from one measuring place this is mostly the distance to the endpoint"),
              "gen_speed": ("can be held back", "shown, not ranked: a reply that is held back and then sent in a burst scores high on it")}
# Graded items that are shown by their share of right answers and by nothing else: they never feed a time or cost rank.
BY_SHARE = ("schema_only", "ledger")
RESAMPLES = 1000
MIN_SLOTS = 8     # slots in which a cell has attempts before it is ranked, and before any interval is given for it
MIN_GOOD = 0.9    # share of a cell's attempts that must be good answers before it is ranked
MIN_PIECES = 8    # a reply that came in fewer pieces than this cannot be timed piece to piece
MIN_SPAN = 0.1    # seconds between the first and the last piece below which a speed is not worked out
BRACKET = 3       # providers that must carry one variant label before a rank among that label is given
# Outcomes that say nothing about the endpoint: the paying account's own settings refused the request, the router
# refused the paying account, the router's own listing showed the endpoint as not available when the slot began, the
# measuring machine was asleep or could not reach the router, or the measuring code itself failed before a reply came.
# They are recorded, listed, and counted neither for nor against the endpoint. A request the endpoint had no time left
# for ("out_of_time") is not one of them: it is that endpoint's failed attempt.
NOT_MEASURED = ("account_policy", "client_suspended", "account_refused", "router_refused", "client_failure", "harness_error", "not_reached")
# Outcomes in which a reply began, so that something may have been charged even when no charge was reported.
PRODUCED = ("answered", "incomplete", "cut_off", "empty", "no_answer_length", "thinking_only", "unreadable")
NOT_JSON = "not JSON"   # the grader's word for an answer that had to be bare JSON and was not: a miss of form, not of value
INF = float("inf")


def _median(values):
    v = sorted(values)
    if not v:
        return None
    mid = len(v) // 2
    if len(v) % 2:
        return v[mid]
    return v[mid] if v[mid - 1] == v[mid] else (v[mid - 1] + v[mid]) / 2


def _worse(values, lower):
    """The median. With an even number, the worse of the two middle values stands: nothing is averaged, so a cell that
    half failed never shows a value no attempt had."""
    v = sorted(values)
    if not v:
        return None
    mid = len(v) // 2
    if len(v) % 2:
        return v[mid]
    return v[mid] if lower else v[mid - 1]


def _shown(value):
    return None if value is None or value == INF else value


def _chars(row):
    tool = row.get("tool") or {}
    return len(row.get("text") or "") + (row.get("reasoning_chars") or 0) + len(tool.get("arguments") or "")


def good(row):
    """An attempt that answered and, where there is a right answer, gave it."""
    return row["outcome"] == "answered" and row.get("correct") is not False


def measure(row, name):
    """One attempt's value for a timed measure, or None when it cannot be known from what was reported."""
    first, last = row.get("first_token"), row.get("last_token")
    tokens = (row.get("usage") or {}).get("completion")
    if name == "first_token":
        return first
    if name == "first_answer":
        return row.get("first_answer")
    if name == "total_time":
        return last
    if name == "gen_speed":
        # characters per second from the first piece of the reply to the last, thinking and answer alike, with the
        # first piece left out: the wait for it is the "first token" measure, not this one
        pieces = row.get("chunks") or 0
        if first is None or last is None or pieces < MIN_PIECES or last - first < MIN_SPAN:
            return None
        if row.get("chars") is None:
            return _chars(row) * (pieces - 1) / pieces / (last - first)
        return (row["chars"] - (row.get("first_chars") or 0)) / (last - first)
    if name == "output_speed":
        return tokens / last if tokens and last else None
    if name == "decode_speed":
        chunks = row.get("chunks") or 0
        if not tokens or first is None or last is None or last <= first or chunks < 2:
            return None
        return tokens * (chunks - 1) / chunks / (last - first)
    if name == "chars_per_s":
        return _chars(row) / last if last else None
    raise KeyError(name)


def _worst(name):
    return INF if name in LOWER else 0.0


def samples(rows, name):
    """Every attempt's value with a failed or wrong attempt as the worst possible; a good attempt whose value was not
    reported is left out, since it cannot be placed."""
    out = []
    for r in rows:
        if not good(r):
            out.append(_worst(name))
            continue
        v = measure(r, name)
        if v is not None:
            out.append(v)
    return out


def _amount(value):
    """A count or a charge when it is a plain number that one can be; anything else is as good as not reported."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value < INF:
        return None
    return value


def charge(row):
    """(dollars, how it is known) for one attempt: as charged by the router; else worked out from the listed price and
    the reported tokens (an estimate: shown, never ranked); else nothing, for an attempt in which no reply began; else
    unknown, for an attempt whose reply began and that reported neither a charge nor its tokens. An unknown charge is
    never taken to be nothing."""
    paid = _amount(row.get("charged_usd"))
    if paid is not None:
        return float(paid), "charged"
    u, p = row.get("usage") or {}, row.get("price")
    prompt, completion = _amount(u.get("prompt")), _amount(u.get("completion"))
    if p and prompt is not None and completion is not None:
        cached = _amount(u.get("cached")) or 0
        return ((prompt - cached) * p["input"] + cached * p["cached"] + completion * p["output"]) / 1e6, "estimated"
    if row["outcome"] in PRODUCED or row.get("first_token") is not None:
        return 0.0, "unknown"
    return 0.0, "none"


def _commonest(values):
    counts = {}
    for v in values:
        counts[v] = counts.get(v, 0) + 1
    return max(counts, key=lambda v: (counts[v], str(v)))


def _judged(row):
    """On a graded workload: whether an attempt counts in the share of right answers. Only an answer that carries no
    verdict does not."""
    return row["outcome"] != "answered" or row.get("correct") is not None


def _slots(rows):
    """The rows of each slot, in the order of the slots' names. Rows that name no slot are one slot."""
    out = {}
    for r in rows:
        out.setdefault(str(r.get("slot") or ""), []).append(r)
    return [out[name] for name in sorted(out)]


def slot_value(rows, name):
    """One slot's value for a measure, from that slot's attempts of one cell. A time or a speed: the median over the
    attempts with a failed or wrong attempt as the worst possible, the worse middle value standing; None when no
    attempt can be placed. The cost per good answer: every charge of the slot, failed attempts included, over its good
    answers; with no good answer it is the worst possible."""
    if name == "usd_per_answer":
        goods = sum(1 for r in rows if good(r))
        return math.fsum(charge(r)[0] for r in rows) / goods if goods else INF
    return _worse(samples(rows, name), name in LOWER)


def cells(rows):
    """One cell per (model, endpoint tag, workload label), from every attempt. `by_slot` holds, per measure, one value
    for each slot that has one, in the order of the slots' names; `counts` holds each slot's (attempts, answered,
    right, judged). Shares are pooled counts: answered over all attempts, right over the judged ones. A workload is
    graded for every endpoint when any attempt on it carries a verdict; on a graded workload every attempt is judged
    but an answer that carries no verdict (a row saved before the workload was graded: not stated, so neither right
    nor wrong). A failed attempt is always judged, and is not right. `wrong` counts the attempts that answered and
    were not right, and `not_json` those of them whose answer had to be bare JSON and was not."""
    groups = {}
    for r in rows:
        groups.setdefault((r["model"], r["tag"], r["label"]), []).append(r)
    graded = {r["label"] for r in rows if r.get("correct") is not None and r["outcome"] not in NOT_MEASURED}
    out = {}
    for key, everything in groups.items():
        group = [r for r in everything if r["outcome"] not in NOT_MEASURED]
        answered = [r for r in group if r["outcome"] == "answered"]
        goods = [r for r in group if good(r)]
        outcomes = {}
        for r in group:
            outcomes[r["outcome"]] = outcomes.get(r["outcome"], 0) + 1
        charges = [charge(r) for r in group]
        unknown = sum(1 for _, how in charges if how == "unknown")
        labels = [(r.get("variant"), r.get("tier")) for r in everything]
        variant, tier = _commonest(labels)   # the router can relabel an endpoint between slots: every label seen is kept
        right = sum(1 for r in group if r.get("correct") is True)
        wrong = [r for r in answered if r.get("correct") is False]
        cached = [r["usage"]["cached"] / r["usage"]["prompt"] for r in answered
                  if (r.get("usage") or {}).get("prompt") and r["usage"].get("cached") is not None]
        slots = _slots(group)
        judged = sum(1 for r in group if _judged(r)) if key[2] in graded else 0
        by_slot = {name: [v for v in (slot_value(s, name) for s in slots) if v is not None] for name in BY_SLOT}
        cell = {
            "model": key[0], "tag": key[1], "label": key[2], "provider": everything[0].get("provider"), "variant": variant, "tier": tier,
            "labels": [list(p) for p in sorted(set(labels), key=lambda p: (str(p[0]), str(p[1])))], "attempts": len(group), "answered": len(answered),
            "good": len(goods), "right": right, "wrong": len(wrong), "not_json": sum(1 for r in wrong if r.get("detail") == NOT_JSON), "outcomes": outcomes, "slots": len(slots), "by_slot": by_slot,
            "judged": judged,
            "counts": [(len(s), sum(1 for r in s if r["outcome"] == "answered"), sum(1 for r in s if r.get("correct") is True),
                        sum(1 for r in s if _judged(r)) if judged else 0) for s in slots],
            "not_measured": len(everything) - len(group),
            "why_not_measured": sorted({r.get("detail") or r["outcome"] for r in everything if r["outcome"] in NOT_MEASURED}),
            "success": len(answered) / len(group) if group else None,
            "correct": right / judged if judged else None,
            "usd_total": math.fsum(c for c, _ in charges),
            "usd_per_answer": None if unknown else _shown(_worse(by_slot["usd_per_answer"], True)),
            "charges_estimated": sum(1 for _, how in charges if how == "estimated"),
            "charges_unknown": unknown,
            "cached_share": _median(cached),
            "thinking_chars": _median([r.get("reasoning_chars") or 0 for r in goods]),
        }
        for name in TIMED:
            known = [v for v in (measure(r, name) for r in goods) if v is not None]
            cell[name] = {"answered": _median(known), "known": len(known), "slots": len(by_slot[name]),
                          "all": _shown(_worse(by_slot[name], name in LOWER))}
        out[key] = cell
    return out


def interval(cell, name):
    """The 95% interval of a cell's measure, from resampling its slots: as many slots as it has are drawn with
    replacement a thousand times, and each draw gives the median of the slots' values (or, for a share, the pooled
    count of the drawn slots). None under MIN_SLOTS slots: no interval of any kind stands beside a few requests. Raw
    numbers are returned (infinity for a time that mostly failed). The drawing is seeded by the cell's own name, so it
    is the same on every run."""
    if name in ("success", "correct"):
        if cell[name] is None:
            return None
        values = [(answered, attempts) if name == "success" else (right, judged) for attempts, answered, right, judged in cell["counts"]]
        values = [(k, n) for k, n in values if n]
    elif name == "usd_per_answer" and cell["charges_unknown"]:
        return None
    else:
        values = cell["by_slot"][name]
    if len(values) < MIN_SLOTS:
        return None
    seed = int(hashlib.sha256(("%s|%s|%s|%s" % (cell["model"], cell["tag"], cell["label"], name)).encode()).hexdigest()[:16], 16)
    rng = universe.Draws(seed)     # every draw from `random()` alone, so the same rows print the same interval on any Python
    if name in ("success", "correct"):
        draws = sorted(sum(k for k, _ in d) / sum(n for _, n in d) for d in (rng.choices(values, k=len(values)) for _ in range(RESAMPLES)))
    else:
        draws = sorted(_worse(rng.choices(values, k=len(values)), name in LOWER) for _ in range(RESAMPLES))
    return (draws[int(0.025 * RESAMPLES)], draws[int(0.975 * RESAMPLES) - 1])


def _value(cell, name):
    """(a cell's value on a measure, the word for why it has none). "none": the middle slot is a failure, so it failed
    too often to have a value. "not timed": it answered, but no reply could be timed. "unknown": a cost that rests on a
    charge nobody reported."""
    if not cell["attempts"]:
        return None, "not measured"
    if name == "usd_per_answer" and cell["charges_unknown"]:
        return None, "unknown"
    value = _worse(cell["by_slot"][name], name in LOWER)
    if value is None:
        return None, "not timed"
    if value == _worst(name):
        return None, "none"
    return value, None


def _plural(n, word):
    return "%d %s%s" % (n, word, "" if n == 1 else "s")


def _unranked(cell, name, minimum):
    """Why a cell is not ranked on a measure, as (the kind of reason, the sentence), or None when it is ranked. A cell
    is ranked when it has attempts in `minimum` slots, at least MIN_GOOD of its attempts were good answers, its cost
    rests on no missing or estimated charge, enough of its good replies could be timed, it has a value, and the measure
    is one that is ranked at all (SHOWN_ONLY is not: the reasons that hold for the whole cell are still given first)."""
    attempts, goods = cell["attempts"], cell["good"]
    if not attempts:
        return "not measured", "not measured"
    if cell["slots"] < minimum:
        return "too few slots", "not ranked: %s, %d needed" % (_plural(cell["slots"], "slot"), minimum)
    if goods * 100 < round(MIN_GOOD * 100) * attempts:
        return "too few good answers", "not ranked: %d of %d attempts were good answers, %d%% needed" % (goods, attempts, round(MIN_GOOD * 100))
    if name == "usd_per_answer" and cell["charges_unknown"]:
        n = cell["charges_unknown"]
        return "charge not reported", "not ranked: %d charge%s not reported" % (n, " was" if n == 1 else "s were")
    if name == "usd_per_answer" and cell["charges_estimated"]:
        n = cell["charges_estimated"]
        return "charge estimated", "not ranked: %d charge%s not reported and %s estimated from the listed price" % (
            n, " was" if n == 1 else "s were", "is" if n == 1 else "are")
    if name in TIMED:
        known, placed = cell[name]["known"], cell[name]["slots"]
        if not known:
            return "not timed", "not ranked: " + ("the replies came in too few pieces to time" if name == "gen_speed" else "the value was not reported")
        if known * 2 < goods or placed < minimum:
            return "not timed", "not ranked: %d of %d good replies could be timed, in %s; %d slots needed" % (known, goods, _plural(placed, "slot"), minimum)
    if _value(cell, name)[1]:
        return "no value", "no rank: it failed too often to have a value (%d of %d attempts were good answers)" % (goods, attempts)
    if name in SHOWN_ONLY:
        return SHOWN_ONLY[name]
    return None


def ranking(cell_map, model, label, name, minimum=MIN_SLOTS):
    """Every endpoint of one model on one workload, best first, on one measure. Equal values share a rank. An endpoint
    that cannot be ranked (too few slots, too few good answers, no value, a charge nobody reported, replies that cannot
    be timed) is listed after the ranked ones with its value, if it has one, and the reason; it gets no rank and no
    mark. A ranked endpoint whose interval overlaps the first's is marked level with it, so a lead inside the noise is
    not read as a lead; where there is no interval (under MIN_SLOTS slots), or the first place failed too often for its
    interval to be bounded, the mark is left unknown. Where at least three providers carry one variant label, each of
    their ranked endpoints also gets its rank among the endpoints with that label; a smaller group gets none, and
    neither does an endpoint the router gives no label."""
    lower = name in LOWER
    mine = [c for (m, _, l), c in cell_map.items() if m == model and l == label]
    notes = {c["tag"]: _unranked(c, name, minimum) for c in mine}
    sign = 1 if lower else -1
    ranked = sorted((c for c in mine if notes[c["tag"]] is None), key=lambda c: (sign * _value(c, name)[0], c["tag"]))
    short = sorted((c for c in mine if notes[c["tag"]] is not None), key=lambda c: c["tag"])
    values = [_value(c, name)[0] for c in ranked]
    first = interval(ranked[0], name) if ranked else None
    unbounded = bool(first) and (first[1] == INF if lower else first[0] == 0.0)
    carriers = {}
    for c in ranked:
        carriers.setdefault(c["variant"], set()).add(c["provider"])
    out = []
    for c, value in zip(ranked, values):
        span = interval(c, name)
        better = sum(1 for v in values if sign * v < sign * value)
        labelled = c["variant"] not in (None, "", "unknown")
        peers = [v for other, v in zip(ranked, values) if other["variant"] == c["variant"]]
        bracket = labelled and len(carriers[c["variant"]]) >= BRACKET
        level, note = True, None
        if value != values[0]:
            if first is None or span is None:
                level, note = None, "no interval is given under %d slots, so this place cannot be told from the first" % MIN_SLOTS
            elif unbounded:
                level, note = None, "the first place failed too often for its interval to be bounded"
            else:
                level = span[0] <= first[1] if lower else span[1] >= first[0]
        out.append({"tag": c["tag"], "provider": c["provider"], "variant": c["variant"], "tier": c["tier"], "rank": better + 1,
                    "rank_in_variant": sum(1 for v in peers if sign * v < sign * value) + 1 if bracket else None,
                    "variant_size": len(peers) if labelled else None, "value": value, "absent": None,
                    "interval": None if span is None else (_shown(span[0]), _shown(span[1])), "level_with_first": level,
                    "attempts": c["attempts"], "answered": c["answered"], "good": c["good"], "slots": c["slots"], "why": None, "note": note})
    for c in short:
        value, absent = _value(c, name)
        out.append({"tag": c["tag"], "provider": c["provider"], "variant": c["variant"], "tier": c["tier"], "rank": None,
                    "rank_in_variant": None, "variant_size": None, "value": value, "absent": absent, "interval": None,
                    "level_with_first": None, "attempts": c["attempts"], "answered": c["answered"], "good": c["good"], "slots": c["slots"],
                    "why": notes[c["tag"]][0], "note": notes[c["tag"]][1]})
    return out


def rankings(cell_map, minimum=MIN_SLOTS):
    """Every ranked table there is: {(model, label, measure): its ranking}."""
    return {(model, label, name): ranking(cell_map, model, label, name, minimum)
            for model, label in sorted({(m, l) for m, _, l in cell_map}) for name in RANKED.get(label, ())}


def scoring():
    """The rules that turn rows into ranks, as plain data. The freeze writes them into the protocol with the model list,
    so that none can be changed once results are in without the report saying so."""
    return {"min_slots": MIN_SLOTS, "min_good": MIN_GOOD, "min_pieces": MIN_PIECES, "min_span": MIN_SPAN, "bracket": BRACKET, "resamples": RESAMPLES,
            "ranked": {label: list(names) for label, names in sorted(RANKED.items())}, "shown_only": list(SHOWN_ONLY), "by_share": list(BY_SHARE),
            "lower_is_better": list(LOWER)}


def by_variant(cell_map, model):
    """Right answers pooled by variant label, for one model: {label: {"endpoints": how many endpoints carry it, "items":
    {graded workload: (right, judged)}}}. A failed attempt is not right; an answer nobody graded is not counted. The
    label is the router's, and None where it gives none. No time, no cost and no rank is looked at."""
    out = {}
    for (m, tag, label), c in cell_map.items():
        if m != model:
            continue
        got = out.setdefault(c["variant"] if c["variant"] not in (None, "", "unknown") else None, {"tags": set(), "items": {}})
        got["tags"].add(tag)
        if c["judged"]:
            right, judged = got["items"].get(label, (0, 0))
            got["items"][label] = (right + c["right"], judged + c["judged"])
    return {variant: {"endpoints": len(g["tags"]), "items": g["items"]} for variant, g in out.items()}


def by_share(cell_map, model, label):
    """Every endpoint of one model on an item that is shown by its share of right answers only: most right first (right
    answers over the judged attempts, a failed attempt being not right), equal shares in tag order, an endpoint with
    no judged attempt last. No time and no cost is looked at, and no rank is given."""
    mine = [c for (m, _, l), c in cell_map.items() if m == model and l == label]
    return sorted(mine, key=lambda c: (not c["judged"], -c["right"] / c["judged"] if c["judged"] else 0.0, c["tag"]))
