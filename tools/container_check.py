"""The container, start to finish, on a machine with Docker. The "container" workflow runs this on GitHub's own Linux
machine for every push and pull request, and it runs the same on any machine with Docker.

    python tools/container_check.py                 build the image from the Dockerfile, then check it
    python tools/container_check.py --image NAME    check an image that is already built, and keep it

It runs the image as a hosting service does: the store on a volume that outlives the container, and given to root
at first, as a new disk is; the token in the environment; the port in PORT. Then, in order:

  1. the service answers on its port with the token, and without it gets nothing: not /health, not /backup, not the
     door with the token in the address
  2. the service, the store folder and the store belong to the account the container runs the service as, not root
  3. a session writes to the journal over MCP and reads it back
  4. chronicle backup, run in the container as a person runs it in a hosting service's shell, makes a copy that
     belongs to that account too
  5. GET /backup hands over a whole store that holds what was written, and the download is written down
  6. the container is removed and a new one started on the same volume: what was written is still there
  7. chronicle restore names the copy from step 4, and at the next start that copy is back and the store it replaced
     is set aside
  8. the token is in none of the containers' logs

It makes its own token, hands it to Docker through the environment and never prints it. The containers, the volume
and an image it built are removed at the end, whatever happened. Exit status 0 when every check passed.
"""

from __future__ import annotations

import argparse
import http.client
import json
import os
import re
import secrets
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
from contextlib import closing
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ACCOUNT = "chronicle"                   # the account the Dockerfile runs the service as
UID = "10001"
failures: list[str] = []


def check(what: str, passed: bool, detail: str = "") -> bool:
    print(f"{'PASS' if passed else 'FAIL'}  {what}" + (f"\n      {detail}" if detail and not passed else ""),
          flush=True)
    if not passed:
        failures.append(what)
    return passed


def docker(*argv: str, timeout: float = 120, env: dict | None = None) -> tuple[int, str]:
    """Run one docker command. Returns its exit status and what it said, out and err together."""
    try:
        done = subprocess.run(["docker", *argv], capture_output=True, text=True, timeout=timeout,
                              env={**os.environ, **(env or {})})
    except subprocess.TimeoutExpired:
        return 124, f"docker {argv[0]} did not finish within {timeout:.0f} seconds"
    return done.returncode, (done.stdout + done.stderr).strip()


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


class Service:
    """One container of the image, and how to ask the service in it."""

    def __init__(self, image: str, volume: str, token: str, port: int):
        self.image, self.volume, self.token, self.port = image, volume, token, port
        self.name = ""
        self.logs = ""

    def start(self, name: str) -> bool:
        # The token goes to Docker through the environment, by name only, so it is on no command line.
        code, said = docker("run", "--detach", "--name", name, "--network", "host", "--env", f"PORT={self.port}",
                            "--env", "CHRONICLE_TOKENS", "--volume", f"{self.volume}:/data", self.image,
                            env={"CHRONICLE_TOKENS": self.token})
        self.name = name
        return check(f"a container starts ({name})", code == 0, said[-400:])

    def call(self, method: str, path: str, *, body: dict | None = None, token: str | None = "",
             raw: bool = False) -> tuple[int, object]:
        headers = {"Content-Type": "application/json"}
        given = self.token if token == "" else token
        if given:
            headers["Authorization"] = f"Bearer {given}"
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
        try:
            conn.request(method, path, body=json.dumps(body) if body is not None else None, headers=headers)
            reply = conn.getresponse()
            data = reply.read()
        except (OSError, http.client.HTTPException):
            return 0, None
        finally:
            conn.close()
        if raw:
            return reply.status, (data, dict(reply.getheaders()))
        try:
            return reply.status, json.loads(data.decode("utf-8")) if data else None
        except ValueError:
            return reply.status, data.decode("utf-8", "replace")

    def up(self, seconds: float = 60) -> bool:
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            status, health = self.call("GET", "/health")
            if status == 200 and isinstance(health, dict) and health.get("service") == "chronicle":
                return True
            time.sleep(0.5)
        return False

    def tool(self, name: str, arguments: dict, request_id: int) -> str:
        status, reply = self.call("POST", "/mcp", body={"jsonrpc": "2.0", "id": request_id, "method": "tools/call",
                                                        "params": {"name": name, "arguments": arguments}})
        if status != 200 or not isinstance(reply, dict):
            return ""
        return "".join(part.get("text", "") for part in (reply.get("result") or {}).get("content") or [])

    def session(self) -> str:
        init = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
                "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                           "clientInfo": {"name": "container-check", "version": "1"}}}
        self.call("POST", "/mcp", body=init)
        opened = self.tool("memory_open", {"subject": "container-check", "surface": "code"}, 2)
        found = re.search(r"Session (s_[a-z0-9]+)", opened)
        return found.group(1) if found else ""

    def write(self, session: str, marker: str, request_id: int) -> str:
        return self.tool("journal_write", {"session": session, "kind": "checkpoint", "subject": "container-check",
                                           "text": f"Done: {marker}", "gist": "A check of the container",
                                           "keywords": ["check"],
                                           "search_queries": ["Was the container checked?"]}, request_id)

    def journal(self, session: str, request_id: int) -> str:
        return self.tool("journal_read", {"session": session, "subject": "container-check", "limit": 50}, request_id)

    def run(self, *argv: str) -> tuple[int, str]:
        """A command in the running container, as a person runs it in a hosting service's shell: as root."""
        return docker("exec", self.name, *argv)

    def stop(self) -> None:
        code, said = docker("logs", self.name)
        self.logs += said if code == 0 else ""
        docker("rm", "--force", self.name)


