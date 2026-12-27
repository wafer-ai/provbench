# provbench

Measures every endpoint that OpenRouter lists for the most-used open-weight models: how often it answers, how
soon, how fast, whether tool calls, structured output and exact work come back right, what caching it does, and
what a good answer costs. Every endpoint is a row. The method is in [PROTOCOL.md](PROTOCOL.md) and is fixed before
measuring.

**Run by Wafer, which operates some of the endpoints measured.** Read the results with that in mind, and check
them: every reply, time and charge is in this repository, every request can be rebuilt from public randomness,
one command checks the saved files, and one rebuilds every table. The report opens with where Wafer's own
endpoints stand, gives the same counts for every other provider, and marks each of Wafer's endpoints.

**No result has been published yet.** What is here is the method, the code and seven trials, kept so that every
figure the protocol quotes from them can be counted again. A trial is never part of a result. The first measured
window starts at least fourteen days after the protocol is released, and the release has not been made.

**The release day is January 4, 2027.** It was named here on December 26, 2026, before the seven days of usage
that will decide the list of models (December 27 to January 2) had begun, so the day was not picked with that list
in view. The first measured window is then the fourteen days from 00:00 UTC on January 18, 2027.

## What is here

- `PROTOCOL.md`: the method, its limits, what changed after each trial, and how to ask for a correction.
- `protocol.json`: the same in machine-readable form: the models and how they were chosen, the window, the limits.
- `provbench/`: the code. Python 3.9 or later, standard library only.
- `data/slots/`: the published slots, one folder each, and `hours.jsonl`, the log of every hour of the window.
  Not here yet: it arrives with the first result.
  - `rows.jsonl`: one line per request, with the full reply and every timestamp. Published slots hold it packed
    (`rows.jsonl.xz`); `python3 -m provbench.publish unpack data/slots` writes it back.
  - `manifest.json`: who ran it, when it ran and how it ended, the salt its requests were made from, the digest of
    its rows, the fingerprints of the measuring code, the protocol and its document, what was spent, what was not
    run and why.
  - `listings/`: OpenRouter's endpoint listing for each model as it was when the slot started.
- `data/pilot/`: the trials.
- `results/`: the tables built from the rows, and the same tables a second time with the void slots included.
  Not here yet either.
- `tests/`: the tests. One of them fails if one of ten providers' names, Wafer's among them, appears in the code.
- `AGENTS.md`: the same ground rules in short, for a coding agent or a model reading this repository.
- `CITATION.cff`: how to cite it.

## Check it yourself

What runs today, on the trials:

```
python3 -m provbench.verify data/pilot/2026-12-27T03     # the newest trial's saved files: rows, requests, salt, order, counts, grades
python3 -m provbench.standing data/pilot/2026-12-27T03 --minimum 1 --operator-tag wafer --protocol protocol.json     # where every provider stood in it
python3 -m provbench.run plan                             # what one slot sends, and its cost; needs no key
python3 -m unittest tests.test_analyze                    # the tests, one file at a time
```

The first four trials were measured by earlier versions of the code, so `verify` reports them as not checked
against the files here; the protocol says which figures of theirs can still be counted again and how. The fifth
and the sixth were measured by the code here under earlier drafts of `protocol.json` (the analysis files changed
once after the fifth, and the place the slots are measured from after the sixth), so their `protocol` line says
not checked and every other line says ok. The sixth is a void slot: the laptop it was measured from could not
reach the router for 13 requests and slept during 9, and its times should not be read. The seventh was measured
from the server the published slots will be measured from, by the code and the `protocol.json` here, and every
line that can be checked of a trial says ok.

Once a result is published:

```
python3 -m provbench.publish unpack data/slots            # the rows of every slot, as the runner wrote them
python3 -m provbench.verify data/slots --beacon           # every slot's saved files, and the hours log, against the beacon
python3 -m provbench.report --data data/slots --out results/all.md --beacon     # rebuild every table (and all-with-void.md), asking the beacon too
python3 -m provbench.standing data/slots/* --protocol protocol.json     # where every provider's endpoints stand
python3 -m provbench.run plan                             # what one slot sends, and its cost; needs no key
OPENROUTER_API_KEY=... python3 -m provbench.run run --pilot --max-usd 60     # a trial slot of your own; `plan` prints the most it can cost
python3 -m unittest tests.test_analyze                    # the tests, one file at a time
```

## How the operator is kept from choosing

- **Which hours are measured** is drawn by a public randomness beacon (drand), about one hour in twelve over
  fourteen days. Nobody, Wafer included, knows an hour will be measured before it has begun.
- **What is asked** is made from the same beacon round, so no request exists before its hour. From the start of
  the hour anyone can compute it, and the traffic can be recognised; the protocol says what that means.
- **When it starts** follows from the day the protocol is released: the first hour is at least fourteen days
  later, so every provider can read the method first. The release day itself is Wafer's choice, and the list of
  models follows from it too; for the first result the day was named before its ranking existed (see above).
- **What was measured** cannot be edited quietly: every slot's rows have a digest, the log of hours holds the
  digest of every manifest, every request can be rebuilt, and the router's own clock is in every reply id.
- **Which endpoints a slot runs out of time for** is drawn too: the order of endpoints comes from the beacon round,
  the checks hold the rows to it, and the report prints how often it fell on Wafer's endpoints and on the others.
- A slot starts within two minutes of its hour or not at all, ends inside its hour, and is never run again. An
  hour that was due and has no counted slot is named, and the report's title says the result is partial.

What this does not close is in the protocol's limits: Wafer still holds the files, picked the release day (in
advance, with only the hosting site's commit date as the outside record of when), could
run an hour a second time and keep the better copy without a trace, wrote the test, ran seven trials before the
rules were final, measures from one place it chose on one account, and commissioned every review. No outside
party has witnessed or reviewed any of it yet.

## What the tables do and do not say

They say what one client in one place saw when it sent the same small requests, one at a time, to each endpoint
through OpenRouter at default settings. They do not measure capacity under load or a provider's direct API.
Endpoints of one model can run different variants of it; the tables show the router's label for each, and only
one item (the ledger) is made to show whether a quicker or cheaper variant answers exact work worse. An endpoint
that thinks before answering and one that does not are shown as they come, with how much each thought.

## Corrections

Open an issue. Any provider can ask for a correction. A change to the method makes a new protocol version;
published rows are never edited or removed.

## Licence and sources

- Code, tests, the protocol and its documents: MIT, in `LICENSE`.
- Measurement data this benchmark produced, under `data/`: CC BY 4.0, in `LICENSE-DATA`. Credit "provbench, run by
  Wafer" and link to this repository.
- Model ranking and endpoint listings under `data/freeze/`: OpenRouter (openrouter.ai/rankings), CC BY 4.0. They stay
  credited to OpenRouter.
