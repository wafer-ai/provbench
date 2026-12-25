"""Where the operator's own endpoints stand, counted from the rows, with the unit stated.

The party that runs the benchmark also sells inference, and its endpoints are among those measured. Any sentence about
how they did is therefore counted here by code, never by hand: per measure, in how many of its cells the operator ranks
in the top quarter and in the top half of its table; how many of its cells have no rank, and why; and its attempts
answered and right, beside everyone else's. A place is counted only for a cell that has a rank, and the size of a table
is the number of its ranked endpoints, so endpoints that failed do not push anyone up. The report prints these lines
under its header for every reader.

    python3 -m provbench.standing <slot folders...> [--protocol protocol.json] [--minimum N] [--operator-tag TAG]

`--minimum` and `--operator-tag` are for pilot slots only: a slot that is not a pilot is ranked from the fixed number of
slots on, and names its operator in its manifest.
"""
import argparse
import json
import os
import sys

from . import analyze

# The ranked measures, in the order a customer meets them. The time to the first token is not among them: it is shown and
# never ranked (analyze.SHOWN_ONLY), so no place on it is counted here.
MEASURES = (("first_answer", "First answer"), ("total_time", "Total time"), ("chars_per_s", "Speed"), ("usd_per_answer", "Cost per good answer"))
assert not set(name for name, _ in MEASURES) & set(analyze.SHOWN_ONLY)
TITLES = {"schema_only": "Schema only", "ledger": "Ledger"}


def owned(tag, tags):
    """Whether an endpoint is the operator's: its router tag is one of the operator's tags, or starts with one of them
    followed by "/"."""
    return any(tag == t or tag.startswith(t + "/") for t in tags)


def operator(manifests, extra=()):
    """(the operator's names, its tags, the slots whose manifest names no operator). A manifest names the operator when
    it holds a name and a list of tags. `extra` are tags given by hand for a pilot whose manifest names none."""
    names, tags, silent = set(), set(extra), []
    for m in manifests:
        who = m.get("operator")
        if isinstance(who, dict) and who.get("name") and isinstance(who.get("tags"), list):
            names.add(str(who["name"]))
            tags.update(t for t in who["tags"] if isinstance(t, str) and t)
        else:
            silent.append(m["slot"])
    return sorted(names), sorted(tags), silent


def _totals(cells):
    """Counts over a set of cells. `graded` is the attempts that count in the share of right answers: every attempt on
    a graded workload but an answer that carries no verdict."""
    return {"endpoints": len({(m, t) for m, t, _ in cells}), "models": len({m for m, _, _ in cells}), "cells": len(cells),
            "attempts": sum(c["attempts"] for c in cells.values()), "answered": sum(c["answered"] for c in cells.values()),
            "graded": sum(c["judged"] for c in cells.values()), "right": sum(c["right"] for c in cells.values() if c["judged"])}


def places(tables, mine, weights=None, model=None):
    """Per ranked measure, the cells that `mine(row)` picks in the tables that rank it (of `model` only, when one is
    given): how many there are, how many have a rank, how many of those stand in the top quarter and in the top half of
    their table (rank no greater than a quarter, or a half, of the table's ranked endpoints; equal values share the
    better place), and the cells with no rank by reason. With `weights` (each model's tokens) also `by_tokens`: the share
    of the ranked cells that stand in the top half when each cell counts with its model's tokens; None when no ranked
    cell's model has a weight."""
    measures = []
    for name, _ in MEASURES:
        got = {"cells": 0, "ranked": 0, "top_quarter": 0, "top_half": 0, "unranked": {}}
        inside = total = 0
        for (table_model, _, measure), table in sorted(tables.items()):
            if measure != name or (model is not None and table_model != model):
                continue
            size = sum(1 for r in table if r["rank"] is not None)
            weight = (weights or {}).get(table_model) or 0
            for r in table:
                if not mine(r):
                    continue
                got["cells"] += 1
                if r["rank"] is None:
                    got["unranked"][r["why"]] = got["unranked"].get(r["why"], 0) + 1
                else:
                    got["ranked"] += 1
                    got["top_quarter"] += r["rank"] * 4 <= size
                    got["top_half"] += r["rank"] * 2 <= size
                    total += weight
                    inside += weight * (r["rank"] * 2 <= size)
        if weights is not None:
            got["by_tokens"] = inside / total if total else None
        measures.append((name, got))
    return measures


