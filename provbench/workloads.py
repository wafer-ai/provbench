"""The requests every endpoint gets, and how a reply is checked.

All text is synthetic and drawn from the slot's name and the slot's salt: the two briefs, the long document, the
ledger, and every tool call and structured-output case with the values it asks for. Anyone who has the salt can rebuild
the exact request, and nobody can before the slot starts, so no answer can be prepared. Every endpoint of a slot gets
the same request except for one reference of fixed length that is unique to the endpoint and the model. It opens the
system message, opens the first tool's description and is part of the schema's name: without it, two endpoints that
share engines, or one endpoint serving two models, would serve each other's work from cache whichever part of the
request their prompt begins with. No request sets a sampling, thinking, tier or session option: each endpoint runs the
model at its own defaults, which is what a new customer gets.
"""
import copy
import hashlib
import json
import math
import re

from . import universe

NAMES = ["chat_short", "long_session", "tool_call", "json_schema", "schema_only", "long_answer", "ledger"]
TOOL_KINDS = ("weather", "ticket", "orders")
JSON_KINDS = ("invoice", "triage")
QUEUES = 8  # the allowed values of the schema-only request: a guess is right one time in this many
# every slot runs each kind of tool call and each kind of structured output once
# The ledger runs three times, each time another ledger: once per endpoint and slot was too few answers to show what a variant
# label costs in right answers (fourth trial: wrong 3 times in 39 on 4-bit labels, 0 times in 75 on 8-bit ones).
REPEATS = {"chat_short": 3, "long_session": 1, "tool_call": len(TOOL_KINDS), "json_schema": len(JSON_KINDS), "schema_only": 1, "long_answer": 1,
           "ledger": 3}
# Thinking and answer share a request's limit. The limits of the short chat and the long answer were 4,000 and 8,000 until the
# fourth trial, where 49 of 624 chats and 18 of 208 long answers ended at them: which request did was chance, and under the
# nine-in-ten rule that emptied whole tables. None of the operator's 38 chats ended there, so the low limit favoured the operator.
MAX_TOKENS = {"chat_short": 8000, "long_session": 2000, "tool_call": 2000, "json_schema": 3000, "schema_only": 3000, "long_answer": 16000,
              "ledger": 12000}
NEEDS = {"tool_call": "tools", "json_schema": "json_schema", "schema_only": "json_schema"}
CHAT_WORDS = 400  # long enough that the fastest endpoints still take a measurable time to write it
MIN_WORDS = 160
LONG_WORDS = 900  # a long reply: speed, total time and cost are measured on it too
LONG_MIN_WORDS = 360  # the same share of the length asked for as the short chat's floor
LEDGER_LINES = 24
RECORDS = 600
CODE = re.compile(r"QX-\d+")
JSON_ENDS = "{}[],:\\"
# what a model writes for its engine and a customer should never see: tool-call and thinking tags, special tokens
MARKUP = re.compile(r"</?(?:tool_calls?|tool_response|function_call|arg_key|arg_value|think|thinking|invoke|parameter)\b[^<>]*>"
                    r"|<\|[^|<>\s]{1,40}\|>|<｜[^｜<>]{1,40}｜>|\[/?(?:INST|TOOL_CALLS|AVAILABLE_TOOLS)\]", re.I)

_CUSTOMERS = ["Maya Okafor", "Liam Brandt", "Sofia Reyes", "Noah Lindqvist", "Aiko Tanaka", "Omar Haddad"]
_PRODUCTS = ["the invoicing dashboard", "the mobile check-in app", "the nightly data export", "the shared calendar sync", "the usage reports page"]
_PROBLEMS = ["it has shown figures that are a day behind since Monday", "it has been signing people out every few minutes",
             "it has been sending every notification twice", "it has failed to load for about one visit in five"]
_CAUSES = ["a setting changed in last week's release", "a certificate that expired on one of our servers",
           "a queue that fell behind after a spike in traffic", "a caching rule that kept old results for too long"]
_FIXES = ["we rolled the change back on Tuesday evening", "we replaced it and restarted the service on Wednesday morning",
          "we added capacity and cleared the backlog by Thursday noon", "we corrected the rule and refreshed the stored results yesterday"]
