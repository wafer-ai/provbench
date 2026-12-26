"""Checks a reader can run on the saved files alone, with no key and (but for the last) no network.

For each slot folder: (a) `rows.jsonl` has the digest its manifest states; (b) every row carries the fingerprint of the
request that the salt, the saved listing and this code give for it, belongs to an endpoint of the saved listing with
the labels and prices listed there, and is there once, and every request the salt and the saved listing give has its
row; (c) the salt is the SHA-256 of the saved beacon signature, and
its round is the round of the slot's own hour; (d) the hour was due by the public draw, and the hours log says the
same; (f) the time the router's own clock stamped into each reply's id lies inside that request's span, and inside
the slot's hour; (g) the line the runner added to the hours log when the slot ended states the digests of the manifest
and of the rows as the files are now; (h) the endpoints were started in the one order the salt draws, the endpoints the
slot did not reach are the last of that order, their rows are stamped after the moment the protocol's own numbers
give, every worker of the pool was on another endpoint at that moment, and no endpoint of the order is without rows;
(i) the manifest's counts of its rows, of each outcome and of what was charged are what the rows give; (j) the
slot is void for the reasons the runner's own rule gives for these rows, no more and no fewer; (k) each row's outcome,
verdict and label are what the runner's rules and the grader give for the status, reply and error text the same row
saved; (l) the manifest states the fingerprint of the protocol the checks are given; (m) the router's listings saved with the
slot have the digests the manifest states; (n) the earliest row is stamped within the seconds a slot has to start in,
and the manifest's times for its start are that row's; (o) no request of an endpoint was sent before the one before it
had ended, and no more endpoints were in progress at once than the pool has workers. With `--beacon`, (e) the beacon is
asked for the round and its signature is compared with the saved one, for
every slot and for every draw in the hours log: a made-up signature passes (a) to (d), and could call any hour "not
due", so only (e) shows that the hours which became slots are the ones the beacon drew. With `--beacon`, an hour whose
draw the runner could not fetch is also looked up: the beacon's rounds stay public, so anyone can see afterwards whether
that hour was a slot that was never run.

Each check answers "ok", "failed: ..." or says in words that it could not be made ("no digest", "not checked: ...").
Nothing that could not be checked is ever called ok. The report leaves out of its tables every slot that these checks
do not let through, and lists it with the reason.

    python3 -m provbench.verify <data folder> [--protocol protocol.json] [--beacon]
"""
import argparse
import calendar
import hashlib
import json
import math
import os
import re
import sys
import time

from . import client, run, universe, workloads

CHECKS = ("rows", "requests", "salt", "draw", "closing", "reach", "counts", "void", "grades", "protocol", "listings", "start", "pool")
ADVISORY = ("ids",)   # a check that keeps a slot out when it fails, and not when it could not be made: the form of the ids is the router's to change
ROUTER_ID = re.compile(r"^gen-(\d{9,11})-")   # the router's id for a reply: its own clock in whole seconds since 1970, then letters
ID_SLACK = 30.0       # seconds an id's time may lie before its request was sent or after the longest the request could last: two clocks, whole seconds
NOT_SENT = ("harness_error", "out_of_time", "not_reached")   # rows for which no request was built or sent: they may carry no fingerprint
UNSENT = ("status", "failure", "first_byte", "generation_id", "elapsed")   # what the row of a request that was not sent leaves empty
LISTED = ("provider", "variant", "tier", "price")
CHARGE_PLACES = 6     # the manifest states what a slot was charged to this many places of a dollar
CLOCK_SLACK = 2.0     # seconds a row's stamp may lie before the moment it is held against: the stamp is the wall clock's, the rule the running clock's
START_SLACK = 5.0     # seconds between an endpoint's turn coming and its first row being stamped: nothing is sent or waited for in between


def salt_of(signature):
    """The salt a beacon signature gives: the SHA-256 of the signature's bytes, which the beacon publishes as the
    round's randomness. None when the signature is not hexadecimal text."""
    try:
        return hashlib.sha256(bytes.fromhex(signature)).hexdigest()
    except (TypeError, ValueError):
        return None


def drawn(salt):
    """The number an hour's salt draws. The hour is a slot when the number divides by the protocol's `draw_of`."""
    return int(hashlib.sha256(("due|" + salt).encode()).hexdigest()[:8], 16)


def request_sha(turn, model, mark):
    """The fingerprint saved with a row: the request body without its routing instruction, with the endpoint's own
    reference `mark` replaced by zeros, so that it is the same for every endpoint of a model. It is worked out here
    exactly as `run` does when it sends the request; a test fails if the two ever differ."""
    plain = {k: v for k, v in workloads.body(turn, model, None).items() if k != "provider"}
    return hashlib.sha256(json.dumps(plain, sort_keys=True).replace(mark, "0" * 16).encode()).hexdigest()


def _round(hour):
    try:
        return run.beacon_round(hour)
    except (TypeError, ValueError):
        return None


def rows_check(manifest, raw):
    """(a) `raw`, the bytes of the slot's rows file, has the digest the manifest states."""
    stated = manifest.get("rows_sha256")
    if not stated:
        return "no digest: the manifest states none, so nothing shows the rows are the ones the slot wrote"
    if raw is None:
        return "failed: the folder holds no rows file"
    have = hashlib.sha256(raw).hexdigest()
    return "ok" if have == stated else "failed: rows.jsonl has the digest %s and the manifest states %s" % (have[:12], str(stated)[:12])


def _models(manifest, protocol):
    """The models a slot covers: every model of the protocol. A pilot may be run on the first few of them only, so for a
    pilot they are the models its own manifest names."""
    stated = manifest.get("order")
    if manifest.get("pilot") and isinstance(stated, dict):
        return sorted(stated)
    return [entry.get("id") for entry in protocol.get("models") or [] if isinstance(entry, dict)]


def turns(manifest, listings, protocol):
    """Every request a slot was to send, rebuilt from its salt, the saved listings and this code, as
    {(model, tag, workload, repeat, turn): (the turn as the workload builds it, the request's fingerprint)}: every
    endpoint of every saved listing gets every turn of every workload it offers. Raises ValueError, saying why, when
    the plan cannot be rebuilt."""
    slot, salt = manifest.get("slot"), (manifest.get("salt") or {}).get("value")
    if not isinstance(salt, str):
        raise ValueError("the manifest states no salt to rebuild the requests from")
    models = _models(manifest, protocol)
    lacking = [str(model) for model in models if model not in listings]
    if lacking:
        raise ValueError("the folder holds no listing that can be read for %s, so its requests cannot be rebuilt" % ", ".join(lacking))
    out = {}
    for model in models:
        try:
            listed = universe.endpoints(listings[model])
        except (AttributeError, KeyError, TypeError, ValueError):
            raise ValueError("the saved listing of %s cannot be read, so its requests cannot be rebuilt" % model)
        for entry in listed:
            for name in workloads.NAMES:
                if not universe.supports(entry, workloads.needs(name)):
                    continue
                for repeat in range(workloads.REPEATS[name]):
                    mark = workloads.nonce(slot, entry["tag"], name, repeat, model=model, salt=salt)
                    for i, turn in enumerate(workloads.build(name, repeat, slot, entry["tag"], model=model, salt=salt)):
                        out[(model, entry["tag"], name, repeat, i)] = (turn, request_sha(turn, model, mark))
    return out


def planned(manifest, listings, protocol):
    """The requests `turns` gives, as {(model, tag, workload, repeat, turn): the request's fingerprint}."""
    return {key: sha for key, (_, sha) in turns(manifest, listings, protocol).items()}


def _stopped(manifest):
    """Why a slot did not get to every one of its requests, by its manifest, or None: it did not finish, or its spending
    limit or the router's refusal of the paying account stopped it. Such a slot is void (see `run.voids`)."""
    if manifest.get("state") != "complete":
        return "did not finish"
    if manifest.get("stopped") in (run.SPENT, run.REFUSED_US):
        return "was stopped (%s)" % manifest["stopped"]
    return None


