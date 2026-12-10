# Chronicle on your own computer: the details

One of Parsica Chronicle's documents. The [README](../README.md) has the short version, and [the index](index.md) lists them all.

The details behind [Chronicle on your own computer](local.md), for anyone who wants them: how each
part works, what was checked, and what no person has run yet.

## On your own computer

**Setup's choices.** At a terminal, `chronicle local setup` asks two things, Enter taking the first
choice, and says what it did; elsewhere it takes the defaults. Each flag below picks without asking.

- **The token:** `--token-store file`, the default, or `keychain`, which gives each store folder an
  entry of its own (the usual folder's keeps the name it always had). It is never shown, and never
  written into a settings file or the login entry. For `keychain`, setup first installs `keyring`, the
  package that reaches the keychain, where it is missing (see Keys, under
  [Commands for each setting](#commands-for-each-setting)). If it cannot, setup stops before the token
  goes in the keychain, and says to run it again with `--token-store file` to keep it in a file.
- **Backups:** `--backups rolling`, the default, `all` or `manual` (see [Backups](local.md#backups)).
- **The store folder:** `--store`, or `CHRONICLE_STORE_PATH`, names another one.
- **The login entry:** a launch agent on macOS, a systemd user service on Linux, an entry in your
  startup list on Windows, none needing administrator rights. `--no-login-start` leaves it out.
- **The port:** `--port` picks another than 24766.

**How it differs from a server.** It is the service of [Try the service](development.md#try-the-service),
set up for you.

- **This computer only.** It answers only requests addressed to 127.0.0.1 or localhost, so a web page
  that points a name of its own at your computer is refused before the token is looked at. Every
  request still needs the token, since any program on the computer can reach the address. There are no
  `/t/<token>/` addresses.
- **Who can read the store.** On macOS and Linux the store folder is closed to every other account. On
  Windows, a folder setup makes with Python 3.12.4 or later is closed to every other account but the
  administrators and the system; a folder that was there already, or one made by an older Python, keeps
  its place's protection, which in your user profile is your account and the administrators. Every file
  Chronicle keeps private is yours alone from the moment it is made, on Windows too, with an access list
  of its own: the store itself, `chronicle.db`, the token, the settings, the sign-in file, backups and
  the lists beside them, the log and what waits in the outbox. SQLite's `chronicle.db-wal` and
  `chronicle.db-shm` follow the store on macOS and Linux and the folder on Windows. A store an earlier
  version made is closed to every other account the next time it opens, on macOS and Linux, with the two
  beside it; on Windows it keeps the protection it has, its folder's.
- **Kept up.** On macOS and Linux the system starts the service again if it dies, but not after you
  stop it. On Windows it starts at login, and `chronicle local start` starts it at other times.
- **Its log,** `local.log` in the store folder, is yours alone and never holds the token. Past 2 MB it
  moves aside, keeping two older ones. A service that cannot start writes why there, and
  `chronicle local start` and `chronicle local setup` pass it on.
- **Its settings** are in the store folder, and the service reads a change when it next starts:

  ```bash
  chronicle copies off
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
- **What was checked.** The service and every command, for real, on Linux with no systemd user
  session, as they stood before this version: what this version changed is checked where each part is
  described. The three login entries, against stand-ins. `tools/real_machine_check.py` runs all of
  local mode on a real machine, and the "real machines" workflow runs it on GitHub's own Mac and
  Windows machines when a person starts it. The whole suite, the real service among it, runs on
  GitHub's own Windows machine on every pull request.

### After a remove

`chronicle local remove` stops the service, takes the login entry away, and leaves a mark in the store
folder's settings that switches Chronicle off on this computer until you set it up again. Its hooks and
tools then do nothing and never start the service, even where they are still connected: a Claude Code
or Codex session start says in one line that Chronicle was removed, and a client connected to the
bridge is told the same. `chronicle local start` and `chronicle local open` still run the service, to
read the journal, with the hooks and tools off. `chronicle local status` shows `Removed`. Setting it up
again, with `chronicle local setup` or by asking a session, takes the mark away and keeps the store,
the token and every choice.

**What was checked.** On Linux, for real, in a throwaway home folder: the setup tool's install and
remove, the plugin's hook launcher, the bridge, `chronicle local status`, `chronicle local start`, and
setting it up again. On Windows with the Codex desktop app, in a throwaway profile:
`chronicle local remove` alone, after which a new Codex session got the one line and no journal, its
tools gave the removed answer, the service stayed down and nothing was kept, and setting it up again
brought the journal back. Not checked: a real Claude Code session with the plugin loaded, on any
system, and a Mac.

### The journal and the store in a browser

```bash
chronicle local open
```

This opens the journal page, signed in, and starts the service first if it is not running.
`chronicle local open board` opens the bulletin board (see [The board](features-details.md#the-board)), and
`chronicle local open store` the pages that browse and search the store (see
[Look at the store](features-details.md#look-at-the-store)). `front`, the board's older name, still opens it.

- **The sign-in link** works once, for one minute, and the token is not in it. The token is never
  shown, never copied and never put in an address.
- **The cookie** the browser is given opens the journal page, the board and the store pages, which only
  read, and nothing else: the tools, the hooks and stopping the service still need the token. No script
  can read the cookie, the browser leaves it out of every request another website starts, and it lasts
  12 hours or until the service stops; then `chronicle local open` signs you in again. Stopping and
  starting the service signs every browser out, since it keeps sign-ins in its memory alone.
  `chronicle local status` says how many browsers are signed in.
- **On macOS and Windows** the link goes through `sign-in.html` in the store folder, a file only you can
  read, so it is never on a command line, where another account could see it. The file is replaced at
  the next sign-in and removed when the service next starts, long after its link stopped working. **On
  Linux** the link is the address the browser is asked to open, because a snap or flatpak browser cannot
  read such a file, so on a Linux computer several people use, another account could see it for a
  moment. A link someone else used first opens a page that says it does not work, and how to sign every
  browser out.
- **With no browser to open,** or with `--no-browser`, the command shows the link, to paste into a
  browser on the same computer within the minute.
- **The token signs in too.** At `http://127.0.0.1:24766/journal.md` the browser asks for a name and a
  password: any name, and the token. A link to these pages on another website asks the same way, since
  the cookie is left out of such a request. A typed or pasted address does not.
- **On a computer several people use,** the cookie belongs to 127.0.0.1, not to one port of it. A page
  another account serves on another port, opened in the browser you signed in with, is sent the cookie,
  and could read the journal and store pages until the sign-in ends. It could write nothing, and never
  gets the token.
- **What was checked.** The whole sign-in, in a real Chromium on Linux, with the link in a file and as
  the address. Handing the file to the browser on macOS and Windows is tested against stand-ins, and
  the "real machines" workflow runs it on a real Mac and a real Windows machine when a person starts
  it.

### Backups

A backup is a whole copy of the store in one file, in the `backups` folder inside the store folder. It
is whole even while the service is writing, since SQLite's own backup makes it, and it is checked
before it counts. Only you can read it. It holds the journal, the records and the conversation copies,
not the token or the settings.

- **The names:** `chronicle-2027-03-09.db` for a daily copy, `chronicle-2027-03-09T101500Z-asked.db`
  for one you asked for. The days are UTC's, as the store's times are.
- **Any store:** `chronicle backup --store FOLDER` copies any store, a server's among them. A service
  anywhere else makes copies by itself when `CHRONICLE_BACKUPS` says so, as the container's does (see
  [In your own cloud account](cloud.md#in-your-own-cloud-account)).
- **Never one that would not fit:** a copy that would leave the disk with less than 16 MB free is not
  begun, and the service says so in its log and on `/health`, under `backups`. `/health` also says how
  full the disk is.

**To put a copy back,** name it, then stop the service and start it again (see
[Backups](local.md#backups)). At that start, before it opens the store, the service moves
`chronicle.db`, and the two files that sometimes sit beside it, into a folder named for the time in
`set-aside`, in the store folder. It then puts the copy in its place, read through SQLite, so what the
copy still holds in its `-wal` log comes back too. Nothing is deleted. A copy is refused, when you name
it and again at the start, if it is not there, fails SQLite's own check, is not a Chronicle store (it
lacks the tables every Chronicle store has, whatever layout number it claims), or holds a newer layout
than this version knows; at the start, so is one there is no room for, and any copy while the one put
back before is not yet written down in `restores.log`. The store then stays exactly as it is, and
`chronicle restore --list` says why. A copy kept elsewhere is named by its path, and
`chronicle restore --cancel` calls a restore off before the start.

**A restore keeps the connectors' keys.** This is for a Chronicle in the cloud: ChatGPT and Claude
never connect to one on your own computer, which has no public address. A restore puts back
everything in the copy but the keys. Before the copy takes the store's place, the connectors and
their keys, with the service's record of its tokens and its rule for keys that go unused, are taken
from the store it replaces into the file that goes in: the copy itself stays as it was made. So a
key ended since the copy was made stays ended, a working key keeps working, one approved after the
copy was made still works, and the next start still checks the Chronicle token against the record
taken from the store it replaces. A key only the copy holds, as when the store was lost and the
service started on a new, empty one before the copy went back, cannot be kept: it ends, with the
restore as the reason, and its connector stays listed, so it asks to connect again and the token
alone connects it.

Where the keys cannot be taken from that store, every key ends instead: those the copy holds are
ended in the file that goes in, and one only that store held goes with it into `set-aside` and opens
nothing either. That is so where there is no store to take them from, where it could not be read,
where it or the copy is from before Chronicle kept keys in its store, where the copy keeps its keys in
another form than that store, or where they could not be written into the copy. A connector added
after the copy was made is then not in the store at all: it is told no reason, and if it shows a page
saying the request cannot be used, or the token does not connect it, remove it in ChatGPT or Claude
and add it again. If the keys can be neither taken over nor ended, the copy is not put back, and the
store stays as it is.

When you name a copy, and a connector holds a key, `chronicle restore` says what will become of the
keys, and why any will end. After the start, `chronicle restore` and `chronicle restore --list` say
how many were kept or ended, and why. A connector whose key ended asks to connect again: you paste
the token on the page of your own Chronicle that opens, as the first time, and once it is accepted, a
short page says when and why that connector's old key ended, and you carry on.
`chronicle oauth list` gives each key's state after when it was approved: `active`,
`active, ends TIME unless it is used`, or `ended TIME: REASON`. For a restore, the reason is "a copy
of the store was put back and the keys could not be kept".

**A start cut off while it puts a copy back,** by the power going or the process killed, is put right
by the next start, before anything else. Where the copy was not yet in the store's place, the store
goes back where it was, whole, and the restore, or the going back, is done again from the beginning;
where it was, what is left of the restore is finished, and while its line cannot be written in
`restores.log`, each start says so and no other copy is put back. A start never makes a new, empty
store in its place: where that store has gone from `set-aside` since, the service does not start on an
empty folder, and its log says what to do. Where a store was put in the folder meanwhile, by a command
or another version, both stand and nothing is moved. The service runs on the one in the folder, and
what is written meanwhile goes into it. It says at each start, and in `chronicle restore`, where the
other is and how to put it back. Until it is put back, or its folder is moved out of `set-aside`, no
other copy is put back, and no start goes back by itself.

**By hand,** as any version of Chronicle can follow: stop the service, move `chronicle.db*` out of the
store folder, copy the backup in as `chronicle.db`, and start the service. Put back this way, the
restore itself takes nothing over and ends no key: the keys are the copy's, as they stood when it was
made, so one ended since is open again, and one approved since is gone. `chronicle oauth list` shows
them, and `chronicle oauth revoke` with a key's id ends that one.

**Going back to an older version.** A newer version changes the store's layout the first time it
starts, and an older version cannot read the new layout. So the service first copies the store, as
`chronicle-2027-03-09T101500Z-before-layout-24.db`, checks the copy, and keeps it: nothing removes it.
A start that stops short of the change makes no second copy: the next start keeps the first, as long as
it still holds the store exactly as it is and passes SQLite's own check. When the copy cannot be made,
with no room for it say, the service does not start, and its log says why;
`CHRONICLE_COPY_BEFORE_UPDATE=off` lets it go ahead without one. A command that opens the store by
itself, such as `chronicle stats`, makes no copy, so after an update, start the service first. The
service writes down which copy it made, in `updates.log` in the store folder.

Going back to this version, or a later one, needs nothing done to the store by hand. Started on a
store a newer version has changed, it puts back the copy that update made, by itself, and sets the
newer store aside whole in `set-aside`. Nothing is deleted, and the keys carry over as in a restore,
or end where they cannot. What was written since the update is in the store set aside. When the newer
version starts again, it says in its log at each start, and in `chronicle restore` and
`chronicle restore --list`, where that store is and how to get it back: `chronicle restore` with its
path, then a restart. Putting it back sets the store in use aside first, and the two are never
joined: what was written since the older version started stays in the set-aside folder. The older
version refuses the store instead, as before, and leaves it as it is, where the update made no copy,
with `CHRONICLE_COPY_BEFORE_UPDATE=off` or because a command such as `chronicle stats` made it and
not the service, where that copy has gone or cannot be used, or where there is no room to put it back,
or while a copy put back before is not yet written down in `restores.log`. 1.0.0b1, the release before
this one, does not go back by itself. It holds the same layout as this version, so it starts on a store
this version wrote. To go back to it from a store a later version changed, put back the copy that
update made as **By hand** says, above, with 1.0.0b1 in place before the service starts again.

The settings need nothing done by hand either. `settings.json` holds only what 1.0.0b1 accepts.
What 1.0.0b1 would refuse there, the provider `chronicle provider none` remembers (see
[Commands for each setting](#commands-for-each-setting)) and the name of an Amazon Bedrock key saved
in the keychain, is kept beside `settings.json` in `settings-optional.json`, which 1.0.0b1 never
reads. A version that finds a name there it does not know skips it, says so in its log, and keeps it.
A store folder has no `settings-optional.json` in one case: on Windows, where its path is so long
that `settings.json` only just fits under the 259 characters Windows takes without long paths.
Everything is in `settings.json` there, and where it holds either of the two, going back to 1.0.0b1
takes a step by hand first, with this version, before 1.0.0b1 is put in place:
`chronicle key bedrock --remove` for the key, and for `saved_for`, delete its line from
`settings.json`, or name the provider again, which switches the background work back on.

**A version from before layout 18 changes a newer store.** It refuses the store, but first puts back
the old rule's index, one text once in the whole store, so never start one on a store a newer version
has opened. This version reads a store's layout before it writes anything, so a newer store is set
aside or left as it was found, never changed, and it takes that index out again at every start.

**When a store does not open.** Before it writes anything, the service reads the store's whole
catalog, every table, index, trigger and view, without write access, and holds it to the catalog the
main line's own code made at the layout the store claims, any from 1 to this version's. Anything extra,
missing or of another shape, and it refuses the store, says which in its log, and leaves the file
exactly as it was, though it can gain an empty `chronicle.db-wal` and a `chronicle.db-shm`, which hold
no records. So a trigger or view anything else put in the store never runs, whatever its name, and
neither a store a branch made under a layout's number nor another product's store opens. Only the
tables SQLite makes for its statistics and for AUTOINCREMENT, and the indexes a key makes, are left to
SQLite, and the old rule's index is let through, to be taken out. A store a writer left with a hot
rollback journal is refused untouched, the journal too, and so is one whose catalog SQLite will not
read, such as one with a row it finds malformed. Every refusal is said in Chronicle's words alone:
SQLite's own message, which quotes names from the store, is never printed above them. A store a writer
is still writing is not refused: the start waits five seconds, then says it is locked. A search index
dropped by hand counts as missing; `chronicle rebuild` rebuilds indexes that are there but empty.

**A start is all or nothing.** Everything a start writes, a new store's tables or every move to this
version's layout and what follows it, is one transaction. Cut short by an error, a full disk or the
process killed, it leaves the store exactly as it was, and the next start does it all again. So this
version never leaves a store half moved, and a new store cut short in its first start is still empty.
A store an older version left half moved is refused, and the copy taken before the change puts it back.

**What was checked.** A restore's keys, a start cut off while it puts a copy back, and going back to
an older version, by tests, which stop the program at the right line where a start is cut off.
1.0.0b1's own code, from its tag, started on the store and settings this version wrote and the other
way round, with each key working, or not, as it did before, in a CI job of its own. Not run: a real
kill or power cut during a restore, a real update that changes the store's layout, a restore with a
real ChatGPT or Claude connector, or anything by hand on a Mac or Windows.

## Commands for each setting

- **The store folder.** Given no `--store`, the setting commands, and others such as
  `chronicle enrich` and `chronicle stats`, use `CHRONICLE_STORE_PATH`, and with neither, `.chronicle`
  in your home folder, where a Chronicle is there: its store, or its settings. A `~` typed in `--store`
  is read as your home folder, on Windows too. Nothing is made in a folder nobody named: with no
  Chronicle in the usual folder, such a command stops, makes nothing, and says to name the folder. On a
  computer that connects to a Chronicle in the cloud, it stops and says the store is in the cloud; a
  store on this computer is then named with `--store`. `chronicle serve`, and `chronicle redo` and
  `chronicle reread` with `--run`, still need the folder named.
- **A folder that connects to the cloud takes no settings.** In a folder that is this computer's
  connection to a Chronicle in the cloud, named or the usual one, the setting commands, `chronicle key`
  among them, save nothing and show nothing, and end with status 2. They say where that Chronicle's
  settings are changed: on the service's own page at Fly.io or Render, where its secrets or
  environment variables are kept, or by the same command in the service's shell.
- **The environment wins, but for a saved `none`.** A setting in the environment is read before a saved
  one, so a service set up with an env file keeps working as it did. The commands say when that
  happens. A saved provider of `none` is the one exception: it switches the background work off from
  the service's next start, even where the environment names a provider, so that off is off wherever it
  is said. The command that saves it says so, and how to take the provider out of the environment too.
  A provider saved after that switches the background work on again, and while the environment still
  names one, the environment's is the one that runs.
- **Naming a provider installs what it needs.** Each time `chronicle provider NAME` or
  `chronicle fallbacks` saves, Chronicle installs the package it calls each provider in use with, where
  that package is missing: `openai` for OpenAI, Azure OpenAI, Google Gemini, OpenRouter, Groq, Ollama
  and a custom server; `anthropic` for Anthropic; and `anthropic` with AWS's `boto3` for Amazon
  Bedrock. The providers in use are those the service would call, so where the environment names a
  provider, it is that one's. The package comes from the Python Package Index, into the Python that
  runs Chronicle, and the command says what it installs, and where, first. This needs the network.
  When the install fails, the setting is saved all the same: the command shows the end of what pip
  said and the line to run later, and ends with status 1, and the background work stays off until the
  package is there. Nothing is installed for `none`, or where Chronicle was not installed with pip, as
  in the container.
- **Changing the provider.** A change to another provider clears the model, effort, address and price
  saved for the one before, and fallbacks that name models; a saved `fallbacks none` names no model,
  so it is kept, and the command says so. `chronicle provider none` remembers the provider it switched
  off, as `saved_for` in `settings-optional.json`, beside `settings.json`, where something is saved
  for that provider. The same provider named again then finds it all as it was left, says what it
  kept, and takes `saved_for` out. Where an older version has since changed the provider or what is
  saved for it, the note no longer counts: it is skipped, and the log says so. A Chronicle switched
  off by an earlier version remembers nothing, so its first switch on still clears all but a
  `fallbacks none`.
- **The check.** `chronicle enrich --check` asks the main model alone, one paid call, and its last line
  names the fallbacks it did not ask. `--fallbacks` asks every fallback too, each through its own
  provider and each a paid call. `--models` names models on the main provider for it to ask in place of
  the main model, and does not go with `--fallbacks`.
- **Nothing broken is saved.** A change the service would refuse to start with is refused.
- **Keys.** `chronicle key` asks for the key at a hidden prompt in your own terminal, and saves it in
  the computer's keychain: the macOS Keychain, the Windows Credential Manager, or the Secret Service on
  Linux. It never takes a key from the command line or from a pipe, and never shows one. Before it
  asks, where `keyring`, the package that reaches the keychain, is missing, it installs it as a
  provider's package is installed: from the Python Package Index, into the Python that runs Chronicle,
  saying so first. If that fails, it asks for no key, saves nothing, and shows the end of what pip said
  with the line to run. Nothing is installed for `--remove`, or where Chronicle was not installed with
  pip. `chronicle local setup` and `chronicle cloud setup` install it the same way before they put the
  token in the keychain; where that fails, they stop, and say how to keep the token in a file instead.
  A key in the environment wins over one in the keychain. A container or a server usually has no
  keychain: set the key in the environment there.
- **What was checked.** The store folder, a saved `none`, the installs and the check, a folder that
  connects to the cloud, a change of provider and the two settings files, by tests, none of which
  installs anything. The provider's install once for real, on Linux, in a throwaway Python with no
  provider's package: `chronicle provider anthropic` installed Anthropic's, and a second run installed
  nothing. The store folder's rule, for real, on Linux, in a throwaway home folder. Not run: the
  install of `keyring`, by `chronicle key` or by setup, a real keychain, Amazon Bedrock, or anything
  by hand on a Mac or Windows.
