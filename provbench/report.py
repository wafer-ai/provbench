"""Writes the results as Markdown: for each model and workload, every endpoint as a row, in the order of its router tag.

The report states numbers and checks. It makes no claim about any endpoint. It says who ran the benchmark, marks the
operator's own endpoints wherever it names one and prints where they stand, counted by code. It says what is missing: until
the protocol's window is over and every hour the public draw picked has a counted slot, the title says "partial".

Not every slot that has a folder is counted, and every one that is not is listed with the reason. A slot is void when
the measuring side failed in it or its manifest never said it finished. A slot is left out when its saved files do not
pass the checks of `verify`, when it was measured by other code, protocol or protocol document than the files this
report is made from (such slots are never pooled), when a reply in it ran on a provider key of the paying account's
own, when its record contradicts itself, or when it is a pilot beside slots that are not. The same tables are written
a second time with the void slots included, so that leaving them out can be checked; left-out slots are in neither.
"""
import argparse
import datetime
import json
import math
import os
import re
import sys

from . import analyze, run, standing, verify, workloads

LABELS = (("chat_short", "Short chat"), ("long_context", "Long context, first turn"), ("cached_turn", "Long context, later turns"),
          ("tool_call", "Tool call"), ("json_schema", "Structured output"), ("long_answer", "Long answer"))
# The graded items that are shown by their share of right answers only: (label, title, what the item tests).
SHARES = (("schema_only", "Schema only", "What it tests: the allowed values and what each of them means are given only in the schema passed beside the "
           "messages, and nowhere in the messages. It therefore shows whether the endpoint lets the model see the schema."),
          ("ledger", "Ledger", "What it tests: exact arithmetic over a ledger of %d lines given in the message." % workloads.LEDGER_LINES))
# What a ranked workload asks for, where the table's title does not say it.
ASKS = {"long_answer": "What it asks: a reply of about %d words; a reply of fewer than %d words is not a good answer." % (
    workloads.LONG_WORDS, workloads.LONG_MIN_WORDS)}
COLUMNS = {"first_token": ("First token, s", "First token rank", 2), "first_answer": ("First answer, s", "First answer rank", 2),
           "total_time": ("Total, s", "Total rank", 2), "chars_per_s": ("Characters/s, whole request", "Speed rank", 0),
           "gen_speed": ("Characters/s after the first piece", None, 0)}
KINDS = ("Good answers", "Wrong answers", "Rate-limited", "Ended at the output limit", "Out of time", "Other failures", "Set aside")
ENDPOINTS = "Endpoints: where each was listed, and what became of every request"
ANALYSIS = tuple(sorted(set(run.ANALYSIS) | {"standing.py", "verify.py"}))   # every file that only reads what was saved
TOLERANCE = 0.02
NEAR = 0.2      # seconds: a first-token gap below about this is within what network distance alone produces
MARK = " (operator)"


class Refused(Exception):
    """The report was not built: it would have misled its reader."""


def analysis_sha():
    """A fingerprint of the files that turn saved rows into this report."""
    return run._files_sha(ANALYSIS)


def _n(value, digits=2):
    return "-" if value is None else ("%." + str(digits) + "f") % value


def _usd(value):
    """Dollars with three significant digits, however small the amount."""
    if value is None:
        return "-"
    if value == 0:
        return "0"
    return "%.*f" % (max(2, 2 - int(math.floor(math.log10(abs(value))))), value)


def _span(span, show):
    """An interval as text; an end that is no value (a time that mostly failed) reads "none"."""
    if not span:
        return ""
    return " [%s to %s]" % tuple("none" if end is None else show(end) for end in span)


def _pct(span):
    return "-" if not span else "%d%% to %d%%" % (round(100 * span[0]), round(100 * span[1]))


def _s(n, word):
    return analyze._plural(n, word)


def _many(n, one, many):
    """A count with the words that fit it: "1 reply was", "2 replies were"."""
    return "%d %s" % (n, one if n == 1 else many)


def _rank(r):
    """A rank as text: "=" marks one whose interval overlaps the first place's, "?" one of which that cannot be said."""
    if r["rank"] is None:
        return r["note"]
    mark = "=" if r["level_with_first"] and r["rank"] > 1 else ("?" if r["level_with_first"] is None else "")
    within = " (%d of %d)" % (r["rank_in_variant"], r["variant_size"]) if r["rank_in_variant"] is not None else ""
    return "%d%s%s" % (r["rank"], mark, within)


def _tag(tag, tags):
    """An endpoint's router tag as this report writes it: marked when the endpoint is the operator's."""
    return "`%s`%s" % (tag, MARK if standing.owned(tag, tags) else "")


def _named(counts, text):
    """The exceptions to a check, one per endpoint, in tag order: nothing is left for the reader to guess."""
    return ["  - " + text(key, n) for key, n in sorted(counts.items())]


def _stated(manifests, key):
    """What the manifests state under a key, as text; a manifest without the key reads "not stated"."""
    values = sorted({"not stated" if m.get(key) is None else str(m[key]) for m in manifests}, key=lambda v: (v == "not stated", v))
    return "; ".join(values) or "not stated"


def _listed(manifests, key, text):
    """The lines for a list every manifest may carry (endpoints left out, transport bursts): "none", the entries by
    slot, and in how many slots the manifest does not say."""
    silent = sum(1 for m in manifests if not isinstance(m.get(key), list))
    entries = [(m["slot"], e) for m in manifests if isinstance(m.get(key), list) for e in m[key]]
    head = ("%d" % len(entries) if entries else "none") if silent < len(manifests) or not manifests else ""
    said = "; ".join(x for x in (head, "not stated in %s" % _s(silent, "slot") if silent else "") if x)
    return said + ".", ["  - `%s` %s" % (slot, text(e)) for slot, e in entries]


def _tally(counts, key):
    counts[key] = counts.get(key, 0) + 1


def _replied(row):
    return row.get("served_by") is not None or row["outcome"] == "answered"


def _routing(rows, tags):
    """Was every endpoint sent the same request, and did the pinned endpoint serve it, on its listed tier and price."""
    groups, elsewhere, tiers, prices = {}, {}, {}, {}
    for r in rows:
        if r.get("request_sha"):
            groups.setdefault((r["model"], r.get("slot"), r.get("workload"), r.get("repeat"), r.get("turn")), set()).add(r["request_sha"])
    replied = [r for r in rows if _replied(r)]
    priced = [r for r in rows if r.get("price_ratio") is not None]
    for r in replied:
        if r.get("served_elsewhere"):
            _tally(elsewhere, (r["model"], r["tag"], str(r.get("served_by"))))
        if r.get("tier_differs"):
            _tally(tiers, (r["model"], r["tag"], r.get("tier") or "none", r.get("served_tier") or "none"))
    for r in priced:
        if abs(r["price_ratio"] - 1) > TOLERANCE:
            _tally(prices, (r["model"], r["tag"], "%.2f" % r["price_ratio"]))
    out = ["- same request to every endpoint of a model, but for the opening reference: %d of %d groups of requests" % (
        sum(1 for shas in groups.values() if len(shas) == 1), len(groups)),
           "- served by the pinned provider: %d of %d replies" % (len(replied) - sum(elsewhere.values()), len(replied))]
    out += _named(elsewhere, lambda k, n: "%s %s served by %s (%d)" % (k[0], _tag(k[1], tags), k[2], n))
    out.append("- served on the tier the router lists for the endpoint: %d of %d replies" % (len(replied) - sum(tiers.values()), len(replied)))
    out += _named(tiers, lambda k, n: "%s %s listed %s, served %s (%d)" % (k[0], _tag(k[1], tags), k[2], k[3], n))
    out.append("- charged at the pinned endpoint's listed price: %d of %d charges" % (len(priced) - sum(prices.values()), len(priced)))
    return out + _named(prices, lambda k, n: "%s %s charged %s of its listed price (%d)" % (k[0], _tag(k[1], tags), k[2], n))


