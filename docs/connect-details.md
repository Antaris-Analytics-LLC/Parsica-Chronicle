# Connecting Claude Code and Codex: the details

One of Parsica Chronicle's documents. The [README](../README.md) has the short version, and [the index](index.md) lists them all.

The details behind [Connecting Claude Code and Codex](connect.md), for anyone who wants them: how each
part works, what was checked, and what no person has run yet.

## Connect Claude Code and Codex

**The bridge.** A tool reaches the local service through `chronicle mcp`, which it starts for itself.
The bridge reads the token where setup put it, and starts the service when it is not running, so no
tool's own settings ever hold the token. Any tool that can start a local MCP server, the Claude
desktop app among them, can start `chronicle mcp` the same way.

### The Claude Code plugin

The setup tool's four steps, in full:

1. **Python.** It finds Python 3.12 or newer: the one running it, those on your PATH, the `py`
   launcher on Windows, and where the usual installers put one. With none, it says what to install
   and changes nothing.
2. **The program.** It installs Chronicle into `program` in the store folder, from the plugin's copy of
   the code. Chronicle's three packages come from the Python Package Index, so this needs the network.
3. **The service.** It runs `chronicle local setup` with your two answers (see
   [On your own computer](local.md#on-your-own-computer)).
4. **Claude Code.** It runs `claude mcp add` at user scope, for every project, with the program
   folder's own Python. Claude Code starts a plugin's own tool server without a shell, which on Windows
   cannot be counted on to find bash, so setup connects it this way on every system. When `claude` is
   not on the PATH, setup prints the one line to run where it is.

The plugin's hooks then give each new session the journal and keep the copies. Until Chronicle is set
up they do nothing, but a session start says in one line that it is not set up yet. **On Windows they
run through `bash`, so they need Git for Windows,** which brings Git Bash. Without it, by Claude Code's
documentation, each fails with a notice and the session goes on with Chronicle's tools but no journal
and no copies; no Windows computer without Git for Windows has run that yet. With the plugin off,
`chronicle claude connect` writes hooks that need no Git Bash (see
[Without the plugin](connect.md#without-the-plugin)).

- **Installing the plugin.** The list is `.claude-plugin/marketplace.json`, named `parsica-chronicle`
  as the Codex list is, and it lists the one plugin, `parsica-chronicle`, at the repository's root. In
  a terminal, `claude plugin marketplace add` with the repository's name or a copy's folder adds it,
  and `claude plugin install parsica-chronicle@parsica-chronicle` installs the plugin with the user
  scope, with no panel. In a Claude Code session in a terminal, the only place `/plugin` runs,
  `/plugin marketplace add` and `/plugin install` with the same words do the same, except that
  `/plugin install` opens the plugin's details in `/plugin` first, where you choose the scope:
  "Install for you (user scope)" is the one for every project. By Claude Code's documentation, the
  terminal, the desktop app's local sessions and the VS Code extension read the same settings, so a
  user-scope install shows in all three, though not in cloud sessions; the desktop app's plugin
  browser shows the plugins of lists already added, and the documentation gives no way to add a list
  there. No person has added the list by the repository's name yet. For one session only,
  `claude --plugin-dir` with a copy's folder loads the plugin without installing it (see
  [One more test](testers-details.md#one-more-test-if-you-are-comfortable-in-a-terminal) in the testers'
  guide).
- **Updates,** by Claude Code's documentation. A list like this one is not updated in the background
  until you turn that on for it, on the Marketplaces tab in `/plugin`. To update now: "Update now" on
  the plugin, on the Installed tab in `/plugin`, or
  `claude plugin update parsica-chronicle@parsica-chronicle` in a terminal. A plugin installed from a
  list added by the repository's name is a copy, and a new copy comes only when the version in its
  `plugin.json` changes. One installed from a list added from a copy's folder is loaded from that
  folder in place, so a change to the copy comes with the next session, whatever the version says.
  Removing the list, with `claude plugin marketplace remove parsica-chronicle`, uninstalls the plugin
  too, which is why a copy in a new folder is added and installed again from there.
- **What was checked.** On Linux, for real: `claude plugin validate`; the setup tool from a first
  install to remove, in a throwaway home folder, with pip fetching the real packages; `claude mcp list`
  reaching the bridge it registered; the hook launcher against that install; and the setup tool on
  Python 3.8 and 3.9, where it found a newer Python by itself. With Claude Code 2.1.339, the list:
  `claude plugin validate` with it in place, plain and with `--strict`; the list added from a copy's
  folder; the plugin installed from it, with its skill and four hooks listed; and Chronicle's own
  check, the one `chronicle claude connect` makes, reading that install as on. Not checked: a Claude
  Code session with the plugin loaded, adding the list by the repository's name, and a Mac or Windows
  computer, where the launcher and the setup tool are tested against stand-ins only. The panel, the
  updates, and what the desktop app and VS Code share are from Claude Code's documentation alone.

### Without the plugin

About the hooks shown under [Without the plugin](connect.md#without-the-plugin):

- **Written for you.** `chronicle claude connect` writes these hooks into Claude Code's settings
  (`$CLAUDE_CONFIG_DIR/settings.json` when that is set), each running the program's own Python by its
  full path. Nothing else in the file changes, and before the first change it is kept as
  `settings.json.before-chronicle`, which only you can read. On Windows each hook is written as the
  program and its words apart, which Claude Code runs without a shell, so Git Bash and PowerShell read
  it alike. The setup tool runs connect when told `--claude-hooks` (see [Codex](connect.md#codex)), and
  again at each later setup while those hooks are there. `chronicle claude status` says which of
  Chronicle's hooks are there and whether the plugin is installed; `chronicle claude disconnect` takes
  out what connect put in.
- **A `settings.json` that is a link,** as a dotfiles folder makes, is left alone: connect and
  disconnect follow no link, change nothing, and name the file it links to, so that you can put the
  hooks there by hand. Setting `CLAUDE_CONFIG_DIR` to that file's folder is no way round it: connect
  would look there for Claude Code's record of its plugins, which is not there, and would write a
  `settings.json` there whatever the linked file is called.
- **Never twice.** When the plugin is installed for every project and switched on, it brings these
  hooks itself, so connect writes none and takes out any it wrote before. It reads that from Claude
  Code's own record, `plugins/installed_plugins.json`, and the `enabledPlugins` setting. A plugin loaded
  with `claude --plugin-dir` is recorded nowhere, so connect writes the hooks beside it, and the session
  still reads the journal once (see below). When the record cannot be read, connect writes them and
  says so.
- **What a hook prints.** `chronicle hook start` prints the journal, for the session to read;
  `chronicle hook turn` and `chronicle hook end` print nothing. Whatever goes wrong, a hook prints
  nothing and ends with status 0. A hook command that is itself written wrong says so and ends with
  status 1, and so does one stopped by Ctrl+C.
- **Every start.** The start hook runs when a session starts, is resumed, after `/clear`, after a
  compaction, and on a fork, as Codex's does. A compaction keeps its session (the same id and project,
  nothing new registered) and reads the journal again as it stands. A fork is "a new session forked
  from an existing one" (Claude Code's hooks reference, under "SessionStart"), from `--fork-session`,
  `/fork` or `/branch`: it has an id of its own and reads the journal as any new session does.
- **The journal once a start.** When two sets of Chronicle's hooks run for one start (the plugin's and
  these), the session reads the journal once: a second start of the same session and kind (a start, a
  resume, a `/clear`, a compaction) within 30 seconds, with no end between, gets nothing to read. Each
  prompt and reply is kept once too. The service keeps this in memory only, so a restart forgets it.
- **When the service is down,** a session start starts it and waits for it and the journal until 25
  seconds from the hook's own start, inside the 30 its client gives, so a computer slow to start it
  from cold still gets the journal. A service that cannot start holds no session up. A turn does not
  wait: it starts the service for the turns after it, and that turn's copy is not kept.
- **What was checked.** On Linux, for real, against the local service: the bridge as a child process
  fed one JSON message a line, as a client feeds it; the hook commands with the JSON Claude Code sends;
  and Claude Code's own client reaching the bridge through the `claude mcp add` line. Not checked: a
  Claude Code session itself.

### The Codex plugin

- **Installing the plugin.** Chronicle's repository is a Codex marketplace of its own, with the one
  plugin in it. The repository is public, so `codex plugin marketplace add` with its name,
  `Antaris-Analytics-LLC/Parsica-Chronicle`, adds it, and `/plugins` in Codex installs the plugin. No
  person has added it by its name yet. A copy of this repository works the same way:
  `codex plugin marketplace add` with the copy's folder. The skill comes with the next session you
  start.
- **No hooks in the plugin.** Codex's hooks stay in Codex's own settings, where
  `chronicle codex connect` writes them, for the desktop app and the command line alike. A plugin's own
  hooks run only in the desktop app, for a plugin installed by hand, and a plugin with hooks cannot be
  listed in OpenAI's plugin directory. The manifest names no hooks, so Codex never runs the Claude Code
  plugin's `hooks/hooks.json`.
- **Its files.** The manifest, `plugin.json` at the repository's root in OpenAI's portable form, sits
  beside Claude Code's `.claude-plugin/plugin.json`; the marketplace is
  `.agents/plugins/marketplace.json`. Both name the same plugin, `parsica-chronicle`, at the same
  version as the Claude Code plugin.
- **What was checked.** The manifest and the marketplace, by tests against OpenAI's documentation. On
  Windows with Codex 0.170.0, in throwaway profiles: `codex plugin marketplace add` with a copy's
  folder; `/plugins` installing the plugin, which listed its setup skill and started nothing by itself;
  a new session with no hooks from the plugin and no trust prompt for any; and, signed in, the guided
  setup, which asked about Claude Code and ran the setup tool with the answer. Not checked: Codex on a
  Mac or on Linux.

### Codex

The install line and `chronicle codex connect` are under [Codex](connect.md#codex).

Setup keeps these answers (`--no-claude` or `--claude-hooks`, and `--codex` or `--codex-project`) in
the store folder's settings. The install line run again with none of them, to update or to set up
again after a remove, connects Claude Code and Codex as chosen, from either one; an answer given again
replaces the one kept. `chronicle clients` says what is kept and changes an answer: `--claude yes` or
`no`, and `--codex every`, a project folder's full path, or `no`. It connects and disconnects nothing
itself; setup does, each time it runs.

- **What `chronicle codex connect` writes.** In Codex's settings folder, `$CODEX_HOME` or else
  `~/.codex`: Chronicle's tool server and `[features] hooks = true` (which turns Codex's hooks on) in
  `config.toml`, and Chronicle's hooks in `hooks.json`. A `hooks = false` already there is left as it
  is, and connect says so: sessions then get the tools but no journal and no copies. Nothing else in
  either file changes. Before the first change each file is kept as `config.toml.before-chronicle` or
  `hooks.json.before-chronicle`, which only you can read.
- **Who can read them.** A file connect makes is yours alone, on Windows too. One already there keeps
  who could read it, on Windows its access list as well: connect replaces it as Windows does
  (`ReplaceFileW`), which moves the old file aside under a name starting `.~`, and connect then deletes
  that. A program holding it for a moment, such as a virus scan, is waited for, about a second in all;
  if it is still held, the new file stands and connect names the file it left, which can be deleted. When
  connect stops on an error it names every file it left, above all an old file Windows moved aside and
  would not move back: the file as it was, now only under its `.~` name, to be renamed back.
- **What stops connect,** before it writes anything, and is said: another tool server named
  `chronicle`; a file that cannot be read as TOML or JSON; and a file that is a link, as a dotfiles
  folder makes. Connect and disconnect follow no link: they write neither file, and say which file the
  link points to, so that you can change it by hand. When `config.toml` and `hooks.json` both link to
  files of their own names in one folder, connect names that folder: run it again with `CODEX_HOME` set
  to it, and it writes both files there, which Codex reads through the links. With only one a link, or
  a link to a file of another name, that would write where Codex never reads, so connect does not offer
  it.
- **One project instead.** `--project` and a folder writes the same into that project's `.codex`
  folder, for that project's sessions alone. Codex reads it once the project itself is trusted.
- **A session's project** is its folder's name, as for Claude Code, in the letters a Codex project
  takes: lowercase, with anything but the letters a to z, digits, dots, dashes and underscores made a
  dash. A session in a cloud session's `/workspace` has no project, as a Claude Code session there has
  none, and neither has one in a folder whose name has no letter a to z or digit. None is given
  automatically, so that `memory_open` with `subject` can give it one later. A folder named `general`
  gives the project `general`.
- **What a Codex session reads** is what a Claude Code session on the same project reads, read for
  read. Its opening and `memory_open` hold the board with every project's open items, every pin, the
  latest handoff of its project and of each other one, the notes for it from every project, and recent
  checkpoints: in the opening its project's first, then other sessions', and in `memory_open` the newest
  from every session, with recent records from every project. `journal_read` holds the board and the
  notes for it from every project, then the latest handoff and the checkpoints of its own project only,
  or of every project for a session with none; with `subject`, another project's. `memory_open` naming
  another project answers about it: a session with a project keeps its own, and one with none takes the
  one named. Focus mode keeps a Codex session to its own project, as it does a Claude Code one (see
  [Focus mode](features-details.md#focus-mode)).
- **Each event is stored once.** An event Codex sends twice is kept once; two turns in the same words
  are kept as two. A start and an end carry the time the hook saw them, so a session resumed, ended and
  resumed again in the same words opens again: each resume and each end is its own. Two sets of
  Chronicle's hooks see one start at their own moments, so both starts are kept, and the session reads
  the journal once (see [Without the plugin](#without-the-plugin)).
- **An interrupt and a session's end are never lost.** Codex gives these two hooks 3 seconds, the
  program's own start among them. So the hook keeps the event first, before the rest of the program
  loads, as one small file in `outbox`, a folder in the store folder that only you can read (with a
  folder for each Chronicle it sends to), and then sends it. A Codex session's start is kept the same
  way until the service takes it, since a service refuses the events of a session it does not know.
  The hook gives itself a second and a quarter from its own start, leaving room in Codex's 3 seconds
  for the launch, PowerShell's and Python's on Windows: its request has a second to go out, and once it
  is all out, the hook waits a quarter of a second for the answer. The file goes only when the service
  answers that it took the event. Any other answer, or none, leaves it: the service may be busy, down
  or out of reach, or not know the session yet. The next hook on this computer that has time (a start,
  a prompt or a reply, from Codex or Claude Code) sends what waits before its own event, oldest first,
  up to 20 within a second, and the service keeps each once: late at worst. One the service refused
  with an answer such as 400, which says no to the event itself, waits before it is sent again, as long
  again as it had waited and an hour at most, so that it cannot hold up the rest.
- **Windows' path limit.** Without long paths turned on, Windows takes a path of 259 characters at
  most, and it counts a letter past the basic plane, such as an emoji, as two. No path the outbox makes
  is longer by that count, whatever the store folder. When the store folder's own path is longer than
  125 characters, the outbox is in `.chronicle-outbox` in your home folder instead, a folder for each
  store folder, which only you can read. With no home folder to be found, such an event has nowhere to
  be kept.
- **An event that cannot be kept is never silent:** the hook still sends it, waits for the answer to the
  end of its second and a quarter, says on its error output what happened, and ends with status 1,
  which Codex reports and no session stops for.
- **When a hook cannot read what it needs just then,** it keeps a Codex interrupt, end or start for a
  later hook, says so on its error output, and ends with status 0, since nothing is lost, or with
  status 1 only when the event could not be kept either. A prompt or a reply, which nothing keeps, is
  said not sent.
  - **A token that cannot be read just then,** from its file or the keychain, or a keychain entry that
    cannot be named because no home folder can be found: the event goes with a later hook that can read
    it. The keychain's answer, and a start of the service on this computer when it is found down, each
    have only the time the hook has left, so neither holds it past its second and a quarter.
  - **Settings that cannot be read just then.** The store folder's `settings.json` says which
    Chronicle this computer sends to, and whether Chronicle was removed here. A hook that cannot read
    the settings at that moment (on Windows, while another command replaces the file or a scan holds
    it) reads them again for a quarter of a second, which is nearly always enough. If it still cannot,
    no one can tell which Chronicle the event is for, so it is kept aside, in a folder of its own in the
    outbox. The next hook that reads the settings moves it to the folder of the Chronicle the settings
    name then, in its place in its session's order, and says which Chronicle on its error output. It is
    sent there and to no other, so an event kept aside while you switched Chronicles goes to the one you
    switched to. After `chronicle local remove` or `chronicle cloud remove`, nothing kept aside is filed
    or sent, and it stays as it is until Chronicle is set up again. A settings file that reads but
    cannot be used (one that is not valid JSON, say) is treated the same way: the events wait aside
    until it is put right.
- **No store folder to be found.** With no store folder named (no `--store` and no
  `CHRONICLE_STORE_PATH`) and no home folder to be found, the hook cannot tell which store folder is
  meant, nor read a `~` in one named. It says so in a sentence on its error output and ends with status
  1, which no client stops a session for; nothing is kept or sent.
- **A session's events keep their order.** None goes ahead of an older one of the same session that is
  still waiting, so an end kept while the service was down reaches it before that session's resume. An
  event kept for one Chronicle only ever goes to that one, and after `chronicle local remove` or
  `chronicle cloud remove` nothing is sent and the outbox stays as it is.
- **An end older than a resume does not close it.** A start or resume goes at once all the same, since
  it brings the session its journal. An end of that session still waiting when the service takes the
  resume goes marked as older than it; the service stores it so, and the session stays open until its
  own end.
- **The model goes with each event.** The hook passes on the model Codex names with a session start, a
  prompt and a reply; [Which model wrote it](features-details.md#which-model-wrote-it) says what is kept.
- **What was checked.** On Windows, with the Codex desktop app and command line, in throwaway profiles:
  setup with `--codex`; the hooks in every session, and in a trusted project's own `.codex`; the trust
  prompt; the events and their fields; what Codex takes back from a hook; Chronicle's tools; the journal
  reaching a new session's first request to the model; a prompt and its reply kept once;
  `chronicle codex status` and the setup tool's status; setup again leaving five hooks, not ten; and
  `remove` taking out every one of Chronicle's hooks and leaving another hook in place, after which a
  new session started nothing and kept nothing. On Linux, for real: connect, connect again with no
  change, and disconnect, on a Codex settings folder with settings of its own; and the hook command with
  Codex's hook JSON against the real service, a repeated event stored once. Not checked: Codex on a Mac
  or on Linux.
