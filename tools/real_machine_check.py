"""Local mode on a real machine, start to finish. The "real machines" workflow runs this on GitHub's own Mac and
Windows machines when a person starts it by hand; it can be run on any machine made for the purpose.

    python tools/real_machine_check.py

It uses the real home folder, the real login entry (a launch agent, a systemd user service, or the Windows startup
list) and a real service on 127.0.0.1. So run it only on a machine that is thrown away afterwards, or one where
Chronicle's local mode is not in use: it sets local mode up and removes it again. The store folder it leaves
behind is the one setup made; it is never deleted, here or anywhere.

What it checks, in order:
  1. setup makes the store folder, the token and the login entry, and the service answers
  2. the login entry is really there, as the system itself sees it
  3. the service takes the token, and refuses a request with none, one addressed to another name, and the
     token-in-the-address door
  4. a session can open the journal, write to it and read it back, over MCP; the bridge (chronicle mcp) and the
     hook commands work as a client on this machine runs them; chronicle local open gives a sign-in link that
     works once, whose cookie opens the journal and store pages and nothing else; and on a Mac and on Windows
     the machine's own browser, handed that link in a file only its owner can read, ends up signed in
  5. stop stops it, and the system does not start it again by itself
  6. start starts it again
  7. when the service dies, the system starts it again (macOS and Linux; Windows only starts it at login)
  8. remove takes the login entry away and stops the service, and the store is still there

The token is read from its file and used; it is never printed. Nor is a sign-in link: where a command shows one,
its code is left out of what is printed here. Exit status 0 when every check passed.
"""

from __future__ import annotations

import base64
import http.client
import json
import os
import re
import signal
import stat
import subprocess
import sys
import time
from pathlib import Path

HOME = Path.home()
STORE = HOME / ".chronicle"
LABEL = "parsica.chronicle"
UNIT = "parsica-chronicle.service"
RUN_VALUE = "ParsicaChronicle"
RETRY_SECONDS = 30              # as autostart.RETRY_SECONDS: how long the system waits before a restart
failures: list[str] = []


def has_login_manager() -> bool:
    """Whether this machine has what a login entry needs. A Mac and Windows always do; Linux does when the user
    has a systemd session, which a container usually lacks."""
    if sys.platform in ("darwin", "win32"):
        return True
    try:
        return subprocess.run(["systemctl", "--user", "show-environment"], capture_output=True).returncode == 0
    except OSError:
        return False


def check(what: str, passed: bool, detail: str = "") -> bool:
    print(f"{'PASS' if passed else 'FAIL'}  {what}" + (f"  ({detail})" if detail and not passed else ""), flush=True)
    if not passed:
        failures.append(what)
    return passed


def chronicle(*argv: str) -> tuple[int, str]:
    done = subprocess.run([sys.executable, "-m", "parsica_chronicle", "local", *argv], capture_output=True, text=True,
                          stdin=subprocess.DEVNULL, timeout=120)
    said = (done.stdout + done.stderr).strip()
    shown = re.sub(r"code=[\w-]+", "code=[left out here]", said)        # a sign-in link's code stays out of this log
    print(f"\n$ chronicle local {' '.join(argv)}  (exit {done.returncode})\n{shown}\n", flush=True)
    return done.returncode, said


def token() -> str:
    return (STORE / "local-token").read_text(encoding="utf-8").strip()


def port() -> int:
    return int(json.loads((STORE / "settings.json").read_text(encoding="utf-8"))["local"]["port"])


def call(method: str, path: str, *, auth: bool = True, host: str | None = None, body: dict | None = None):
    """One request to the service. Returns the status and the JSON body, or (0, {}) when nothing answers."""
    headers = {"Content-Type": "application/json"}
    if auth:
        headers["Authorization"] = f"Bearer {token()}"
    if host:
        headers["Host"] = host
    conn = http.client.HTTPConnection("127.0.0.1", port(), timeout=5)
    try:
        conn.request(method, path, body=json.dumps(body) if body is not None else None, headers=headers)
        reply = conn.getresponse()
        raw = reply.read()
    except OSError:
        return 0, {}
    finally:
        conn.close()
    try:
        return reply.status, json.loads(raw) if raw else {}
    except ValueError:
        return reply.status, {}


def up() -> bool:
    return call("GET", "/health")[0] == 200


def browse(path: str, cookie: str | None = None) -> tuple[int, str, bytes]:
    """One request as a browser makes it: no token, and the cookie when there is one. Returns the status, the
    cookie the answer set, and the body; (0, "", b"") when nothing answers."""
    headers = {"Accept": "text/html"}
    if cookie:
        headers["Cookie"] = cookie
    conn = http.client.HTTPConnection("127.0.0.1", port(), timeout=5)
    try:
        conn.request("GET", path, headers=headers)
        reply = conn.getresponse()
        return reply.status, reply.getheader("Set-Cookie") or "", reply.read()
    except OSError:
        return 0, "", b""
    finally:
        conn.close()