def _own_keys(every, tags):
    """Replies that ran on a provider key of the paying account's own, in every slot given: such a reply ran under that
    key's limits and prices. A reply that does not say which key served it is counted as not saying, never as passed."""
    own, said, silent = {}, 0, 0
    for r in every:
        if _replied(r):
            said += isinstance(r.get("byok"), bool)
            silent += not isinstance(r.get("byok"), bool)
            if r.get("byok") is True:
                _tally(own, (r["model"], r["tag"], str(r.get("slot"))))
    return ["- replies served on a provider key of the paying account's own, in every slot given, counted or not: %d of %d replies that say "
            "which key served them%s. A slot that holds one is left out of the tables." % (
                sum(own.values()), said, "; %s not say" % _many(silent, "reply does", "replies do") if silent else "")
            ] + _named(own, lambda k, n: "%s %s in `%s` (%d)" % (k[0], _tag(k[1], tags), k[2], n))


def _charges(rows, tags):
    """Charges nobody reported, and first requests that found part of their prompt in a cache."""
    unknown, warm, mostly, firsts = {}, {}, {}, 0
    for r in rows:
        where = (r["model"], r["tag"])
        if analyze.charge(r)[1] == "unknown":
            _tally(unknown, where)
        if r.get("turn") == 0 and (r.get("usage") or {}).get("prompt") is not None:
            firsts += 1
            cached = analyze._amount((r.get("usage") or {}).get("cached"))
            if cached:
                _tally(warm, where)
                if cached * 2 > (analyze._amount(r["usage"].get("prompt")) or 0):
                    _tally(mostly, where)
    out = ["- a charge that nobody reported: %s. Such a charge is never taken to be nothing: the endpoint's cost is shown as unknown and is not "
           "ranked." % _s(sum(unknown.values()), "request")]
    out += _named(unknown, lambda k, n: "%s %s (%d)" % (k[0], _tag(k[1], tags), n))
    out.append("- first requests of a session whose reply reported prompt tokens read from a cache: %d of %d. Every session opens with a "
               "reference no earlier request carried, so a first request should find nothing cached; where it did, its time and cost are "
               "those of a request that was partly cached. In %d of them more than half of the prompt was reported as read from the "
               "cache; the rest reported a part of it, often the same few tokens on every request of an endpoint."
               % (sum(warm.values()), firsts, sum(mostly.values())))
    return out + _named(warm, lambda k, n: "%s %s (%d%s)" % (k[0], _tag(k[1], tags), n, ", %d over half of the prompt" % mostly[k] if k in mostly else ""))


def _replies(measured, rows, tags):
    """What the stream reader met: replies it could not read, extra tool calls, a usage figure a later usage object
    lowered, and empty replies that were not a stream. A row that does not state a thing is counted as not stating it."""
    unread, extra, lowered, odd = {}, {}, {}, {}
    for r in measured:
        where = (r["model"], r["tag"])
        if r["outcome"] == "unreadable":
            _tally(unread, where)
        if r.get("extra_calls"):
            _tally(extra, where)
    for r in rows:
        if r.get("usage_lowered") and isinstance(r["usage_lowered"], list):
            _tally(lowered, (r["model"], r["tag"], ", ".join(str(field) for field in r["usage_lowered"])))
        if r["outcome"] == "empty" and r.get("reply_form") in ("json", "other"):
            _tally(odd, (r["model"], r["tag"], r["reply_form"]))
    out = ["- replies the measuring code could not read: %d. Each is kept whole in its slot's rows and counted as that endpoint's failed "
           "attempt." % sum(unread.values())]
    out += _named(unread, lambda k, n: "%s %s (%d)" % (k[0], _tag(k[1], tags), n))
    out.append("- right tool calls that also called another tool that was offered: %d. They count as right." % sum(extra.values()))
    out += _named(extra, lambda k, n: "%s %s (%d)" % (k[0], _tag(k[1], tags), n))
    stated = sum(1 for r in rows if isinstance(r.get("usage_lowered"), list))
    out.append("- replies in which a later usage object stated less than an earlier one (the larger figure is kept): %d of %d requests whose "
               "row states it%s." % (sum(lowered.values()), stated, "; %s not state it" % _many(
                   len(rows) - stated, "request's row does", "requests' rows do") if len(rows) > stated else ""))
    out += _named(lowered, lambda k, n: "%s %s: %s (%d)" % (k[0], _tag(k[1], tags), k[2], n))
    empty = [r for r in rows if r["outcome"] == "empty"]
    stated = sum(1 for r in empty if "reply_form" in r)
    out.append("- empty replies that were not a stream (HTTP 200 with one whole JSON body, or some other form): %d of %d empty replies whose row "
               "states the form%s." % (sum(odd.values()), stated, "; %s not state it" % _many(
                   len(empty) - stated, "empty reply's row does", "empty replies' rows do") if len(empty) > stated else ""))
    return out + _named(odd, lambda k, n: "%s %s: %s (%d)" % (k[0], _tag(k[1], tags), k[2], n))


def _labelled(rows, manifests, tags):
    """Endpoints the router relabelled between requests, and endpoints a reply cannot tell apart."""
    labels, alike, out = {}, {}, []
    for r in rows:
        labels.setdefault((r["model"], r["tag"]), set()).add("%s%s" % (r.get("variant"), ", tier " + r["tier"] if r.get("tier") else ""))
    changed = {k: v for k, v in labels.items() if len(v) > 1}
    if changed:
        out.append("- endpoints whose variant or tier label the router changed between requests (the table shows the label most of them carried):")
        out += ["  - %s %s: %s" % (k[0], _tag(k[1], tags), ", ".join(sorted(v))) for k, v in sorted(changed.items())]
    for m in manifests:
        for model, groups in (m.get("look_alikes") or {}).items():
            for group in groups:
                alike.setdefault(model, set()).add(tuple(group))
    if alike:
        out.append("- endpoints of one provider that share a tier and every price, so that a reply cannot show which of them served it "
                   "(the pin is the only evidence):")
        out += ["  - %s: %s" % (model, "; ".join(", ".join(_tag(t, tags) for t in group) for group in sorted(groups))) for model, groups in sorted(alike.items())]
    return out


def _run_facts(manifests, tags=()):
    """What the manifests state about how the slots were run; a manifest that does not state a thing reads "not stated"."""
    out = ["- seconds waited between the turns of one session: %s; seconds one endpoint may use in a slot: %s (both from the manifests)." % (
        _stated(manifests, "turn_gap"), _stated(manifests, "endpoint_budget"))]
    said, named = _listed(manifests, "dropped_endpoints", lambda e: "%s: %s" % (e.get("model"), e.get("why")))
    out += ["- listing entries that were left out of a slot: " + said] + named
    said, named = _listed(manifests, "transport_bursts", lambda e: "at %s: %s requests to %s providers" % (e.get("at_utc"), e.get("requests"), e.get("providers")))
    out += ["- moments at which requests to several providers failed in transport at once: " + said] + named
    said, named = _listed(manifests, "not_reached", lambda e: "%s %s" % (e.get("model"), _tag(e.get("tag"), tags)))
    out += ["- endpoints a slot did not reach before its starting time was over (set aside; the order is drawn, so which ones is chance): " + said] + named
    return out + _reach(manifests, tags)