_CHECKS = ["sign out and back in once", "refresh the page and confirm the latest entries appear", "run again anything they exported in the last two days"]
_CITIES = ["Lisbon", "Nairobi", "Osaka", "Toronto", "Auckland", "Santiago", "Helsinki", "Mumbai", "Denver", "Prague", "Seoul", "Cairo",
           "Dublin", "Lima", "Oslo", "Hanoi"]
_TITLES = ["Refund not received", "Login loop on mobile", "Invoice shows wrong total", "Export stuck at ninety percent",
           "Password reset email missing", "Duplicate charge on renewal", "Webhook delivery delayed", "Seat count not updating"]
_FIRST = ["Dana", "Marco", "Priya", "Tomas", "Ines", "Kofi", "Hana", "Lucas"]
_LAST = ["Whitlock", "Ferreira", "Nakamura", "Oyelaran", "Bergstrom", "Castellanos", "Hartley", "Voss"]
_TAGS = ["refund", "enterprise", "mobile", "renewal", "export", "onboarding", "trial", "partner"]
_COUNTS = {2: "two", 3: "three", 4: "four", 5: "five", 6: "six", 7: "seven", 8: "eight", 9: "nine"}
_VENDORS = ["Northwind Traders", "Bluepeak Supply", "Corvid Logistics", "Halcyon Print", "Ironwood Tools", "Saffron Kitchen",
            "Tidewater Marine", "Umber Studio", "Verdant Labs", "Quillon Paper"]
_ITEMS = ["Hosting", "Support plan", "Domain renewal", "Data backup", "Onboarding workshop", "Extra seats", "Audit log export",
          "Priority routing", "Design review", "Storage upgrade"]
_PLANS = ["team", "starter", "enterprise"]
_FORMATS = ["CSV", "PDF", "Parquet", "Excel"]
_UNITS = ["Harbor", "Meridian", "Cinder", "Lattice", "Juniper", "Basalt", "Orchard", "Tundra", "Quarry", "Willow", "Ember", "Fathom"]
_STATUS = ["green", "amber", "red", "paused"]
_SUBJECTS = ["handing over on-call duty at the end of a week", "moving a small warehouse to a new building",
             "running the monthly stock count of a hardware shop", "bringing a new member of staff up to speed in the first month",
             "preparing a community hall for a weekend conference", "keeping the files of a small office backed up",
             "planning the deliveries of a bakery with three shops", "closing the books of a sports club at the end of the year"]
_READERS = ["a team lead who starts next week", "an owner with no technical background", "a volunteer doing it for the first time",
            "a manager taking it over from a colleague", "a student on a summer placement", "an auditor who has never seen the place"]
_POINTS = ["what has to be ready the day before", "who decides when something goes wrong", "the most common mistake and how to avoid it",
           "what to write down and where to keep it", "how to tell that the work is finished", "what it costs in time and in money",
           "which steps can be left out when time is short", "how to pass the work on to the next person", "what to check a week later",
           "whom to tell and when"]
_CATEGORIES = ["hardware", "software", "services", "travel"]
_LETTERS = "ABCDEFGHJKLMNPRSTUVWXYZ"
_PRIMES = [n for n in range(101, 10000) if all(n % d for d in range(2, int(n ** 0.5) + 1))]


def _rng(*parts):
    return universe.Draws(int(hashlib.sha256("|".join(str(p) for p in parts).encode()).hexdigest()[:16], 16))


def nonce(slot, tag, workload, repeat, *, model, salt):
    """The opening reference unique to one endpoint, model, slot, workload and repeat. Always 16 characters."""
    return hashlib.sha256(("nonce|%s|%s|%s|%s|%s|%s" % (salt, slot, model, tag, workload, repeat)).encode()).hexdigest()[:16]


def _case(slot, salt, repeat, count):
    """Which of a workload's cases a slot uses: it moves from slot to slot and is the same for every endpoint."""
    return (int(hashlib.sha256(("case|%s|%s" % (salt, slot)).encode()).hexdigest()[:8], 16) + repeat) % count


def _opening(slot, tag, workload, repeat, model, salt):
    return "Session reference: %s\n\n" % nonce(slot, tag, workload, repeat, model=model, salt=salt)


