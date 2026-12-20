import fcntl
import json
import os
import sys
import tempfile
import threading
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
        self.worker = type("Worker", (), {"get": lambda s: 1234, "touch": lambda s: None})()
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

    def test_only_openai_chat_endpoint_is_forwarded(self):
        status, _ = self.proxy.submit("Bearer secret", "/v1/models", self.body)
        self.assertEqual(status, 404)


if __name__ == "__main__":
    unittest.main()
