"""Reads one streamed reply into the events a caller would have seen, and names how the attempt ended.

Times are seconds since the request was sent, on the client's monotonic clock. Token counts and the charge are kept
exactly as the router reports them; a count that was not reported stays unknown and is never estimated.
"""
import json
import re

FINISHED = ("stop", "tool_calls")
THINKING = ("reasoning", "reasoning_content", "reasoning_details")  # the names one piece's thinking can come under
# What shows nothing on a screen: white space, control characters, the soft hyphen, zero-width spaces and joiners,
# direction marks, the byte-order mark, variation selectors, tag characters, blank fillers and half surrogates. The
# list is written out so that it is the same on every version of Python.
UNSEEN = ("\\s\\x00-\\x1f\\x7f-\\x9f\\xad\\u034f\\u061c\\u115f\\u1160\\u17b4\\u17b5\\u180b-\\u180f\\u200b-\\u200f\\u202a-\\u202e\\u2060-\\u206f"
          "\\u2800\\u3164\\ufe00-\\ufe0f\\ufeff\\uffa0\\ufff0-\\ufffb\\ud800-\\udfff\\U0001d173-\\U0001d17a\\U000e0000-\\U000e0fff")
SEEN = re.compile("[^%s]" % UNSEEN)


def _text(value):
    """Content as text, whether it came as a string or as a list of text parts."""
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        return "".join(p.get("text") or "" for p in value if isinstance(p, dict) and isinstance(p.get("text"), str))
    return ""


def _shows(value):
    """Whether a piece of text carries anything a reader would see."""
    return isinstance(value, str) and SEEN.search(value) is not None


def _parses(text):
    try:
        json.loads(text)
    except (ValueError, RecursionError):
        return False
    return True


