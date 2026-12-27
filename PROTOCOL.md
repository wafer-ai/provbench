# Protocol

This file is the whole method. It is fixed before any published measurement is taken, and `protocol.json` is its
machine-readable form. A change to either makes a new protocol version, and results from different versions are
never mixed. This is version 5. What changed from versions 1 to 4, and what was known when each change was made,
is at the end. Nothing has been published under any version yet.

## Who runs this

Wafer runs this benchmark and pays for it. Wafer operates endpoints that are measured here. That is a conflict of
interest, and the rules below exist so that the result depends on it as little as a party measuring itself can
arrange. Where a rule cannot remove the conflict, the limits say so.

- **Nothing in the method or the code refers to who an endpoint belongs to.** A test fails if one of ten providers'
  names, Wafer's among them, appears in the code. It does not know every provider's name, so it is a tripwire, not
  a proof.
- **The operator is named, with its router tags, in `protocol.json` and in every slot's manifest.** The report
  opens with where the operator's endpoints stand, gives the same counts for every other provider, marks each of
  the operator's endpoints wherever it names one, and refuses to build from published slots that name no operator.
- **The operator does not choose which hours are measured.** A public randomness beacon does (see When).
- **The operator chooses one day, and the rest follows from it.** The day the protocol is released is the
  operator's choice. From that day follow, by rules the code holds, the seven days of usage that decide the list of
  models and the first hour of measuring, at least fourteen days later. The choice is not neutral: the usage
  ranking is public every day, so the operator can see which models each day would give (see the limits). For the
  first result the day was therefore named before its ranking existed: on December 26, 2026 this file named
  **January 4, 2027**, the earliest day whose seven days of usage (December 27 to January 2) had not begun. Its
  window is the fourteen days from 00:00 UTC on January 18, 2027.
- **The operator cannot quietly edit what was measured.** Every slot's rows carry a digest, every request can be
  rebuilt from public randomness, and the router's own clock is in every reply. `python3 -m provbench.verify`
  checks what the saved files can show (see Checking a result); the limits say what they cannot.

## What is measured

- **Models.** The open-weight models with the most tokens routed through OpenRouter over a seven-day window, by
  OpenRouter's public usage ranking and its own open-weight flag. A model is its plain listing; rows the ranking
  gives a suffix (such as a free listing) are added to their model. Whether Wafer serves a model plays no part.
  - **The window follows from the release day.** It is the seven full days that end two days before the day the
    protocol is released. The code refuses to freeze against any other window. The release day itself is the
    operator's choice; for the first result it was named in advance (see Who runs this).
  - The public ranking names only the fifty largest listings of each day and puts the rest in one row. So a
    model's total is known only between two bounds: at least the tokens it is named with, and at most that plus,
    for each day it is not named, that day's smallest named amount for each of its listings.
  - The list is the ten largest by the lower bound, and every further model whose upper bound reaches the tenth
    place's lower bound: a model the ranking cannot tell apart from the tenth place is included, not guessed
    about. The protocol is refused if an open-weight model the ranking never names cannot be ruled out. Ten and
    seven are constants in the code, not options.
  - A model the ranking names and OpenRouter's model list no longer has cannot be measured. It is listed as left
    out with that reason.
  - The list, the window, both bounds for every model, and every model left out with the reason are in
    `protocol.json`. Source: OpenRouter (openrouter.ai/rankings), CC BY 4.0.
- **Endpoints.** Every endpoint OpenRouter lists for a model at the moment a slot starts. Each endpoint is its own
  row, named by OpenRouter's tag for it, with OpenRouter's variant and tier labels copied as they are. No provider
  is left out. Two endpoints of one provider are two rows and are never merged or picked between. A listing entry
  that cannot be measured (it carries no tag) is named in the slot's manifest and in the report.
- **Through the router.** Every request goes through OpenRouter with an ordinary key, pinned to one endpoint with
  fallback forbidden. So the numbers are for an endpoint as an OpenRouter customer reaches it, including
  OpenRouter's own overhead and limits. They are not a provider's direct API.
- **The paying account excludes no endpoint.** OpenRouter refuses a request when the settings of the account that
  pays for it do not allow the endpoint (for example an account that does not allow endpoints that may train on
  prompts). A published slot runs on an account whose settings allow every endpoint. If the router still refuses a
  request for a reason that is the account's own setting, alone or beside other reasons, the request is set aside
  and the whole slot is void. In a trial slot, which is never published, such requests are set aside and the slot
  stands. A reply served on a provider key of the paying account's own is not a customer's reply: any slot with
  one is left out, and the report says so. The first five trials ran on an account whose settings shut some
  endpoints out, which a published slot cannot; the sixth ran on an account set to allow every endpoint (see the
  limits).

## The requests

Every endpoint of a model gets the same request. The only differences are the pin and one reference of fixed
length that is unique to the endpoint, model, slot and workload, so that no endpoint can answer from a cache that
another endpoint's request, or the same endpoint's request for another model, filled. The reference opens the
first message; where a request carries tools it also opens the first tool's description, and where it carries a
schema it is part of the schema's name, because those parts are placed before the messages in what the model
reads. Requests set no sampling, thinking, tier or session option: each endpoint runs the model at its own
defaults, which is what a new customer gets.

**Nobody can know a slot's requests before its hour.** All request text is synthetic and every part of it is
generated from the slot's name and a salt: the briefs, the register, the ledger, the tools and their order, the
values asked for, the schemas. The salt is the randomness of the first round that the drand public randomness
beacon (default chain, one round every 30 seconds) makes once the slot's hour has begun. The round number follows
from the slot's name alone, so the salt cannot be chosen, and it does not exist before the hour. The round, its
randomness and its signature are saved with the slot; with them anyone can rebuild every request exactly and
check the round against the beacon. The runner refuses a beacon reply whose randomness is not the SHA-256 of its
signature. If the beacon cannot be read, the slot does not run.

This holds before the hour only. Once the hour has begun the salt is public and anyone can compute the slot's
requests while the slot is still running. See the limits.

Per endpoint, per slot, sixteen requests in seven workloads:

1. **Short chat, three requests,** each about another incident. One support brief; the reply is asked to be about
   400 words. Right when it has 160 words or more. The reply may use up to 8,000 tokens.
2. **Long context, three turns.** A register of 600 records (about 13,000 tokens) and a question whose answer is
   one record's code; then two more questions on the same register, each sent two seconds after the turn before
   it ended. The first turn measures a long uncached prompt; the later turns measure the endpoint's own caching.
   Right only when the codes in the reply are exactly the right one. A later turn is counted as a cached turn only
   when the endpoint answered an earlier turn of the same session; until then it is counted as a first turn,
   because nothing can have been cached. Up to 2,000 tokens a turn.
3. **Tool calls, three requests,** one of each of three kinds, sent only to endpoints the router lists as offering
   tools. Right when the reply calls the right tool exactly once, with arguments that parse, fit the tool's schema
   and equal the values asked for. A call to a tool that was not offered is wrong; so are two calls to the right
   tool. A call to another offered tool beside the right one does not make the reply wrong; it is counted and
   shown apart. Up to 2,000 tokens.
4. **Structured output, two requests,** one of each of two schemas, sent only to endpoints the router lists as
   offering structured output by that name. Everything the right answer needs is in the message itself, the
   allowed categories included. Right when the reply parses as it is, fits the schema, carries the values in the
   text exactly (each amount tied to its own line), and its free-text fields are sentences that do not end in
   leftover JSON. Up to 3,000 tokens.
5. **Schema only, one request,** to the same endpoints. The message says only "send this message to the queue
   that handles it"; what each of the eight allowed values means is written in the schema and nowhere else. An
   endpoint that holds the reply to the schema's shape and does not show the model the schema can only guess. A
   guess is not right one time in eight within a slot: every endpoint of a slot gets the same eight values and the
   same right one, so the guesses of one slot are right or wrong together. In the fourth trial the 121 replies
   whose prompt was too short to have held the schema were right 29 times, and the 72 whose prompt held it were
   right 72 times. It is shown by its share of right answers only, with no time and no cost. Up to 3,000 tokens.
6. **Long answer, one request.** A guide of about 900 words from a brief. Right when it has 360 words or more:
   the same share of the length asked for as the short chat's floor. Up to 16,000 tokens. Time to the first
   answer token, total time, speed and cost are ranked on it.
7. **Ledger, three requests,** each with another ledger, in plain chat, so every endpoint gets them. Twenty-four
   lines of quantity, unit price and category, and three questions whose answers are exact: a category's total in
   cents, the code of the line with the largest total, and how many lines have a quantity above a given number.
   The reply is one bare JSON object. No two lines can tie, and no quantity equals the number asked about. It is
   shown by its share of right answers only; a reply that is not bare JSON is counted apart from a reply with a
   wrong value. Up to 12,000 tokens.

In every workload a reply whose text carries the model's control markup (tool-call or thinking tags, template
tokens) is wrong. Where a value is asked for exactly, nothing may be added to it: a full stop after it makes it
wrong. A reply that reaches its token limit before it is finished is a failure, and each endpoint's count of them
has its own column.

Thinking and answer share the token limit. The limits of the short chat and the long answer are twice version 4's
(4,000 and 8,000), at which 49 of 624 chats and 18 of 208 long answers of the fourth trial ended unfinished. At
the new limits a slow endpoint meets the 300-second limit first: 8,000 tokens in 300 seconds need about 27 tokens
a second, 16,000 need about 53.

An endpoint that the router does not list as offering tools or structured output is shown as not offering it; that
is not a failure.

## When

