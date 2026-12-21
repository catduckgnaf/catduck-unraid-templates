#!/usr/bin/env python3
"""Small authenticated lazy proxy for an OpenAI-compatible vision worker."""
import base64
import fcntl
import hmac
import http.client
import ipaddress
import json
import os
import socket
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

MAX_BODY = int(os.getenv("MAX_BODY_BYTES", "12000000"))
REQUEST_TIMEOUT = float(os.getenv("REQUEST_TIMEOUT_SECONDS", "90"))
BODY_READ_TIMEOUT = float(os.getenv("BODY_READ_TIMEOUT_SECONDS", "30"))
HEADER_READ_TIMEOUT = float(os.getenv("HEADER_READ_TIMEOUT_SECONDS", "10"))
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
        self.stop_event = threading.Event()
        self.reaper = threading.Thread(target=self._reap, daemon=True)
        self.reaper.start()

    def _free_mib(self):
        result = subprocess.run(self.vram_command, check=True, capture_output=True,
                                text=True, timeout=10)
        return int(result.stdout.strip())

    def get(self):
        with self.guard:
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
        except (OSError, TimeoutError, subprocess.SubprocessError, RuntimeError):
            return 503, {"error": {"message": "OCR worker unavailable", "type": "server_error"}}
        finally:
            if acquired:
                self.worker.release()
            self.busy.release()


class BodyReadError(Exception):
    pass


def read_body(rfile, length, timeout, sock=None):
    """Read exactly length bytes within an overall deadline."""
    deadline = time.monotonic() + timeout
    chunks, remaining = [], length
    while remaining > 0:
        left = deadline - time.monotonic()
        if left <= 0:
            raise BodyReadError("body read deadline exceeded")
        try:
            if sock is not None:
                sock.settimeout(left)
            chunk = rfile.read1(min(remaining, 65536)) if hasattr(rfile, "read1") else rfile.read(min(remaining, 65536))
        except (OSError, TimeoutError) as exc:
            raise BodyReadError("body read failed") from exc
        if not chunk:
            raise BodyReadError("incomplete body")
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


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


class Handler(BaseHTTPRequestHandler):
    # Socket timeout for every read on the connection (request line, headers, body).
    timeout = BODY_READ_TIMEOUT

    def log_message(self, fmt, *args):
        return

    def handle_one_request(self):
        # The socket timeout is per read, so a client trickling bytes could hold this
        # thread forever. Cut the connection if the request line and headers are not
        # complete within one overall deadline; do_GET/do_POST cancel it.
        deadline = getattr(self.server, "header_read_timeout", HEADER_READ_TIMEOUT)
        self._header_timer = threading.Timer(deadline, self._abort_connection)
        self._header_timer.daemon = True
        self._header_timer.start()
        try:
            super().handle_one_request()
        finally:
            self._header_timer.cancel()

    def _abort_connection(self):
        try:
            self.connection.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass

    def _headers_complete(self):
        self._header_timer.cancel()

    def do_GET(self):
        self._headers_complete()
        if self.path != "/healthz":
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Length", "2")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(b"ok")

    def do_POST(self):
        self._headers_complete()
        try:
            length = int(self.headers.get("Content-Length", "-1"))
        except ValueError:
            length = -1
        if length < 0 or length > self.server.proxy.max_body:
            self.send_error(413 if length > self.server.proxy.max_body else 400)
            return
        if not self.server.proxy.authorized(self.headers.get("Authorization", "")):
            self.close_connection = True
            self.send_error(401)
            return
        try:
            body = read_body(self.rfile, length,
                             getattr(self.server, "body_read_timeout", BODY_READ_TIMEOUT), self.connection)
        except BodyReadError:
            self.close_connection = True
            try:
                self.send_error(408)
            except OSError:
                pass
            return
        status, result = self.server.proxy.submit(self.headers.get("Authorization", ""), self.path, body)
        data = json.dumps(result, separators=(",", ":")).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)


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
    server = BoundedHTTPServer((required("LISTEN_HOST"), int(os.getenv("LISTEN_PORT", "8097"))), Handler)
    server.proxy = Proxy(worker, token)
    server.header_read_timeout = HEADER_READ_TIMEOUT
    server.body_read_timeout = BODY_READ_TIMEOUT
    try:
        server.serve_forever()
    finally:
        server.server_close()
        worker.close()


if __name__ == "__main__":
    main()