def _largest(cell_map, weights):
    """(the measured model with the most tokens, its share of the tokens of the measured models), or None when no
    measured model has a weight. Equal weights: the first by name."""
    measured = {m: weights[m] for m in {m for m, _, _ in cell_map} if weights and weights.get(m)}
    if not measured:
        return None
    top = min(measured, key=lambda m: (-measured[m], m))
    return top, measured[top] / sum(measured.values())


def count(cell_map, tags, tables, weights=None):
    """The operator's figures. `tables` is `analyze.rankings(cell_map, minimum)`; `weights` is each model's tokens, as
    the protocol records them. Attempts answered and right for the operator and for everyone else, the places per
    measure (see `places`), the items shown by their share of right answers, and, with weights, the same places on the
    measured model with the most tokens alone: equal weight per model hid where the operator stood on the one model
    that carried most of the traffic."""
    mine = {k: c for k, c in cell_map.items() if owned(k[1], tags)}
    ours = lambda r: owned(r["tag"], tags)
    shares = []
    for label in analyze.BY_SHARE:
        both = [[sum(c[key] for (_, t, l), c in cell_map.items() if l == label and owned(t, tags) == theirs) for key in ("right", "judged")]
                for theirs in (True, False)]
        if any(c["attempts"] for (_, _, l), c in cell_map.items() if l == label):
            shares.append((label, tuple(both[0]), tuple(both[1])))
    held = [c["slots"] for c in mine.values() if c["attempts"]]
    top = _largest(cell_map, weights)
    largest = top and {"model": top[0], "share": top[1], "endpoints": len({t for m, t, _ in mine if m == top[0]}),
                       "measures": places(tables, ours, model=top[0])}
    return {"operator": _totals(mine), "others": _totals({k: c for k, c in cell_map.items() if k not in mine}),
            "models": len({m for m, _, _ in cell_map}), "slots": (min(held), max(held)) if held else (0, 0),
            "measures": places(tables, ours, weights), "shares": shares, "largest": largest}


def providers(cell_map, tables, weights=None):
    """The same figures for every provider, in the order of the providers' names and of no measure: its endpoints, its
    attempts answered and right, and its places per measure (see `places`). The operator gets no line that the others
    do not get."""
    named = lambda c: c["provider"] or "not named"
    out = []
    for name in sorted({named(c) for c in cell_map.values()}):
        cells = {k: c for k, c in cell_map.items() if named(c) == name}
        out.append(dict(_totals(cells), provider=name, tags=sorted({t for _, t, _ in cells}),
                        measures=places(tables, lambda r, name=name: (r["provider"] or "not named") == name, weights)))
    return out


