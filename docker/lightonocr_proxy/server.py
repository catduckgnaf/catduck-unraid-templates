#!/usr/bin/env python3
"""Small authenticated lazy proxy for an OpenAI-compatible vision worker."""
import fcntl
import hmac
import http.client
import ipaddress
import json
import os
import signal
import socket
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

MAX_BODY = int(os.getenv("MAX_BODY_BYTES", "12000000"))
REQUEST_TIMEOUT = float(os.getenv("REQUEST_TIMEOUT_SECONDS", "90"))
BODY_READ_TIMEOUT = float(os.getenv("BODY_READ_TIMEOUT_SECONDS", "30"))
HEADER_READ_TIMEOUT = float(os.getenv("HEADER_READ_TIMEOUT_SECONDS", "10"))
WRITE_TIMEOUT = float(os.getenv("WRITE_TIMEOUT_SECONDS", "30"))
MAX_CONNECTIONS = int(os.getenv("MAX_CONNECTIONS", "32"))
IDLE_SECONDS = float(os.getenv("IDLE_SECONDS", "45"))
MIN_FREE_MIB = int(os.getenv("MIN_FREE_MIB", "5500"))
WORKER_PORT = int(os.getenv("WORKER_PORT", "18080"))


def required(name):
    value = os.getenv(name)
    if not value:
        raise RuntimeError(f"{name} is required")
    return value


def json_argv(name):
    value = json.loads(required(name))
    if not isinstance(value, list) or not value or not all(isinstance(x, str) for x in value):
        raise RuntimeError(f"{name} must be a non-empty JSON string array")
    return value


class LazyWorker:
    def __init__(self, command, vram_command, lock_path, min_free=MIN_FREE_MIB,
                 idle=IDLE_SECONDS, port=WORKER_PORT, process_factory=subprocess.Popen,
                 clock=time.monotonic, sleep=time.sleep):
        self.command, self.vram_command = command, vram_command
        self.lock_path, self.min_free, self.idle, self.port = lock_path, min_free, idle, port
        self.process_factory, self.clock, self.sleep = process_factory, clock, sleep
        self.process = None
        self.lock_handle = None
        self.last_used = 0
        self.active = 0
        self.guard = threading.RLock()
        self.closing = False
        self.stop_event = threading.Event()
        self.reaper = threading.Thread(target=self._reap, daemon=True)
        self.reaper.start()

    def _free_mib(self):
        result = subprocess.run(self.vram_command, check=True, capture_output=True,
                                text=True, timeout=10)
        try:
            return int(result.stdout.strip())
        except ValueError:
            # More than one GPU visible, or a probe that prints units or a header.
            raise RuntimeError("VRAM probe must print one integer (free MiB)") from None

    def get(self):
        with self.guard:
            if self.closing:
                raise RuntimeError("proxy is shutting down")
            if self.process and self.process.poll() is None:
                self.last_used = self.clock()
                self.active += 1
                return self.port
            # A worker that exited on its own still holds the stale lock handle.
            self._stop_locked()
            os.makedirs(os.path.dirname(self.lock_path) or ".", exist_ok=True)
            self.lock_handle = open(self.lock_path, "a+")
            try:
                fcntl.flock(self.lock_handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                self.lock_handle.close()
                self.lock_handle = None
                raise RuntimeError("GPU admission lock is held")
            try:
                if self._free_mib() < self.min_free:
                    raise RuntimeError("VRAM preflight below configured minimum")
                argv = [part.replace("{port}", str(self.port)) for part in self.command]
                self.process = self.process_factory(argv, stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True)
                deadline = self.clock() + REQUEST_TIMEOUT
                while self.clock() < deadline:
                    if self.closing:
                        # Shutdown must not wait out a slow model load.
                        raise RuntimeError("proxy is shutting down")
                    if self.process.poll() is not None:
                        raise RuntimeError("worker exited before readiness")
                    try:
                        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=0.5)
                        conn.request("GET", "/health")
                        response = conn.getresponse()
                        response.read()
                        conn.close()
                        if response.status < 500:
                            self.last_used = self.clock()
                            self.active += 1
                            return self.port
                    except OSError:
                        pass
                    self.sleep(0.1)
                raise RuntimeError("worker readiness timed out")
            except Exception:
                self._stop_locked()
                raise

    def release(self):
        """Mark one request finished; idle time counts from this moment."""
        with self.guard:
            self.active = max(0, self.active - 1)
            self.last_used = self.clock()

    def _stop_locked(self):
        if self.process is not None:
            if self.process.poll() is None:
                self.process.terminate()
                try:
                    self.process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    self.process.kill()
                    self.process.wait(timeout=5)
            self.process = None
        self.active = 0
        if self.lock_handle is not None:
            fcntl.flock(self.lock_handle.fileno(), fcntl.LOCK_UN)
            self.lock_handle.close()
            self.lock_handle = None

    def _reap(self):
        while not self.stop_event.wait(1):
            with self.guard:
                if self.process is None:
                    continue
                if self.process.poll() is not None:
                    self._stop_locked()
                elif self.active == 0 and self.clock() - self.last_used >= self.idle:
                    self._stop_locked()

    def close(self):
        self.closing = True
        self.stop_event.set()
        with self.guard:
            self._stop_locked()


