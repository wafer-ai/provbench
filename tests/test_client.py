import http.client
import json
import socket
import ssl
import threading
import time
import unittest
from unittest import mock
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from provbench import client

SEEN = []


def refusal(size):
    """A 502 in the router's form, `size` bytes long: the provider's own text first and the provider's name after it."""
    shell = json.dumps({"error": {"message": "", "code": 502, "metadata": {"provider_name": "Beta"}}})
    return json.dumps({"error": {"message": "x" * (size - len(shell)), "code": 502, "metadata": {"provider_name": "Beta"}}}).encode()


SIZED = {"refuse-huge": refusal(200000), "refuse-edge": refusal(client.REFUSAL_BYTES + getattr(client, "REFUSAL_TAIL", 0)),
         "refuse-between": refusal(70000)}


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        SEEN.append({"path": self.path, "headers": dict(self.headers), "body": json.loads(body or b"{}")})
        mode = self.path.strip("/")
        if mode == "refuse-long":
            payload = json.dumps({"error": {"code": 404, "message": "x" * 20000, "metadata": {"ineligibility_reasons": [
                {"reason": "paid-model-training-violation-by-account"}]}}}).encode()
            self.send_response(404)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
            return
        if mode == "refuse":
            payload = json.dumps({"error": {"code": 429, "message": "slow down", "metadata": {"provider_name": "X"}}}).encode()
            self.send_response(429)
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Retry-After", "7")
            self.end_headers()
            self.wfile.write(payload)
            return
        if mode in SIZED:
            self.send_response(502)
            self.send_header("Content-Length", str(len(SIZED[mode])))
            self.end_headers()
            self.wfile.write(SIZED[mode])
            return
        if mode in ("refuse-drip", "refuse-stall"):
            self.send_response(503)
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            try:
                self.wfile.write(b"6\r\n<html>\r\n")
                self.wfile.flush()
                for _ in range(40 if mode == "refuse-drip" else 1):
                    time.sleep(0.05 if mode == "refuse-drip" else 1.5)
                    self.wfile.write(b"1\r\n.\r\n")
                    self.wfile.flush()
                self.wfile.write(b"0\r\n\r\n")
            except (BrokenPipeError, ConnectionResetError):
                pass
            return
        if mode == "slow-head":                      # the reply's first line, then one byte of a header every 50 ms for 3 s
            try:
                self.wfile.write(b"HTTP/1.1 200 OK\r\nX-Pad: ")
                for _ in range(60):
                    self.wfile.flush()
                    time.sleep(0.05)
                    self.wfile.write(b"a")
                self.wfile.write(b"\r\nContent-Length: 0\r\n\r\n")
            except (BrokenPipeError, ConnectionResetError):
                pass
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Transfer-Encoding", "chunked")
        if "closing" in mode:
            self.send_header("Connection", "close")
        self.end_headers()

        def chunk(text):
            data = text.encode()
            self.wfile.write(b"%x\r\n%s\r\n" % (len(data), data))
            self.wfile.flush()

        try:
            chunk(": keep-alive\n\n")
            time.sleep(0.05)
            chunk('data: {"choices":[{"delta":{"content":"Hel"}}]}\n\n')
            if "stall" in mode:
                time.sleep(1.5)
            if "trickle" in mode:                    # one byte of a line every 50 ms for 3 s, and the line's end only then
                chunk('data: {"choices":[{"delta":{"content":"')
                for _ in range(60):
                    time.sleep(0.05)
                    chunk(".")
                chunk('"}}]}\n\n')
            if "dribble" in mode:
                for _ in range(40):
                    time.sleep(0.05)
                    chunk('data: {"choices":[{"delta":{"content":"."}}]}\n\n')
            time.sleep(0.05)
            chunk('data: {"choices":[{"delta":{"content":"lo"}}]}\n\ndata: [DONE]\n\n')
            if "linger" in mode:
                time.sleep(1.2)
            self.wfile.write(b"0\r\n\r\n")
        except (BrokenPipeError, ConnectionResetError):
            pass


