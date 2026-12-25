"""What a healthy endpoint would answer to a request, worked out from the request itself, for the tests' stand-in endpoints."""
import json
import re

from provbench import workloads

SLOTS = ("s", "s1", "2026-12-25T01", "2026-12-25T02")
TAGS = ("alpha", "alpha/turbo", "beta", "t", "x")
SALTS = ("k", "other")
LOOKED_UP = ("tool_call", "json_schema", "schema_only", "long_answer", "ledger")  # the requests answered from what the grader expects
_TURNS = {}


def _known(body):
    """The turn a request was built from, found by its opening reference, or None for a request that is not looked up."""
    if not _TURNS:
        for slot in SLOTS:
            for tag in TAGS:
                for salt in SALTS:
                    for name in LOOKED_UP:
                        for repeat in range(workloads.REPEATS[name]):
                            mark = workloads.nonce(slot, tag, name, repeat, model="a/m", salt=salt)
                            _TURNS[mark] = workloads.build(name, repeat, slot, tag, model="a/m", salt=salt)[0]
    return _TURNS.get(re.search(r"Session reference: ([0-9a-f]{16})", body["messages"][0]["content"]).group(1))


def turn_for(body):
    """The turn a tool-call or structured-output request was built from."""
    turn = _known(body)
    if turn is None:
        raise KeyError("a request for a slot, tag, salt or model that tests/answers.py does not list")
    return turn


def arguments(turn):
    """The tool arguments a request asks for."""
    args = {}
    for path, value in list(turn["expect"].get("values", {}).items()) + list(turn["expect"].get("places", {}).items()):
        at, keys = args, path.split(".")
        for key in keys[:-1]:
            at = at.setdefault(key, {})
        at[keys[-1]] = value
    return args


def structured(turn):
    """The object a structured-output request or a ledger request asks for."""
    obj = dict(turn["expect"]["values"])
    for path, (name, amount, want) in turn["expect"].get("pairs", {}).items():
        obj[path] = [{name: k, amount: v} for k, v in want.items()]
    for path in turn["expect"].get("sentences", {}):
        obj[path] = "The customer wrote about one problem."
    return obj


def delta(body):
    """The right answer to any request, as the first piece of a stream."""
    user = body["messages"][-1]["content"]
    if "tools" in body:
        turn = turn_for(body)
        return {"tool_calls": [{"index": 0, "function": {"name": turn["expect"]["tool"], "arguments": json.dumps(arguments(turn))}}]}
    if "response_format" in body:
        return {"content": json.dumps(structured(turn_for(body)))}
    if "What is the code of unit" in user:
        unit = user.split("unit ")[1].rstrip("?")
        line = next(row for row in body["messages"][0]["content"].splitlines() if "unit %s |" % unit in row)
        return {"content": line.split("code ")[1]}
    turn = _known(body)
    if turn and "schema" in turn["expect"]:   # the ledger: an object asked for in plain chat
        return {"content": json.dumps(structured(turn))}
    return {"content": "word " * (turn["expect"]["min_words"] + 90 if turn else 250)}   # the long answer, or a short chat
