# Chronicle on your own computer

One of Parsica Chronicle's documents. The [README](../README.md) has the short version and an index of them all.

## On your own computer

Local mode runs one Chronicle service on your computer, for that computer only. It is the same
service as in [Try the service](development.md#try-the-service), with the store folder, the token and the address settled for you.

```bash
chronicle local setup
```

Setup does five things, and says what it did:

- **It makes the store folder:** `.chronicle` in your home folder, which only you can read.
  `--store`, or `CHRONICLE_STORE_PATH`, names another folder.
- **It makes the token,** and keeps it where you choose: in a file only you can read, in the store
  folder, or in the computer's keychain, which needs the keychain extra. Setup asks, and Enter takes
  the file. `--token-store file` or `--token-store keychain` picks without asking. The token is
  never shown, and never written into the settings file or the login entry. The file is yours
  alone from the moment it is made, on Windows too, where it gets an access list of its own
  rather than its folder's. In the keychain, each store folder has an entry of its own; the usual
  folder's keeps the name it always had.
- **It writes a login entry,** so that the service starts when you log in: a launch agent on macOS,
  a systemd user service on Linux, an entry in your startup list on Windows. None of them needs
  administrator rights. `--no-login-start` leaves it out.
- **It sets how the store is backed up** (see [Backups](#backups) below). Setup asks, and Enter takes a copy
  a day with the older ones thinned out. `--backups rolling`, `all` or `manual` picks without
  asking.
- **It starts the service,** at `http://127.0.0.1:24766`. `--port` picks another port.

| Command | What it does |
| --- | --- |
| `chronicle local status` | Whether it runs, where, how it is set up, how it is backed up, how many browsers are signed in, and how much the store holds. |
| `chronicle local stop` | Stops it, until you start it again or log in again. |
| `chronicle local start` | Starts it now. |
| `chronicle local open` | Opens the journal page in your browser, signed in. `chronicle local open board` opens the bulletin board, and `chronicle local open store` the pages that browse the store. See [The journal and the store in a browser](#the-journal-and-the-store-in-a-browser) below. |
| `chronicle local remove` | Stops it, takes the login entry away, and switches Chronicle off on this computer until you set it up again. Your store is not touched: Chronicle never deletes a store. See [After a remove](#after-a-remove) below. |
| `chronicle local setup`, again | Safe to run again. It keeps the token and what you chose, and changes only what you name. |

What is different about a local service:

- **This computer only.** It listens on 127.0.0.1, and it answers only requests addressed to
  127.0.0.1 or localhost. A web page that points a name of its own at your computer is refused
  before the token is even looked at.
- **The token is still needed.** Any program on your computer can reach that address, so every
  request needs the token, as on a server.
- **No token in an address.** The `/t/<token>/` form is left out, since nothing on one computer
  needs it.
- **Who can read the store.** On macOS and Linux the store folder is closed to every other account.
  On Windows, a store folder that setup makes is closed to every other account but the computer's
  administrators and the system itself: Chronicle asks for its folders to be made private, and
  Python 3.12.4 and later make them so on Windows too. A folder that was there already, or one made
  by an older Python, has whatever protection its place has; in your user profile, Windows keeps it
  to your account and the computer's administrators. Every file Chronicle keeps yours alone is
  yours alone on Windows too, from the moment it is made, with an access list of its own: the store
  itself, `chronicle.db`, the token, the settings, the sign-in file, backups and the lists beside
  them, the log and what waits in the outbox. The two files SQLite keeps beside the store while it
  is open, `chronicle.db-wal` and `chronicle.db-shm`, take its mode on macOS and Linux, and the
  store folder's protection on Windows. A store an earlier version made is closed to every other
  account the next time it opens, on macOS and Linux, with the two beside it; on Windows it keeps
  the protection it has, its folder's.
- **Kept up.** On macOS and Linux the system starts the service again when it dies, and leaves it
  alone when you stop it. On Windows it is started at login, and `chronicle local start` starts it
  at any other time.
- **Its log** is `local.log` in the store folder. Only you can read it, and the same goes for each new
  one when it grows past a few megabytes and the older ones move aside. It never holds the token. A
  service that cannot start writes the reason there, and `chronicle local start` and `chronicle
  local setup` pass it on.
- **Its settings** are the same as any service's, saved in the same store folder. The setting
  commands need to be told the folder, and the service reads a change when it next starts:

  ```bash
  chronicle copies off --store ~/.chronicle
  ```

  ```bash
  chronicle local stop
  ```

  ```bash
  chronicle local start
  ```

- **Ctrl+C.** A command stopped with Ctrl+C says so in one line, `chronicle: stopped by Ctrl+C`, in
  place of Python's own lines, and ends as Python ends any program stopped so: by the signal on
  macOS and Linux, and with Windows' own status for it there, so that a script that ran it stops
  too. A hook stopped so says the same and ends with status 1. The service run by hand, `chronicle
  serve`, shuts down in order instead and ends with status 0.
- **What was checked.** The service and every command were run for real on Linux, on a machine
  with no systemd user session, so the service was started as a process of its own. The launch
  agent, the systemd user service and the Windows startup entry are tested against stand-ins for
  each system's own commands. `tools/real_machine_check.py` runs all of local mode on a real
  machine, and the "real machines" workflow runs it on GitHub's own Mac and Windows machines when
  a person starts it. The whole suite, the real service among it, runs on GitHub's own Windows
  machine on every pull request.

### After a remove

`chronicle local remove` leaves a mark in the store folder's settings. Until you set Chronicle up
again, the mark switches it off on this computer:

- **Its hooks do nothing.** The plugin's hooks, or hooks you wrote in by hand, still run, but they
  send nothing and never start the service. A Claude Code or Codex session start says in one line
  that Chronicle was removed, so the session knows why it has no journal.
- **Its tools do nothing.** A client still connected to the bridge is told that Chronicle was
  removed, and nothing starts the service.
- **You can still look.** `chronicle local start` and `chronicle local open` run the service, so
  you can read the journal. The hooks and the tools stay off while it runs.
- **Setting it up again switches it back on.** `chronicle local setup`, or asking a session to set
  up Chronicle, takes the mark away. It keeps the store, the token and every choice.
- **`chronicle local status`** shows `Removed` while the mark is there.
- **What was checked.** On Linux, for real, in a throwaway home folder: the setup tool's install
  and remove, then the plugin's hook launcher, the bridge, `chronicle local status` and
  `chronicle local start`, and setting it up again. On Windows, with the Codex desktop app, in a
  throwaway profile: `chronicle local remove` on its own, after which a new Codex session got the
  one line and no journal, its tools gave the removed answer, the service stayed down, and nothing
  was kept; setting it up again brought the journal back. Not checked: a real Claude Code session
  with the plugin loaded, on any system, and a Mac.

### The journal and the store in a browser

```bash
chronicle local open
```

This opens the journal page of your local service in your browser, already signed in, and starts
the service first when it is not running. `chronicle local open board` opens the bulletin board
(see [The board](features.md#the-board)), and `chronicle local open store` the pages that browse and search the store (see
[Look at the store](features.md#look-at-the-store)). `front`, the board's older name, still opens it.

- **The sign-in is a link that works once.** The command asks the service for a sign-in link and
  hands it to your browser. The link works one time, and for one minute. The token is not in it.
  The token is never shown, never copied and never put in an address.
- **What the browser is given.** A cookie that opens the journal page, the board and the store
  pages, which only read. It opens nothing else: the tools, the hooks and stopping the service still need the
  token. No script can read the cookie, and the browser leaves it out of every request another
  website starts. It lasts 12 hours, or until the service stops. After that,
  `chronicle local open` signs you in again.
- **Signing every browser out.** Stop the service and start it again:

  ```bash
  chronicle local stop
  ```

  ```bash
  chronicle local start
  ```

  The service keeps sign-ins in its memory and nowhere else, so a stop forgets them all.
  `chronicle local status` says how many browsers are signed in.
- **How the link reaches the browser.** On macOS and Windows it goes into a file only you can
  read, `sign-in.html` in the store folder, and the browser is asked to open that file. The link
  is then never on a command line, where another account on the same computer could see it. The
  file is replaced at the next sign-in and removed when the service next starts, and the link in
  it has stopped working long before. On Linux the link is the address the browser is asked to
  open, because a browser installed as a snap or a flatpak cannot read such a file. On a Linux
  computer that several people use, another account could see that address for a moment. If
  someone else used your link first, the page says that the link does not work, and how to sign
  every browser out.
- **Where there is no browser to open,** or with `--no-browser`, the command shows the link, to
  paste into a browser on the same computer within the minute.
- **The token still signs in too.** Open `http://127.0.0.1:24766/journal.md` yourself and the
  browser asks for a name and a password: any name, and the token as the password. A link to one
  of these pages that sits on another website asks the same way, since the browser leaves the
  cookie out of a request another website starts. Typing or pasting the address does not.
- **On a computer several people use.** A browser keeps a cookie for the computer's name,
  127.0.0.1, and not for one port of it. If you open a page that another account serves on
  another port of the same computer, in the browser you signed in with, that page's server is
  sent the cookie, and could read the journal and store pages with it until the sign-in ends. It
  could not write anything, and it never gets the token. On a computer only you use this does not
  come up.
- **What was checked.** The whole sign-in was run in a real browser, Chromium, on Linux, both
  ways: with the link in a file and with the link as the address. Handing the file to the browser
  on macOS and Windows is tested against stand-ins, and the "real machines" workflow runs it on a
  real Mac and a real Windows machine when a person starts it.

### Backups

A backup is a whole copy of the store in one file, in the `backups` folder inside the store folder.
It is made through SQLite's own backup, so it is whole even while the service is writing, and it is
checked before it counts. Only you can read it, on Windows too, where it has an access list of its
own. It holds the journal, the records and the conversation copies. It does not hold the token or
the settings.

A local service makes copies by itself, in the way you chose at setup:

| Choice | What the service does |
| --- | --- |
| `rolling` | A copy a day. The 7 newest are kept, and one a week for the 4 weeks before them. Older ones are removed. Setup offers this first. |
| `all` | A copy a day. Every copy is kept, so the folder grows by one store's size each day. |
| `manual` | No copy by itself. |

And you can make one at any time:

```bash
chronicle backup
```

- **Nothing of yours is removed.** Only the daily copies the service made itself are ever removed,
  and only under `rolling`. A copy you asked for is kept until you remove it. The store itself is
  never touched.
- **The names.** A daily copy is `chronicle-2027-03-09.db`, and one you asked for is
  `chronicle-2027-03-09T101500Z-asked.db`. The days are UTC's, as the store's times are.
- **To change the choice,** run `chronicle local setup --backups all`, or another of the three.
- **Any store.** `chronicle backup --store FOLDER` makes a copy of any store, a server's among
  them. A local service makes copies by itself as you chose at setup; a service anywhere else does
  when `CHRONICLE_BACKUPS` says so, and the container's does (see [In your own cloud account](cloud.md#in-your-own-cloud-account)).
- **Never one that would not fit.** A copy that would leave the disk with less than 16 MB free is
  not begun, and the service says so in its log and on `/health`, under `backups`. `/health` also
  says how full the disk is.
- **These copies sit on the same disk as the store.** They protect against a damaged store and
  against a mistake. They do not protect against losing the disk or the computer, so copy the
  `backups` folder somewhere else as well if the store matters to you.

To put a backup back, name it, then stop the service and start it again. `chronicle restore` alone
lists the copies there are:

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

- **What the start does.** Before it opens the store, the service moves the present store, the file
  `chronicle.db` and the two that sometimes sit beside it, into a folder of its own named for the
  time in `set-aside`, in the store folder. Then it puts the copy in its place, read through
  SQLite, so whatever the copy still holds in a log beside it (a file whose name ends in `-wal`)
  comes back too. Nothing is deleted.
- **What is refused.** A copy that is not there, does not pass SQLite's own check, is not a
  Chronicle store (one without the tables every Chronicle store has, whatever layout number it
  claims), or holds a newer layout than this version knows is refused when you name it, and again
  at the start, and so is one there is no room for. The store then stays exactly as it is, and
  `chronicle restore --list` says why.
- **A copy kept elsewhere** is named by its path.
- **To call it off** before the start: `chronicle restore --cancel`.
- **By hand,** which any version of Chronicle can follow: stop the service, move `chronicle.db*`
  out of the store folder, copy the backup in as `chronicle.db`, and start the service.

**Going back to an older version.** A newer version changes the store's layout the first time it
starts, and an older version cannot read the new layout. So the service copies the store before
it changes the layout, as `chronicle-2027-03-09T101500Z-before-layout-24.db`, checks the copy, and
keeps it: nothing removes it. A start that stops short of the change makes no second copy of the
same store: the next start keeps the first, but only when it holds the store exactly as it is and
passes SQLite's own check. If the copy cannot be made, for want of room, the service does not
start, and says why in its log; `CHRONICLE_COPY_BEFORE_UPDATE=off` lets it go ahead without one. A
command that opens the store by itself, such as `chronicle stats`, makes no copy: after an update,
start the service first. Going back means naming that copy with `chronicle restore`, then putting
the older version in place, and only then starting it; this works when the version you go back to
is this one or a later one. Never point an older version at a store a newer one has opened. It refuses the store, but a version from before layout
18 changes it first: it puts back the index of the old rule, one text once in the whole store,
before it refuses. This version reads a store's layout before it writes anything, so it leaves a
newer store exactly as it found it, and it takes that old index out again at every start, so a
store an older version touched is whole again the next time this one opens it.

**What a store must hold to open.** Before it writes anything, the service reads the store's whole
catalog, every table, index, trigger and view, on a connection that cannot write, and holds it to
the catalog of the layout the store says it is at: the one the main line's own code made at that
layout, from layout 1 to this version's. Something the layout does not have, something it has that
is missing, or something of another shape, and the service refuses the store, says which in its
log, and leaves the file exactly as it was. So a trigger or a view anything else put in the store
never runs, whatever its name, a store a branch made under a layout's number does not open, and
neither does another product's store, which numbers its layouts its own way. Only SQLite's
own are left to SQLite: the tables it makes for its statistics and for AUTOINCREMENT, and the
indexes a key makes, which have no SQL. A refused store can gain two SQLite helper files beside it,
`chronicle.db-wal`, empty, and `chronicle.db-shm`; they hold no records. A store a writer left
with a hot rollback journal is refused untouched, the journal too. A store a writer is still
writing is not refused: the start waits five seconds for it, then says the store is locked. A
catalog SQLite itself will not read, such as a row put in by hand that it finds malformed, is
refused untouched as well, in Chronicle's words. A start a refusal stops shows those words alone:
SQLite's own message, which quotes names from the store, is never printed above them. A search
index dropped by hand is
missing too; `chronicle rebuild` rebuilds indexes that are there but empty. One thing is let
through: the index of the old rule that a version from before layout 18 puts back, which this
version takes out again.

**A start is all or nothing.** Everything a start writes is one transaction: a new store's tables,
or every move from the store's layout to this version's and what each start fills in after them.
Cut short anywhere, by an error, a full disk or the process killed, it leaves the store exactly as
it was, and the next start does all of it again. So this version never leaves a store half moved,
holding part of a layout it is not at, and a new store cut short in its first start is still empty,
and new. A store an older version left half moved is refused, and the copy taken before the change
puts it back.

## Commands for each setting

Each of the background work's settings has a command, and so has the one for conversation copies.
Given no value, a command shows the current one and where it comes from. Given one, it checks the change, saves it, and says so. `--clear` removes
what was saved. Every command takes `--store` for the store folder, or reads `CHRONICLE_STORE_PATH`.

| Command | What it does |
| --- | --- |
| `chronicle settings` | Every setting, its value, where it comes from, and whether the service would start with them. |
| `chronicle provider NAME` | The provider, from the list in [The background work](background.md#the-background-work), or `none` to switch the background work off. Give `--model` and `--address` in the same step where the provider needs them. |
| `chronicle model NAME` | The main model. |
| `chronicle fallbacks MODEL ...` | The models tried after it, in order. `provider=model` for one on another provider, `none` for no fallbacks. |
| `chronicle effort VALUE` | How hard the model is asked to think. |
| `chronicle address URL` | The provider's address. `--provider NAME` gives a fallback provider's. |
| `chronicle price IN OUT` | The main model's price, in US dollars per million tokens. |
| `chronicle key [PROVIDER]` | A provider's key, kept in this computer's keychain. |
| `chronicle copies on` or `off` | Whether the hooks keep each prompt and reply. It is not one of the background work's settings. |

For example, to call OpenAI's `some-model` with your key:

```bash
chronicle provider openai --model some-model
```

```bash
chronicle key
```

```bash
chronicle enrich --check
```

- **Where settings are saved.** In `settings.json`, in the store folder, readable only by you. No key
  and no token is ever written there.
- **The environment wins.** A setting in the environment is read before a saved one, so a service
  set up with an env file keeps working as it did. The commands say when that happens.
- **Nothing broken is saved.** Each change is checked as the service would read it. A change the
  service would refuse to start with is refused, and nothing is saved.
- **Changing the provider** clears the model, fallbacks, effort, address and price saved for the one
  before, since they belong to it.
- **When it takes effect.** The service reads its settings when it starts, so restart it after a
  change.
- **Keys.** `chronicle key` asks for the key at a hidden prompt in your own terminal, and saves it in
  the computer's keychain: the macOS Keychain, the Windows Credential Manager, or the Secret Service
  on Linux. It never takes a key from the command line or from a pipe, and never shows one. It needs
  the keychain extra: `pip install -e ".[keychain]"`. A key in the environment wins over one in the
  keychain. In a container or on a server, which usually has no keychain, set the key in the
  environment instead.
