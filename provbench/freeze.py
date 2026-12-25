"""Fixes, before any measurement, which models are measured and which hours can be. Both follow a rule; neither is a choice.

Models: the open-weight models with the most tokens routed over a stated window, by the router's own public usage
ranking and its own open-weight flag. Who serves a model plays no part. Everything follows from one day, the day the
protocol is released. The ranking window is the seven full days that end two days before it, and the ranking must have
been fetched on that day or the day before, so an old ranking cannot be frozen later. The hours measured are the 14 days
that begin on the first Monday at least 14 days after it. Which of those hours are slots is drawn hour by hour from
public randomness (see `run.py`), so no list of slots exists that could be chosen or known. How many models and how
many days is written here as constants, not typed on the command line. A frozen protocol also states who operates it
and which of the router's tags are the operator's own, where it measures from and the most one slot may spend: none of
them is left to the day.
"""
import datetime
import re

from . import analyze, run

TOP = 10           # how many models are measured, before those the ranking cannot tell apart from the last of them
RANKED_DAYS = 7    # how many days the ranking window has
DAYS = 14          # how many days are measured
NOTICE_DAYS = 14   # the least number of days between the release of the protocol and the first hour measured
DRAW_OF = 12       # one hour in this many is a slot, by the public draw
PARALLEL = 48      # how many requests are in flight at once: enough for every endpoint of the third trial to be started in time (tests/test_freeze.py)


def _day(text):
    """A day written YYYY-MM-DD as a date, or None when the text is not one."""
    try:
        return datetime.date.fromisoformat(text) if re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(text)) else None
    except ValueError:
        return None


def window_for(release_day):
    """The ranking window of a protocol released on `release_day`: the seven full days that end two days before."""
    start = datetime.date.fromisoformat(release_day)
    return [(start - datetime.timedelta(days=RANKED_DAYS + 1)).isoformat(), (start - datetime.timedelta(days=2)).isoformat()]


def first_hour(release_day):
    """The first hour measured under a protocol released on `release_day`: 00:00 UTC on the first Monday that is at
    least NOTICE_DAYS days after it."""
    day = datetime.date.fromisoformat(release_day) + datetime.timedelta(days=NOTICE_DAYS)
    return (day + datetime.timedelta(days=-day.weekday() % 7)).isoformat() + "T00"


def uncovered(ranking):
    """Why a ranking file is not a ranking of the window it states, or None when it is. Its header states a window of
    days; every row is dated inside it; every day of it has rows; no model is named twice on one day, which would count
    its tokens twice; and the file was fetched after the window's last day had ended, so no day in it is partial."""
    meta = ranking.get("meta") or {}
    start, end, fetched = _day(meta.get("start_date")), _day(meta.get("end_date")), _day(str(meta.get("as_of"))[:10])
    if start is None or end is None or end < start:
        return "the ranking does not state its window: a first and a last day, in order (it states %s to %s)" % (meta.get("start_date"), meta.get("end_date"))
    seen = set()
    for row in ranking.get("data") or []:
        day, pair = _day(row.get("date")), (row.get("date"), row.get("model_permaslug"))
        if day is None:
            return "the ranking has a row with no date that can be read (%s)" % row.get("date")
        if not start <= day <= end:
            return "the ranking has a row dated %s, outside the window it states (%s to %s)" % (row["date"], start, end)
        if pair in seen:
            return "the ranking names %s twice on %s" % (pair[1], pair[0])
        seen.add(pair)
    for n in range((end - start).days + 1):
        day = (start + datetime.timedelta(days=n)).isoformat()
        if not any(date == day for date, _ in seen):
            return "the ranking has no row for %s, a day of the window it states" % day
    if fetched is None or fetched <= end:
        return "the ranking was fetched on %s, and its window ends on %s: it must have been fetched after that day ended" % (meta.get("as_of"), end)
    return None


def unreleasable(ranking, release_day):
    """Why a ranking cannot be frozen under a release day, or None when it can. The day fixes the window, and the
    ranking was fetched on that day or the day before: so the day follows from the file, and is not picked."""
    meta, day = ranking.get("meta") or {}, _day(release_day)
    if day is None:
        return "--release-day is a day written YYYY-MM-DD"
    if [meta.get("start_date"), meta.get("end_date")] != window_for(release_day):
        return "the ranking covers %s to %s; a protocol released on %s must use %s to %s" % (
            meta.get("start_date"), meta.get("end_date"), release_day, window_for(release_day)[0], window_for(release_day)[1])
    if (day - _day(str(meta.get("as_of"))[:10])).days not in (0, 1):
        return "the ranking was fetched on %s; a protocol released on %s is made from a ranking fetched that day or the day before" % (meta.get("as_of"), release_day)
    return None


