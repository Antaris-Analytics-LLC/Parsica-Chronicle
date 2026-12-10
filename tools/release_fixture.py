"""Makes the folder the suite keeps of a release: its store, its settings and its keys, written by that release's
own code. Run once, when a version is exported, with a copy of that version's code first on the path:

    PYTHONPATH=/a/copy/of/that/release/src python tools/release_fixture.py tests/releases/v1.0.0b1

tests/test_releases.py then starts every later version on what this wrote, and checks that each key still works
and that nothing asks for the token. That is the promise an update keeps: it ends no key.

What it writes, and nothing in it was ever a key of a real store:

    store.sql        the store as text that makes it again (as_text below), with four connectors' keys in it
    settings.json    the settings file, as that release's own commands wrote it
    fixture.json     what the folder holds: the release, when it was made, the names the service was started
                     with, and each connector's keys by number

Every random value the release's code asks for comes from made_up() below and not from the system. So the test
works each key out again from its number, and no key is written down anywhere: the store holds only their hashes,
as every Chronicle store does. The one record and the one journal entry carry ids from the made-up ones the tree
check knows (tools/check_tree.py, FIXTURE_IDS).

The release's code does all the writing: its service is started, its approval page approves each connector, its
own functions keep the token and the settings. Two things are then set by hand, because no release can be asked
to wait three months: one connector's last call is put 89 days back, and another's 200.
"""

from __future__ import annotations

import base64
import hashlib
import json
import secrets
import sqlite3
import sys
import tempfile
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

HOST = "chronicle.example.com"
REDIRECT = "https://chatgpt.com/connector_platform_oauth_redirect"
PING = {"jsonrpc": "2.0", "id": 1, "method": "ping"}
RECORD_ID, JOURNAL_ID = "0123456789", "0000000000"      # after r_ and j_: two of check_tree's FIXTURE_IDS
# The connectors, in the order they connect: the name, how many days back its last call is put, and whether it
# is ended by hand, from the command line's own function.
CONNECTORS = (("ChatGPT", 0, False), ("Claude", 89, False), ("An old connector", 200, False),
              ("Ended by hand", 0, True))


def made_up(release: str, number: int, length: int = 43) -> str:
    """The made-up value with this number, for this release: letters a key is made of, and always the same ones.
    tests/test_releases.py has the same few lines, and finds each value's hash in the store."""
    text = ""
    part = 0
    while len(text) < length:
        seed = f"Parsica Chronicle {release}, a made-up value for the release tests: {number}.{part}"
        text += base64.urlsafe_b64encode(hashlib.sha256(seed.encode("utf-8")).digest()).decode("ascii").rstrip("=")
        part += 1
    return text[:length]


