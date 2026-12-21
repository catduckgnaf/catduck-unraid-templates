"""Run the real proxy process against a real child worker, lock file and sockets."""
import fcntl
import http.client
import json
import os
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

SERVER = Path(__file__).with_name("server.py")

# Stands in for llama-server: answers /health and one chat completion shape.
FAKE_WORKER = r"""
import json, sys
from http.server import BaseHTTPRequestHandler, HTTPServer

class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, payload):
        data = json.dumps(payload).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        self.reply({"status": "ok"})

    def do_POST(self):
        self.rfile.read(int(self.headers["Content-Length"]))
        self.reply({"choices": [{"message": {"role": "assistant", "content": "recognized text"}}]})

HTTPServer(("127.0.0.1", int(sys.argv[1])), Handler).serve_forever()
"""

BODY = json.dumps({"messages": [{"role": "user", "content": [
    {"type": "text", "text": "read this"},
    {"type": "image_url", "image_url": {"url": "data:image/png;base64,AA=="}}]}]})


def free_port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def listening(port):
    try:
        socket.create_connection(("127.0.0.1", port), timeout=1).close()
        return True
    except OSError:
        return False


def wait_until(condition, seconds, message):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if condition():
            return
        time.sleep(0.05)
    raise AssertionError(message)


class EndToEndTests(unittest.TestCase):
    def start(self, idle_seconds, worker_command=None):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.lock_path = os.path.join(directory.name, "gpu.lock")
        self.port, self.worker_port = free_port(), free_port()
        env = {
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "AUTH_TOKEN": "secret",
            "LISTEN_HOST": "127.0.0.1",
            "LISTEN_PORT": str(self.port),
            "WORKER_PORT": str(self.worker_port),
            "GPU_ADMISSION_LOCK": self.lock_path,
            "IDLE_SECONDS": str(idle_seconds),
            "WORKER_COMMAND": json.dumps(worker_command or [sys.executable, "-c", FAKE_WORKER, "{port}"]),
            "VRAM_COMMAND": json.dumps([sys.executable, "-c", "print(6000)"]),
        }
        self.proxy = subprocess.Popen([sys.executable, str(SERVER)], env=env)
        self.addCleanup(self.stop)
        wait_until(lambda: listening(self.port), 10, "proxy did not start listening")

    def stop(self):
        if self.proxy.poll() is None:
            self.proxy.kill()
        self.proxy.wait(timeout=10)

    def lock_is_free(self):
        with open(self.lock_path, "a+") as contender:
            try:
                fcntl.flock(contender.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return False
            fcntl.flock(contender.fileno(), fcntl.LOCK_UN)
            return True

    def post(self, token="secret"):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
        try:
            connection.request("POST", "/v1/chat/completions", body=BODY, headers={
                "Authorization": f"Bearer {token}", "Content-Type": "application/json"})
            response = connection.getresponse()
            return response.status, json.loads(response.read())
        finally:
            connection.close()

    def test_request_starts_worker_then_idle_teardown_releases_the_lock(self):
        self.start(idle_seconds=1)
        self.assertFalse(listening(self.worker_port))  # lazy: nothing runs before a request
        status, _ = self.post(token="wrong")
        self.assertEqual(status, 401)
        self.assertFalse(listening(self.worker_port))  # a rejected request starts nothing
        status, result = self.post()
        self.assertEqual(status, 200)
        self.assertEqual(result["choices"][0]["message"]["content"], "recognized text")
        self.assertFalse(self.lock_is_free())  # held while the worker is alive
        wait_until(self.lock_is_free, 10, "idle teardown did not release the admission lock")
        self.assertFalse(listening(self.worker_port))
        self.assertIsNone(self.proxy.poll())  # the proxy itself keeps running
        status, _ = self.post()  # and starts a fresh worker on demand
        self.assertEqual(status, 200)

    def test_sigterm_stops_the_worker_and_releases_the_lock(self):
        self.start(idle_seconds=600)
        status, _ = self.post()
        self.assertEqual(status, 200)
        self.assertTrue(listening(self.worker_port))
        self.assertFalse(self.lock_is_free())
        self.proxy.send_signal(signal.SIGTERM)
        self.assertEqual(self.proxy.wait(timeout=10), 0)  # clean exit, not killed by the signal
        self.assertFalse(listening(self.worker_port))
        self.assertTrue(self.lock_is_free())

    def test_sigterm_during_worker_startup_does_not_wait_for_readiness(self):
        # A worker that never becomes ready: the request sits in the readiness wait,
        # which would otherwise last the full request timeout (90 seconds).
        pid_file = tempfile.NamedTemporaryFile(suffix=".pid")
        self.addCleanup(pid_file.close)
        self.start(idle_seconds=600, worker_command=[
            sys.executable, "-c",
            "import os, sys, time; open(sys.argv[1], 'w').write(str(os.getpid())); time.sleep(600)",
            pid_file.name])
        outcome = []

        def request():
            try:
                outcome.append(self.post()[0])
            except (OSError, http.client.HTTPException) as error:
                outcome.append(error)

        thread = threading.Thread(target=request)
        thread.start()
        self.addCleanup(thread.join)
        wait_until(lambda: os.path.getsize(pid_file.name) > 0, 10, "worker was never started")
        worker_pid = int(Path(pid_file.name).read_text())
        self.assertFalse(self.lock_is_free())
        started = time.monotonic()
        self.proxy.send_signal(signal.SIGTERM)
        self.assertEqual(self.proxy.wait(timeout=10), 0)
        self.assertLess(time.monotonic() - started, 5)
        with self.assertRaises(ProcessLookupError):  # stopped and reaped, not left behind
            os.kill(worker_pid, 0)
        self.assertTrue(self.lock_is_free())


if __name__ == "__main__":
    unittest.main()