def requests_check(manifest, rows, listings, protocol, plan=None):
    """(b) The rows are the requests this code builds from the slot's salt for the endpoints of the saved listings, no
    more and no fewer. Every row carries the fingerprint of its request, belongs to an endpoint of the saved listing
    with the labels and prices listed there, and is there once; and every planned request has its row, so a row that
    was taken out afterwards is missed whatever the manifest was made to say. Only a slot whose manifest says it did
    not finish or was stopped may lack rows: that slot is void, and what it lacks is said. `listings` maps a model to
    the router's listing saved with the slot, and `plan` is what `planned` gave, when it was already asked."""
    if manifest.get("code_sha") != run.code_sha():
        return "not checked: the slot was measured by other code (%s) than the code here (%s), which cannot rebuild its requests" % (
            str(manifest.get("code_sha"))[:12], run.code_sha()[:12])
    try:
        plan = planned(manifest, listings, protocol) if plan is None else plan
    except ValueError as e:
        return "failed: %s" % e
    listed = {model: {e["tag"]: e for e in universe.endpoints(listing)} for model, listing in listings.items()}
    wrong, unlisted, relabelled, twice, unplanned, seen = 0, 0, 0, 0, 0, set()
    for row in rows:
        try:
            key = (row["model"], row["tag"], row["workload"], row["repeat"], row["turn"])
            entry = listed.get(row["model"], {}).get(row["tag"])
            if entry is None:
                unlisted += 1
            elif any(row.get(name) != entry[name] for name in LISTED):
                relabelled += 1
            if key in seen:
                twice += 1
            seen.add(key)
            if key not in plan:
                unplanned += entry is not None
            elif not (row.get("request_sha") is None and row.get("outcome") in NOT_SENT):
                wrong += plan[key] != row.get("request_sha")
        except (KeyError, TypeError):
            wrong += 1
    missing, why = sum(1 for key in plan if key not in seen), _stopped(manifest)
    stated = manifest.get("planned_requests")
    said = [text for n, text in ((wrong, _s(wrong, "row does", "rows do") + " not carry the fingerprint of the request the salt gives"),
                                 (unlisted, _s(unlisted, "row is", "rows are") + " for an endpoint that is not in the saved listing"),
                                 (relabelled, _s(relabelled, "row carries", "rows carry") + " another provider, variant, tier or price than the saved listing"),
                                 (twice, _s(twice, "row repeats", "rows repeat") + " a request that is already there"),
                                 (unplanned, _s(unplanned, "row is", "rows are") + " of a request the plan does not have")) if n]
    if missing and not why:
        said.append("none of the %d planned requests has a row" % len(plan) if missing == len(plan) else
                    _s(missing, "planned request has", "planned requests have") + " no row")
    if stated is not None and stated != len(plan):
        said.append("the manifest states %s planned requests and the salt and the saved listings give %d" % (stated, len(plan)))
    if said:
        return "failed: " + "; ".join(said)
    if not plan:
        return "not checked: the salt and the saved listings give no request at all, so there is nothing to hold the rows against"
    if not rows:
        return "not checked: the slot %s and holds no row, so there is no request to rebuild" % why
    return "ok: %d of %d requests rebuilt%s" % (len(plan) - missing, len(plan),
                                                "; the slot %s, and the other %d are requests it did not get to" % (why, missing) if missing else "")


def _whole(plan, rows):
    """Whether every planned request has a row; None when the plan could not be rebuilt."""
    if plan is None:
        return None
    have = set()
    for row in rows:
        try:
            have.add((row["model"], row["tag"], row["workload"], row["repeat"], row["turn"]))
        except (KeyError, TypeError):
            pass
    return all(key in have for key in plan)


def _usd(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def counts_check(manifest, rows):
    """(i) What the manifest states of its rows is what the rows give: how many there are, how many of each outcome, and
    what they were charged in all, to the places the manifest keeps. The report prints these from the manifest, and the
    rule that makes a slot void reads them, so they are counted again here. The charges are added exactly, so that
    every Python gives the same sum."""
    if manifest.get("state") == "running":
        return ("not checked: the manifest says the slot was still running: it was written before the first request and never again, so it does not "
                "state what the rows hold")
    lacking = [name for name in ("requests", "outcomes", "charged_usd") if manifest.get(name) is None]
    if lacking or not isinstance(manifest["outcomes"], dict) or not _usd(manifest["charged_usd"]):
        return "not checked: the manifest does not state its %s" % (" or its ".join(lacking) or "outcomes and its charge as a count and a number")
    have = {}
    for row in rows:
        have[str(row.get("outcome"))] = have.get(str(row.get("outcome")), 0) + 1
    said = []
    if manifest["requests"] != len(rows) or isinstance(manifest["requests"], bool):
        said.append("the manifest states %s requests and the folder holds %d rows" % (manifest["requests"], len(rows)))
    stated = {str(name): n for name, n in manifest["outcomes"].items() if n != 0 or isinstance(n, bool)}
    said += ["the manifest counts %s `%s` and the rows have %d" % (stated.get(name, 0), name, have.get(name, 0))
             for name in sorted(set(stated) | set(have)) if stated.get(name) != have.get(name) or isinstance(stated.get(name), bool)]
    charged = math.fsum(row["charged_usd"] for row in rows if _usd(row.get("charged_usd")))
    if not abs(manifest["charged_usd"] - charged) <= 10.0 ** -CHARGE_PLACES:
        said.append("the manifest states $%.*f charged and the rows' charges add up to $%.*f" % (CHARGE_PLACES, manifest["charged_usd"], CHARGE_PLACES, charged))
    if said:
        return "failed: " + "; ".join(said)
    return "ok: the manifest's %d requests, its count of each outcome and the $%.*f it states as charged are what the rows give" % (
        len(rows), CHARGE_PLACES, manifest["charged_usd"])


def _stamp(seconds):
    """Seconds since 1970 as a time written the way the rows and the manifest write one."""
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(int(seconds))) + ".%03dZ" % int(round((seconds - int(seconds)) * 1000) % 1000)


def _ended(row):
    """When a row's request ended, as seconds since 1970: when it was sent and the seconds it took. None when the row
    states no time that can be read. A request that was never sent took no time."""
    sent, took = run._seconds(row.get("started_utc")), row.get("elapsed")
    return None if sent is None else sent + (took if _usd(took) and 0 <= took < float("inf") else 0.0)