class Proxy:
    def __init__(self, worker, token, timeout=REQUEST_TIMEOUT, max_body=MAX_BODY):
        self.worker, self.token, self.timeout, self.max_body = worker, token, timeout, max_body
        self.busy = threading.Lock()

    def authorized(self, authorization):
        return hmac.compare_digest(authorization.encode(), ("Bearer " + self.token).encode())

    def submit(self, authorization, path, body):
        if not self.authorized(authorization):
            return 401, {"error": {"message": "unauthorized", "type": "authentication_error"}}
        if path != "/v1/chat/completions":
            return 404, {"error": {"message": "not found", "type": "invalid_request_error"}}
        if len(body) > self.max_body:
            return 413, {"error": {"message": "request too large", "type": "invalid_request_error"}}
        try:
            data = json.loads(body)
            messages = data.get("messages")
            if not isinstance(messages, list) or not messages:
                raise ValueError
            parts = messages[-1].get("content")
            if isinstance(parts, list):
                if not any(isinstance(p, dict) and p.get("type") == "image_url" for p in parts):
                    raise ValueError
            elif not isinstance(parts, str):
                raise ValueError
        except (ValueError, TypeError, AttributeError, json.JSONDecodeError):
            return 400, {"error": {"message": "invalid OpenAI chat completion request", "type": "invalid_request_error"}}
        if not self.busy.acquire(blocking=False):
            return 503, {"error": {"message": "OCR worker busy", "type": "server_error"}}
        acquired = False
        try:
            port = self.worker.get()
            acquired = True
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=self.timeout)
            conn.request("POST", path, body=body, headers={"Content-Type": "application/json"})
            response = conn.getresponse()
            payload = response.read(self.max_body + 1)
            status = response.status
            conn.close()
            if len(payload) > self.max_body:
                return 502, {"error": {"message": "worker response too large", "type": "server_error"}}
            try:
                return status, json.loads(payload)
            except (ValueError, json.JSONDecodeError):
                return 502, {"error": {"message": "invalid worker response", "type": "server_error"}}
        except (OSError, http.client.HTTPException, subprocess.SubprocessError, RuntimeError):
            # HTTPException covers a worker whose reply is not valid HTTP.
            return 503, {"error": {"message": "OCR worker unavailable", "type": "server_error"}}
        finally:
            if acquired:
                self.worker.release()
            self.busy.release()


class RequestReader:
    """Socket reader that charges every read to one overall deadline.

    A plain socket timeout applies to each read, so a client that trickles one
    byte at a time never trips it. Here the request line and headers share one
    time budget, and the body gets another, however the bytes are paced.
    """

    def __init__(self, sock, timeout, write_timeout):
        self.sock, self.write_timeout = sock, write_timeout
        self.buffer = bytearray()
        self.restart(timeout)

    def restart(self, timeout):
        self.deadline = time.monotonic() + timeout

    def _fill(self):
        left = self.deadline - time.monotonic()
        if left <= 0:
            raise TimeoutError("request read deadline exceeded")
        self.sock.settimeout(left)
        try:
            chunk = self.sock.recv(65536)
        finally:
            # The shrinking read timeout must not carry over to the response write.
            self.sock.settimeout(self.write_timeout)
        self.buffer += chunk
        return bool(chunk)

    def _take(self, count):
        data = bytes(self.buffer[:count])
        del self.buffer[:count]
        return data

    def readline(self, limit=-1):
        """One line including its newline, cut at limit bytes or at end of stream."""
        while True:
            newline = self.buffer.find(b"\n")
            if newline >= 0 and (limit < 0 or newline < limit):
                return self._take(newline + 1)
            if 0 <= limit <= len(self.buffer):
                return self._take(limit)
            if not self._fill():
                return self._take(len(self.buffer))

    def read(self, size):
        """Exactly size bytes, or fewer if the client closed the connection first."""
        while len(self.buffer) < size and self._fill():
            pass
        return self._take(size)

    def close(self):
        self.buffer.clear()