def _reach(manifests, tags):
    """How often an endpoint was not reached, for the operator's endpoints beside everyone else's. An endpoint not
    reached is set aside, so if that fell on one party's endpoints more often than chance gives, its results were
    dropped more often than the others'; the two shares are printed so that a reader can see."""
    stated = [m for m in manifests if isinstance(m.get("jobs"), list) and isinstance(m.get("not_reached"), list)]
    if not stated:
        return []
    turns = {True: [0, 0], False: [0, 0]}
    for m in stated:
        missed = {(e.get("model"), e.get("tag")) for e in m["not_reached"] if isinstance(e, dict)}
        for job in m["jobs"]:
            model, tag = job[0], job[1]
            mine = turns[bool(tags) and standing.owned(str(tag), tags)]
            mine[0] += (model, tag) in missed
            mine[1] += 1

    def share(hit, of):
        return "%d of %d%s" % (hit, of, " (%.1f%%)" % (100.0 * hit / of) if of else "")
    head = "- how often an endpoint's turn came too late, of the times one was due to be started in the %s whose manifests state the order: " % _s(len(stated), "slot")
    if turns[True][1]:
        return [head + "the operator's endpoints %s; every other endpoint %s." % (share(*turns[True]), share(*turns[False]))]
    return [head + "%s; none of these endpoints is the operator's." % share(*turns[False])]


def _set_aside(rows, tags):
    blocked = {}
    for r in rows:
        if r["outcome"] in analyze.NOT_MEASURED:
            _tally(blocked, (r["model"], r["tag"], r.get("detail") or r["outcome"]))
    if not blocked:
        return []
    return ["- set aside, because they say nothing about the endpoint (the paying account's settings do not allow the request, the router's own "
            "listing showed the endpoint as not available when the slot began, the slot's starting time was over before the endpoint's turn came, or the "
            "fault was on the measuring side): %d requests. They are "
            "counted neither for nor against the endpoint, and each table shows how many were set aside beside the endpoint's count."
            % sum(blocked.values())] + _named(blocked, lambda k, n: "%s %s: %s (%d)" % (k[0], _tag(k[1], tags), k[2], n))


def checks(rows, manifests=(), every=None, tags=()):
    """The integrity checks over every request of the counted slots, as lines of text. Every exception is named by
    endpoint, the operator's marked by `tags`. `every` holds the rows of all slots given, counted or not: a reply
    served on the paying account's own provider key is listed wherever it is."""
    measured = [r for r in rows if r["outcome"] not in analyze.NOT_MEASURED]
    return (_routing(rows, tags) + _own_keys(rows if every is None else every, tags) + _charges(measured, tags)
            + _replies(measured, rows, tags) + _labelled(rows, manifests, tags) + _run_facts(manifests, tags) + _set_aside(rows, tags))


def _void(manifest):
    """The reasons a slot is void: what its manifest says, and what follows from the manifest whatever it says. A run
    that was killed could not write that it failed; its manifest still shows that it never finished. A manifest that
    states no state at all is not complete either."""
    why = list(manifest.get("void") or [])
    said = {w.split(" (")[0] for w in why}
    stateless = "state" not in manifest
    more = run.voids(dict(manifest, state="complete") if stateless else manifest)
    if stateless:
        more.insert(0, "its manifest has no state, so nothing says the slot finished")
    return why + [w for w in more if w.split(" (")[0] not in said]


def _sha(value):
    return "`%s`" % value[:12] if isinstance(value, str) and value else "not recorded"


def _prints(protocol):
    """The three fingerprints of the files this report is made from: the measuring code, the protocol it was given,
    and the protocol document."""
    return (("code", "code_sha", run.code_sha()), ("protocol", "protocol_sha", run._sha(protocol)), ("document", "document_sha", run.document_sha()))


def _cut(manifest, protocol):
    """How many of the protocol's first models a pilot was measured on, when its manifest states the fingerprint of the
    protocol cut to them (the check of the saved files accepts the same cut); None for any other slot."""
    return verify.cut(protocol, manifest.get("protocol_sha")) if manifest.get("pilot") else None


def _other(manifest, prints, protocol):
    """The fingerprints of a slot that are not those of the files this report is made from, as text. A pilot's
    fingerprint of the protocol cut to its first models is the protocol's own."""
    return ["%s %s, here %s" % (word, _sha(manifest.get(key)), _sha(here)) for word, key, here in prints
            if (manifest.get(key) != here or not here) and not (key == "protocol_sha" and here and _cut(manifest, protocol))]


def _hours(protocol):
    """The hours of the protocol's window, in order; none when the protocol states no window."""
    window = protocol.get("window")
    try:
        first = datetime.datetime.strptime(window["first_hour"], "%Y-%m-%dT%H")
        return [(first + datetime.timedelta(hours=i)).strftime("%Y-%m-%dT%H") for i in range(int(window["hours"]))]
    except (TypeError, KeyError, ValueError):
        return []


def _runs(hours, window):
    """Hours as text, a run of hours that follow each other in the window as "`first` to `last`"."""
    at, out, i = {h: n for n, h in enumerate(window)}, [], 0
    while i < len(hours):
        j = i
        while j + 1 < len(hours) and at[hours[j + 1]] == at[hours[j]] + 1:
            j += 1
        out.append("`%s`" % hours[i] if i == j else "`%s` to `%s`" % (hours[i], hours[j]))
        i = j + 1
    return ", ".join(out)


def _said(hour, log):
    """What the hours log says of a due hour for which no slot folder was given."""
    lines = [line for line in log or [] if line.get("hour") == hour]
    if any(line.get("started") for line in lines):
        return "the hours log says a slot started and %s; no folder for it was given" % (
            "ended" if any(line.get("finished") for line in lines) else "has no closing line for it")
    error = next((line["error"] for line in lines if line.get("error")), None)
    return "the hours log says no slot started" + (": %s" % str(error)[:200] if error else " and gives no reason")


def _hour(text):
    """The hour a line of `verify`'s text is about: it opens with the hour between backticks."""
    found = re.match(r"`([^`]+)`", text)
    return found.group(1) if found else None


def asked(log, protocol, get=None):
    """What the randomness beacon itself says of the hours log, for `markdown`. Needs the network (`get` fetches a URL
    as JSON; the runner's own unless a test gives a stand-in). {"lines": how many lines' signatures were asked about,
    "bad": the lines whose signature is not the beacon's, "due" and "quiet": the hours the log has no draw for, by
    what the beacon's own round makes of each, "unreached": why the asking stopped, or None}."""
    lines, bad, why = verify.beacon_hours(log, get)
    due, quiet, stopped = ([], [], None) if why else verify.beacon_undrawn(log, protocol, get)
    return {"lines": lines, "bad": bad, "due": due, "quiet": quiet, "unreached": why or stopped}