def void_check(manifest, rows, whole=None):
    """(j) Whether a slot is void is not left to its manifest's word. The runner's own rule (`run.voids`) is applied
    again to what the rows give: how often each outcome occurs, the moments at which requests to several providers
    broke at once (`run.transport_bursts`), the providers whose replies could not be read, and when the last request
    ended. The reasons the manifest lists, and the moments it states, must be the ones that gives. Two reasons cannot
    be worked out from rows and are taken from the manifest: that the slot did not finish, and that its spending limit
    stopped it. Neither is taken when every planned request has its row (`whole`): then nothing was left undone, and a
    slot cannot have been taken out of the result by one word in its manifest. The answer says which reasons were
    recounted and which were taken."""
    if manifest.get("code_sha") != run.code_sha():
        return "not checked: the slot was measured by other code (%s) than the code here (%s), and the rule that makes a slot void is the code's own" % (
            str(manifest.get("code_sha"))[:12], run.code_sha()[:12])
    listed = manifest.get("void")
    if not isinstance(listed, list):
        return "failed: the manifest does not list the reasons for which the slot is void, or that there are none"
    seen = {}
    for row in rows:
        seen[row.get("outcome")] = seen.get(row.get("outcome"), 0) + 1
    try:
        bursts = run.transport_bursts(rows)
    except (KeyError, TypeError, ValueError, OverflowError):
        return "failed: the times of the rows that failed by a transport error cannot be read"
    stated = manifest.get("transport_bursts") or []
    if stated != bursts:
        return "failed: the manifest states %s at which the measuring machine's own connection broke and the rows give %d" % (
            _s(len(stated), "moment", "moments") if isinstance(stated, list) else "something other than the moments", len(bursts))
    if whole and manifest.get("state") != "complete":
        return "failed: the manifest says the slot did not finish, and every planned request has its row: nothing was left undone"
    if whole and manifest.get("stopped") == run.SPENT:
        return "failed: the manifest says the slot was stopped (%s), and every planned request has its row: nothing was left undone" % run.SPENT
    if manifest.get("stopped") == run.REFUSED_US and not seen.get("account_refused"):
        return "failed: the manifest says %s, and no row is such a refusal" % run.REFUSED_US
    # the slot ended when its last request did, if that was later than the manifest says: a manifest that never said how
    # the slot ended (it was written before the first request) is left as it is
    finished, ends = run._seconds(manifest.get("finished_utc")), [t for t in (_ended(row) for row in rows) if t is not None]
    own = dict(manifest, finished_utc=manifest.get("finished_utc"))
    if ends and (finished is not None or manifest.get("state") == "complete") and (finished is None or max(ends) - CLOCK_SLACK > finished):
        own["finished_utc"] = _stamp(max(ends) - CLOCK_SLACK)
    begins = run._hour(manifest.get("slot"))
    shown = bool(ends) and begins is not None and max(ends) - CLOCK_SLACK - begins >= 3600      # the rows themselves show that the slot ran past its hour
    taken = run.voids(dict(own, outcomes={}, transport_bursts=[], unreadable_providers=[], finished_utc=None if shown else own["finished_utc"]))
    given = run.voids(dict(own, outcomes=seen, transport_bursts=bursts,
                           unreadable_providers=sorted({str(row.get("provider")) for row in rows if row.get("outcome") == "unreadable"})))
    if listed != given:
        return "failed: the manifest states %s for which the slot is void%s and the runner's rule gives %s for these rows%s" % (
            _s(len(listed), "reason", "reasons") if listed else "no reason", " (%s)" % "; ".join(str(w) for w in listed) if listed else "",
            len(given) or "none", " (%s)" % "; ".join(given) if given else "")
    if not given:
        return "ok: the runner's rule finds no reason in the rows for the slot to be void, and the manifest states none"
    recounted = [why for why in given if why not in taken]
    return "ok: the slot is void for the %s its manifest states.%s%s" % (
        _s(len(given), "reason", "reasons"), " Recounted from the rows: %s%s" % ("; ".join(recounted), "." if len(recounted) < len(given) else "") if recounted else "",
        " Taken from the manifest, which the rows cannot show: %s" % "; ".join(why for why in given if why in taken) if len(recounted) < len(given) else "")


def _word(correct):
    """A row's verdict in words."""
    return "right" if correct is True else "wrong" if correct is False else "set aside" if correct is None else "marked %.20r" % (correct,)


def grades_check(manifest, rows, listings, protocol, built=None):
    """(k) What a row says of its own request decides what the report counts: how the request ended (`outcome`), whether
    the answer is right (`correct`), and which table it belongs to (`label`). All three follow from what the same row
    saved, so they are worked out again: the turn is rebuilt from the salt, and the runner's own rules (`run.judge`)
    and the grader are asked what the saved status, failure, reply, error text and clock give, with the endpoint's
    status taken from the listing saved with the slot. A row that says its request was not sent must carry nothing a
    sent request leaves. Two kinds of row cannot be worked out again, and the answer says so in words: a reply the
    measuring code said it could not read (it counts against its endpoint; a reply that grades as right can never be
    called so), and a request set aside for a refusal whose text was too long to be saved whole and names no provider
    (never taken on trust: the check then says it could not be made). `built` is what `turns` gave, when it was
    already asked."""
    if manifest.get("code_sha") != run.code_sha():
        return "not checked: the slot was measured by other code (%s) than the code here (%s), whose grader and whose rules for an outcome are not the slot's" % (
            str(manifest.get("code_sha"))[:12], run.code_sha()[:12])
    try:
        built = turns(manifest, listings, protocol) if built is None else built
    except ValueError as e:
        return "failed: %s" % e
    listed, answered = {}, {}
    for model, listing in listings.items():
        try:
            listed.update({(model, entry["tag"]): entry.get("router_status") for entry in universe.endpoints(listing)})
        except (AttributeError, KeyError, TypeError, ValueError):
            pass
    keys = []
    for row in rows:
        try:
            key = (row["model"], row["tag"], row["workload"], row["repeat"], row["turn"])
            keys.append(key if key in built else None)
        except (KeyError, TypeError):
            keys.append(None)
        if keys[-1] and row.get("outcome") == "answered":
            answered.setdefault(keys[-1][:4], []).append(keys[-1][4])
    sent, idle, unplanned, carried, mislabelled, differ, unread, cut, first = 0, 0, 0, 0, 0, 0, 0, 0, {}
    for row, key in zip(rows, keys):
        if key is None:
            unplanned += 1
            continue
        turn, where = built[key][0], "%s `%s`, %s %s, turn %s" % key
        # a later turn of a session reads what an earlier one wrote: where none was answered, the runner calls it a first turn
        label = "long_context" if turn["label"] == "cached_turn" and not any(i < key[4] for i in answered.get(key[:4], ())) else turn["label"]
        if row.get("label") != label:
            mislabelled += 1
            first.setdefault("label", "%s: `%s` where the request is a `%s`" % (where, row.get("label"), label))
        if row.get("outcome") in NOT_SENT:
            idle += 1
            carried += any(row.get(name) is not None for name in UNSENT) or row.get("correct") is not (False if row["outcome"] == "out_of_time" else None)
            continue
        sent += 1
        body, named = row.get("error_body"), row.get("refused_by")
        named = named if isinstance(named, str) and named else None
        try:
            said = run._refusal(body)
            short = isinstance(body, str) and len(body) >= run.ERROR_CHARS and not said["router"]     # the text was saved cut, so it is no longer the router's object
            outcome, verdict = run.judge(turn, row.get("status"), row.get("failure"), row if row.get("status") == 200 else None,
                                         dict(said, provider=named) if short and named else said, listed.get(key[:2]), row.get("clock_gap"))
        except Exception:
            short, outcome, verdict = False, "nothing: the row cannot be read", {"correct": None}
        stated = row.get("correct")
        if (row.get("outcome") == outcome and type(stated) is type(verdict["correct"]) and stated == verdict["correct"]
                and row.get("extra_calls") == verdict.get("extra_calls")):
            continue
        if "unreadable" in (row.get("outcome"), outcome) and stated is False and verdict["correct"] is False:
            unread += 1
        elif short and stated is None and not named:
            cut += 1
        else:
            differ += 1
            first.setdefault("differ", "%s: the row says %s and %s; what it saved gives %s and %s" % (where, row.get("outcome"), _word(stated), outcome,
                                                                                                    _word(verdict["correct"])))
    said = [text for n, text in (
        (unplanned, _s(unplanned, "row is", "rows are") + " of no planned request, so there is no request to grade %s against" % ("it" if unplanned == 1 else "them")),
        (mislabelled, _s(mislabelled, "row carries", "rows carry") + " another label than its request has (the first: %s)" % first.get("label")),
        (carried, "%s and %s what a request that was sent leaves" % (_s(carried, "row says its request was not sent", "rows say their requests were not sent"),
                                                                     "carries" if carried == 1 else "carry")),
        (differ, _s(differ, "row states", "rows state") + " another outcome or verdict than the runner's rules and the grader give for what %s saved (the first: %s)"
         % ("it" if differ == 1 else "they", first.get("differ")))) if n]
    if said:
        return "failed: " + "; ".join(said)
    if cut:
        return "not checked: %s set aside for a refusal whose text was saved cut at %d characters and names no provider, so %s outcome cannot be worked out again" % (
            _s(cut, "row is", "rows are"), run.ERROR_CHARS, "its" if cut == 1 else "their")
    if not sent:
        return "not checked: the folder holds no row of a request that was sent, so there is no reply to grade"
    return "ok: %s of requests that were sent state the outcome and the verdict that the runner's rules and the grader give for what each row saved%s%s" % (
        "all %d rows" % sent if not unread else "%d of the %d rows" % (sent - unread, sent),
        "; %s the measuring code could not read the reply, which counts against %s and cannot be worked out again" % (
            _s(unread, "row says", "rows say"), "its endpoint" if unread == 1 else "their endpoints") if unread else "",
        "; %s no reply, as such a row must" % _s(idle, "row of a request that was not sent carries", "rows of requests that were not sent carry") if idle else "")


