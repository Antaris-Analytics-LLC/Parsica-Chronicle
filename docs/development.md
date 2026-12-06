# Working on Chronicle's code

One of Parsica Chronicle's documents. The [README](../README.md) has the short version and an index of them all.

## What is here

- `src/parsica_chronicle/`: the service. The store (`store.py`), the tools (`tools.py`), the bulletin
  board (`board.py`), the write gates (`gates.py`), the retrieval engine (`engine/`), the Claude Code hook routes (`hooks.py`), the
  enrichment worker (`worker.py`, `enrich.py`, `mirror.py`), the journal page and the board
  (`render.py`), the store viewer (`viewer.py`), the look every page shares, with its fonts and brand
  art (`look.py`, `static/`), the OAuth door for the ChatGPT and Claude connectors (`oauth.py`), and local mode
  (`local.py`, with the login entry of each system in `autostart.py`, the bridge and the hook
  commands in `bridge.py`, the browser sign-in in `signin.py`, and connecting Codex in `codex.py`).
  The copies of the store and putting one back (`backup.py`), for every service. The service in a
  container in your own cloud account (`cloud.py`), and your computer's side of it (`remote.py`).
- `Dockerfile`, `.dockerignore`, `render.yaml` and `deploy/requirements.txt`: Chronicle as a
  container, and what Render makes from it (see [In your own cloud account](cloud.md#in-your-own-cloud-account)).
- `.claude-plugin/`, `hooks/` and `skills/`: the Claude Code plugin. Its manifest, its hooks and
  their launcher (`hooks/chronicle-hook.sh`), and the setup skill with the setup tool it runs
  (`skills/setup/chronicle_setup.py`).
- `tests/`: the suite. It writes only to temporary folders and never reaches the network. A few
  tests start the real service on this computer's own loopback address, 127.0.0.1, and stop it
  again.
- `tools/check_tree.py`: the checks every pull request has to pass, among them that each font and
  piece of brand art is the file `PROVENANCE.md` records for it, by its SHA-256.
- `tools/real_machine_check.py`: local mode from setup to remove on a real machine, for the "real
  machines" workflow, which a person starts by hand.
- `tools/container_check.py`: the container from build to restore, for the "container" workflow,
  which runs on every pull request.

## Run the tests

Python 3.12 or later, with SQLite's FTS5 (every stock Python build has it). Where the computer's
own Python is older, `uv` fetches a newer one by itself: use `uv venv --python 3.12 --seed` in place
of `python -m venv .venv` below.

```bash
python -m venv .venv && . .venv/bin/activate
```

```bash
pip install -e ".[test]"
```

```bash
PYTHONPATH=src:tests python -m unittest discover -s tests
```

```bash
python tools/check_tree.py
```

On Windows, in PowerShell, the environment is activated with `.venv\Scripts\Activate.ps1`, and
`PYTHONPATH` takes its two folders with a semicolon:

```powershell
$env:PYTHONPATH = "src;tests"; python -m unittest discover -s tests
```

CI runs the suite and the tree check on every pull request, on Linux and on Windows, with Python
3.12 and 3.13.

## Try the service

```bash
export CHRONICLE_STORE_PATH=/absolute/path/for/the/store
```

```bash
export CHRONICLE_TOKENS="$(python -m parsica_chronicle token)"
```

```bash
python -m parsica_chronicle serve --port 8000
```

It listens on `127.0.0.1:8000` and speaks MCP over HTTP at `/mcp`. Every request needs the token, as
`Authorization: Bearer <token>`. Without it every route answers 401.

| Setting | Meaning |
| --- | --- |
| `CHRONICLE_STORE_PATH` | The folder that holds `chronicle.db`. Required, absolute, no default. |
| `CHRONICLE_TOKENS` | The accepted tokens, comma separated, 24 characters or more each. Required. |
| `CHRONICLE_HOST` | The public hostname, when the service has one. No default. Without it the journal page builds its links from each request and the OAuth door stays shut. |
| `CHRONICLE_TIMEZONE` | The time zone of the journal page in a browser, as an IANA name such as `America/Los_Angeles` or `Europe/Berlin`. Default `UTC`. Every zone works on every computer: Windows ships no time zone data, and nor does a pared-down container, so Chronicle installs the `tzdata` package and Python uses it wherever the computer has none of its own. |
| `CHRONICLE_RECORD_CAP` | The size cap of a record, in characters. A write over the cap is refused, never cut. |
| `CHRONICLE_CONVERSATION_COPIES` | Whether the Claude Code and Codex hooks keep each prompt and reply in the store: `on` (the default) or `off`. It is a setting of its own, apart from the background work (see [Conversation copies](features.md#conversation-copies)). |
| `CHRONICLE_PROVIDER` | The provider the background work calls, from the list in [The background work](background.md#the-background-work). Unset or `none` (the default), there is no background work and no model is called. |
| The provider's key | The key the background work uses, in the variable the list in [The background work](background.md#the-background-work) names. Only the keys of the providers in use are read, and none is read while `CHRONICLE_PROVIDER` is unset. |
| `CHRONICLE_MODEL` | The background work's model. Its name is taken as you type it. Anthropic and OpenAI have a default, `claude-haiku-5-5` and `gpt-6-luna`; every other provider needs this set. |
| `CHRONICLE_FALLBACK_MODELS` | The models tried after it when it refuses or fails, comma separated. One on another provider is written `provider=model`. `none` turns fallbacks off. With Anthropic the default is `claude-sonnet-5-5`, then `claude-sonnet-5`, then `claude-sonnet-4-6`; with OpenAI, `gpt-6.1-terra`, then `gpt-6.2-sol`, then `gpt-6.1-sol`; elsewhere there is none. Each fallback costs more for each call than the small model it follows. |
| `CHRONICLE_BASE_URL` | The provider's address, asked for only where it differs by account or machine. `CHRONICLE_<PROVIDER>_BASE_URL` gives it for one provider by name, which a fallback's provider needs. |
| `CHRONICLE_EFFORT` | How hard the model is asked to think, as one of the values the provider takes. `default` sends none and leaves it to the model. Unset, Anthropic and OpenAI are sent `low` and the others none. |
| `CHRONICLE_PRICE_IN`, `CHRONICLE_PRICE_OUT` | What the main model costs, in US dollars per million tokens in and out, for the dollar figures. Both or neither. They win over the prices Chronicle knows by itself. |
| `CHRONICLE_WORKER_CONCURRENCY` | Worker threads. (`CHRONICLE_INGEST_CAP`, which capped the records written from one stretch of turns, is no longer read: there is no cap on the records. Where it is still set, `/health` says so.) |
| `CHRONICLE_STRETCH_CHARS` | When a stretch of a session's turns closes before its tenth turn: once the clipped text of its turns reaches this many characters. 48,000 by default, from 12,000 to 120,000. A busy session's checkpoint then covers fewer turns, so it fits. |
| `CHRONICLE_BACKUPS` | The copies of its store the service makes by itself: `rolling`, a copy a day with the older ones thinned out; `all`, a copy a day, every one kept; or `manual`, none, which is the default. A service on your own computer is asked at setup instead, and the container sets `rolling` (see [Backups](local.md#backups) and [In your own cloud account](cloud.md#in-your-own-cloud-account)). |
| `CHRONICLE_COPY_BEFORE_UPDATE` | Whether the service copies the store before a newer version changes its layout: `on`, the default, or `off`. |

The background work's settings, and the one for conversation copies, can also be saved with a
command, one for each setting (see [Commands for each setting](local.md#commands-for-each-setting)). A setting in the environment
wins over a saved one.
