# Chronicle on your own computer

One of Parsica Chronicle's documents. The [README](../README.md) has the short version, and [the index](index.md) lists them all.

## On your own computer

Local mode runs Chronicle on your own computer, for that computer only, as a service: a small program
that runs quietly in the background. Your journal stays on your computer. Chronicle itself sends
nothing anywhere and costs nothing, unless you turn on the optional background work, which calls an AI
provider and can cost money.

**You don't have to do this alone.**

- **Your coding agent can do it for you.** Paste the one message under [Set it up](testers.md#set-it-up)
  into Claude Code or Codex on your computer, and it sets everything up. You type no commands, unless
  it gives you one to run yourself, as it can when Python needs installing.
- **Or a chat can walk you through it.** Paste this into Claude or ChatGPT:

  ```text
  Read https://github.com/Antaris-Analytics-LLC/Parsica-Chronicle/blob/main/docs/local.md and walk me through it, one step at a time, in plain words. Never ask me for my token or an API key.
  ```

- **Your token never goes into a chat or a session.** No one helping you needs it.

**What setup makes:**

- **A store folder,** `.chronicle` in your home folder. The store is where your journal and records
  are kept. Only you can read the folder.
- **A token,** the secret key that opens your journal. Every program that talks to Chronicle needs
  it. Setup keeps it in a file in the store folder that only you can read, or in your computer's
  keychain, and never shows it.
- **A login entry,** so that Chronicle starts each time you log in.
- **Backups:** a copy of the store each day, with the older ones thinned out, unless you choose
  otherwise.

Then it starts the service at `http://127.0.0.1:24766`, an address only this computer can reach. To
see your journal, use `chronicle local open`, which signs your browser in: the address typed by hand
asks for a password.

**To set it up by hand,** with no agent, run the setup tool in the folder of a copy of this
repository:

```bash
python3 skills/setup/chronicle_setup.py install
```

On Windows, `python` or `py -3` in place of `python3`. It installs the program in the store folder,
sets the service up, and connects Claude Code's tools where Claude Code is installed. The token is
kept in a file, and the store backed up with `rolling` copies, unless you add
`--token-store keychain`, or `--backups all` or `manual` (see [Backups](#backups)). For Claude Code's
hooks, or Codex, see [Codex](connect.md#codex).

**What you can ask your agent for later:**

| Command | What it does |
| --- | --- |
| `chronicle local status` | Whether it runs, how it is set up and backed up, how many browsers are signed in, and how much the store holds. |
| `chronicle local open` | Opens the journal in your browser, signed in. |
| `chronicle local stop` | Stops it, until you start it again or log in again. |
| `chronicle local start` | Starts it now. |
| `chronicle backup` | Makes a copy of the store now. |
| `chronicle local remove` | Switches Chronicle off on this computer until you set it up again. Your store is kept. See [After a remove](#after-a-remove). |
| `chronicle local setup` | Sets it up. Safe to run again: it keeps the token and your choices, and changes only what you name. |

**If you or your agent run one by hand:** when your agent set Chronicle up, the program is inside the
store folder, so a plain `chronicle` may not be found. Use the line setup printed, or the program's
full path: `.chronicle/program/bin/chronicle` in your home folder, or
`.chronicle\program\Scripts\chronicle.exe` on Windows.

**Good to know:**

- **Chronicle never deletes your store,** not when you remove it, put a copy back or update.
- **Never send anyone your token, an API key, a sign-in link, or anything in your store folder,** the
  journal and its copies among them, and never paste them into a chat or a session.
- **Backups sit on the same disk as the store.** They guard against a damaged store and a mistake, not
  against losing the disk or the computer. Copy the `backups` folder to a drive or account of your own
  too if your journal matters to you.
- **Stuck?** Ask your agent, in your own words. In a session that did not do the setup, paste the
  message under [If you get stuck](testers.md#if-you-get-stuck).

### After a remove

`chronicle local remove` stops the service, takes the login entry away, and switches Chronicle off on
this computer until you set it up again. Its hooks and tools then do nothing and never start the
service: a Claude Code or Codex session start says in one line that Chronicle was removed.
`chronicle local start` and `chronicle local open` still run the service, to read the journal, with
the hooks and tools off. `chronicle local status` shows `Removed`. Setting it up again, with
`chronicle local setup` or by asking a session, keeps the store, the token and every choice.

### The journal and the store in a browser

```bash
chronicle local open
```

This opens the journal page, signed in, and starts the service first if it is not running.
`chronicle local open board` opens the bulletin board (see [The board](features-details.md#the-board)), and
`chronicle local open store` the pages that browse and search the store (see
[Look at the store](features-details.md#look-at-the-store)).

- **The sign-in link** works once, for one minute, and the token is not in it. With no browser to
  open, or with `--no-browser`, the command shows the link, to paste into a browser on the same
  computer within the minute.
- **A sign-in lasts** 12 hours or until the service stops; then `chronicle local open` signs you in
  again. Stopping and starting the service signs every browser out. `chronicle local status` says how
  many browsers are signed in.
- **On a computer several people use,** another account could see the sign-in link for a moment on
  Linux. And a page another account serves on another port, opened in the browser you signed in with,
  could read the journal and store pages until the sign-in ends. It could write nothing, and never gets
  the token.

### Backups

A backup is a whole copy of the store in one file, in the `backups` folder inside the store folder.
Only you can read it. It holds the journal, the records and the conversation copies, not the token or
the settings.

| Choice | What a local service does by itself |
| --- | --- |
| `rolling` | A copy a day. The 7 newest are kept, and one a week for the 4 weeks before them. Older ones are removed. Setup offers this first. |
| `all` | A copy a day. Every copy is kept, so the folder grows by one store's size each day. |
| `manual` | No copy by itself. |

`chronicle backup` makes a copy at any time. `chronicle local setup --backups all`, or another of the
three, changes the choice. **Nothing of yours is removed:** only the daily copies the service made
itself, and only under `rolling`. A copy you asked for is kept until you remove it.

**To put a copy back,** name it, then stop the service and start it again. `chronicle restore` alone
lists the copies:

```bash
chronicle restore
```

```bash
chronicle restore chronicle-2027-03-09.db
```

```bash
chronicle local stop
```

```bash
chronicle local start
```

Nothing is deleted: at that start, the store that was there is moved into a folder named for the time
in `set-aside`, in the store folder, and the copy takes its place. A copy that is refused leaves the
store exactly as it is: `chronicle restore` says why at once when you name it, and
`chronicle restore --list` after a start that refused it. A copy kept elsewhere is named by its path,
and `chronicle restore --cancel` calls a restore off before the start. In the cloud, where ChatGPT or
Claude is connected, a restore keeps the keys they hold, and when you name a copy,
`chronicle restore` says if any will end. A connector whose key ends asks to connect again: you
paste the token on the page of your own Chronicle that opens, as the first time. Once it is
accepted, a short page says when and why the old key ended, and you carry on.

## Commands for each setting

Each of the background work's settings has a command, and so does the one for conversation copies. With
no value, a command shows the current one and where it comes from. With one, it checks the change, saves
it, and says so. All but `settings`, `provider` and `key` take `--clear`, which removes what was saved.
Each works on the store folder setup made, `.chronicle` in your home folder, unless `--store` or
`CHRONICLE_STORE_PATH` names another.

The background work is off until you name a provider. Once it is on, it calls that provider's models,
on your own key where the provider needs one, which can cost money:
[The background work](background.md#the-background-work) says what it sends.

| Command | What it does |
| --- | --- |
| `chronicle settings` | Every setting, its value, where it comes from, and whether the service would start with them. |
| `chronicle provider NAME` | The provider, from the list in [Providers and settings](background-details.md#providers-and-settings), or `none` to switch the background work off. Naming one installs what Chronicle needs to call it, so this step needs the network. Give `--model` and `--address` in the same step where the provider needs them. |
| `chronicle model NAME` | The main model. |
| `chronicle fallbacks MODEL ...` | The models tried after it, in order. `provider=model` for one on another provider, which installs what Chronicle needs to call it and so needs the network. `none` for no fallbacks. |
| `chronicle effort VALUE` | How hard the model is asked to think. |
| `chronicle address URL` | The provider's address. `--provider NAME` gives a fallback provider's. |
| `chronicle price IN OUT` | The main model's price, in US dollars per million tokens. |
| `chronicle key [PROVIDER]` | A provider's key, kept in this computer's keychain. `--remove` takes it out again. |
| `chronicle copies on` or `off` | Whether the hooks keep each prompt and reply. It is not one of the background work's settings. |

For example, here is how to call OpenAI with your key. Your agent can do every step but
`chronicle key`, which you type in your own terminal. Name the provider, which installs OpenAI's
package, give your key, and check:

```bash
chronicle provider openai
```

```bash
chronicle key
```

```bash
chronicle enrich --check
```

Then restart the service, with `chronicle local stop` and `chronicle local start`. From then on it
calls OpenAI's models, which costs money.

- **Your key, in your own terminal.** `chronicle key` asks for it at a hidden prompt and saves it in
  the computer's keychain. If the keychain's package is not there yet, it installs it first, which
  needs the network. It never takes a key from the command line or from a pipe, and never shows one.
  If your terminal does not find `chronicle`, type `~/.chronicle/program/bin/chronicle key` instead,
  or on Windows, in PowerShell, `& "$HOME\.chronicle\program\Scripts\chronicle.exe" key`.
- **The model.** With no `--model`, `chronicle provider openai` calls OpenAI's default model.
  `--model NAME` names another, by the name the provider gives it.
- **Fallbacks cost more.** OpenAI and Anthropic come with fallback models, tried in turn when the main
  model refuses or fails, and each costs more for each call than the main one.
  `chronicle fallbacks none` keeps it to the main model.
- **The check can cost money too.** `chronicle enrich --check` asks the main model once, and
  `chronicle enrich --check --fallbacks` asks each fallback as well.
- **Where settings are saved:** `settings.json` in the store folder, and for a few settings
  `settings-optional.json` beside it, each readable only by you. No key and no token is ever written
  in either.
- **Changing to another provider** clears the model, effort, address and price saved for the one
  before, and fallbacks that name models. Switching off with `none`, then back on to the same
  provider, keeps them all.
- **Restart the service after a change.** It reads its settings when it starts.

## Sources

- [Chronicle on your own computer: the details](local-details.md): how each part works, what was
  checked, and what no person has run yet.