def cut(protocol, stated):
    """How many of the protocol's first models the fingerprint `stated` is the protocol cut to, as a pilot may be run;
    None when it is the fingerprint of no such cut (the whole protocol is not a cut of itself)."""
    models = protocol.get("models") if isinstance(protocol.get("models"), list) else []
    for n in range(1, len(models)):
        if run._sha(dict(protocol, models=models[:n])) == stated:
            return n
    return None


def protocol_check(manifest, protocol):
    """(l) The manifest states the fingerprint of the protocol the slot was measured under. The checks here rebuild the
    slot's requests, its draw and its cut-off from the protocol they are given, and the report counts the operator's
    endpoints by it, so the two must be one protocol. A pilot may be run on the first few models of the protocol, so
    for a pilot the fingerprint of each such cut is tried as well; a pilot measured under anything else (an earlier
    draft) is said not to be checked. A slot that is not a pilot runs only under a frozen protocol whose window is the
    one its release day gives (`run.unfrozen`): a protocol whose window was cut short afterwards is refused here even
    when every manifest was made to state its fingerprint."""
    stated, here, pilot = manifest.get("protocol_sha"), run._sha(protocol), bool(manifest.get("pilot"))
    if not stated:
        return ("not checked: the manifest of this pilot states no fingerprint of the protocol it was measured under" if pilot
                else "failed: the manifest states no fingerprint of the protocol the slot was measured under")
    if stated == here:
        why = None if pilot else run.unfrozen(protocol)
        if why:
            return "failed: the manifest states the fingerprint of the protocol given here (%s), and no slot that is not a pilot runs under that protocol: %s" % (
                here[:12], why)
        return "ok: the manifest states the fingerprint of the protocol given here (%s)" % here[:12]
    if not pilot:
        return "failed: the manifest states that the slot was measured under the protocol with the fingerprint %s, and the protocol given here has %s" % (
            str(stated)[:12], here[:12])
    n = cut(protocol, stated)
    if n:
        return "ok: the manifest states the fingerprint of the protocol given here cut to its first %s, as a pilot may be run (%s)" % (
            "model" if n == 1 else "%d models" % n, stated[:12])
    return ("not checked: a pilot may be run under a cut or an earlier draft of the protocol; this one states the fingerprint %s, which is neither that of the "
            "protocol given here (%s) nor that of its first models" % (str(stated)[:12], here[:12]))


def listings_check(manifest, saved, models):
    """(m) The router's listings saved with the slot have the digests the manifest states. The slot's requests, the
    order of its endpoints and what each row must carry are all rebuilt from these listings, so a listing changed
    afterwards changes what the other checks hold the rows against. `saved` is {model: the bytes of its listing file},
    `models` the models whose listings the checks read. The manifest has no digest of its own in the folder: the
    closing line of the hours log states one, and through it an early copy of that log covers the listings too."""
    stated = manifest.get("listings_sha256")
    if not isinstance(stated, dict) or not stated:
        return "no digest: the manifest states none for the router's listings, so nothing shows the saved listings are the ones the slot used"
    said = []
    for model in sorted(set(stated) | {m for m in models if isinstance(m, str)}):
        if model not in stated:
            said.append("the manifest states no digest for the listing of %s" % model)
        elif model not in saved:
            said.append("the folder holds no listing of %s" % model)
        elif hashlib.sha256(saved[model]).hexdigest() != stated[model]:
            said.append("the saved listing of %s has the digest %s and the manifest states %s" % (model, hashlib.sha256(saved[model]).hexdigest()[:12], str(stated[model])[:12]))
    if said:
        return "failed: " + "; ".join(said)
    return "ok: %s the digest the manifest states" % _s(len(stated), "saved listing has", "saved listings have")


def start_check(manifest, rows):
    """(n) A slot's first request leaves within the runner's START_WITHIN seconds of the start of its hour, or the slot
    does not run. The runner holds that when it starts; here it is held by the rows, each of which states when it was
    made: the earliest row is stamped inside those seconds, and the moments the manifest gives for the first request
    and for the command are the earliest row's, within the slack between two stamps of one clock. A pilot is not tied
    to an hour: for a pilot only the manifest's word is held to the rows."""
    stamps = [(at, row.get("started_utc")) for at, row in ((run._seconds(row.get("started_utc")), row) for row in rows) if at is not None]
    if not stamps:
        return "not checked: the folder holds no row that says when it was made"
    earliest, written = min(stamps, key=lambda made: made[0])
    stated, first, command = manifest.get("first_request_utc"), run._seconds(manifest.get("first_request_utc")), run._seconds(manifest.get("started_utc"))
    if first is None:
        return "not checked: the manifest does not say when the slot's first request left"
    begins, said = None if manifest.get("pilot") else run._hour(manifest.get("slot")), []
    if begins is None and not manifest.get("pilot"):
        return "not checked: the slot's name is not an hour"
    if begins is not None and earliest < begins - CLOCK_SLACK:
        said.append("the earliest row is stamped before the slot's hour began")
    elif begins is not None and earliest - begins > run.START_WITHIN + 1.0 + START_SLACK:
        said.append("the earliest row is stamped %d seconds after the slot's hour began, and a slot's first request leaves within %d seconds of its hour or the "
                    "slot does not run" % (earliest - begins, run.START_WITHIN))
    # the manifest's moment is the clock read, to the second, just before the first row was stamped
    if not -CLOCK_SLACK <= earliest - first <= 1.0 + START_SLACK:
        said.append("the manifest says the first request left at %s and the earliest row is stamped %s" % (stated, written))
    elif command is not None and command - earliest > CLOCK_SLACK:
        said.append("the manifest says the command was started at %s, after the earliest row, which is stamped %s" % (manifest.get("started_utc"), written))
    if said:
        return "failed: " + "; ".join(said)
    if begins is None:
        return "ok: the earliest row is stamped when the manifest says the first request left; a pilot is not held to the start of an hour"
    return "ok: the earliest row is stamped %d seconds after the slot's hour began (%d are allowed), which is when the manifest says the first request left" % (
        earliest - begins, run.START_WITHIN)


def pool_check(manifest, rows, protocol):
    """(o) The rows fit the pool the runner works with. An endpoint is sent one request at a time, so no row of an
    endpoint is stamped before the request of that endpoint before it had ended; and the pool has as many workers as
    the protocol states, each on one endpoint from its first row to the end of its last request, so at no moment are
    more endpoints in progress than that. Each row states when its request was sent and how long it took. A stamp is
    given the slack it has everywhere else: an endpoint whose last request ended within CLOCK_SLACK of the moment the
    next one began was not in progress beside it. The pool is this code's, so a slot measured by other code is not held
    to it."""
    if manifest.get("code_sha") != run.code_sha():
        return "not checked: the slot was measured by other code (%s) than the code here (%s), whose pool may not be the slot's" % (
            str(manifest.get("code_sha"))[:12], run.code_sha()[:12])
    workers = protocol.get("parallel", run.PARALLEL)
    if isinstance(workers, bool) or not isinstance(workers, int) or workers < 1:
        return "failed: the protocol states a pool of %s workers" % (workers,)
    if not rows:
        return "not checked: the folder holds no row"
    by, untimed = {}, 0
    for row in rows:
        try:
            sent, key = run._seconds(row["started_utc"]), (row["model"], row["tag"])
            hash(key)
        except (KeyError, TypeError):
            sent = None
        if sent is None:
            untimed += 1
        else:
            by.setdefault(key, []).append((sent, _ended(row)))
    if untimed:
        return "failed: %s no time that can be read" % _s(untimed, "row states", "rows state")
    early, where, spans = 0, set(), []
    for key, made in by.items():
        latest = None
        for sent, ended in sorted(made):
            if latest is not None and sent < latest - CLOCK_SLACK:
                early, _ = early + 1, where.add(key)
            latest = ended if latest is None else max(latest, ended)
        first = min(sent for sent, _ in made)
        if latest - CLOCK_SLACK > first:
            spans += [(first, 1), (latest - CLOCK_SLACK, -1)]
    if early:
        return "failed: %s of %s stamped before the request of the same endpoint before it had ended: an endpoint is sent one request at a time" % (
            _s(early, "row", "rows"), _s(len(where), "endpoint is", "endpoints are"))
    most, now, when = 0, 0, None
    for at, step in sorted(spans):             # at one moment an end comes before a beginning
        now += step
        if now > most:
            most, when = now, at
    if most > workers:
        return "failed: %d endpoints were in progress at once (at %s), and the pool has %s" % (most, _stamp(when), _s(workers, "worker", "workers"))
    return "ok: no request of an endpoint was sent before the one before it had ended, and at most %s in progress at once, where the pool has %s" % (
        _s(most, "endpoint was", "endpoints were"), _s(workers, "worker", "workers"))