def _tools(tools, rng, mark):
    """The tool block of one request: in an order drawn for the slot, with the endpoint's reference at the head of the
    first tool's description, so that a prompt that begins with the tools is no more shared than one that begins with
    the system message."""
    out = copy.deepcopy(tools)
    rng.shuffle(out)
    out[0]["function"]["description"] = "Session reference: %s. %s" % (mark, out[0]["function"]["description"])
    return out


def _chat(repeat, slot, tag, model, salt):
    rng = _rng("chat", salt, slot, repeat)
    system = _opening(slot, tag, "chat_short", repeat, model, salt) + ("You are a support engineer at a software company. Write to customers in "
                                                         "plain, friendly prose with no headings and no lists.")
    ask = ("Brief:\n- Customer: %s\n- Product: %s\n- Problem: %s\n- Cause: %s\n- Fix: %s\n- What they should do: %s\n\n"
           "Write the reply to the customer in about %d words." % (rng.choice(_CUSTOMERS), rng.choice(_PRODUCTS), rng.choice(_PROBLEMS),
                                                                  rng.choice(_CAUSES), rng.choice(_FIXES), rng.choice(_CHECKS), CHAT_WORDS))
    return [{"label": "chat_short", "messages": [{"role": "system", "content": system}, {"role": "user", "content": ask}],
             "max_tokens": MAX_TOKENS["chat_short"], "expect": {"min_words": MIN_WORDS}}]


def _long(repeat, slot, tag, model, salt):
    """One long piece of prose from a brief drawn for the slot. It is checked for its length alone."""
    rng = _rng("long_answer", salt, slot, repeat)
    system = _opening(slot, tag, "long_answer", repeat, model, salt) + "You write practical guides in plain prose with no headings and no lists."
    ask = ("Brief:\n- Subject: %s\n- Reader: %s\n- Cover, in this order: %s\n- Facts to use: a team of %d people, %d weeks to do it in, "
           "a budget of %d hours\n\nWrite the guide in about %d words of plain prose."
           % (rng.choice(_SUBJECTS), rng.choice(_READERS), "; ".join(rng.sample(_POINTS, 4)), rng.randrange(3, 13), rng.randrange(2, 10),
              5 * rng.randrange(4, 41), LONG_WORDS))
    return [{"label": "long_answer", "messages": [{"role": "system", "content": system}, {"role": "user", "content": ask}],
             "max_tokens": MAX_TOKENS["long_answer"], "expect": {"min_words": LONG_MIN_WORDS}}]


