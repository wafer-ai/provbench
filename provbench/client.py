"""Sends one request and returns what came back as timed lines. Standard library only.

Every request opens its own connection and closes it, so no endpoint gets a warm connection another did not. The clock
starts before the connection is opened: name lookup, connecting and the TLS handshake are part of what a caller waits
for. Only the headers any client must send are sent. The key is used for the one header and appears nowhere else.
A request ends by its deadline whatever the other side does once the connection is open: the connection is shut then.
"""
import http.client
import json
import socket
import ssl
import threading
import time
from urllib.parse import urlsplit

CONNECT = 15.0
IDLE = 90.0
DEADLINE = 300.0
REFUSAL_BYTES = 65536   # how much of the start of a refusal's text is kept
REFUSAL_TAIL = 8192     # and how much of its end: the router names the provider after the provider's own text
AGENT = "provbench/1"


def _watch(conn, seconds):
    """Starts a timer that shuts the connection `seconds` from now, whatever it is doing: this is the deadline. The
    limit set on the socket bounds each wait for bytes and no more, so a reply that sends a byte now and then, inside
    its headers or inside one line, would keep a request going for as long as it liked. Returns the timer, to cancel
    when the request is over, and a list that is empty until the timer has fired."""
    fired = []

    def shut():
        fired.append(True)
        sock = conn.sock
        if sock is not None:
            try:
                socket.socket.shutdown(sock, socket.SHUT_RDWR)
            except OSError:
                pass

    timer = threading.Timer(seconds, shut)
    timer.name, timer.daemon = "deadline", True
    timer.start()
    return timer, fired


def _refusal(resp):
    """Reads a refusal's text to its end, under the same two limits as a stream. Returns the text and whether the
    idle limit cut it. Of a text longer than REFUSAL_BYTES and REFUSAL_TAIL side by side, the start and the end are
    kept, with a line between them that says how many bytes were left out. A connection that breaks, or that the
    deadline shuts, ends the text where it broke."""
    head, tail, total, cut = b"", b"", 0, False
    try:
        while True:
            piece = resp.read1(65536)
            if not piece:
                break
            total += len(piece)
            room = REFUSAL_BYTES - len(head)
            head, tail = head + piece[:room], (tail + piece[room:])[-REFUSAL_TAIL:]
    except socket.timeout:
        cut = True
    except (OSError, http.client.HTTPException):
        pass
    left_out = total - len(head) - len(tail)
    marker = b"\n[%d bytes left out]\n" % left_out if left_out else b""
    return (head + marker + tail).decode("utf-8", "replace"), cut


def send(url, key, body, connect=CONNECT, idle=IDLE, deadline=DEADLINE):
    """POSTs `body` as JSON and reads the reply line by line. Returns the HTTP status (None if no reply began), why
    the request did not finish if it did not ("connect", "timeout" or "transport"), the (seconds since send, line)
    pairs read, how long the reply took to begin, and for a refusal its text. `idle` is the longest silence allowed
    once the connection is open, `deadline` the longest request; both hold for a refusal's text as for a stream.
    Reading stops at the stream's closing line."""
    parts = urlsplit(url)
    path = parts.path + ("?" + parts.query if parts.query else "")
    payload = json.dumps(body).encode()
    out = {"status": None, "failure": None, "lines": [], "connected": None, "responded": None, "error_body": None, "retry_after": None}
    make = http.client.HTTPSConnection if parts.scheme == "https" else http.client.HTTPConnection
    kwargs = {"timeout": connect}
    if parts.scheme == "https":
        kwargs["context"] = ssl.create_default_context()
    conn = make(parts.hostname, parts.port, **kwargs)
    resp = None
    timer, fired = _watch(conn, deadline)
    started = time.monotonic()
    try:
        try:
            conn.connect()
        except (OSError, ssl.SSLError):
            out["failure"] = "connect"
            return out
        if fired:
            out["failure"] = "connect"  # opening the connection took the request's whole time: nothing is sent after the deadline
            return out
        out["connected"] = time.monotonic() - started
        conn.sock.settimeout(idle)
        try:
            conn.putrequest("POST", path, skip_accept_encoding=True)
            for name, value in (("Accept-Encoding", "identity"), ("Content-Length", str(len(payload))), ("Content-Type", "application/json"),
                                ("Authorization", "Bearer " + key), ("Connection", "close"), ("User-Agent", AGENT), ("Accept", "text/event-stream")):
                conn.putheader(name, value)
            conn.endheaders(payload)
            resp = conn.getresponse()
        except socket.timeout:
            out["failure"] = "timeout"
            return out
        except (OSError, http.client.HTTPException):
            out["failure"] = "timeout" if fired else "transport"
            return out
        if fired:
            out["failure"] = "timeout"  # the deadline came while the reply's headers were arriving: no reply began
            return out
        out["status"], out["responded"] = resp.status, time.monotonic() - started
        out["retry_after"] = resp.getheader("Retry-After")
        if resp.status != 200:
            out["error_body"], cut = _refusal(resp)
            out["failure"] = "timeout" if cut or fired else None
            return out
        while True:
            try:
                line = resp.readline()
            except socket.timeout:
                out["failure"] = "timeout"
                return out
            except (OSError, http.client.HTTPException):
                out["failure"] = "timeout" if fired else "transport"
                return out
            if fired:
                out["failure"] = "timeout"  # the deadline came: what was read after it, or is half a line, is no line
                return out
            if not line:
                return out
            text = line.decode("utf-8", "replace").rstrip("\r\n")
            out["lines"].append((time.monotonic() - started, text))
            if text.startswith("data:") and text[5:].strip() == "[DONE]":
                return out  # the reply is whole: a server that then holds the connection open has not timed out
    finally:
        timer.cancel()
        if resp is not None:
            resp.close()
        conn.close()