def salt_check(manifest):
    """(c) The salt is what the saved signature gives, and its round is the round of the slot's own hour."""
    salt = manifest.get("salt")
    if not isinstance(salt, dict) or not salt.get("value"):
        return "failed: the manifest states no salt"
    if salt_of(salt.get("signature")) != salt["value"]:
        return "failed: the salt is not the SHA-256 of the saved signature"
    due = _round(manifest.get("slot"))
    if due is None or salt.get("round") != due:
        return "failed: the salt is from round %s and the slot's hour gives round %s" % (salt.get("round"), due)
    return "ok: round %d is the round of the slot's hour, and the salt is the SHA-256 of its saved signature" % due


def _time(text):
    """A saved time as seconds since 1970, or None when it cannot be read."""
    text = str(text)
    try:
        whole = calendar.timegm(time.strptime(text[:19], "%Y-%m-%dT%H:%M:%S"))
    except ValueError:
        return None
    part = re.match(r"\.\d+", text[19:])
    return whole + (float(part.group(0)) if part else 0.0)


def _began(row):
    """Whether a row's reply began: the row calls it answered, or the router sent a 200 and at least one piece was read."""
    pieces = row.get("chunks")
    return row.get("outcome") == "answered" or (row.get("status") == 200 and isinstance(pieces, int) and not isinstance(pieces, bool) and pieces > 0)


def ids_check(manifest, rows, protocol):
    """(f) The router stamps each reply's id with its own clock, which the measuring side does not set. Each such time
    must lie inside its own request's span: not before the row says the request was sent, and not after the longest a
    request can last. In a slot that is not a pilot it must also lie inside the slot's own hour. This holds the times
    the rows state, and the hour the slot claims, against a clock that is not the operator's; the ids themselves can
    be looked up at the router only with the paying account's key. The router gives every reply an id, so every row
    whose reply began must carry one: a row without is a row whose id was taken out, and with it the one clock that
    held its times. Only a slot measured by other code, which may not have saved the ids, is said not to be checked
    for that."""
    deadline = (protocol.get("limits") or {}).get("deadline") or client.DEADLINE
    begins = None if manifest.get("pilot") else _time(str(manifest.get("slot")) + ":00:00")
    began, lacking, known, wrong, outside, first, bare = 0, 0, 0, 0, 0, None, None
    for row in rows:
        found = ROUTER_ID.match(str(row.get("generation_id") or ""))
        began += _began(row)
        if not found:
            if _began(row):
                lacking += 1
                bare = bare or "%s `%s`, sent %s" % (row.get("model"), row.get("tag"), row.get("started_utc"))
            continue
        known += 1
        stamped, sent = int(found.group(1)), _time(row.get("started_utc"))
        if sent is None or not sent - ID_SLACK <= stamped <= sent + deadline + ID_SLACK:
            wrong += 1
            first = first or "%s `%s`, sent %s, id stamped %s" % (row.get("model"), row.get("tag"), row.get("started_utc"),
                                                              time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(stamped)))
        elif begins is not None and not begins <= stamped < begins + 3600:
            outside += 1
    if wrong:
        return "failed: %d of %d router ids carry a time that is not inside their own request's span (the first: %s)" % (wrong, known, first)
    if outside:
        return "failed: %d of %d router ids carry a time outside the slot's hour" % (outside, known)
    if lacking and manifest.get("code_sha") != run.code_sha():
        return ("not checked: the slot was measured by other code (%s) than the code here (%s), and %d of its %d rows whose reply began carry no router id of "
                "the form gen-<seconds>-: whether that code saved every id is not known" % (str(manifest.get("code_sha"))[:12], run.code_sha()[:12], lacking, began))
    if lacking:
        return "failed: %d of the %d rows whose reply began %s no router id of the form gen-<seconds>- (the first: %s)" % (
            lacking, began, "carries" if lacking == 1 else "carry", bare)
    if not known:
        return "not checked: no reply began in the slot, so there is no router id to hold against the rows"
    more, inside = known - began, "" if begins is None else " and inside the slot's hour"
    if not began:
        return "ok: no reply began in the slot; the %s whose time lies inside their own request's span%s" % (
            _s(known, "row that carries a router id has one", "rows that carry a router id have one"), inside)
    return "ok: %d of %d rows whose reply began carry a router id whose time lies inside their own request's span%s%s" % (
        began, began, inside, "; so does the id of the %s that %s one and whose reply did not begin" % (_s(more, "row", "rows"), "carries" if more == 1 else "carry")
        if more else "")


def _draws(of):
    return isinstance(of, int) and not isinstance(of, bool) and of >= 1


def _undrawn(line):
    """Whether a line of the hours log is for an hour whose draw the runner could not fetch: it has no signature and no salt."""
    return line.get("signature") is None and line.get("salt") is None and not line.get("unreadable")


def hour_line(line, of):
    """Why one line of the hours log does not hold, or None when it does: its round is the hour's, its salt is what
    its signature gives, and what it says of the draw is what the salt draws. `value` is the number drawn itself."""
    if not _draws(of):
        return "the protocol states no draw"
    if line.get("unreadable"):
        return "a line of the log for this hour cannot be read"
    if _undrawn(line):
        return "its draw was not fetched (%s): the log cannot say whether the hour was due" % (line.get("error") or "no reason is stated")
    salt = salt_of(line.get("signature"))
    if salt is None or salt != line.get("salt"):
        return "its salt is not the SHA-256 of its signature"
    if _round(line.get("hour")) is None or line.get("round") != _round(line.get("hour")):
        return "its round is not the round of its hour"
    number = drawn(salt)
    if line.get("of") != of:
        return "it draws of %s and the protocol of %s" % (line.get("of"), of)
    if line.get("value") != number or isinstance(line.get("value"), bool) or line.get("due") is not (number % of == 0):
        return "what it says of the draw is not what its salt draws"
    return None


def _hours(log, protocol):
    """({hour: its first line} for the hours whose lines hold, {hour: what is wrong} for the others)."""
    of, by_hour, good, bad = protocol.get("draw_of"), {}, {}, {}
    for line in log or []:
        by_hour.setdefault(str(line.get("hour")), []).append(line)
    for hour in sorted(by_hour):
        lines = by_hour[hour]
        why = next((w for w in (hour_line(line, of) for line in lines) if w), None)
        if why is None and len({line.get("salt") for line in lines}) > 1:
            why = "the log names this hour more than once and the lines differ"
        if why:
            bad[hour] = why
        else:
            good[hour] = lines[0]
    return good, bad


def hours(log, protocol):
    """({hour: its line} for the hours whose lines hold, what is wrong with the others as text). An hour the log names
    more than once (a slot's hour has two lines: what it drew, and the same again when the slot ended) holds only when
    every one of its lines holds and they say the same."""
    good, bad = _hours(log, protocol)
    return good, ["`%s`: %s" % (hour, bad[hour]) for hour in sorted(bad)]


def undrawn(log):
    """The hours for which the log has a line and no draw: the runner could not fetch the beacon's round in that hour."""
    return sorted({str(line.get("hour")) for line in log or [] if _undrawn(line)})


