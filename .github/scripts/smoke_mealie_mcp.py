#!/usr/bin/env python3
"""Smoke test for the mealie-mcp image. Usage: smoke_mealie_mcp.py IMAGE

Runs the image five ways on one data volume and checks each:
  a. add-on off (MEALIE_MCP_ENABLE unset): Mealie healthy, nothing on 8765, no MCP process.
  b. add-on on with a real API token: 8765 answers MCP initialize (serverInfo name "mealie") and tools/list
     returns more than 50 tools; the MCP runs as PUID 911, not root; the token is not in the logs.
     It also sets MEALIE_MCP_INSTRUCTIONS_FILE (a file on the data volume) and asserts the file's text is in
     initialize result.instructions, with an inline MEALIE_MCP_INSTRUCTIONS set to other text that must lose.
  c. add-on on, no token: Mealie healthy, 8765 closed, one clear error line.
  d. add-on on, dummy token: Mealie healthy, 8765 closed. Upstream checks the token against Mealie when it
     starts and exits on a rejected one, so a dummy token cannot serve; Mealie must stay up regardless.
  e. add-on on with the real token and only MEALIE_MCP_INSTRUCTIONS (inline): initialize returns that text.

Scenario b needs a token Mealie accepts, so a throwaway one is created in the scenario a database through
Mealie's first-run default account (masked in the log, never printed).
"""
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

MIN_TOOLS = 50
HEALTH_TIMEOUT = 300
MCP_TIMEOUT = 120
INSTRUCTIONS_TEXT = "Smoke test instructions.\nAsk before deleting anything."
INSTRUCTIONS_PATH = "/app/data/mcp-instructions.md"
MCP_HEADERS = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}


class Failure(Exception):
    pass


def docker(*args, check=True, timeout=120):
    result = subprocess.run(["docker", *args], capture_output=True, text=True, timeout=timeout)
    if check and result.returncode != 0:
        raise Failure(f"docker {args[0]} failed: {result.stderr.strip() or result.stdout.strip()}")
    return result


def parse_jsonrpc(body):
    """The MCP endpoint answers with plain JSON or a single server-sent event."""
    body = body.strip()
    if body.startswith("{"):
        return json.loads(body)
    for line in body.splitlines():
        if line.startswith("data:"):
            return json.loads(line[len("data:"):].strip())
    raise Failure(f"unrecognized MCP response: {body[:200]!r}")


def http(method, url, data=None, headers=None, timeout=15):
    request = urllib.request.Request(url, data=data, method=method, headers=headers or {})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.status, response.read().decode()


class Container:
    def __init__(self, image, volume, label, env):
        self.label = label
        self.name = f"mealie-mcp-smoke-{label}-{uuid.uuid4().hex[:8]}"
        args = ["run", "-d", "--name", self.name, "-v", f"{volume}:/app/data",
                "-p", "127.0.0.1::9000", "-p", "127.0.0.1::8765"]
        for key, value in env.items():
            args += ["-e", f"{key}={value}"]
        docker(*args, image)

    def host_port(self, container_port):
        out = docker("port", self.name, str(container_port)).stdout.strip().splitlines()[0]
        return int(out.rsplit(":", 1)[1])

    def running(self):
        return docker("inspect", "-f", "{{.State.Running}}", self.name, check=False).stdout.strip() == "true"

    def logs(self):
        result = docker("logs", self.name, check=False)
        return result.stdout + result.stderr

    def wait_healthy(self):
        deadline = time.time() + HEALTH_TIMEOUT
        while time.time() < deadline:
            if not self.running():
                raise Failure(f"[{self.label}] container exited early; logs:\n{self.logs()[-3000:]}")
            if docker("exec", self.name, "/app/healthcheck.sh", check=False).returncode == 0:
                return
            time.sleep(3)
        raise Failure(f"[{self.label}] Mealie not healthy after {HEALTH_TIMEOUT}s; logs:\n{self.logs()[-3000:]}")

    def port_open_inside(self, port):
        probe = f": </dev/tcp/127.0.0.1/{port}"
        return docker("exec", self.name, "bash", "-c", probe, check=False).returncode == 0

    def mcp_process_uids(self):
        script = (
            "for d in /proc/[0-9]*; do "
            "if tr '\\0' ' ' < $d/cmdline 2>/dev/null | grep -q 'mealie-mcp-serve[r]'; then "
            "awk '/^Uid:/{print $2}' $d/status; fi; done"
        )
        out = docker("exec", self.name, "bash", "-c", script).stdout.split()
        return sorted(set(out))

    def remove(self):
        docker("rm", "-f", self.name, check=False)


def expect(condition, message):
    if not condition:
        raise Failure(message)
    print(f"ok: {message}")


def get_api_token(container):
    base = f"http://127.0.0.1:{container.host_port(9000)}"
    form = urllib.parse.urlencode({"username": "changeme@example.com", "password": "MyPassword"}).encode()
    _, body = http("POST", f"{base}/api/auth/token", form,
                   {"Content-Type": "application/x-www-form-urlencoded"})
    access = json.loads(body)["access_token"]
    _, body = http("POST", f"{base}/api/users/api-tokens", json.dumps({"name": "smoke"}).encode(),
                   {"Content-Type": "application/json", "Authorization": f"Bearer {access}"})
    token = json.loads(body)["token"]
    print(f"::add-mask::{token}", flush=True)
    return token