def address_family_for(host):
    """AF_INET6 for IPv6 literals (including ::), AF_INET otherwise."""
    try:
        version = ipaddress.ip_address(host.strip("[]").split("%", 1)[0]).version
    except ValueError:
        return socket.AF_INET
    return socket.AF_INET6 if version == 6 else socket.AF_INET


class BoundedHTTPServer(ThreadingHTTPServer):
    """Threading server that caps concurrent connections; extras are dropped at accept."""

    def __init__(self, address, handler, max_connections=MAX_CONNECTIONS):
        self.slots = threading.BoundedSemaphore(max_connections)
        self.address_family = address_family_for(address[0])
        super().__init__((address[0].strip("[]"), address[1]), handler)

    def process_request(self, request, client_address):
        if not self.slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self.slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()

    def handle_error(self, request, client_address):
        # A client that goes away mid-request is routine; anyone on the LAN can cause
        # it, so it must not print a traceback each time.
        if isinstance(sys.exc_info()[1], (ConnectionError, TimeoutError)):
            return
        super().handle_error(request, client_address)


def error(status, message, kind="invalid_request_error"):
    return status, {"error": {"message": message, "type": kind}}


class Handler(BaseHTTPRequestHandler):
    # Bounds each response write. Reads are bounded by the RequestReader deadlines.
    # Replies are HTTP/1.0, so every connection carries exactly one request.
    timeout = WRITE_TIMEOUT

    def setup(self):
        super().setup()
        self.rfile.close()
        self.rfile = RequestReader(
            self.connection, getattr(self.server, "header_read_timeout", HEADER_READ_TIMEOUT), self.timeout)

    def log_message(self, fmt, *args):
        return

    def do_GET(self):
        if self.path != "/healthz":
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Length", "2")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(b"ok")

    def do_POST(self):
        self.reply(*self.answer())

    def answer(self):
        proxy = self.server.proxy
        try:
            length = int(self.headers.get("Content-Length", ""))
        except ValueError:
            length = -1
        if length < 0:
            return error(411, "Content-Length is required")
        if length > proxy.max_body:
            return error(413, "request too large")
        # Authorize on the headers alone, so an unauthenticated client never gets a body read.
        authorization = self.headers.get("Authorization", "")
        if not proxy.authorized(authorization):
            return error(401, "unauthorized", "authentication_error")
        self.rfile.restart(getattr(self.server, "body_read_timeout", BODY_READ_TIMEOUT))
        try:
            body = self.rfile.read(length)
        except TimeoutError:
            return error(408, "request body was not received in time")
        if len(body) != length:
            return error(400, "request body is shorter than Content-Length")
        return proxy.submit(authorization, self.path, body)

    def reply(self, status, result):
        data = json.dumps(result, separators=(",", ":")).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)


def _terminate(signum, frame):
    raise SystemExit(0)


def main():
    token = os.getenv("AUTH_TOKEN", "").strip()
    if not token:
        token_path = required("TOKEN_FILE")
        with open(token_path, encoding="utf-8") as file:
            token = file.read().strip()
    if not token:
        raise RuntimeError("auth token is empty")
    worker = LazyWorker(json_argv("WORKER_COMMAND"), json_argv("VRAM_COMMAND"),
                        required("GPU_ADMISSION_LOCK"))
    server = BoundedHTTPServer((required("LISTEN_HOST").strip(), int(os.getenv("LISTEN_PORT", "8097"))), Handler)
    server.proxy = Proxy(worker, token)
    server.header_read_timeout = HEADER_READ_TIMEOUT
    server.body_read_timeout = BODY_READ_TIMEOUT
    # The proxy is PID 1 in the container, where an unhandled SIGTERM is ignored and
    # `docker stop` would wait out its grace period and then kill. Exit cleanly instead,
    # so the worker is stopped and the admission lock released right away.
    signal.signal(signal.SIGTERM, _terminate)
    try:
        server.serve_forever()
    finally:
        # Worker first: closing it interrupts a request that is still waiting for the
        # worker to become ready, and refuses any request that arrives after this point.
        worker.close()
        server.server_close()


if __name__ == "__main__":
    main()
