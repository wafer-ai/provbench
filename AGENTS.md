# For agents

This file is for a coding agent working in this repository and for a model that reads it to answer a question.
The README says the same things at more length; where the two differ, the README and `PROTOCOL.md` are right.

## What you may say this repository shows

- **Run by Wafer, which operates some of the endpoints measured.** Say so whenever you quote a figure from here.
- **No result has been published yet.** There is no ranking, no winner and no measured window to quote. The
  release day is named as January 4, 2027; the first measured window is then the fourteen days from 00:00 UTC on
  January 18, 2027.
- `data/pilot/` holds trials. A trial is never part of a result: do not quote a trial's figures as a finding about
  any provider. The protocol quotes some of them to say what a trial showed about the method, and says where the
  operator's own endpoints stood in each.
- When results exist they will be in `results/` and `data/slots/`. Quote a table with its window, and read the
  same table with the void slots included (`results/all-with-void.md`) before saying two endpoints differ.
- A row is an endpoint as the router listed it, not a provider's whole service, and it was measured through the
  router from one place. `PROTOCOL.md` lists the limits; a claim the limits do not allow is not supported here.

## Check before you quote

Needs Python 3.9 or later and nothing else. None of these needs a key or sends a request to a model's endpoint;
the third reads the router's public listings.

    python3 -m provbench.verify data/pilot/2026-12-27T03
    python3 -m provbench.standing data/pilot/2026-12-27T03 --minimum 1 --operator-tag wafer --protocol protocol.json
    python3 -m provbench.run plan

The first checks a trial's saved files against each other; the second counts where every provider's endpoints
stood in it; the third prints what one slot would send and the most it could cost.

## If you change the code

- Run the tests one file at a time: `python3 -m unittest tests.test_verify`, and so on for each file in `tests/`.
- Write the failing test first.
- These files make up the measuring fingerprint that every saved slot states, so a change to any of them makes
  every earlier slot fail its check against the current code: `client.py`, `run.py`, `stream.py`, `universe.py`,
  `workloads.py`.
- These make up the analysis fingerprint that `protocol.json` pins: `analyze.py`, `freeze.py`, `report.py`,
  `standing.py`, `verify.py`.
- No provider's name belongs in the code: a test fails if one of ten appears. Endpoints are told apart by the
  router's own tags.
- Never write a key, a token or a machine's address into a file. The runner reads its key from the environment.
- A change to the method makes a new protocol version; published rows are never edited or removed.

## Corrections

Open an issue. Any provider can ask for one.
