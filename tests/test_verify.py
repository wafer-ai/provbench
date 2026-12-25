import calendar
import contextlib
import hashlib
import io
import json
import math
import os
import shutil
import tempfile
import time
import unittest

from unittest import mock

from provbench import client, run, universe, verify, workloads
from tests import answers

SLOT = "2027-01-11T05"
MODEL = "a/m"
PROTOCOL = {"version": 4, "status": "frozen", "router": "http://router.invalid/api/v1", "models": [{"id": MODEL, "rank": 1}], "draw_of": 12,
            "release_day": "2026-12-28", "window": {"first_hour": "2027-01-11T00", "hours": 336}, "operator": {"name": "Alpha Inc", "tags": ["alpha"]},
            "vantage": "a rented machine in a named data centre", "max_usd_per_slot": 20.0, "turn_gap": 2.0, "endpoint_budget": 600,
            "source": "Source: the router's public ranking, as of X"}
TAGS = ("alpha", "alpha/fast", "beta")
FIRST = 41.25     # seconds into its hour at which a slot's first request leaves
# one worker, and an endpoint may use 1,500 seconds: with requests of 100 seconds the last endpoint of three is not reached, with requests of 280 the last two
SLOW = dict(PROTOCOL, parallel=1, endpoint_budget=1500)
CHARGE = 0.0014   # dollars the stand-in router charges for a reply: the listed price of the tokens it reports
# the beacon's own round for the hour of the third trial (2026-12-25T03): public values, kept here to pin the derivation
ROUND = {"round": 6757886, "randomness": "14634cba5dbe3e8fb6424db073c180f3344748faa3ae5f78e3a0327c167ad0d2",
         "signature": "8430004a6458471d280d206209d758cd1e0b7a28787981e7f36503f8945c6385c18067b4f5b11f95da72bcd3fb5b69070c772919a7b4af1802455a9285889a8b"
                      "1e717c3c0134bc514a4b12929fc740b2da23a93bc8a1d6c05cd8ddb2f7df6591"}


def signature(hour, due=True, of=12):
    """A stand-in beacon signature for an hour, searched so that its salt makes the hour due, or not due."""
    i = 0
    while True:
        text = hashlib.sha256(("%s|%d" % (hour, i)).encode()).hexdigest() * 3
        if (verify.drawn(verify.salt_of(text)) % of == 0) == due:
            return text
        i += 1


def listing(tags=TAGS):
    """The router's listing of the model. An endpoint whose tag begins with `plain` lists no feature: it is sent only the requests that need none."""
    return {"data": {"endpoints": [{"tag": t, "provider_name": t.split("/")[0].title(), "quantization": "fp8", "service_tier": None, "status": 0,
                                    "context_length": 100000, "supported_parameters": [] if t.startswith("plain") else ["tools", "structured_outputs"],
                                    "pricing": {"prompt": "0.000001", "completion": "0.000002", "input_cache_read": "0.0000001"}} for t in tags]}}


def hour_line(hour, due=True, of=12):
    text = signature(hour, due, of)
    salt = verify.salt_of(text)
    return {"hour": hour, "round": run.beacon_round(hour), "signature": text, "salt": salt, "value": verify.drawn(salt), "of": of,
            "due": due, "checked_utc": hour + ":00:31Z"}


def forged_line(hour, due=False, of=12):
    """A line of the hours log with a signature the beacon never gave, whose salt and draw agree with it all the same."""
    text = signature(hour + "|made up", due, of)
    salt = verify.salt_of(text)
    return dict(hour_line(hour), signature=text, salt=salt, value=verify.drawn(salt), due=due)


def router_id(sent, after=1):
    """An id as the router gives a reply: `gen-`, the router's own clock in whole seconds, and letters. `sent` is the
    row's own sending time as text; the id is stamped `after` seconds later."""
    return "gen-%d-Ab3dEf" % (calendar.timegm(time.strptime(sent[:19], "%Y-%m-%dT%H:%M:%S")) + after)


