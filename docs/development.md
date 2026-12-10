# Working on Chronicle's code

One of Parsica Chronicle's documents. The [README](../README.md) has the short version, and [the index](index.md) lists them all.

This page is for anyone who wants to check or change Chronicle's code. You do not need it to use
Chronicle.

You do not have to do this alone. Ask your coding agent: "Run Chronicle's tests and its tree check,
as docs/development.md says, and tell me what failed." Or paste this to Claude or ChatGPT in a chat,
and it walks you through:

```text
Read https://github.com/Antaris-Analytics-LLC/Parsica-Chronicle/blob/main/docs/development.md and walk me through running Chronicle's tests and trying the service, one step at a time. Never ask me to paste a token into this chat.
```

Each block below is one line to paste into a terminal, a window where you type a line and press
Enter (see [If a step needs a terminal](testers.md#if-a-step-needs-a-terminal)).

## Run the tests

You need Python 3.12 or newer and a copy of Chronicle's code, fetched with
`git clone https://github.com/Antaris-Analytics-LLC/Parsica-Chronicle` or with **Code**, then
**Download ZIP**, on that page. Open a terminal in the copy's folder and run these four lines, one
at a time.

1. Make a private place for Chronicle's packages, and switch to it. Where the terminal answers that
   `python` is not found, as on a Mac, type `python3` in its place in this one line:

   ```bash
   python -m venv .venv && . .venv/bin/activate
   ```

2. Install Chronicle, and what its tests need:

   ```bash
   pip install -e ".[test]"
   ```

3. Run the tests. They take a few minutes, and the last line starts with `OK` when all of them pass:

   ```bash
   PYTHONPATH=src:tests python -m unittest discover -s tests
   ```

4. Run the tree check, the checks every pull request has to pass. It ends with `0 problem(s)`:

   ```bash
   python tools/check_tree.py
   ```

The tests write only to temporary folders and never reach the network.

**On Windows,** in PowerShell, the private place is switched on with `.venv\Scripts\Activate.ps1`,
and `PYTHONPATH` takes its two folders with a semicolon:

```powershell
$env:PYTHONPATH = "src;tests"; python -m unittest discover -s tests
```

**If the computer's own Python is older,** `uv`, a separate tool you install first, fetches a newer
one by itself: use `uv venv --python 3.12 --seed` in place of `python -m venv .venv`.

## Try the service

This runs Chronicle by hand, with a store of its own, in the same terminal as the tests, where the
private place from step 1 is still switched on. Run these three lines yourself, so the token stays
out of every chat and session. For everyday use, the setup in
[On your own computer](local.md#on-your-own-computer) does all of this for you.

1. Name the folder the store will live in, by its full path. This one is a new folder in your home
   folder:

   ```bash
   export CHRONICLE_STORE_PATH="$HOME/chronicle-try"
   ```

2. Make a token, the secret key that opens the store. This line keeps it off the screen:

   ```bash
   export CHRONICLE_TOKENS="$(python -m parsica_chronicle token)"
   ```

3. Start the service:

   ```bash
   python -m parsica_chronicle serve --port 8000
   ```

It listens on `127.0.0.1:8000`, an address only this computer can reach. The terminal stays busy
while it runs, and Ctrl+C stops it. Whoever holds the token can read and write everything in the
store, so never paste it into a chat, a session or an issue.

These three lines are for macOS and Linux. PowerShell on Windows sets the folder and the token
another way, and this page does not have those lines yet.

**You can stop reading here.** The rest of this page is for your coding agent, and for looking
things up.

**Reaching the service.** It speaks MCP, the protocol an AI client uses to call tools, over HTTP at
`/mcp`. Every request for the tools, the journal or the store needs the token, as
`Authorization: Bearer <token>`, and is answered 401 without it.

**The service's settings.** The last eight rows are the background work's, and
[Providers and settings](background-details.md#providers-and-settings) has them in full. Its
provider, key, model, fallbacks, address, effort and price, and the setting for conversation copies,
can also be saved with a command (see
[Commands for each setting](local.md#commands-for-each-setting)). A setting in the environment wins
over a saved one, but for a saved provider of `none`: it switches the background work off even where
the environment names a provider.

| Setting | Meaning |
| --- | --- |
| `CHRONICLE_STORE_PATH` | The folder that holds `chronicle.db`, absolute. The service requires it and has no default. Every other command that takes `--store` uses that, then this, then `.chronicle` in the home folder. One that reads the service's configuration, such as `chronicle provider` or `chronicle jobs`, uses that folder only when a Chronicle is there and never on a computer that connects to one in the cloud, and `--run` on `redo` and `reread` never falls back to it. |
| `CHRONICLE_TOKENS` | The accepted tokens, comma separated, 24 characters or more each. Required. When the service starts and a token it started with before is gone or changed, every open grant of the ChatGPT and Claude connectors ends, and each connector asks to connect again. A token added ends nothing. |
| `CHRONICLE_HOST` | The public hostname, when the service has one. No default. Without it the journal page builds its links from each request and the OAuth door stays shut. |
| `CHRONICLE_OAUTH_IDLE_DAYS` | How many days a grant of the ChatGPT or Claude connector may go without a call before it ends by itself, and the connector asks to connect again: 90 by default, a number from 1 to 3650, or `off`, for a grant that lasts until it is revoked. The days count from whichever came last: the grant's approval, its last call, or the start where the rule came to the store, came back on, or got fewer days. Setting more days, or the same, does not start the count again, and a refresh is not a call. The service checks when it starts, every hour, and each time a key is used or refreshed. Where the days are more than seven, its log says when a key will end this way, once that is a week or less away. |
| `CHRONICLE_TIMEZONE` | The time zone of the journal page in a browser, as an IANA name such as `America/Los_Angeles` or `Europe/Berlin`. Default `UTC`. Every zone works on every computer: Chronicle installs the `tzdata` package for the ones that ship no time zone data, such as Windows and a pared-down container. |
| `CHRONICLE_RECORD_CAP` | The size cap of a record, in characters: 2,000 by default. A write over the cap is refused, never cut. |
| `CHRONICLE_REQUIRE_REFS_ON_VERIFIED` | Whether a record a session marks as verified must name what was checked, in `refs`: `false`, the default, or `true`. On `false` such a record is written and counted. On `true` it is refused. |
| `CHRONICLE_CONVERSATION_COPIES` | Whether the Claude Code and Codex hooks keep each prompt and reply in the store: `on` (the default) or `off`. It is a setting of its own, apart from the background work (see [Conversation copies](features-details.md#conversation-copies)). |
| `CHRONICLE_BACKUPS` | The copies of its store the service makes by itself: `rolling`, a copy a day with the older ones thinned out; `all`, a copy a day, every one kept; or `manual`, none, which is the default. A service on your own computer is asked at setup instead, and the container sets `rolling` (see [Backups](local.md#backups) and [In your own cloud account](cloud.md#in-your-own-cloud-account)). |
| `CHRONICLE_COPY_BEFORE_UPDATE` | Whether the service copies the store before a newer version changes its layout: `on`, the default, or `off`. A version from 1.0.0b2 on, started on the store after a newer one changed its layout, puts that copy back by itself and sets the newer store aside, deleting nothing. With `off` there is no copy, so it does not go back by itself. |
| `CHRONICLE_PROVIDER` | The provider the background work calls. Unset or `none` (the default), there is no background work and no model is called. |
| The provider's key | The key the background work uses. Only the keys of the providers in use are read, and none is read while `CHRONICLE_PROVIDER` is unset. |
| `CHRONICLE_MODEL`, `CHRONICLE_FALLBACK_MODELS` | The background work's model, and the models tried after it when it refuses or fails. Each fallback costs more for each call than the small model it follows. |
| `CHRONICLE_BASE_URL` | The provider's address, asked for only where it differs by account or machine. `CHRONICLE_<PROVIDER>_BASE_URL` gives it for one provider by name, which a fallback's provider needs. |
| `CHRONICLE_EFFORT` | How hard the model is asked to think. |
| `CHRONICLE_PRICE_IN`, `CHRONICLE_PRICE_OUT` | What the main model costs, for the dollar figures. |
| `CHRONICLE_STRETCH_CHARS` | When a stretch of a session's turns closes before its tenth turn. |
| `CHRONICLE_WORKER_CONCURRENCY` | The background work's worker threads. |

**Two kinds of setting.** From 1.0.0b2 on, every `CHRONICLE_` setting is one of two kinds, and
`SETTINGS`, in `config.py`, gives each one's kind. One that is safe to skip is skipped by a version
that does not know it, with a line in the service's log. One that must be understood stops a version
that does not know it: a new one is named `CHRONICLE_MUST_` and then its name, and where the version
does not know such a name, the service does not start. None is named that way yet. What a command
saves is kept the same way, in two files in the store folder (`settings.py`). `settings.json` holds
what must be understood, and only what 1.0.0b1 takes, so going back to 1.0.0b1 needs no hand step.
`settings-optional.json`, beside it, holds what is safe to skip: the provider the saved settings
were saved for, and the name of a Bedrock key in the list of keys kept in the keychain. A version
that does not know a name there skips it, says so in the log, and keeps it when it writes the file
again. Neither file may hold a key: a value or a name shaped like one keeps the service from
starting. A store folder whose path is so long that `settings.json` just fits and the longer name
does not, as can happen on Windows, which takes 259 characters without long paths, has no
`settings-optional.json`. Everything goes in `settings.json` there, as before there were two files,
and going back to 1.0.0b1 from such a folder takes the hand step it always took.

**When a connector's key ends.** However a key that the ChatGPT or Claude connector holds ends, it
says when and why: in the 401 its connector gets back, in the answer to a refresh, in
`chronicle oauth list`, as `ended TIME: REASON`, and in the service's log. While keys end for going
unused, that list also says when each open key ends unless it is used. When a connector whose last
key ended connects again, nothing about the ended key shows until the token is accepted. Then a
short page says when and why, in the 401's words, and its Continue button takes the person back to
ChatGPT or Claude to finish connecting. A restore keeps the keys: they carry over from the store
being replaced. A key that only the restored copy holds ends, with the restore as its reason, and
its connector stays listed, so it is told why and can connect again. Where the keys cannot be
carried over, every key ends, and `chronicle restore` says so first, with the reason. A key the copy
never held then goes with the store that is set aside. The service no longer knows it, so its
connector gets a plain 401, without the when and why. `chronicle restore` says beforehand that it
ends, and the log counts it. A connector added after the copy was made is not in the copy at all, so
Chronicle's page answers it with "unknown client_id" in place of asking for the token:
`chronicle restore` says to remove it in ChatGPT or Claude and add it again.

**More on the tests.** A few of the tests start the real service on this computer's own loopback
address, 127.0.0.1, which only this computer can reach, and stop it again. Python needs SQLite's
FTS5, which every stock Python build has. CI, the checks GitHub runs by itself, runs the suite and
the tree check on every push and pull request, on Linux and on Windows, with Python 3.12 and 3.13.

**Releases and the version number.** `tests/test_releases.py` holds every update to one promise: it
ends no key and asks for no token. It starts this version on what the last release wrote, which
`tests/releases/` keeps for each release, and checks that every key that was open still opens the
service. Four of its tests run the last release's own code: one checks that the copy is that
release, and three start each version on what the other wrote. The suite never fetches that code, so
those four skip unless `CHRONICLE_LAST_RELEASE_SRC` names the `src` folder of a copy of it. CI's
last-release job fetches the release by its tag from the public repository and runs them with
`CHRONICLE_LAST_RELEASE_REQUIRED` set, so there a missing copy fails them rather than skipping them.
The same file fails the suite while the version still carries the last release's number, or one
before it. The version is in `pyproject.toml`, `src/parsica_chronicle/__init__.py`, `plugin.json`,
`.claude-plugin/plugin.json` and the README's Version line, and tests hold them to one number.
`LAST_RELEASE`, in that file, stays at 1.0.0b1, and `tests/releases/` holds only `v1.0.0b1`, until
1.0.0b2 is out. The top of the file says what moves when a version is exported.

## What is here

- `src/parsica_chronicle/`: the service. The store (`store.py`), the tools (`tools.py`), the
  bulletin board (`board.py`), the write gates (`gates.py`), the retrieval engine (`engine/`), the
  Claude Code hook routes (`hooks.py`), the enrichment worker (`worker.py`, `enrich.py`,
  `mirror.py`), the journal page and the board (`render.py`), the store viewer (`viewer.py`), the
  look every page shares, with its fonts and brand art (`look.py`, `static/`), the OAuth door for
  the ChatGPT and Claude connectors (`oauth.py`), and local mode (`local.py`, with the login entry
  of each system in `autostart.py`, the bridge and the hook commands in `bridge.py`, the browser
  sign-in in `signin.py`, and connecting Codex in `codex.py`). The copies of the store, putting one
  back, and going back to the copy an update made when an older version starts on a newer store
  (`backup.py`), for every service. How the packages Chronicle's extras bring get installed: a
  provider's by Chronicle itself when the provider is picked, the keyring package by `chronicle key`
  before it asks for a key and by setup before it keeps the token in the keychain, and any of them
  with the line a message gives when one is missing (`extras.py`). The service in a container in
  your own cloud account (`cloud.py`), and your computer's side of it (`remote.py`, and `fly.py` for
  Fly.io).
- `Dockerfile`, `.dockerignore`, `render.yaml`, `fly.toml` and `deploy/requirements.txt`: Chronicle
  as a container, and what Render and Fly.io make from it (see
  [In your own cloud account](cloud.md#in-your-own-cloud-account)).
- `.claude-plugin/`, `hooks/` and `skills/`: the Claude Code plugin. Its manifest and Claude Code's
  list of it (`.claude-plugin/marketplace.json`), its hooks and their launcher
  (`hooks/chronicle-hook.sh`), and the setup skill with the setup tool it runs
  (`skills/setup/chronicle_setup.py`). `plugin.json` and `.agents/plugins/marketplace.json` are the
  Codex plugin's.
- `tests/`: the suite, and in `tests/releases/` what it keeps of each release.
- `tools/release_fixture.py`: makes a release's folder in `tests/releases/`, once, when the release
  is exported, with that release's own code.
- `tools/check_tree.py`: the checks every pull request has to pass, among them that each font and
  piece of brand art is the file `PROVENANCE.md` records for it, by its SHA-256.
- `tools/real_machine_check.py`: local mode from setup to remove on a real machine, for the "real
  machines" workflow, which a person starts by hand.
- `tools/container_check.py`: the container from build to restore, for the "container" workflow,
  which runs on every pull request.