def _session(repeat, slot, tag, model, salt):
    rng = _rng("session", salt, slot, repeat)
    codes = rng.sample(range(10000, 99999), RECORDS)
    numbers = rng.sample(range(100, 999), RECORDS)
    names = ["%s-%d" % (rng.choice(_UNITS), n) for n in numbers]
    lines = ["Record %04d | unit %s | status %s | code QX-%05d" % (i + 1, names[i], rng.choice(_STATUS), codes[i]) for i in range(RECORDS)]
    doc = _opening(slot, tag, "long_session", repeat, model, salt) + ("You answer questions about the register below. Reply with the code only.\n\n"
                                                          + "\n".join(lines))
    picks = rng.sample(range(RECORDS // 4, RECORDS), 3)
    return [{"label": "long_context" if n == 0 else "cached_turn",
             "messages": [{"role": "system", "content": doc}, {"role": "user", "content": "What is the code of unit %s?" % names[i]}],
             "max_tokens": MAX_TOKENS["long_session"], "expect": {"contains": "QX-%05d" % codes[i]}} for n, i in enumerate(picks)]


def _tool(name, description, properties, required):
    return {"type": "function", "function": {"name": name, "description": description,
            "parameters": {"type": "object", "properties": properties, "required": required, "additionalProperties": False}}}


_S, _I = {"type": "string"}, {"type": "integer"}
_WEATHER = _tool("get_weather", "Current weather for a city.",
                 {"city": _S, "unit": {"type": "string", "enum": ["celsius", "fahrenheit"]}}, ["city", "unit"])
_TICKET = _tool("create_ticket", "Open a support ticket.", {
    "title": _S, "priority": {"type": "string", "enum": ["low", "medium", "high"]},
    "assignee": {"type": "object", "properties": {"name": _S, "team": {"type": "string", "enum": ["billing", "platform", "security"]}},
                 "required": ["name", "team"], "additionalProperties": False},
    "tags": {"type": "array", "items": _S}}, ["title", "priority", "assignee", "tags"])
_ORDERS = _tool("search_orders", "Find a customer's orders.", {
    "customer_id": _S, "status": {"type": "string", "enum": ["pending", "shipped", "returned"]}, "limit": _I},
    ["customer_id", "status", "limit"])
_OTHERS = [_tool(n, d, {"id": _S}, ["id"]) for n, d in [
    ("get_time", "Current time for a city."), ("search_customers", "Find a customer by name."), ("get_order", "One order by its id."),
    ("cancel_order", "Cancel one order."), ("list_invoices", "A customer's invoices."), ("get_invoice", "One invoice by its id."),
    ("search_products", "Find a product."), ("get_shipment", "One shipment by its id."), ("list_returns", "A customer's returns.")]]


def _weather(rng):
    city, unit = rng.choice(_CITIES), rng.choice(["celsius", "fahrenheit"])
    return {"ask": "What's the weather in %s right now, in %s?" % (city, unit), "tools": [_WEATHER, _OTHERS[0]],
            "expect": {"tool": "get_weather", "values": {"unit": unit}, "places": {"city": city}}}


def _ticket(rng):
    priority, team = rng.choice(["low", "medium", "high"]), rng.choice(["billing", "platform", "security"])
    title, person, tags = rng.choice(_TITLES), "%s %s" % (rng.choice(_FIRST), rng.choice(_LAST)), rng.sample(_TAGS, 2)
    ask = "Open a %s priority ticket titled '%s' for %s on the %s team, tagged %s and %s." % (priority, title, person, team, tags[0], tags[1])
    return {"ask": ask, "tools": [_TICKET, _WEATHER],
            "expect": {"tool": "create_ticket", "values": {"title": title, "priority": priority, "assignee.name": person, "assignee.team": team,
                                                           "tags": tags}}}


def _orders(rng):
    customer, status, limit = "C-%05d" % rng.randrange(10000, 100000), rng.choice(["pending", "shipped", "returned"]), rng.randrange(2, 10)
    return {"ask": "Show me the %s most recent %s orders for customer %s." % (_COUNTS[limit], status, customer),
            "tools": [_ORDERS, _WEATHER, _TICKET] + _OTHERS,
            "expect": {"tool": "search_orders", "values": {"customer_id": customer, "status": status, "limit": limit}}}


_INVOICE = {"type": "object", "additionalProperties": False, "required": ["vendor", "currency", "total", "line_items"], "properties": {
    "vendor": _S, "currency": {"type": "string", "enum": ["USD", "EUR", "GBP"]}, "total": {"type": "number"},
    "line_items": {"type": "array", "items": {"type": "object", "additionalProperties": False, "required": ["description", "amount"],
                                               "properties": {"description": _S, "amount": {"type": "number"}}}}}}
_TRIAGE = {"type": "object", "additionalProperties": False, "required": ["category", "urgent", "summary"], "properties": {
    "category": {"type": "string", "enum": ["billing", "outage", "feature_request", "other"]}, "urgent": {"type": "boolean"}, "summary": _S}}
# each message says in so many words what it is about and whether it is urgent, so that the right answer is not a matter of taste
_MESSAGES = [
    ("outage", True, "Since {time} none of our users can sign in and the status page still shows green. This is blocking the whole "
                     "company, please respond immediately."),
    ("outage", True, "Every API call has returned an error since {time} and our checkout is down. We are losing orders every minute, "
                     "please treat this as an emergency."),
    ("billing", False, "We were charged twice for our {plan} subscription on invoice {number}. There is no rush, a correction on next "
                       "month's invoice is fine."),
    ("billing", True, "Our card was charged three times this morning for invoice {number} and the account is now overdrawn. We need "
                      "this reversed today, it is urgent."),
    ("feature_request", False, "It would be great if the export page could also save files as {format}. Not urgent at all, just an idea "
                               "for a future version."),
    ("other", False, "Could you tell me who to contact about speaking at your user conference in {city}? No hurry, any time this month "
                     "is fine."),
]


def _money(cents):
    return "{:,.2f}".format(cents / 100.0)


def _invoice(rng):
    vendor, number, currency = rng.choice(_VENDORS), rng.randrange(1000, 10000), rng.choice(["USD", "EUR", "GBP"])
    items, cents = rng.sample(_ITEMS, 3), rng.sample(range(1500, 250000), 3)
    lines = " ".join("%s, %s %s." % (item, _money(c), currency) for item, c in zip(items, cents))
    return {"ask": "Extract the invoice.\n\n%s, invoice %d. %s Total due: %s %s." % (vendor, number, lines, _money(sum(cents)), currency),
            "name": "invoice", "schema": _INVOICE,
            "expect": {"values": {"vendor": vendor, "currency": currency, "total": sum(cents) / 100.0},
                       "pairs": {"line_items": ["description", "amount", {item: c / 100.0 for item, c in zip(items, cents)}]}}}


def _triage(rng):
    category, urgent, message = rng.choice(_MESSAGES)
    message = message.format(time="%02d:%02d" % (rng.randrange(6, 20), rng.randrange(0, 60, 5)), plan=rng.choice(_PLANS),
                             number=rng.randrange(1000, 10000), format=rng.choice(_FORMATS), city=rng.choice(_CITIES))
    # the message names every allowed category: the right answer follows from the text the model is sent, whether or
    # not the endpoint shows it the schema
    ask = "Classify this message as %s, say whether it is urgent, and summarise it in one sentence.\n\n" % _listed(_TRIAGE["properties"]["category"]["enum"])
    return {"ask": ask + message, "name": "triage", "schema": _TRIAGE,
            "expect": {"values": {"category": category, "urgent": urgent}, "sentences": {"summary": 3}}}


# What each queue handles, and a message that belongs to it and to no other. The schema-only request gives the meaning
# of each queue code in the schema and nowhere else.
_ROUTES = [
    ("billing and payments", "We were charged twice for our {plan} subscription on invoice {number}. Please correct the invoice."),
    ("outages and errors", "Every API call has returned an error since {time} and our checkout is down."),
    ("ideas for new features", "It would be great if the reports page could also show one chart per week. Just an idea for a future version."),
    ("events and speaking invitations", "Could you tell me who to contact about speaking at your user conference in {city}?"),
    ("passwords and signing in", "I have forgotten my password and the reset email never arrives."),
    ("closing an account and deleting its data", "Please close our account and delete everything you hold on it, then confirm in writing."),
    ("contracts and legal documents", "Our lawyers need a countersigned copy of the data processing agreement before Friday."),
    ("job applications", "I would like to apply for the engineering role posted on your careers page. Where do I send my CV?"),
]


def _listed(names):
    return ", ".join(names[:-1]) + " or " + names[-1]


def _route(rng):
    numbers = rng.sample(range(100, 1000), len(_ROUTES))
    codes = {meaning: "R-%d" % n for (meaning, _), n in zip(_ROUTES, numbers)}
    meaning, message = rng.choice(_ROUTES)
    message = message.format(time="%02d:%02d" % (rng.randrange(6, 20), rng.randrange(0, 60, 5)), plan=rng.choice(_PLANS),
                             number=rng.randrange(1000, 10000), city=rng.choice(_CITIES))
    order = sorted(codes, key=lambda m: rng.random())
    schema = {"type": "object", "additionalProperties": False, "required": ["queue"], "properties": {"queue": {
        "type": "string", "enum": [codes[m] for m in order],
        "description": "The queue that handles the message. " + " ".join("%s: %s." % (codes[m], m) for m in order)}}}
    return {"ask": "Send this message to the queue that handles it.\n\n" + message, "name": "route", "schema": schema,
            "expect": {"values": {"queue": codes[meaning]}}}


_LEDGER = {"type": "object", "additionalProperties": False, "required": ["category_total_cents", "largest_line", "lines_above"],
           "properties": {"category_total_cents": _I, "largest_line": _S, "lines_above": _I}}


def _ledger(repeat, slot, tag, model, salt):
    """Exact sums over a ledger drawn for the slot, asked for in plain chat so that every endpoint gets it. The message
    holds everything the answer needs. No two lines can have the same total, since every unit price is another prime
    number and larger than any quantity; and no quantity equals the number the count asks about. The reply is held to
    the object's shape as a structured-output reply is, though no schema is sent."""
    rng = _rng("ledger", salt, slot, repeat)
    codes = ["%s%s-%d" % (rng.choice(_LETTERS), rng.choice(_LETTERS), n) for n in rng.sample(range(1000, 10000), LEDGER_LINES)]
    quantities, prices = [rng.randrange(2, 100) for _ in codes], rng.sample(_PRIMES, LEDGER_LINES)
    kinds = _CATEGORIES * 3 + [rng.choice(_CATEGORIES) for _ in range(LEDGER_LINES - 3 * len(_CATEGORIES))]
    rng.shuffle(kinds)
    category, above = rng.choice(_CATEGORIES), rng.choice([n for n in range(20, 80) if n not in quantities])
    totals = [q * p for q, p in zip(quantities, prices)]
    lines = ["%02d | %s | quantity %d | unit price %d cents | %s" % (i + 1, codes[i], quantities[i], prices[i], kinds[i]) for i in range(LEDGER_LINES)]
    ask = ("Ledger, one line per item: line number | item code | quantity | unit price | category\n\n%s\n\n"
           "The total of a line is its quantity times its unit price. Reply with one JSON object that has exactly these three keys:\n"
           "- \"category_total_cents\": the sum of the totals of all lines in category \"%s\", as a whole number of cents\n"
           "- \"largest_line\": the item code of the line whose total is the largest in the whole ledger\n"
           "- \"lines_above\": how many lines in the whole ledger have a quantity greater than %d, as a whole number\n"
           "Reply with the object alone: no code fence around it and no other text." % ("\n".join(lines), category, above))
    values = {"category_total_cents": sum(t for t, kind in zip(totals, kinds) if kind == category),
              "largest_line": codes[totals.index(max(totals))], "lines_above": sum(1 for q in quantities if q > above)}
    system = _opening(slot, tag, "ledger", repeat, model, salt) + "Reply with JSON only."
    return [{"label": "ledger", "messages": [{"role": "system", "content": system}, {"role": "user", "content": ask}],
             "max_tokens": MAX_TOKENS["ledger"], "expect": {"values": values, "schema": _LEDGER}}]


def queue_meanings(turn):
    """(code, what the queue handles) for each allowed value of a schema-only request, read from its schema."""
    text = turn["response_format"]["json_schema"]["schema"]["properties"]["queue"]["description"]
    return re.findall(r"(R-\d+): ([^.]+)\.", text)


_TOOL_CASES = {"weather": _weather, "ticket": _ticket, "orders": _orders}
_JSON_CASES = {"invoice": _invoice, "triage": _triage}


def build(name, repeat, slot, tag, *, model, salt):
    """The turns of one repeat of one workload for one endpoint of one model, in the order they are sent. `salt` is the
    slot's salt: a value nobody could know before the slot started. A brief, a ledger, a tool call or a
    structured-output case is drawn from the salt and the slot alone, so it is the same for every endpoint and every
    model of the slot."""
    plain = {"chat_short": _chat, "long_session": _session, "long_answer": _long, "ledger": _ledger}
    if name in plain:
        return plain[name](repeat, slot, tag, model, salt)
    mark = nonce(slot, tag, name, repeat, model=model, salt=salt)
    opening = _opening(slot, tag, name, repeat, model, salt)
    rng = _rng(name, salt, slot, repeat)
    if name == "tool_call":
        index = _case(slot, salt, repeat, len(TOOL_KINDS))
        case = _TOOL_CASES[TOOL_KINDS[index]](rng)
        system = opening + "You are an assistant with tools. Use a tool when one fits the request."
        return [{"label": "tool_call", "case": index,
                 "messages": [{"role": "system", "content": system}, {"role": "user", "content": case["ask"]}],
                 "max_tokens": MAX_TOKENS[name], "tools": _tools(case["tools"], rng, mark), "tool_choice": "auto", "expect": case["expect"]}]
    if name in ("json_schema", "schema_only"):
        index = _case(slot, salt, repeat, len(JSON_KINDS)) if name == "json_schema" else 0
        case = _JSON_CASES[JSON_KINDS[index]](rng) if name == "json_schema" else _route(rng)
        system = opening + "Reply with JSON only."
        return [{"label": name, "case": index,
                 "messages": [{"role": "system", "content": system}, {"role": "user", "content": case["ask"]}],
                 "max_tokens": MAX_TOKENS[name],
                 "response_format": {"type": "json_schema", "json_schema": {"name": "%s_%s" % (case["name"], mark), "strict": True,
                                                                            "schema": case["schema"]}},
                 "expect": dict(case["expect"], schema=case["schema"])}]
    raise KeyError(name)


def needs(name):
    """The router feature a workload needs, or None."""
    return NEEDS.get(name)


def body(turn, model, pin):
    """The request body for one turn. Only the model id and the pin differ between endpoints."""
    b = {"model": model, "messages": turn["messages"], "stream": True, "stream_options": {"include_usage": True},
         "usage": {"include": True}, "max_tokens": turn["max_tokens"], "provider": pin}
    for key in ("tools", "tool_choice", "response_format"):
        if key in turn:
            b[key] = turn[key]
    return b


_TYPES = {"string": str, "boolean": bool, "object": dict, "array": list}


def _number(value):
    """A JSON number as a float, or None for anything else: text, a truth value, infinity, not-a-number, or a number
    too large to mean anything here."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if isinstance(value, int):
        return float(value) if abs(value) < 10 ** 15 else None
    return value if math.isfinite(value) else None


def fits(value, schema, where="value"):
    """None when the value fits the schema; otherwise the first reason it does not. Covers the parts of JSON Schema these
    requests use: type, properties, required, additionalProperties false, enum, items. It never raises, whatever the
    value is."""
    kind = schema.get("type")
    if kind:
        if kind == "number":
            ok = _number(value) is not None
        elif kind == "integer":   # 5.0 is an integer in JSON Schema
            ok = (isinstance(value, int) and not isinstance(value, bool)) or (isinstance(value, float) and value.is_integer())
        else:
            ok = isinstance(value, _TYPES[kind])
        if not ok:
            return "%s is not %s %s" % (where, "an" if kind[0] in "aeiou" else "a", kind)
    if "enum" in schema and value not in schema["enum"]:
        return "%s is %.60r, not one of %s" % (where, value, schema["enum"])
    if kind == "object":
        props = schema.get("properties") or {}
        for key in schema.get("required") or []:
            if key not in value:
                return "%s lacks %s" % (where, key)
        if schema.get("additionalProperties") is False:
            for key in value:
                if key not in props:
                    return "%s has an extra key %.60s" % (where, key)
        for key, sub in props.items():
            if key in value:
                why = fits(value[key], sub, "%s.%s" % (where, key))
                if why:
                    return why
    if kind == "array" and "items" in schema:
        for i, item in enumerate(value):
            why = fits(item, schema["items"], "%s[%d]" % (where, i))
            if why:
                return why
    return None


def _at(value, path):
    for key in path.split("."):
        if not isinstance(value, dict) or key not in value:
            return None
        value = value[key]
    return value


def _plain(text):
    return " ".join(str(text).split()).casefold()


def _holds(got, want):
    """An expected value is matched exactly: a whole number as that number, an amount to the cent, a list as the same
    items in any order, text as the same text whatever its case. Nothing may be added to it or left out of it."""
    if isinstance(want, bool):
        return isinstance(got, bool) and got == want
    if isinstance(want, int):
        return _number(got) == float(want)
    if isinstance(want, float):
        return _number(got) is not None and abs(_number(got) - want) < 0.005
    if isinstance(want, list):
        return isinstance(got, list) and all(isinstance(g, str) for g in got) and sorted(_plain(g) for g in got) == sorted(_plain(w) for w in want)
    return isinstance(got, str) and _plain(got) == _plain(want)


def _place(got, want):
    """A place is the name asked for, alone or followed by where it lies: its region, its country or the two
    ("Lisbon, Portugal", "Helsinki, Uusimaa, Finland"), each a name that opens with a letter, and nothing else."""
    where = r"(,\s*[^\W\d_]([^\W\d_]|[ .'-])*){0,2}"
    return isinstance(got, str) and re.fullmatch(re.escape(_plain(want)) + where, _plain(got)) is not None


def _sentence(got, words):
    """Free text must be real text: enough words, nothing of the surrounding JSON left at its end, and no quote left
    open. How good the text is, is not judged."""
    if not isinstance(got, str):
        return False
    text = got.strip()
    if len(re.findall(r"[^\W\d_]{2,}", text)) < words or text[-1:] in JSON_ENDS:
        return False
    return not (text[-1:] in "\"`" and text.count(text[-1]) % 2)


def _values(obj, expect):
    for path, want in (expect.get("values") or {}).items():
        if not _holds(_at(obj, path), want):
            return "value: %s should be %r, got %.80r" % (path, want, _at(obj, path))
    for path, want in (expect.get("places") or {}).items():
        if not _place(_at(obj, path), want):
            return "value: %s should be %r, got %.80r" % (path, want, _at(obj, path))
    for path, (name, amount, want) in (expect.get("pairs") or {}).items():
        got = _at(obj, path)
        if not isinstance(got, list) or len(got) != len(want) or not all(isinstance(g, dict) for g in got):
            return "value: %s should have %d items" % (path, len(want))
        have = {_plain(g.get(name)): g.get(amount) for g in got}
        for key, number in want.items():
            if not _holds(have.get(_plain(key)), number):
                return "value: %s should give %s as %r, got %.80r" % (path, key, number, have.get(_plain(key)))
    for path, words in (expect.get("sentences") or {}).items():
        if not _sentence(_at(obj, path), words):
            return "value: %s should be a sentence of at least %d words, got %.80r" % (path, words, _at(obj, path))
    return None


def _leak(text):
    found = MARKUP.search(text or "")
    return "the reply carries the model's control markup (%s)" % found.group(0)[:40] if found else None


def _verdict(detail):
    return {"answered": True, "correct": detail is None, "detail": detail}


def _calls(reply):
    """Every tool call of a reply. A reply saved before every call was kept has only its first."""
    calls = reply.get("tools")
    if calls is None:
        calls = [reply["tool"]] if reply.get("tool") else []
    return [c if isinstance(c, dict) else {} for c in calls]


def check(turn, reply):
    """Whether a reply answered and whether the answer is right. `reply` holds the stream's `text` and `tools`. A reply
    whose text carries the model's control markup is wrong whatever else it says: a customer would be shown it."""
    text, calls, expect = (reply.get("text") or "").strip(), _calls(reply), turn["expect"]
    if "tool" in expect:
        if not calls:
            return {"answered": bool(text), "correct": False, "detail": "no tool call"}
        offered = {t["function"]["name"] for t in turn["tools"]}
        unknown = [c.get("name") for c in calls if c.get("name") not in offered]
        if unknown:
            return _verdict("a call to a tool that was not offered: %.60s" % unknown[0])
        mine = [c for c in calls if c.get("name") == expect["tool"]]
        if not mine:
            return _verdict("wrong tool: %.60s" % calls[0].get("name"))
        if len(mine) != 1:
            return _verdict("%d calls to %s where one was asked for" % (len(mine), expect["tool"]))
        tool = mine[0]
        try:
            args = json.loads(tool.get("arguments") or "")
        except (ValueError, TypeError, RecursionError):
            return _verdict("arguments are not JSON")
        schema = next(t["function"]["parameters"] for t in turn["tools"] if t["function"]["name"] == expect["tool"])
        why = fits(args, schema, "arguments")
        verdict = _verdict("schema: " + why if why else (_values(args, expect) or _leak(text)))
        if verdict["correct"] and len(calls) > 1:
            # the right call beside calls to other tools that were offered: right, and the other calls are counted apart
            verdict["extra_calls"] = len(calls) - 1
        return verdict
    if not text:
        return {"answered": False, "correct": False, "detail": "no text"}
    if "schema" in expect:
        try:
            obj = json.loads(text)
        except (ValueError, RecursionError):
            return _verdict("not JSON")
        why = fits(obj, expect["schema"], "reply")
        return _verdict("schema: " + why if why else (_values(obj, expect) or _leak(text)))
    if "contains" in expect:
        codes = set(CODE.findall(text))
        if codes == {expect["contains"]}:
            return _verdict(_leak(text))
        return _verdict("the reply does not give %s" % expect["contains"] if expect["contains"] not in codes
                        else "the reply gives %d other codes as well" % (len(codes) - 1))
    words = len(text.split())
    if words < expect["min_words"]:
        return {"answered": False, "correct": False, "detail": "%d words where at least %d were asked for" % (words, expect["min_words"])}
    return _verdict(_leak(text))