def browsers_signed_in() -> int:
    return int((call("GET", "/health")[1].get("sign_ins") or {}).get("browsers", -1))


def journal_pages_served() -> int:
    """How many times the service's log says it served the journal page."""
    try:
        return (STORE / "local.log").read_text(encoding="utf-8", errors="replace").count("GET /journal.md 200")
    except OSError:
        return 0


def wait(until, seconds: float) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if until():
            return True
        time.sleep(0.5)
    return until()


def login_entry_seen() -> tuple[bool, str]:
    """Whether the system itself knows the login entry, and by what it was asked."""
    if sys.platform == "darwin":
        done = subprocess.run(["launchctl", "print", f"gui/{os.getuid()}/{LABEL}"], capture_output=True, text=True)
        return done.returncode == 0, "launchctl print"
    if sys.platform == "win32":
        import winreg

        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Run") as key:
                value = str(winreg.QueryValueEx(key, RUN_VALUE)[0])
            return "parsica_chronicle local run" in value, "the Run key in the registry"
        except OSError:
            return False, "the Run key in the registry"
    done = subprocess.run(["systemctl", "--user", "is-enabled", UNIT], capture_output=True, text=True)
    return done.returncode == 0, "systemctl --user is-enabled"


def tool(name: str, arguments: dict, request_id: int) -> str:
    status, reply = call("POST", "/mcp", body={"jsonrpc": "2.0", "id": request_id, "method": "tools/call",
                                               "params": {"name": name, "arguments": arguments}})
    if status != 200:
        return ""
    return "".join(part.get("text", "") for part in (reply.get("result") or {}).get("content") or [])


def lists_every_tool(health: dict, tools: object) -> bool:
    """A tool list holds every tool the service counts on /health: the count is a whole number above zero, and the
    list holds exactly that many. A JSON true or false is never a count, though Python would take true for 1."""
    count = health.get("tools")
    return type(count) is int and count > 0 and isinstance(tools, list) and len(tools) == count


def direct_lists_every_tool(health: dict, reply: dict) -> bool:
    """tools/list over MCP, straight to the service, lists every tool it counts."""
    return lists_every_tool(health, (reply.get("result") or {}).get("tools"))


def bridge_passes_the_tool_list(health: dict, answers: list) -> bool:
    """The bridge answered initialize as chronicle, then passed on a tool list holding every tool the service
    counts: the same check as the direct one."""
    return (len(answers) == 2 and (answers[0].get("result") or {}).get("serverInfo", {}).get("name") == "chronicle"
            and lists_every_tool(health, (answers[1].get("result") or {}).get("tools")))