class MadeUp:
    """What stands in for the system's random values while the release's code runs: each one numbered, so that
    fixture.json can say which number became which key."""

    def __init__(self, release: str) -> None:
        self.release = release
        self.count = 0
        self.next_id: list[str] = []        # what the next ten-letter ids are, where the tree check has to know them

    def number(self) -> int:
        self.count += 1
        return self.count

    def urlsafe(self, nbytes: int | None = None) -> str:
        return made_up(self.release, self.number(), -(-(nbytes or 32) * 4 // 3))

    def hex(self, nbytes: int | None = None) -> str:
        nbytes = nbytes or 32
        if nbytes == 5 and self.next_id:
            return self.next_id.pop(0)
        return hashlib.sha256(made_up(self.release, self.number()).encode("ascii")).hexdigest()[:nbytes * 2]


def pkce(values: MadeUp) -> tuple[str, str]:
    verifier = values.urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).decode("ascii").rstrip("=")
    return verifier, challenge


def connect(client, values: MadeUp, name: str, token: str) -> dict[str, int]:
    """One connector through the release's own door: it registers, the approval page approves it with the token,
    and it gets its keys. Returns the numbers its access key and its refresh key were made with."""
    reg = client.post("/oauth/register", json={"client_name": name, "redirect_uris": [REDIRECT],
                                                "token_endpoint_auth_method": "none"})
    assert reg.status_code == 201, reg.text
    verifier, challenge = pkce(values)
    asked = {"response_type": "code", "client_id": reg.json()["client_id"], "redirect_uri": REDIRECT,
             "code_challenge": challenge, "code_challenge_method": "S256", "state": "xyz", "scope": "journal"}
    assert client.get("/oauth/authorize", params=asked).status_code == 200
    approved = client.post("/oauth/authorize", data={**asked, "password": token, "decision": "approve"})
    assert approved.status_code == 302, approved.text
    code = parse_qs(urlsplit(approved.headers["location"]).query)["code"][0]
    before = values.count
    keys = client.post("/oauth/token", data={"grant_type": "authorization_code", "code": code,
                                             "code_verifier": verifier, "client_id": reg.json()["client_id"],
                                             "redirect_uri": REDIRECT})
    assert keys.status_code == 200, keys.text
    made = {made_up(values.release, number): number for number in range(before + 1, values.count + 1)}
    access, refresh = keys.json()["access_token"], keys.json()["refresh_token"]
    used = client.post("/mcp", json=PING, headers={"Authorization": f"Bearer {access}"})
    assert used.status_code == 200, used.text
    return {"access": made[access], "refresh": made[refresh]}


def put_back(database: Path, client_name: str, days: int, now: datetime, iso) -> None:
    """Put a connector's approval and its keys' last call *days* back, as if it had not called since."""
    then = iso(now - timedelta(days=days))
    with closing(sqlite3.connect(database)) as conn:
        [(grant,)] = conn.execute("SELECT g.id FROM oauth_grants g JOIN oauth_clients c ON c.id = g.client_id "
                                  "WHERE c.name = ?", (client_name,)).fetchall()
        conn.execute("UPDATE oauth_grants SET approved_at = ? WHERE id = ?", (then, grant))
        conn.execute("UPDATE oauth_tokens SET created_at = ?, last_used_at = CASE WHEN last_used_at IS NULL THEN NULL "
                     "ELSE ? END WHERE grant_id = ?", (then, then, grant))
        conn.execute("UPDATE oauth_clients SET created_at = ?, last_seen = ? WHERE name = ?", (then, then, client_name))
        conn.commit()


def _rows(conn: sqlite3.Connection, table: str) -> list[tuple]:
    columns = [row[1] for row in conn.execute(f'PRAGMA table_info("{table}")')]
    quoted = ", ".join(f'quote("{name}")' for name in columns)
    return [(columns, row) for row in conn.execute(f'SELECT {quoted} FROM "{table}" ORDER BY 1')]


def as_text(database: Path) -> str:
    """The store as text that makes it again: each table as the release's code made it, each row of each, the
    search tables built again from the rows they index, and then the indexes, the triggers and the views.

    SQLite's dump as Python writes it is not used, because what it writes of a search table does not load: it
    writes that table's rows as a plain table's. A search table here indexes the rows of another table and holds
    none of its own, so it is made empty and told to build itself again, which is SQLite's own command for it."""
    with closing(sqlite3.connect(database)) as conn:
        made = conn.execute("SELECT type, name, sql FROM sqlite_master WHERE sql IS NOT NULL ORDER BY rowid").fetchall()
        search = [name for kind, name, sql in made if kind == "table" and sql.upper().startswith("CREATE VIRTUAL TABLE")]
        beside = {name for _kind, name, _sql in made if any(name.startswith(f"{table}_") for table in search)}
        tables = [(name, sql) for kind, name, sql in made
                  if kind == "table" and name not in beside and not name.startswith("sqlite_")]
        lines = ["BEGIN TRANSACTION;"]
        lines += [f"{sql};" for _name, sql in tables]
        for name, _sql in tables:
            if name in search:
                continue
            for columns, row in _rows(conn, name):
                names = ", ".join(f'"{column}"' for column in columns)
                lines.append(f'INSERT INTO "{name}" ({names}) VALUES ({", ".join(row)});')
        lines += [f"INSERT INTO {name}({name}) VALUES ('rebuild');" for name in search]
        lines += [f"{sql};" for kind, _name, sql in made if kind in ("index", "trigger", "view")]
        lines.append("COMMIT;")
    return "\n".join(lines) + "\n"


def same_store(database: Path, text: str, folder: Path) -> None:
    """Hold the text to the store it was written from: loaded into a new file, it passes SQLite's own check and
    every table holds the same rows, the search tables' own tables among them."""
    again = folder / "again.db"
    with closing(sqlite3.connect(again)) as conn:
        conn.executescript(text)
    with closing(sqlite3.connect(database)) as first, closing(sqlite3.connect(again)) as second:
        assert second.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
        listed = "SELECT type, name FROM sqlite_master ORDER BY type, name"
        assert first.execute(listed).fetchall() == second.execute(listed).fetchall()
        for (name,) in first.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND sql NOT LIKE "
                                     "'CREATE VIRTUAL TABLE%' AND name NOT LIKE '%_fts_%' ORDER BY name").fetchall():
            assert _rows(first, name) == _rows(second, name), name
        for (name,) in first.execute("SELECT name FROM sqlite_master WHERE sql LIKE 'CREATE VIRTUAL TABLE%'").fetchall():
            second.execute(f"INSERT INTO {name}({name}) VALUES ('integrity-check')")


