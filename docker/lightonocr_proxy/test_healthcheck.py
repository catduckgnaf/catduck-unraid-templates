import subprocess
import sys
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import healthcheck
import server

HEALTHCHECK = Path(__file__).with_name("healthcheck.py")


class ServedProxy:
    def __init__(self, host):
        self.httpd = server.ThreadingHTTPServer((host, 0), server.Handler)
        self.port = self.httpd.server_port
        self.thread = threading.Thread(target=self.httpd.serve_forever)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join()


def run_probe(host, port, extra_env=None):
    env = {"PATH": "/usr/bin:/bin", **(extra_env or {})}
    if host is not None:
        env["LISTEN_HOST"] = host
    if port is not None:
        env["LISTEN_PORT"] = str(port)
    return subprocess.run([sys.executable, str(HEALTHCHECK)], env=env,
                          capture_output=True, timeout=15).returncode


class HealthUrlTests(unittest.TestCase):
    def test_uses_configured_host_and_port(self):
        self.assertEqual(healthcheck.health_url({"LISTEN_HOST": "192.0.2.5", "LISTEN_PORT": "9100"}),
                         "http://192.0.2.5:9100/healthz")

    def test_default_port(self):
        self.assertEqual(healthcheck.health_url({"LISTEN_HOST": "192.0.2.5"}),
                         "http://192.0.2.5:8097/healthz")

    def test_wildcard_bind_probes_loopback(self):
        self.assertEqual(healthcheck.health_url({"LISTEN_HOST": "0.0.0.0", "LISTEN_PORT": "8097"}),
                         "http://127.0.0.1:8097/healthz")

    def test_ipv6_host_is_bracketed(self):
        self.assertEqual(healthcheck.health_url({"LISTEN_HOST": "fd00::5", "LISTEN_PORT": "8097"}),
                         "http://[fd00::5]:8097/healthz")

    def test_bracketed_and_padded_hosts_match_what_the_server_binds(self):
        self.assertEqual(healthcheck.health_url({"LISTEN_HOST": " [fd00::5] ", "LISTEN_PORT": "8097"}),
                         "http://[fd00::5]:8097/healthz")
        self.assertEqual(healthcheck.health_url({"LISTEN_HOST": "[::]", "LISTEN_PORT": "8097"}),
                         "http://[::1]:8097/healthz")

    def test_missing_host_is_an_error(self):
        with self.assertRaises(RuntimeError):
            healthcheck.health_url({"LISTEN_PORT": "8097"})


class HealthProbeTests(unittest.TestCase):
    def test_healthy_on_non_default_loopback_address_and_custom_port(self):
        # 127.0.0.2 is not 127.0.0.1: a hard-coded 127.0.0.1 probe cannot reach it.
        try:
            service = ServedProxy("127.0.0.2")
        except OSError:
            self.skipTest("127.0.0.2 is not bindable on this platform")
        with service:
            self.assertNotEqual(service.port, 8097)
            self.assertEqual(run_probe("127.0.0.2", service.port), 0)
            # The old hard-coded probe target does not answer on this bind.
            self.assertEqual(run_probe("127.0.0.1", service.port), 1)

    def test_proxy_variables_do_not_redirect_the_probe(self):
        with ServedProxy("127.0.0.1") as service:
            # Port 9 (discard) answers nothing: the probe passes only if it ignores the proxy.
            dead_proxy = {"http_proxy": "http://127.0.0.1:9", "HTTP_PROXY": "http://127.0.0.1:9",
                          "all_proxy": "http://127.0.0.1:9"}
            self.assertEqual(run_probe("127.0.0.1", service.port, dead_proxy), 0)

    def test_unhealthy_when_nothing_listens(self):
        with ServedProxy("127.0.0.1") as service:
            port = service.port
        self.assertEqual(run_probe("127.0.0.1", port), 1)

    def test_unhealthy_when_host_missing(self):
        self.assertEqual(run_probe(None, 8097), 1)

    def test_unhealthy_on_wrong_body(self):
        class Response:
            status = 200

            def read(self):
                return b"nope"

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

        with patch.dict("os.environ", {"LISTEN_HOST": "192.0.2.5"}), \
                patch("healthcheck.open_url", return_value=Response()):
            self.assertEqual(healthcheck.main(), 1)


if __name__ == "__main__":
    unittest.main()
