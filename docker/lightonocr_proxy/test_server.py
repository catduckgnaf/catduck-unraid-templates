import fcntl
import json
import os
import socket
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import server


class FakeProcess:
    def __init__(self, *args, **kwargs):
        self.returncode = None
        self.terminated = False

    def poll(self):
        return self.returncode

    def terminate(self):
        self.terminated = True
        self.returncode = 0

    def wait(self, timeout=None):
        return 0


class WorkerTests(unittest.TestCase):
    def test_worker_holds_shared_lock_until_close(self):
        with tempfile.TemporaryDirectory() as directory:
            lock_path = os.path.join(directory, "gpu.lock")
            worker = server.LazyWorker(["fake"], ["vram"], lock_path,
                process_factory=FakeProcess)
            worker._free_mib = lambda: 6000
            class HealthResponse:
                status = 200
                def read(self):
                    return b"ok"
            class HealthConnection:
                def __init__(self, *args, **kwargs):
                    pass
                def request(self, *args, **kwargs):
                    pass
                def getresponse(self):
                    return HealthResponse()
                def close(self):
                    pass
            with patch("server.http.client.HTTPConnection", HealthConnection):
                worker.get()
            contender = open(lock_path, "a+")
            with self.assertRaises(BlockingIOError):
                fcntl.flock(contender.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            worker.close()
            fcntl.flock(contender.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            contender.close()

    def test_request_longer_than_idle_interval_is_not_interrupted(self):
        with tempfile.TemporaryDirectory() as directory:
            now = [0.0]
            worker = server.LazyWorker(["fake"], ["vram"], os.path.join(directory, "gpu.lock"),
                idle=45, process_factory=FakeProcess, clock=lambda: now[0])
            try:
                worker.stop_event.set()  # drive the reaper manually, deterministically
                worker.reaper.join(timeout=3)
                _start_without_network(worker)
                process = worker.process
                self.assertEqual(worker.get(), worker.port)  # request admitted
                now[0] = 100.0  # in-flight longer than the 45s idle interval
                worker.stop_event.clear()
                self.reap_once(worker)
                self.assertIs(worker.process, process)
                self.assertFalse(process.terminated)
                self.assertIsNotNone(worker.lock_handle)
                worker.release()  # response finished, idle timer restarts now
                now[0] = 120.0
                self.reap_once(worker)
                self.assertIs(worker.process, process)
                now[0] = 146.0
                self.reap_once(worker)
                self.assertTrue(process.terminated)
                self.assertIsNone(worker.process)
                self.assertIsNone(worker.lock_handle)
            finally:
                worker.close()

    def test_unexpected_exit_is_reaped_and_next_start_succeeds(self):
        with tempfile.TemporaryDirectory() as directory:
            lock_path = os.path.join(directory, "gpu.lock")
            worker = server.LazyWorker(["fake"], ["vram"], lock_path,
                process_factory=FakeProcess, sleep=lambda s: None)
            worker.stop_event.set()
            worker.reaper.join(timeout=3)
            worker._free_mib = lambda: 6000
            class HealthResponse:
                status = 200
                def read(self):
                    return b"ok"
            class HealthConnection:
                def __init__(self, *args, **kwargs):
                    pass
                def request(self, *args, **kwargs):
                    pass
                def getresponse(self):
                    return HealthResponse()
                def close(self):
                    pass
            try:
                with patch("server.http.client.HTTPConnection", HealthConnection):
                    worker.get()
                    worker.release()
                    crashed = worker.process
                    crashed.returncode = 137  # worker dies on its own after becoming ready
                    self.reap_once(worker)
                    self.assertIsNone(worker.process)
                    self.assertIsNone(worker.lock_handle)
                    contender = open(lock_path, "a+")
                    fcntl.flock(contender.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)  # lock was released
                    fcntl.flock(contender.fileno(), fcntl.LOCK_UN)
                    contender.close()
                    self.assertEqual(worker.get(), worker.port)
                    self.assertIsNot(worker.process, crashed)
                    # Exit with no reaper pass in between must also recover on the next get().
                    worker.release()
                    second = worker.process
                    second.returncode = 1
                    self.assertEqual(worker.get(), worker.port)
                    self.assertIsNot(worker.process, second)
                    self.assertIsNotNone(worker.lock_handle)
            finally:
                worker.close()

    @staticmethod
    def reap_once(worker):
        """Run exactly one reaper pass."""
        calls = iter([False, True])
        worker.stop_event = type("Once", (), {"wait": lambda s, t: next(calls), "set": lambda s: None,
                                              "clear": lambda s: None})()
        worker._reap()

    def test_unparsable_vram_probe_fails_cleanly_and_releases_lock(self):
        with tempfile.TemporaryDirectory() as directory:
            lock_path = os.path.join(directory, "gpu.lock")
            # Two GPUs visible: the probe prints two lines instead of one integer.
            worker = server.LazyWorker(["fake"], [sys.executable, "-c", "print('4000'); print('6000')"],
                lock_path, process_factory=FakeProcess)
            try:
                with self.assertRaisesRegex(RuntimeError, "one integer"):
                    worker.get()
                self.assertIsNone(worker.process)
                self.assertIsNone(worker.lock_handle)
                contender = open(lock_path, "a+")
                fcntl.flock(contender.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                contender.close()
            finally:
                worker.close()

    def test_close_interrupts_a_worker_that_is_still_loading(self):
        with tempfile.TemporaryDirectory() as directory:
            polls = []

            def never_ready(*args, **kwargs):
                raise ConnectionRefusedError

            def closing_arrives(seconds):
                polls.append(seconds)
                worker.closing = True  # what close() sets from the shutdown path

            worker = server.LazyWorker(["fake"], ["vram"], os.path.join(directory, "gpu.lock"),
                process_factory=FakeProcess, sleep=closing_arrives)
            worker._free_mib = lambda: 6000
            try:
                with patch("server.http.client.HTTPConnection", never_ready):
                    with self.assertRaisesRegex(RuntimeError, "shutting down"):
                        worker.get()
                self.assertEqual(len(polls), 1)  # gave up at once, not after the readiness timeout
                self.assertIsNone(worker.process)
                self.assertIsNone(worker.lock_handle)
                with self.assertRaisesRegex(RuntimeError, "shutting down"):
                    worker.get()  # and nothing new starts once shutdown has begun
                self.assertEqual(len(polls), 1)
            finally:
                worker.close()

    def test_vram_below_floor_prevents_worker_start(self):
        with tempfile.TemporaryDirectory() as directory:
            worker = server.LazyWorker(["fake"], ["vram"], os.path.join(directory, "gpu.lock"),
                process_factory=FakeProcess)
            worker._free_mib = lambda: 5499
            with self.assertRaisesRegex(RuntimeError, "below configured minimum"):
                worker.get()
            self.assertIsNone(worker.process)
            worker.close()


def _start_without_network(worker):
    worker.lock_handle = open(worker.lock_path, "a+")
    fcntl.flock(worker.lock_handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    worker.process = FakeProcess()
    worker.last_used = worker.clock()
    return worker.port


class ProxyTests(unittest.TestCase):
    def setUp(self):
        self.worker = type("Worker", (), {"get": lambda s: 1234, "release": lambda s: None})()
        self.proxy = server.Proxy(self.worker, "secret", timeout=1, max_body=500)
        self.body = json.dumps({"messages": [{"role": "user", "content": [
            {"type": "text", "text": "read this"},
            {"type": "image_url", "image_url": {"url": "data:image/png;base64,AA=="}}]}]}).encode()

    def test_health_endpoint_is_available_without_worker_start(self):
        httpd = server.ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        setattr(httpd, "proxy", self.proxy)
        thread = threading.Thread(target=httpd.serve_forever)
        thread.start()
        try:
            connection = server.http.client.HTTPConnection("127.0.0.1", httpd.server_port, timeout=1)
            connection.request("GET", "/healthz")
            response = connection.getresponse()
            self.assertEqual(response.status, 200)
            self.assertEqual(response.read(), b"ok")
            connection.close()
        finally:
            httpd.shutdown()
            httpd.server_close()
            thread.join()

    def test_requires_bearer_token(self):
        status, _ = self.proxy.submit("", "/v1/chat/completions", self.body)
        self.assertEqual(status, 401)

    def test_oversize_request_is_rejected(self):
        status, _ = self.proxy.submit("Bearer secret", "/v1/chat/completions", self.body + b" " * 500)
        self.assertEqual(status, 413)

    def test_busy_request_returns_503_without_worker_start(self):
        self.proxy.busy.acquire()
        try:
            status, result = self.proxy.submit("Bearer secret", "/v1/chat/completions", self.body)
        finally:
            self.proxy.busy.release()
        self.assertEqual(status, 503)
        self.assertIn("busy", result["error"]["message"])

    def test_worker_start_failure_returns_503_and_frees_the_proxy(self):
        def fail():
            raise RuntimeError("VRAM probe must print one integer (free MiB)")
        self.worker.get = fail
        released = []
        self.worker.release = lambda: released.append(True)
        status, result = self.proxy.submit("Bearer secret", "/v1/chat/completions", self.body)
        self.assertEqual(status, 503)
        self.assertIn("unavailable", result["error"]["message"])
        self.assertEqual(released, [])  # nothing was admitted, so nothing to release
        self.assertTrue(self.proxy.busy.acquire(blocking=False))
        self.proxy.busy.release()

    def test_worker_answering_with_garbage_returns_503(self):
        listener = socket.socket()
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        self.addCleanup(listener.close)

        def garbage_answer():
            conn, _ = listener.accept()
            with conn:
                conn.settimeout(5)
                while b"\r\n\r\n" not in conn.recv(65536):
                    pass
                conn.sendall(b"not an http reply\r\n\r\n")

        thread = threading.Thread(target=garbage_answer)
        thread.start()
        self.addCleanup(thread.join)
        released = []
        self.worker.get = lambda: listener.getsockname()[1]
        self.worker.release = lambda: released.append(True)
        status, result = self.proxy.submit("Bearer secret", "/v1/chat/completions", self.body)
        self.assertEqual(status, 503)
        self.assertIn("unavailable", result["error"]["message"])
        self.assertEqual(released, [True])

    def test_only_openai_chat_endpoint_is_forwarded(self):
        status, _ = self.proxy.submit("Bearer secret", "/v1/models", self.body)
        self.assertEqual(status, 404)

    def _serve(self, body_read_timeout):
        httpd = server.ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        httpd.proxy = self.proxy
        httpd.body_read_timeout = body_read_timeout
        thread = threading.Thread(target=httpd.serve_forever)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        return httpd

    def _post_partial(self, httpd, auth, declared, sent):
        sock = socket.create_connection(("127.0.0.1", httpd.server_port), timeout=5)
        self.addCleanup(sock.close)
        head = (f"POST /v1/chat/completions HTTP/1.1\r\nHost: x\r\nAuthorization: {auth}\r\n"
                f"Content-Type: application/json\r\nContent-Length: {declared}\r\n\r\n").encode()
        sock.sendall(head + sent)
        started = time.monotonic()
        data = sock.recv(4096)
        return data, time.monotonic() - started

    def test_stalled_body_read_times_out_with_408(self):
        httpd = self._serve(0.5)
        data, elapsed = self._post_partial(httpd, "Bearer secret", 400, b"{")
        self.assertTrue(data.startswith(b"HTTP/1.0 408") or data.startswith(b"HTTP/1.1 408"), data[:40])
        self.assertLess(elapsed, 3)

    def test_unauthenticated_stalled_body_is_rejected_without_waiting(self):
        httpd = self._serve(30)
        data, elapsed = self._post_partial(httpd, "Bearer wrong", 400, b"{")
        self.assertIn(b" 401 ", data.split(b"\r\n")[0])
        self.assertLess(elapsed, 3)

    def _serve_bounded(self, header_timeout, max_connections):
        httpd = server.BoundedHTTPServer(("127.0.0.1", 0), server.Handler, max_connections)
        httpd.proxy = self.proxy
        httpd.header_read_timeout = header_timeout
        thread = threading.Thread(target=httpd.serve_forever)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        return httpd

    def test_trickled_headers_are_cut_off_by_overall_deadline(self):
        httpd = self._serve_bounded(0.5, 4)
        sock = socket.create_connection(("127.0.0.1", httpd.server_port), timeout=5)
        self.addCleanup(sock.close)
        started = time.monotonic()
        sock.sendall(b"GET /healthz HTTP/1.1\r\n")
        closed = False
        while time.monotonic() - started < 4:
            try:
                sock.sendall(b"X-Slow: a\r\n")
            except OSError:
                closed = True
                break
            time.sleep(0.1)
        self.assertTrue(closed, "server kept the trickling connection open")
        self.assertLess(time.monotonic() - started, 3)

    def test_connections_beyond_the_cap_are_dropped(self):
        httpd = self._serve_bounded(30, 2)
        held = []
        for _ in range(2):
            sock = socket.create_connection(("127.0.0.1", httpd.server_port), timeout=5)
            self.addCleanup(sock.close)
            held.append(sock)
        extra = socket.create_connection(("127.0.0.1", httpd.server_port), timeout=5)
        self.addCleanup(extra.close)
        try:
            self.assertEqual(extra.recv(1), b"")
        except ConnectionResetError:
            pass
        held[0].close()
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            conn = server.http.client.HTTPConnection("127.0.0.1", httpd.server_port, timeout=2)
            try:
                conn.request("GET", "/healthz")
                if conn.getresponse().status == 200:
                    return
            except (OSError, server.http.client.HTTPException):
                time.sleep(0.1)
            finally:
                conn.close()
        self.fail("slot was not released after a held connection closed")

    def test_address_family_follows_listen_host(self):
        self.assertEqual(server.address_family_for("192.0.2.5"), socket.AF_INET)
        self.assertEqual(server.address_family_for("0.0.0.0"), socket.AF_INET)
        self.assertEqual(server.address_family_for("fd00::5"), socket.AF_INET6)
        self.assertEqual(server.address_family_for("::"), socket.AF_INET6)
        self.assertEqual(server.address_family_for("[::1]"), socket.AF_INET6)

    def test_ipv6_listen_host_binds_and_serves(self):
        if not socket.has_ipv6:
            self.skipTest("IPv6 is not available")
        try:
            httpd = server.BoundedHTTPServer(("::1", 0), server.Handler)
        except OSError as error:
            self.skipTest(f"cannot bind ::1: {error}")
        setattr(httpd, "proxy", self.proxy)
        httpd.header_read_timeout = 2
        thread = threading.Thread(target=httpd.serve_forever)
        thread.start()
        try:
            sock = socket.create_connection(("::1", httpd.server_port), timeout=2)
            sock.sendall(b"GET /healthz HTTP/1.0\r\n\r\n")
            data = b""
            while chunk := sock.recv(1024):
                data += chunk
            sock.close()
            self.assertTrue(data.startswith(b"HTTP/1.0 200"), data)
        finally:
            httpd.shutdown()
            httpd.server_close()
            thread.join()

    def test_request_cut_off_at_the_header_deadline_is_never_dispatched(self):
        httpd = self._serve_bounded(0.3, 4)
        with patch.object(server.Handler, "do_GET") as dispatched:
            sock = socket.create_connection(("127.0.0.1", httpd.server_port), timeout=5)
            self.addCleanup(sock.close)
            sock.sendall(b"GET /healthz HTTP/1.1\r\nHost: x\r\n")  # headers never finish
            self.assertEqual(sock.recv(4096), b"")  # closed with no reply
            time.sleep(0.3)  # give a wrongly dispatched handler time to run
            dispatched.assert_not_called()

    def test_rejections_are_openai_style_json(self):
        httpd = self._serve(30)
        for auth, declared, expected in (("Bearer wrong", "400", 401), ("Bearer secret", "501", 413),
                                         ("Bearer secret", "many", 411)):
            sock = socket.create_connection(("127.0.0.1", httpd.server_port), timeout=5)
            self.addCleanup(sock.close)
            sock.sendall((f"POST /v1/chat/completions HTTP/1.1\r\nHost: x\r\nAuthorization: {auth}\r\n"
                          f"Content-Length: {declared}\r\n\r\n").encode())
            head, _, payload = sock.makefile("rb").read().partition(b"\r\n\r\n")
            self.assertIn(f" {expected} ".encode(), head.split(b"\r\n")[0])
            self.assertIn("message", json.loads(payload)["error"])

    def test_body_shorter_than_declared_is_rejected(self):
        httpd = self._serve(30)
        sock = socket.create_connection(("127.0.0.1", httpd.server_port), timeout=5)
        self.addCleanup(sock.close)
        sock.sendall(b"POST /v1/chat/completions HTTP/1.1\r\nHost: x\r\nAuthorization: Bearer secret\r\n"
                     b"Content-Length: 400\r\n\r\n{")
        sock.shutdown(socket.SHUT_WR)  # client stops sending but still reads
        self.assertIn(b" 400 ", sock.recv(4096).split(b"\r\n")[0])


class RequestReaderTests(unittest.TestCase):
    def setUp(self):
        self.ours, self.theirs = socket.socketpair()
        self.addCleanup(self.ours.close)
        self.addCleanup(self.theirs.close)

    def test_reads_lines_then_an_exact_body(self):
        reader = server.RequestReader(self.ours, 2, 7)
        self.theirs.sendall(b"GET / HTTP/1.1\r\nA: b\r\n\r\nabcdefXYZ")
        self.assertEqual(reader.readline(65537), b"GET / HTTP/1.1\r\n")
        self.assertEqual(reader.readline(65537), b"A: b\r\n")
        self.assertEqual(reader.readline(65537), b"\r\n")
        self.assertEqual(reader.read(6), b"abcdef")

    def test_readline_stops_at_the_limit(self):
        reader = server.RequestReader(self.ours, 2, 7)
        self.theirs.sendall(b"x" * 10 + b"\n")
        self.assertEqual(reader.readline(4), b"xxxx")
        self.assertEqual(reader.readline(65537), b"x" * 6 + b"\n")

    def test_short_stream_returns_what_arrived(self):
        reader = server.RequestReader(self.ours, 2, 7)
        self.theirs.sendall(b"abc")
        self.theirs.close()
        self.assertEqual(reader.read(6), b"abc")
        self.assertEqual(reader.readline(65537), b"")

    def test_trickled_bytes_share_one_deadline(self):
        reader = server.RequestReader(self.ours, 0.4, 7)
        stop = threading.Event()

        def trickle():
            while not stop.wait(0.05):  # each byte arrives well inside any per-read timeout
                try:
                    self.theirs.sendall(b"x")
                except OSError:
                    return

        thread = threading.Thread(target=trickle)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(stop.set)
        started = time.monotonic()
        with self.assertRaises(TimeoutError):
            reader.read(1000)
        self.assertLess(time.monotonic() - started, 2)

    def test_read_timeout_does_not_leak_into_the_response_write(self):
        reader = server.RequestReader(self.ours, 0.2, 7)
        self.theirs.sendall(b"abc")
        self.assertEqual(reader.read(3), b"abc")
        self.assertEqual(self.ours.gettimeout(), 7)
        with self.assertRaises(TimeoutError):
            reader.read(5)  # stalls: nothing more is sent
        self.assertEqual(self.ours.gettimeout(), 7)
        reader.restart(2)  # the body gets its own budget
        self.theirs.sendall(b"defgh")
        self.assertEqual(reader.read(5), b"defgh")


if __name__ == "__main__":
    unittest.main()