def main(argv: list[str]) -> int:
    if len(argv) != 1:
        print(__doc__)
        return 2
    target = Path(argv[0]).resolve()

    import parsica_chronicle
    from parsica_chronicle import local, oauth
    from parsica_chronicle.__main__ import main as command
    from parsica_chronicle.app import create_app
    from parsica_chronicle.config import load
    from parsica_chronicle.gates import normalize
    from parsica_chronicle.store import SCHEMA_VERSION, iso
    from starlette.testclient import TestClient

    release = parsica_chronicle.__version__
    if target.name != f"v{release}":
        print(f"The code on the path is version {release}, so its folder is named v{release}, not {target.name}.")
        return 2
    values = MadeUp(release)
    secrets.token_urlsafe, secrets.token_hex = values.urlsafe, values.hex
    token = made_up(release, 0)

    with tempfile.TemporaryDirectory() as temporary:
        folder = Path(temporary) / "store"
        folder.mkdir()
        env = {"CHRONICLE_STORE_PATH": str(folder), "CHRONICLE_TOKENS": token, "CHRONICLE_HOST": HOST}
        # The settings, by the release's own functions and commands: where local mode keeps its token and how it
        # backs the store up, and the commands a person types for the background work and the conversation copies.
        local.keep_token(folder, "file", given=token)
        local.save_choices(folder, backups="rolling")
        for words in (["provider", "anthropic"], ["model", "claude-haiku-4-5"], ["provider", "none"], ["copies", "off"]):
            code = command([*words, "--store", str(folder)])
            assert code == 0, words
        app = create_app(load(env))
        store = app.state.store
        connectors = []
        with TestClient(app, follow_redirects=False) as client:                    # the release's own start
            for name, days, ended in CONNECTORS:
                connectors.append({"name": name, **connect(client, values, name, token),
                                   "unused_days": days, "open": not ended})
            for name, _days, ended in CONNECTORS:
                if ended:
                    [grant] = [g["id"] for g in oauth.grants(store) if g["client_name"] == name]
                    assert oauth.revoke_grant(store, grant)
            values.next_id = [RECORD_ID]
            text = "The release tests keep one record, and this is it"
            record = store.insert_record(kind="fact", text=text, text_norm=normalize(text), source="stated")
            values.next_id = [JOURNAL_ID]
            entry = store.insert_journal(kind="note", text="The release tests keep one journal entry, and this is it")
            assert (record, entry[0]) == (f"r_{RECORD_ID}", f"j_{JOURNAL_ID}"), (record, entry)
        now = datetime.now(timezone.utc)
        database = folder / "chronicle.db"
        for name, days, _ended in CONNECTORS:
            if days:
                put_back(database, name, days, now, iso)
        with closing(sqlite3.connect(database)) as conn:
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        dump = as_text(database)
        same_store(database, dump, Path(temporary))
        settings = (folder / "settings.json").read_text(encoding="utf-8")
        token_file = (folder / local.TOKEN_FILE).read_text(encoding="utf-8")
        assert token_file == token + "\n"

    target.mkdir(parents=True, exist_ok=True)
    (target / "store.sql").write_text(dump, encoding="utf-8", newline="\n")
    (target / "settings.json").write_text(settings, encoding="utf-8", newline="\n")
    about = {"release": release, "layout": SCHEMA_VERSION, "made_at": iso(now), "host": HOST,
             "environment": sorted(env), "token": {"number": 0, "file": local.TOKEN_FILE, "ends_with": "\n"},
             "connectors": connectors, "record": f"r_{RECORD_ID}", "journal": f"j_{JOURNAL_ID}",
             "made_by": "tools/release_fixture.py, with this release's own code on the path"}
    (target / "fixture.json").write_text(json.dumps(about, indent=2, sort_keys=True) + "\n", encoding="utf-8",
                                         newline="\n")
    print(f"{target}: the store, the settings and {len(connectors)} connectors of version {release}.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