def _number(value):
    """A count or a charge as reported, when it is a plain number that a count or a charge can be; anything else (text,
    a truth value, a negative, infinity, not-a-number) stays unknown."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value < float("inf"):
        return None
    return value


def consume(lines):
    """`lines` is an iterable of (seconds since send, text line). Returns the reply's events and content. A line that
    cannot be read is recorded as a stream error and never raises: one endpoint's malformed line must not lose a slot.
    A piece that shows nothing is not a token: the first token is the first piece of text with a character a reader
    would see, or the first tool-call piece with such a name or such arguments. `reply_form` says what the reply was:
    "stream" when it had an event line; "json" when it had none and was one JSON object; "other" when it was neither;
    None when no line came. Only a stream is read for an answer."""
    m = {"first_byte": None, "first_token": None, "first_reasoning": None, "first_answer": None, "first_tool": None,
         "last_token": None, "closed": None, "chunks": 0, "chars": 0, "first_chars": 0, "text": "", "reasoning": "", "reasoning_chars": 0,
         "tool": None, "tools": [], "finish": None,
         "usage": {"prompt": None, "cached": None, "completion": None, "reasoning": None}, "charged_usd": None, "byok": None,
         "usage_objects": 0, "usage_lowered": [], "stream_error": None, "served_by": None, "served_tier": None, "generation_id": None,
         "times": [], "sizes": [], "reply_form": None}
    calls, state, stray = {}, {"id": None, "bare": -1, "events": 0}, []

    def mark(key, t):
        if m[key] is None:
            m[key] = t

    def call_for(tc, fn):
        """The call a piece belongs to: by its index when it has one. Without an index, a piece with an id belongs to
        the call of that id. One with no id goes on with the call before it, unless it names a tool and that call is
        whole (it has another name, or the same name and arguments that parse): then it starts a new call."""
        index = tc.get("index")
        if isinstance(index, int) and not isinstance(index, bool):
            key = ("index", index)
        else:
            last = calls.get(("bare", state["bare"]))
            if last is None:
                fresh = True
            elif tc.get("id"):
                fresh = tc["id"] != state["id"]
            else:
                fresh = bool(fn.get("name") and last["name"] and last["arguments"]) and (fn["name"] != last["name"] or _parses(last["arguments"]))
            if fresh:
                state["bare"] += 1
            state["id"] = tc.get("id") or state["id"]
            key = ("bare", state["bare"])
        return calls.setdefault(key, {"name": None, "arguments": ""})

    def keep(holder, key, value):
        """One reported count or charge takes its place: it fills what was unknown and replaces a smaller number. A
        smaller number that comes later changes nothing, and the field is noted in `usage_lowered`."""
        if value is None:
            return
        if holder[key] is not None and value < holder[key]:
            m["usage_lowered"] = sorted(set(m["usage_lowered"]) | {key})
        else:
            holder[key] = value

    def facts(ev):
        """What one object says about the reply as a whole: the router's id for it, who served it, an error, the counts
        and the charge. A reply reported once as run on a provider key of the paying account's own stays so."""
        if isinstance(ev.get("id"), str) and m["generation_id"] is None:
            m["generation_id"] = ev["id"][:120]
        if ev.get("provider") and m["served_by"] is None:
            m["served_by"] = str(ev["provider"])
        if ev.get("service_tier") and m["served_tier"] is None:
            m["served_tier"] = str(ev["service_tier"])
        if isinstance(ev.get("error"), dict):
            m["stream_error"] = {"code": ev["error"].get("code"), "message": str(ev["error"].get("message"))[:300]}
        u = ev.get("usage")
        if isinstance(u, dict):
            pd, cd = u.get("prompt_tokens_details") or {}, u.get("completion_tokens_details") or {}
            m["usage_objects"] += 1
            keep(m["usage"], "prompt", _number(u.get("prompt_tokens")))
            keep(m["usage"], "cached", _number(pd.get("cached_tokens")) if isinstance(pd, dict) else None)
            keep(m["usage"], "completion", _number(u.get("completion_tokens")))
            keep(m["usage"], "reasoning", _number(cd.get("reasoning_tokens")) if isinstance(cd, dict) else None)
            keep(m, "charged_usd", _number(u.get("cost")))
            if isinstance(u.get("is_byok"), bool):
                m["byok"] = u["is_byok"] or bool(m["byok"])

    def event(t, ev):
        facts(ev)
        for ch in ev.get("choices") or []:
            d = ch.get("delta") or {}
            if ch.get("finish_reason"):
                m["finish"] = ch["finish_reason"]
            semantic, solid, size = False, False, 0
            # some endpoints send one piece's thinking under two or three names, whole or trimmed: it is one text,
            # counted once, and the longest of them is read (the first, where they are as long as each other)
            thought = max((_text(d.get(name)) for name in THINKING), key=len)
            if thought:
                semantic, solid = True, _shows(thought)
                m["reasoning"] += thought
                m["reasoning_chars"] += len(thought)
                size += len(thought)
                if solid:
                    mark("first_reasoning", t)
            said = _text(d.get("content"))
            if said:
                semantic = True
                m["text"] += said
                size += len(said)
                if _shows(said):
                    solid = True
                    mark("first_answer", t)
            for tc in d.get("tool_calls") or []:
                fn = tc.get("function") or {}
                call = call_for(tc, fn)
                semantic = True
                call["name"] = call["name"] or fn.get("name")
                piece = fn.get("arguments")
                piece = piece if isinstance(piece, str) else ("" if piece is None else json.dumps(piece))
                call["arguments"] += piece
                size += len(piece)
                if _shows(fn.get("name")) or _shows(piece):
                    solid = True
                    mark("first_tool", t)
                    mark("first_answer", t)
            if semantic:
                m["chars"] += size
                m["chunks"] += 1
                m["times"].append(t)
                m["sizes"].append(size)
                m["last_token"] = t
                if solid and m["first_token"] is None:
                    m["first_token"], m["first_chars"] = t, m["chars"]

    def whole(text):
        """A reply that had no event line, read as what it is. One JSON object is a whole reply where a stream was
        asked for: what it was charged, who served it and an error it reports are kept; its message is not read as an
        answer, since nothing was streamed and nothing can be timed."""
        try:
            ev = json.loads(text)
        except (ValueError, RecursionError):
            return "other"
        if not isinstance(ev, dict):
            return "other"
        facts(ev)
        return "json"

    for t, line in lines:
        if m["first_byte"] is None and line.startswith("\ufeff"):
            line = line[1:]  # the event-stream format passes over a byte-order mark that opens the reply
        if not line.strip():
            continue
        mark("first_byte", t)
        if not line.startswith("data:"):
            if not line.startswith(":"):  # a line that opens with a colon is a keep-alive comment
                stray.append(line)
            continue
        state["events"] += 1
        data = line[5:].strip()
        if data == "[DONE]":
            m["closed"] = t
            continue
        try:
            ev = json.loads(data)
            if not isinstance(ev, dict):
                raise TypeError("the event is not an object")
            event(t, ev)
        except (TypeError, AttributeError, KeyError, ValueError, RecursionError) as e:
            m["stream_error"] = m["stream_error"] or {"code": "unreadable", "message": ("%s: %s" % (type(e).__name__, e))[:300]}
    if state["events"]:
        m["reply_form"] = "stream"
    elif stray:
        m["reply_form"] = whole("\n".join(stray))
    m["tools"] = [calls[key] for key in sorted(calls, key=lambda k: (k[0] != "index", k[1]))]
    m["tool"] = m["tools"][0] if m["tools"] else None
    return m


def outcome(status, failure, reply):
    """Exactly one name for how an attempt ended. `failure` is the client's own reason when the request did not finish
    ("timeout", "connect", ...); `reply` is what `consume` returned, or None when no stream was read."""
    if failure == "timeout":
        return "timeout"
    if failure == "connect":
        return "client_failure"  # the router could not be reached at all: that is the measuring side, not an endpoint
    if failure:
        return "transport_error"
    if status in (401, 402, 403):
        return "account_refused"  # the router refused our key or our balance
    if status == 429:
        return "rate_limited"
    if status is not None and status >= 500:
        return "server_error"
    if status is not None and status >= 400:
        return "rejected"
    if reply is None:
        return "transport_error"
    if reply.get("stream_error"):
        return "stream_error"
    if reply.get("first_answer") is None:
        if reply.get("finish") == "length":
            return "no_answer_length"
        return "thinking_only" if _shows(reply.get("reasoning")) else "empty"  # it thought and then gave no answer
    if reply.get("finish") not in FINISHED:
        return "cut_off"  # the reply stopped without ending: out of tokens, filtered, or the stream just ended
    return "answered"
