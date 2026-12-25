"""Plans and runs one slot of the benchmark, and writes every attempt as a row.

A slot is an hour that a public draw picked. The command is started every hour; it fetches the hour's salt, a public
random value that did not exist before the hour began, writes one line for the hour in the log of hours, and runs a slot
only when the salt makes the hour one. Nobody, the people running this included, can choose which hours are measured or
know a slot's requests or order in advance. In a slot, every endpoint the router lists for every model in the protocol
gets the same requests; all of them go through one pool of workers in an order drawn from the salt, so no model waits
for another. A slot is run once: a slot that has a folder, or that the log of hours shows as started, is refused, so a
result can never be replaced by a better-looking rerun. The manifest is written before the first request and again when
the slot ends, however it ends, so a slot that died is still on record. What an endpoint does not offer is recorded as
not run and is never a failure. An endpoint that stops answering is sent no more requests once it has used up its time;
what it was not sent counts against it and nobody else waits for it. No endpoint is started after a fixed moment of the
hour, early enough for whatever was started to end inside the hour; an endpoint whose turn had not come by then is sent
nothing and is set aside, and which those are is chance, because the order is drawn. A slot in which the measuring side
itself failed (the machine slept, could not reach the router or lost its connection, the router refused the paying
account, the code broke, the spending limit cut it short, the slot started late or ran past its hour) is void: it stays
on record and is left out of every table. A reply this code cannot read is the endpoint's failure, kept whole and
listed; it never voids a slot by itself.
"""
import argparse
import copy
import datetime
import fcntl
import hashlib
import json
import os
import platform
import re
import sys
import threading
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor

from . import client, stream, universe, workloads

MEASURING = ("client.py", "run.py", "stream.py", "universe.py", "workloads.py")  # the files that make the requests and the rows
ANALYSIS = ("analyze.py", "freeze.py", "report.py", "standing.py", "verify.py")  # the files that only read what was saved
START_WITHIN = 120       # seconds after its hour began within which a slot's first request must leave (the protocol states the same)
TURN_GAP = 2.0           # seconds waited between two turns of one session, when the protocol states none
PARALLEL = 48            # endpoints in progress at once, when the protocol states none: the number the frozen protocol states (a test holds the two equal)
# What a frozen protocol's window and draw must be. The freeze writes them (freeze.py), and reads this file, so its rule
# is stated here a second time; tests/test_run.py holds the two equal.
NOTICE_DAYS = 14         # the least number of days between the day a protocol is released and the first hour of its window
WINDOW_DAYS = 14         # the days a window has
DRAW_OF = 12             # one hour in this many is a slot
# An endpoint is sent no more requests in a slot once ENDPOINT_HANGS requests in a row have ended at the idle or the
# deadline limit, or once it has used ENDPOINT_BUDGET seconds of the slot, pauses and gaps included. What it was not
# sent is a row with the outcome `out_of_time`. The first rule stops an endpoint that never answers after
# ENDPOINT_HANGS times the deadline. The second is for one that answers every time just inside the limit. In the
# fourth trial, with fourteen requests and the old token limits, the slowest endpoint used 852 seconds and the median
# 64; a rough estimate for sixteen requests and the doubled limits puts the slowest near 1,200.
# The budget is looked at just before each request, so a started endpoint runs for at most the budget and one request.
ENDPOINT_HANGS = 3
ENDPOINT_BUDGET = 1500.0
MARGIN = 120             # seconds of its hour a slot leaves unused: whatever it started has ended that long before the hour is over (see `start_by`)
# Requests cut by a transport error at the same moment at several providers were cut on the measuring side: one
# provider's fault does not break another provider's connections. BURST_REQUESTS such requests to BURST_PROVIDERS
# providers within BURST_SECONDS make a burst, and a burst voids the slot. A request that ran into the idle or the
# deadline limit is not counted: endpoints that hang do so on their own.
BURST_REQUESTS, BURST_PROVIDERS, BURST_SECONDS = 5, 3, 2.0
# Replies this code could not read are the endpoint's failure, unless they come from several providers at once and are
# many: then the fault is taken to be this code's and the slot is void. One provider can never void a slot this way.
UNREADABLE_SHARE, UNREADABLE_PROVIDERS = 0.05, 3
RAW_KEPT = ("unreadable", "empty", "thinking_only")  # the outcomes whose reply is saved as it came, so a reader can judge the reading
RAW_CHARS = 20000
ERROR_CHARS = 8000
HOURS = "hours.jsonl"    # the log of hours: one line for every hour the command was started in, and one more when the hour's slot has ended
LIKELY_OUTPUT = 0.3
CHARS_PER_TOKEN = 3.0


class Refused(Exception):
    """The run was refused before any request was sent."""


SUSPENDED = 2.0  # seconds the wall clock may run ahead of the running clock before a request is set aside
PAUSE_AFTER_429 = 5.0  # seconds an endpoint is left alone after it rate-limits us, when it names no time
LONGEST_PAUSE = 30.0
REFUSED_US = "the router refused the paying account"
SPENT = "spending limit"
INTERRUPTED = "the slot was interrupted"
BEACON = {"url": "https://api.drand.sh", "chain": "8990e7a9aaed2ffed73dbd7092123d6f289930540d7651336225dc172e51b2ce",
          "genesis": 1595431050, "period": 30}
ACCOUNT_ID = re.compile(r"\b(?:org|user|key)_[A-Za-z0-9]{6,}")
USER_ID = re.compile(r'("user_id"\s*:\s*")[^"]*(")')  # where the router's own error text gives the paying account's id
NAMED = re.compile(r'(?<!\\)"provider_name"\s*:\s*"((?:[^"\\]|\\.){1,200})"')


def _wall():
    return time.time()


def _mono():
    """The running clock, which stands still while the machine is asleep. The wall clock does not."""
    return time.monotonic()