def draw_check(manifest, protocol, log):
    """(d) The slot's hour was due by the public draw, the manifest says so, and the hours log has the same draw for
    that hour. `log` is the hours log as a list of lines, or None when there is none."""
    if manifest.get("pilot"):
        return "not checked: a pilot is not drawn"
    of, salt = protocol.get("draw_of"), manifest.get("salt") or {}
    if not _draws(of):
        return "failed: the protocol states no draw"
    if not isinstance(salt.get("value"), str):
        return "failed: the manifest states no salt"
    number = drawn(salt["value"])
    if number % of:
        return "failed: the hour was not due: its salt draws %d of %d" % (number % of, of)
    draw = manifest.get("draw") or {}
    if draw.get("round") != salt.get("round") or draw.get("of") != of or draw.get("value") != number or isinstance(draw.get("value"), bool):
        return "failed: the draw the manifest states is not the one its salt gives"
    if log is None:
        return "failed: there is no hours log to hold the slot against"
    good, _ = hours([line for line in log if line.get("hour") == manifest.get("slot")], protocol)
    line = good.get(manifest.get("slot"))
    if line is None:
        return "failed: the hours log has no line that holds for this hour"
    if line["salt"] != salt["value"] or not line["due"]:
        return "failed: the hours log has another draw for this hour"
    return "ok: the salt draws 0 of %d, and the hours log says the same" % of


def closing_check(manifest, written, raw, log):
    """(g) The hours log's closing line for the slot states the SHA-256 of `manifest.json` and of `rows.jsonl` as they
    are now. `written` and `raw` are the two files' bytes (None for a file that is not there). Nothing inside a slot's
    folder can vouch for its manifest; this line, in a log that is only ever added to, can, for whoever kept a copy of
    the log."""
    if manifest.get("pilot"):
        return "not checked: a pilot has no line in the hours log"
    if log is None:
        return "failed: there is no hours log to hold the slot against"
    lines = [line for line in log if line.get("hour") == manifest.get("slot") and line.get("finished") is True]
    if not lines:
        return "failed: the hours log has no closing line for this slot"
    if len(lines) > 1:
        return "failed: the hours log has %d closing lines for this slot, and a slot ends once" % len(lines)
    for name, data, key in (("manifest.json", written, "manifest_sha256"), ("rows.jsonl", raw, "rows_sha256")):
        have = hashlib.sha256(data).hexdigest() if data is not None else None
        if have != lines[0].get(key) or have is None:
            return "failed: %s is not the file the hours log's closing line states (it has the digest %s and the line states %s)" % (
                name, (have or "of no file")[:12], str(lines[0].get(key))[:12])
    return "ok: the hours log's closing line states the digests of the manifest and the rows as they are"


def _s(n, one, many):
    return "%d %s" % (n, one if n == 1 else many)


def reach_check(manifest, rows, listings, protocol):
    """(h) An endpoint the slot did not reach is set aside, so whoever could choose which endpoints are not reached
    could drop results. This holds the saved files against the rule: the order of endpoints is the one the salt draws
    for the saved listings; the endpoints not reached are the last of that order, by the manifest and by the rows alike;
    their rows are stamped after the moment the protocol's numbers give, and every other endpoint's first row before
    it; and the first rows of the endpoints follow one another in the drawn order. The runner starts on the next
    endpoint the moment a worker is free, so an endpoint is left unreached only when every worker of the pool was still
    on an earlier endpoint at that moment: as many endpoints as the protocol's pool has workers must then have been in
    progress, by their own rows. An endpoint of the drawn order with no rows at all is never passed over: in a slot that
    finished it fails, and in one that did not the check says it could not be made."""
    jobs, missed = manifest.get("jobs"), manifest.get("not_reached")
    if not isinstance(jobs, list) or not isinstance(missed, list) or not isinstance(manifest.get("order"), dict):
        return "not checked: the manifest states no order of endpoints and no endpoints not reached"
    if manifest.get("code_sha") != run.code_sha():
        return "not checked: the slot was measured by other code (%s) than the code here (%s), which cannot rebuild its order" % (
            str(manifest.get("code_sha"))[:12], run.code_sha()[:12])
    try:
        cutoff = run.start_by(protocol)
    except run.Refused as e:
        return "failed: %s" % e
    if manifest.get("endpoint_start_by") != cutoff:
        return "failed: the manifest states that no endpoint is started later than %s seconds into the hour, and the protocol's numbers give %s" % (
            manifest.get("endpoint_start_by"), cutoff)
    workers = protocol.get("parallel", run.PARALLEL)
    if manifest.get("parallel") != workers or isinstance(workers, bool) or not isinstance(workers, int) or workers < 1:
        return "failed: the manifest states a pool of %s workers and the protocol's is %s" % (manifest.get("parallel"), workers)
    salt, name = (manifest.get("salt") or {}).get("value"), manifest.get("slot")
    if not isinstance(salt, str):
        return "failed: the manifest states no salt"
    models = [entry["id"] for entry in protocol.get("models") or [] if entry.get("id") in manifest["order"]]
    if len(models) != len(manifest["order"]) or any(model not in listings for model in models):
        return "failed: the order of endpoints cannot be rebuilt: a model of the manifest is not in the protocol or has no saved listing"
    order = {model: [r["tag"] for r in universe.order(universe.endpoints(listings[model]), "%s|%s|%s" % (salt, name, model))] for model in models}
    drawn_jobs = run._jobs([{"model": model, "endpoints": [{"tag": tag} for tag in order[model]]} for model in models], name, salt)
    if manifest["order"] != order or [list(job) for job in jobs] != drawn_jobs:
        return "failed: the order of endpoints the manifest states is not the one the salt draws"
    by = {}
    for r in rows:
        by.setdefault((r.get("model"), r.get("tag")), []).append(r)
    unreached = {key for key, mine in by.items() if all(r.get("outcome") == "not_reached" for r in mine)}
    mixed = [key for key, mine in by.items() if key not in unreached and any(r.get("outcome") == "not_reached" for r in mine)]
    if mixed:
        return "failed: %s rows that say it was not reached beside rows of requests that were sent" % _s(len(mixed), "endpoint has", "endpoints have")
    try:
        stated = {(m["model"], m["tag"]) for m in missed}
    except (TypeError, KeyError):
        stated = None
    if stated != unreached:
        return "failed: the manifest names other endpoints as not reached than the rows do"
    tail = {tuple(job) for job in drawn_jobs[len(drawn_jobs) - len(unreached):]} if unreached else set()
    if tail != unreached:
        return "failed: the endpoints not reached are not the last of the order the salt draws"
    base = run._seconds(manifest.get("first_request_utc")) if manifest.get("pilot") else run._hour(name)
    if base is None:
        return "not checked: the manifest does not say when the slot's time began"
    stamps = {key: [run._seconds(r.get("started_utc")) for r in mine] for key, mine in by.items()}
    if any(s is None for mine in stamps.values() for s in mine):
        return "failed: a row states no time at which it was made"
    early = sum(1 for key in unreached for s in stamps[key] if s < base + cutoff - CLOCK_SLACK)
    if early:
        return "failed: %s their endpoint was not reached and are stamped before the slot's time for starting on endpoints was over" % _s(early, "row says", "rows say")
    firsts = [(tuple(job), min(stamps[tuple(job)])) for job in drawn_jobs if tuple(job) in stamps]
    late = sum(1 for key, first in firsts if key not in unreached and first > base + cutoff + 1.0 + START_SLACK)
    if late:
        return "failed: %s started after the slot's time for starting on endpoints was over" % _s(late, "endpoint was", "endpoints were")
    highest, behind = None, 0
    for key, first in firsts:
        if highest is not None and first < highest - START_SLACK:
            behind += 1
        highest = first if highest is None else max(highest, first)
    if behind:
        return "failed: %s first row is stamped before that of an endpoint the drawn order starts earlier" % _s(behind, "endpoint's", "endpoints'")
    if unreached:
        # an endpoint was in progress when the time for starting was over if its first row is stamped by then and its last request ended after
        over = base + cutoff
        busy = sum(1 for key, first in firsts if key not in unreached and first <= over + 1.0 + START_SLACK
                   and max(_ended(r) for r in by[key]) >= over - CLOCK_SLACK)
        if busy < workers:
            return ("failed: %s not reached, and when the time for starting on endpoints was over %s in progress where the pool has %s: a worker that is free "
                    "starts on the next endpoint at once" % (_s(len(unreached), "endpoint was", "endpoints were"), _s(busy, "endpoint was", "endpoints were"),
                                                             _s(workers, "worker", "workers")))
    total, silent = len(drawn_jobs), len(drawn_jobs) - len(firsts)
    if silent and _stopped(manifest):
        return "not checked: the slot %s, and %d of the %d endpoints of the drawn order %s no rows: whether the slot would have reached %s cannot be said" % (
            _stopped(manifest), silent, total, "has" if silent == 1 else "have", "it" if silent == 1 else "them")
    if silent:
        return ("failed: %d of the %d endpoints of the drawn order %s no rows, and the slot finished: an endpoint that was started has rows, and one that was not "
                "reached has rows that say so" % (silent, total, "has" if silent == 1 else "have"))
    said = "ok: the endpoints were started in the order the salt draws"
    if not unreached:
        return said + ", and every one of the %d was started" % total
    return said + "; %d of the %d %s not reached, the last of that order, and %s when the time for starting on endpoints was over" % (
        len(unreached), total, "was" if len(unreached) == 1 else "were",
        "the pool's 1 worker was on another endpoint" if workers == 1 else "all of the pool's %d workers were on other endpoints" % workers)