**The hours are drawn, not scheduled.** The measuring window is the 336 hours (fourteen days) that begin at 00:00
UTC on the first Monday at least fourteen days after the day the protocol is released. The release day is stated
in `protocol.json`; the freeze works the first hour out from it, and the runner refuses a frozen protocol whose
window is not the one its release day gives. Each hour of the window has its own beacon round,
which nobody knows before the hour. The hour is a slot when the first 32 bits of the SHA-256 of `due|` followed
by that round's randomness, read as a number, divide by 12. So about one hour in twelve is measured, about 28 in
all, and neither the operator nor any provider can know which until the hour has begun.

- The command is started at the top of every hour of the window. For each hour it writes one line to
  `hours.jsonl`: the hour, the round, the beacon's signature, the salt, the number drawn, and whether the hour was
  due. The log is only ever added to. When a slot ends, a second line for its hour carries the digests of its rows
  and of its manifest.
- When the beacon's round cannot be fetched in its hour, the hour's line says so and carries no draw, and nothing
  is run. Such an hour does not hold under the checks: from the log alone nobody can tell whether a slot was
  missed, so the result stays partial. The beacon keeps every round, so anyone can look up afterwards whether the
  hour was due, and `verify --beacon` does.
- A slot's first request leaves within 120 seconds of the start of its hour or the slot does not run. The start is
  stamped when the command starts and checked again as the first request is about to leave.
- A slot is never run again: the runner refuses a slot that already has a folder, and a slot folder anywhere else
  for the same hour takes both out of the result.
- **No slot may be lost.** An hour that was due and has no counted slot is listed by name with what the hours log
  says of it: that no slot started, with the reason the log gives, or that one started and no folder for it was
  given. The report's title says the result is partial: so many of so many due hours, "so far" while the window
  runs and "the window is over" after it, with the number of hours that passed with no line in the log. There is
  no allowance.
- Every slot starts in the first two minutes of an hour, so what is measured is each endpoint at the top of an
  hour (see the limits).
- The most a slot may spend is stated in `protocol.json`, cannot be set on the day, and must be at least the most
  the slot's requests could cost, so the limit cannot cut a slot short. A charge that nobody reported counts
  towards it at the listed price.

**Within a slot** all endpoints of all models go through one pool of 48 workers, in an order drawn from
the salt, so no model always runs late in the hour. Each endpoint receives its requests one at a time. When an
endpoint answers that it is rate-limited, its next request waits as long as the endpoint asked (five seconds when
it did not say, thirty at most); the refused request is a failed attempt and is not sent again. A request is given
15 seconds to connect, 90 seconds between pieces and 300 seconds in all.

**A slot ends inside its hour by construction, and no endpoint can make it run long.**

- An endpoint is sent nothing more in a slot once three of its requests in a row have ended at the 90-second or
  the 300-second limit, or once it has used 1,500 seconds of the slot. What it was not sent are failed attempts
  of that endpoint (`out_of_time`): an endpoint must not be able to shed a slow hour by hanging. In the fourth
  trial, with fourteen requests and version 4's token limits, the endpoint that took longest used 852 seconds and
  the median endpoint 64. A rough estimate from those rows for sixteen requests and the doubled limits (two more
  ledgers, and every reply that had ended at its token limit taken to run twice as long) puts the slowest at about
  1,200 seconds and the median at 74. So the 1,500 seconds leave less room than they did, and a slow endpoint of a
  model that thinks long can run out of them.
- No endpoint is started later than 1,680 seconds after the hour began: the hour, less the longest a started
  endpoint can still run, less two minutes. An endpoint whose turn had not come by then is set aside for that
  slot (`not_reached`) and named in the manifest and the report. Which endpoints that leaves out is chance,
  because the order is drawn from the salt.

## What is recorded

Every attempt is one row in `rows.jsonl`: when it was sent (to the millisecond), the times of the response
status, first byte, first token, first answer token and last token, the time and size of every piece, the full
reply text, the full thinking text and every tool call, the token counts and the charge as reported, the listed
price of those tokens, the router's own id for the request and whether the router says it ran on a provider key
of the paying account's own, the HTTP status, and one named outcome. The clock starts before the connection is
opened, and every request opens its own connection. Nothing is retried. Nothing is removed afterwards. Error texts
are saved with the paying account's identifiers taken out.

- The first token is the first piece that carries something a reader would see; a piece of white space, a
  zero-width character, or an empty piece does not count, and a piece of a tool call does.
- Thinking is read under each of the names endpoints send it by, once: the same text under two names is not
  counted twice.
- The pieces of a tool call are joined as a client joins them: in the order they came, each added to the one
  before. An endpoint that sends a call's arguments in pieces and then once more whole has sent, once joined, text
  that does not parse, and the call is wrong.
- A count or a charge that is not a plain non-negative number is recorded as not reported. When a reply carries
  more than one usage statement, the larger of each figure stands, and the row says which figures a later
  statement had lowered.
- A reply the code could not read, an empty reply and a reply that was all thinking are saved as they came (up to
  20,000 characters), so a reader can judge the reading.
- A reply that came as one JSON body where a stream was asked for stays a failed attempt of that endpoint, with
  its charge kept: counting it as an answer would let an endpoint that does not stream score right answers while
  skipping every time rank.

A slot's `manifest.json` is written before its first request and again when it ends, with how it ended. It holds
the salt and the draw, the digest of the rows file, the fingerprints of the measuring code, of `protocol.json` and
of this file, the operator and its tags, the vantage point, the seconds waited between turns and the seconds an
endpoint may use, what was spent, the listing entries left out, the endpoints not reached, and the moments at
which the measuring machine's own connection broke. The router's listing of every model as it was at the start is
saved beside it. The code that only reads saved rows (the tables, the verifier, the standing summary) has its own
fingerprint, printed in the report: it can be corrected without touching what was measured, and anyone can run it
again over the rows.

## Requests that are set aside, and slots that do not count