def models(ranking, listing, top):
    """The protocol's model list from the router's usage ranking and model list, with what was left out and why.

    The ranking names only the largest listings of each day and puts the rest under "other". So a model's total is known
    only between two bounds: what was named, and that plus, for every day one of its listings was not named, that day's
    smallest named amount. A model that those bounds cannot tell apart from the last place is measured as well, so the
    list never depends on a number nobody published. Tokens routed to a special listing of a model ("model:free") count
    for the model."""
    named, floor = {}, {}
    for row in ranking["data"]:
        slug, tokens = row["model_permaslug"], int(row["total_tokens"])
        if "/" not in slug:
            continue  # "other": the unnamed rest of the day
        day = named.setdefault(slug.split(":")[0], {}).setdefault(row["date"], [0, 0])
        day[0] += tokens
        day[1] += 1
        floor[row["date"]] = min(floor.get(row["date"], tokens), tokens)
    known, listings = {}, {}
    for m in listing["data"]:
        slug = m.get("canonical_slug") or m["id"]
        listings[slug] = listings.get(slug, 0) + 1
        if slug not in known or (":" in known[slug]["id"] and ":" not in m["id"]):
            known[slug] = m

    def bounds(slug):
        days = named.get(slug) or {}
        low = sum(d[0] for d in days.values())
        hidden = sum(least * max(0, listings.get(slug, 1) - (days.get(day) or [0, 0])[1]) for day, least in floor.items())
        return low, low + hidden

    ranked = sorted(named, key=lambda slug: (-bounds(slug)[0], slug))
    eligible = [slug for slug in ranked if slug in known and known[slug].get("is_open_weight")]
    last = bounds(eligible[top - 1])[0] if len(eligible) >= top else 0
    never = [slug for slug, m in known.items() if slug not in named and m.get("is_open_weight") and bounds(slug)[1] >= last]
    if never and len(eligible) >= top:
        raise ValueError("the ranking cannot rule out %d models it never names (%s ...): each could have had up to %d tokens, "
                         "and place %d has %d. Use a longer window or a smaller list." % (len(never), sorted(never)[0], bounds(sorted(never)[0])[1], top, last))
    chosen, left = [], []
    for slug in ranked:
        low, high = bounds(slug)
        m = known.get(slug)
        if m is None:
            left.append({"permaslug": slug, "tokens": low, "tokens_at_most": high, "why": "not in the router's model list"})
        elif not m.get("is_open_weight"):
            left.append({"permaslug": slug, "tokens": low, "tokens_at_most": high, "why": "not open-weight"})
        elif len(chosen) < top or high >= last:
            entry = {"id": m["id"], "name": m.get("name"), "permaslug": slug, "rank": len(chosen) + 1, "tokens": low, "tokens_at_most": high}
            if len(chosen) >= top:
                entry["why"] = ("cannot be told apart from place %d by the published ranking: it had between %d and %d tokens, and place %d "
                                "had at least %d" % (top, low, high, top, last))
            chosen.append(entry)
        else:
            left.append({"permaslug": slug, "tokens": low, "tokens_at_most": high, "why": "below the top %d" % top})
    meta = ranking.get("meta") or {}
    return {"models": chosen, "left_out": left, "undecided": max(0, len(chosen) - top), "window": [meta.get("start_date"), meta.get("end_date")],
            "source": "Source: OpenRouter (openrouter.ai/rankings), as of %s" % meta.get("as_of")}


def _unstated(a):
    """The flags a frozen protocol needs that were left out or left blank, each with what it must be."""
    limit = a.max_usd_per_slot
    needs = (("--operator-name (who runs the slots and pays for them)", bool(a.operator_name and a.operator_name.strip())),
             ("--operator-tag (each of the router's tags that is the operator's own; a tag has no spaces)",
              bool(a.operator_tag) and all(re.fullmatch(r"\S+", tag) for tag in a.operator_tag)),
             ("--vantage (where the slots are measured from)", bool(a.vantage and a.vantage.strip())),
             ("--max-usd-per-slot (the most one slot may spend: a number above 0)", limit is not None and 0 < limit < float("inf")))
    return [name for name, given in needs if not given]