def _beacon_has(number, signature, get):
    """Whether the beacon's own record of a round carries this signature. Raises when the beacon cannot be reached."""
    data = (get or run._get)("%s/%s/public/%s" % (run.BEACON["url"], run.BEACON["chain"], number))
    return str(data.get("round")) == str(number) and bool(signature) and data.get("signature") == signature


def beacon_check(manifest, get=None):
    """(e) Needs the network: the beacon's own record of the slot's round carries the saved signature."""
    salt = manifest.get("salt") or {}
    try:
        same = _beacon_has(salt.get("round"), salt.get("signature"), get)
    except Exception as e:
        return "not checked: the beacon could not be reached (%s)" % type(e).__name__
    if not same:
        return "failed: the beacon's signature for round %s is not the saved one" % salt.get("round")
    return "ok: the beacon gives the saved signature for round %s" % salt.get("round")


def beacon_hours(log, get=None):
    """(e) for the hours log. Needs the network: (lines asked about, the lines whose signature is not the beacon's as
    text, why the asking stopped or None). Every line is asked about, the hours that were not due above all: a line
    with a made-up signature can call a due hour "not due" and pass every other check."""
    asked, bad, seen = 0, [], set()
    for line in log or []:
        key = (line.get("hour"), line.get("round"), line.get("signature"))
        if _undrawn(line) or line.get("unreadable") or key in seen:      # no signature to hold against the beacon; a slot's closing line repeats its draw
            continue
        seen.add(key)
        try:
            same = _beacon_has(line.get("round"), line.get("signature"), get)
        except Exception as e:
            return asked, bad, "the beacon could not be reached (%s)" % type(e).__name__
        asked += 1
        if not same:
            bad.append("`%s`: the beacon's signature for round %s is not the line's" % (line.get("hour"), line.get("round")))
    return asked, bad, None


def beacon_undrawn(log, protocol, get=None):
    """Needs the network. For every hour the log has a line and no draw for: (the hours the beacon's round makes due,
    as text; the hours it does not, as text; why the asking stopped, or None). The runner could not fetch the round in
    that hour; the beacon keeps every round, so what the hour drew can be looked up afterwards by anybody."""
    of, due, quiet = protocol.get("draw_of"), [], []
    for hour in undrawn(log):
        number = _round(hour)
        if number is None or not _draws(of):
            return due, quiet, "the round of hour %s or the protocol's draw cannot be worked out" % hour
        try:
            data = (get or run._get)("%s/%s/public/%s" % (run.BEACON["url"], run.BEACON["chain"], number))
        except Exception as e:
            return due, quiet, "the beacon could not be reached (%s)" % type(e).__name__
        salt = salt_of(data.get("signature")) if isinstance(data, dict) and str(data.get("round")) == str(number) else None
        if salt is None or data.get("randomness") not in (None, salt):
            return due, quiet, "the beacon gave no signature that can be read for round %s" % number
        if drawn(salt) % of == 0:
            due.append("`%s`: the log has no draw for this hour, and the beacon's round %s makes it due: a slot that was never run" % (hour, number))
        else:
            quiet.append("`%s`: the log has no draw for this hour; the beacon's round %s says it was not due" % (hour, number))
    return due, quiet, None


def _json(path):
    with open(path) as f:
        return json.load(f)


def log_home(data):
    """The folder that holds the hours log: `data`, or the folder `data` lies in when `data` is one slot's folder. None
    when neither holds one."""
    for folder in (data, os.path.dirname(os.path.normpath(data))):
        if os.path.exists(os.path.join(folder, "hours.jsonl")):
            return folder
    return None


def read_hours(data):
    """The hours log beside the slot folders (`hours.jsonl` in `data`, or next to `data` when `data` is one slot's
    folder), as a list of lines, or None when there is none."""
    home = log_home(data)
    if home is None:
        return None
    with open(os.path.join(home, "hours.jsonl")) as f:
        return [_log_line(line) for line in f if line.strip()]


def window_hours(protocol):
    """The hours of the protocol's window in order, each written as a slot is named; none when the protocol states no window."""
    window = protocol.get("window") if isinstance(protocol.get("window"), dict) else {}
    first = run._hour(window.get("first_hour"))
    if first is None or not run._count(window.get("hours")):
        return []
    return [time.strftime("%Y-%m-%dT%H", time.gmtime(first + 3600 * i)) for i in range(window["hours"])]


def _runs(hours, window):
    """Hours as text; hours that follow one another in the window are written "`first` to `last`"."""
    at, out, i = {hour: n for n, hour in enumerate(window)}, [], 0
    while i < len(hours):
        j = i
        while j + 1 < len(hours) and at.get(hours[j + 1]) == at.get(hours[j], -2) + 1:
            j += 1
        out.append("`%s`" % hours[i] if i == j else "`%s` to `%s`" % (hours[i], hours[j]))
        i = j + 1
    return ", ".join(out)


def gaps(log, protocol, home, now=None):
    """What a log of hours and the folders beside it lack, as (the window's hours that have passed, those of them with
    no line in the log, the slots the log shows as started that have no folder). The command is started every hour and
    writes a line every time, so an hour of the window that has passed with no line is an hour someone left out or took
    out; whether it was due is then not known. A slot's line is written before its first request, and the closing line
    when it ended: a slot with either line and no folder is one whose results were taken away. An hour has passed when
    a later hour has begun; `now` is the hour this is asked in, the clock's unless one is given. A folder counts for a
    slot when it lies beside the log and its manifest names the slot and is no pilot's, or cannot be read (its checks
    then fail)."""
    now = now or time.strftime("%Y-%m-%dT%H", time.gmtime())
    passed = [hour for hour in window_hours(protocol) if hour < now]
    lined = {line.get("hour") for line in log or [] if isinstance(line.get("hour"), str)}
    started = sorted({line["hour"] for line in log or [] if isinstance(line.get("hour"), str) and (line.get("started") is True or line.get("finished") is True)})
    have = set()
    for folder in folders(home) if home is not None and os.path.isdir(home) else []:
        try:
            manifest = _json(os.path.join(folder, "manifest.json"))
            if not isinstance(manifest, dict):
                raise ValueError("not a manifest")
            if not manifest.get("pilot"):
                have.add(manifest.get("slot"))
        except (OSError, ValueError):
            have.add(os.path.basename(os.path.normpath(folder)))
    return passed, [hour for hour in passed if hour not in lined], [hour for hour in started if hour not in have]


def _log_line(text):
    """One line of the hours log. A line that cannot be read (the machine died while writing it) is kept as that, with
    its hour where the hour can still be read: such an hour does not hold."""
    try:
        line = json.loads(text)
        if isinstance(line, dict):
            return line
    except ValueError:
        pass
    found = re.search(r'"hour"\s*:\s*"([^"]*)"', text)
    return {"hour": found.group(1) if found else None, "unreadable": True}