class Client(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)    # a thread per request: a server still busy with one test's request does not delay the next
        cls.base = "http://127.0.0.1:%d" % cls.server.server_address[1]
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def test_a_stream_comes_back_as_timed_lines_with_the_clock_started_before_connecting(self):
        got = client.send(self.base + "/ok", "sk-secret", {"model": "a/m"})
        self.assertEqual((got["status"], got["failure"]), (200, None))
        texts = [line for _, line in got["lines"] if line.strip()]
        self.assertEqual(texts[0], ": keep-alive")
        self.assertEqual(texts[-1], "data: [DONE]")
        times = [t for t, _ in got["lines"]]
        self.assertEqual(times, sorted(times))
        self.assertGreater(times[0], 0)
        self.assertGreater(times[-1] - times[0], 0.08)
        self.assertGreaterEqual(got["connected"], 0)
        self.assertLessEqual(got["connected"], times[0])

    def test_a_server_that_says_it_will_close_the_connection_is_read_like_any_other(self):
        got = client.send(self.base + "/closing", "sk-secret", {"model": "a/m"})
        self.assertEqual((got["status"], got["failure"]), (200, None))
        self.assertEqual([line for _, line in got["lines"] if line.strip()][-1], "data: [DONE]")

    def test_silence_and_the_deadline_are_still_enforced_when_the_server_said_it_will_close(self):
        got = client.send(self.base + "/closing-stall", "sk-secret", {"model": "a/m"}, idle=0.4)
        self.assertEqual((got["status"], got["failure"]), (200, "timeout"))
        started = time.monotonic()
        got = client.send(self.base + "/closing-dribble", "sk-secret", {"model": "a/m"}, deadline=0.6)
        self.assertEqual(got["failure"], "timeout")
        self.assertLess(time.monotonic() - started, 1.5)

    def test_every_request_opens_its_own_connection_and_carries_no_extra_headers(self):
        SEEN.clear()
        client.send(self.base + "/ok", "sk-secret", {"model": "a/m"})
        client.send(self.base + "/ok", "sk-secret", {"model": "a/m"})
        self.assertEqual(len(SEEN), 2)
        for seen in SEEN:
            names = {k.lower() for k in seen["headers"]}
            self.assertEqual(names, {"host", "accept-encoding", "content-length", "content-type", "authorization", "connection", "user-agent", "accept"})
            self.assertEqual(seen["headers"]["Connection"], "close")
            self.assertEqual(seen["headers"]["Authorization"], "Bearer sk-secret")
            self.assertEqual(seen["headers"]["Accept-Encoding"], "identity")

    def test_the_key_is_never_in_what_comes_back(self):
        for path in ("/ok", "/refuse"):
            self.assertNotIn("sk-secret", json.dumps(client.send(self.base + path, "sk-secret", {"model": "a/m"})))

    def test_a_refusal_comes_back_with_its_status_its_text_and_its_retry_hint(self):
        got = client.send(self.base + "/refuse", "sk-secret", {"model": "a/m"})
        self.assertEqual((got["status"], got["failure"], got["lines"]), (429, None, []))
        self.assertIn("slow down", got["error_body"])
        self.assertEqual(got["retry_after"], "7")

    def test_a_long_refusal_comes_back_whole_so_its_reason_can_be_read(self):
        got = client.send(self.base + "/refuse-long", "sk-secret", {"model": "a/m"})
        self.assertEqual(got["status"], 404)
        self.assertEqual(json.loads(got["error_body"])["error"]["metadata"]["ineligibility_reasons"][0]["reason"],
                         "paid-model-training-violation-by-account")

    def test_a_stream_that_goes_silent_is_a_timeout_and_keeps_what_arrived(self):
        got = client.send(self.base + "/stall", "sk-secret", {"model": "a/m"}, idle=0.4)
        self.assertEqual((got["status"], got["failure"]), (200, "timeout"))
        self.assertTrue(any("Hel" in line for _, line in got["lines"]))
        self.assertFalse(any("[DONE]" in line for _, line in got["lines"]))

    def test_a_stream_that_never_ends_is_cut_at_the_deadline(self):
        started = time.monotonic()
        got = client.send(self.base + "/dribble", "sk-secret", {"model": "a/m"}, deadline=0.6)
        self.assertEqual(got["failure"], "timeout")
        self.assertLess(time.monotonic() - started, 1.5)

    def test_a_host_that_cannot_be_reached_is_a_connect_failure(self):
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        s.close()
        got = client.send("http://127.0.0.1:%d/ok" % port, "sk-secret", {"model": "a/m"})
        self.assertEqual((got["status"], got["failure"], got["lines"]), (None, "connect", []))

    def test_a_reply_is_whole_at_its_closing_line_even_when_the_server_then_holds_the_connection_open(self):
        got = client.send(self.base + "/linger", "sk-secret", {"model": "m"}, idle=0.4, deadline=5)
        self.assertEqual((got["status"], got["failure"]), (200, None))
        self.assertEqual(got["lines"][-1][1], "data: [DONE]")

    def test_how_long_the_reply_took_to_begin_is_kept_for_a_refusal_as_for_a_stream(self):
        for path in ("/refuse", "/ok"):
            got = client.send(self.base + path, "sk-secret", {"model": "m"})
            self.assertIsInstance(got["responded"], float, path)
            self.assertGreaterEqual(got["responded"], got["connected"], path)
        self.assertIsNone(client.send("http://127.0.0.1:1/x", "sk-secret", {"model": "m"}, connect=1)["responded"])

    def test_a_refusal_longer_than_what_is_kept_comes_back_as_its_start_and_its_end_with_the_cut_marked(self):
        """The router names the provider after the provider's own text. Before, only the first 65,536 bytes were read,
        so a long refusal lost the name of whose it was."""
        got = client.send(self.base + "/refuse-huge", "sk-secret", {"model": "a/m"})
        whole = SIZED["refuse-huge"].decode()
        self.assertEqual((got["status"], got["failure"]), (502, None))
        self.assertIn('"provider_name": "Beta"', got["error_body"])
        self.assertEqual((client.REFUSAL_BYTES, client.REFUSAL_TAIL), (65536, 8192))
        self.assertEqual(got["error_body"], whole[:65536] + "\n[%d bytes left out]\n" % (200000 - 65536 - 8192) + whole[-8192:])

    def test_a_refusal_that_fits_in_what_is_kept_comes_back_whole_and_unmarked(self):
        for mode in ("refuse-between", "refuse-edge"):
            got = client.send(self.base + "/" + mode, "sk-secret", {"model": "a/m"})
            self.assertEqual(got["error_body"], SIZED[mode].decode(), mode)
            self.assertEqual(json.loads(got["error_body"])["error"]["metadata"]["provider_name"], "Beta", mode)
        self.assertEqual(len(SIZED["refuse-edge"]), 65536 + 8192)

    def test_a_refusal_whose_text_never_ends_is_cut_at_the_deadline_and_keeps_what_arrived(self):
        """Before, the limits were not applied while a refusal's text was read: this one took the server's two seconds."""
        started = time.monotonic()
        got = client.send(self.base + "/refuse-drip", "sk-secret", {"model": "a/m"}, deadline=0.6)
        self.assertLess(time.monotonic() - started, 1.5)
        self.assertEqual((got["status"], got["failure"]), (503, "timeout"))
        self.assertEqual(got["error_body"][:6], "<html>")

    def test_a_refusal_whose_text_goes_silent_is_a_timeout_and_keeps_what_arrived(self):
        """Before, a refusal that went silent halfway came back with no text at all and as if it had ended."""
        got = client.send(self.base + "/refuse-stall", "sk-secret", {"model": "a/m"}, idle=0.4)
        self.assertEqual((got["status"], got["failure"], got["error_body"]), (503, "timeout", "<html>"))

    def test_the_deadline_cuts_a_silence_that_the_idle_limit_alone_would_have_waited_out(self):
        """The server is silent for 1.5 s. The idle limit of 5 s allows that; the deadline of 0.6 s does not, and it is
        applied to the wait for the next line, not only between lines."""
        started = time.monotonic()
        got = client.send(self.base + "/stall", "sk-secret", {"model": "a/m"}, idle=5, deadline=0.6)
        self.assertLess(time.monotonic() - started, 1.2)
        self.assertEqual((got["status"], got["failure"]), (200, "timeout"))

    def test_a_line_that_arrives_a_byte_at_a_time_does_not_keep_a_request_going_past_the_deadline(self):
        """The limits on the socket bound each wait for bytes, and the deadline was looked at between two lines only:
        a reply sending one byte of a line now and then kept the request going for as long as it liked (here 3 s
        against a deadline of 0.6 s). The slot's arithmetic counts on a request ending by its deadline."""
        began = time.monotonic()
        got = client.send(self.base + "/trickle", "k", {}, connect=2, idle=0.4, deadline=0.6)
        took = time.monotonic() - began
        self.assertEqual((got["status"], got["failure"]), (200, "timeout"))
        self.assertLess(took, 1.2)
        self.assertEqual([text for _, text in got["lines"] if text], [": keep-alive", 'data: {"choices":[{"delta":{"content":"Hel"}}]}'])  # no half line

    def test_a_reply_whose_headers_arrive_a_byte_at_a_time_does_not_keep_a_request_going_past_the_deadline(self):
        began = time.monotonic()
        got = client.send(self.base + "/slow-head", "k", {}, connect=2, idle=0.4, deadline=0.6)
        took = time.monotonic() - began
        self.assertEqual((got["status"], got["failure"], got["lines"]), (None, "timeout", []))
        self.assertLess(took, 1.2)

    def test_a_request_that_ends_in_time_is_not_touched_by_the_deadline_that_passes_after_it(self):
        got = client.send(self.base + "/", "k", {}, connect=2, idle=0.4, deadline=0.3)
        self.assertEqual((got["status"], got["failure"]), (200, None))
        again = client.send(self.base + "/", "k", {}, connect=2, idle=0.4, deadline=5)
        time.sleep(0.4)                                   # the first request's deadline has passed: nothing of the second was cut
        self.assertEqual((again["status"], again["failure"], len(again["lines"])), (200, None, len(got["lines"])))
        self.assertEqual([t.name for t in threading.enumerate() if t.name.startswith("deadline")], [])   # and no timer is left running

    def test_a_connection_that_takes_longer_to_open_than_the_whole_deadline_is_a_connect_failure_and_nothing_is_sent(self):
        opened = http.client.HTTPConnection.connect

        def slow(conn):
            time.sleep(0.5)
            opened(conn)

        before = len(SEEN)
        with mock.patch.object(http.client.HTTPConnection, "connect", slow):
            got = client.send(self.base + "/", "k", {}, connect=2, idle=0.4, deadline=0.3)
        time.sleep(0.2)
        self.assertEqual((got["status"], got["failure"], got["connected"], len(SEEN)), (None, "connect", None, before))

    def test_a_connection_that_breaks_is_a_transport_failure_before_the_deadline_and_a_timeout_once_the_deadline_shut_it(self):
        """Shutting a connection at the deadline can surface as an error on it. That is the request's timeout, and
        never a transport failure, which is counted as a sign that the measuring machine's own connection broke."""
        def breaks(after, kind):
            def made_up(*args, **more):
                time.sleep(after)
                raise kind("made up")
            return made_up

        for name, where, kind in (("readline", http.client.HTTPResponse, ConnectionResetError), ("getresponse", http.client.HTTPConnection, http.client.RemoteDisconnected)):
            with mock.patch.object(where, name, breaks(0.0, kind)):
                got = client.send(self.base + "/", "k", {}, connect=2, idle=2, deadline=5)
            self.assertEqual(got["failure"], "transport", name)
            with mock.patch.object(where, name, breaks(0.5, kind)):
                got = client.send(self.base + "/", "k", {}, connect=2, idle=2, deadline=0.3)
            self.assertEqual(got["failure"], "timeout", name)

    def test_opening_the_connection_is_on_the_clock(self):
        """Fourth code review: no test noticed when the clock was started after the connection was open. A customer waits
        for the connection too, so here opening it takes 0.3 s and every time read off the clock includes that."""
        opened = http.client.HTTPConnection.connect

        def slow(conn):
            time.sleep(0.3)
            return opened(conn)

        with mock.patch.object(http.client.HTTPConnection, "connect", slow):
            got = client.send(self.base + "/ok", "k", {"model": "a/m"})
        self.assertEqual((got["status"], got["failure"]), (200, None))
        self.assertGreaterEqual(got["connected"], 0.3)
        self.assertGreaterEqual(got["responded"], 0.3)
        self.assertGreaterEqual(got["lines"][0][0], 0.3)

    def test_building_the_tls_settings_is_not_on_the_clock(self):
        """Building the TLS settings is the measuring side's own work (1.5 to 10 ms a time when it was measured), and
        the clock used to start before it. Here it takes 0.3 s, and the connection then speaks plain HTTP to the
        stand-in server."""
        made = ssl.create_default_context

        def slow():
            time.sleep(0.3)
            return made()

        class Plain(http.client.HTTPConnection):
            def __init__(self, host, port=None, context=None, **more):
                super().__init__(host, port, **more)

        with mock.patch.object(ssl, "create_default_context", slow), mock.patch.object(http.client, "HTTPSConnection", Plain):
            began = time.monotonic()
            got = client.send(self.base.replace("http://", "https://") + "/", "k", {}, connect=2, idle=2, deadline=5)
            took = time.monotonic() - began
        self.assertEqual((got["status"], got["failure"]), (200, None))
        self.assertGreater(took, 0.3)
        self.assertLess(got["connected"], 0.2)
        self.assertLess(got["lines"][-1][0], 0.3)


if __name__ == "__main__":
    unittest.main()