def main() -> int:
    print(f"Machine: {sys.platform}, Python {sys.version.split()[0]}, home {HOME}\n", flush=True)
    keeps_it_up = sys.platform != "win32"

    # 1. setup
    code, said = chronicle("setup")
    check("setup ends well", code == 0, said[-300:])
    check("setup asked nothing, with no one there to answer", "Your choice" not in said)
    if not (STORE / "local-token").exists():
        print("\nSetup made no token, so nothing after it can be checked.")
        return 1
    check("the store folder is there", STORE.is_dir())
    if os.name == "posix" and STORE.is_dir():
        check("only its owner can read the store folder", stat.S_IMODE(STORE.stat().st_mode) == 0o700)
        check("only its owner can read the token file", stat.S_IMODE((STORE / "local-token").stat().st_mode) == 0o600)
    check("setup did not show the token", (STORE / "local-token").exists() and token() not in said)
    check("the settings file does not hold the token",
          token() not in (STORE / "settings.json").read_text(encoding="utf-8"))
    seen = False
    if has_login_manager():
        check("setup wrote a login entry", re.search(r"Starts at login\s+yes", said) is not None, said)

        # 2. the login entry, as the system sees it
        seen, how = login_entry_seen()
        check(f"the system knows the login entry ({how})", seen)
    else:
        print("SKIP  the login entry: this machine has no systemd user session, so there is none to write",
              flush=True)
        check("setup says why there is no login entry", "no systemd user session" in said, said)

    # 3. the doors
    if not check("the service answers with the token", wait(up, 20)):
        log = STORE / "local.log"
        ends = log.read_text(encoding="utf-8", errors="replace")[-3000:] if log.exists() else "(there is no log)"
        print(f"\nThe service does not answer, so nothing after this can be checked. Its log ends:\n{ends or '(empty)'}")
        return 1
    status, health = call("GET", "/health")
    check("it says it is a local service", health.get("local") is True)
    check("no token, no answer (401)", call("GET", "/health", auth=False)[0] == 401)
    check("a request addressed to another name is refused (403)",
          call("GET", "/health", host=f"evil.example:{port()}")[0] == 403)
    check("the token-in-the-address door is not there (404)", call("GET", f"/t/{token()}/health", auth=False)[0] == 404)

    # 4. the journal, over MCP
    init = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
            "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                       "clientInfo": {"name": "real-machine-check", "version": "1"}}}
    status, reply = call("POST", "/mcp", body=init)
    check("MCP initialize", status == 200 and (reply.get("result") or {}).get("serverInfo", {}).get("name") == "chronicle")
    status, reply = call("POST", "/mcp", body={"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
    # How many tools there are is the service's own count, on /health. A number written here went stale each time
    # a tool was added.
    listed = (reply.get("result") or {}).get("tools")
    check("every tool the service counts is listed", direct_lists_every_tool(health, reply),
          f"{len(listed) if isinstance(listed, list) else 'no list'} listed, {health.get('tools')!r} counted on /health")
    opened = tool("memory_open", {"subject": "real-machine-check", "surface": "code"}, 3)
    found = re.search(r"Session (s_[a-z0-9]+)", opened)
    session = found.group(1) if found else ""
    check("memory_open gives a session", bool(session), opened[:200])
    marker = f"real machine check {int(time.time())}"
    wrote = tool("journal_write", {"session": session, "kind": "checkpoint", "subject": "real-machine-check",
                                   "text": f"Done: {marker}", "gist": "A check on a real machine",
                                   "keywords": ["check"], "search_queries": ["Was local mode checked on a real machine?"]}, 4)
    check("journal_write writes", "written" in wrote, wrote[:200])
    check("journal_read reads it back", marker in tool("journal_read", {"session": session,
                                                                         "subject": "real-machine-check"}, 5))

    # the bridge and the hooks, as a client on this machine runs them
    asked = (json.dumps(init) + "\n" + json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}) + "\n").encode()
    try:
        client = subprocess.run([sys.executable, "-m", "parsica_chronicle", "mcp"], input=asked, capture_output=True,
                                timeout=60)
        answers = [json.loads(answer) for answer in client.stdout.splitlines() if answer.strip()]
    except (subprocess.TimeoutExpired, ValueError) as exc:
        client, answers = None, []
        check("the bridge answers over stdio", False, type(exc).__name__)
    if client is not None:
        check("the bridge answers each message on a line of its own", len(answers) == 2, repr(client.stdout[:200]))
        check("the bridge passes initialize and the tool list on", bridge_passes_the_tool_list(health, answers))
        check("the bridge ends when the client closes, and says nothing else",
              client.returncode == 0 and client.stderr == b"" and token().encode() not in client.stdout)
    hooked = {"session_id": "real-machine-check-session", "cwd": str(HOME / "real-machine-check")}
    start = subprocess.run([sys.executable, "-m", "parsica_chronicle", "hook", "start"], capture_output=True, timeout=60,
                           input=json.dumps({**hooked, "hook_event_name": "SessionStart", "source": "startup"}).encode())
    try:
        context = json.loads(start.stdout)["hookSpecificOutput"]["additionalContext"]
    except (ValueError, KeyError):
        context = ""
    check("a session start hook prints the journal", start.returncode == 0 and "Chronicle session" in context,
          repr(start.stdout[:200]))
    turn = subprocess.run([sys.executable, "-m", "parsica_chronicle", "hook", "turn"], capture_output=True, timeout=60,
                          input=json.dumps({**hooked, "hook_event_name": "UserPromptSubmit",
                                            "prompt": "A prompt from the real machine check"}).encode())
    check("a turn hook prints nothing and ends with status 0", (turn.returncode, turn.stdout, turn.stderr) == (0, b"", b""))
    check("the turn was kept", call("GET", "/health")[1].get("stats", {}).get("counts", {}).get("turns") == 1)

    # a time zone other than UTC: Windows ships no time zone data, so this is the tzdata package doing its work
    zoned = subprocess.run([sys.executable, "-m", "parsica_chronicle", "stats", "--store", str(STORE)],
                           capture_output=True, text=True, timeout=60,
                           env={**os.environ, "CHRONICLE_TIMEZONE": "Asia/Tokyo"})
    check("a time zone other than UTC is taken on this machine", zoned.returncode == 0, zoned.stderr[-300:])

    # the journal page in a browser: a sign-in link that works once, and the cookie it gives
    code, said = chronicle("open", "--no-browser")
    links = re.findall(rf"http://127\.0\.0\.1:{port()}(/local/enter\?code=[\w-]+)", said)
    check("open gives one sign-in link, and neither it nor anything else shows the token",
          code == 0 and len(links) == 1 and token() not in said)
    if links:
        status, given, _body = browse(links[0])
        check("the link signs a browser in", status == 200 and given.startswith(f"chronicle_local_{port()}="),
              f"status {status}")
        check("its cookie is one no script can read and no other site can make the browser send",
              "httponly" in given.lower() and "samesite=strict" in given.lower())
        cookie = given.split(";")[0]
        status, _given, page = browse("/journal.md", cookie)
        check("the cookie opens the journal page", status == 200 and page.lstrip().lower().startswith(b"<!doctype html"))
        check("the cookie opens the store pages", browse("/store", cookie)[0] == 200)
        check("the cookie opens nothing else", browse("/health", cookie)[0] == 401)
        check("the link works once", browse(links[0])[0] == 403)
    check("without the cookie the journal page stays shut", browse("/journal.md")[0] == 401)
    signed_in = http.client.HTTPConnection("127.0.0.1", port(), timeout=5)
    try:
        login = base64.b64encode(f"anyone:{token()}".encode()).decode()
        signed_in.request("GET", "/journal.md", headers={"Authorization": f"Basic {login}", "Accept": "text/html"})
        page = signed_in.getresponse()
        check("any name and the token as the password still open the journal page",
              page.status == 200 and page.read().lstrip().lower().startswith(b"<!doctype html"))
    except OSError as exc:
        check("any name and the token as the password still open the journal page", False, type(exc).__name__)
    finally:
        signed_in.close()

    # the machine's own browser, handed the link in a file. A Mac and Windows only: elsewhere the link is the address.
    if sys.platform in ("darwin", "win32"):
        from parsica_chronicle import local as local_mode

        program = local_mode._mac_browser() if sys.platform == "darwin" else local_mode._windows_browser()
        check("this machine says which program opens web addresses", bool(program))
        print(f"      that program: {program}", flush=True)
        before, served = browsers_signed_in(), journal_pages_served()
        code, said = chronicle("open")
        check("open says it opened the journal in the browser, signed in",
              code == 0 and "Opening the journal in your browser, signed in" in said and "code=" not in said)
        handed = STORE / "sign-in.html"
        if check("the link was handed over in a file in the store folder", handed.is_file()):
            if sys.platform == "darwin":
                check("only its owner can read that file", stat.S_IMODE(handed.stat().st_mode) == 0o600,
                      oct(stat.S_IMODE(handed.stat().st_mode)))
        check("the browser followed the link and was signed in", wait(lambda: browsers_signed_in() == before + 1, 45),
              f"browsers signed in: {before} before, {browsers_signed_in()} now")
        check("the signed-in browser was then given the journal page", wait(lambda: journal_pages_served() > served, 20))
    else:
        print("SKIP  the browser handed a file: on this kind of machine the link is the address instead", flush=True)

    # 5. stop
    code, said = chronicle("stop")
    check("stop ends well", code == 0)
    check("the service has stopped", not up())
    if keeps_it_up and seen:
        print(f"Waiting {RETRY_SECONDS + 8} seconds to see that the system does not start it again...", flush=True)
        time.sleep(RETRY_SECONDS + 8)
        check("the system left a stopped service stopped", not up())

    # 6. start
    code, said = chronicle("start")
    check("start ends well", code == 0, said[-300:])
    check("the service answers again", wait(up, 20))

    # 7. a service that dies
    pid = call("GET", "/health")[1].get("pid")
    if check("the service names its process", isinstance(pid, int)):
        try:
            os.kill(pid, signal.SIGTERM if sys.platform == "win32" else signal.SIGKILL)
        except OSError as exc:
            check("the service could be ended, to stand in for a crash", False, type(exc).__name__)
        check("the service is gone after it was ended", wait(lambda: not up(), 10))
        if keeps_it_up and seen:
            print(f"Waiting up to {RETRY_SECONDS + 20} seconds for the system to start it again...", flush=True)
            check("the system started the dead service again", wait(up, RETRY_SECONDS + 20))
        else:
            check("with nothing keeping it up, start brings it back", chronicle("start")[0] == 0 and wait(up, 20))

    # 8. remove
    code, said = chronicle("remove")
    check("remove ends well", code == 0, said[-300:])
    check("the service has stopped", wait(lambda: not up(), 15))
    check("the system no longer knows the login entry", not login_entry_seen()[0])
    check("the store is still there", (STORE / "chronicle.db").exists() and (STORE / "local-token").exists())
    code, said = chronicle("status")
    check("status says it is not running", code == 1 and "Running" in said)

    print()
    if failures:
        print(f"{len(failures)} check(s) failed:")
        for failure in failures:
            print(f"  {failure}")
        return 1
    print("Every check passed.")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    finally:
        # Whatever happened, leave no service and no login entry behind on this machine.
        subprocess.run([sys.executable, "-m", "parsica_chronicle", "local", "remove"], capture_output=True,
                       stdin=subprocess.DEVNULL, timeout=60)