**A request is set aside** (counted neither for nor against the endpoint, listed by endpoint under Checks, and
shown beside the endpoint's count) only when it says nothing about the endpoint:

- the paying account's own settings did not allow it;
- the router refused the paying account itself (its key, its balance or its permission: HTTP 401, 402 or 403)
  in its own structured form;
- the router refused it without naming a provider **and** the listing fetched as the slot started already showed
  that endpoint as not available;
- the slot's starting time was over before the endpoint's turn came;
- the fault was the measuring machine's (it was suspended, could not reach the router, or its code failed).

Every other refusal counts against the endpoint. The request was pinned to that endpoint alone, so a 429, 502,
503, 504, 400 or 404 that names no provider is that endpoint's failed attempt. That includes a 429 for a rate
limit the router applies to the paying account as a whole: the reply does not say which it is.

**A slot is void,** is listed with its reason, and is left out of every table, when any of these holds:

- it did not finish (the run died, was interrupted, or left no record of how it ended);
- it started more than 120 seconds after its hour began or in another hour, or it ran past its hour (which only a
  fault of the measuring machine can now cause);
- the measuring machine was suspended during a request, or could not reach the router for a request;
- the measuring machine's own connection broke: five or more requests to three or more providers failed by a
  transport error within two seconds of each other. One provider's fault does not break another provider's
  connections; a request that ran into a time limit is not counted here;
- the router refused the paying account, or refused an endpoint because of the paying account's settings;
- the measuring code itself failed before a reply came;
- the measuring code could not read more than one reply in twenty, and those replies came from three or more
  providers;
- its spending limit stopped it.

**A slot is left out,** and listed with its reason, when its own record does not hold together: a check of its
saved files fails (see Checking a result), its folder holds another number of rows than its manifest states, two
folders hold the same slot (both are left out), its manifest names another operator than the protocol, its hour is
not in the protocol's window or was not due, it was measured by other code than the report is built from, or one
of its replies was served on a provider key of the paying account's own.

The rules are the same whoever they would favour, they are applied by the code from the saved files alone, and the
rows of a slot that is void or left out stay in the repository. Such a slot is not run again. The report is
written a second time with the slots that are void for the measuring side's own faults included, so that what
leaving them out changed can be seen; a slot whose record does not hold together is in neither.

**A reply the measuring code cannot read** is kept whole and counted as that endpoint's failed attempt. It does
not void the slot, so one endpoint's malformed reply cannot take a slot away from all the others.

## How numbers are computed

- **The slot is the unit.** The requests of one slot share that hour's load, so they are one observation, not
  several. Each endpoint has one value per slot on each measure, and its value is the median over its slots. No
  endpoint is ranked, and no interval is given, on fewer than eight slots.
- **Every attempt counts.** A cell's attempts are all the requests sent to the endpoint and all those it had no
  time left for. The only requests left out are the ones set aside above.
- **A wrong answer is a failure.** For time and cost, an attempt is good only when it answered, was not cut off,
  and was not graded wrong.
- **Failures are the worst result.** Within a slot a timed measure is the median over the attempts with every
  failed attempt counted as the worst possible result. With an even number the worse of the two middle values
  stands, within a slot and across slots; nothing is averaged.
- **Nine good answers in ten, or no rank.** An endpoint is ranked on a measure only when at least 90% of its
  attempts in that cell were good answers. Below that it is shown under the table with its counts and no rank, so
  an endpoint cannot hold a place on speed or cost with answers that often fail, and an endpoint that failed is
  not hidden either. A cell with no value is never ranked and never marked level with anything.
- **Time to the first answer token, and in total.** Both are shown and ranked in every table. The first is the
  first token of the answer itself; the second is the time to the last token. The thinking column shows how much
  each endpoint thought.
- **Time to the first token is shown and never ranked.** It is any generated token, thinking included. There is
  one measuring place, the operator chose it, and from one place this time is mostly the distance to an endpoint's
  servers; a rank on it would rank that choice.
- **Speed.** Every character of the reply, thinking and answer alike, divided by the whole time of the request,
  from sending it to its last piece. It is ranked for the short chat and the long answer. The rate after the first
  piece (the first piece left out, from the first piece to the last, for replies that came in at least eight
  pieces over at least a tenth of a second) is shown beside it and never ranked: an endpoint that holds a reply
  back and then sends it in a burst scores high on it while its customer waited longer. Tokens per second by each
  endpoint's own count is not used: endpoints count tokens differently.
- **Cost.** Per slot: every charge for the cell, failed attempts included, divided by its good answers; then the
  median over slots. An attempt in which no reply began costs nothing. When a reply began and no charge was
  reported, the charge is worked out from the listed price and the reported tokens; that is an estimate, so the
  cost is shown marked as one and is not ranked. A missing charge is never taken to be nothing. Sums are made so
  that every Python version prints the same digits.
- **Ranks.** Each measure has its own rank. Equal values share a rank. Where at least three providers carry the
  same variant label, each rank is also given among the endpoints with that label. A label carried by one or two
  providers gets no rank of its own, and neither does an endpoint the router gives no label.
- **Uncertainty.** Intervals come from resampling slots, not requests. An endpoint whose interval overlaps the
  first place's is marked level with it. Shares are printed as counts, with an interval from resampling slots
  once there are eight.
- **Where a provider stands.** The report opens with a summary of the operator's endpoints: for first answer,
  total time, speed and cost, in that order, how many of its cells (an endpoint of a model on a workload) stand in
  the top quarter and in the top half of their tables. The same counts are printed for every provider, one row
  each. Every count is given a second time with each cell counted by its model's tokens over the ranking window,
  and the operator's once more for the model with the most tokens alone: a place on a model few use does not
  weigh what a place on the most used one does.
- **Right answers by variant.** For every graded item the report prints the share of right answers pooled over
  the endpoints that carry one variant label, per model, because one endpoint's few answers cannot show what a
  variant costs.
- **Order of rows.** Ranked tables are in the order of the router's tags, never in the order of any measure. The
  two tables that show a share of right answers and nothing else (schema only and the ledger) are sorted most
  right first, then by tag.
- **The scoring rules are frozen with the list of models.** `protocol.json` carries the thresholds (eight slots,
  nine good answers in ten, eight pieces over a tenth of a second, three providers for a label, a thousand
  resamples), which measures are ranked on which workload, which are shown only, and the fingerprint of the code
  that makes the tables. The report says whether the rules and the code it was made with are the frozen ones.
- **Labels.** When the router relabels an endpoint between slots, the table shows the label most of its requests
  carried, and the change is listed under Checks.
- **Different files are never pooled.** Slots measured by other code, another protocol or another version of this
  document than the report's own are left out and named.

## Checking a result

`python3 -m provbench.verify <data folder>` needs no key and, but for its last check, no network. Each check has a
name, printed beside its answer. For every slot it checks that:

- `rows`: the rows file has the digest its manifest states;
- `requests`: every row carries the fingerprint of the request that the salt, the saved listing and the code give
  for it, belongs to an endpoint of the saved listing with the labels and prices listed there, and is there once;
  and every request the salt and the saved listing give has its row, so a row taken out afterwards is missed
  whatever the manifest was made to say. A slot with no rows is never called ok;
- `salt`: the salt is the SHA-256 of the saved beacon signature, and its round is the round of the slot's own hour;
- `draw`: the hour was due by the draw, the manifest states the number drawn, and the hours log says the same;
- `closing`: the line added to the hours log when the slot ended states the digests of the manifest and of the rows
  as the files are now. Nothing inside a slot's folder can vouch for its manifest; this line can, for whoever kept
  a copy of the log;
- `reach`: the endpoints were started in the one order the salt draws for the saved listings; the endpoints the slot
  did not reach are the last of that order, by the manifest and by the rows alike; their rows are stamped after
  second 1,680 of the hour, every other endpoint's first row before it, and the endpoints' first rows follow one
  another in the drawn order. The runner starts the next endpoint the moment a worker is free, so an endpoint is
  left unreached only when every worker of the pool was still on an earlier endpoint at that moment, by those
  endpoints' own rows; and an endpoint of the order with no rows at all is never passed over. An endpoint that was
  not reached is set aside, so this is what keeps anyone from choosing which endpoints those are;
- `counts`: the manifest's number of rows, its count of each outcome and what it states as charged are what the rows
  give;
- `void`: the slot is void for the reasons the runner's own rule gives for these rows, no more and no fewer. Two
  reasons cannot be worked out from rows (the slot did not finish; its spending limit stopped it), and neither is
  taken from the manifest when every planned request has its row;
- `grades`: each row's outcome, its verdict and the table it belongs to are what the runner's rules and the grader
  give for the status, the reply and the error text the same row saved;
- `protocol`: the manifest states the fingerprint of the protocol the checks are given, and no slot other than a
  pilot runs under a protocol that is not frozen or whose window is not the one its release day gives. A window cut
  short after the slots were measured fails here even when every manifest was made to state the new fingerprint;
- `listings`: the router's listings saved with the slot have the digests the manifest states;
- `start`: the earliest row is stamped within the 120 seconds a slot has to start in, and the manifest's times for
  its start are that row's;
- `pool`: no request of an endpoint was sent before the one before it had ended, and no more endpoints were in
  progress at once than the pool has workers;
- `ids`: every row whose reply began carries the router's id for it, and the time the router's own clock stamped
  into that id lies inside the request's span and inside the slot's hour.

For the data folder as a whole it prints a `window:` line: every hour of the protocol's window that has passed has
its line in the hours log, and every slot the log shows as started has its folder. An hour taken out of the log
together with its folder is missed here.

With `--beacon` it also asks the beacon for every slot's round and for every draw in the hours log, the hours
that were not due above all: a made-up signature would pass the other checks and could call a due hour "not due".
For an hour whose draw was not fetched it looks the round up and says whether the hour was due: a slot that was
never run, or no gap at all.

A check answers "ok", "failed", or says in words that it could not be made. Nothing that could not be checked is
called ok. The command ends in failure when any check failed, when any line of the log does not hold, when a passed
hour of the window has no line, or when a started slot has no folder. The report runs the offline checks itself
and leaves out every slot that is not a pilot which they do not let through. Made with `--beacon` it asks the
beacon the same questions; made without, a report of results says in its title that the beacon was not asked.

What these checks do not see, so that nobody takes them for more than they are:

- Rows written whole by someone who holds the files. A row whose times, reply and counts were all rewritten to
  agree with one another, in a slot whose manifest and whose line in the hours log were then made to agree too,
  passes every check that needs no network. The router's ids could show it, and they can be looked up only with
  the paying account's key. Until the hours log and each closing line are published as they are made, somewhere
  the operator cannot rewrite, this stands.
- Two rows of one endpoint that overlap by less than two seconds, and a first request that left up to six seconds
  late: stamps are given that much slack, because an honest slot needs it (in the fourth trial 68 rows are stamped
  one millisecond before the row before them ended).
- A pilot is not held to an hour, a window or a frozen protocol, and a slot measured by other code than the code
  at hand is not rebuilt: each such check says "not checked" and why. The first four trials in `data/pilot` are
  of that kind. On each of them `requests`, `reach`, `void`, `grades`, `protocol` and `pool` say they could not
  be made; the first three trials state no digest of their rows or listings; and the first, measured before a
  slot had a salt, fails `salt`. The fifth, sixth and seventh trials were measured by this version's code, and
  what the checks said of each is under "What the fifth trial showed", "What the sixth trial showed" and "What
  the seventh trial showed" below.

The checks give the same answer on any later Python. Every draw the code makes (the text of a request, the order
of endpoints, the resampling behind an interval) uses only the one function of Python's generator that Python
promises will give the same numbers for the same seed in every version, and a test fails if any other is used.

## Checks published with every result

- The request fingerprint is the same for every endpoint of a cell.
- The provider that served each reply is the pinned one, and the tier is the one the router lists.
- Each charge equals the pinned endpoint's listed price for the tokens it reported; charges that nobody reported
  are counted and named.
- First requests of a session whose reply reported prompt tokens read from a cache are counted and named.
- Replies the measuring code could not read, replies whose later usage statement lowered a figure, and empty
  replies that were not a stream are counted and named.
- Endpoints the router relabelled are named with every label seen.
- Requests set aside are named by endpoint with the reason; endpoints a slot did not reach are named by slot,
  with how often that fell on the operator's endpoints and how often on every other endpoint.
- Endpoints of one provider that share a tier and every price are named: for them a reply cannot show which one
  served it, and the pin is the only evidence.
- For every endpoint: in how many of the counted slots the router listed it, and what became of every request
  (good, wrong, rate-limited, ended at the output limit, out of time, other failures, set aside).
- How many of the protocol's models have counted rows, and which have none.
- Lines of a rows file that cannot be read: the slot is left out and the number of such lines is given.
- What the tables cannot show, worked out from the rows: the share of right answers per graded item, how many of
  the operator's endpoints and of all others carry each variant label, how close together the quickest endpoints
  are on first token, and where the slots were measured from.

Every exception to a check is listed by endpoint, with what was seen, and left in the results.

## The measuring machine

Where the slots are measured from is stated in `protocol.json` in general terms and copied into every slot's
manifest with the machine's offset from UTC. A request made while the machine was asleep or suspended is detected
(the wall clock runs ahead of the running clock) and voids the slot. Because the command must start within two
minutes of every hour for fourteen days, the published slots need a machine that runs unattended. `protocol.json`
names it: a cloud server in the western United States (AWS us-west-2, Oregon), with its clock on UTC. The operator
runs that server and chose it, and it is not set aside for this: other programs of the operator's run on it. The
first six trials were measured elsewhere, from a laptop on a consumer connection in central North America (its
clock six hours behind UTC), and their manifests say so. The sixth shows what such a machine can do to a slot:
its connection was failing from its first minutes, and about twenty minutes in it went to sleep (see what the
sixth trial showed). The seventh trial was measured from the server, as a rehearsal of the published run (see
what the seventh trial showed).

## Publishing as it is made

The measuring machine is to publish what it saves by itself, to the branch `slots` of this repository, from the
release day on. This section says how. It is not in use yet: the last paragraph says what is missing.

`python3 -m provbench.publish push` is started each time the hours log gains a line. It commits the log and, of
every slot whose hour is over, the manifest, the saved listings and the rows, and pushes the commit. The branch
begins at the commit of the frozen code.

- **A slot's line is public before the slot has a result.** The line that says a slot began is written before its
  first request leaves, and that write starts the command, so the line is pushed while the slot is still running. A
  slot that then went badly could not be dropped without the branch showing a slot that began and left no files.
- **A slot's files follow when it has ended.** The write of the closing line starts the command again, and the
  closing line, the manifest, the listings and the rows go in one commit. A slot that died and left no closing line
  is published as it lies once the log has a later hour.
- **The rows are published packed,** as `rows.jsonl.xz`. A slot on every model was 5,871 requests on the listings
  of December 27, 2026, and the seventh trial's rows took 12 KB a request, so a slot's rows are about 70 MB as the
  runner writes them; the host refuses a file over 100 MB. The manifest and the closing line state the digest of
  the rows as written, and `python3 -m provbench.publish unpack data/slots` writes them back for the checks to
  read.
- **Nothing public is changed.** The command adds files by name (the log, and of a slot the manifest, the listings
  and the packed rows) and nothing else that is on the machine. It never forces a push, amends a commit, fetches or
  merges. A push the host refuses is left refused; what could not be sent stays committed on the machine and goes
  with the next run. A log that changed anywhere but at its end is published all the same, and the commit says so
  in capitals.
- **The host dates every push.** GitHub records when each push to a branch arrived, which commit the branch moved
  to, and whether it was a push, a forced push or a deletion, and shows that record of a public repository to
  anyone (`https://api.github.com/repos/wafer-ai/provbench/activity`). The times inside the commits are the
  machine's own.
- **It is one more process on the machine while a slot runs.** The push of a begun slot's line runs, for the
  seconds a push takes, while that slot's first requests are in flight. Which endpoints those are is drawn with the
  order. The rows are packed after the slot has ended.
- **It is in neither fingerprint.** `publish.py` makes no request, reads no key and builds no table, so a slot's
  manifest does not state it. The branch holds the file as it was at the frozen commit; nothing shows that the
  machine ran that file and no other.

Not in place as of December 27, 2026: the key the machine will push with, a rule on the repository about what that
key may push, and a rehearsal against this repository. The command and its tests (`tests/test_publish.py`, which
run it against a stand-in repository) are here. Until the rest is in place and said here, every limit below stands
as written.

## Limits of this benchmark

What nothing outside the operator's hands vouches for:

- **The operator still holds the files.** The hours log, the digests and the rows are written by the operator's
  machine. The beacon fixes which hours were due and what was asked, and the router's clock in every reply id
  fixes when; but nothing outside the operator's hands records the files as they are made. A slot that went badly
  could be deleted and reported as a machine fault (it would show as a due hour with no slot, and the title would
  say partial), and reply ids can be looked up at the router only with the paying account's key. With a laptop as
  the measuring machine, missed hours would be ordinary, which is the cover a chosen loss needs. Closing this
  needs a party other than the operator: a witness that runs the slots or receives each digest as it is made.
  This version has none.
- **A second copy of a slot leaves no trace.** The runner refuses an hour that already has a folder or a line in
  its hours log, and it looks for both in one place only. The same hour run a second time on another machine, or
  into another folder, builds the same requests from the same salt and passes every check. The operator could
  keep the copy in which its endpoints did better. A deleted slot shows as a gap; a discarded copy shows nothing.
  Closing this needs a key used for nothing else and the router's own count of that key's requests per hour,
  published beside the result. This version has neither.
- **Nothing outside the operator dates the freeze.** The release day is a line in `protocol.json`. Nothing here
  shows that the protocol, this file and the code were public fourteen days before the first hour, or that they
  are the files that were public then. Closing this needs their fingerprints placed, on the release day, where
  the operator cannot change them.
- **The release day is the operator's choice, and it decides the list of models.** The ranking is public every
  day, so the operator can see which models each day would freeze. In the draft's window `z-ai/glm-5.4`, which the
  operator serves, is ninth of ten and falling (1.07, 0.51, 0.25, 0.19, 0.20, 0.21 and 0.14 trillion tokens on
  the seven days), and `mistralai/mistral-5-flash`, which it does not serve, is rising behind it (0, 0.30, 0.21,
  0.41, 0.39, 0.44, 0.46). Over the last six of those days the second had more tokens than the first, so a
  release a few days later would probably put the second in the list and the first out. Closing this needs the
  release day named in public before the ranking for its window exists. For the first result that was done: on
  December 26, 2026 this repository named January 4, 2027, the earliest day whose ranking window (December 27 to
  January 2) had not begun when it was named. Two things still rest on the operator. The only outside record of
  when the day was named is the hosting site's date on the commit that named it. And the operator could let the
  day pass without releasing; then nothing is published under this naming, and a new day has to be named the same
  way, which this file would say.
- **The beacon's signatures are compared, not verified.** The checks compare each saved signature with the
  beacon's own public record of the round. They do not verify the signature against the beacon's public key, so
  they trust that record.
- **Whose hardware an endpoint runs on is not known.** The operator declares its own router tags and nothing
  checks them. Whether an endpoint under another provider's tag runs on the operator's hardware, or the other way
  round, this benchmark cannot see.
- **The operator had a head start, and can still tune.** It wrote the test, ran seven trials, and saw where its
  own endpoints stood in each before these rules were final (the figures are below). The fourteen days between
  release and the first hour give every other provider time to read the method; they do not undo what the
  operator already knew. This file does not list what the operator changed on its own endpoints since the first
  trial, and it makes no promise that their defaults stay as they are until the window.
- **The reviews were commissioned by the operator, and the author works for it.** The code and this file were
  written by a language-model agent working for the operator. After each trial the method was reviewed by agents
  of the same kind that had not written the code, started by the operator and asked to find every way it could
  favour the operator. No outside party has reviewed it.

What the paying account and the measuring place do to the numbers:

- **The paying account is the operator's, and it has been seen to allow every endpoint in two trials.** The
  first five trials ran on an account whose settings refuse endpoints that may train on prompts. In the second,
  third, fourth and fifth trials the router refused 24, 36, 42 and 48 requests for that reason: every request to
  the model maker's own endpoint on the most-used model (`deepseek` on `deepseek/deepseek-v4.1-flash-1214`) and
  to `mistral/contributor` on two or three models. A published slot with one such request is void. The sixth and
  seventh trials ran on a second account of the operator's, set to allow every endpoint, and the router refused
  none of the 3,279 requests of either for that reason; the 48 to those three endpoints were answered both
  times. That is two hours on five models. A published run is paid from that account. Nobody outside the
  operator can see its settings; what a reader can check is that no counted slot holds such a refusal.
- **A stall on the measuring side can pass for an endpoint's.** A reply that falls silent for 90 seconds is
  ended and counted as the endpoint's timeout, and the time a connection takes to open is part of every measured
  time. A slot is void when the measuring machine sleeps or cannot open a connection, not when its connection is
  merely slow or stalls. In the sixth trial both void rules were met, so the slot does not count; its 61
  silences in thirteen minutes and its connections that took a median of 1.43 seconds to open (the fifth trial:
  no such silence, 0.15 seconds; the seventh, from the server: none, 0.02 seconds) show what a slot could hold
  without meeting either. Such a stall falls on whichever endpoints are in flight, so it favours nobody by
  design, but nothing in a published slot tells it from that many endpoints failing at once. Every row states
  how long its connection took to open, so a reader can see a slot measured over a bad connection; no rule
  removes it.
- **One refusal of the paying account voids a slot, and the operator holds the account.** A single reply in which
  the router refuses the account itself (key, balance or permission) voids the whole slot. The slot then shows as
  a due hour with no counted slot and the title says partial, but nothing shows whether the refusal was an
  accident.
- **One client in one place, and the operator chose the place.** The first six trials were measured from central
  North America; the seventh was, and the published slots are, measured from the western United States. The
  operator has endpoints the router tags `us`. Network distance to each provider differs and is part of every
  measured time. From one place the time to the first token is mostly that distance, so it is shown and not
  ranked. The times that are ranked carry the same distance, because most answers here are short: adding a tenth
  of a second to the operator's endpoints alone moves its count of top-quarter places on first answer from 27 to
  19 in the third trial, from 16 to 8 in the fourth and from 12 to 2 in the fifth, and on total time from 26 to
  16, from 15 to 9 and from 7 to 0 (the first five trials are below; the sixth, a void slot, was not counted
  this way). From the server, in the seventh trial, it moves them from 11 to 2 and from 8 to 2. An interval here
  comes from resampling slots measured from that one place: it shows how steady the view from that place is, not
  what another place would see. A provider whose servers are far from the measuring place, as most of the model
  makers' own endpoints are, stands worse here than it would from nearer by. Three rented machines in three
  regions would show how much; the operator could supply them and has not.
- **One paying account at one account tier.** Another account can see other limits and other numbers, and the
  tier is not recorded.
- **What is set aside can be influenced by a provider.** A refusal that names no provider is set aside when the
  router's listing, fetched as the slot started, showed the endpoint as not available. A provider that can make
  the router list its endpoint as not available could keep a bad hour off its record. The report shows in how
  many counted slots each endpoint was listed and how many of its requests were set aside.
- **A stall of the measuring machine that shows only as time limits counts against the endpoints.** A slot is
  void when requests to several providers break in transport at once. Requests that end at a time limit never
  count towards that, because a slow endpoint must not be able to void a slot; a fault on the measuring side that
  only made requests slow is therefore not detected.
- **How many endpoints a slot reaches depends on its pace.** Which endpoints are not reached is drawn, and the
  checks hold the rows to that order; how many is decided by how fast the slot goes, which the measuring machine
  and its connection influence. The report prints how often an endpoint was not reached, the operator's beside
  everyone else's. Forty-eight requests are in flight at once from one account; the first three trials had
  sixteen. The fourth trial ran with forty-eight on five models: all 211 endpoints were started within 285 of the
  1,680 seconds allowed, the slot took under 17 minutes, 27 of its 2,915 requests were refused for rate (by
  endpoints of three providers) and none broke in transport. The fifth ran the same way: all 206 endpoints were
  started within 345 seconds, the slot took a little over 16 minutes, 74 of its 3,260 requests were refused for
  rate (by endpoints of seven providers) and none broke in transport. A whole slot of this version is about 5,800
  requests to about 370 endpoints and has not been run.
- **The pace may itself cost time.** The endpoints measured in both the third trial (sixteen in flight) and the
  fourth (forty-eight, three hours later) gave their first token a median 0.03 to 0.06 seconds later in the
  fourth, depending on the workload; the operator's endpoints 0.03 to 0.07. One trial each cannot tell the pace
  from the hour, and nothing shows that the pace moves every endpoint by the same amount: a delay on the
  measuring side that differs from request to request can reorder places that lie a few hundredths of a second
  apart.
- **Every slot starts in the first two minutes of an hour.** An endpoint whose load at the top of an hour differs
  from the rest of the hour is measured only there.
- **The traffic can be recognised, and a due hour is public from its first second.** The requests come from one
  account, carry one client name, are pinned with fallback forbidden, and from the start of a slot's hour anyone
  can compute that the hour is due, what will be asked, and in what order the endpoints will be started. A
  provider that wanted to treat the requests specially during a slot could, and nothing here would detect it.
  That includes the operator. A third party could also load a rival's endpoint during a due hour, and a refusal
  for rate counts against the endpoint that gave it. The rows are published so that others can compare them with
  their own measurements.

What the tables can and cannot show:

- **One request at a time per endpoint.** This is not a load test and says nothing about capacity.
- **Default settings, and how long a model happens to think.** An endpoint that thinks by default and one that
  does not are compared as they come. A reply that ends at its token limit is a failure, and a cell with fewer
  than nine good answers in ten has no rank on any measure of its table. At version 4's limits that would have
  emptied tables: in the fourth trial 23 of 138 chats and 13 of 46 long answers on `z-ai/glm-5.3-flash` ended at
  the limit, and 9 of 90 chats on `deepseek/deepseek-v4.1-flash`. How long a model thinks on one request is close
  to chance, so on such a model which endpoints keep nine in ten is partly luck. The limits were doubled knowing
  these figures. In the fifth trial, at the doubled limits, 2 of 595 chats and 9 of 199 long answers still ended
  at the limit; 7 of the 9 were on `z-ai/glm-5.3-flash`, where 2 more long answers ran into the 300 seconds. So
  one long answer in five failed on that model, and its long-answer table can still lose most of its ranks to how
  long a model happens to think. Whether the doubled limits are enough on the other seven of the twelve models is
  not known: this version has never run on them, among them `z-ai/glm-5.3`, where 10 of 48 chats ended at the
  limit in the third trial.
- **Nearly everything is answered right, so little tells variants apart.** Endpoints of one model can run
  different variants of it, and the router's label for each is in every table. In the fourth trial the answers
  that came back whole were wrong 0 times of 569 on the chat, 0 of 186 on the long answer, 0 of 619 on tool calls,
  0 of 618 on the long context and its later turns, and 2 of 386 on structured output. The ledger is the one item
  made to need exact work, and 201 of 206 answers to it were right. Its five wrong answers: 3 of the 39 from
  endpoints the router labels as 4-bit variants (`fp4`, `mxfp4`, `nvfp4`), none of the 75 labelled 8 bits or more
  (`fp8`, `bf16`), 2 of the 92 with no label. Those are small numbers. A variant that is quicker or costs less may
  answer harder questions worse, and these tables would show little of it. The ledger now runs three times a
  slot, and the report pools right answers by label.
- **Most of the operator's endpoints are 4-bit variants.** In the third trial 12 of its 14 endpoints carried a
  4-bit label (`mxfp4` 8, `nvfp4` 2, `fp4` 2) and 2 carried `fp8`; of the 358 other endpoints 102 carried a 4-bit
  label, 106 a label of 8 bits or more, and 150 none. The main rank of every table is among all variants of a
  model.
- **The mix of workloads is the operator's choice.** No outside source says these seven are what customers send,
  or in what proportion. Each workload has its own tables, and no score is made across them.
- **The standing summary is the operator's design.** It counts places, not sizes of differences; its lines carry
  no interval and ignore the marks that call an endpoint level with first place. With about 28 slots and
  hour-to-hour differences like those between the trials, many endpoints of a table will be level with first.
- **About 28 slots.** A difference inside the intervals is not a difference.
- **The router is in the path.** A provider's direct API can behave differently, and a rate limit the router
  shares across an account's requests counts against the endpoint that answered with it.
- **An endpoint or a model the router stops listing is not followed.** The report shows in how many counted slots
  each endpoint was listed; an endpoint that was down and unlisted in an hour has no failed attempts for that
  hour. If the router drops one of the protocol's models, no later slot runs: a slot measures every model of the
  protocol or does not run.

## Corrections

Anyone, any provider included, can open an issue on this repository. A correction to the method makes a new
protocol version; published rows are never edited.

## Reproducing

```
python3 -m provbench.publish unpack data/slots            # once slots are published: their rows, as the runner wrote them
python3 -m provbench.verify data/slots                    # check every slot's saved files; add --beacon to ask the beacon
python3 -m provbench.report --data data/slots --out results/all.md     # rebuild every table (and all-with-void.md)
python3 -m provbench.standing data/slots/* --protocol protocol.json    # where every provider's endpoints stand, from the rows
python3 -m provbench.run plan                             # what one slot sends, and its cost; needs no key
OPENROUTER_API_KEY=... python3 -m provbench.run run --pilot --max-usd N        # a trial slot of your own
```

A trial slot is saved apart from the published slots and is never part of a result. `plan` prints the most a slot
can cost; a trial stops at its `--max-usd`, so a limit below that figure can cut the trial short. The runner locks
the hours log with a call that Windows does not have; the checks, the report and the plan run anywhere.

## What changed, and what was known at the time

Seven trials have been run, none published: version 1 once (slot `2026-12-25T00`), version 2 once (slot
`2026-12-25T01`), version 3 once (slot `2026-12-25T03`: 3,292 requests to 372 endpoints of 12 models at 66
providers, $7.05), version 4 once, on the first five models of its draft list (slot `2026-12-25T06`: 2,915
requests to 211 endpoints at 56 providers, $2.27), and version 5 three times, on the first five models of its
own draft list (slot `2026-12-25T19`: 3,260 requests to 206 endpoints at 54 providers, $2.90; slot
`2026-12-26T22`, on the second account: 3,279 requests to 207 endpoints at 56 providers, $3.03; and slot
`2026-12-27T03`, on that account and from the server: 3,279 requests to 207 endpoints at 56 providers, $2.89).
After each of the first four, reviewers who had not written the code were asked to find every way the method
could favour the party that runs it. Version 2 answers the first review, version 3 the second, version 4 the
third and version 5 the fourth. Nobody but the people who run this benchmark has looked at the fifth, the sixth
or the seventh trial. Every change below was made after the trials' numbers had been seen by the people who run
this benchmark, including where Wafer's own endpoints stood in them. That cannot be undone, so it is stated
here, and no slot measured before this version is frozen is published as a result. The trial rows are in
`data/pilot/`, so every figure in this section can be counted again.

Where Wafer's endpoints stood, counted by `python3 -m provbench.standing <slot> --minimum 1 --operator-tag wafer
--protocol protocol.json` with this version's rules over the rows as they were saved. A case is an endpoint of a
model on a workload. "Top quarter" is a rank no greater than a quarter of the ranked endpoints in that table. "By
tokens" is the share of the ranked cases in the top half when each case counts with its model's tokens.
`deepseek/deepseek-v4.1-flash-1214` carried 60% to 67% of the tokens of the models measured in every trial, and
the last line of each trial is for that model alone.

- **First trial (version 1).** 14 endpoints on 7 models. Answered 84 of 84 requests (all others 1,995 of 2,069).
  Graded right on 70 of 70 at the time (all others 1,654 of 1,722); under the later rule that a free-text field
  may not end in leftover JSON, two of Wafer's are wrong. First answer token: top quarter in 26 of 70 cases, top
  half in 43; by tokens 51%. Total time: 26 and 39; 41%. Speed: 2 and 5 of 14; 6%. Cost per good answer: 34 and
  55; 66%. On the largest model, cases in the top half: first answer 4 of 10, total time 3 of 10, speed 0 of 2,
  cost 6 of 10.
- **Second trial (version 2).** Answered 84 of 84 (all others 2,065 of 2,091); right on 70 of 70 (all others
  1,713 of 1,738). First answer token: 24 and 49 of 70; by tokens 34%. Total time: 22 and 48; 33%. Speed: 2 and 7
  of 14; 27%. Cost: 30 and 56; 61%. On the largest model: first answer 1 of 10, total time 1 of 10, speed 0 of 2,
  cost 5 of 10.
- **Third trial (version 3).** Answered 126 of 126 (all others 3,050 of 3,130); right on 118 of 126 (all others
  2,899 of 3,130). The eight wrong answers are on one structured-output item, and under the rule of nine good
  answers in ten they leave 8 of the 70 cases with no rank. Of the 62 ranked, first answer token: 27 and 44; by
  tokens 47%. Total time: 26 and 43; 41%. Speed: 4 and 10 of 14; 24%. Cost: 26 and 49; 57%. On the largest model:
  first answer 3 of 9, total time 2 of 9, speed 0 of 2, cost 4 of 9. Among the 47 providers with ten or more
  ranked cases, by the share of cases in the top half and then by tokens, Wafer was 12th and 24th on first answer,
  12th and 27th on total time, and 8th and 21st on cost; on speed, 3rd and 6th of 7.
- **Fourth trial (version 4, five models).** 8 endpoints on 4 of the 5 models. Answered 111 of 112 (all others
  2,666 of 2,761); the one that was not is a long answer that ran into its token limit. Right on 105 of 112 (all
  others 2,573 of 2,761): besides that one, six of Wafer's eight answers on the schema-only item were wrong, so 2
  of 8 right (all others 99 of 187). The ledger: 8 of 8 right (all others 193 of 200). Of 47 ranked cases, first
  answer token: 16 and 30; by tokens 32%. Total time: 15 and 28; 26%. Cost: 21 and 34; 60%. Speed, 15 ranked: 3
  and 7; 20%. On the largest model: first answer 1 of 12, total time 0 of 12, speed 0 of 4, cost 6 of 12. There
  Wafer's two endpoints took 28 and 29 seconds in total on the short chat, where the median endpoint took under
  6, and stood 67th and 68th of 69; on the long answer they stood 65th and 69th of 69, on tool calls 60th and
  69th. By default they thought about four times as long as the median endpoint of that model. Among the 42
  providers with ten or more ranked cases Wafer was 12th and 26th on first answer, 16th and 27th on total time,
  and 12th and 16th on cost; on speed, 8th and 10th of 11.
- **Fifth trial (version 5, five models).** 8 endpoints on 4 of the 5 models. Answered 128 of 128 (all others
  2,997 of 3,084). Right on 118 of 128 (all others 2,836 of 3,084): all eight of Wafer's answers on the
  schema-only item were wrong, so 0 of 8 right (all others 74 of 183), and two of its 24 on the ledger, so 22 of
  24 (all others 520 of 585). Of 48 ranked cases, first answer token: 12 and 27; by tokens 63%. Total time: 7 and
  23; 49%. Cost: 24 and 37; 72%. Speed, 16 ranked: 0 and 0; 0%. On the largest model: first answer 8 of 12, total
  time 6 of 12, speed 0 of 4, cost 8 of 12. There Wafer's two endpoints took 6.3 and 6.5 seconds in total on the
  short chat, where the median endpoint took 5.4, and stood 36th and 37th of 69, where thirteen hours earlier
  they had stood 67th and 68th; on the long answer they stood 47th and 61st, on tool calls 25th and 19th. This
  time they thought about half as long as the median endpoint of that model, not four times as long. Whether
  their defaults were changed in those thirteen hours or an endpoint's thinking varies this much from hour to
  hour, two single hours cannot tell. Among the 42 providers with ten or more ranked cases Wafer was 14th and
  14th on first answer, 19th and 18th on total time, and 10th and 15th on cost; on speed, last of 12 on both
  counts.
- **Sixth trial (version 5, five models, a void slot).** The measuring laptop could not reach the router for 13
  requests and was asleep during 9, so as a published slot it would not count, and every time in it was measured
  over a connection that was failing (see what the sixth trial showed, below). Counted all the same: 8 endpoints
  on 4 of the 5 models. Answered 124 of 128 (all others 3,046 of 3,129); the four that were not are replies that
  fell silent for 90 seconds. Right on 119 of 128 (all others 2,960 of 3,129): besides those four, five of
  Wafer's eight answers on the schema-only item were wrong, so 3 of 8 right (all others 104 of 185). The ledger:
  24 of 24 right (all others 570 of 589). Of 44 ranked cases (four of the 48 had too few good answers), first
  answer token: 3 and 15; by tokens 34%. Total time: 0 and 11; 23%. Cost: 20 and 34; 69%. Speed, 14 ranked: 0
  and 0; 0%. On the largest model: first answer 3 of 10, total time 2 of 10, speed 0 of 3, cost 6 of 10. Where
  Wafer stood among the providers was not counted for this slot.
- **Seventh trial (version 5, five models, the first measured from the server).** 8 endpoints on 4 of the 5
  models. Answered 128 of 128 (all others 3,065 of 3,151). Right on 121 of 128 (all others 2,963 of 3,151): six
  of Wafer's eight answers on the schema-only item were wrong, so 2 of 8 right (all others 93 of 188), and one
  of its sixteen on the JSON-schema item. The ledger: 24 of 24 right (all others 571 of 597). Of 47 ranked cases
  (one of the 48 had too few good answers), first answer token: 11 and 26; by tokens 56%. Total time: 8 and 21;
  38%. Cost: 24 and 38; 77%. Speed, 16 ranked: 0 and 7; 24%. On the largest model: first answer 6 of 12, total
  time 3 of 12, speed 0 of 4, cost 9 of 12. There Wafer's two endpoints took 6.3 and 7.4 seconds in total on the
  short chat, where the median endpoint took 6.0, and stood 35th and 42nd of the 65 ranked; on the long answer
  they took 31 and 66 seconds, where the median endpoint took 18, and stood 59th and last of 66; on tool calls
  29th and 46th of 65. Where Wafer stood among the providers was not counted for this slot.

What the fourth trial showed against the method, which version 4's account of it left out:

- 49 of 624 chats and 18 of 208 long answers ended at their token limit; all 49 chats and 17 of the long
  answers were other providers' (Wafer's: none of 24 chats, 1 of 8 long answers). Over a whole window that rate
  would have left most endpoints of two of the five models without a rank on those tables (see the limits).
- On the long answer the time to the first answer token was not ranked, and there Wafer stood far worse than on
  the first token, which was.
- The ledger's wrong answers fell on 4-bit variants and on endpoints with no label (see the limits).

What the fifth trial showed:

- It is the first slot measured by the code at hand, so the first on which every check that can be made of a
  pilot was made. `rows`, `requests` (3,260 of 3,260 rebuilt), `salt`, `reach` (the 206 endpoints were started in
  the order the salt draws, every one), `counts`, `void`, `grades` (all 3,260 rows), `protocol` (the protocol
  here cut to its first five models), `listings`, `start`, `pool` and `ids` (3,138 of 3,138) said ok. `draw`,
  `closing` and the window said "not checked": a pilot is not drawn and has no line in an hours log. That is what
  the checks said with the files as they were when the slot was measured. Once the measuring code or the analysis
  files change again, the checks that rebuild from them say "not checked" for this trial as for the first four.
- The report did not count such a pilot unless told to. It left out a slot whose manifest states another
  protocol fingerprint than the file it is given, and a pilot run on the first models of the protocol states the
  fingerprint of the protocol so cut. `verify` knew that case and the report did not, so the tables of this trial
  were made with `--other-fingerprints`, and their title says they include slots measured by other files.
  Corrected on December 26, after the trial: the report now uses the check's own rule, counts a pilot measured
  under the protocol cut to its first models, and names the cut in its "Measured by" line. That changed the
  analysis files, and with them the fingerprint `protocol.json` states for them, so `verify` now says "not
  checked" for this trial's `protocol` line as for the first four; every other line of it still says ok.
- At the doubled limits 2 of the 595 chats and 9 of the 199 long answers that reached an endpoint ended at their
  token limit, none of them Wafer's (24 chats, 8 long answers). Seven of the nine long answers were on
  `z-ai/glm-5.3-flash`, where two more ran into the 300 seconds: 9 of that model's 45 long answers failed (see the
  limits).
- 74 requests were refused for rate, by endpoints of seven providers, and 48 by the account's own settings, on
  three endpoints. Both kinds are set aside and counted for or against nobody.

What the sixth trial showed:

- It was run to answer one question: whether the second account is refused any endpoint. It was not. Of its
  3,279 requests the router refused none for the account's settings (the fifth trial: 48), and all 48 requests
  to the three endpoints that the first account had been refused were answered.
- The slot is void for two reasons, and both rules did their work. In its first thirteen minutes the laptop
  failed to open a connection to the router 13 times. About twenty minutes in it went to sleep with three
  requests in flight; in three short wakes after that it began six more, each caught asleep; and the slot
  ended four hours and twenty minutes after it began. `verify` recounts both reasons from the rows, and
  every check that can be made of a pilot said ok (`requests` 3,279 of 3,279 rebuilt, `reach` all 207 endpoints,
  `ids` 3,246 of 3,246). That is what the checks said with the files as they were when the slot was measured.
  `protocol.json` was changed the next day to name the server the published slots are measured from, so the
  `protocol` line of this trial now says "not checked", as the fifth's does; every other line still says ok.
- Its times should not be read. The median connection took 1.43 seconds to open and 1,115 of 3,260 took over two
  seconds; in the fifth trial the median was 0.15 and none took as long as one second. In the same thirteen
  minutes 61 replies fell silent for 90 seconds and were ended, at endpoints of 27 providers on all five models
  (the fifth trial: none). They are counted as those endpoints' timeouts, four of them Wafer's, beside 2 replies
  that ran into the 300 seconds. In this slot that weighs on nobody, because the slot is void. A stall of the
  measuring machine's connection that broke no connection would not void a slot (see the limits).
- 8 requests were refused for rate, by endpoints of two providers, and set aside.

What the seventh trial showed:

- It was run to rehearse the published run on the server that will measure it: the same user, folder, key file
  and code, started by hand as a pilot and not by the hourly timer. It began at 03:39:56 UTC and ended at
  04:01:56, twenty-two minutes, and sent all 3,279 requests to 207 endpoints at 56 providers; $2.89.
- The slot is not void, and every check that can be made of a pilot said ok, on the server and again on a copy
  of the files (`requests` 3,279 of 3,279 rebuilt, `reach` all 207 endpoints, `ids` 3,204 of 3,204, `protocol`
  ok). The operator copied the files off the server by hand, and the copy has the digest of the rows that the
  manifest states.
- The connection to the router took a median of 0.02 seconds to open and never more than 0.34 (the fifth trial,
  from the laptop: 0.15 and 0.97). No connection failed, no request was caught asleep and no reply fell silent
  for 90 seconds. 4 replies ran into the 300 seconds, at endpoints of 2 providers, none of them Wafer's.
- The router refused none of the 3,279 requests for the account's settings, and the 48 requests to the three
  endpoints that the first account had been refused were answered, as in the sixth trial.
- 74 requests were refused for rate, by 8 endpoints of 6 providers, none of them Wafer's, and set aside.
- Nothing in a slot records how busy the server was with its other programs. During this trial its one-minute
  load average, read by hand four times, lay between 0.00 and 0.64 on two processors, and the benchmark used
  under four minutes of processor time.
- Wafer's places on the ranked times lean on distance from the server as they did from the laptop: a tenth of a
  second added to its endpoints alone moves its top-quarter places on first answer from 11 to 2 and on total
  time from 8 to 2 (see how much of the standing is distance, below).

Earlier drafts of this file counted the trials with the rules of their day. Under version 4's rules the time to
the first token was ranked, and Wafer stood in the top quarter on it in 48 of 70 cases in the first trial, 50 of
70 in the second, 38 of 62 in the third and 33 of 47 in the fourth: its best measure in every trial. It is no
longer ranked.

**How much of the standing is distance.** Adding 0.05, 0.10, 0.15 or 0.20 seconds to Wafer's endpoints alone
moves its count of top-quarter places as follows; speed and cost barely move.

- First answer token: from 26 to 26, 20, 15 and 11 in the first trial; from 24 to 23, 17, 10 and 6 in the second;
  from 27 to 22, 19, 16 and 9 in the third; from 16 to 13, 8, 7 and 3 in the fourth; from 12 to 7, 2, 1 and 1 in
  the fifth; from 11 to 6, 2, 2 and 1 in the seventh, the first measured from the server (the sixth, a void slot,
  is not counted).
- Total time: from 26 to 24, 18, 14 and 11; from 22 to 18, 13, 10 and 6; from 26 to 19, 16, 15 and 9; from 15 to
  12, 9, 8 and 4; from 7 to 5, 0, 0 and 0; from 8 to 5, 2, 2 and 1 in the seventh.
- The last endpoint inside the top quarter of a table was behind the best one by 0.30, 0.22, 0.23, 0.27 and 0.22
  seconds on first answer and by 0.35, 0.24, 0.24, 0.30 and 0.24 seconds on total time (the median over the
  tables of each trial), and by 0.12, 0.09, 0.10, 0.12 and 0.11 seconds on the first token; in the seventh trial
  by 0.23, 0.23 and 0.08 seconds. Earlier drafts gave
  0.02 to 0.06 seconds more for the first four trials, counted with a reading of the quarter mark that was not
  written down; these are counted with the rule above for what the top quarter is.

So a place on these times says a good deal about where the measuring machine was.

### From version 4 to version 5

What the fourth review found that could favour the operator or hurt a class of provider, what changed, and what
was known about Wafer's own endpoints when it changed:

- **Time to the first token was ranked, from one place the operator chose.** It was Wafer's best measure in every
  trial (above), and adding a tenth of a second to Wafer's endpoints alone took away more than half of its
  top-quarter places on it. Now it is shown and never ranked, and the standing summary no longer counts it. This
  removes Wafer's best line.
- **Speed was the rate after the first piece,** which an endpoint that holds a reply back and then sends it in a
  burst scores high on. Now the ranked speed is every character over the whole request, and the rate after the
  first piece is shown beside it. On the trials' rows this moves Wafer's speed counts from 4 and 7 of 14 to 4 and
  10 in the third trial and from 1 and 7 to 2 and 7 in the second, and leaves the first and the fourth as they
  were. So it helps Wafer a little, and it was made knowing that; weighed by tokens Wafer stays low on it (6% to
  27%).
- **The long answer ranked the first token and not the first answer token.** In the fourth trial Wafer's seven
  ranked long answers stood in the top half on the first 5 times and on the second 2 times. Now the first answer
  token is ranked there as everywhere.
- **The token limits and the rule of nine good answers in ten together emptied tables,** and this file gave a
  wrong reason for keeping the limit. It said that raising it "would have helped Wafer, whose replies sat close
  to it". The rows say otherwise: a higher limit would have let 30 of the other providers' replies finish in the
  third trial and 49 in the fourth, and none of Wafer's, all of which had finished. Now the short chat may use
  8,000 tokens and the long answer 16,000. This helps the other providers' endpoints on the models that think
  long, and it was made knowing that.
- **The summary of where a provider stands was printed for the operator alone, gave every model the same weight,
  and led with the first token.** Read that way, being last on the model that carries most of the tokens showed
  as "top half in 60% of cases". Now every provider gets the same lines, each also weighed by the models' tokens,
  with the largest model by itself; first answer and total time come first. Weighed by tokens Wafer's share in
  the top half on total time in the fourth trial is 26%, not 60%.
- **Nothing showed what a variant costs.** Now right answers are pooled by variant label, per model, the ledger
  runs three times a slot with a new ledger each time, and the limits say which variants the operator runs.
- **The rules that turn rows into ranks were not frozen.** A threshold could have been moved after the rows were
  in. Now they are written into `protocol.json` with the fingerprint of the code that makes the tables, and the
  report says whether both still hold. A field no code read (`minimum_attempts`) is gone.
- **The report said too little about what was missing.** A due hour with no slot was called "never run" whatever
  the log said; the title said "so far" after the window had ended; a model of the protocol with no rows was not
  named; a line of a rows file that could not be read was skipped in silence. All four are said now.
- **The checks a reader is given let altered files through.** The fourth review built 24 forgeries that the two
  commands accepted, about half of which contradicted the saved files themselves: rows taken out, a manifest's
  counts or its reasons for being void rewritten, an outcome or a verdict changed in a row, router ids removed, a
  listing changed, a slot that started late, more endpoints in progress than the pool has workers, endpoints
  called "not reached" while workers were free, an hour taken out of the log with its folder, and a window cut
  short after the slots were in. Each of those now fails a check, and each check has a test that builds the
  forgery and fails without it: `requests` rebuilds the whole plan, and `counts`, `void`, `grades`, `protocol`,
  `listings`, `start` and `pool` are new, as is the `window:` line. The runner also refuses a frozen protocol
  whose window is not the one its release day gives, and so do the checks. What is still not seen (rows rewritten
  whole, by someone who also rewrites the log) is said under "Checking a result"; closing it needs the log
  published as it is made, which is a step outside this repository.
- **The report never asked the beacon and was titled "Results" all the same.** That the saved signatures are the
  beacon's own is what fixes which hours were due. Now the report asks with `--beacon`, for every slot and every
  line of the hours log, and counts a line with a signature the beacon never gave as no line; made without it, a
  report of results says in its title that the beacon was not asked.
- **Moving the schema-only item out of the ranked tables helps Wafer, and this file told it as a cost.** In the
  third trial the item sat inside structured output, Wafer's endpoints failed it on 8 of 14, and under the rule of
  nine in ten those 8 cases have no rank. Since version 4 the item has a table of its own that feeds no rank, so
  the same behaviour costs Wafer no ranked case: in the fourth trial its endpoints were right on 2 of 8 and
  ranked in every structured-output case. The change is the one the third review asked for. It takes Wafer's
  weakest item out of the ranked tables, and version 4's text ("Removing the test would have helped Wafer; it
  was kept" and "This costs Wafer the eight cases above") did not say so.
- **This file said things that were not so.** "The operator does not choose when the measuring starts" and "the
  window is not picked": the operator picks the release day, and with it both. "The code refuses any other first
  hour": only the freeze did; now the runner does too. "Tables are never in the order of any measure": two are
  sorted most right first. "Cannot get it right more often than chance": within a slot guesses are right or wrong
  together. "Every provider gets the same answer window": no window was ever stated, and the sentence is gone.
  "Each needs something the operator cannot supply by itself": more than one measuring place is something the
  operator can supply. All corrected above.

Not changed, and why:

- **One measuring place.** Three rented machines would do; the operator has not decided to pay for them.
- **One paying account, and the one used so far shuts endpoints out.** A second account is the operator's to open.
- **No outside witness, no outside review, no public record of the freeze.** Each needs a step outside this
  repository that has not been taken. Until they are, the limits above stand as written, and a reader should
  weigh the result accordingly. The release day of the first result has since been named in advance (December
  26, 2026; see the limits).
- **The grading of exact values.** A full stop after an exact value still makes it wrong. In the fourth trial
  that decided none of the 99 answers that came back whole and were graded wrong: 92 were schema-only values, 5
  were ledger values, 2 were structured output.
- **The order of the two share-only tables.** They stay sorted most right first. Wafer's endpoints stand low in
  one of them, and changing the order after seeing that would look like hiding it.

### From version 3 to version 4

What the third review found that could favour the operator, and what changed:

- **The operator decided which hours existed.** It could skip an hour, stop a slot, or run one twice and keep the
  better. Now the beacon draws the hours, every hour is logged, a slot's rows and manifest have digests, the
  router's clock is checked in every reply id, a second folder for an hour takes both out of the result, and no slot may be lost
  without the title saying so.
- **Nothing was frozen.** The first day, the number of models, the number of days and the spending limit were
  options on the command line, and moving the first day changed the list of models. Now the first hour follows
  from the release day, ten models and fourteen days are constants, and the limit must cover the most a slot can
  cost.
- **A slot was void when it ran past its hour, and one hanging endpoint could cause that.** In the first trial one
  endpoint held a model for 2,368 seconds. Now an endpoint has a time rule of its own, what it did not get to
  counts against it, and a slot ends inside its hour by construction.
- **Every refusal that named no provider was set aside.** That shielded an endpoint in trouble: a 429 or a 503
  from a pinned request is about that endpoint. Now it counts against the endpoint unless the listing already
  showed the endpoint as not available. In the trials Wafer's endpoints had no such refusals; this was not known
  to help or hurt them.
- **A structured-output item could not be answered from the message.** One of the two schemas named its allowed
  categories only in the schema. Endpoints that hold a reply to a schema without showing the model the schema got
  it wrong more often than not: 144 of 332 answers were wrong in the third trial, and 8 of Wafer's 14. That is a
  real difference between endpoints, but it was hidden inside an item that claimed to test something else. Now
  the item states its categories in the message, and a separate item (schema only) tests exactly whether the
  model is shown the schema, under its own name and in a table that feeds no rank. That move helps Wafer; see
  version 5's account of it above.
- **Requests were the unit.** Intervals came from resampling requests of one hour, which share that hour's load,
  and a share printed beside six requests carried an interval. Now the slot is the unit, and nothing is ranked or
  given an interval on fewer than eight slots.
- **An endpoint could rank well while failing often.** Failures only counted once half the attempts failed, so 15
  good answers of 28 at 0.50 seconds ranked above 28 of 28 at 0.55. Now a rank needs nine good answers in ten.
  Scored again under this rule, the third trial's rows leave Wafer the eight cases above without a rank.
- **A cell with no value still got a rank and a "level with first" mark.** Now it gets neither.
- **The report did not say who ran it or what was missing.** The operator's name was empty, a partial result was
  not called partial, and slots measured by different code were pooled. All fixed; the report now opens with the
  operator's standing.
- **The short chat mostly measured how long an endpoint thinks.** One reply in ten ended at the 4,000-token limit.
  Version 4 left the limit unchanged, and the reason this file gave for that was wrong (see version 5 above).
  The limit hits got their own column, the chat is sent three times, and generation speed is also measured on
  the long answer.
- **Nothing told variants apart, and nothing was long.** Added: the ledger, graded exactly, and the long answer.
  The long answer's floor is the same share of the length asked for as the short chat's. A higher floor (600
  words) was tried on paper first: scaled from the third trial it would have failed 20 of the 328 chat replies and
  none of Wafer's 14, so it was not used.
- **A second tool call beside the right one failed the reply, though the cases invite one.** Now only a second
  call to the same tool, or a call to a tool that was not offered, is wrong; other calls are counted apart.
- **The stream reader could be gamed or fooled:** an empty piece counted as a first token, a second usage
  statement replaced the first (charge included), and the same thinking under two names was counted twice. All
  fixed, each with a test.
- **Three cost cells differed in the last digit between Python versions.** Fixed.
- **Nothing vouched for a slot's manifest, and nothing held the endpoints not reached to the drawn order.** Both
  are checks now (see Checking a result). An hour whose draw could not be fetched was reported as a line with a
  wrong salt; it is now named for what it is, and the beacon is asked what the hour drew.
- **Requests and the order of endpoints were drawn with parts of Python's generator that Python does not promise
  to keep.** A later Python could have built other requests from the same salt, and a saved slot could then no
  longer be checked. Found while the fourth version was being finished, not by a review. Every draw now uses the
  one function that is promised to stay the same.
- **The turns of the long session were sent without a pause,** which gave an endpoint's cache no time to be
  written. Now two seconds pass between turns, the same for every endpoint. Whether this helps Wafer was not
  known when it was set.
- **This file said things that were not so:** two trials where three had run, "can be recomputed" where the rows
  were not in the repository, "nearly every endpoint gets them right" where one item was wrong 43% of the time.
  Rewritten.

Not changed in version 4: one vantage point, one paying account, no outside witness and no outside review. Each
is in the limits.

### From version 2 to version 3

- **A rank among "the same variant label" was given to groups of one or two.** In the trial rows that would have
  put Wafer's endpoints first within their label on three models. Now a label needs three providers before it
  gets a rank, and an endpoint with no label gets none.
- **Tool and schema text was the same in every slot, and sat before the unique reference.** A cache could have
  answered part of a first request, and a provider could have prepared for the cases. Now every case is made
  from the salt and the reference is in the tool and schema text too.
- **Only one of the tool cases and one of the schemas ran in a slot.** Now every slot runs all of them.
- **The short chat was not graded and was too short to time the quickest endpoints.** Now it asks for about 400
  words and is right only at 160 or more, without control markup.
- **A reply the code could not read voided the whole slot** as a failure of the measuring side. One endpoint
  could have voided a slot it was doing badly in. Now it is that endpoint's failed attempt.
- **Only one named account reason set a request aside.** Now any reason that is the account's own setting does,
  alone or beside others.
- **A killed run looked finished** if it had not been able to write that it failed. Now the manifest says "not
  finished" from before the first request until the end, and the report checks the manifest itself.
- **A slot could start late in its hour, or be started by hand when convenient, and its spending limit was typed
  on the day.** Now it starts within 120 seconds or not at all, and the limit is the protocol's.
- **An unreported charge did not count towards the spending limit.** Now it counts at the listed price.
- **A cost worked out from the listed price was ranked like a charge.** Now it is marked and not ranked.
- **A later turn was called cached even when the first turn had been refused.** Now it is not.
- **White space counted as a first token,** and thinking sent under a third field name was missed. Both fixed.
- **The fingerprint covered the analysis code,** so correcting a table changed the "code that measured". Now the
  measuring code and the analysis code have separate fingerprints, and this file has one too.
- **The report trusted what a manifest said about itself.** Fixed.
- **The ranking window was whatever file was given.** Now it follows from a rule.
- **The list of models left out was cut at forty.** Now all are listed.
- **Generation speed needed a quarter of a second of text.** Now a tenth, so that fewer quick replies go untimed;
  this was changed knowing that Wafer's endpoints stood in the lower half on this measure in both trials.

### From version 1 to version 2

- **Requests could be computed in advance.** They were built from the slot's name alone. Now they need the
  beacon's salt.
- **The opening line did not include the model.** One endpoint serving two models could have reused its own
  cache. Now it does.
- **Structured output was sent where the router lists only a looser feature.** Now only where structured output
  is listed by that name.
- **Graders accepted replies that were not right:** a longer code containing the right one, several codes, a
  value that only contained the expected one, any invoice amounts, any text in a summary. Now each is exact.
- **A reply cut off before its end counted as answered.** Now it is a failure.
- **A wrong answer still counted for time and cost.** Now it is a failure for both.
- **Time to first token is now ranked beside time to first answer token.** Version 1 ranked only the second.
  Wafer's endpoints stand better on the first than on the second, and this change was made knowing that. Both
  columns are in every table so that a reader can use either.
- **Speed was characters per second from sending to the last token,** which mixes in the wait for the first
  token. Now it is the generation rate after the first piece, where it can be timed. When it was chosen, tables
  published by a third party had already shown Wafer's endpoints in the lower half on generation rate, and the
  trials' own rows, counted afterwards, show the same (above).
- **A charge that was not reported counted as nothing.** Now it is unknown and the cost is not ranked.
- **An endpoint could be marked level with a first place that had mostly failed.** Now that is said instead.
- **Equal values were ranked in tag order.** Now they share a rank.
- **A slot that died looked like a finished one, and the measuring side's own failures counted against
  endpoints.** Now such a slot is void and listed.
- **After a rate-limit answer the endpoint's remaining requests were sent at once.** Now they wait.
- **The model list missed suffixed ranking rows and ignored what the ranking cannot show.** With both fixed the
  list went from ten models to twelve; two models that had been left out came in.
- **Thinking text was not stored, and error texts held the paying account's identifier.** Now the first is
  stored and the second is removed.