def stamp(slot, seconds):
    """The moment `seconds` into the slot's hour, written as a row writes the time its request was sent."""
    whole, part = divmod(int(round(seconds * 1000)), 1000)
    return "%s:%02d:%02d.%03dZ" % (slot, whole // 60, whole % 60, part)


def streamed(provider, sent, pieces, finish="stop", failure=None, more=()):
    """What the client hands back for a reply that came as a stream: it opens with the router's id for the reply, gives
    `pieces` one after another, ends with `finish` (None: the stream just stops), and states its counts and its charge.
    `more` are further events, as the router sends them."""
    head = {"id": router_id(sent), "provider": provider}
    usage = {"prompt_tokens": 1000, "completion_tokens": 200, "cost": CHARGE, "is_byok": False, "prompt_tokens_details": {"cached_tokens": 0},
             "completion_tokens_details": {"reasoning_tokens": 0}}
    events = [(0.3, dict(head, choices=[{"delta": {"role": "assistant", "content": ""}}]))]
    events += [(0.5 + 1.3 * i / max(1, len(pieces) - 1), dict(head, choices=[{"delta": piece}])) for i, piece in enumerate(pieces)]
    events += [(1.85, dict(head, choices=[{"delta": {}, "finish_reason": finish}]))] if finish else []
    events += [(1.9, dict(head, **event)) for event in more] + [(1.9, dict(head, choices=[], usage=usage))]
    return {"status": 200, "failure": failure, "connected": 0.05, "responded": 0.2, "retry_after": None, "error_body": None,
            "lines": [(t, "data: " + json.dumps(event)) for t, event in events] + ([] if failure else [(1.9, "data: [DONE]")])}


def right(turn):
    """The pieces of the right answer to one turn, and how such a reply ends."""
    expect = turn["expect"]
    if "tool" in expect:
        text = json.dumps(answers.arguments(turn))
        return [{"tool_calls": [{"index": 0, "function": {"name": expect["tool"], "arguments": text[:len(text) // 2]}}]},
                {"tool_calls": [{"index": 0, "function": {"arguments": text[len(text) // 2:]}}]}], "tool_calls"
    text = json.dumps(answers.structured(turn)) if "schema" in expect else expect["contains"] if "contains" in expect else "word " * (expect["min_words"] + 90)
    return [{"content": text[:len(text) // 2]}, {"content": text[len(text) // 2:]}], "stop"


def replied(turn, provider, sent):
    """What the client hands back for a healthy endpoint's reply to one turn: the right answer in two pieces."""
    return streamed(provider, sent, *right(turn))


def refusal(status, provider=None, reasons=(), message="Provider returned error"):
    """What the client hands back when a request is refused with `status`: the router's own structured error, which
    names the provider when the refusal is a provider's and gives its reasons when it left the endpoint out itself."""
    meta = dict({"provider_name": provider} if provider else {}, **({"ineligibility_reasons": [{"reason": r, "endpoint_count": 1} for r in reasons]} if reasons else {}))
    return {"status": status, "failure": None, "connected": 0.05, "responded": 0.3, "retry_after": None, "lines": [],
            "error_body": json.dumps({"error": {"message": message, "code": status, "metadata": meta}})}


def refused(provider):
    """What the client hands back when the endpoint's provider rate-limits a request: the router passes the refusal on and names the provider."""
    return refusal(429, provider)


def unreachable():
    """What the client hands back when the measuring machine could not reach the router at all."""
    return {"status": None, "failure": "connect", "connected": None, "responded": None, "retry_after": None, "lines": [], "error_body": None}


def made_rows(slot, salt, tags=TAGS, protocol=PROTOCOL, took=2.0):
    """Every request of one slot as its row, each built by the runner's own row code from what a stand-in endpoint
    replied, on the schedule the runner's pool of workers gives: the endpoints are taken in the one order the salt
    draws by as many workers as the protocol has, each endpoint's requests go one after another, `took` seconds each,
    with the gap between two turns of a session, an endpoint that has used its time is sent nothing more, and an
    endpoint whose turn comes after the slot's time for starting is not reached. The first endpoint's second request is
    rate-limited. The rows are in the order in which their requests ended."""
    listed = universe.endpoints(listing(tags))
    by = {e["tag"]: e for e in listed}
    workers, gap, hangs = protocol.get("parallel", run.PARALLEL), float(protocol.get("turn_gap", run.TURN_GAP)), int(protocol.get("endpoint_hangs", run.ENDPOINT_HANGS))
    budget, cutoff = float(protocol.get("endpoint_budget", run.ENDPOINT_BUDGET)), run.start_by(protocol)
    too_late = "not sent: the time for starting on an endpoint, the first %d seconds of the hour, was over before this endpoint's turn came" % cutoff
    free, out = [FIRST] * workers, []
    for n, (model, tag) in enumerate(drawn_order(slot, salt, tags)[1]):
        began = min(free)
        e, t, owed, sent = by[tag], began, 0.0, 0
        done = ("not_reached", too_late) if began > cutoff else None
        for name in [name for name in workloads.NAMES if universe.supports(e, workloads.needs(name))]:
            for repeat in range(workloads.REPEATS[name]):
                answered = False
                for i, turn in enumerate(workloads.build(name, repeat, slot, tag, model=model, salt=salt)):
                    if turn["label"] == "cached_turn" and not answered:
                        turn = dict(turn, label="long_context")
                    for wait in (0.0, owed, gap if i else 0.0) if not done else ():
                        t += wait
                        why = run.used_up(0, hangs, t - began, budget)
                        if why:
                            done = ("out_of_time", why)
                            break
                    if done:
                        row = dict(run.unsent(model, e, listed, name, repeat, i, turn, slot, salt, *done), started_utc=stamp(slot, t))
                    else:
                        limited, at = (n, sent) == (0, 1), stamp(slot, t)
                        base = dict(run._base(model, e, name, repeat, i, turn, slot), started_utc=at)
                        row = run._row(base, e, turn, refused(e["provider"]) if limited else replied(turn, e["provider"], at),
                                       run._request(model, e, listed, name, repeat, turn, slot, salt)[1], 0.0, 0.3 if limited else took, None)
                        t += row["elapsed"]
                        owed, sent = run.pause(row["retry_after"]) if row["status"] == 429 else 0.0, sent + 1
                    answered = answered or row["outcome"] == "answered"
                    out.append((t, n, len(out), row))
        free[free.index(began)] = t
    return [row for _, _, _, row in sorted(out, key=lambda made: made[:3])]


def drawn_order(slot, salt, tags=TAGS):
    """(the endpoints of the model in the order the salt draws for them, the one order all endpoints are started in)."""
    order = [r["tag"] for r in universe.order(universe.endpoints(listing(tags)), "%s|%s|%s" % (salt, slot, MODEL))]
    return order, run._jobs([{"model": MODEL, "endpoints": [{"tag": tag} for tag in order]}], slot, salt)


NAMED = ("slot", "model", "tag", "provider", "variant", "tier", "price", "router_status", "workload", "repeat", "turn", "label", "case", "max_tokens", "started_utc")


def unsend(row, outcome, why, at=None):
    """Puts in a row's place the row the runner writes for the same request when it is not sent: one that names the
    request, carries its fingerprint (but for a fault inside the measuring code, which leaves none), and has no reply
    and no timings."""
    base = {name: row.get(name) for name in NAMED}
    made = run._unanswered(dict(base, started_utc=at or base["started_utc"]), outcome, correct=False if outcome == "out_of_time" else None, detail=why,
                           request_sha=None if outcome == "harness_error" else row["request_sha"])
    row.clear()
    row.update(made)


def resend(row, got, elapsed=0.3, clock_gap=0.0, salt=None):
    """Puts in a row's place the row the runner writes for the same request when the client hands back `got`."""
    listed = {name: row.get(name) for name in ("tag", "provider", "variant", "tier", "price", "router_status")}
    turns = workloads.build(row["workload"], row["repeat"], row["slot"], row["tag"], model=row["model"], salt=salt or hour_line(row["slot"])["salt"])
    made = run._row({name: row.get(name) for name in NAMED}, listed, dict(turns[row["turn"]], label=row["label"]), got, row["request_sha"], clock_gap, elapsed, None)
    row.clear()
    row.update(made)


def unreach(rows, tag, slot, at):
    """Turns the rows of one endpoint into the rows of an endpoint the slot did not reach, stamped `at` seconds into the hour."""
    for r in rows:
        if r["tag"] == tag:
            unsend(r, "not_reached", "not sent: the time for starting on an endpoint was over before this endpoint's turn came", stamp(slot, at))
            r["label"] = "long_context" if r["label"] == "cached_turn" else r["label"]      # no earlier turn of its session was answered


def write_slot(root, slot=SLOT, pilot=False, protocol=PROTOCOL, due=True, log=True, change=None, tags=TAGS, fix=None, took=2.0):
    """One slot's folder as the runner writes it, with its two lines in the hours log. `change` may alter the rows before
    they are written (and so before the manifest takes their digest), `fix` the manifest before it is written. Each
    request takes `took` seconds: under a protocol with few workers and slow requests (SLOW) the last endpoints of the
    drawn order are not reached, as in a real slot."""
    line = hour_line(slot, due)
    salt = {"value": line["salt"], "round": line["round"], "signature": line["signature"], "source": "a stand-in for the beacon"}
    rows = made_rows(slot, salt["value"], tags, protocol, took)
    order, jobs = drawn_order(slot, salt["value"], tags)
    if change:
        change(rows)
    missed = [[model, tag] for model, tag in jobs if any(r["tag"] == tag for r in rows) and all(r["outcome"] == "not_reached" for r in rows if r["tag"] == tag)]
    folder = os.path.join(root, slot)
    os.makedirs(os.path.join(folder, "listings"))
    saved = json.dumps(listing(tags))
    with open(os.path.join(folder, "listings", MODEL.replace("/", "__") + ".json"), "w") as f:
        f.write(saved)
    raw = "".join(json.dumps(r) + "\n" for r in rows).encode()
    with open(os.path.join(folder, "rows.jsonl"), "wb") as f:
        f.write(raw)
    outcomes = {}
    for r in rows:
        outcomes[r["outcome"]] = outcomes.get(r["outcome"], 0) + 1
    ended = max([run._seconds(r["started_utc"]) + (r["elapsed"] or 0.0) for r in rows if run._seconds(r.get("started_utc")) is not None] or [run._hour(slot) + FIRST])
    finished = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(int(ended) + 1))
    planned = sum(len(workloads.build(name, repeat, slot, e["tag"], model=MODEL, salt=salt["value"])) for e in universe.endpoints(listing(tags))
                  for name in workloads.NAMES for repeat in range(workloads.REPEATS[name]) if universe.supports(e, workloads.needs(name)))
    manifest = {"slot": slot, "pilot": pilot, "state": "complete", "started_utc": slot + ":00:40Z", "first_request_utc": slot + ":00:41Z", "finished_utc": finished,
                "salt": salt, "draw": None if pilot else {"round": salt["round"], "value": line["value"], "of": line["of"]},
                "protocol_sha": run._sha(protocol), "code_sha": run.code_sha(), "document_sha": run.document_sha(), "operator": protocol.get("operator"),
                "python": "3.9.6", "system": "Linux", "vantage": {"stated": protocol.get("vantage"), "utc_offset_hours": 0.0},
                "parallel": protocol.get("parallel", run.PARALLEL), "turn_gap": float(protocol.get("turn_gap", run.TURN_GAP)),
                "endpoint_hangs": int(protocol.get("endpoint_hangs", run.ENDPOINT_HANGS)), "endpoint_budget": float(protocol.get("endpoint_budget", run.ENDPOINT_BUDGET)),
                "endpoint_start_by": run.start_by(protocol), "order": {MODEL: order}, "jobs": jobs, "look_alikes": {MODEL: []}, "dropped_endpoints": [],
                "listings_sha256": {MODEL: hashlib.sha256(saved.encode()).hexdigest()}, "planned_requests": planned, "max_usd": protocol.get("max_usd_per_slot"),
                "requests": len(rows), "outcomes": outcomes, "charged_usd": round(sum(r["charged_usd"] or 0 for r in rows), 6),
                "spent_usd": round(sum(r["charged_usd"] or 0 for r in rows), 6), "stopped": None, "error": None, "transport_bursts": [],
                "rows_sha256": hashlib.sha256(raw).hexdigest(), "void": [], "unreadable_providers": [],
                "not_run": [{"model": MODEL, "tag": e["tag"], "workload": name, "repeat": repeat, "why": "not offered"} for e in universe.endpoints(listing(tags))
                            for name in workloads.NAMES for repeat in range(workloads.REPEATS[name]) if not universe.supports(e, workloads.needs(name))],
                "not_reached": [{"model": model, "tag": tag} for model, tag in missed]}
    manifest["void"] = run.voids(manifest)
    if fix:
        fix(manifest)
    written = json.dumps(manifest).encode()
    with open(os.path.join(folder, "manifest.json"), "wb") as f:
        f.write(written)
    if log:
        closing = dict(line, finished=True, finished_utc=finished, manifest_sha256=hashlib.sha256(written).hexdigest(),
                       rows_sha256=hashlib.sha256(raw).hexdigest())
        with open(os.path.join(root, "hours.jsonl"), "a") as f:
            f.write(json.dumps(line) + "\n" + json.dumps(closing) + "\n")
    return folder


def edit(folder, name, change):
    """Alters a saved file after the slot ended, as someone who holds the files could."""
    path = os.path.join(folder, name)
    if name == "manifest.json":
        with open(path) as f:
            manifest = json.load(f)
        change(manifest)
        with open(path, "w") as f:
            json.dump(manifest, f)
        return
    with open(path) as f:
        rows = [json.loads(line) for line in f]
    change(rows)
    with open(path, "w") as f:
        f.write("".join(json.dumps(r) + "\n" for r in rows))


def refit(folder, recount=True, change=None):
    """What someone who holds the files does after touching a slot's rows: everything that can be reached is made to agree
    again. The digest of the rows in the manifest, the counts the manifest states (unless `recount` is false), whatever
    else `change` does to the manifest, and the two digests in the closing line of the hours log beside the folder."""
    with open(os.path.join(folder, "rows.jsonl"), "rb") as f:
        raw = f.read()
    rows = [json.loads(line) for line in raw.decode().splitlines() if line.strip()] if recount else []

    def fix(manifest):
        manifest["rows_sha256"] = hashlib.sha256(raw).hexdigest()
        if recount:
            outcomes = {}
            for r in rows:
                outcomes[r["outcome"]] = outcomes.get(r["outcome"], 0) + 1
            manifest.update(requests=len(rows), outcomes=outcomes, charged_usd=round(sum(r.get("charged_usd") or 0 for r in rows), 6))
        if change:
            change(manifest)
    edit(folder, "manifest.json", fix)
    with open(os.path.join(folder, "manifest.json"), "rb") as f:
        written = f.read()
    path = os.path.join(os.path.dirname(os.path.normpath(folder)), "hours.jsonl")
    if os.path.exists(path):
        with open(path) as f:
            lines = [json.loads(line) for line in f if line.strip()]
        for line in lines:
            if line.get("hour") == os.path.basename(os.path.normpath(folder)) and line.get("finished"):
                line.update(manifest_sha256=hashlib.sha256(written).hexdigest(), rows_sha256=hashlib.sha256(raw).hexdigest())
        with open(path, "w") as f:
            f.write("".join(json.dumps(line) + "\n" for line in lines))


def forged(rows=None, manifest=None, recount=True, **how):
    """What `verify.slot` answers for a slot that was written whole (as `write_slot` writes it, given `how`) and then
    altered by someone who holds the files: `rows` alters the rows (it may return the rows to keep), `manifest` the
    manifest, and every digest is made to agree again."""
    root = tempfile.mkdtemp()
    protocol = how.get("protocol", PROTOCOL)
    folder = write_slot(root, **how)
    if rows:
        with open(os.path.join(folder, "rows.jsonl")) as f:
            saved = [json.loads(line) for line in f]
        kept = rows(saved)
        with open(os.path.join(folder, "rows.jsonl"), "w") as f:
            f.write("".join(json.dumps(r) + "\n" for r in (saved if kept is None else kept)))
    refit(folder, recount, manifest)
    return verify.slot(folder, protocol, verify.read_hours(root))


class Slot(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.folder = write_slot(self.root)

    def check(self, **more):
        return verify.slot(self.folder, more.pop("protocol", PROTOCOL), more.pop("log", verify.read_hours(self.root)), **more)

    def test_a_slot_nobody_touched_passes_every_check(self):
        got = self.check()
        self.assertEqual((got["slot"], got["pilot"]), (SLOT, False))
        for check in verify.CHECKS:
            self.assertTrue(got[check].startswith("ok"), (check, got[check]))
        rows = sum(len(workloads.build(n, r, SLOT, "alpha", model=MODEL, salt="x")) for n in workloads.NAMES for r in range(workloads.REPEATS[n])) * len(TAGS)
        self.assertEqual(got["requests"], "ok: %d of %d requests rebuilt" % (rows, rows))
        self.assertEqual(verify.objections(got, pilot=False), [])

    def test_the_routers_own_clock_in_every_reply_id_is_held_against_the_times_the_rows_state(self):
        """The router stamps each reply's id with its own clock, which the measuring side does not set. A slot measured at
        another time than its rows say, or in another hour than its own, shows in the ids."""
        got = self.check()
        replies = sum(1 for r in made_rows(SLOT, "x")) - 1    # one request was rate-limited and got no id
        self.assertEqual(got["ids"], "ok: %d of %d rows whose reply began carry a router id whose time lies inside their own request's span and inside the slot's "
                                     "hour" % (replies, replies))

        def restamped(rows):       # the rows' own times moved an hour back, as if the slot had run on time; the ids still say when it ran
            mine = next(r for r in rows if r["tag"] == "alpha" and r["generation_id"])
            mine["started_utc"] = mine["started_utc"].replace("T05:", "T04:")
        folder = write_slot(tempfile.mkdtemp(), change=restamped)
        said = verify.slot(folder, PROTOCOL, [])["ids"]
        self.assertTrue(said.startswith("failed: 1 of %d router ids carry a time that is not inside their own request's span" % replies), said)
        self.assertIn("alpha", said)

        def another_hour(rows):    # rows and ids agree with each other, in the hour after the slot's own
            for r in rows:
                r["started_utc"] = r["started_utc"].replace("T05:", "T06:")
                if r["generation_id"]:
                    r["generation_id"] = router_id(r["started_utc"])
        folder = write_slot(tempfile.mkdtemp(), change=another_hour)
        said = verify.slot(folder, PROTOCOL, [])["ids"]
        self.assertTrue(said.startswith("failed: %d of %d router ids carry a time outside the slot's hour" % (replies, replies)), said)
        said = verify.objections(verify.slot(folder, PROTOCOL, verify.read_hours(os.path.dirname(folder))), pilot=False)
        # its endpoints were started after the hour's time for starting was over, and its first row is an hour after the start its manifest states
        # (that it ran past its hour is what its manifest says: void, and no objection)
        self.assertEqual([o.split(":")[0] for o in said], ["reach", "start", "ids"])
        pilot = write_slot(tempfile.mkdtemp(), pilot=True, change=another_hour)   # a pilot runs when it runs: only the span is held
        self.assertEqual(verify.slot(pilot, PROTOCOL, None)["ids"], "ok: %d of %d rows whose reply began carry a router id whose time lies inside their own "
                                                                    "request's span" % (replies, replies))

        def late(rows):            # an id stamped after the longest a request can last
            rows[7]["generation_id"] = router_id(rows[7]["started_utc"], after=400)
        said = verify.slot(write_slot(tempfile.mkdtemp(), change=late), PROTOCOL, [])["ids"]
        self.assertTrue(said.startswith("failed: 1 of %d" % replies), said)
        # the longest a request can last is the protocol's deadline, and the client's own when the protocol states none: one number, the client's
        self.assertEqual((PROTOCOL.get("limits"), client.DEADLINE), (None, 300.0))
        longer = dict(PROTOCOL, limits={"deadline": 900})
        self.assertTrue(verify.slot(write_slot(tempfile.mkdtemp(), change=late, protocol=longer), longer, [])["ids"].startswith("ok: "))
        with mock.patch.object(client, "DEADLINE", 900.0):
            self.assertTrue(verify.slot(write_slot(tempfile.mkdtemp(), change=late), PROTOCOL, [])["ids"].startswith("ok: "))
        with mock.patch.object(client, "DEADLINE", 200.0):
            def sooner(rows):
                rows[7]["generation_id"] = router_id(rows[7]["started_utc"], after=250)
            self.assertTrue(verify.slot(write_slot(tempfile.mkdtemp(), change=sooner), PROTOCOL, [])["ids"].startswith("failed: 1 of %d" % replies))

    def test_every_reply_that_began_carries_the_routers_id_so_the_routers_clock_cannot_be_taken_out_of_a_slot(self):
        """Forgeries D4 and D5. The router's id is the one clock in a row that the measuring side does not set. With every id
        taken out, or put in a form that carries no time, nothing held the rows' times, and the check said only that it
        could not be made. The router gives every reply an id (every one of the 6,062 replies of the third and fourth
        trials has one), so a row whose reply began and that carries none is a row whose id was taken out."""
        replies = len(made_rows(SLOT, "x")) - 1

        def none(rows):
            for r in rows:
                r["generation_id"] = None
        got = forged(rows=none)
        self.assertTrue(got["ids"].startswith("failed: %d of the %d rows whose reply began carry no router id of the form gen-<seconds>- (the first: a/m `" % (
            replies, replies)), got["ids"])
        self.assertIn("ids: " + got["ids"], verify.objections(got, pilot=False))
        self.assertIn("ids: " + got["ids"], verify.objections(got, pilot=True))

        def one_gone(rows):
            one(rows, "ledger", "alpha")["generation_id"] = None
        self.assertEqual(forged(rows=one_gone)["ids"], "failed: 1 of the %d rows whose reply began carries no router id of the form gen-<seconds>- (the first: a/m "
                                                      "`alpha`, sent %s)" % (replies, one(made_rows(SLOT, hour_line(SLOT)["salt"]), "ledger", "alpha")["started_utc"]))

        def renamed(rows):                                              # ids of a form that carries no time
            for r in rows:
                if r["generation_id"]:
                    r["generation_id"] = "req_" + r["generation_id"][4:]
        got = forged(rows=renamed)
        self.assertTrue(got["ids"].startswith("failed: %d of the %d rows whose reply began carry no router id of the form gen-<seconds>-" % (replies, replies)))
        self.assertEqual(verify.objections(got, pilot=False), ["ids: " + got["ids"]])

    def test_a_request_whose_reply_never_began_needs_no_id_and_an_id_it_has_is_held_all_the_same(self):
        def silent(rows):                                               # nothing came until the deadline: the router gave the reply no id
            row = one(rows, "ledger")
            resend(row, {"status": 200, "failure": "timeout", "connected": 0.05, "responded": 0.2, "retry_after": None, "error_body": None, "lines": []}, 300.2)
            self.assertEqual((row["outcome"], row["generation_id"]), ("timeout", None))
        replies = len(made_rows(SLOT, "x")) - 2
        want = "ok: %d of %d rows whose reply began carry a router id whose time lies inside their own request's span and inside the slot's hour" % (replies, replies)
        self.assertEqual(forged(change=silent)["ids"], want)

        def late(rows):                                                 # the stream opened, with the router's id, and then nothing came
            row = one(rows, "ledger")
            resend(row, streamed(row["provider"], row["started_utc"], [], None, failure="timeout"), 300.2)
            self.assertEqual((row["outcome"], row["chunks"], row["generation_id"] is None), ("timeout", 0, False))
        self.assertEqual(forged(change=late)["ids"], want + "; so does the id of the 1 row that carries one and whose reply did not begin")

        def unanswered(rows):                                           # a reply that is refused has no id; one that somebody gave it is held to the row's time
            row = next(r for r in rows if r["outcome"] == "rate_limited")
            row["generation_id"] = router_id(row["started_utc"], after=4000)
        got = forged(rows=unanswered)["ids"]
        self.assertTrue(got.startswith("failed: 1 of %d router ids carry a time that is not inside their own request's span" % (replies + 2)), got)

        def relabelled(rows):                                           # forgery A5 on such a row: called answered, with no id
            for r in rows:
                if r["outcome"] == "timeout":
                    r.update(outcome="answered", correct=True)
        got = forged(change=silent, rows=relabelled)["ids"]
        self.assertTrue(got.startswith("failed: 1 of the %d rows whose reply began carries no router id" % (replies + 1)), got)

    def test_a_slot_measured_by_code_that_saved_no_id_is_said_not_to_be_checked(self):
        """The first trials were measured by code that did not save the router's ids. That is the other code's doing, not a
        row with its id taken out: the check says it could not be made, and a pilot is not kept out for it."""
        replies = len(made_rows(SLOT, "x")) - 1

        def none(rows):
            for r in rows:
                r["generation_id"] = None

        def older(m):
            m.update(code_sha="beef" * 16)
        got = forged(pilot=True, log=False, rows=none, recount=False, manifest=older)
        self.assertEqual(got["ids"], "not checked: the slot was measured by other code (beefbeefbeef) than the code here (%s), and %d of its %d rows whose reply began "
                                     "carry no router id of the form gen-<seconds>-: whether that code saved every id is not known" % (run.code_sha()[:12], replies, replies))
        self.assertEqual(verify.objections(got, pilot=True), [])
        self.assertIn("ids: " + got["ids"], verify.unchecked(got))
        got = forged(pilot=True, log=False, recount=False, manifest=older)        # other code that did save them: they are held as any are
        self.assertEqual(got["ids"], "ok: %d of %d rows whose reply began carry a router id whose time lies inside their own request's span" % (replies, replies))

        def wrong(rows):
            none(rows[:10])
            row = next(r for r in rows if r["generation_id"])
            row["generation_id"] = router_id(row["started_utc"], after=4000)
        got = forged(pilot=True, log=False, rows=wrong, recount=False, manifest=older)["ids"]
        self.assertTrue(got.startswith("failed: 1 of "), got)                       # an id that is there and wrong is wrong under any code

        def nothing_began(rows):
            for r in rows:
                if r["outcome"] == "answered":
                    resend(r, refused(r["provider"]))
        self.assertEqual(forged(change=nothing_began)["ids"], "not checked: no reply began in the slot, so there is no router id to hold against the rows")

    def test_one_providers_times_halved_after_the_slot_are_caught(self):
        def halve(rows):
            for r in rows:
                if r["tag"].startswith("alpha") and r["first_token"]:
                    r.update(first_token=r["first_token"] / 2, first_answer=r["first_answer"] / 2, last_token=r["last_token"] / 2)
        edit(self.folder, "rows.jsonl", halve)
        got = self.check()
        self.assertTrue(got["rows"].startswith("failed: rows.jsonl has the digest "), got["rows"])
        self.assertTrue(got["requests"].startswith("ok"))             # the requests are untouched: only the digests can show this
        self.assertEqual([o.split(":")[0] for o in verify.objections(got, pilot=False)], ["rows", "closing"])   # the manifest's digest, and the hours log's
        self.assertEqual(len(verify.objections(got, pilot=True)), 2)   # a pilot is kept out by a failed check too

    def test_a_failed_row_swapped_for_a_good_one_is_caught(self):
        def swap(rows):
            failed = next(i for i, r in enumerate(rows) if r["outcome"] != "answered")
            rows[failed] = dict(rows[failed + 1])                       # the row count stays what the manifest states
        edit(self.folder, "rows.jsonl", swap)
        got = self.check()
        self.assertTrue(got["rows"].startswith("failed"))
        self.assertEqual(got["requests"], "failed: 1 row repeats a request that is already there; 1 planned request has no row")

        def flip(rows):                                                 # the same, done so that no request repeats
            bad = next(r for r in rows if r["outcome"] != "answered")
            good = next(r for r in rows if r["outcome"] == "answered" and (r["tag"], r["workload"]) == (bad["tag"], bad["workload"]))
            bad.update(dict(good, repeat=bad["repeat"], turn=bad["turn"], request_sha=bad["request_sha"]))
        other = write_slot(tempfile.mkdtemp())
        edit(other, "rows.jsonl", flip)
        got = verify.slot(other, PROTOCOL, [])
        self.assertTrue(got["rows"].startswith("failed") and got["requests"].startswith("ok"), got)

    def test_every_planned_request_has_its_row_and_rows_dropped_with_every_digest_fixed_are_caught(self):
        """Forgery A1. The requests of a slot follow from its salt, the saved listing and the code: a request with no row is a
        row that was taken out, whatever the manifest and the hours log were made to say afterwards."""
        each = len(made_rows(SLOT, "x")) // len(TAGS)
        self.assertEqual(forged()["requests"], "ok: %d of %d requests rebuilt" % (3 * each, 3 * each))      # refitting alone changes nothing
        got = forged(rows=lambda rows: [r for r in rows if r["tag"] != "alpha"])
        self.assertEqual(got["requests"], "failed: %d planned requests have no row" % each)
        self.assertEqual((got["rows"], got["closing"].split(":")[0], got["salt"].split(":")[0], got["draw"].split(":")[0]), ("ok", "ok", "ok", "ok"))
        self.assertIn("requests: " + got["requests"], verify.objections(got, pilot=False))
        got = forged(rows=lambda rows: rows[:-1])
        self.assertEqual(got["requests"], "failed: 1 planned request has no row")

    def test_a_slot_emptied_of_its_rows_is_never_called_ok(self):
        """Forgery A6: the rows file cut to nothing and the manifest recounted to no requests. "0 of 0 requests rebuilt" was called ok."""
        planned = len(made_rows(SLOT, "x"))
        got = forged(rows=lambda rows: [])
        self.assertEqual(got["requests"], "failed: none of the %d planned requests has a row" % planned)
        got = forged(rows=lambda rows: [], manifest=lambda m: m.update(planned_requests=0))
        self.assertEqual(got["requests"], "failed: none of the %d planned requests has a row; the manifest states 0 planned requests and the salt and the saved "
                                          "listings give %d" % (planned, planned))

        def no_endpoints(root):                                     # the saved listing emptied as well: then nothing was to be sent, and that is not ok either
            folder = write_slot(root)
            with open(os.path.join(folder, "rows.jsonl"), "w"):
                pass
            with open(os.path.join(folder, "listings", MODEL.replace("/", "__") + ".json"), "w") as f:
                json.dump(listing(()), f)
            refit(folder, change=lambda m: m.update(planned_requests=0))
            return verify.slot(folder, PROTOCOL, verify.read_hours(root))
        got = no_endpoints(tempfile.mkdtemp())
        self.assertEqual(got["requests"], "not checked: the salt and the saved listings give no request at all, so there is nothing to hold the rows against")
        self.assertIn("requests: " + got["requests"], verify.objections(got, pilot=False))

    def test_the_planned_requests_a_manifest_states_are_the_ones_the_salt_and_the_saved_listing_give(self):
        planned = len(made_rows(SLOT, "x"))
        got = forged(manifest=lambda m: m.update(planned_requests=planned - 28))
        self.assertEqual(got["requests"], "failed: the manifest states %d planned requests and the salt and the saved listings give %d" % (planned - 28, planned))
        self.assertTrue(forged(manifest=lambda m: m.pop("planned_requests"))["requests"].startswith("ok"))     # a manifest that states none: the plan is rebuilt all the same

    def test_what_an_endpoint_does_not_offer_is_not_planned_and_a_row_for_it_is_no_request_of_the_plan(self):
        tags = ("alpha", "beta", "plain")
        full = len(made_rows(SLOT, "x")) // len(TAGS)
        needy = sum(len(workloads.build(n, r, SLOT, "plain", model=MODEL, salt="x")) for n in workloads.NAMES for r in range(workloads.REPEATS[n]) if workloads.needs(n))
        self.assertGreater(needy, 0)
        planned = 3 * full - needy
        root = tempfile.mkdtemp()
        got = verify.slot(write_slot(root, tags=tags), PROTOCOL, verify.read_hours(root))
        self.assertEqual(got["requests"], "ok: %d of %d requests rebuilt" % (planned, planned))

        def invent(rows):                                           # a row for a request the endpoint was never to be sent: it lists no tools
            donor = next(r for r in rows if r["tag"] == "alpha" and r["workload"] == "tool_call")
            turn = workloads.build("tool_call", donor["repeat"], SLOT, "plain", model=MODEL, salt=donor_salt[0])[0]
            mark = workloads.nonce(SLOT, "plain", "tool_call", donor["repeat"], model=MODEL, salt=donor_salt[0])
            mine = next(r for r in rows if r["tag"] == "plain")
            rows.append(dict(donor, tag="plain", provider=mine["provider"], request_sha=verify.request_sha(turn, MODEL, mark)))
        donor_salt = [hour_line(SLOT)["salt"]]
        got = forged(rows=invent, tags=tags)
        self.assertEqual(got["requests"], "failed: 1 row is of a request the plan does not have")

    def test_a_slot_that_was_stopped_or_did_not_finish_lacks_rows_and_that_is_said_in_words(self):
        """A slot that died, or that its spending limit or the router stopped, did not get to every request. Such a slot is
        void. The rows it has are held like any others, and the ones it lacks are named for what they are."""
        planned = len(made_rows(SLOT, "x"))
        got = forged(rows=lambda rows: rows[:40], manifest=lambda m: m.update(state="failed", error="KeyboardInterrupt: "))
        self.assertEqual(got["requests"], "ok: 40 of %d requests rebuilt; the slot did not finish, and the other %d are requests it did not get to" % (planned, planned - 40))
        got = forged(rows=lambda rows: rows[:40], manifest=lambda m: m.update(stopped=run.SPENT))
        self.assertEqual(got["requests"], "ok: 40 of %d requests rebuilt; the slot was stopped (spending limit), and the other %d are requests it did not get to"
                         % (planned, planned - 40))
        got = forged(rows=lambda rows: rows[:40], manifest=lambda m: m.update(stopped="a reason the runner does not have"))
        self.assertEqual(got["requests"], "failed: %d planned requests have no row" % (planned - 40))
        got = forged(rows=lambda rows: [], manifest=lambda m: m.update(state="running"))
        self.assertEqual(got["requests"], "not checked: the slot did not finish and holds no row, so there is no request to rebuild")

    def test_a_zeroed_salt_is_caught(self):
        edit(self.folder, "manifest.json", lambda m: m.update(salt={"value": "0" * 64, "round": 1, "signature": "00", "source": "x"}))
        got = self.check()
        self.assertEqual(got["salt"], "failed: the salt is not the SHA-256 of the saved signature")
        self.assertTrue(got["requests"].startswith("failed: "), got["requests"])     # no saved request is one a salt of zeros gives
        self.assertIn("rows do not carry the fingerprint of the request the salt gives", got["requests"])
        self.assertTrue(got["draw"].startswith("failed"), got["draw"])

    def test_a_salt_that_is_not_its_signatures_or_not_its_hours_is_caught(self):
        other = hour_line("2027-01-11T06")
        edit(self.folder, "manifest.json", lambda m: m["salt"].update(signature=other["signature"]))
        self.assertEqual(self.check()["salt"], "failed: the salt is not the SHA-256 of the saved signature")
        edit(self.folder, "manifest.json", lambda m: m["salt"].update(signature=other["signature"], value=other["salt"], round=other["round"]))
        self.assertEqual(self.check()["salt"], "failed: the salt is from round %d and the slot's hour gives round %d" % (other["round"], other["round"] - 120))
        edit(self.folder, "manifest.json", lambda m: m.pop("salt"))
        self.assertEqual(self.check()["salt"], "failed: the manifest states no salt")
        self.assertEqual(run.BEACON["period"], 30)

    def test_request_fingerprints_that_no_request_of_the_salt_has_are_caught(self):
        def forge(rows):
            for r in rows:
                r["request_sha"] = hashlib.sha256(r["request_sha"].encode()).hexdigest()
        edit(self.folder, "rows.jsonl", forge)
        got = self.check()
        self.assertEqual(got["requests"].count("rows do not carry the fingerprint"), 1)
        self.assertTrue(got["requests"].startswith("failed: %d rows" % len(made_rows(SLOT, "x"))), got["requests"])

    def test_a_row_for_an_endpoint_or_a_price_the_saved_listing_does_not_have_is_caught(self):
        def move(rows):
            rows[0]["tag"] = "gamma"
            rows[3]["price"] = dict(rows[3]["price"], output=0.5)
            rows[4]["variant"] = "fp16"
        edit(self.folder, "rows.jsonl", move)
        got = self.check()
        self.assertIn("1 row is for an endpoint that is not in the saved listing", got["requests"])
        self.assertIn("2 rows carry another provider, variant, tier or price than the saved listing", got["requests"])

    def test_a_request_that_was_never_sent_may_carry_no_fingerprint_and_any_other_row_must(self):
        def unsent(rows):
            rows[0].update(outcome="out_of_time", request_sha=None)
            rows[2].update(outcome="harness_error", request_sha=None)
            rows[4].update(outcome="not_reached", request_sha=None)
        folder = write_slot(tempfile.mkdtemp(), change=unsent)
        self.assertTrue(verify.slot(folder, PROTOCOL, [])["requests"].startswith("ok"))
        folder = write_slot(tempfile.mkdtemp(), change=lambda rows: rows[0].update(request_sha=None))
        self.assertTrue(verify.slot(folder, PROTOCOL, [])["requests"].startswith("failed: 1 row does not carry the fingerprint"))

    def test_a_manifest_of_an_older_version_has_no_digest_and_is_never_called_ok(self):
        root = tempfile.mkdtemp()
        got = verify.slot(write_slot(root, fix=lambda m: m.pop("rows_sha256")), PROTOCOL, verify.read_hours(root))
        self.assertEqual(got["rows"], "no digest: the manifest states none, so nothing shows the rows are the ones the slot wrote")
        self.assertEqual(verify.objections(got, pilot=False), ["rows: " + got["rows"]])       # a slot that is not a pilot needs every check to pass
        self.assertEqual(verify.objections(got, pilot=True), [])
        self.assertEqual(verify.unchecked(got), ["rows: " + got["rows"]])
        self.assertEqual(verify.objections(None, pilot=False), ["its saved files were not checked"])

    def test_a_slot_measured_by_other_code_cannot_have_its_requests_rebuilt_and_that_is_said(self):
        root = tempfile.mkdtemp()
        got = verify.slot(write_slot(root, fix=lambda m: m.update(code_sha="beef" * 16)), PROTOCOL, verify.read_hours(root))
        self.assertTrue(got["requests"].startswith("not checked: the slot was measured by other code (beefbeefbeef) than the code here ("), got["requests"])
        # neither its requests nor its order can be rebuilt, and the rule that makes a slot void and the grader are the other code's
        self.assertEqual([o.split(":")[0] for o in verify.objections(got, pilot=False)], ["requests", "reach", "void", "grades", "pool"])

    def test_the_hour_must_have_been_due_and_the_hours_log_must_say_the_same(self):
        self.assertEqual(self.check()["draw"], "ok: the salt draws 0 of 12, and the hours log says the same")
        self.assertEqual(self.check(log=None)["draw"], "failed: there is no hours log to hold the slot against")
        self.assertEqual(self.check(log=[hour_line("2027-01-11T06")])["draw"], "failed: the hours log has no line that holds for this hour")
        lying = dict(verify.read_hours(self.root)[0], due=False)
        self.assertEqual(self.check(log=[lying])["draw"], "failed: the hours log has no line that holds for this hour")
        self.assertEqual(self.check(protocol=dict(PROTOCOL, draw_of=None))["draw"], "failed: the protocol states no draw")
        for other in (forged_line(SLOT, due=True), forged_line(SLOT, due=False)):     # a line that holds by itself, from another signature than the slot's
            self.assertEqual(self.check(log=[other])["draw"], "failed: the hours log has another draw for this hour")
        edit(self.folder, "manifest.json", lambda m: m.update(draw=None))
        self.assertEqual(self.check()["draw"], "failed: the draw the manifest states is not the one its salt gives")
        quiet = write_slot(tempfile.mkdtemp(), slot="2027-01-11T07", due=False)       # run in an hour the draw did not pick
        got = verify.slot(quiet, PROTOCOL, [])["draw"]
        self.assertTrue(got.startswith("failed: the hour was not due: its salt draws "), got)
        pilot = write_slot(tempfile.mkdtemp(), pilot=True, log=False)
        self.assertEqual(verify.slot(pilot, PROTOCOL, None)["draw"], "not checked: a pilot is not drawn")

    def test_the_draw_a_manifest_states_is_the_number_drawn_and_not_its_remainder(self):
        edit(self.folder, "manifest.json", lambda m: m["draw"].update(value=0))
        self.assertEqual(self.check()["draw"], "failed: the draw the manifest states is not the one its salt gives")

    def test_the_closing_line_of_the_hours_log_holds_the_manifest_and_the_rows_as_they_were_when_the_slot_ended(self):
        """No digest inside a slot's folder can cover its manifest. The line the runner adds to the hours log when a slot ends does."""
        log = verify.read_hours(self.root)
        self.assertEqual(self.check()["closing"], "ok: the hours log's closing line states the digests of the manifest and the rows as they are")
        self.assertEqual(self.check(log=None)["closing"], "failed: there is no hours log to hold the slot against")
        self.assertEqual(self.check(log=log[:1])["closing"], "failed: the hours log has no closing line for this slot")
        self.assertEqual(self.check(log=log + [log[1]])["closing"], "failed: the hours log has 2 closing lines for this slot, and a slot ends once")
        edit(self.folder, "manifest.json", lambda m: m.update(charged_usd=0.0))
        got = self.check()
        self.assertTrue(got["closing"].startswith("failed: manifest.json is not the file the hours log's closing line states (it has the digest "), got["closing"])
        self.assertEqual(got["rows"], "ok")                                          # nothing else in the folder shows the manifest was changed
        self.assertIn("closing: " + got["closing"], verify.objections(got, pilot=False))
        other = write_slot(tempfile.mkdtemp())
        edit(other, "rows.jsonl", lambda rows: rows[0].update(first_token=0.001))
        got = verify.slot(other, PROTOCOL, verify.read_hours(os.path.dirname(other)))
        self.assertTrue(got["closing"].startswith("failed: rows.jsonl is not the file the hours log's closing line states (it has the digest "), got["closing"])
        pilot = write_slot(tempfile.mkdtemp(), pilot=True, log=False)
        self.assertEqual(verify.slot(pilot, PROTOCOL, None)["closing"], "not checked: a pilot has no line in the hours log")

    def test_endpoints_are_started_in_the_order_the_salt_draws_and_only_the_last_of_it_may_be_left_unreached(self):
        """An endpoint the slot did not reach is set aside, so being able to choose which ones would be a way to drop
        results. The order is drawn by the salt, the endpoints not reached are the last of it, and their rows are stamped
        after the moment the protocol's own numbers give."""
        self.assertEqual(self.check()["reach"], "ok: the endpoints were started in the order the salt draws, and every one of the 3 was started")
        def made(**how):
            root = tempfile.mkdtemp()
            folder = write_slot(root, **how)
            return verify.slot(folder, how.get("protocol", PROTOCOL), verify.read_hours(root))["reach"]
        self.assertEqual(made(protocol=SLOW, took=100), "ok: the endpoints were started in the order the salt draws; 1 of the 3 was not reached, the last of that "
                                                        "order, and the pool's 1 worker was on another endpoint when the time for starting on endpoints was over")
        self.assertEqual(made(protocol=SLOW, took=280), "ok: the endpoints were started in the order the salt draws; 2 of the 3 were not reached, the last of that "
                                                        "order, and the pool's 1 worker was on another endpoint when the time for starting on endpoints was over")
        line = hour_line(SLOT)
        order, jobs = drawn_order(SLOT, line["salt"])
        cutoff = int(run.start_by(PROTOCOL))
        first, last = jobs[0][1], jobs[-1][1]
        # an endpoint of someone's choosing, not the last of the order
        self.assertEqual(made(change=lambda rows: unreach(rows, first, SLOT, cutoff + 5), fix=lambda m: m.update(not_reached=[{"model": MODEL, "tag": first}])),
                         "failed: the endpoints not reached are not the last of the order the salt draws")
        # the last of the order, and stamped while there was still time to start on it
        each = len(made_rows(SLOT, line["salt"])) // len(TAGS)
        self.assertEqual(made(change=lambda rows: unreach(rows, last, SLOT, 600), fix=lambda m: m.update(not_reached=[{"model": MODEL, "tag": last}])),
                         "failed: %d rows say their endpoint was not reached and are stamped before the slot's time for starting on endpoints was over" % each)
        # the manifest and the rows name different endpoints
        self.assertEqual(made(protocol=SLOW, took=100, fix=lambda m: m.update(not_reached=[])), "failed: the manifest names other endpoints as not reached than the rows do")
        self.assertEqual(made(fix=lambda m: m.update(not_reached=[{"model": MODEL, "tag": last}])), "failed: the manifest names other endpoints as not reached than the rows do")
        # an endpoint with some requests sent and some said to be not reached
        def some(rows):
            mine = [r for r in rows if r["tag"] == last]
            unreach(mine[:3], last, SLOT, cutoff + 5)
        self.assertEqual(made(change=some), "failed: 1 endpoint has rows that say it was not reached beside rows of requests that were sent")
        # an order other than the drawn one
        self.assertEqual(made(fix=lambda m: m.update(jobs=list(reversed(m["jobs"])))), "failed: the order of endpoints the manifest states is not the one the salt draws")
        self.assertEqual(made(fix=lambda m: m.update(order={MODEL: list(reversed(m["order"][MODEL]))})),
                         "failed: the order of endpoints the manifest states is not the one the salt draws")
        # an endpoint that was started after the time for starting was over
        def slow(rows):
            for r in rows:
                if r["tag"] == last:
                    r["started_utc"] = "%s:%02d:%02d.000Z" % (SLOT, (cutoff + 120) // 60, (cutoff + 120) % 60)
        self.assertEqual(made(change=slow), "failed: 1 endpoint was started after the slot's time for starting on endpoints was over")
        # an endpoint whose first row is stamped before that of one the drawn order starts earlier
        def swapped(rows):
            for r in rows:
                if r["tag"] == last:
                    r["started_utc"] = "%s:00:20.000Z" % SLOT
        self.assertEqual(made(change=swapped), "failed: 1 endpoint's first row is stamped before that of an endpoint the drawn order starts earlier")
        self.assertEqual(made(fix=lambda m: m.update(endpoint_start_by=3000.0)),
                         "failed: the manifest states that no endpoint is started later than 3000.0 seconds into the hour, and the protocol's numbers give %s" % run.start_by(PROTOCOL))
        # a manifest of an older version states no order
        self.assertEqual(made(fix=lambda m: [m.pop("jobs"), m.pop("not_reached")]), "not checked: the manifest states no order of endpoints and no endpoints not reached")
        self.assertEqual(made(fix=lambda m: m.update(code_sha="0" * 64)),
                         "not checked: the slot was measured by other code (000000000000) than the code here (%s), which cannot rebuild its order" % run.code_sha()[:12])

    def test_an_endpoint_is_left_unreached_only_when_every_worker_of_the_pool_was_on_another_one(self):
        """Forgeries B2 and B3. The runner starts on the next endpoint the moment a worker is free, so an endpoint is not
        reached only if, when the time for starting was over, every worker of the pool was still on an earlier endpoint.
        In a slot whose endpoints all finished within a minute nothing can have been left unreached: marking the tail of the
        drawn order so (the operator's bad endpoints, or a rival that stands last), with the rows stamped after the cut-off
        and the manifest made to agree, passed every check."""
        line = hour_line(SLOT)
        jobs = drawn_order(SLOT, line["salt"])[1]

        def marked(tail, protocol=PROTOCOL, after=5, **how):
            cutoff = int(run.start_by(protocol))

            def change(rows):
                for _, tag in jobs[len(jobs) - tail:]:
                    unreach(rows, tag, SLOT, cutoff + after)
            return forged(rows=change, manifest=lambda m: m.update(not_reached=[{"model": model, "tag": tag} for model, tag in jobs[len(jobs) - tail:]]),
                          protocol=protocol, **how)
        got = marked(2)                                                 # B2: the tail from one endpoint on
        self.assertEqual(got["reach"], "failed: 2 endpoints were not reached, and when the time for starting on endpoints was over 0 endpoints were in progress where "
                                       "the pool has %d workers: a worker that is free starts on the next endpoint at once" % run.PARALLEL)
        self.assertIn("reach: " + got["reach"], verify.objections(got, pilot=False))
        got = marked(1)                                                 # B3: the one that stands last
        self.assertTrue(got["reach"].startswith("failed: 1 endpoint was not reached, and when the time for starting on endpoints was over 0 endpoints were in progress"))
        one_worker = dict(PROTOCOL, parallel=1)
        self.assertTrue(marked(1, one_worker)["reach"].endswith("0 endpoints were in progress where the pool has 1 worker: a worker that is free starts on the next "
                                                                "endpoint at once"))
        # a pilot's pool is no other; its time for starting is counted from its own first request
        self.assertTrue(marked(1, pilot=True, log=False, after=60)["reach"].startswith("failed: 1 endpoint was not reached, and when"))

    def test_as_many_endpoints_as_the_pool_has_workers_were_in_progress_when_the_time_for_starting_was_over(self):
        two = dict(SLOW, parallel=2)
        root = tempfile.mkdtemp()
        honest = verify.slot(write_slot(root, protocol=two, took=280), two, verify.read_hours(root))
        self.assertEqual(honest["reach"], "ok: the endpoints were started in the order the salt draws; 1 of the 3 was not reached, the last of that order, and all of "
                                          "the pool's 2 workers were on other endpoints when the time for starting on endpoints was over")
        self.assertEqual(verify.objections(honest, pilot=False), [])
        second = drawn_order(SLOT, hour_line(SLOT)["salt"])[1][1][1]

        def done_early(rows):                                           # one of the two is made to have finished in the first minutes: its worker was free
            for i, r in enumerate([r for r in rows if r["tag"] == second]):
                r.update(started_utc=stamp(SLOT, FIRST + 3 * i), elapsed=None if r["elapsed"] is None else 1.0)
                if r["generation_id"]:
                    r["generation_id"] = router_id(r["started_utc"])
        got = forged(protocol=two, took=280, rows=done_early)["reach"]
        self.assertEqual(got, "failed: 1 endpoint was not reached, and when the time for starting on endpoints was over 1 endpoint was in progress where the pool has "
                              "2 workers: a worker that is free starts on the next endpoint at once")
        got = forged(protocol=two, took=280, recount=False, manifest=lambda m: m.update(parallel=1))["reach"]
        self.assertEqual(got, "failed: the manifest states a pool of 1 workers and the protocol's is 2")
        self.assertTrue(forged(recount=False, manifest=lambda m: m.pop("parallel"))["reach"].startswith("failed: the manifest states a pool of None workers"))

    def test_an_endpoint_with_no_rows_at_all_is_never_called_ok(self):
        """An endpoint the slot started has rows, and one it did not reach has rows that say so. Rows that are simply not
        there were passed over as "has no rows"."""
        last = drawn_order(SLOT, hour_line(SLOT)["salt"])[1][-1][1]
        each = len(made_rows(SLOT, "x")) // len(TAGS)
        got = forged(rows=lambda rows: [r for r in rows if r["tag"] != last])
        self.assertEqual(got["reach"], "failed: 1 of the 3 endpoints of the drawn order has no rows, and the slot finished: an endpoint that was started has rows, "
                                       "and one that was not reached has rows that say so")
        self.assertEqual(got["requests"], "failed: %d planned requests have no row" % each)
        got = forged(rows=lambda rows: [r for r in rows if r["tag"] == last])["reach"]
        self.assertTrue(got.startswith("failed: 2 of the 3 endpoints of the drawn order have no rows, and the slot finished"), got)
        # a slot that died had not started on every endpoint: that is said, and not called ok
        died = lambda m: [m.update(state="failed", error="KeyboardInterrupt: "), m.update(void=run.voids(m))]
        got = forged(rows=lambda rows: [r for r in rows if r["tag"] != last][:20], manifest=died)
        self.assertEqual(got["reach"], "not checked: the slot did not finish, and 1 of the 3 endpoints of the drawn order has no rows: whether the slot would have "
                                       "reached it cannot be said")
        self.assertIn("reach: " + got["reach"], verify.objections(got, pilot=False))
        stopped = lambda m: [m.update(stopped=run.SPENT), m.update(void=run.voids(m))]
        got = forged(rows=lambda rows: [r for r in rows if r["tag"] == last][:5], manifest=stopped)
        self.assertEqual(got["reach"], "not checked: the slot was stopped (spending limit), and 2 of the 3 endpoints of the drawn order have no rows: whether the slot "
                                       "would have reached them cannot be said")

    def test_a_line_of_the_rows_file_that_is_no_row_fails_the_slot_even_when_every_planned_row_is_there(self):
        """A line that cannot be read as a row: the machine died while writing it, or someone put it there. The report
        leaves such a slot out, so the checks must not pass it. With every planned row still there, every digest made to
        agree and the counts right, the three checks that read the rows one by one are the only ones that say so. A line
        that was JSON and no row (a list, a number) used to end the checks with an error instead of an answer."""
        for extra in ('{"slot": "2027-01-1', "[1]", "7", '"text"', "null", "{}x"):
            root = tempfile.mkdtemp()
            folder = write_slot(root)
            with open(os.path.join(folder, "rows.jsonl"), "a") as f:
                f.write(extra + "\n")
            refit(folder, recount=False)
            got = verify.slot(folder, PROTOCOL, verify.read_hours(root))
            self.assertEqual((got["rows"], got["closing"].split(":")[0], got["counts"].split(":")[0]), ("ok", "ok", "ok"), extra)
            for check in ("requests", "reach", "grades"):
                self.assertEqual(got[check], "failed: 1 line of the rows file cannot be read", (check, extra))
            self.assertEqual([o.split(":")[0] for o in verify.objections(got, pilot=False)], ["requests", "reach", "grades"], extra)
        # a row cut short as it was written, and another line after it
        root = tempfile.mkdtemp()
        folder = write_slot(root)
        with open(os.path.join(folder, "rows.jsonl"), "rb") as f:
            raw = f.read()
        with open(os.path.join(folder, "rows.jsonl"), "wb") as f:
            f.write(raw[:-40] + b"\n[]\n")
        refit(folder, recount=False)
        got = verify.slot(folder, PROTOCOL, verify.read_hours(root))
        self.assertEqual(got["requests"], "failed: 2 lines of the rows file cannot be read")
        self.assertTrue(got["counts"].startswith("failed: the manifest states"), got["counts"])

    def test_a_folder_with_no_manifest_fails_every_check(self):
        os.remove(os.path.join(self.folder, "manifest.json"))
        got = self.check()
        self.assertEqual({got[c] for c in verify.CHECKS}, {"failed: the folder holds no manifest that can be read"})

    def test_the_beacon_is_asked_for_the_round_and_its_signature_compared(self):
        with open(os.path.join(self.folder, "manifest.json")) as f:
            salt = json.load(f)["salt"]
        asked = []

        def get(url):
            asked.append(url)
            return {"round": salt["round"], "randomness": salt["value"], "signature": salt["signature"]}
        self.assertEqual(self.check(get=get)["beacon"], "ok: the beacon gives the saved signature for round %d" % salt["round"])
        self.assertEqual(asked, ["%s/%s/public/%d" % (run.BEACON["url"], run.BEACON["chain"], salt["round"])])
        self.assertTrue(self.check(get=lambda url: {"round": salt["round"], "signature": "00"})["beacon"].startswith("failed: the beacon's signature"))

        def down(url):
            raise OSError("no network")
        got = self.check(get=down)
        self.assertEqual(got["beacon"], "not checked: the beacon could not be reached (OSError)")
        self.assertEqual(len(verify.objections(got, pilot=False)), 1)                 # asked for and not had: not taken on trust
        self.assertNotIn("beacon", self.check())


def cut_off(rows, tag="beta"):
    """Turns one answered row into the row of a request that could not reach the router, as the runner writes it."""
    resend(next(r for r in rows if r["tag"] == tag and r["outcome"] == "answered"), unreachable())


class Recount(unittest.TestCase):
    """The report prints a slot's counts from its manifest and takes from it whether the slot is void. No digest inside the
    folder covers the manifest, so both are worked out again from the rows."""

    def test_what_an_untouched_manifest_states_of_its_rows_is_what_the_rows_give(self):
        got = forged()
        rows = made_rows(SLOT, "x")
        self.assertEqual(got["counts"], "ok: the manifest's %d requests, its count of each outcome and the $%.6f it states as charged are what the rows give"
                         % (len(rows), CHARGE * (len(rows) - 1)))
        self.assertEqual(got["void"], "ok: the runner's rule finds no reason in the rows for the slot to be void, and the manifest states none")
        self.assertEqual(verify.objections(got, pilot=False), [])
        self.assertIn("counts", verify.CHECKS)
        self.assertIn("void", verify.CHECKS)

    def test_a_good_slot_made_void_by_hand_in_its_manifest_is_caught(self):
        """Forgeries E1, E2 and E3: a slot that went badly is taken out of the result by one word in its manifest, rows untouched."""
        got = forged(recount=False, manifest=lambda m: m.update(outcomes=dict(m["outcomes"], client_failure=1)))
        self.assertEqual(got["counts"], "failed: the manifest counts 1 `client_failure` and the rows have 0")
        got = forged(recount=False, manifest=lambda m: m.update(transport_bursts=[{"at_utc": SLOT + ":07:11.250Z", "requests": 6, "providers": 4}]))
        self.assertEqual(got["void"], "failed: the manifest states 1 moment at which the measuring machine's own connection broke and the rows give 0")
        self.assertTrue(got["counts"].startswith("ok"), got["counts"])
        got = forged(recount=False, manifest=lambda m: m.update(state="failed", error="KeyboardInterrupt: "))
        self.assertEqual(got["void"], "failed: the manifest says the slot did not finish, and every planned request has its row: nothing was left undone")
        careful = lambda m: [m.update(state="failed", error="KeyboardInterrupt: "), m.update(void=run.voids(m))]      # the list of reasons made to agree as well
        self.assertEqual(forged(recount=False, manifest=careful)["void"], got["void"])
        got = forged(recount=False, manifest=lambda m: [m.update(stopped=run.SPENT), m.update(void=run.voids(m))])
        self.assertEqual(got["void"], "failed: the manifest says the slot was stopped (spending limit), and every planned request has its row: nothing was left undone")
        got = forged(recount=False, manifest=lambda m: [m.update(stopped=run.REFUSED_US), m.update(void=run.voids(m))])
        self.assertEqual(got["void"], "failed: the manifest says the router refused the paying account, and no row is such a refusal")
        got = forged(recount=False, manifest=lambda m: m.update(void=["the measuring machine was suspended during 4 requests"]))
        self.assertEqual(got["void"], "failed: the manifest states 1 reason for which the slot is void (the measuring machine was suspended during 4 requests) and the "
                                      "runner's rule gives none for these rows")

    def test_a_void_slot_counted_by_taking_its_reason_out_of_the_manifest_is_caught(self):
        """Forgery E4: one request could not reach the router, so the slot is void. Afterwards the outcome is taken out of
        the manifest's counts and the list of reasons emptied; the row still says what happened."""
        root = tempfile.mkdtemp()
        honest = verify.slot(write_slot(root, change=cut_off), PROTOCOL, verify.read_hours(root))       # as the runner leaves it
        self.assertEqual(honest["void"], "ok: the slot is void for the 1 reason its manifest states. Recounted from the rows: the measuring machine could not reach "
                                         "the router for 1 requests")
        self.assertTrue(honest["counts"].startswith("ok"), honest["counts"])

        def hide(m):
            m["outcomes"] = dict({k: v for k, v in m["outcomes"].items() if k != "client_failure"}, answered=m["outcomes"]["answered"] + 1)
            m["void"] = []
        got = forged(change=cut_off, recount=False, manifest=hide)
        self.assertEqual(got["counts"], "failed: the manifest counts %d `answered` and the rows have %d; the manifest counts 0 `client_failure` and the rows have 1"
                         % (len(made_rows(SLOT, "x")) - 1, len(made_rows(SLOT, "x")) - 2))
        self.assertEqual(got["void"], "failed: the manifest states no reason for which the slot is void and the runner's rule gives 1 for these rows (the measuring "
                                      "machine could not reach the router for 1 requests)")
        got = forged(change=cut_off, recount=False, manifest=lambda m: m.update(void=[]))                  # only the list emptied: the counts still give the reason
        self.assertTrue(got["counts"].startswith("ok") and got["void"].startswith("failed: the manifest states no reason"), got)

    def test_the_number_of_requests_and_the_charge_a_manifest_states_are_recounted(self):
        rows = len(made_rows(SLOT, "x"))
        got = forged(recount=False, manifest=lambda m: m.update(requests=rows - 28))
        self.assertEqual(got["counts"], "failed: the manifest states %d requests and the folder holds %d rows" % (rows - 28, rows))
        got = forged(recount=False, manifest=lambda m: m.update(charged_usd=0.5))
        self.assertEqual(got["counts"], "failed: the manifest states $0.500000 charged and the rows' charges add up to $%.6f" % (CHARGE * (rows - 1)))
        self.assertTrue(forged(recount=False, manifest=lambda m: m.update(charged_usd=m["charged_usd"] + 4e-7))["counts"].startswith("ok"))    # the manifest keeps six places
        self.assertTrue(forged(recount=False, manifest=lambda m: m.update(charged_usd=m["charged_usd"] + 2e-6))["counts"].startswith("failed"))
        got = forged(recount=False, manifest=lambda m: m.pop("outcomes"))
        self.assertEqual(got["counts"], "not checked: the manifest does not state its outcomes")
        got = forged(recount=False, manifest=lambda m: m.update(state="running"))
        self.assertEqual(got["counts"], "not checked: the manifest says the slot was still running: it was written before the first request and never again, so it "
                                        "does not state what the rows hold")

    def test_the_charges_are_added_so_that_every_python_gives_the_same_sum(self):
        """Added one after another, small charges beside a large one are lost on a Python before 3.12 and kept on a later
        one. The sum is made exactly, so the check answers the same on both."""
        def uneven(rows):
            charged = [r for r in rows if r["charged_usd"] is not None]
            charged[0]["charged_usd"] = 1e16
            for r in charged[1:]:
                r["charged_usd"] = 1.0
        exact = math.fsum([1e16] + [1.0] * (len(made_rows(SLOT, "x")) - 2))
        self.assertNotEqual(exact, 1e16)
        root = tempfile.mkdtemp()
        folder = write_slot(root, change=uneven, fix=lambda m: m.update(charged_usd=exact))
        got = verify.slot(folder, PROTOCOL, verify.read_hours(root))["counts"]
        self.assertTrue(got.startswith("ok"), got)

    def test_a_slot_that_did_not_finish_is_void_by_its_manifests_word_and_that_is_said(self):
        got = forged(rows=lambda rows: rows[:40], manifest=lambda m: [m.update(state="failed", error="KeyboardInterrupt: "), m.update(void=run.voids(m))])
        self.assertEqual(got["void"], "ok: the slot is void for the 1 reason its manifest states. Taken from the manifest, which the rows cannot show: the slot did not "
                                      "finish (KeyboardInterrupt: )")
        self.assertTrue(got["counts"].startswith("ok"), got["counts"])

    def test_the_rule_for_a_void_slot_is_the_code_s_own_so_a_slot_measured_by_other_code_is_not_held_to_it(self):
        got = forged(recount=False, manifest=lambda m: m.update(code_sha="beef" * 16))
        self.assertEqual(got["void"], "not checked: the slot was measured by other code (beefbeefbeef) than the code here (%s), and the rule that makes a slot void "
                                      "is the code's own" % run.code_sha()[:12])
        self.assertTrue(got["counts"].startswith("ok"), got["counts"])                                  # counting rows needs no code of the slot's

    def test_a_slot_whose_last_request_ended_after_its_hour_ran_past_it_whatever_its_manifest_says(self):
        def late(rows):
            rows[-1].update(started_utc=SLOT + ":59:58.000Z", elapsed=9.5, generation_id=router_id(SLOT + ":59:59"))
        root = tempfile.mkdtemp()
        honest = verify.slot(write_slot(root, change=late), PROTOCOL, verify.read_hours(root))
        self.assertEqual(honest["void"], "ok: the slot is void for the 1 reason its manifest states. Recounted from the rows: the slot ran past its hour")
        got = forged(change=late, recount=False, manifest=lambda m: m.update(finished_utc=SLOT + ":21:00Z", void=[]))
        self.assertEqual(got["void"], "failed: the manifest states no reason for which the slot is void and the runner's rule gives 1 for these rows (the slot ran "
                                      "past its hour)")


def one(rows, workload, tag="beta", turn=0, repeat=0):
    return next(r for r in rows if (r["tag"], r["workload"], r["repeat"], r["turn"]) == (tag, workload, repeat, turn))


def every_way(rows):
    """Gives a slot one row of every way a request can end, each as the runner writes it."""
    def got(row, pieces, finish="stop", **more):
        return streamed(row["provider"], row["started_utc"], pieces, finish, **more)
    row = one(rows, "long_session")
    resend(row, got(row, [{"content": "QX-00000"}]), 2.0)                                                # answered, and wrong
    row = one(rows, "chat_short")
    resend(row, got(row, [{"content": "Too short."}]), 2.0)                                               # fewer words than asked for: incomplete
    row = one(rows, "chat_short", repeat=1)
    resend(row, got(row, [{"content": "word " * 300}], "length"), 2.0)                                    # cut off by its length
    row = one(rows, "chat_short", repeat=2)
    resend(row, got(row, [{"reasoning": "thinking " * 50}], "length"), 2.0)                               # used its tokens on thinking
    row = one(rows, "long_answer")
    resend(row, got(row, [{"reasoning": "thinking " * 50}]), 2.0)                                         # thought and gave no answer
    row = one(rows, "ledger")
    resend(row, got(row, []), 2.0)                                                                        # an empty reply
    row = one(rows, "tool_call")
    resend(row, got(row, [{"content": "partly"}], None, more=[{"error": {"code": 502, "message": "upstream closed"}}]), 2.0)    # an error inside the stream
    row = one(rows, "tool_call", repeat=1)
    resend(row, got(row, [{"content": "partly"}], None, failure="transport"), 2.0)                        # the connection broke
    row = one(rows, "tool_call", repeat=2)
    resend(row, got(row, [], None, failure="timeout"), 300.2)                                             # nothing came until the deadline
    row = one(rows, "json_schema")
    resend(row, refusal(503, row["provider"]))                                                            # the provider's own failure
    row = one(rows, "json_schema", repeat=1)
    resend(row, refusal(404, message="No endpoints found"))                                               # refused, no provider named: counts against the endpoint
    row = one(rows, "schema_only")
    resend(row, refusal(404, reasons=["paid-model-training-violation-by-account"]))                       # the paying account's own setting: set aside
    row = one(rows, "long_session", turn=1)
    resend(row, replied(workloads.build("long_session", 0, row["slot"], row["tag"], model=MODEL, salt=hour_line(row["slot"])["salt"])[1], row["provider"],
                        row["started_utc"]), 2.0, clock_gap=3.0)                                           # the measuring machine slept through it
    row = one(rows, "long_session", turn=2)
    unsend(row, "out_of_time", "not sent: the endpoint had used 600 seconds of the slot and 600 are its limit")
    resend(one(rows, "chat_short", "alpha"), unreachable())                                               # the router could not be reached
    resend(one(rows, "chat_short", "alpha", repeat=2), refusal(402, message="Insufficient credits"))      # the router refused the paying account
    unsend(one(rows, "long_answer", "alpha"), "harness_error", "KeyError: 'x'")                           # a fault inside the measuring code


class Regrade(unittest.TestCase):
    """What a row says of its own reply (how the request ended, whether the answer is right) decides what the report counts.
    Both follow from what the same row saved, by the runner's own rules and the grader, so they are worked out again."""

    def test_an_untouched_slot_states_for_every_row_what_the_runner_and_the_grader_give_for_what_the_row_saved(self):
        rows = len(made_rows(SLOT, "x"))
        got = forged()
        self.assertEqual(got["grades"], "ok: all %d rows of requests that were sent state the outcome and the verdict that the runner's rules and the grader give "
                                        "for what each row saved" % rows)
        self.assertIn("grades", verify.CHECKS)
        self.assertEqual(verify.objections(got, pilot=False), [])

    def test_every_way_a_request_can_end_is_worked_out_again_as_the_runner_wrote_it(self):
        root = tempfile.mkdtemp()
        folder = write_slot(root, change=every_way)
        with open(os.path.join(folder, "rows.jsonl")) as f:
            seen = {json.loads(line)["outcome"] for line in f}
        self.assertEqual(seen, {"answered", "incomplete", "cut_off", "no_answer_length", "thinking_only", "empty", "stream_error", "transport_error", "timeout",
                                "server_error", "rejected", "account_policy", "client_suspended", "out_of_time", "client_failure", "account_refused",
                                "harness_error", "rate_limited"})
        rows = len(made_rows(SLOT, "x"))
        self.assertEqual(verify.slot(folder, PROTOCOL, verify.read_hours(root))["grades"],
                         "ok: all %d rows of requests that were sent state the outcome and the verdict that the runner's rules and the grader give for what each "
                         "row saved; 2 rows of requests that were not sent carry no reply, as such a row must" % (rows - 2))

    def test_a_rival_made_worse_by_marking_its_right_answers_wrong_is_caught(self):
        """Forgery A4: `correct` set to false on a third of one endpoint's answers, the reply text untouched, every digest fixed."""
        def worse(rows):
            mine = [r for r in rows if r["tag"] == "beta" and r["correct"]]
            for r in mine[::3]:
                r["correct"] = False
        third = len(range(0, len(made_rows(SLOT, "x")) // len(TAGS), 3))
        got = forged(rows=worse)["grades"]
        self.assertTrue(got.startswith("failed: %d rows state another outcome or verdict than the runner's rules and the grader give for what they saved (the first: "
                                       "a/m `beta`, " % third), got)
        self.assertTrue(got.endswith(": the row says answered and wrong; what it saved gives answered and right)"), got)
        self.assertTrue(forged(rows=lambda rows: one(rows, "ledger").update(correct=None))["grades"].startswith("failed: 1 row states"))

    def test_bad_rows_relabelled_as_answered_and_right_are_caught(self):
        """Forgery A5: the rows of requests that timed out set to `answered`, `correct: true`, and nothing else."""
        def timed_out(rows):
            for r in [r for r in rows if r["tag"] == "alpha" and r["workload"] == "chat_short"]:
                resend(r, streamed(r["provider"], r["started_utc"], [], None, failure="timeout"), 300.2)
        self.assertTrue(forged(change=timed_out)["grades"].startswith("ok"))                              # as the runner left it

        def lazily(rows):
            for r in rows:
                if r["outcome"] == "timeout":
                    r.update(outcome="answered", correct=True)
        got = forged(change=timed_out, rows=lazily)["grades"]
        self.assertTrue(got.startswith("failed: 3 rows state another outcome or verdict") and got.endswith(
            "chat_short 0, turn 0: the row says answered and right; what it saved gives timeout and wrong)"), got)

        def with_more_care(rows):                                       # the client's own word for the failure taken out as well
            for r in rows:
                if r["outcome"] == "timeout":
                    r.update(outcome="answered", correct=True, failure=None)
        got = forged(change=timed_out, rows=with_more_care)["grades"]
        self.assertTrue(got.endswith("the row says answered and right; what it saved gives empty and wrong)"), got)

        def with_an_ending(rows):                                       # and the reply said to have begun and ended, with no text in it
            for r in rows:
                if r["outcome"] == "timeout":
                    r.update(outcome="answered", correct=True, failure=None, first_answer=0.5, first_token=0.5, last_token=1.8, finish="stop")
        got = forged(change=timed_out, rows=with_an_ending)["grades"]
        self.assertTrue(got.endswith("the row says answered and right; what it saved gives incomplete and wrong)"), got)

    def test_bad_rows_set_aside_by_one_word_are_caught(self):
        """Forgery A9: `outcome` changed from `timeout` to `router_refused`, nothing else. A request is set aside as the
        router's refusal only when the reply was a refusal and the listing saved with the slot showed the endpoint as not available."""
        def timed_out(rows):
            for r in [r for r in rows if r["tag"] == "alpha" and r["workload"] == "chat_short"]:
                resend(r, streamed(r["provider"], r["started_utc"], [], None, failure="timeout"), 300.2)

        def reworded(word, **more):
            def change(rows):
                for r in rows:
                    if r["outcome"] == "timeout":
                        r.update(outcome=word, **more)
            return forged(change=timed_out, rows=change)["grades"]
        got = reworded("router_refused")
        self.assertTrue(got.startswith("failed: 3 rows state another outcome or verdict") and got.endswith(
            "the row says router_refused and wrong; what it saved gives timeout and wrong)"), got)
        self.assertTrue(reworded("router_refused", correct=None, router_status=-1).endswith("the row says router_refused and set aside; what it saved gives timeout and wrong)"))
        for word in ("account_policy", "client_failure", "client_suspended", "account_refused"):
            self.assertTrue(reworded(word, correct=None).startswith("failed: 3 rows state another outcome or verdict"), word)
        for word in ("harness_error", "not_reached", "out_of_time"):
            self.assertEqual(reworded(word, correct=None), "failed: 3 rows say their requests were not sent and carry what a request that was sent leaves", word)

        def limited(rows):                                              # a provider's rate limit reworded as the paying account's own setting
            for r in rows:
                if r["outcome"] == "rate_limited":
                    r.update(outcome="account_policy", correct=None)
        self.assertTrue(forged(rows=limited)["grades"].endswith("the row says account_policy and set aside; what it saved gives rate_limited and wrong)"))

    def test_a_refusal_is_the_routers_only_where_the_saved_listing_showed_the_endpoint_as_not_available(self):
        root = tempfile.mkdtemp()
        line = hour_line(SLOT)

        def unnamed(rows):
            row = one(rows, "ledger")
            resend(row, refusal(404, message="No endpoints found"))
            self.assertEqual(row["outcome"], "rejected")
        folder = write_slot(root, change=unnamed)
        with open(os.path.join(folder, "manifest.json")) as f:
            manifest = json.load(f)
        with open(os.path.join(folder, "rows.jsonl")) as f:
            rows = [json.loads(row) for row in f]

        def check(rows, listed):
            return verify.grades_check(manifest, rows, {MODEL: listed}, PROTOCOL)
        self.assertTrue(check(rows, listing()).startswith("ok"))
        aside = [dict(r, outcome="router_refused", correct=None, router_status=-1) if r["outcome"] == "rejected" else r for r in rows]
        self.assertTrue(check(aside, listing()).endswith("the row says router_refused and set aside; what it saved gives rejected and wrong)"), check(aside, listing()))
        down = listing()
        next(e for e in down["data"]["endpoints"] if e["tag"] == "beta")["status"] = -2
        self.assertTrue(check(aside, down).startswith("ok"), check(aside, down))                          # the listing saved with the slot showed it as not available
        self.assertTrue(check(rows, down).endswith("the row says rejected and wrong; what it saved gives router_refused and set aside)"))
        self.assertEqual(line["salt"], manifest["salt"]["value"])

    def test_a_row_moved_to_another_table_by_its_label_is_caught(self):
        def moved(rows):
            one(rows, "long_session", turn=1)["label"] = "long_context"
        self.assertEqual(forged(rows=moved)["grades"], "failed: 1 row carries another label than its request has (the first: a/m `beta`, long_session 0, turn 1: "
                                                      "`long_context` where the request is a `cached_turn`)")

        def unanswered(rows):                                           # as the runner writes it: no earlier turn of the session was answered, so nothing was cached
            for turn in (0, 1, 2):
                row = one(rows, "long_session", turn=turn)
                resend(row, refused(row["provider"]))
                row["label"] = "long_context"
        self.assertTrue(forged(change=unanswered)["grades"].startswith("ok"))
        got = forged(change=unanswered, rows=lambda rows: one(rows, "long_session", turn=2).update(label="cached_turn"))["grades"]
        self.assertTrue(got.endswith("`cached_turn` where the request is a `long_context`)"), got)

    def test_a_reply_the_measuring_code_could_not_read_counts_against_its_endpoint_as_written_and_a_right_answer_cannot_be_called_unreadable(self):
        def unread(rows):                                               # the runner's own row for a reply it could not make a row of
            row = one(rows, "ledger")
            base = {name: row[name] for name in NAMED}
            row.update(run._unanswered(base, "unreadable", detail="KeyError: 'cached'", correct=False, request_sha=row["request_sha"], status=200, failure=None,
                                       connected=0.05, responded=0.2, clock_gap=0.0, elapsed=2.0, raw="data: {}"))
        rows = len(made_rows(SLOT, "x"))
        self.assertEqual(forged(change=unread)["grades"],
                         "ok: %d of the %d rows of requests that were sent state the outcome and the verdict that the runner's rules and the grader give for what "
                         "each row saved; 1 row says the measuring code could not read the reply, which counts against its endpoint and cannot be worked out again"
                         % (rows - 1, rows))
        got = forged(rows=lambda rows: one(rows, "ledger").update(outcome="unreadable", correct=False))["grades"]
        self.assertTrue(got.endswith("the row says unreadable and wrong; what it saved gives answered and right)"), got)

    def test_a_refusal_whose_text_was_saved_cut_is_worked_out_from_the_provider_the_row_names_and_is_never_taken_on_trust_when_it_sets_a_request_aside(self):
        long = "x" * (2 * run.ERROR_CHARS)

        def cut(rows):                                                  # a provider's long error page inside the router's refusal
            row = one(rows, "ledger")
            got = refusal(503, row["provider"])
            got["error_body"] = json.dumps({"error": {"message": long, "code": 503, "metadata": {"raw": long, "provider_name": row["provider"]}}})
            resend(row, got)
            self.assertEqual((row["outcome"], len(row["error_body"]), row["refused_by"]), ("server_error", run.ERROR_CHARS, row["provider"]))
        self.assertTrue(forged(change=cut)["grades"].startswith("ok: all "))

        def aside(rows):
            one(rows, "ledger").update(outcome="account_policy", correct=None)
        self.assertTrue(forged(change=cut, rows=aside)["grades"].startswith("failed: 1 row states another outcome"))

        def padded(rows):                                               # a refusal that names no provider, its text made too long to read
            for r in rows:
                if r["outcome"] == "rate_limited":
                    r.update(outcome="account_policy", correct=None, refused_by=None, error_body=("{" + long)[:run.ERROR_CHARS])
        self.assertEqual(forged(rows=padded)["grades"], "not checked: 1 row is set aside for a refusal whose text was saved cut at %d characters and names no "
                                                       "provider, so its outcome cannot be worked out again" % run.ERROR_CHARS)

    def test_a_slot_measured_by_other_code_is_not_graded_by_this_code_and_that_is_said(self):
        got = forged(recount=False, manifest=lambda m: m.update(code_sha="beef" * 16))
        self.assertEqual(got["grades"], "not checked: the slot was measured by other code (beefbeefbeef) than the code here (%s), whose grader and whose rules for "
                                        "an outcome are not the slot's" % run.code_sha()[:12])


class UnderWhichProtocol(unittest.TestCase):
    """A slot's manifest states the fingerprint of the protocol it was measured under. The checks rebuild a slot's requests,
    its draw and its cut-off from the protocol they are given, so that must be the slot's own."""

    def test_the_manifest_states_the_fingerprint_of_the_protocol_the_checks_are_given(self):
        got = forged()
        self.assertEqual(got["protocol"], "ok: the manifest states the fingerprint of the protocol given here (%s)" % run._sha(PROTOCOL)[:12])
        self.assertIn("protocol", verify.CHECKS)

    def test_a_protocol_edited_after_the_slots_were_measured_is_not_the_one_their_manifests_state(self):
        """Forgery H1a: `protocol.json` alone is changed afterwards (here the operator's tags, the window, the models) and
        the slots are left as they are. The report already left such slots out; the checks said nothing."""
        root = tempfile.mkdtemp()
        folder = write_slot(root)
        for edited in (dict(PROTOCOL, operator={"name": "Alpha Inc", "tags": ["alpha/fast"]}), dict(PROTOCOL, operator={"name": "Beta Corp", "tags": ["beta"]}),
                       dict(PROTOCOL, window={"first_hour": "2027-01-11T00", "hours": 20}), dict(PROTOCOL, models=PROTOCOL["models"] + [{"id": "b/m", "rank": 2}]),
                       dict(PROTOCOL, source="Source: another ranking")):
            got = verify.slot(folder, edited, verify.read_hours(root))
            self.assertEqual(got["protocol"], "failed: the manifest states that the slot was measured under the protocol with the fingerprint %s, and the protocol "
                                              "given here has %s" % (run._sha(PROTOCOL)[:12], run._sha(edited)[:12]))
            self.assertIn("protocol: " + got["protocol"], verify.objections(got, pilot=False))
        got = forged(recount=False, manifest=lambda m: m.pop("protocol_sha"))
        self.assertEqual(got["protocol"], "failed: the manifest states no fingerprint of the protocol the slot was measured under")
        got = forged(recount=False, manifest=lambda m: m.update(protocol_sha=7))
        self.assertTrue(got["protocol"].startswith("failed: the manifest states that the slot was measured under the protocol with the fingerprint 7, and"))

    def test_a_window_cut_short_after_the_slots_were_measured_is_refused_though_every_manifest_agrees(self):
        """Forgery H2b: the window in `protocol.json` is cut short once the slots are in (its last hours went badly) and
        every manifest is made to state the new protocol's fingerprint. A slot that is not a pilot runs only under a
        frozen protocol whose window is the one its release day gives and whose draw is the one draw, so the checks ask
        the runner's own rule of the protocol they are given."""
        first = PROTOCOL["window"]["first_hour"]
        for edited, why in ((dict(PROTOCOL, window={"first_hour": first, "hours": 320}), "the protocol's window (320 hours from %s) is not the one its release day gives" % first),
                            ({k: v for k, v in PROTOCOL.items() if k != "release_day"}, "the protocol does not state the day it was released"),
                            (dict(PROTOCOL, draw_of=24), "the protocol draws one hour in 24"),
                            (dict(PROTOCOL, status="draft"), "the protocol is not frozen")):
            root = tempfile.mkdtemp()
            got = verify.slot(write_slot(root, protocol=edited), edited, verify.read_hours(root))
            self.assertTrue(got["protocol"].startswith("failed: the manifest states the fingerprint of the protocol given here (%s), and no slot that is not a pilot "
                                                       "runs under that protocol: %s" % (run._sha(edited)[:12], why)), got["protocol"])
            self.assertIn("protocol: " + got["protocol"], verify.objections(got, pilot=False))
        draft = dict(PROTOCOL, status="draft")                        # a pilot is a trial, and a trial runs under a draft
        got = verify.slot(write_slot(tempfile.mkdtemp(), pilot=True, protocol=draft, log=False), draft, None)
        self.assertEqual(got["protocol"], "ok: the manifest states the fingerprint of the protocol given here (%s)" % run._sha(draft)[:12])

    def test_a_pilot_may_be_run_on_the_first_models_of_the_protocol_and_that_cut_is_worked_out(self):
        whole = dict(PROTOCOL, models=[{"id": MODEL, "rank": 1}, {"id": "b/m", "rank": 2}, {"id": "c/m", "rank": 3}])
        cut = dict(whole, models=whole["models"][:1])                 # what `provbench run --pilot --models 1` measures under
        root = tempfile.mkdtemp()
        folder = write_slot(root, pilot=True, protocol=cut, log=False)
        got = verify.slot(folder, whole, None)
        self.assertEqual(got["protocol"], "ok: the manifest states the fingerprint of the protocol given here cut to its first model, as a pilot may be run (%s)"
                         % run._sha(cut)[:12])
        self.assertTrue(verify.slot(folder, cut, None)["protocol"].startswith("ok: the manifest states the fingerprint of the protocol given here ("))
        other = dict(whole, models=[{"id": "b/m", "rank": 1}, {"id": MODEL, "rank": 2}])
        got = verify.slot(folder, other, None)
        self.assertEqual(got["protocol"], "not checked: a pilot may be run under a cut or an earlier draft of the protocol; this one states the fingerprint %s, which "
                                          "is neither that of the protocol given here (%s) nor that of its first models" % (run._sha(cut)[:12], run._sha(other)[:12]))
        self.assertNotIn("protocol: " + got["protocol"], verify.objections(got, pilot=True))
        self.assertIn("protocol: " + got["protocol"], verify.unchecked(got))
        folder = write_slot(tempfile.mkdtemp(), protocol=cut, log=False)         # a slot that is not a pilot has no such leave
        self.assertTrue(verify.slot(folder, whole, None)["protocol"].startswith("failed: the manifest states that the slot was measured under"))
        got = forged(pilot=True, log=False, recount=False, manifest=lambda m: m.pop("protocol_sha"))
        self.assertEqual(got["protocol"], "not checked: the manifest of this pilot states no fingerprint of the protocol it was measured under")


class Listings(unittest.TestCase):
    """The requests of a slot, the order of its endpoints and the labels of its rows are all rebuilt from the router's listing
    saved with the slot. The manifest states the listing's digest; nothing read it."""

    def test_the_saved_listings_have_the_digests_the_manifest_states(self):
        got = forged()
        self.assertEqual(got["listings"], "ok: 1 saved listing has the digest the manifest states")
        self.assertIn("listings", verify.CHECKS)

    def test_an_endpoint_made_to_vanish_from_a_slot_shows_in_the_digest_of_its_listing(self):
        """Forgery F3: the endpoints that did badly are cut from the saved listing, their rows deleted, the order drawn again
        for the listing that is left and the other rows restamped to follow it, every digest of rows and manifest fixed.
        What is left is a whole slot of fewer endpoints: here it is written as one, and only the listing's digest in the
        manifest is still the one the slot wrote."""
        full = hashlib.sha256(json.dumps(listing()).encode()).hexdigest()
        left = hashlib.sha256(json.dumps(listing(("beta",))).encode()).hexdigest()
        got = forged(tags=("beta",), recount=False, manifest=lambda m: m.update(listings_sha256={MODEL: full}))
        self.assertEqual(got["listings"], "failed: the saved listing of a/m has the digest %s and the manifest states %s" % (left[:12], full[:12]))
        self.assertEqual(verify.objections(got, pilot=False), ["listings: " + got["listings"]])       # every other check passes: nothing else shows it

    def test_a_listing_changed_or_taken_away_after_the_slot_is_caught(self):
        def cut(folder):
            path = os.path.join(folder, "listings", MODEL.replace("/", "__") + ".json")
            with open(path, "w") as f:
                json.dump(listing(("beta",)), f)
        root = tempfile.mkdtemp()
        folder = write_slot(root)
        cut(folder)
        got = verify.slot(folder, PROTOCOL, verify.read_hours(root))
        self.assertTrue(got["listings"].startswith("failed: the saved listing of a/m has the digest "), got["listings"])
        os.remove(os.path.join(folder, "listings", MODEL.replace("/", "__") + ".json"))
        self.assertEqual(verify.slot(folder, PROTOCOL, verify.read_hours(root))["listings"], "failed: the folder holds no listing of a/m")
        got = forged(recount=False, manifest=lambda m: m.update(listings_sha256={"b/m": "ab" * 32}))
        self.assertEqual(got["listings"], "failed: the manifest states no digest for the listing of a/m; the folder holds no listing of b/m")

    def test_a_manifest_that_states_no_digest_for_its_listings_is_said_to_have_none(self):
        for change in (lambda m: m.pop("listings_sha256"), lambda m: m.update(listings_sha256={}), lambda m: m.update(listings_sha256="ab" * 32)):
            got = forged(recount=False, manifest=change)
            self.assertEqual(got["listings"], "no digest: the manifest states none for the router's listings, so nothing shows the saved listings are the ones "
                                              "the slot used")
            self.assertIn("listings: " + got["listings"], verify.objections(got, pilot=False))
            self.assertNotIn("listings: " + got["listings"], verify.objections(got, pilot=True))


def moved(seconds):
    """A change to a slot's rows: every row stamped `seconds` later, and its router id with it."""
    def change(rows):
        for r in rows:
            whole, part = divmod(int(round((run._seconds(r["started_utc"]) + seconds) * 1000)), 1000)
            r["started_utc"] = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(whole)) + ".%03dZ" % part
            if r["generation_id"]:
                r["generation_id"] = router_id(r["started_utc"])
    return change


class Start(unittest.TestCase):
    """A slot's first request leaves within 120 seconds of the start of its hour, or the slot does not run. The runner holds
    that; afterwards it rested on two times in the manifest. The rows state when each request was made."""

    def test_the_earliest_row_of_a_slot_is_stamped_in_the_first_seconds_of_its_hour_as_its_manifest_says(self):
        got = forged()
        self.assertEqual(got["start"], "ok: the earliest row is stamped 41 seconds after the slot's hour began (%d are allowed), which is when the manifest says "
                                       "the first request left" % run.START_WITHIN)
        self.assertIn("start", verify.CHECKS)

    def test_a_slot_begun_late_and_given_an_early_start_in_its_manifest_is_caught(self):
        """Forgery D3: the slot is run 25 minutes into its hour, where the rule would not let it run. Afterwards only the
        manifest is changed: it says the slot began in the first seconds. No row is touched: the first is stamped 25 minutes in."""
        late = moved(25 * 60 - 41.25)
        got = forged(change=late, recount=False, manifest=lambda m: m.update(started_utc=SLOT + ":00:07Z", first_request_utc=SLOT + ":00:07Z"))
        self.assertEqual(got["start"], "failed: the earliest row is stamped 1500 seconds after the slot's hour began, and a slot's first request leaves within %d "
                                       "seconds of its hour or the slot does not run; the manifest says the first request left at %s:00:07Z and the earliest row is "
                                       "stamped %s:25:00.000Z" % (run.START_WITHIN, SLOT, SLOT))
        self.assertEqual(verify.objections(got, pilot=False), ["start: " + got["start"]])          # no other check shows it
        # the manifest left saying when the slot began: then the runner's own rule makes the slot void, and a manifest that does not say so fails that check too
        got = forged(change=late, recount=False, manifest=lambda m: m.update(started_utc=SLOT + ":25:00Z", first_request_utc=SLOT + ":25:00Z", void=[]))
        self.assertTrue(got["start"].startswith("failed: the earliest row is stamped 1500 seconds after the slot's hour began"), got["start"])
        self.assertTrue(got["void"].startswith("failed: the manifest states no reason"), got["void"])

    def test_the_seconds_allowed_are_the_runners_and_the_slack_is_the_one_between_a_turn_coming_and_its_row(self):
        def at(seconds):
            first = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(run._hour(SLOT) + int(seconds)))
            return forged(change=moved(seconds - 41.25), recount=False, manifest=lambda m: m.update(started_utc=first, first_request_utc=first))["start"]
        self.assertTrue(at(120.9).startswith("ok: the earliest row is stamped 120 seconds after"), at(120.9))      # the runner lets a slot start at second 120
        self.assertTrue(at(120 + 1 + verify.START_SLACK).startswith("ok"))
        self.assertTrue(at(120 + 1.5 + verify.START_SLACK).startswith("failed: the earliest row is stamped 126 seconds after the slot's hour began, and"))
        got = forged(change=moved(-45.0))["start"]
        self.assertTrue(got.startswith("failed: the earliest row is stamped before the slot's hour began; the manifest says"), got)

    def test_the_manifests_word_for_the_first_request_is_held_to_the_earliest_row(self):
        got = forged(recount=False, manifest=lambda m: m.update(first_request_utc=SLOT + ":00:20Z"))["start"]
        self.assertEqual(got, "failed: the manifest says the first request left at %s:00:20Z and the earliest row is stamped %s:00:41.250Z" % (SLOT, SLOT))
        self.assertTrue(forged(recount=False, manifest=lambda m: m.update(first_request_utc=SLOT + ":00:43Z"))["start"].startswith("ok"))     # two clocks' worth of slack
        self.assertTrue(forged(recount=False, manifest=lambda m: m.update(first_request_utc=SLOT + ":00:44Z"))["start"].startswith("failed: the manifest says"))
        got = forged(recount=False, manifest=lambda m: m.update(started_utc=SLOT + ":03:00Z"))["start"]
        self.assertEqual(got, "failed: the manifest says the command was started at %s:03:00Z, after the earliest row, which is stamped %s:00:41.250Z" % (SLOT, SLOT))
        got = forged(recount=False, manifest=lambda m: m.pop("first_request_utc"))
        self.assertEqual(got["start"], "not checked: the manifest does not say when the slot's first request left")
        self.assertIn("start: " + got["start"], verify.objections(got, pilot=False))
        self.assertEqual(forged(rows=lambda rows: [])["start"], "not checked: the folder holds no row that says when it was made")

    def test_a_pilot_is_not_held_to_the_start_of_an_hour_and_its_manifest_is_still_held_to_its_rows(self):
        late = moved(25 * 60)
        first = SLOT + ":25:41Z"
        got = forged(pilot=True, log=False, change=late, recount=False, manifest=lambda m: m.update(started_utc=first, first_request_utc=first))
        self.assertEqual(got["start"], "ok: the earliest row is stamped when the manifest says the first request left; a pilot is not held to the start of an hour")
        got = forged(pilot=True, log=False, change=late)["start"]
        self.assertTrue(got.startswith("failed: the manifest says the first request left at %s:00:41Z and the earliest row is stamped" % SLOT), got)
        got = forged(pilot=True, log=False, recount=False, manifest=lambda m: m.update(first_request_utc=None))
        self.assertEqual(got["start"], "not checked: the manifest does not say when the slot's first request left")
        self.assertNotIn("start: " + got["start"], verify.objections(got, pilot=True))


class Pool(unittest.TestCase):
    """The runner sends one endpoint's requests one at a time, and has as many endpoints in progress as its pool has
    workers. Rows that could not have come from that pool were made some other way: an endpoint asked twice at once with
    the better answer kept, or a slot run with more workers than the protocol states."""

    def test_the_rows_of_a_slot_fit_the_pool_one_request_of_an_endpoint_at_a_time_and_no_more_endpoints_than_workers(self):
        self.assertIn("pool", verify.CHECKS)
        self.assertEqual(forged()["pool"], "ok: no request of an endpoint was sent before the one before it had ended, and at most 3 endpoints were in progress at "
                                           "once, where the pool has %d workers" % run.PARALLEL)
        # one worker: the next endpoint is begun the moment the one before it ends, and that is not two at once
        self.assertEqual(forged(protocol=SLOW, took=100)["pool"], "ok: no request of an endpoint was sent before the one before it had ended, and at most 1 endpoint "
                                                                  "was in progress at once, where the pool has 1 worker")
        two = dict(SLOW, parallel=2)
        self.assertTrue(forged(protocol=two, took=280)["pool"].endswith("at most 2 endpoints were in progress at once, where the pool has 2 workers"))
        self.assertTrue(forged(pilot=True, log=False)["pool"].startswith("ok: no request of an endpoint was sent before"))

    def test_a_slot_run_with_more_workers_than_the_protocol_states_is_caught(self):
        """The slot is run with three workers. Its manifest is then made to state the one worker of the protocol, and that
        protocol's fingerprint: no digest covers a manifest. The rows still say three endpoints were in progress at once."""
        one, root = dict(PROTOCOL, parallel=1), tempfile.mkdtemp()
        folder = write_slot(root, protocol=dict(PROTOCOL, parallel=3))
        refit(folder, change=lambda m: m.update(parallel=1, protocol_sha=run._sha(one)))
        got = verify.slot(folder, one, verify.read_hours(root))
        self.assertEqual(got["pool"], "failed: 3 endpoints were in progress at once (at %s), and the pool has 1 worker" % stamp(SLOT, FIRST))
        self.assertEqual(verify.objections(got, pilot=False), ["pool: " + got["pool"]])            # no other check shows it

    def test_two_requests_of_one_endpoint_in_progress_at_once_are_caught(self):
        """One endpoint's request is stamped while the request before it was still running, as when a request is sent twice
        and the better reply kept. The slack is the one a row's stamp is given everywhere else."""
        def early(by):
            def change(rows):
                mine = sorted((r for r in rows if r["tag"] == "beta" and r["elapsed"]), key=lambda r: r["started_utc"])
                before, row = mine[3], mine[4]
                row["started_utc"] = stamp(SLOT, run._seconds(before["started_utc"]) - run._seconds(SLOT + ":00:00.000Z") + before["elapsed"] - by)
                row["generation_id"] = router_id(row["started_utc"])
            return change
        got = forged(took=20.0, rows=early(10.0))
        self.assertEqual(got["pool"], "failed: 1 row of 1 endpoint is stamped before the request of the same endpoint before it had ended: an endpoint is sent one "
                                      "request at a time")
        self.assertEqual(verify.objections(got, pilot=False), ["pool: " + got["pool"]])
        self.assertTrue(forged(took=20.0, rows=early(verify.CLOCK_SLACK - 0.1))["pool"].startswith("ok: "))
        self.assertTrue(forged(took=20.0, rows=early(verify.CLOCK_SLACK + 0.1))["pool"].startswith("failed: 1 row of 1 endpoint"))
        self.assertTrue(forged(took=20.0, rows=early(10.0), pilot=True, log=False)["pool"].startswith("failed: 1 row of 1 endpoint"))

    def test_what_cannot_be_held_against_the_pool_is_said(self):
        got = forged(recount=False, manifest=lambda m: m.update(code_sha="beef" * 16))["pool"]
        self.assertEqual(got, "not checked: the slot was measured by other code (beefbeefbeef) than the code here (%s), whose pool may not be the slot's" % run.code_sha()[:12])

        def untimed(rows):
            rows[5]["started_utc"] = "some time"
        self.assertEqual(forged(rows=untimed)["pool"], "failed: 1 row states no time that can be read")
        self.assertEqual(forged(rows=lambda rows: [])["pool"], "not checked: the folder holds no row")


class Mirrors(unittest.TestCase):
    """What this module works out for itself must be what the runner does. These fail if the two ever differ."""

    def test_the_request_fingerprint_is_the_one_the_runner_saves(self):
        endpoints, salt = universe.endpoints(listing()), "ab" * 32
        for name in workloads.NAMES:
            turns = workloads.build(name, 0, SLOT, "alpha/fast", model=MODEL, salt=salt)
            mark = workloads.nonce(SLOT, "alpha/fast", name, 0, model=MODEL, salt=salt)
            for turn in turns:
                saved = run._send(PROTOCOL, MODEL, endpoints[1], endpoints, name, 0, turn, SLOT,
                                  lambda url, key, body, **limits: {"status": 429, "failure": None, "lines": []}, "key", salt)[0]
                self.assertEqual(verify.request_sha(turn, MODEL, mark), saved, name)

    def test_the_salt_is_the_one_the_runner_takes_from_the_beacon(self):
        got = run.fetch_salt("2026-12-25T03", get=lambda url: dict(ROUND))
        self.assertEqual((got["round"], verify.salt_of(got["signature"])), (ROUND["round"], got["value"]))
        self.assertEqual(verify.salt_of("not hexadecimal"), None)
        self.assertEqual(verify.salt_of(None), None)

    def test_the_draw_is_the_one_the_contract_states(self):
        salt = ROUND["randomness"]
        self.assertEqual(verify.drawn(salt), int(hashlib.sha256(("due|" + salt).encode()).hexdigest()[:8], 16))


class Hours(unittest.TestCase):
    def test_a_line_of_the_log_that_cannot_be_read_does_not_stop_the_check_and_its_hour_does_not_hold(self):
        root = tempfile.mkdtemp()
        with open(os.path.join(root, "hours.jsonl"), "w") as f:
            f.write(json.dumps(hour_line("2027-01-11T05")) + "\n" + '{"hour": "2027-01-11T06", "round": 12, "sign' + "\n")
        log = verify.read_hours(root)
        self.assertEqual(len(log), 2)
        good, bad = verify.hours(log, PROTOCOL)
        self.assertEqual((sorted(good), bad), (["2027-01-11T05"], ["`2027-01-11T06`: a line of the log for this hour cannot be read"]))
        self.assertEqual(verify.undrawn(log), [])                                # it is not an hour whose draw was not fetched: nothing can be said of it

    def test_an_hour_whose_draw_could_not_be_fetched_is_said_so_and_only_the_beacon_can_say_whether_it_was_due(self):
        """The runner writes a line for an hour whose beacon round it could not fetch. From the log alone nobody can tell
        whether that hour was a slot that was never run. The beacon's rounds stay public, so with the network anyone can."""
        hour = "2027-01-11T07"
        lost = {"hour": hour, "round": run.beacon_round(hour), "signature": None, "salt": None, "value": None, "of": 12, "due": None,
                "checked_utc": hour + ":00:02Z", "in_window": True, "started": False, "error": "the randomness beacon could not be reached (URLError)"}
        good, bad = verify.hours([hour_line("2027-01-11T05"), lost], PROTOCOL)
        self.assertEqual(sorted(good), ["2027-01-11T05"])
        self.assertEqual(bad, ["`%s`: its draw was not fetched (the randomness beacon could not be reached (URLError)): the log cannot say whether the hour was due" % hour])
        self.assertEqual(verify.undrawn([hour_line("2027-01-11T05"), lost, dict(lost)]), [hour])

        def beacon(due):
            true = hour_line(hour, due)
            return lambda url: {"round": int(url.rsplit("/", 1)[1]), "signature": true["signature"], "randomness": true["salt"]}
        self.assertEqual(verify.beacon_undrawn([lost], PROTOCOL, beacon(True)),
                         (["`%s`: the log has no draw for this hour, and the beacon's round %d makes it due: a slot that was never run" % (hour, lost["round"])], [], None))
        self.assertEqual(verify.beacon_undrawn([lost], PROTOCOL, beacon(False)),
                         ([], ["`%s`: the log has no draw for this hour; the beacon's round %d says it was not due" % (hour, lost["round"])], None))

        def down(url):
            raise OSError("no network")
        self.assertEqual(verify.beacon_undrawn([lost], PROTOCOL, down), ([], [], "the beacon could not be reached (OSError)"))
        self.assertEqual(verify.beacon_undrawn([lost], PROTOCOL, lambda url: {"round": lost["round"], "signature": "zz", "randomness": "00"}),
                         ([], [], "the beacon gave no signature that can be read for round %d" % lost["round"]))
        self.assertEqual(verify.beacon_undrawn([hour_line("2027-01-11T05")], PROTOCOL, down), ([], [], None))     # nothing to ask about

    def test_a_line_of_the_hours_log_holds_only_when_its_salt_round_and_draw_follow_from_its_signature(self):
        due, quiet = hour_line("2027-01-11T05"), hour_line("2027-01-11T06", due=False)
        good, bad = verify.hours([due, quiet], PROTOCOL)
        self.assertEqual((sorted(good), bad), (["2027-01-11T05", "2027-01-11T06"], []))
        self.assertEqual(due["value"], verify.drawn(due["salt"]))           # the number drawn itself, as the runner writes it
        for change, why in ((dict(due=False), "what it says of the draw is not what its salt draws"), (dict(salt="0" * 64), "its salt is not the SHA-256 of its signature"),
                            (dict(round=due["round"] + 1), "its round is not the round of its hour"), (dict(of=2), "it draws of 2 and the protocol of 12"),
                            (dict(value=5), "what it says of the draw is not what its salt draws"),
                            (dict(value=0), "what it says of the draw is not what its salt draws")):       # the remainder is not the number drawn
            self.assertEqual(verify.hours([dict(due, **change)], PROTOCOL), ({}, ["`2027-01-11T05`: " + why]))
        again = dict(hour_line("2027-01-11T05"), signature=signature("2027-01-11T05x"))
        again["salt"] = verify.salt_of(again["signature"])
        again.update(value=verify.drawn(again["salt"]), due=verify.drawn(again["salt"]) % 12 == 0)
        self.assertEqual(verify.hours([due, again], PROTOCOL), ({}, ["`2027-01-11T05`: the log names this hour more than once and the lines differ"]))
        self.assertEqual(verify.hours([due, dict(due)], PROTOCOL)[1], [])
        self.assertEqual(verify.hours([due], {})[1], ["`2027-01-11T05`: the protocol states no draw"])


    def test_a_line_whose_signature_is_not_the_beacons_passes_every_check_but_the_beacons_own(self):
        """Any made-up signature gives a salt and a draw that agree with each other. Only the beacon can say that an hour the log calls
        "not due" really drew that, so with the network every line of the log is held against it, not just the hours that became slots."""
        true = {h: hour_line(h, due) for h, due in (("2027-01-11T05", True), ("2027-01-11T06", False), ("2027-01-11T07", True))}
        forged = forged_line("2027-01-11T07")
        log = [true["2027-01-11T05"], true["2027-01-11T06"], forged]         # hour 07 was due by the beacon, and the log says it was not
        self.assertEqual(verify.hours(log, PROTOCOL)[1], [])                 # nothing in the saved files shows it
        by_round = {line["round"]: line for line in true.values()}

        def get(url):
            line = by_round[int(url.rsplit("/", 1)[1])]
            return {"round": line["round"], "signature": line["signature"]}
        self.assertEqual(verify.beacon_hours(log, get), (3, ["`2027-01-11T07`: the beacon's signature for round %d is not the line's" % forged["round"]], None))
        self.assertEqual(verify.beacon_hours(log[:2], get), (2, [], None))

        def down(url):
            raise OSError("no network")
        self.assertEqual(verify.beacon_hours(log, down), (0, [], "the beacon could not be reached (OSError)"))
        self.assertEqual(verify.beacon_hours(None, get), (0, [], None))


class CommandLine(unittest.TestCase):
    def run_main(self, *argv, **more):
        more.setdefault("now", PROTOCOL["window"]["first_hour"])      # the hour the window opens, unless a test names another: none of its hours has passed
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = verify.main(list(argv), **more)
        return code, out.getvalue()

    def window(self, upto=8, protocol=PROTOCOL):
        """A data folder as it stands when the first `upto` hours of the window have passed: one slot (hour 05) with its
        folder and its two lines, a line saying "not due" for every other hour, and the protocol's file. Returns the
        data folder and the protocol file's path."""
        root = tempfile.mkdtemp()
        with open(os.path.join(root, "hours.jsonl"), "w") as f:
            for hour in ["2027-01-11T%02d" % n for n in range(upto) if "2027-01-11T%02d" % n < SLOT]:
                f.write(json.dumps(dict(hour_line(hour, due=False), in_window=True, started=False, error=None)) + "\n")
        write_slot(root, protocol=protocol)
        with open(os.path.join(root, "hours.jsonl"), "a") as f:
            for hour in ["2027-01-11T%02d" % n for n in range(upto) if "2027-01-11T%02d" % n > SLOT]:
                f.write(json.dumps(dict(hour_line(hour, due=False), in_window=True, started=False, error=None)) + "\n")
        path = os.path.join(root, "protocol.json")
        with open(path, "w") as f:
            json.dump(protocol, f)
        return root, path

    def relog(self, root, change):
        """Rewrites the hours log: `change` gets its lines and returns the lines to keep."""
        with open(os.path.join(root, "hours.jsonl")) as f:
            lines = [json.loads(line) for line in f]
        with open(os.path.join(root, "hours.jsonl"), "w") as f:
            f.write("".join(json.dumps(line) + "\n" for line in change(lines)))

    def test_every_hour_of_the_window_that_has_passed_has_a_line_and_every_started_slot_a_folder(self):
        root, path = self.window()
        code, text = self.run_main(root, "--protocol", path, now="2027-01-11T08")
        self.assertEqual(code, 0, text)
        self.assertIn("hours log: 8 hours, 8 hold; not held against the beacon (that needs --beacon)\n"
                      "window: 8 of the protocol's 336 hours have passed and each has a line in the hours log; every slot the log shows as started has its folder\n", text)
        # the hour that is running, and the hours to come, need no line yet
        code, text = self.run_main(root, "--protocol", path, now="2027-01-11T09")
        self.assertEqual(code, 1, text)
        self.assertIn("window: 9 of the protocol's 336 hours have passed and 1 has no line in the hours log: `2027-01-11T08`; every slot the log shows as started "
                      "has its folder\n", text)
        code, text = self.run_main(os.path.join(root, SLOT), "--protocol", path, now="2027-01-11T08")       # one slot's folder: the log beside it, and the folders beside the log
        self.assertEqual(code, 0, text)
        self.assertIn("window: 8 of the protocol's 336 hours have passed and each has a line in the hours log; every slot the log shows as started has its folder\n", text)

    def test_an_hour_taken_out_of_the_log_with_its_folder_is_missed(self):
        """Forgery C3: the bad hour's folder is deleted and its lines are taken out of the log. Every line left holds, and
        nothing asked whether every hour of the window had one."""
        root, path = self.window()
        shutil.rmtree(os.path.join(root, SLOT))
        self.relog(root, lambda lines: [line for line in lines if line["hour"] != SLOT])
        code, text = self.run_main(root, "--protocol", path, now="2027-01-11T08")
        self.assertIn("hours log: 7 hours, 7 hold; not held against the beacon (that needs --beacon)\n", text)
        self.assertEqual(code, 1, text)
        self.assertIn("window: 8 of the protocol's 336 hours have passed and 1 has no line in the hours log: `%s`; every slot the log shows as started has its "
                      "folder\n" % SLOT, text)
        self.relog(root, lambda lines: [line for line in lines if line["hour"] not in ("2027-01-11T01", "2027-01-11T02", "2027-01-11T07")])
        code, text = self.run_main(root, "--protocol", path, now="2027-01-11T08")
        self.assertEqual(code, 1, text)
        self.assertIn("window: 8 of the protocol's 336 hours have passed and 4 have no line in the hours log: `2027-01-11T01` to `2027-01-11T02`, `%s`, "
                      "`2027-01-11T07`; every slot" % SLOT, text)

    def test_a_slot_the_log_shows_as_started_must_have_its_folder(self):
        """Forgeries C5 and C6: the folder is deleted, or moved away, and the log is left as it is: it still says the slot
        started and ended. With no folder nothing was checked, and the command ended with 0."""
        root, path = self.window()
        shutil.rmtree(os.path.join(root, SLOT))
        code, text = self.run_main(root, "--protocol", path, now="2027-01-11T08")
        self.assertEqual(code, 1, text)
        self.assertIn("window: 8 of the protocol's 336 hours have passed and each has a line in the hours log; 1 slot the log shows as started has no folder beside "
                      "the log: `%s`\n" % SLOT, text)
        # a slot that died: the line written before its first request, and no closing line
        self.relog(root, lambda lines: [dict(line, started=True) if line["hour"] == SLOT else line for line in lines if not line.get("finished")])
        code, text = self.run_main(root, "--protocol", path, now="2027-01-11T08")
        self.assertEqual(code, 1, text)
        self.assertIn("1 slot the log shows as started has no folder beside the log: `%s`\n" % SLOT, text)
        # a pilot of the same name is not the slot the log speaks of
        write_slot(root, pilot=True, log=False)
        code, text = self.run_main(root, "--protocol", path, now="2027-01-11T08")
        self.assertEqual(code, 1, text)
        self.assertIn("1 slot the log shows as started has no folder beside the log: `%s`\n" % SLOT, text)
        # an hour whose slot did not start has no folder, and that is what its line says
        self.relog(root, lambda lines: [dict(line, started=False, error="the account's balance is too low") if line["hour"] == SLOT else line for line in lines])
        shutil.rmtree(os.path.join(root, SLOT))
        code, text = self.run_main(root, "--protocol", path, now="2027-01-11T08")
        self.assertEqual(code, 0, text)
        self.assertIn("every slot the log shows as started has its folder\n", text)

    def test_what_cannot_be_held_against_the_window_is_said_and_the_clock_is_the_time_unless_one_is_given(self):
        root, path = self.window()
        with open(path, "w") as f:
            json.dump(dict(PROTOCOL, window=None), f)
        code, text = self.run_main(root, "--protocol", path, now="2027-01-11T08")
        self.assertIn("window: not checked: the protocol states no window, so which hours must have a line is not known; every slot the log shows as started has "
                      "its folder\n", text)
        pilot = write_slot(tempfile.mkdtemp(), pilot=True, log=False)
        with open(path, "w") as f:
            json.dump(PROTOCOL, f)
        code, text = self.run_main(pilot, "--protocol", path, now="2027-01-11T08")                # a trial has no hours log, and is not what the window is made of
        self.assertEqual(code, 0, text)
        self.assertIn("hours log: none beside these folders\nwindow: not checked: there is no hours log to hold its hours against\n", text)
        # with no time given the clock is read: a window long past has passed whole
        with open(path, "w") as f:
            json.dump(dict(PROTOCOL, window={"first_hour": "2020-01-06T00", "hours": 3}), f)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = verify.main([root, "--protocol", path])
        self.assertEqual(code, 1, out.getvalue())
        self.assertIn("window: 3 of the protocol's 3 hours have passed and 3 have no line in the hours log: `2020-01-06T00` to `2020-01-06T02`; every slot the log "
                      "shows as started has its folder\n", out.getvalue())

    def test_with_the_beacon_every_slot_and_every_line_of_the_hours_log_is_held_against_it(self):
        root = tempfile.mkdtemp()
        write_slot(root)
        quiet = hour_line("2027-01-11T06", due=False)
        forged = forged_line("2027-01-11T07")
        with open(os.path.join(root, "hours.jsonl"), "a") as f:
            f.write(json.dumps(quiet) + "\n" + json.dumps(forged) + "\n")
        path = os.path.join(root, "protocol.json")
        with open(path, "w") as f:
            json.dump(PROTOCOL, f)
        saved = {line["round"]: line["signature"] for line in (hour_line(SLOT), quiet, hour_line("2027-01-11T07"))}
        asked = []

        def get(url):
            asked.append(url)
            return {"round": int(url.rsplit("/", 1)[1]), "signature": saved[int(url.rsplit("/", 1)[1])]}
        code, text = self.run_main(root, "--protocol", path, "--beacon", get=get)
        self.assertEqual(code, 1, text)
        self.assertIn("  beacon:   ok: the beacon gives the saved signature for round %d" % run.beacon_round(SLOT), text)
        self.assertIn("hours log against the beacon: 3 draws asked, 1 does not carry the beacon's signature\n  `2027-01-11T07`: the beacon's signature "
                      "for round %d is not the line's" % forged["round"], text)
        self.assertEqual(len(asked), 4)                                         # the slot's round, and each of the three draws (a closing line repeats its draw)
        self.assertTrue(all(url.startswith(run.BEACON["url"]) for url in asked))
        code, text = self.run_main(root, "--protocol", path)                    # without the flag nothing is asked, and the forged line holds
        self.assertEqual((code, len(asked)), (0, 4), text)
        self.assertIn("hours log: 3 hours, 3 hold; not held against the beacon (that needs --beacon)", text)

    def test_an_hour_with_no_draw_fails_the_log_until_the_beacon_says_it_was_not_due(self):
        root = tempfile.mkdtemp()
        write_slot(root)
        hour = "2027-01-11T07"
        lost = {"hour": hour, "round": run.beacon_round(hour), "signature": None, "salt": None, "value": None, "of": 12, "due": None,
                "checked_utc": hour + ":00:02Z", "in_window": True, "started": False, "error": "the randomness beacon could not be reached (URLError)"}
        with open(os.path.join(root, "hours.jsonl"), "a") as f:
            f.write(json.dumps(lost) + "\n")
        path = os.path.join(root, "protocol.json")
        with open(path, "w") as f:
            json.dump(PROTOCOL, f)
        code, text = self.run_main(root, "--protocol", path)
        self.assertEqual(code, 1, text)
        self.assertIn("hours log: 2 hours, 1 hold", text)
        self.assertIn("  `%s`: its draw was not fetched" % hour, text)
        by_round = {run.beacon_round(SLOT): hour_line(SLOT)}

        def beacon(due):
            true = dict(by_round)
            true[lost["round"]] = hour_line(hour, due)
            return lambda url: {"round": int(url.rsplit("/", 1)[1]), "signature": true[int(url.rsplit("/", 1)[1])]["signature"],
                                "randomness": true[int(url.rsplit("/", 1)[1])]["salt"]}
        code, text = self.run_main(root, "--protocol", path, "--beacon", get=beacon(False))
        self.assertEqual(code, 0, text)
        self.assertIn("hours with no draw in the log, by the beacon: 1 asked, 0 were due\n  `%s`: the log has no draw for this hour; the beacon's round %d says it was not due"
                      % (hour, lost["round"]), text)
        code, text = self.run_main(root, "--protocol", path, "--beacon", get=beacon(True))
        self.assertEqual(code, 1, text)
        self.assertIn("hours with no draw in the log, by the beacon: 1 asked, 1 was due\n  `%s`: the log has no draw for this hour, and the beacon's round %d makes it due: "
                      "a slot that was never run" % (hour, lost["round"]), text)

    def test_it_prints_every_check_of_every_slot_and_fails_when_one_does(self):
        root = tempfile.mkdtemp()
        folder = write_slot(root)
        write_slot(root, slot="2027-01-11T09")
        path = os.path.join(root, "protocol.json")
        with open(path, "w") as f:
            json.dump(PROTOCOL, f)
        code, text = self.run_main(root, "--protocol", path)
        self.assertEqual(code, 0, text)
        self.assertEqual([l for l in text.splitlines() if not l.startswith("  ")],
                         [SLOT, "2027-01-11T09", "hours log: 2 hours, 2 hold; not held against the beacon (that needs --beacon)",
                          "window: none of the protocol's 336 hours has passed; every slot the log shows as started has its folder"])
        self.assertEqual(text.count("  rows:     ok"), 2)
        self.assertEqual(self.run_main(folder, "--protocol", path)[0], 0)         # one slot's folder: the log beside it is found
        edit(folder, "rows.jsonl", lambda rows: rows[0].update(first_token=0.001))
        code, text = self.run_main(root, "--protocol", path)
        self.assertEqual(code, 1)
        self.assertIn("  rows:     failed: rows.jsonl has the digest ", text)
        os.remove(os.path.join(root, "hours.jsonl"))
        code, text = self.run_main(root, "--protocol", path)
        self.assertIn("hours log: none beside these folders", text)
        self.assertIn("  draw:     failed: there is no hours log to hold the slot against", text)


if __name__ == "__main__":
    unittest.main()