def mcp_call(port, payload):
    status, body = http("POST", f"http://127.0.0.1:{port}/mcp", json.dumps(payload).encode(), MCP_HEADERS)
    return status, (parse_jsonrpc(body) if body.strip() else None)


def wait_for_mcp(container):
    port = container.host_port(8765)
    deadline = time.time() + MCP_TIMEOUT
    initialize = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
                  "params": {"protocolVersion": "2025-03-26", "capabilities": {},
                             "clientInfo": {"name": "smoke", "version": "0"}}}
    last = None
    while time.time() < deadline:
        try:
            return port, mcp_call(port, initialize)[1]
        except (urllib.error.URLError, ConnectionError, TimeoutError, OSError, Failure) as error:
            last = error
            time.sleep(3)
    raise Failure(f"[b] MCP did not answer on 8765 within {MCP_TIMEOUT}s ({last}); logs:\n{container.logs()[-3000:]}")


def scenario_a(image, volume):
    c = Container(image, volume, "a", {})
    try:
        c.wait_healthy()
        expect(True, "a: Mealie healthy with the add-on off")
        time.sleep(15)
        expect(not c.port_open_inside(8765), "a: nothing accepts connections on 8765")
        expect(c.mcp_process_uids() == [], "a: no MCP process running")
        token = get_api_token(c)
        expect(bool(token), "a: created a throwaway Mealie API token")
        return token
    finally:
        c.remove()


def write_instructions_file(image, volume):
    """Put the instructions file on the data volume before the container starts (world readable, as on Unraid)."""
    docker("run", "--rm", "-v", f"{volume}:/app/data", "-e", f"TEXT={INSTRUCTIONS_TEXT}",
           "--entrypoint", "bash", image, "-c",
           f"printf '%s\\n' \"$TEXT\" > {INSTRUCTIONS_PATH} && chmod 0644 {INSTRUCTIONS_PATH}")


def scenario_b(image, volume, token):
    write_instructions_file(image, volume)
    # The inline variable is set too, to a different text: the file must win.
    c = Container(image, volume, "b", {"MEALIE_MCP_ENABLE": "true", "MEALIE_MCP_API_KEY": token,
                                       "MEALIE_MCP_INSTRUCTIONS_FILE": INSTRUCTIONS_PATH,
                                       "MEALIE_MCP_INSTRUCTIONS": "inline text that must lose"})
    try:
        c.wait_healthy()
        expect(True, "b: Mealie healthy with the add-on on")
        port, init = wait_for_mcp(c)
        got = (init or {}).get("result", {}).get("instructions")
        expect(got == INSTRUCTIONS_TEXT, f"b: initialize returned the instructions from the file ({got!r})")
        name = (init or {}).get("result", {}).get("serverInfo", {}).get("name")
        expect(name == "mealie", f"b: initialize returned serverInfo name {name!r}")
        mcp_call(port, {"jsonrpc": "2.0", "method": "notifications/initialized"})
        _, listing = mcp_call(port, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        tools = listing["result"]["tools"]
        expect(len(tools) > MIN_TOOLS, f"b: tools/list returned {len(tools)} tools (need more than {MIN_TOOLS})")
        uids = c.mcp_process_uids()
        expect(uids == ["911"], f"b: MCP process runs as uid {uids} (want 911, not root)")
        expect(token not in c.logs(), "b: the token is not in the container logs")
        license_check = docker("exec", c.name, "test", "-s", "/licenses/mealie-mcp-server-LICENSE", check=False)
        expect(license_check.returncode == 0, "b: upstream MIT LICENSE is in the image")
    finally:
        c.remove()


def scenario_e(image, volume, token):
    c = Container(image, volume, "e", {"MEALIE_MCP_ENABLE": "true", "MEALIE_MCP_API_KEY": token,
                                       "MEALIE_MCP_INSTRUCTIONS": INSTRUCTIONS_TEXT})
    try:
        c.wait_healthy()
        _, init = wait_for_mcp(c)
        got = (init or {}).get("result", {}).get("instructions")
        expect(got == INSTRUCTIONS_TEXT, f"e: initialize returned the inline instructions ({got!r})")
        expect(INSTRUCTIONS_TEXT not in c.logs(), "e: the instructions text is not in the container logs")
    finally:
        c.remove()


def scenario_closed(image, volume, label, env, message, log_text):
    c = Container(image, volume, label, env)
    try:
        c.wait_healthy()
        expect(True, f"{label}: Mealie healthy")
        time.sleep(20)
        expect(not c.port_open_inside(8765), f"{label}: 8765 stays closed")
        logs = c.logs()
        expect(log_text in logs, message)
    finally:
        c.remove()


def main():
    if len(sys.argv) != 2:
        print(__doc__)
        return 2
    image = sys.argv[1]
    volume = f"mealie-mcp-smoke-{uuid.uuid4().hex[:8]}"
    docker("volume", "create", volume)
    try:
        token = scenario_a(image, volume)
        scenario_b(image, volume, token)
        scenario_e(image, volume, token)
        scenario_closed(image, volume, "c", {"MEALIE_MCP_ENABLE": "true"},
                        "c: a clear error line says the API key is missing", "MEALIE_MCP_API_KEY")
        scenario_closed(image, volume, "d", {"MEALIE_MCP_ENABLE": "true", "MEALIE_MCP_API_KEY": "dummy-key"},
                        "d: the MCP retries with backoff while Mealie keeps running", "restarting in")
    except Failure as failure:
        print(f"::error::{failure}")
        return 1
    finally:
        docker("volume", "rm", "-f", volume, check=False)
    print("smoke test passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