def _missing(window, protocol, hours, now, have, state, beacon=None):
    """(lines saying what the window still lacks, what the title must say). An hour has passed when a later hour has
    begun. The result is partial until every hour of the window has passed, every hour that has passed has a line in
    the hours log that holds, and every hour the log shows as due is in `have`, the counted slots. `state` says what
    became of a slot that is not counted. `beacon` is what `asked` returned, as far as the beacon answered: a line
    whose signature is not the beacon's counts as no line, and an hour the log has no draw for is due or not by the
    beacon's own round."""
    now = now or datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H")
    good, bad = verify.hours(hours, protocol)
    forged, never, quiet = ([_hour(t) for t in beacon[k]] for k in ("bad", "due", "quiet")) if beacon else ([], [], [])
    good = {h: line for h, line in good.items() if h not in forged}
    bad = bad + (beacon["bad"] if beacon else [])
    passed = [h for h in window if h < now]
    due = [h for h in passed if (h in good and good[h]["due"]) or h in never]
    lacking = [h for h in due if h not in have]
    silent = [h for h in passed if h not in good and h not in never and h not in quiet]
    settled = [h for h in passed if h not in good and (h in never or h in quiet)]
    more, title = [], []
    if window:
        more.append("- window: %d hours from `%s`; %d have passed and %d are to come. The hours log holds %d of the hours that have passed%s; "
                    "%d of those were due and %d of the due hours have a counted slot.%s" % (
                        len(window), window[0], len(passed), len(window) - len(passed), len(passed) - len(silent) - len(settled),
                        " and the beacon's own rounds settle %d more" % len(settled) if settled else "", len(due), len(due) - len(lacking),
                        " Whether an hour with no line was due is not known." if silent else ""))
    if beacon and beacon["due"]:
        more.append("- hours the log has no draw for, which the beacon's own rounds make due (%d): %s" % (len(beacon["due"]), "; ".join(beacon["due"])))
    if beacon and beacon["quiet"]:
        more.append("- hours the log has no draw for, which the beacon's own rounds say were not due (%d): %s" % (
            len(beacon["quiet"]), ", ".join("`%s`" % _hour(t) for t in beacon["quiet"])))
    if lacking:
        more.append("- due hours with no counted slot (%d): %s" % (len(lacking), ", ".join("`%s` (%s)" % (h, state.get(h) or _said(h, hours)) for h in lacking)))
    if silent:
        more.append("- hours of the window that have passed with no line in the hours log (%d): %s" % (len(silent), _runs(silent, window)))
    if bad:
        more.append("- lines of the hours log that do not hold (%d): %s" % (len(bad), "; ".join(bad)))
    over = len(passed) == len(window)       # nothing more is to come, so what is missing stays missing
    if window and (not over or lacking or silent):
        title.append(" (partial: %d of %d due hours counted%s%s%s)" % (
            len(due) - len(lacking), len(due), "" if over else " so far", "; %s with no line in the hours log" % _many(
                len(silent), "hour of the window has passed", "hours of the window have passed") if silent else "", "; the window is over" if over else ""))
    return more, title


def _beacon(beacon, counted, verified):
    """(the line that says what the beacon was asked and answered, what the title of a report of results must say of
    it: nothing only when the beacon answered for every line of the hours log and for every counted slot)."""
    own = " The hour a slot says it started in is the measuring machine's own record."
    if beacon is None:
        return ("- the beacon was not asked here: that the saved signatures are the beacon's own, and so which hours were due and what each "
                "slot's salt was, is checked by making this report with `--beacon`, or by `python3 -m provbench.verify <data folder> --beacon`, "
                "for every slot and every line of the hours log." + own,
                " (the beacon was not asked: which hours were due rests on the saved files alone)")
    if beacon.get("unreached"):
        so_far = " It had answered for %s of the hours log%s." % (_s(beacon["lines"], "line"), ", %d of which %s a signature the beacon never gave (listed above)" % (
            len(beacon["bad"]), "has" if len(beacon["bad"]) == 1 else "have") if beacon["bad"] else "") if beacon["lines"] else ""
        return ("- the beacon was asked and the asking stopped: %s.%s Until it has answered for every line, which hours were due and what each "
                "slot's salt was rests on the saved signatures.%s" % (beacon["unreached"], so_far, own),
                " (the beacon did not answer for every line: which hours were due rests on the saved files alone)")
    unasked = [m for m in counted if "beacon" not in ((verified or {}).get(m["slot"]) or {})]
    flag = " (the beacon was not asked about %d of the %s)" % (len(unasked), _s(len(counted), "counted slot")) if unasked else ""
    if beacon["bad"]:
        return ("- the beacon was asked: %d of the %s of the hours log that carry a signature %s one the beacon never gave; each is listed above "
                "and counts as no line.%s" % (len(beacon["bad"]), _s(beacon["lines"], "line"), "has" if len(beacon["bad"]) == 1 else "have", own), flag)
    held = ", and of each of the %s," % _s(len(counted) - len(unasked), "counted slot") if len(counted) > len(unasked) else ""
    return ("- the beacon was asked: the signature of each of the %s of the hours log that carry one%s is the beacon's own for that round.%s" % (
        _s(beacon["lines"], "line"), held, own), flag)


def slots(manifests, protocol, now=None, rows=None, hours=None, verified=None, other_fingerprints=False, beacon=None):
    """(counted manifests, void manifests that are otherwise fit to count, lines listing every slot and what the
    window still lacks, what the title must say). `hours` is the hours log, `verified` maps a slot to what
    `verify.slot` answered for its folder, and `other_fingerprints` lets a pilot in whatever files measured it.
    No digest covers a manifest, so a slot that is not a pilot and names an operator must name the one its protocol
    names: the protocol given here, whose fingerprint the slot carries."""
    counted, void, lines = [], [], []
    names = [m["slot"] for m in manifests]
    published = any(not m.get("pilot") for m in manifests)
    window, prints, held, own = _hours(protocol), _prints(protocol), {}, {}
    for r in rows or []:
        held[r.get("slot")] = held.get(r.get("slot"), 0) + 1
        own[r.get("slot")] = own.get(r.get("slot"), 0) + (r.get("byok") is True)
    state, kinds = {}, []
    for m in sorted(manifests, key=lambda m: m["slot"]):
        pilot, why, out = bool(m.get("pilot")), _void(m), []
        if names.count(m["slot"]) > 1:
            out.append("%d folders hold this slot, and a slot is run once" % names.count(m["slot"]))
        if rows is not None and m.get("state") == "complete" and m.get("requests") is not None and held.get(m["slot"], 0) != m["requests"]:
            out.append("its folder holds %d rows and its manifest states %d requests" % (held.get(m["slot"], 0), m["requests"]))
        if m.get("unreadable_rows"):
            out.append("%s of its rows file cannot be read" % _s(m["unreadable_rows"], "line"))
        if own.get(m["slot"]):
            out.append("%s served on a provider key of the paying account's own" % _many(own[m["slot"]], "reply was", "replies were"))
        if pilot and published:
            out.append("a pilot is a trial, and is never counted beside slots that are not pilots")
        if not pilot and not window:
            out.append("the protocol states no window")
        elif not pilot and m["slot"] not in window:
            out.append("its hour is not in the protocol's window")
        other = _other(m, prints, protocol)
        if other and not (pilot and other_fingerprints):
            out.append("measured by other files than this report is made from (%s)" % "; ".join(other))
        if not pilot and not other and not standing.operator([m])[2] and m["operator"] != protocol.get("operator"):
            out.append("its manifest names another operator than the protocol it was measured with")
        result = (verified or {}).get(m["slot"])
        out += ["check of the saved files: " + o for o in verify.objections(result, pilot)]
        if out or why:
            state[m["slot"]] = "void" if why else "left out"
            kinds.append(state[m["slot"]])
            lines.append("- `%s`: %s" % (m["slot"], "; ".join(x for x in ("void: " + "; ".join(why) if why else "", "left out: " + "; ".join(out) if out else "") if x)))
            if not out:
                void.append(m)
        else:
            counted.append(m)
            salt = m.get("salt") or {}
            notes = verify.unchecked(result) if result else ["its saved files were not checked"]
            lines.append("- `%s`: counted; %d requests, $%.2f%s%s" % (m["slot"], m.get("requests") or 0, m.get("charged_usd") or 0,
                                                                     "; salt from beacon round %s" % salt["round"] if salt.get("round") else "",
                                                                     "".join("; " + n for n in notes)))
    head = "%s counted, %d void, %d left out for another reason" % (_s(len(counted), "slot"), kinds.count("void"), kinds.count("left out"))
    results = published or not manifests        # a report of results, which the window, the hours log and the beacon are held against
    more, title = _missing(window, protocol, hours, now, {m["slot"] for m in counted}, state, beacon) if results else ([], [])
    said, flag = _beacon(beacon, counted, verified)
    more.append(said)
    return counted, void, [head, ""] + more + sorted(lines), title + ([flag] if results and flag else [])