def lines(figures, minimum):
    """The figures as text, one line each, the unit first."""
    ours, rest, (least, most) = figures["operator"], figures["others"], figures["slots"]
    out = ["Unit: one cell is one endpoint of one model on one workload. A cell's value is the median over its counted slots, and its rank "
           "is its place among the ranked endpoints of its table (equal values share the better place). \"Top quarter\" and \"top half\" "
           "mean a rank no greater than a quarter, or a half, of the number of ranked endpoints in that table; a table with fewer than "
           "four ranked endpoints has no top quarter. Places are counted only over cells that have a rank%s."
           % ("" if minimum == analyze.MIN_SLOTS else "; a cell is ranked here from %s on, where a published report needs %d"
              % (analyze._plural(minimum, "slot"), analyze.MIN_SLOTS))]
    if not ours["endpoints"]:
        return out + ["- The operator's endpoints: none among the %d endpoints measured." % rest["endpoints"]]
    span = analyze._plural(most, "counted slot") if least == most else "%d to %d counted slots" % (least, most)
    out.append("- The operator's endpoints: %d, on %d of the %d models measured; %d cells, each with %s." % (
        ours["endpoints"], ours["models"], figures["models"], ours["cells"], span))
    if least < analyze.MIN_SLOTS:
        out.append("- No interval is given under %d slots: with %s, no place below can be told from chance." % (
            analyze.MIN_SLOTS, str(most) if least == most else "%d to %d" % (least, most)))
    out.append("- Attempts answered: the operator's %d of %d; all others %d of %d." % (ours["answered"], ours["attempts"], rest["answered"], rest["attempts"]))
    if ours["graded"] or rest["graded"]:
        out.append("- Attempts with the right answer, where there is one: the operator's %d of %d; all others %d of %d." % (
            ours["right"], ours["graded"], rest["right"], rest["graded"]))
    for name, title in MEASURES:
        got = dict(figures["measures"])[name]
        if not got["cells"]:
            continue
        unranked = sum(got["unranked"].values())
        why = "; no rank in %d (%s)" % (unranked, ", ".join("%s %d" % kv for kv in sorted(got["unranked"].items()))) if unranked else ""
        tokens = "" if got.get("by_tokens") is None else (
            "; with each cell counted by its model's tokens, %d%% of the ranked cells stand in the top half" % round(100 * got["by_tokens"]))
        out.append("- %s: ranked in %d of %d cells; top quarter of its table in %d, top half in %d%s%s." % (
            title, got["ranked"], got["cells"], got["top_quarter"], got["top_half"], why, tokens))
    top = figures.get("largest")
    if top:
        there = [(title, dict(top["measures"])[name]) for name, title in MEASURES if dict(top["measures"])[name]["cells"]]
        out.append("- On `%s`, the model with the most tokens (%d%% of the tokens of the models measured), %s." % (
            top["model"], round(100 * top["share"]), "the operator's cells in the top half: " + "; ".join(
                "%s %d of %d ranked" % (title, got["top_half"], got["ranked"]) for title, got in there)
            if top["endpoints"] and there else "the operator has no endpoint"))
    for label, mine, others in figures["shares"]:
        out.append("- %s (shown by its share of right answers only): the operator's %d of %d attempts right; all others %d of %d." % (
            (TITLES[label],) + mine + others))
    return out


def main(argv=None):
    from . import report    # the report reads slot folders and decides which are counted; it imports this module, so it is imported here
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    p = argparse.ArgumentParser(prog="provbench.standing")
    p.add_argument("folders", nargs="+", help="slot folders")
    p.add_argument("--protocol", default=os.path.join(here, "protocol.json"))
    p.add_argument("--minimum", type=int, default=None, help="pilots only: rank a cell from this many slots on")
    p.add_argument("--operator-tag", action="append", default=[], help="pilots only: a router tag of the operator, when the manifests name none")
    a = p.parse_args(argv)
    with open(a.protocol) as f:
        protocol = json.load(f)
    rows, manifests, log, verified = report.read(a.folders, protocol)
    pilots = all(m.get("pilot") for m in manifests)
    if not pilots and (a.minimum is not None or a.operator_tag):
        print("--minimum and --operator-tag are for pilots only: a slot that is not a pilot is ranked from %d slots on and names its "
              "operator in its manifest" % analyze.MIN_SLOTS, file=sys.stderr)
        return 2
    minimum = analyze.MIN_SLOTS if a.minimum is None else a.minimum
    counted, _, listed, _ = report.slots(manifests, protocol, rows=rows, hours=log, verified=verified, other_fingerprints=True)
    keep = {m["slot"] for m in counted} | ({m["slot"] for m in manifests} if pilots else set())
    names, tags, silent = operator(manifests, a.operator_tag)
    marks = ", ".join("`%s`" % t for t in tags)
    if not tags:
        who = "not stated in the manifests, and no tag was given: nothing can be counted for it."
    elif a.operator_tag or not names:
        who = "not stated in the manifests%s; endpoints whose tag is or starts with %s (given on the command line)." % (
            " of %d of the %d slots" % (len(silent), len(manifests)) if names else "", marks)
    else:
        who = "%s; endpoints whose tag is or starts with %s (as the manifests state%s)." % (
            "; ".join(names), marks, "; %d of the %d slots name no operator" % (len(silent), len(manifests)) if silent else "")
    print("Slots given: %d%s" % (len(manifests), " (pilots: trials, not part of any published result; every row of theirs is counted here, "
                                 "whatever a report would say of the slot)" if pilots else ""))
    print("\n".join(line for line in listed if line.startswith("- `")))
    print("Operator: " + who)
    if tags:
        cell_map = analyze.cells([r for r in rows if r.get("slot") in keep])
        weights = {m["id"]: m["tokens"] for m in protocol.get("models") or [] if m.get("tokens")} or None
        print("\n".join(lines(count(cell_map, tags, analyze.rankings(cell_map, minimum), weights), minimum)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