def main() -> int:
    parser = argparse.ArgumentParser(description="Build the container and check it, start to finish.")
    parser.add_argument("--image", help="an image already built: check it and keep it")
    args = parser.parse_args()
    run_id = secrets.token_hex(4)
    image = args.image or f"chronicle-check:{run_id}"
    volume = f"chronicle-check-{run_id}"
    token = secrets.token_urlsafe(36)
    services: list[Service] = []
    try:
        if not args.image:
            print(f"Building the image from {ROOT / 'Dockerfile'}", flush=True)
            code, said = docker("build", "--tag", image, str(ROOT), timeout=1200)
            if not check("the image builds", code == 0, said[-1500:]):
                return 1
        if not check("a volume for the store", docker("volume", "create", volume)[0] == 0):
            return 1
        # A hosting service's new disk is root's. The container has to hand it over itself.
        code, said = docker("run", "--rm", "--volume", f"{volume}:/data", "--entrypoint", "chown", image,
                            "root:root", "/data")
        check("the new volume is given to root, as a new disk is", code == 0, said)

        # 1. the doors
        first = Service(image, volume, token, free_port())
        services.append(first)
        if not first.start(f"chronicle-check-{run_id}-1") or not check("the service answers with the token",
                                                                       first.up()):
            print(docker("logs", first.name)[1][-3000:])
            return 1
        status, health = first.call("GET", "/health")
        check("it says it is not a local service", isinstance(health, dict) and health.get("local") is False)
        check("it makes a copy a day by itself", isinstance(health, dict)
              and (health.get("backups") or {}).get("policy") == "rolling", json.dumps(health)[:300])
        check("no token, no answer (401)", first.call("GET", "/health", token=None)[0] == 401)
        check("a wrong token, no answer (401)", first.call("GET", "/health", token="x" * 43)[0] == 401)
        check("no token, no copy (401)", first.call("GET", "/backup", token=None)[0] == 401)
        check("never the token in the address (404)", first.call("GET", f"/t/{token}/backup", token=None)[0] == 404)
        check("no door at all with the token in the address (404)",
              first.call("GET", f"/t/{token}/health", token=None)[0] == 404)

        # 2. who it runs as
        code, said = first.run("cat", "/proc/1/status")
        uids = re.search(r"(?m)^Uid:\s+(.*)$", said)
        check("the service runs as the container's own account, not root",
              code == 0 and uids is not None and set(uids.group(1).split()) == {UID}, uids.group(0) if uids else said)
        code, said = first.run("stat", "-c", "%U", "/data", "/data/chronicle.db")
        check("the store folder and the store are that account's", code == 0 and said.split() == [ACCOUNT, ACCOUNT],
              said)

        # 3. the journal
        session = first.session()
        check("memory_open gives a session", bool(session))
        kept = f"kept by the container check {run_id}"
        check("journal_write writes", "written" in first.write(session, kept, 10))
        check("journal_read reads it back", kept in first.journal(session, 11))

        # 4. a copy asked for in the hosting service's shell
        code, said = first.run("chronicle", "backup")
        made = re.search(r"(chronicle-\S+-asked\.db)", said)
        check("chronicle backup makes a copy", code == 0 and made is not None, said)
        if made:
            code, owner = first.run("stat", "-c", "%U %a", f"/data/backups/{made.group(1)}")
            check("the copy is that account's, and only it can read it", owner.split() == [ACCOUNT, "600"], owner)

        # 5. a copy over the network
        status, got = first.call("GET", "/backup", raw=True)
        body, headers = got if isinstance(got, tuple) else (b"", {})
        saved = Path(tempfile.mkdtemp(prefix="chronicle-check-")) / "downloaded.db"
        saved.write_bytes(body)
        try:
            with closing(sqlite3.connect(saved)) as conn:
                whole = conn.execute("PRAGMA quick_check").fetchone()[0] == "ok"
                held = [text for (text,) in conn.execute("SELECT text FROM journal")]
        except sqlite3.Error as exc:
            whole, held = False, [type(exc).__name__]
        check("GET /backup hands over a whole store", status == 200 and whole, f"status {status}")
        check("the copy holds what was written", any(kept in text for text in held))
        check("the copy comes as a file to save", "attachment" in headers.get("content-disposition", "")
              and headers.get("cache-control") == "no-store", json.dumps(headers))
        code, said = first.run("cat", "/data/downloads.log")
        lines = [json.loads(line) for line in said.splitlines() if line.startswith("{")] if code == 0 else []
        check("the download is written down, with when and how big", len(lines) == 1
              and sorted(lines[0]) == ["at", "bytes"] and lines[0]["bytes"] == len(body), said)

        # 6. a new container on the same volume
        later = f"written after the copy {run_id}"
        check("a second entry is written", "written" in first.write(session, later, 12))
        first.stop()
        second = Service(image, volume, token, free_port())
        services.append(second)
        if not second.start(f"chronicle-check-{run_id}-2") or not check("the new container's service answers",
                                                                        second.up()):
            return 1
        session = second.session()
        read = second.journal(session, 20)
        check("what was written is still there", kept in read and later in read)

        # 7. a restore
        if made:
            code, said = second.run("chronicle", "restore", made.group(1))
            check("chronicle restore names the copy to put back", code == 0
                  and "puts it back the next time it starts" in said, said)
            code, said = docker("restart", second.name)
            check("the container starts again", code == 0 and second.up(), said)
            session = second.session()
            read = second.journal(session, 30)
            check("the copy is back: what it held is there, and what came after it is not",
                  kept in read and later not in read, read[:300])
            code, said = second.run("sh", "-c", "ls /data/set-aside/*/")
            check("the store it replaced is set aside, not deleted", code == 0 and "chronicle.db" in said, said)
            code, said = second.run("chronicle", "restore", "--list")
            check("chronicle restore says which copy was put back", f"The last copy put back: {made.group(1)}" in said,
                  said)
        second.stop()

        # 8. the logs
        logs = "".join(service.logs for service in services)
        check("the containers wrote a log", "starting in a container" in logs)
        check("the token is in none of the logs", token not in logs)
    finally:
        for service in services:
            if service.name:
                docker("rm", "--force", service.name)
        docker("volume", "rm", "--force", volume)
        if not args.image:
            docker("rmi", "--force", image)
    print()
    if failures:
        print(f"{len(failures)} check(s) failed:")
        for failure in failures:
            print(f"  {failure}")
        return 1
    print("Every check passed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
