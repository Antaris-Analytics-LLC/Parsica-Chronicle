"""Steps the release tests run in a process of their own, with one version's code on the path: this version's, or
the last release's own (test_releases.py). So everything here keeps to what both versions have.

    python tests/release_steps.py version
    python tests/release_steps.py write FOLDER KEYS
    python tests/release_steps.py check FOLDER KEYS
    python tests/release_steps.py resave FOLDER KEYS

write does in FOLDER what a person does with a version: each setting command, a start, connectors that connect, a
copy made and put back, and a last start. It then writes down, in KEYS, the token and every connector's key, each
with whether it opened the service at that last start.

check starts the version on the path on that folder, and holds every key to what was written down: one that
opened the service still does, and one that had ended still opens nothing. It exits 1 when one differs.

resave does in FOLDER what a person does who goes on to another provider with the version on the path: names it
with a model, and switches the background work off again.

KEYS is a file outside the tree, made new for each run and removed after it. No step prints a key or the token.
"""

from __future__ import annotations

import base64
import hashlib
import json
import secrets
import sys
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

HOST = "chronicle.example.com"
REDIRECT = "https://chatgpt.com/connector_platform_oauth_redirect"
PING = {"jsonrpc": "2.0", "id": 1, "method": "ping"}
# The background work's setting commands, one of each, ending with the work switched off: a service with the work
# on does not start without the provider's key, and no test holds one. key is left out: it needs a keychain.
SETTINGS = (["provider", "anthropic"], ["model", "claude-haiku-4-5"], ["fallbacks", "claude-sonnet-4-6"],
            ["effort", "low"], ["price", "1", "5"], ["address", "--provider", "ollama", "http://127.0.0.1:11434"],
            ["copies", "off"], ["provider", "none"])
# Another provider and a model of its own, and off again (resave).
RESAVED = (["provider", "openai", "--model", "a-model-of-openais"], ["provider", "none"])


def environment(folder: Path, token: str) -> dict[str, str]:
    return {"CHRONICLE_STORE_PATH": str(folder), "CHRONICLE_TOKENS": token, "CHRONICLE_HOST": HOST}


def started(folder: Path, token: str):
    """The service of the version on the path, started on the folder: its app, for a test client to enter."""
    from parsica_chronicle.app import create_app
    from parsica_chronicle.config import load

    return create_app(load(environment(folder, token)))


def connect(client, name: str, token: str) -> str:
    """One connector through the door: it registers, the approval page approves it with the token, and it gets its
    keys. Returns its access key."""
    reg = client.post("/oauth/register", json={"client_name": name, "redirect_uris": [REDIRECT],
                                                "token_endpoint_auth_method": "none"})
    assert reg.status_code == 201, reg.status_code
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).decode("ascii").rstrip("=")
    asked = {"response_type": "code", "client_id": reg.json()["client_id"], "redirect_uri": REDIRECT,
             "code_challenge": challenge, "code_challenge_method": "S256", "state": "xyz", "scope": "journal"}
    assert client.get("/oauth/authorize", params=asked).status_code == 200
    approved = client.post("/oauth/authorize", data={**asked, "password": token, "decision": "approve"})
    assert approved.status_code == 302, approved.status_code
    code = parse_qs(urlsplit(approved.headers["location"]).query)["code"][0]
    keys = client.post("/oauth/token", data={"grant_type": "authorization_code", "code": code,
                                             "code_verifier": verifier, "client_id": reg.json()["client_id"],
                                             "redirect_uri": REDIRECT})
    assert keys.status_code == 200, keys.status_code
    return keys.json()["access_token"]


def opens(client, key: str) -> bool:
    return client.post("/mcp", json=PING, headers={"Authorization": f"Bearer {key}"}).status_code == 200


def no_installs() -> None:
    try:                                    # a version that installs a provider's package when one is picked
        from parsica_chronicle import extras    # installs none here: these steps are about what is written
        extras.install = lambda wanted: (True, "")
    except ImportError:
        pass


def resave(folder: Path, _keys_file: Path) -> int:
    from parsica_chronicle.__main__ import main as command

    no_installs()
    for words in RESAVED:
        assert command([*words, "--store", str(folder)]) == 0, words
    return 0


def write(folder: Path, keys_file: Path) -> int:
    from parsica_chronicle import backup, local, oauth
    from parsica_chronicle.__main__ import main as command
    from parsica_chronicle.store import SCHEMA_VERSION
    from starlette.testclient import TestClient

    no_installs()
    token = secrets.token_urlsafe(32)
    folder.mkdir(parents=True)
    local.keep_token(folder, "file", given=token)
    local.save_choices(folder, backups="rolling")
    for words in SETTINGS:
        assert command([*words, "--store", str(folder)]) == 0, words
    keys: dict[str, str] = {}
    app = started(folder, token)
    with TestClient(app, follow_redirects=False) as client:                 # a start, and three connectors
        for name in ("ChatGPT", "Claude", "Ended by hand"):
            keys[name] = connect(client, name, token)
        [grant] = [g["id"] for g in oauth.grants(app.state.store) if g["client_name"] == "Ended by hand"]
        assert oauth.revoke_grant(app.state.store, grant)
    copy = backup.make(folder, backup.asked_name(datetime.now(timezone.utc)))   # a copy, and one more connector
    with TestClient(started(folder, token), follow_redirects=False) as client:
        keys["Approved since the copy"] = connect(client, "Approved since the copy", token)
    backup.ask_restore(folder, copy.name, SCHEMA_VERSION)                    # the copy put back, by the next start
    with TestClient(started(folder, token), follow_redirects=False) as client:
        assert opens(client, token)
        found = [{"name": name, "key": key, "opens": opens(client, key)} for name, key in keys.items()]
    assert backup.restore_state(folder)["last"]["copy"] == copy.name
    assert any(one["opens"] for one in found) and not all(one["opens"] for one in found), "one of each is wanted"
    keys_file.write_text(json.dumps({"token": token, "connectors": found}), encoding="utf-8")
    for one in found:
        print(f"{one['name']}: {'opens the service' if one['opens'] else 'opens nothing'}")
    return 0


def check(folder: Path, keys_file: Path) -> int:
    from starlette.testclient import TestClient

    held = json.loads(keys_file.read_text(encoding="utf-8"))
    wrong = 0
    with TestClient(started(folder, held["token"]), follow_redirects=False) as client:
        if not opens(client, held["token"]):
            print("the token: opens nothing, and it did before")
            wrong += 1
        for one in held["connectors"]:
            now = opens(client, one["key"])
            same = now == one["opens"]
            wrong += not same
            print(f"{one['name']}: {'opens the service' if now else 'opens nothing'}, "
                  f"{'as before' if same else 'and NOT as before'}")
    return 1 if wrong else 0


def main(argv: list[str]) -> int:
    import parsica_chronicle

    if argv == ["version"]:
        print(parsica_chronicle.__version__)
        return 0
    if len(argv) == 3 and argv[0] in ("write", "check", "resave"):
        return {"write": write, "check": check, "resave": resave}[argv[0]](Path(argv[1]), Path(argv[2]))
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