def _utc():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _utc_ms():
    now = datetime.datetime.now(datetime.timezone.utc)
    return now.strftime("%Y-%m-%dT%H:%M:%S.") + "%03dZ" % (now.microsecond // 1000)


def _seconds(text):
    """A saved time as seconds since 1970, with its fraction of a second when it has one, or None when it is missing or
    cannot be read."""
    text = str(text)
    try:
        whole = datetime.datetime.strptime(text[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=datetime.timezone.utc).timestamp()
    except ValueError:
        return None
    part = re.match(r"\.\d+", text[19:])
    return whole + float(part.group(0)) if part else whole


def _hour(text):
    """A UTC hour written YYYY-MM-DDTHH as seconds since 1970, or None when the text is not one."""
    try:
        return int(datetime.datetime.strptime(str(text), "%Y-%m-%dT%H").replace(tzinfo=datetime.timezone.utc).timestamp())
    except ValueError:
        return None


def _count(value):
    """Whether a value is a whole number of at least one."""
    return isinstance(value, int) and not isinstance(value, bool) and value >= 1


def _sha(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _files_sha(names):
    h, here = hashlib.sha256(), os.path.dirname(os.path.abspath(__file__))
    for name in sorted(names):
        with open(os.path.join(here, name), "rb") as f:
            h.update(name.encode() + b"\0" + f.read() + b"\0")
    return h.hexdigest()


def _file_sha(path):
    """The SHA-256 of a file's bytes, or None when the file is not there."""
    try:
        with open(path, "rb") as f:
            return hashlib.sha256(f.read()).hexdigest()
    except OSError:
        return None


def code_sha():
    """A fingerprint of the files that make the requests and the rows, saved with every slot so a reader knows which
    code measured. The files that only read rows afterwards have their own (`analysis_sha`): they can be corrected
    without touching what was measured, and anyone can run them again over the saved rows."""
    return _files_sha(MEASURING)


def analysis_sha():
    return _files_sha(ANALYSIS)


def document_sha():
    """A fingerprint of PROTOCOL.md as it stood when the slot ran, or None when the file is not there."""
    return _file_sha(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "PROTOCOL.md"))


def _cells(rows_in_order):
    out = []
    for row in rows_in_order:
        for name in workloads.NAMES:
            for repeat in range(workloads.REPEATS[name]):
                skip = None if universe.supports(row, workloads.needs(name)) else "not offered"
                out.append({"tag": row["tag"], "workload": name, "repeat": repeat, "skip": skip})
    return out


def _cost(row, turns, share):
    total = 0.0
    for turn in turns:
        tokens = len(json.dumps(turn["messages"]) + json.dumps(turn.get("tools") or "")) / CHARS_PER_TOKEN
        price = row["price"]["cached"] if share < 1 and turn["label"] == "cached_turn" else row["price"]["input"]
        total += tokens * price / 1e6 + turn["max_tokens"] * share * row["price"]["output"] / 1e6
    return total


def beacon_round(slot):
    """The round of the public randomness beacon a slot takes its salt from: the first one made once the slot's hour
    began. It is fixed by the slot's name, so there is no choosing among rounds."""
    start = int(datetime.datetime.strptime(slot, "%Y-%m-%dT%H").replace(tzinfo=datetime.timezone.utc).timestamp())
    return max(1, -(-(start - BEACON["genesis"]) // BEACON["period"]) + 1)


def _get(url):
    req = urllib.request.Request(url, headers={"User-Agent": client.AGENT, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read().decode("utf-8"))


def fetch_salt(slot, get=None):
    """The slot's salt: the randomness of its beacon round, with the round and its signature so anyone can check it
    against the beacon. Refused when the round does not exist yet (the slot's hour has not begun), is not the one
    asked for, or comes with a signature whose SHA-256 is not the randomness: that is how the beacon makes it, so a
    saved salt can be checked against its saved signature with no network."""
    n = beacon_round(slot)
    try:
        data = (get or _get)("%s/%s/public/%d" % (BEACON["url"], BEACON["chain"], n))
    except Exception as e:
        raise Refused("the randomness beacon has no round %d for slot %s yet, or could not be reached (%s)" % (n, slot, type(e).__name__))
    value = str(data.get("randomness"))
    try:
        made = hashlib.sha256(bytes.fromhex(data.get("signature"))).hexdigest()
    except (TypeError, ValueError):
        made = None
    if str(data.get("round")) != str(n) or not re.fullmatch(r"[0-9a-f]{64}", value) or made != value:
        raise Refused("the randomness beacon did not return round %d with a signature that gives its randomness" % n)
    return {"value": value, "round": n, "signature": data.get("signature"),
            "source": "drand, chain %s, %s/%s/public/%d" % (BEACON["chain"][:12], BEACON["url"], BEACON["chain"], n)}


def draw(salt, of):
    """What an hour draws: the first 32 bits of the SHA-256 of "due|" followed by the hour's salt, as a number. `salt`
    is what `fetch_salt` returned and `of` the protocol's `draw_of`."""
    return {"round": salt.get("round"), "value": int(hashlib.sha256(("due|" + salt["value"]).encode()).hexdigest()[:8], 16), "of": of}


def due(salt, of):
    """Whether an hour is a slot, given its salt: it is when the number the salt draws divides by `of`. One hour in
    `of` is a slot, and nobody can know which before the hour has begun."""
    return draw(salt, of)["value"] % of == 0


def in_window(protocol, hour):
    """Whether an hour is one of the hours the protocol covers: from its first hour on, for as many hours as it states."""
    window = protocol.get("window") if isinstance(protocol.get("window"), dict) else {}
    first, at = _hour(window.get("first_hour")), _hour(hour)
    return first is not None and at is not None and _count(window.get("hours")) and 0 <= at - first < 3600 * window["hours"]


def _positive(value):
    """Whether a value is a number above zero."""
    return isinstance(value, (int, float)) and not isinstance(value, bool) and 0 < value < float("inf")


def start_by(protocol):
    """The second of its hour after which a slot starts on no further endpoint. It is not chosen: it is 3,600 less the
    longest a started endpoint can run (its budget and one request to the deadline) less MARGIN, so that whatever was
    started has ended MARGIN seconds before the hour is over. Refused when the protocol's numbers leave no such moment
    after the START_WITHIN seconds a slot may take to start, and when the protocol states another moment than its
    numbers give."""
    budget, deadline = protocol.get("endpoint_budget", ENDPOINT_BUDGET), (protocol.get("limits") or {}).get("deadline", client.DEADLINE)
    if not (_positive(budget) and _positive(deadline)):
        raise Refused("the protocol does not say how long an endpoint and a request may take, so a slot cannot be kept inside its hour")
    last = 3600 - (budget + deadline) - MARGIN
    if last <= START_WITHIN:
        raise Refused("the protocol's numbers do not leave a slot inside its hour: an endpoint may use %s seconds and one request %s more, which with "
                      "%d seconds of margin leaves no time to start on an endpoint after the %d seconds a slot may take to start" % (budget, deadline, MARGIN, START_WITHIN))
    if protocol.get("endpoint_start_by") not in (None, last):
        raise Refused("the protocol states that no endpoint is started later than %s seconds into the hour; its other numbers give %s"
                      % (protocol["endpoint_start_by"], last))
    return last


def first_hour(release_day):
    """The first hour of the window of a protocol released on `release_day`, a day written YYYY-MM-DD: 00:00 UTC on the
    first Monday that is at least NOTICE_DAYS days after it. None when the text is not a day."""
    try:
        day = datetime.date.fromisoformat(release_day) + datetime.timedelta(days=NOTICE_DAYS) if re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(release_day)) else None
    except ValueError:
        day = None
    return None if day is None else (day + datetime.timedelta(days=-day.weekday() % 7)).isoformat() + "T00"


def unfrozen(protocol):
    """Why no slot other than a pilot can run under a protocol, or None when one can. The protocol must be frozen and
    state who operates it and which router tags are the operator's, its window of hours, its draw, where it is
    measured from and the most a slot may spend: none of them is left to the day. Its window and its draw are not
    choices either: the window is the one the day of its release gives (`first_hour`, for WINDOW_DAYS days) and the
    draw is one hour in DRAW_OF, so a window shortened or moved by hand, or another draw, is refused. Its numbers must
    also leave a slot inside its hour."""
    operator, window, limit = protocol.get("operator"), protocol.get("window"), protocol.get("max_usd_per_slot")
    if protocol.get("status") != "frozen":
        return "the protocol is not frozen (its status is %s): only a pilot runs under it" % protocol.get("status")
    if not (isinstance(operator, dict) and isinstance(operator.get("name"), str) and operator["name"].strip()
            and isinstance(operator.get("tags"), list) and operator["tags"] and all(isinstance(t, str) and t for t in operator["tags"])):
        return "the protocol does not name its operator and the router tags that are the operator's own"
    if not (isinstance(window, dict) and _hour(window.get("first_hour")) is not None and _count(window.get("hours"))):
        return "the protocol states no window: a first hour and a number of hours"
    opens = first_hour(protocol.get("release_day"))
    if opens is None:
        return "the protocol does not state the day it was released (`release_day`), which fixes its window"
    if (window["first_hour"], window["hours"]) != (opens, 24 * WINDOW_DAYS):
        return ("the protocol's window (%s hours from %s) is not the one its release day gives: %d hours from %s, the %d days that begin at 00:00 UTC on the "
                "first Monday at least %d days after %s" % (window["hours"], window["first_hour"], 24 * WINDOW_DAYS, opens, WINDOW_DAYS, NOTICE_DAYS, protocol["release_day"]))
    if not _count(protocol.get("draw_of")):
        return "the protocol does not state the draw that makes an hour a slot (`draw_of`)"
    if protocol["draw_of"] != DRAW_OF:
        return "the protocol draws one hour in %s (`draw_of`), and one hour in %d is a slot" % (protocol["draw_of"], DRAW_OF)
    if not (isinstance(protocol.get("vantage"), str) and protocol["vantage"].strip()):
        return "the protocol does not state its vantage: where the slots are measured from"
    if not _positive(limit):
        return "the protocol states no spending limit for a slot (`max_usd_per_slot`)"
    try:
        start_by(protocol)
    except Refused as e:
        return str(e)
    return None


def late(slot, now):
    """Why a slot's first request may not leave at `now` (a time as saved), or None when it may: a slot runs in its own
    hour and starts in the first seconds of it, or not at all."""
    begins, at = _hour(slot), _seconds(now)
    if begins is None or at is None or not 0 <= at - begins < 3600:
        return "slot %s is not the current hour (%s): a slot runs in its own hour or not at all" % (slot, str(now)[:13])
    if at - begins > START_WITHIN:
        return "slot %s began %d seconds ago: a slot starts within %d seconds of its hour or not at all" % (slot, at - begins, START_WITHIN)
    return None


def _line(text):
    """One line of the log of hours. A line that cannot be read (the machine died while writing it) is given as its
    hour, where that can still be read, and as started: nothing may run in an hour the log cannot vouch for."""
    try:
        line = json.loads(text)
        if isinstance(line, dict) and isinstance(line.get("hour"), str):
            return line
    except ValueError:
        pass
    found = re.search(r'"hour"\s*:\s*"([^"]*)"', text)
    return {"hour": found.group(1) if found else None, "started": True, "error": "this line of the log of hours cannot be read"}


def hours(out):
    """Every line of the log of hours kept under `out`, oldest first; an empty list when there is no log yet."""
    try:
        with open(os.path.join(out, HOURS)) as f:
            return [_line(text) for text in f.read().splitlines() if text.strip()]
    except FileNotFoundError:
        return []


def logged(out, hour):
    """The line the log of hours has for what an hour drew, or None when it has none."""
    return next((line for line in hours(out) if line.get("hour") == hour and not line.get("finished")), None)


def _append(out, line, taken, why):
    """Adds one line at the end of the log of hours and returns it. Refused, saying `why`, when `taken` holds for a line
    already there. The look and the write happen under a lock on the file, so of two commands started at once on the
    same folder only one writes the line, and only that one goes on. Nothing already in the log is ever changed."""
    os.makedirs(out, exist_ok=True)
    with open(os.path.join(out, HOURS), "a+") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        f.seek(0)
        text = f.read()
        if any(taken(_line(t)) for t in text.splitlines() if t.strip()):
            raise Refused(why)
        f.write(("" if not text or text.endswith("\n") else "\n") + json.dumps(line) + "\n")
        f.flush()
        os.fsync(f.fileno())
    return line


def log_hour(out, line):
    """Adds the line that says what an hour drew to the log of hours. Refused when the hour already has one: an hour
    is checked once."""
    return _append(out, line, lambda old: old.get("hour") == line["hour"] and not old.get("finished"),
                   "hour %s already has a line in the log of hours: an hour is checked once and a slot is run once" % line["hour"])


def log_finish(out, hour):
    """Adds an hour's closing line to the log of hours once its slot has ended, however it ended: the hour's line
    again, with the SHA-256 of the slot's manifest and of its rows as the files then were (null for a file that is
    not there). It is a second line for the hour; the first stays as it was written, and each of the two holds by
    itself. Whoever keeps a copy of the log can tell afterwards whether a manifest or its rows were changed. Refused
    when the hour already has a closing line."""
    folder = os.path.join(out, hour)
    line = dict(logged(out, hour) or {"hour": hour}, finished=True, finished_utc=_utc(), manifest_sha256=_file_sha(os.path.join(folder, "manifest.json")),
                rows_sha256=_file_sha(os.path.join(folder, "rows.jsonl")))
    return _append(out, line, lambda old: old.get("hour") == hour and bool(old.get("finished")), "hour %s already has its closing line in the log of hours" % hour)


def _jobs(models, slot, salt):
    """The order in which the endpoints of all models are started: the models, each named once per endpoint, are
    shuffled by the salt and the slot, and each place takes the next endpoint of its model in that model's own drawn
    order. Anyone who has the salt and the saved listings can rebuild it."""
    left = {e["model"]: [r["tag"] for r in e["endpoints"]] for e in models}
    places = universe.order([e["model"] for e in models for _ in e["endpoints"]], "%s|%s" % (salt, slot))
    return [[model, left[model].pop(0)] for model in places]


def plan(protocol, listings, slot, salt):
    """What a slot will send, without sending anything: per model the endpoints in the order drawn for them and every
    cell with what is not offered marked; `jobs`, the one order in which the endpoints of all models are started;
    `dropped`, the listed endpoints that cannot be measured, with the reason; the number of requests; and what it can
    cost at listed prices (`upper_usd`: every output limit used in full and nothing cached; `likely_usd`: a rough
    expectation). `salt` is the slot's salt as text."""
    models, dropped, requests, upper, likely = [], [], 0, 0.0, 0.0
    for entry in protocol["models"]:
        model = entry["id"]
        ordered = universe.order(universe.endpoints(listings[model]), "%s|%s|%s" % (salt, slot, model))
        by = {r["tag"]: r for r in ordered}
        cells = _cells(ordered)
        for cell in cells:
            if cell["skip"]:
                continue
            turns = workloads.build(cell["workload"], cell["repeat"], slot, cell["tag"], model=model, salt=salt)
            requests += len(turns)
            upper += _cost(by[cell["tag"]], turns, 1.0)
            likely += _cost(by[cell["tag"]], turns, LIKELY_OUTPUT)
        models.append({"model": model, "endpoints": ordered, "cells": cells})
        dropped += [{"model": model, "why": d["why"]} for d in universe.dropped(listings[model])]
    return {"slot": slot, "models": models, "jobs": _jobs(models, slot, salt), "dropped": dropped, "requests": requests,
            "upper_usd": round(upper, 4), "likely_usd": round(likely, 4)}


def _refusal(text):
    """What the router said when it refused a request: the provider it names, the reasons it gives for leaving the
    endpoint out, whether any of them is the paying account's own setting (the reason says so, or it points at the
    account's settings page), and whether the text is the router's own structured error at all (`router`: a JSON object
    whose `error` is an object). A text that is not JSON may be one too long to have been kept whole: the router's
    `provider_name` field is then looked for in what was kept. A name inside text a provider wrote does not count: there
    its quotes are escaped."""
    nothing = {"provider": None, "reasons": [], "account": False, "router": False}
    try:
        body = json.loads(text or "")
    except (ValueError, RecursionError):
        found = NAMED.search(text or "")
        try:
            return dict(nothing, provider=json.loads('"%s"' % found.group(1)) if found else None)
        except ValueError:
            return dict(nothing, provider=found.group(1))
    error = body.get("error") if isinstance(body, dict) else None
    if not isinstance(error, dict):
        return nothing
    meta = error.get("metadata") if isinstance(error.get("metadata"), dict) else {}
    reasons, provider = meta.get("ineligibility_reasons"), meta.get("provider_name")
    entries = [r for r in reasons if isinstance(r, dict)] if isinstance(reasons, list) else []
    account = any(str(r.get("reason")).endswith("-by-account") or "/settings" in str(r.get("configure_url") or "") for r in entries)
    return {"provider": provider if isinstance(provider, str) and provider else None, "reasons": [str(r.get("reason")) for r in entries],
            "account": account, "router": True}


def _clean(text, key):
    """Text as it may be saved: with the key and the paying account's id taken out. It is cleaned before it is cut to
    length, so that a cut never leaves part of either."""
    if not text:
        return text
    text = text.replace(key, "[key]") if key else text
    return USER_ID.sub(r"\1[account]\2", ACCOUNT_ID.sub("[account]", text))


def pause(retry_after):
    """Seconds an endpoint is left alone after it rate-limited a request: the time it asked for, within a limit. The
    refused request stays refused; it is never sent again."""
    try:
        asked = float(retry_after)
    except (TypeError, ValueError):
        return PAUSE_AFTER_429
    return min(LONGEST_PAUSE, max(0.0, asked))


def _tier(name):
    """A provider's plain tier is reported as nothing, "default" or "standard": all three are the same tier."""
    return None if name in (None, "", "default", "standard") else name


_BLANK = stream.consume([])
_NOTHING = {"request_sha": None, "status": None, "failure": None, "correct": None, "connected": None, "responded": None, "retry_after": None,
            "error_body": None, "refused_by": None, "clock_gap": None, "elapsed": None, "raw": None, "extra_calls": None,
            "served_elsewhere": False, "tier_differs": False, "price_ratio": None, "listed_usd": None}


def _base(model, row, workload, repeat, turn_index, turn, slot):
    """What names a request in its row: the slot, the endpoint as the listing gave it, and the request's place."""
    return {"slot": slot, "model": model, "tag": row["tag"], "provider": row["provider"], "variant": row["variant"], "tier": row["tier"],
            "price": row["price"], "router_status": row.get("router_status"), "workload": workload, "repeat": repeat, "turn": turn_index,
            "label": turn["label"], "case": turn.get("case"), "max_tokens": turn["max_tokens"], "started_utc": _utc_ms()}


def _unanswered(base, outcome, **more):
    """A row for a request that brought no reply to read."""
    out = dict(base, **_NOTHING)
    out.update(copy.deepcopy(_BLANK))
    out.update(outcome=outcome, **more)
    return out


def attempt(protocol, model, row, rows, workload, repeat, turn_index, turn, slot, send, key, salt):
    """Sends one request to one endpoint and returns its row. Nothing here stops the slot. A fault before a reply came
    back is this code's own: it gets a row of its own and voids the slot. A reply this code cannot read or grade is
    kept whole and counted against the endpoint that sent it, so that one endpoint's malformed reply can never take a
    slot away from all the others."""
    base = _base(model, row, workload, repeat, turn_index, turn, slot)

    def why(e):
        return _clean("%s: %s" % (type(e).__name__, e), key)[:300]

    try:
        request_sha, got, clock_gap, elapsed = _send(protocol, model, row, rows, workload, repeat, turn, slot, send, key, salt)
    except Exception as e:
        return _unanswered(base, "harness_error", detail=why(e))
    try:
        return _row(base, row, turn, got, request_sha, clock_gap, elapsed, key)
    except Exception as e:
        return _unanswered(base, "unreadable", detail=why(e), correct=False, request_sha=request_sha, status=got.get("status"),
                           failure=got.get("failure"), connected=got.get("connected"), responded=got.get("responded"), clock_gap=clock_gap,
                           elapsed=elapsed, raw=_raw(got, key))


def unsent(model, row, rows, workload, repeat, turn_index, turn, slot, salt, outcome, why):
    """The row of a request that was not sent. It names the request as any row does, carries the fingerprint of the
    request that would have been sent, and has no timings. `out_of_time`: its endpoint had used up its time in the slot.
    That is the endpoint's failed attempt: the endpoint is why the request could not be made in the slot's hour.
    `not_reached`: the slot's time for starting on endpoints was over before this endpoint's turn came. That says
    nothing about the endpoint and is set aside."""
    base = _base(model, row, workload, repeat, turn_index, turn, slot)
    return _unanswered(base, outcome, correct=False if outcome == "out_of_time" else None, detail=why,
                       request_sha=_request(model, row, rows, workload, repeat, turn, slot, salt)[1])


def _request(model, row, rows, workload, repeat, turn, slot, salt):
    """The body of one request and its fingerprint: the body without its routing instruction and with the endpoint's
    own reference replaced by zeros, so that it is the same for every endpoint of a model."""
    body = workloads.body(turn, model, universe.pin(row, rows))
    plain = {k: v for k, v in body.items() if k != "provider"}
    mark = workloads.nonce(slot, row["tag"], workload, repeat, model=model, salt=salt)
    return body, hashlib.sha256(json.dumps(plain, sort_keys=True).replace(mark, "0" * 16).encode()).hexdigest()


def _send(protocol, model, row, rows, workload, repeat, turn, slot, send, key, salt):
    """Sends one request. Returns its fingerprint, what the client handed back, how far the wall clock ran ahead of
    the running clock meanwhile, and the seconds the request took on the running clock."""
    body, request_sha = _request(model, row, rows, workload, repeat, turn, slot, salt)
    limits = protocol.get("limits") or {}
    wall, mono = _wall(), _mono()
    got = send(protocol["router"] + "/chat/completions", key, body, connect=limits.get("connect", client.CONNECT),
               idle=limits.get("idle", client.IDLE), deadline=limits.get("deadline", client.DEADLINE))
    walled, elapsed = _wall() - wall, _mono() - mono
    return request_sha, got, round(walled - elapsed, 3), round(elapsed, 3)


def _raw(got, key):
    """The lines of a reply as they came, cleaned and cut to length."""
    return _clean("\n".join(str(line) for _, line in (got.get("lines") or [])), key)[:RAW_CHARS]


def _aside(detail):
    """The verdict of a request that says nothing about the endpoint: counted neither for nor against it."""
    return {"answered": False, "correct": None, "detail": detail}


def _down(listed):
    """Whether the status the listing gave an endpoint says it was not available: a number below 0."""
    return isinstance(listed, (int, float)) and not isinstance(listed, bool) and listed < 0


def _whose(status, outcome, verdict, said, listed):
    """The outcome and verdict of a reply that was not a 200. In order: a refusal for the paying account's own setting
    is set aside. A refusal that names a provider is that provider's, passed on by the router. A 401, 402 or 403 in
    the router's own structured form that names no provider is the router refusing the paying account. Any other reply
    names no provider; the request was pinned to one endpoint with no fallback, so it counts against that endpoint
    (`rejected`), unless the listing fetched as the slot started showed the endpoint as not available: only then is it
    set aside (`router_refused`)."""
    if said["account"]:
        return "account_policy", _aside(", ".join(said["reasons"]))
    if said["provider"]:
        return ("rejected" if outcome == "account_refused" else outcome), verdict
    if status in (401, 402, 403) and said["router"]:
        return "account_refused", _aside("the router refused the paying account's key or balance (HTTP %s)" % status)
    what = "HTTP %s%s and named no provider" % (status, ": " + ", ".join(said["reasons"]) if said["reasons"] else "")
    if _down(listed):
        return "router_refused", _aside("%s; the listing fetched as the slot started showed this endpoint as not available (status %s), "
                                        "so the request is set aside" % (what, listed))
    return "rejected", dict(verdict, detail="%s: the request was pinned to this endpoint alone, so the refusal counts against it" % what)


def judge(turn, status, failure, reply, said, listed, clock_gap):
    """How one request ended and what its reply is worth, as (outcome, verdict), from what came back alone: the HTTP
    `status`, the client's own word for a `failure`, the `reply` as the stream gave it (None when the status was not
    200), what the error text `said` (see `_refusal`), the status the starting listing gave the endpoint (`listed`),
    and how far the wall clock ran ahead of the running clock meanwhile. A reply that ended well is graded against its
    `turn`; a grader that raises makes the reply unreadable, which counts against the endpoint. `_row` writes a row from
    this, and whoever holds the row can ask it again with what the row saved."""
    outcome = stream.outcome(status, failure, reply)
    verdict = {"answered": False, "correct": False, "detail": None}
    if outcome == "answered":
        try:
            verdict = workloads.check(turn, reply)
        except Exception as e:
            outcome, verdict = "unreadable", {"answered": False, "correct": False, "detail": ("%s: %s" % (type(e).__name__, e))[:300]}
        else:
            if not verdict["answered"]:
                outcome = "incomplete"
    elif outcome == "cut_off":
        verdict["detail"] = "the reply ended without finishing (finish: %s)" % reply.get("finish")
    if status not in (None, 200) and not failure:
        outcome, verdict = _whose(status, outcome, verdict, said, listed)
    if outcome == "client_failure":
        verdict = _aside("the measuring machine could not reach the router")
    if clock_gap > SUSPENDED:
        outcome, verdict = "client_suspended", _aside("the measuring machine was suspended during the request")
    return outcome, verdict


def _row(base, row, turn, got, request_sha, clock_gap, elapsed, key):
    reply = stream.consume(got["lines"]) if got["status"] == 200 else None
    said = _refusal(got.get("error_body"))
    outcome, verdict = judge(turn, got["status"], got["failure"], reply, said, row.get("router_status"), clock_gap)
    out = dict(base, request_sha=request_sha, status=got["status"], failure=got["failure"], outcome=outcome, correct=verdict["correct"],
               detail=verdict["detail"], connected=got.get("connected"), responded=got.get("responded"), retry_after=got.get("retry_after"),
               error_body=(_clean(got.get("error_body"), key) or "")[:ERROR_CHARS] or None, refused_by=said["provider"], clock_gap=clock_gap,
               elapsed=elapsed, raw=_raw(got, key) if outcome in RAW_KEPT else None, extra_calls=verdict.get("extra_calls"))
    out.update(reply or copy.deepcopy(_BLANK))
    if out.get("stream_error"):
        out["stream_error"] = dict(out["stream_error"], message=_clean(out["stream_error"].get("message"), key))
    served = out.get("served_by")
    out["served_elsewhere"] = bool(served and row["provider"] and served.lower() != row["provider"].lower())
    out["tier_differs"] = bool(reply and _tier(out.get("served_tier")) != _tier(row["tier"]))
    usage, listed = out["usage"], None
    if usage["prompt"] is not None and usage["completion"] is not None:
        cached = usage["cached"] or 0
        listed = ((usage["prompt"] - cached) * row["price"]["input"] + cached * row["price"]["cached"] + usage["completion"] * row["price"]["output"]) / 1e6
    out["listed_usd"] = None if listed is None else round(listed, 8)
    out["price_ratio"] = round(out["charged_usd"] / listed, 4) if listed and out.get("charged_usd") is not None else None
    return out


def _spent(made, row, turn):
    """What a request counts for towards the spending limit: the charge; where nobody reported one, the listed price of
    the tokens it reported; where it reported neither and a reply came, the most the request could have cost. An
    unreported charge can therefore never keep the limit from being reached."""
    for value in (made.get("charged_usd"), made.get("listed_usd")):
        if isinstance(value, (int, float)) and not isinstance(value, bool) and value == value and 0 <= value < float("inf"):
            return float(value)
    return _cost(row, [turn], 1.0) if made.get("status") == 200 else 0.0


def used_up(hung, hangs, used, budget):
    """Why an endpoint is sent nothing more in this slot, or None while it still is: `hung` of its requests in a row
    have ended at the idle or the deadline limit and `hangs` are allowed, or it has used `used` seconds and `budget`
    are allowed."""
    if hung >= hangs:
        return "not sent: the endpoint's last %d requests in a row ended at the idle or the deadline limit" % hangs
    if used >= budget:
        return "not sent: the endpoint had used %d seconds of the slot and %d are its limit" % (used, budget)
    return None


def transport_bursts(rows):
    """The moments at which the measuring machine's own connection broke, worked out from rows alone: every run of at
    least BURST_REQUESTS requests that failed by a transport error within BURST_SECONDS of the first of them, at
    BURST_PROVIDERS providers or more. A request broke when it was sent plus the seconds it took (`started_utc` and
    `elapsed`). Each burst is given as when it began, how many requests it cut and at how many providers."""
    cuts = sorted((round((_seconds(r.get("started_utc")) + r["elapsed"]) * 1000), str(r.get("provider"))) for r in rows
                  if r.get("failure") == "transport" and _seconds(r.get("started_utc")) is not None and isinstance(r.get("elapsed"), (int, float)))
    out, i = [], 0
    while i < len(cuts):
        near = [c for c in cuts[i:] if c[0] - cuts[i][0] <= BURST_SECONDS * 1000]
        providers = len({name for _, name in near})
        burst = len(near) >= BURST_REQUESTS and providers >= BURST_PROVIDERS
        if burst:
            at = datetime.datetime.fromtimestamp(cuts[i][0] // 1000, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.")
            out.append({"at_utc": at + "%03dZ" % (cuts[i][0] % 1000), "requests": len(near), "providers": providers})
        i += len(near) if burst else 1
    return out


def _vantage(protocol):
    """Where the slot was measured from, in general terms: what the protocol states, and the machine's own clock offset."""
    offset = datetime.datetime.now().astimezone().utcoffset()
    return {"stated": protocol.get("vantage"), "utc_offset_hours": None if offset is None else round(offset.total_seconds() / 3600, 2)}


def voids(manifest):
    """The reasons a slot is void, or an empty list. A void slot stays on record and is left out of every table: in it
    the measuring side failed, so its numbers say nothing reliable about any endpoint. Everything is worked out from the
    manifest alone, so a reader can check it, and a slot that was killed before it could say how it ended is void too."""
    out, seen = [], manifest.get("outcomes") or {}
    if manifest.get("state") != "complete":
        out.append("the slot did not finish (%s)" % (manifest.get("error") or manifest.get("state")))
    if seen.get("client_suspended"):
        out.append("the measuring machine was suspended during %d requests" % seen["client_suspended"])
    if seen.get("client_failure"):
        out.append("the measuring machine could not reach the router for %d requests" % seen["client_failure"])
    bursts = [b for b in manifest.get("transport_bursts") or [] if isinstance(b, dict)]
    if bursts:
        out.append("the measuring machine's own connection broke (%s requests to %s providers failed by a transport error within %d seconds, at %s%s)" % (
            bursts[0].get("requests"), bursts[0].get("providers"), BURST_SECONDS, bursts[0].get("at_utc"),
            "; %d more such moments after it" % (len(bursts) - 1) if len(bursts) > 1 else ""))
    total = sum(n for n in seen.values() if isinstance(n, int))
    if seen.get("unreadable", 0) > UNREADABLE_SHARE * total and len(manifest.get("unreadable_providers") or []) >= UNREADABLE_PROVIDERS:
        out.append("the measuring code could not read %d of %d replies from %d providers: too many, from too many, to be the endpoints' doing"
                   % (seen["unreadable"], total, len(manifest["unreadable_providers"])))
    # a slot started when its command was stamped and when its first request was about to leave: both must be in time
    begins, finished = _hour(manifest.get("slot")), _seconds(manifest.get("finished_utc"))
    starts = [t for t in (_seconds(manifest.get("started_utc")), _seconds(manifest.get("first_request_utc"))) if t is not None]
    if not manifest.get("pilot") and begins is not None:
        if starts and not (0 <= min(starts) - begins and max(starts) - begins < 3600):
            out.append("the slot was started in another hour than its own")
        elif starts and max(starts) - begins > START_WITHIN:
            out.append("the slot started %d seconds after its hour began; %d are allowed" % (max(starts) - begins, START_WITHIN))
        if finished is not None and finished - begins >= 3600:
            out.append("the slot ran past its hour")
    if seen.get("account_refused") or manifest.get("stopped") == REFUSED_US:
        out.append("%s (%d requests)" % (REFUSED_US, seen.get("account_refused", 0)))
    if seen.get("harness_error"):
        out.append("%d requests failed inside the measuring code" % seen["harness_error"])
    if manifest.get("stopped") == SPENT:
        out.append("the spending limit stopped the slot before every endpoint had its requests")
    if seen.get("account_policy") and not manifest.get("pilot"):
        out.append("the paying account's own settings kept %d requests from being sent: a published slot is run from an account "
                   "that excludes no endpoint" % seen["account_policy"])
    return out


def _save(folder, manifest):
    tmp = os.path.join(folder, "manifest.json.tmp")
    with open(tmp, "w") as f:
        json.dump(manifest, f, indent=1)
    os.replace(tmp, os.path.join(folder, "manifest.json"))


def _admit(protocol, planned, slot, salt, max_usd):
    """The spending limit of a slot that is not a pilot, once everything that must hold before it starts does; refused
    otherwise. The protocol is frozen with everything stated; the hour is inside its window and the hour's salt makes
    it a slot; the limit is the protocol's, not the runner's; and it covers the most the slot can cost at listed
    prices, so that the limit cannot cut a slot short."""
    why = unfrozen(protocol)
    if why:
        raise Refused(why)
    if not in_window(protocol, slot):
        raise Refused("hour %s is outside the protocol's window (%s hours from %s)" % (slot, protocol["window"]["hours"], protocol["window"]["first_hour"]))
    drawn = draw(salt, protocol["draw_of"])
    if drawn["value"] % drawn["of"]:
        raise Refused("hour %s is not a slot: its salt draws %d, which %d does not divide" % (slot, drawn["value"], drawn["of"]))
    limit = float(protocol["max_usd_per_slot"])
    if max_usd is not None and float(max_usd) != limit:
        raise Refused("the spending limit of a slot is the protocol's ($%.2f) and cannot be set by the runner" % limit)
    if limit < planned["upper_usd"]:
        raise Refused("the protocol's spending limit of $%.2f is below what this slot can cost at listed prices ($%.2f): it would cut the "
                      "slot short" % (limit, planned["upper_usd"]))
    return limit


def run_slot(protocol, listings, slot, key, out, salt, send=client.send, max_usd=None, pilot=False, sleep=time.sleep, started=None, on_start=None):
    """Runs one slot and writes `rows.jsonl`, `manifest.json` and the router listings it used under `out/<slot>/`.
    `salt` is what `fetch_salt` returned. `started` is when the command was started, when that was before this call.
    Everything that can refuse the slot is checked before anything is written or sent, the lateness of the first
    request last; `on_start` is then called once, before the first request. The slot ends inside its hour: no endpoint
    is started after second `start_by` of the hour (for a pilot, which is not tied to an hour: of the pilot), and a
    started endpoint runs for at most its budget and one request."""
    folder = os.path.join(out, slot)
    if os.path.exists(folder):
        raise Refused("slot %s already has a folder: a slot is run once and never again" % slot)
    if (logged(out, slot) or {}).get("started"):
        raise Refused("the log of hours shows slot %s as started: a slot is run once and never again" % slot)
    cutoff = start_by(protocol)
    planned = plan(protocol, listings, slot, salt["value"])
    if not pilot:
        max_usd = _admit(protocol, planned, slot, salt, max_usd)
    first = _utc()
    if not pilot and late(slot, first):
        raise Refused(late(slot, first))
    zero = _mono() - (0.0 if pilot else _seconds(first) - _hour(slot))    # what the running clock showed when the hour began
    too_late = "not sent: the time for starting on an endpoint, the first %d seconds of the %s, was over before this endpoint's turn came" % (
        cutoff, "pilot" if pilot else "hour")
    if on_start:
        on_start()
    try:
        os.makedirs(os.path.join(folder, "listings"))
    except FileExistsError:
        raise Refused("slot %s already has a folder: a slot is run once and never again" % slot)
    saved = {}
    for model, listing in listings.items():
        text = json.dumps(listing)
        with open(os.path.join(folder, "listings", model.replace("/", "__") + ".json"), "w") as f:
            f.write(text)
        saved[model] = hashlib.sha256(text.encode()).hexdigest()
    gap, hangs = float(protocol.get("turn_gap", TURN_GAP)), int(protocol.get("endpoint_hangs", ENDPOINT_HANGS))
    budget = float(protocol.get("endpoint_budget", ENDPOINT_BUDGET))
    lock = threading.Lock()
    state = {"usd": 0.0, "spent": 0.0, "requests": 0, "stopped": None, "outcomes": {}, "unreadable": set(), "cuts": [], "missed": set()}
    not_run = []
    manifest = {"slot": slot, "pilot": bool(pilot), "state": "running", "started_utc": started or first, "first_request_utc": first, "finished_utc": None,
                "salt": salt, "draw": None if pilot else draw(salt, protocol["draw_of"]),
                "protocol_sha": _sha(protocol), "code_sha": code_sha(), "document_sha": document_sha(), "operator": protocol.get("operator"),
                "python": platform.python_version(), "system": platform.system(),
                "vantage": _vantage(protocol), "parallel": protocol.get("parallel", PARALLEL), "turn_gap": gap, "endpoint_hangs": hangs, "endpoint_budget": budget,
                "endpoint_start_by": cutoff,
                "order": {e["model"]: [r["tag"] for r in e["endpoints"]] for e in planned["models"]}, "jobs": planned["jobs"],
                "look_alikes": {e["model"]: universe.siblings(e["endpoints"]) for e in planned["models"]},
                "dropped_endpoints": planned["dropped"], "listings_sha256": saved,
                "planned_requests": planned["requests"], "max_usd": max_usd, "requests": 0, "outcomes": {}, "charged_usd": 0.0,
                "spent_usd": 0.0, "stopped": None, "error": None, "transport_bursts": [], "rows_sha256": None, "void": [], "not_run": [],
                "not_reached": []}
    manifest["void"] = voids(manifest)  # until the slot says it finished, it has not
    _save(folder, manifest)
    try:
        with open(os.path.join(folder, "rows.jsonl"), "w") as sink:
            def record(made, row, turn):
                """Writes one row and counts it. Returns whether the slot has ended for everybody."""
                with lock:
                    sink.write(json.dumps(made) + "\n")
                    sink.flush()
                    state["usd"] += made.get("charged_usd") or 0.0
                    state["spent"] += _spent(made, row, turn)
                    state["requests"] += 1
                    state["outcomes"][made["outcome"]] = state["outcomes"].get(made["outcome"], 0) + 1
                    if made["outcome"] == "unreadable":
                        state["unreadable"].add(str(row["provider"]))
                    if made.get("failure") == "transport":
                        state["cuts"].append({name: made.get(name) for name in ("failure", "started_utc", "elapsed", "provider")})
                    if made["outcome"] == "account_refused":
                        state["stopped"] = REFUSED_US
                    return state["stopped"] in (REFUSED_US, INTERRUPTED)

            def leave(at, gap):
                """Leaves an endpoint alone for as long as it must be before its next request: the pause a rate limit
                asked for, then the gap between two turns. Returns why the request is then not sent, or None when it
                is. The endpoint's time is looked at before each wait and after the last, so nothing is waited for
                once it is used up, and a request that is sent starts inside the budget."""
                for wait in (0.0, at["owed"], gap):
                    if wait:
                        sleep(wait)
                    why = used_up(at["hung"], hangs, _mono() - at["began"], budget)
                    if why:
                        return ("out_of_time", why)
                at["owed"] = 0.0
                return None

            def endpoint(model, row, rows, cells, began):
                """Every request of one endpoint of one model, one at a time, in the fixed order of the workloads.
                `began` is what the running clock showed when the endpoint's turn came."""
                at = {"began": began, "hung": 0, "owed": 0.0}
                done = ("not_reached", too_late) if began - zero > cutoff else None
                if done:
                    with lock:
                        state["missed"].add((model, row["tag"]))
                for cell in cells:
                    if cell["skip"]:
                        with lock:
                            not_run.append({"model": model, "tag": row["tag"], "workload": cell["workload"], "repeat": cell["repeat"], "why": cell["skip"]})
                        continue
                    with lock:
                        if state["stopped"] is None and max_usd is not None and state["spent"] >= max_usd:
                            state["stopped"] = SPENT
                        halted = state["stopped"]
                        if halted:
                            not_run.append({"model": model, "tag": row["tag"], "workload": cell["workload"], "repeat": cell["repeat"], "why": halted})
                    if halted:
                        continue
                    turns = workloads.build(cell["workload"], cell["repeat"], slot, row["tag"], model=model, salt=salt["value"])
                    answered = False
                    for i, turn in enumerate(turns):
                        if turn["label"] == "cached_turn" and not answered:
                            turn = dict(turn, label="long_context")  # no earlier turn of this session was answered: there is nothing cached to read
                        done = done or leave(at, gap if i else 0.0)  # the gap: a cache written by the turn before needs a moment before it can be read
                        if done:
                            made = unsent(model, row, rows, cell["workload"], cell["repeat"], i, turn, slot, salt["value"], *done)
                        else:
                            made = attempt(protocol, model, row, rows, cell["workload"], cell["repeat"], i, turn, slot, send, key, salt["value"])
                            at["hung"] = at["hung"] + 1 if made.get("failure") == "timeout" else 0
                            at["owed"] = pause(made.get("retry_after")) if made.get("status") == 429 else 0.0
                        answered = answered or made["outcome"] == "answered"
                        if record(made, row, turn):
                            break

            by = {e["model"]: (e, {r["tag"]: r for r in e["endpoints"]}) for e in planned["models"]}
            queue = iter(planned["jobs"])

            def take():
                """The next endpoint in the drawn order and what the running clock showed when its turn came. Both in
                one step, so the clock is read in that order and the endpoints not reached are the last of it."""
                with lock:
                    return next(queue, None), _mono()

            def worker():
                """Takes one endpoint after another until none is left."""
                try:
                    while True:
                        job, began = take()
                        if job is None:
                            return
                        entry, rows_by_tag = by[job[0]]
                        endpoint(job[0], rows_by_tag[job[1]], entry["endpoints"], [c for c in entry["cells"] if c["tag"] == job[1]], began)
                except BaseException:
                    with lock:
                        state["stopped"] = state["stopped"] or INTERRUPTED
                    raise

            workers = protocol.get("parallel", PARALLEL)
            with ThreadPoolExecutor(max_workers=workers) as pool:
                try:
                    for running in [pool.submit(worker) for _ in range(workers)]:
                        running.result()
                except BaseException:
                    with lock:
                        state["stopped"] = state["stopped"] or INTERRUPTED
                    raise
        manifest["state"] = "complete"
    except BaseException as e:
        manifest["state"], manifest["error"] = "failed", _clean("%s: %s" % (type(e).__name__, e), key)[:300]
        raise
    finally:
        manifest.update(finished_utc=_utc(), requests=state["requests"], outcomes=state["outcomes"], charged_usd=round(state["usd"], 6),
                        spent_usd=round(state["spent"], 6), stopped=state["stopped"], not_run=not_run,
                        unreadable_providers=sorted(state["unreadable"]), transport_bursts=transport_bursts(state["cuts"]),
                        not_reached=[{"model": model, "tag": tag} for model, tag in planned["jobs"] if (model, tag) in state["missed"]],
                        rows_sha256=_file_sha(os.path.join(folder, "rows.jsonl")))
        manifest["void"] = voids(manifest)
        _save(folder, manifest)
    return manifest


def fetch_listing(router, model):
    """The router's public list of endpoints for a model. No key is needed or sent."""
    req = urllib.request.Request("%s/models/%s/endpoints" % (router, model), headers={"User-Agent": client.AGENT, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read().decode("utf-8"))


def fetch_listings(protocol, fetch=None):
    """The router's listing of every model of the protocol, fetched now. Refused when one cannot be fetched or is not
    a listing, which is also what happens when the router no longer has a model: a slot measures every model of the
    protocol or does not run."""
    out = {}
    for entry in protocol["models"]:
        model = entry["id"]
        try:
            out[model] = (fetch or fetch_listing)(protocol["router"], model)
        except Exception as e:
            raise Refused(("the router's listing of %s could not be fetched (%s: %s)" % (model, type(e).__name__, e))[:300])
        try:
            universe.endpoints(out[model])
        except Exception as e:
            raise Refused(("the router's listing of %s cannot be read (%s: %s)" % (model, type(e).__name__, e))[:300])
    return out


def balance(router, key):
    """Dollars left on the account the key belongs to, or None when it cannot be read."""
    req = urllib.request.Request(router + "/credits", headers={"User-Agent": client.AGENT, "Authorization": "Bearer " + key})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            data = json.loads(r.read().decode("utf-8")).get("data") or {}
        return float(data["total_credits"]) - float(data["total_usage"])
    except Exception:
        return None


def _funded(left, limit, floor_usd):
    """Refused unless the account holds a slot's spending limit and the floor beside it."""
    if left is None or left - limit < floor_usd:
        raise Refused("the account balance %s: a slot starts only when the account holds its spending limit and the floor, so that it "
                      "cannot run dry halfway" % ("could not be read" if left is None else "of $%.2f is too low" % left))


def current_slot():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H")


def wait_for_salt(slot, patience=90.0, every=5.0, fetch=None, sleep=time.sleep, clock=time.monotonic):
    """The slot's salt, waiting for it when the slot has only just begun: the beacon makes the slot's round up to half a
    minute after the hour."""
    until = clock() + patience
    while True:
        try:
            return (fetch or fetch_salt)(slot)
        except Refused:
            if clock() + every > until:
                raise
            sleep(every)


def hourly(protocol, out, key, floor_usd=0.0, salt=None, listing=None, credit=None, **slot):
    """What the command that is started every hour does for the hour it is started in. It fetches the hour's salt and
    writes the hour's line in the log of hours under `out`: the draw (`value` is the number drawn itself, `of` the
    protocol's `draw_of`, and the hour is due when `of` divides `value`), whether the hour is inside the protocol's
    window, whether a slot was started, and the error when something kept the draw from being fetched (`due` is then
    null) or a due slot from starting. Only an hour that is due and inside the window gets a slot. The line of an hour
    whose slot starts is written before the first request, so a slot that dies has left its trace; when the slot has
    ended, however it ended, a closing line with the digests of its manifest and rows follows. Returns the hour's line
    and the slot's manifest, or None for the manifest when no slot ran. Refused, with nothing written, under a protocol
    no slot can run under and for an hour that already has its line. `salt`, `listing` and `credit` stand in for the
    fetches; whatever else is given goes to `run_slot`."""
    started = _utc()
    hour = started[:13]
    if unfrozen(protocol):
        raise Refused(unfrozen(protocol))
    if logged(out, hour):
        raise Refused("hour %s already has a line in the log of hours: an hour is checked once and a slot is run once" % hour)
    line = {"hour": hour, "round": beacon_round(hour), "signature": None, "salt": None, "value": None, "of": protocol["draw_of"], "due": None,
            "checked_utc": started, "in_window": in_window(protocol, hour), "started": False, "error": None}
    try:
        got = (salt or wait_for_salt)(hour)
    except Refused as e:
        return log_hour(out, dict(line, error=str(e))), None
    drawn = draw(got, protocol["draw_of"])
    line.update(round=got.get("round"), signature=got.get("signature"), salt=got["value"], value=drawn["value"], due=drawn["value"] % drawn["of"] == 0)
    if not (line["due"] and line["in_window"]):
        return log_hour(out, line), None
    begun = []

    def begin():
        begun.append(log_hour(out, dict(line, started=True)))

    try:
        if late(hour, started):
            raise Refused(late(hour, started))
        if not key:
            raise Refused("OPENROUTER_API_KEY is not set")
        found = fetch_listings(protocol, listing)
        _funded((credit or balance)(protocol["router"], key), float(protocol["max_usd_per_slot"]), floor_usd)
        manifest = run_slot(protocol, found, hour, key, out, got, started=started, on_start=begin, **slot)
    except Refused as e:
        if begun:
            raise
        return log_hour(out, dict(line, error=str(e))), None
    finally:
        if begun:
            log_finish(out, hour)
    return begun[0], manifest


def _protocol(path, models):
    with open(path) as f:
        protocol = json.load(f)
    if models:
        protocol = dict(protocol, models=protocol["models"][:models])
    return protocol


def _summary(slot, manifest):
    missed = manifest.get("not_reached") or []
    return "slot %s: %d of %d requests, charged $%.4f, outcomes %s%s%s%s" % (
        slot, manifest["requests"], manifest["planned_requests"], manifest["charged_usd"], json.dumps(manifest["outcomes"], sort_keys=True),
        ", %d of %d endpoints not reached" % (len(missed), len(manifest["jobs"])) if missed else "",
        ", stopped: " + manifest["stopped"] if manifest["stopped"] else "", "\nVOID: " + "; ".join(manifest["void"]) if manifest["void"] else "")


def _every_hour(a, here):
    """The command line's one way to a slot that is not a pilot: the hour is the current one, the models and the
    spending limit are the protocol's, and whether anything runs is the draw's to say. It is safe to start every hour."""
    given = [flag for flag, value in (("--slot", a.slot is not None), ("--models", bool(a.models)), ("--max-usd", a.max_usd is not None)) if value]
    if given:
        print("%s: for a pilot only. A slot that is not a pilot runs in the current hour, on every model of the protocol, under the "
              "protocol's spending limit" % ", ".join(given), file=sys.stderr)
        return 2
    try:
        line, manifest = hourly(_protocol(a.protocol, 0), a.out or os.path.join(here, "data", "slots"), os.environ.get("OPENROUTER_API_KEY"),
                                floor_usd=a.floor_usd)
    except Refused as e:
        print("refused: %s" % e, file=sys.stderr)
        return 2
    if line["error"]:
        print("hour %s: %s: %s" % (line["hour"], "its draw could not be fetched" if line["due"] is None else "it is a slot and did not start", line["error"]),
              file=sys.stderr)
        return 2
    if manifest:
        print(_summary(line["hour"], manifest))
    elif not line["due"]:
        print("hour %s is not a slot: its salt draws %s, which %s does not divide" % (line["hour"], line["value"], line["of"]))
    else:
        print("hour %s was drawn and is outside the window of the protocol: nothing to run" % line["hour"])
    return 0


def main(argv=None):
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    p = argparse.ArgumentParser(prog="provbench")
    sub = p.add_subparsers(dest="cmd", required=True)
    for name in ("plan", "run"):
        s = sub.add_parser(name)
        s.add_argument("--protocol", default=os.path.join(here, "protocol.json"))
        s.add_argument("--slot", default=None, help="plan and pilot only: UTC hour, YYYY-MM-DDTHH; default: the current hour")
        s.add_argument("--models", type=int, default=0, help="plan and pilot only: the first N models of the protocol, in its order")
    r = sub.choices["run"]
    r.add_argument("--out", default=None)
    r.add_argument("--max-usd", type=float, default=None, help="a pilot's spending limit; any other slot's is the protocol's")
    r.add_argument("--floor-usd", type=float, default=0.0, help="refuse to start unless the account holds the spending limit and this much more")
    r.add_argument("--pilot", action="store_true", help="a trial outside the draw; saved apart and never part of the results")
    a = p.parse_args(argv)
    if a.cmd == "run" and not a.pilot:
        return _every_hour(a, here)
    if a.cmd == "run" and a.max_usd is None:
        print("a pilot needs --max-usd", file=sys.stderr)
        return 2
    protocol = _protocol(a.protocol, a.models)
    slot = a.slot or current_slot()
    try:
        found = fetch_listings(protocol)
    except Refused as e:
        print("refused: %s" % e, file=sys.stderr)
        return 2
    try:
        salt = wait_for_salt(slot) if a.cmd == "run" else fetch_salt(slot)
    except Refused as e:
        if a.cmd != "plan":
            print("refused: %s" % e, file=sys.stderr)
            return 2
        salt = {"value": "not yet made"}
        print("the slot's salt does not exist yet, so the order below is not the real one; the counts and costs are")
    if a.cmd == "plan":
        planned = plan(protocol, found, slot, salt["value"])
        for e in planned["models"]:
            cells = [c for c in e["cells"] if not c["skip"]]
            print("%s: %d endpoints, %d cells, %d not offered" % (e["model"], len(e["endpoints"]), len(cells), len(e["cells"]) - len(cells)))
        for d in planned["dropped"]:
            print("%s: not measured: %s" % (d["model"], d["why"]))
        print("slot %s: %d requests; at listed prices at most $%.2f, likely about $%.2f" % (slot, planned["requests"], planned["upper_usd"], planned["likely_usd"]))
        return 0
    key = os.environ.get("OPENROUTER_API_KEY")
    if not key:
        print("OPENROUTER_API_KEY is not set", file=sys.stderr)
        return 2
    try:
        _funded(balance(protocol["router"], key), a.max_usd, a.floor_usd)
        manifest = run_slot(protocol, found, slot, key, a.out or os.path.join(here, "data", "pilot"), salt, max_usd=a.max_usd, pilot=True)
    except Refused as e:
        print("refused: %s" % e, file=sys.stderr)
        return 2
    print(_summary(slot, manifest))
    return 0


if __name__ == "__main__":
    sys.exit(main())