def slot(folder, protocol, log=None, get=None):
    """Every check that needs no network for one slot folder, as {"slot", "pilot", "ids"} and one entry for each name
    in CHECKS; with `get`, a function that fetches a URL as JSON, also (e) as "beacon"."""
    name = os.path.basename(os.path.normpath(folder))
    try:
        with open(os.path.join(folder, "manifest.json"), "rb") as f:
            written = f.read()
        manifest = json.loads(written.decode("utf-8"))
        if not isinstance(manifest, dict):
            raise ValueError("not a manifest")
    except (OSError, ValueError):
        return dict({"slot": name, "pilot": None}, **{check: "failed: the folder holds no manifest that can be read" for check in CHECKS + ADVISORY})
    try:
        with open(os.path.join(folder, "rows.jsonl"), "rb") as f:
            raw = f.read()
    except OSError:
        raw = None
    rows, listings, files, torn = [], {}, {}, 0
    for line in (raw or b"").decode("utf-8", "replace").splitlines():
        if line.strip():
            try:
                row = json.loads(line)
            except ValueError:
                row = None
            if isinstance(row, dict):
                rows.append(row)
            else:
                torn += 1       # cut short as it was written, or no row at all: the checks that read the rows one by one do not pass a file with such a line
    stated = manifest.get("order") if isinstance(manifest.get("order"), dict) else {}
    named = [entry.get("id") for entry in protocol.get("models") or [] if isinstance(entry, dict)]
    digests = manifest.get("listings_sha256") if isinstance(manifest.get("listings_sha256"), dict) else {}
    for model in sorted({m for m in [r.get("model") for r in rows if isinstance(r, dict)] + list(stated) + named + list(digests) if isinstance(m, str)}):
        try:
            with open(os.path.join(folder, "listings", model.replace("/", "__") + ".json"), "rb") as f:
                files[model] = f.read()
            listings[model] = json.loads(files[model].decode("utf-8"))
        except (OSError, ValueError):
            pass
    built = plan = None
    if manifest.get("code_sha") == run.code_sha() and not torn:
        try:
            built = turns(manifest, listings, protocol)
            plan = {key: sha for key, (_, sha) in built.items()}
        except ValueError:
            pass
    unread = "failed: %s of the rows file cannot be read" % _s(torn, "line", "lines")
    out = {"slot": manifest.get("slot", name), "pilot": bool(manifest.get("pilot")), "rows": rows_check(manifest, raw),
           "requests": unread if torn else requests_check(manifest, rows, listings, protocol, plan),
           "salt": salt_check(manifest), "draw": draw_check(manifest, protocol, log), "closing": closing_check(manifest, written, raw, log),
           "reach": unread if torn else reach_check(manifest, rows, listings, protocol),
           "counts": counts_check(manifest, rows), "void": void_check(manifest, rows, _whole(plan, rows)),
           "grades": unread if torn else grades_check(manifest, rows, listings, protocol, built),
           "protocol": protocol_check(manifest, protocol), "listings": listings_check(manifest, files, _models(manifest, protocol)),
           "start": start_check(manifest, rows), "pool": pool_check(manifest, rows, protocol),
           "ids": ids_check(manifest, rows, protocol)}
    if get is not None:
        out["beacon"] = beacon_check(manifest, get)
    return out


def objections(result, pilot):
    """The checks that keep a slot out of the tables, as text; an empty list lets it in. A slot that is not a pilot
    needs every check to answer ok: what could not be checked is not taken on trust, but for the router's ids, whose
    form is the router's to change. A pilot is a trial that is never
    part of a published result; it is kept out only by a check that failed, and what could not be checked is listed
    beside it."""
    if result is None:
        return [] if pilot else ["its saved files were not checked"]
    return ["%s: %s" % (check, result[check]) for check in CHECKS + ADVISORY + ("beacon",)
            if check in result and not result[check].startswith("ok") and (result[check].startswith("failed") or not (pilot or check in ADVISORY))]


def unchecked(result):
    """What could not be checked for a slot, as text."""
    return ["%s: %s" % (check, result[check]) for check in CHECKS + ADVISORY
            if check in result and not result[check].startswith(("ok", "failed"))] if result else []


def folders(data):
    """The slot folders under `data`, or `data` itself when it is one slot's folder."""
    def is_slot(path):
        return os.path.exists(os.path.join(path, "rows.jsonl")) or os.path.exists(os.path.join(path, "manifest.json"))
    if is_slot(data):
        return [data]
    return sorted(os.path.join(data, name) for name in os.listdir(data) if is_slot(os.path.join(data, name)))


def main(argv=None, get=None, now=None):
    """Prints every check of every slot folder under a data folder, and of the hours log. `get` fetches a URL as JSON
    (the runner's own, unless a test gives a stand-in); it is used only with `--beacon`. `now` is the hour the checks
    are made in, written as a slot is named (the clock's, unless a test gives one): every hour of the protocol's window
    before it must have its line in the hours log. The command ends with 1 when a check failed, when a line of the log
    does not hold, when an hour of the window that has passed has no line, or when a slot the log shows as started has
    no folder."""
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    p = argparse.ArgumentParser(prog="provbench.verify")
    p.add_argument("data", help="a folder of slot folders, or one slot folder")
    p.add_argument("--protocol", default=os.path.join(here, "protocol.json"))
    p.add_argument("--beacon", action="store_true",
                   help="also ask the randomness beacon for the round of each slot and of each line of the hours log (needs the network)")
    a = p.parse_args(argv)
    protocol, log = _json(a.protocol), read_hours(a.data)
    failed = 0
    for folder in folders(a.data):
        result = slot(folder, protocol, log, get=(get or run._get) if a.beacon else None)
        print("%s%s" % (result["slot"], " (pilot)" if result["pilot"] else ""))
        for check in CHECKS + ADVISORY + (("beacon",) if a.beacon else ()):
            print("  %-9s %s" % (check + ":", result[check]))
            failed += result[check].startswith("failed")
    if log is None:
        print("hours log: none beside these folders")
        print("window: not checked: there is no hours log to hold its hours against")
    else:
        good, bad = hours(log, protocol)
        lost = undrawn(log)
        print("hours log: %d hours, %d hold%s%s" % (len(good) + len(bad), len(good), "" if a.beacon else "; not held against the beacon (that needs --beacon)",
                                                    "".join("\n  " + b for b in bad)))
        failed += len(bad)
        window = window_hours(protocol)
        passed, unlined, unfoldered = gaps(log, protocol, log_home(a.data), now)
        print("window: %s; %s" % (
            "not checked: the protocol states no window, so which hours must have a line is not known" if not window else
            "none of the protocol's %d hours has passed" % len(window) if not passed else
            "%d of the protocol's %d hours %s passed and %s" % (
                len(passed), len(window), "has" if len(passed) == 1 else "have",
                "%d %s no line in the hours log: %s" % (len(unlined), "has" if len(unlined) == 1 else "have", _runs(unlined, window)) if unlined else
                "%s has a line in the hours log" % ("it" if len(passed) == 1 else "each")),
            "%s no folder beside the log: %s" % (_s(len(unfoldered), "slot the log shows as started has", "slots the log shows as started have"),
                                                 ", ".join("`%s`" % hour for hour in unfoldered)) if unfoldered else
            "every slot the log shows as started has its folder"))
        failed += len(unlined) + len(unfoldered)
        if a.beacon:
            asked, bad, stopped = beacon_hours(log, get or run._get)
            print("hours log against the beacon: %s asked, %s not carry the beacon's signature%s%s" % (
                _s(asked, "draw", "draws"), "%d %s" % (len(bad), "does" if len(bad) == 1 else "do"), "; not all were asked: " + stopped if stopped else "",
                "".join("\n  " + b for b in bad)))
            failed += len(bad)
        if a.beacon and lost:
            # An hour with no draw in the log does not hold by the log alone. The beacon settles it: an hour it says was not due is no gap.
            due, quiet, stopped = beacon_undrawn(log, protocol, get or run._get)
            print("hours with no draw in the log, by the beacon: %d asked, %d %s due%s%s" % (
                len(due) + len(quiet), len(due), "was" if len(due) == 1 else "were", "; not all were asked: " + stopped if stopped else "",
                "".join("\n  " + line for line in due + quiet)))
            failed -= len(quiet)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