def _kind(row):
    """What became of one request, as the name of exactly one column of the endpoint table."""
    if row["outcome"] in analyze.NOT_MEASURED:
        return "Set aside"
    if analyze.good(row):
        return "Good answers"
    if row["outcome"] == "answered":
        return "Wrong answers"
    if row["outcome"] == "rate_limited":
        return "Rate-limited"
    if row["outcome"] == "out_of_time":
        return "Out of time"
    return "Ended at the output limit" if row.get("finish") == "length" else "Other failures"


def _endpoints(model, rows, used, tags):
    """The endpoint table of one model: in how many of the counted slots the router listed each endpoint, and its
    requests by what became of them, so that no kind of failure hides inside another."""
    listed, counts = {}, {}
    for m in used:
        for tag in (m.get("order") or {}).get(model) or sorted({r["tag"] for r in rows if r.get("slot") == m["slot"]}):
            listed.setdefault(tag, set()).add(m["slot"])
    for r in rows:
        listed.setdefault(r["tag"], set()).add(r.get("slot"))
        mine = counts.setdefault(r["tag"], dict.fromkeys(KINDS, 0))
        mine[_kind(r)] += 1
    head = ["Endpoint", "Listed in", "Requests"] + list(KINDS)
    out = ["### " + ENDPOINTS, "", "Every request of a counted slot is in exactly one of the columns after \"Requests\". \"Ended at the output limit\" "
           "counts replies that stopped at the limit of the request or at a lower one of the endpoint's own; \"Out of time\" counts requests that "
           "were not sent because the endpoint had used up its time for the slot; \"Set aside\" counts requests that say nothing about the "
           "endpoint and are in no other count.", "", "| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
    for tag in sorted(listed):
        mine = counts.get(tag) or dict.fromkeys(KINDS, 0)
        out.append("| " + " | ".join([_tag(tag, tags), "%d of %s" % (len(listed[tag]), _s(len(used), "slot")),
                                      str(sum(mine.values()))] + [str(mine[k]) for k in KINDS]) + " |")
    return out + [""]


def _start(c, tags):
    return [_tag(c["tag"], tags), str(c["provider"]), str(c["variant"]), c["tier"] or "-"]


def _unmeasured(c, tags, width):
    why = "not measured: " + "; ".join(c["why_not_measured"]) if c["why_not_measured"] else "not measured"
    return "| " + " | ".join(_start(c, tags) + [why] + ["-"] * (width - 5)) + " |"


def _table(model, label, title, cell_map, tables, minimum, tags):
    """One workload's table for one model: every endpoint in tag order, each ranked measure with its value and rank, and
    each measure that is only shown (analyze.SHOWN_ONLY) with its value alone."""
    mine = sorted((c for (m, _, l), c in cell_map.items() if m == model and l == label), key=lambda c: c["tag"])
    names = analyze.RANKED[label]
    timed = [n for n in names if n in COLUMNS]
    head = ["Endpoint", "Provider", "Variant", "Tier", "Slots", "Answered", "Answered, 95%", "Correct", "Correct, 95%"]
    for n in timed:
        head += [COLUMNS[n][0]] + ([] if n in analyze.SHOWN_ONLY else [COLUMNS[n][1]])
    head += ["$ per good answer", "Cost rank", "Cached share", "Thinking, characters"]
    out = ["### %s" % title, ""] + ([ASKS[label], ""] if label in ASKS else []) + ["| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
    under = {"too few slots": [], "too few good answers": []}       # reasons that hold for every measure of a cell: said once under the table
    for c in mine:
        if not c["attempts"]:
            out.append(_unmeasured(c, tags, len(head)))
            continue
        rows = {n: next(x for x in tables[(model, label, n)] if x["tag"] == c["tag"]) for n in names}
        why = rows[names[0]]["why"] if rows[names[0]]["why"] in under else None
        if why:
            under[why].append(c)
        cells = _start(c, tags) + [str(c["slots"]), "%d of %d%s" % (c["answered"], c["attempts"], "; %d set aside" % c["not_measured"] if c["not_measured"] else ""),
                                   _pct(analyze.interval(c, "success")), "-" if c["correct"] is None else "%d of %d" % (c["right"], c["judged"]),
                                   _pct(analyze.interval(c, "correct"))]
        for n in timed:
            r, digits = rows[n], COLUMNS[n][2]
            show = lambda v, digits=digits: _n(v, digits)
            cells += [r["absent"] if r["value"] is None else show(r["value"]) + _span(r["interval"], show)]
            cells += [] if n in analyze.SHOWN_ONLY else ["-" if why else _rank(r)]
        r = rows["usd_per_answer"]
        cost = r["absent"] if r["value"] is None else _usd(r["value"]) + (" (est.)" if c["charges_estimated"] else "") + _span(r["interval"], _usd)
        cells += [cost, "-" if why else _rank(r), "-" if c["cached_share"] is None else "%d%%" % round(100 * c["cached_share"]),
                  "-" if c["thinking_chars"] is None else "%d" % round(c["thinking_chars"])]
        out.append("| " + " | ".join(cells) + " |")
    out.append("")
    measured = sum(1 for c in mine if c["attempts"])
    for why, text, show in (("too few slots", "because they have attempts in fewer than %s" % _s(minimum, "slot"), lambda c: "%d" % c["slots"]),
                            ("too few good answers", "because fewer than %d%% of their attempts were good answers" % round(100 * analyze.MIN_GOOD),
                             lambda c: "%d of %d" % (c["good"], c["attempts"]))):
        if under[why]:
            everyone = len(under[why]) == measured and measured > 1
            out += ["Not ranked in this table, %s: %s." % (text, "every endpoint" if everyone else ", ".join("%s (%s)" % (_tag(c["tag"], tags), show(c)) for c in under[why])), ""]
    return out


def _share_table(model, label, title, tests, cell_map, tags):
    """The table of an item shown by its share of right answers only: most right first, no time and no cost."""
    head = ["Endpoint", "Provider", "Variant", "Tier", "Slots", "Right", "Right, 95%", "Wrong: not JSON", "Wrong: other", "Answered"]
    out = ["### %s" % title, "", tests + " Shown by the share of right answers only, most right first; it feeds no time and no cost rank. The answer "
           "must be bare JSON: \"Wrong: not JSON\" counts the answers that were not, apart from the answers whose JSON held a wrong value or had "
           "the wrong shape, so that a miss of form is not read as a wrong value.", "", "| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
    for c in analyze.by_share(cell_map, model, label):
        if not c["attempts"]:
            out.append(_unmeasured(c, tags, len(head)))
            continue
        out.append("| " + " | ".join(_start(c, tags) + [str(c["slots"]), "%d of %d" % (c["right"], c["judged"]) if c["judged"] else "-", _pct(analyze.interval(c, "correct")),
                                                         str(c["not_json"]), str(c["wrong"] - c["not_json"]),
                                                         "%d of %d%s" % (c["answered"], c["attempts"], "; %d set aside" % c["not_measured"] if c["not_measured"] else "")]) + " |")
    return out + [""]


def _resolution(tables):
    """How close the shortest times to the first token lie: per table, the gap between the shortest and the longest
    inside the quarter of its endpoints with the shortest times (equal values share the better place; only endpoints
    that are held back from a rank by nothing but the measure being shown-only are counted), at the median over the
    tables where that quarter holds more than one endpoint and per workload, as text; nothing when there is no such table."""
    gaps = {}
    for (_, label, name), table in tables.items():
        if name != "first_token":
            continue
        values = sorted(r["value"] for r in table if r["why"] == "one measuring place")
        inside = [v for v in values if (sum(1 for other in values if other < v) + 1) * 4 <= len(values)]
        if len(inside) > 1:
            gaps.setdefault(label, []).append(max(inside) - min(inside))
    every = [g for label in gaps for g in gaps[label]]
    if not every:
        return ""
    return "is %.2f s at the median over the %s where that quarter holds more than one endpoint; by workload: %s" % (
        analyze._median(every), _many(len(every), "table", "tables"), "; ".join(
            "%s %.2f s (%s)" % (title, analyze._median(gaps[label]), _s(len(gaps[label]), "table")) for label, title in LABELS if label in gaps))


def limits(rows, cell_map, tables, used, tags, named, minimum):
    """What these tables cannot show, with every figure counted from the rows."""
    stated = sorted({(m.get("vantage") or {}).get("stated") for m in used if (m.get("vantage") or {}).get("stated")})
    gaps = _resolution(tables)
    titles = dict(LABELS + tuple((label, title) for label, title, _ in SHARES))
    right, each = [], []
    for label, title in titles.items():
        mine = [c for (_, _, l), c in cell_map.items() if l == label and c["attempts"]]
        graded = [c for c in mine if c["judged"]]
        attempts, wrong = sum(c["judged"] for c in graded), sum(c["wrong"] for c in graded)
        if mine:
            each.append("%s %g" % (title, analyze._median([slot[0] for c in mine for slot in c["counts"]])))
        if attempts:
            form = "; of its %s %d were not JSON" % (_s(wrong, "wrong answer"), sum(c["not_json"] for c in graded)) if wrong and label in analyze.BY_SHARE else ""
            right.append("%s %d of %d (%d%%%s)" % (title, sum(c["right"] for c in graded), attempts, round(100 * sum(c["right"] for c in graded) / attempts), form))
    seen = {}
    for r in rows:
        seen.setdefault((r["model"], r["tag"]), []).append("no label" if r.get("variant") in (None, "", "unknown") else str(r["variant"]))

    def tally(keep):
        """(endpoints, how many of them carry each variant label), each endpoint under the label most of its rows carry."""
        counts = {}
        for (_, tag), labels in seen.items():
            if keep(tag):
                _tally(counts, analyze._commonest(labels))
        return sum(counts.values()), ", ".join("%s %d" % kv for kv in sorted(counts.items(), key=lambda kv: (kv[0] == "no label", kv[0])))
    if named:
        ours, rest = tally(lambda tag: standing.owned(tag, tags)), tally(lambda tag: not standing.owned(tag, tags))
        carried = "the operator's %s: %s; the %d other endpoints: %s" % (_s(ours[0], "endpoint"), ours[1] or "none", rest[0], rest[1] or "none")
    else:
        carried = "all %d endpoints (the operator is not stated): %s" % tally(lambda tag: True)
    return [
        "- Measured from: %s (as the manifests state it). One vantage point, one paying account and one account tier. Another place, or an "
        "account with other limits, can see other numbers." % ("; ".join(stated) if stated else "not stated"),
        "- First token: shown, never ranked. There is one measuring place, the operator chose it, and from one place most of this time is the "
        "distance to an endpoint's servers. %s. Gaps below about %s second are within what that distance alone produces, so they are not a "
        "difference between providers." % (
            "The gap between the shortest and the longest time inside the quarter of a table's endpoints with the shortest times " + gaps if gaps else
            "No table has enough endpoints for that quarter to hold more than one, so how close the shortest times lie cannot be given", NEAR),
        "- Every request runs the model at the endpoint's own defaults, as a new customer gets them. An endpoint that thinks longer by default "
        "takes longer to its first answer; the thinking column shows how much each one thought.",
        "- Attempts with the right answer, by graded workload: %s. Where nearly all are right, a workload cannot show a difference in the quality "
        "of the answers. Endpoints of one model can run different variants of it (the Variant column); a variant that is quicker or costs less "
        "may answer harder questions worse, and a workload on which nearly all are right would not show it." % ("; ".join(right) if right else "none graded"),
        "- Variant labels, as the router gives them: %s. Where at least three providers carry one variant label, each rank is also given among "
        "the endpoints with that label; a smaller group gets no rank of its own." % carried,
        "- A slot is a few requests per endpoint in one hour (at the median per endpoint and slot: %s), and they share that hour's load: the slot "
        "is the unit. Ranks are given only from %s on, and a 95%% interval, from resampling slots, only from %d slots on; a difference inside "
        "the intervals is not a difference." % ("; ".join(each) or "none", _s(minimum, "slot"), analyze.MIN_SLOTS),
        "- A value is the middle one of the slots' values, and between two middle values the worse one stands, so one slot more or less can move it.",
        "- Where several endpoints of one provider share a tier and every price, a reply cannot show which of them served it. They are named "
        "under Checks; for them the pin is the only evidence.",
    ]


def _guide(minimum):
    return [
        "Every row is one endpoint as the router lists it. \"Variant\" and \"Tier\" are the router's own labels, copied as they are.",
        "The unit is the slot: the requests of one slot share that hour's load, so they are one observation. A value is the median over its "
        "counted slots of one value per slot; a slot's value is the median over its attempts, with a failed attempt and a wrong answer counted "
        "as the worst result. Between two middle values the worse one stands, in a slot and across slots. The cost per good answer is, per "
        "slot, every charge of the slot over its good answers. \"none\" means the endpoint failed too often to have a value: its middle slot is "
        "a failure. \"not timed\" means it answered, but its replies could not be timed. \"unknown\" is a cost that rests on a charge nobody "
        "reported.",
        "\"Slots\" is the number of counted slots in which the endpoint has attempts. \"Answered\" counts the attempts that came back complete, "
        "over all attempts, and beside it how many requests were set aside as saying nothing about the endpoint. \"Correct\" counts the attempts "
        "whose answer was right, over every attempt but an answer that carries no verdict (a row saved before its workload was graded); a failed "
        "attempt is one that was not right. Every 95%% interval comes from resampling the counted slots, and none is given for an "
        "endpoint with fewer than %d: no interval stands beside a handful of requests. An interval of 100%% to 100%% says only that no counted "
        "slot held a failure. \"Cached share\" is the median share of the prompt tokens that the answered attempts reported as read from a "
        "cache. \"Thinking, characters\" is the median number of characters of thinking in the good answers. A cost marked \"(est.)\" rests on "
        "a charge nobody reported, worked out from the listed price; it is shown and not ranked." % analyze.MIN_SLOTS,
        "An endpoint is ranked on a measure only when it has attempts in at least %s, at least %d%% of its attempts were good answers, and "
        "it has a value; otherwise its value is shown, where it has one, with the reason beside it or under the table. The time to the first "
        "token is shown and never ranked (see Limits). Speed is every character of the reply, thinking and answer alike, over the whole "
        "time of the request. The rate after the first piece is shown and never ranked: an endpoint that holds a reply back and then sends "
        "it in a burst scores high on it while its customer waited longer. Ranks are per measure "
        "and equal values share a rank. \"=\" marks a rank whose 95%% interval overlaps the first place's; \"?\" means that cannot be said, "
        "for want of an interval or because the first place failed too often. In brackets, where at least three providers carry the same "
        "variant label: the rank among the endpoints with that label." % (_s(minimum, "slot"), round(100 * analyze.MIN_GOOD)),
        "Each slot's requests and order come from a salt nobody could know before the slot's hour: the randomness of a public beacon round, "
        "named with the slot below. The same randomness decides whether an hour is a slot at all.",
    ]


def _who(names, tags, silent, by_hand):
    """The line that says who ran the benchmark and how its endpoints are marked."""
    marks = ", ".join("`%s`" % t for t in tags)
    if names:
        lacking = ""
        if silent:
            lacking = " The manifest%s of %s name%s no operator; its endpoints are marked as the other manifests state." % (
                "" if len(silent) == 1 else "s", ", ".join("`%s`" % slot for slot in silent), "s" if len(silent) == 1 else "")
        return "Operator: %s. Its endpoints are those whose router tag is or starts with %s; each is marked \"%s\" wherever this report names it.%s" % (
            "; ".join(names), marks, MARK.strip(), lacking)
    if by_hand:
        return ("Operator: not stated in the manifests. By a tag given by hand, the endpoints whose router tag is or starts with %s are taken to be "
                "the operator's; each is marked \"%s\" wherever this report names it." % (marks, MARK.strip()))
    return "Operator: not stated in the manifests, so the operator's endpoints cannot be told from the others and are not marked."


def _frozen(protocol):
    """Whether the scoring rules and the analysis code in force are the ones the protocol froze, as a sentence."""
    rules, code = protocol.get("scoring"), protocol.get("analysis_code")
    if rules is None and code is None:
        return ("The protocol froze no scoring rules and no analysis code, so nothing shows that the rules behind these tables were fixed "
                "before the results were in.")
    here, said = analyze.scoring(), []
    differ = sorted(k for k in set(here) | set(rules or {}) if here.get(k) != (rules or {}).get(k))
    if differ:
        said.append("The scoring rules this report was made with are not the ones the protocol froze (they differ in: %s)." % ", ".join(differ))
    if code != analysis_sha():
        said.append("The analysis code is not the one the protocol froze (%s)." % _sha(code))
    return " ".join(said) or "The scoring rules and the analysis code are the ones the protocol froze."


def _measured(used, prints, protocol):
    """The line that says which code, protocol and protocol document measured the slots, and which made this report."""
    text = "measuring code %s, protocol %s, protocol document %s"
    here = text % tuple(_sha(v) for _, _, v in prints)
    made = sorted({tuple(m.get(key) for _, key, _ in prints) for m in used}, key=str)
    cuts = sorted({_cut(m, protocol) for m in used} - {None})
    if all(not _other(m, prints, protocol) for m in used) and cuts:
        said = "Measured by %s: the files this report was made from, with the protocol (%s here) cut to its first %s, as a pilot may be run." % (
            "; ".join(text % tuple(_sha(v) for v in k) for k in made), _sha(prints[1][2]),
            " or ".join("model" if n == 1 else "%d models" % n for n in cuts))
    elif all(not _other(m, prints, protocol) for m in used):
        said = "Measured by %s: the files this report was made from, as for every counted slot." % here
    else:
        said = "Measured by %s. The files this report was made from are %s: not the same files, which only a pilot report accepts." % (
            "; ".join(text % tuple(_sha(v) for v in k) for k in made), here)
    return said + " These tables were made from the saved rows by analysis code %s, and anyone can make them again. %s" % (
        _sha(analysis_sha()), _frozen(protocol))


def _title(pilot, named, by_hand, minimum, others, include_void, flags):
    """The title: everything a reader must know before reading a number is in it."""
    notes = []
    if pilot:
        notes.append(" (pilot: a trial, not part of any published result)")
        notes += [" (operator not stated)"] if not named and not by_hand else []
        notes += [" (operator's endpoints marked by a tag given by hand, not by the manifests)"] if by_hand else []
        notes += [" (ranked from %s on; a published report needs %d)" % (_s(minimum, "slot"), analyze.MIN_SLOTS)] if minimum != analyze.MIN_SLOTS else []
        notes += [" (includes slots measured by other code, protocol or document than the files this report was made from)"] if others else []
    notes += [" (includes void slots: for diagnosis only)"] if include_void else []
    return "# Results%s" % "".join(notes + flags)


def _variants(model, cell_map):
    """Right answers pooled by variant label, for one model: one row per label in the order of the labels, one column per
    graded item that has an attempt; nothing when the model has no graded attempt."""
    pooled = analyze.by_variant(cell_map, model)
    titles = [(label, title) for label, title in LABELS + tuple((l, t) for l, t, _ in SHARES) if any(label in g["items"] for g in pooled.values())]
    if not titles:
        return []
    head = ["Variant", "Endpoints"] + [title for _, title in titles]
    out = ["### Right answers by variant label", "",
           "Every graded item, pooled over the endpoints that carry one variant label as the router gives it (\"none given\" where it gives "
           "none): right answers over the attempts that count, a failed attempt being not right. It is here so that what a variant costs in right "
           "answers can be read off one line; no rank is given, and the rows are in the order of the labels.",
           "", "| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
    for variant in sorted(pooled, key=lambda v: (v is None, v or "")):
        got = pooled[variant]
        out.append("| " + " | ".join([variant or "none given", str(got["endpoints"])] + [
            "%d of %d" % got["items"][label] if label in got["items"] else "-" for label, _ in titles]) + " |")
    return out + [""]


def _models(rows, cell_map, tables, used, protocol, minimum, tags):
    """One section per model of the protocol that has rows: its endpoint table, then one table per workload."""
    out, not_run = [], [dict(n, slot=m["slot"]) for m in used for n in m.get("not_run") or []]
    for entry in protocol["models"]:
        model = entry["id"]
        if not any(k[0] == model for k in cell_map):
            continue
        out += ["## %s" % model, ""] + _endpoints(model, [r for r in rows if r["model"] == model], used, tags)
        for label, title in LABELS:
            if any(m == model and l == label for m, _, l in cell_map):
                out += _table(model, label, title, cell_map, tables, minimum, tags)
        for label, title, tests in SHARES:
            if any(m == model and l == label for m, _, l in cell_map):
                out += _share_table(model, label, title, tests, cell_map, tags)
        out += _variants(model, cell_map)
        missing = sorted({(n["tag"], n["workload"], n["why"]) for n in not_run if n["model"] == model})
        if missing:
            out += ["Not run: " + "; ".join("%s %s (%s)" % (_tag(tag, tags), workload, why) for tag, workload, why in missing), ""]
    return out


def _absent(protocol, cell_map):
    """The models of the protocol that have no counted rows, said at the top: no table shows them, so nothing else would."""
    models = [entry["id"] for entry in protocol.get("models") or []]
    absent = [m for m in models if not any(k[0] == m for k in cell_map)]
    if not absent:
        return []
    have = len(models) - len(absent)
    return ["Models: %d of the protocol's %d %s counted rows; none for %s." % (have, len(models), "has" if have == 1 else "have",
                                                                             ", ".join("`%s`" % m for m in absent))]


def _untabled(rows, protocol):
    """Rows no table shows, named so that none is dropped without a word: a label this report has no table for, a
    model the protocol given to this report does not list."""
    known = {label for label, _ in LABELS} | {label for label, _, _ in SHARES}
    listed, labels, models = {entry["id"] for entry in protocol["models"]}, {}, {}
    for r in rows:
        if r["label"] not in known:
            _tally(labels, r["label"])
        if r["model"] not in listed:
            _tally(models, r["model"])
    out = []
    if labels:
        out += ["Rows with a label this report has no table for: %s." % ", ".join("%s (%s)" % (l, _s(n, "row")) for l, n in sorted(labels.items())), ""]
    if models:
        out += ["Rows of a model the protocol does not list, shown in no table: %s." % ", ".join("%s (%s)" % (m, _s(n, "row")) for m, n in sorted(models.items())), ""]
    return out


def _providers(cell_map, tables, weights, tags):
    """The counts the operator gets, for every provider: one row each, in the order of the providers' names."""
    head = ["Provider", "Endpoints", "Models", "Answered", "Right"]
    for _, title in standing.MEASURES:
        head += [title, title + ", by tokens"]
    out = ["The counts above, for every provider: one row each, in the order of the providers' names and of no measure. Under a measure: its "
           "cells in the top quarter / in the top half / ranked. \"By tokens\" is the share of its ranked cells that stand in the top half when "
           "each cell counts with its model's tokens over the ranking window, so that a place on a model few use does not weigh what a place on "
           "the most used one does.", ""]
    if not weights:
        out += ["The protocol records no tokens for the models, so no share by tokens is given.", ""]
    out += ["| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
    for p in standing.providers(cell_map, tables, weights):
        mark = MARK if any(standing.owned(t, tags) for t in p["tags"]) else ""
        cells = [p["provider"] + mark, str(p["endpoints"]), str(p["models"]), "%d of %d" % (p["answered"], p["attempts"]),
                 "%d of %d" % (p["right"], p["graded"]) if p["graded"] else "-"]
        for _, got in p["measures"]:
            cells += ["%d / %d / %d" % (got["top_quarter"], got["top_half"], got["ranked"]) if got["cells"] else "-",
                      "-" if got.get("by_tokens") is None else "%d%%" % round(100 * got["by_tokens"])]
        out.append("| " + " | ".join(cells) + " |")
    return out


def markdown(rows, manifests, protocol, include_void=False, now=None, hours=None, verified=None, minimum=None, other_fingerprints=False,
             operator_tags=None, beacon=None):
    """The whole report for the rows of one or more slots. `hours` is the hours log; `verified` maps each slot to what
    `verify.slot` answered for its folder. `minimum`, `other_fingerprints` and `operator_tags` are for a report of
    pilots only, and each is said in the title. Raises `Refused` instead of building a report that would count a slot
    that is not a pilot without saying who the operator is."""
    counted, void, slot_lines, flags = slots(manifests, protocol, now, rows, hours, verified, other_fingerprints, beacon)
    used = sorted(counted + (void if include_void else []), key=lambda m: m["slot"])
    pilot = all(m.get("pilot") for m in (used or manifests))
    if not pilot and (operator_tags or minimum not in (None, analyze.MIN_SLOTS)):
        raise Refused("a tag given by hand for the operator, and a rank from fewer than %d slots, are for a pilot report only" % analyze.MIN_SLOTS)
    names, tags, silent = standing.operator(used, operator_tags or ())
    quiet = [m["slot"] for m in counted if m["slot"] in silent]
    if quiet and not pilot:
        raise Refused("%s no operator: a report must say whose endpoints are among those measured" % (
            ", ".join("`%s`" % s for s in quiet) + (" names" if len(quiet) == 1 else " name")))
    minimum = analyze.MIN_SLOTS if minimum is None else minimum
    keep, prints = {m["slot"] for m in used}, _prints(protocol)
    every, rows = rows, [r for r in rows if r.get("slot") in keep]
    cell_map = analyze.cells(rows)
    tables = analyze.rankings(cell_map, minimum)
    stated = sorted({(m.get("vantage") or {}).get("stated") for m in used if (m.get("vantage") or {}).get("stated")})
    out = [_title(pilot and bool(manifests), bool(names), bool(operator_tags), minimum, any(_other(m, prints, protocol) for m in used), include_void, flags), "",
           "%d attempts in %s, $%.2f charged. %s" % (sum(1 for r in rows if r["outcome"] not in analyze.NOT_MEASURED), _s(len(used), "counted slot"),
                                                     math.fsum(m.get("charged_usd") or 0 for m in used), protocol.get("source") or ""),
           "", _who(names, tags, silent, bool(operator_tags)), _measured(used, prints, protocol),
           "Measured from: %s." % ("; ".join(stated) if stated else "not stated")] + _absent(protocol, cell_map) + [
               "", "## Where the operator's endpoints stand", ""]
    weights = {m["id"]: m["tokens"] for m in protocol.get("models") or [] if m.get("tokens")} or None
    out += standing.lines(standing.count(cell_map, tags, tables, weights), minimum) if tags else ["The operator is not stated, so nothing can be counted for it."]
    out += ["", "## Where every provider stands", ""] + _providers(cell_map, tables, weights, tags)
    out += ["", "## How to read the tables", ""] + _guide(minimum)
    out += ["", "## Slots", ""] + slot_lines + ["", "## Checks", ""] + checks(rows, used, every, tags)
    out += ["", "## Limits", ""] + limits(rows, cell_map, tables, used, tags, bool(names or operator_tags), minimum) + [""]
    out += _models(rows, cell_map, tables, used, protocol, minimum, tags) + _untabled(rows, protocol)
    return "\n".join(out) + "\n"


folders = verify.folders


def load(slot_folders):
    rows, manifests = [], []
    for folder in slot_folders:
        name = os.path.basename(os.path.normpath(folder))
        try:
            with open(os.path.join(folder, "manifest.json")) as f:
                manifests.append(dict({"slot": name}, **json.load(f)))
        except (OSError, ValueError, TypeError):
            manifests.append({"slot": name, "state": "unknown", "void": ["no manifest: the slot's run left no record of how it ended"]})
        manifests[-1].pop("unreadable_rows", None)      # counted here, never taken from the file
        try:
            with open(os.path.join(folder, "rows.jsonl")) as f:
                for line in f:
                    if line.strip():
                        try:
                            row = json.loads(line)
                        except ValueError:      # a line cut short when the run died, or changed afterwards
                            row = None
                        if isinstance(row, dict):
                            rows.append(row)
                        else:                   # no row, cut short or good JSON that is no object: said in the report, and the slot is left out
                            manifests[-1]["unreadable_rows"] = manifests[-1].get("unreadable_rows", 0) + 1
        except OSError:
            pass
    return rows, manifests


def read(slot_folders, protocol, data=None, get=None):
    """(rows, manifests, the hours log, what `verify` answers for each slot) for slot folders. The hours log is looked
    for in `data`, or beside the first folder. With `get`, a function that fetches a URL as JSON, `verify` also asks
    the beacon about each slot's round."""
    rows, manifests = load(slot_folders)
    log = verify.read_hours(data or slot_folders[0]) if data or slot_folders else None
    return rows, manifests, log, {m["slot"]: verify.slot(folder, protocol, log, get=get) for folder, m in zip(slot_folders, manifests)}


def main(argv=None, now=None, get=None):
    """Writes the report of a data folder. `now` is the hour the report is made in (the clock's, unless a test gives one).
    `get` fetches a URL as JSON (the runner's own, unless a test gives a stand-in); it is used only with `--beacon`."""
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    p = argparse.ArgumentParser(prog="provbench.report")
    p.add_argument("--protocol", default=os.path.join(here, "protocol.json"))
    p.add_argument("--data", default=os.path.join(here, "data", "slots"), help="a folder of slot folders, or one slot folder")
    p.add_argument("--out", required=True)
    p.add_argument("--minimum", type=int, default=None, help="pilots only: rank an endpoint from this many slots on")
    p.add_argument("--other-fingerprints", action="store_true",
                   help="pilots only: count pilot slots measured by other code, protocol or document than the files here")
    p.add_argument("--operator-tag", action="append", default=[], help="pilots only: a router tag of the operator, when the manifests name none")
    p.add_argument("--beacon", action="store_true",
                   help="ask the randomness beacon for the round of each slot and of each line of the hours log (needs the network); "
                        "without it the title of a report of results says the beacon was not asked")
    a = p.parse_args(argv)
    with open(a.protocol) as f:
        protocol = json.load(f)
    get = (get or run._get) if a.beacon else None
    rows, manifests, log, verified = read(folders(a.data), protocol, a.data, get)
    beacon = asked(log, protocol, get) if a.beacon else None
    stem, ending = os.path.splitext(a.out)
    try:
        texts = [markdown(rows, manifests, protocol, include_void=whole, now=now, hours=log, verified=verified, minimum=a.minimum,
                          other_fingerprints=a.other_fingerprints, operator_tags=a.operator_tag, beacon=beacon) for whole in (False, True)]
    except Refused as e:
        print("refused: %s" % e, file=sys.stderr)
        return 2
    for path, text, whole in ((a.out, texts[0], False), (stem + "-with-void" + ending, texts[1], True)):   # the second copy shows what leaving the void slots out changed
        with open(path, "w") as f:
            f.write(text)
        print("%s: %s, %d rows%s" % (path, _s(len(manifests), "slot"), len(rows), ", void slots included" if whole else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