def main(argv=None):
    import argparse
    import json
    p = argparse.ArgumentParser(prog="provbench.freeze", allow_abbrev=False,
                                description="Write protocol.json from the router's saved usage ranking and model list.")
    p.add_argument("--ranking", required=True)
    p.add_argument("--models", required=True)
    p.add_argument("--release-day", default=None, help="the day the protocol is released, YYYY-MM-DD; leave out for a draft under which only pilots run")
    p.add_argument("--operator-name", default=None, help="who runs the slots and pays for them")
    p.add_argument("--operator-tag", action="append", default=None, help="a router tag that is the operator's own endpoint, or the head of several; repeat for each")
    p.add_argument("--vantage", default=None, help="where the slots are measured from, in general terms; copied into every slot's manifest")
    p.add_argument("--max-usd-per-slot", type=float, default=None, help="the most one slot may spend")
    p.add_argument("--out", required=True)
    a = p.parse_args(argv)
    with open(a.ranking) as f:
        ranking = json.load(f)
    with open(a.models) as f:
        listing = json.load(f)
    why = uncovered(ranking) or (a.release_day and unreleasable(ranking, a.release_day))
    if why:
        p.error(why)
    if a.release_day and _unstated(a):
        p.error("a frozen protocol must state %s" % "; ".join(_unstated(a)))
    chosen = models(ranking, listing, TOP)
    operator = {"name": a.operator_name, "tags": a.operator_tag or []} if a.operator_name or a.operator_tag else None
    limits = {"connect": 15, "idle": 90, "deadline": 300}
    protocol = {
        "version": 5,
        "status": "frozen" if a.release_day else "draft",
        "router": "https://openrouter.ai/api/v1",
        "model_rule": ("the %d open-weight models with the most tokens routed over the ranking window, by the router's public usage ranking and its "
                       "own open-weight flag, and every further model the published ranking cannot tell apart from place %d; tokens routed to a "
                       "special listing of a model count for the model, and the model is measured through its plain listing; a model the ranking "
                       "names and the router's model list does not have cannot be measured and is listed as left out") % (TOP, TOP),
        "ranking_window_rule": ("the %d full days that end two days before the day the protocol is released; the ranking is fetched on that day "
                                "or the day before") % RANKED_DAYS,
        "endpoint_rule": "every endpoint the router lists for the model when the slot starts, each as its own row, named by the router's tag",
        "ranking_window": chosen["window"], "source": chosen["source"], "models": chosen["models"], "undecided": chosen["undecided"],
        "left_out": chosen["left_out"], "release_day": a.release_day,
        "window_rule": "the %d days that begin at 00:00 UTC on the first Monday at least %d days after the day the protocol is released" % (DAYS, NOTICE_DAYS),
        "window": {"first_hour": first_hour(a.release_day), "hours": 24 * DAYS} if a.release_day else None,
        "draw_of": DRAW_OF,
        "hours_rule": ("an hour of the window is a slot when the first 32 bits of the SHA-256 of \"due|\" followed by the hour's salt, read as a "
                       "number, divide by %d; the command is started every hour and writes every hour it checked in the log of hours; a slot "
                       "starts within %d seconds of its hour or not at all, ends within its hour, and is never run again") % (DRAW_OF, run.START_WITHIN),
        "salt_rule": "each slot's requests and order are derived from the randomness of the first round of the drand default chain made once the slot's hour began",
        "vantage": a.vantage, "operator": operator, "max_usd_per_slot": a.max_usd_per_slot, "start_within_seconds": run.START_WITHIN,
        "turn_gap": run.TURN_GAP, "endpoint_hangs": run.ENDPOINT_HANGS, "endpoint_budget": run.ENDPOINT_BUDGET,
        "endpoint_time_rule": ("an endpoint is sent no more requests in a slot once %d of its requests in a row have ended at the idle or the "
                               "deadline limit, or once it has used %d seconds of the slot; what it was not sent counts against it")
                              % (run.ENDPOINT_HANGS, run.ENDPOINT_BUDGET),
        "endpoint_start_by": run.start_by({"endpoint_budget": run.ENDPOINT_BUDGET, "limits": limits}),
        "endpoint_start_rule": ("no endpoint is started later than the second of the hour that leaves room for an endpoint's whole time, one "
                                "request more and %d seconds of margin before the hour ends; the requests of an endpoint whose turn had not come "
                                "by then are not sent and are set aside, and which endpoints those are is drawn from the salt with the order")
                               % run.MARGIN,
        "parallel": PARALLEL, "limits": limits,
        # the rules that turn rows into ranks, and the fingerprint of the code that applies them: fixed here, before any result
        "scoring": analyze.scoring(), "analysis_code": run._files_sha(tuple(sorted(run.ANALYSIS))),
    }
    with open(a.out, "w") as f:
        json.dump(protocol, f, indent=1)
    print("%s: %d models, %s%s" % (a.out, len(protocol["models"]), protocol["status"],
                                   ", %d hours from %s" % (protocol["window"]["hours"], protocol["window"]["first_hour"]) if a.release_day else ""))


if __name__ == "__main__":
    main()
