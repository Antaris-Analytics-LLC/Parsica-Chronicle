# Connecting Claude Code and Codex

One of Parsica Chronicle's documents. The [README](../README.md) has the short version and an index of them all.

## Connect Claude Code and Codex

A tool on your computer reaches the local service through a small bridge, `chronicle mcp`, which
the tool starts for itself. The bridge reads the token where setup put it, and starts the service
when it is not running. So no tool's own settings ever hold the token.

### The Claude Code plugin

The plugin sets Chronicle up for you. Enable it, then ask your session to set up Chronicle. The
session asks you two things, where to keep the token and how to back the store up, and runs the
setup tool that comes with the plugin. The tool does four things and says what it did:

- **It finds a Python 3.12 or newer** on your computer: the one that runs it, the ones on your
  PATH, the `py` launcher on Windows, and the places the usual installers put one. When there is
  none, it says what to install, and changes nothing.
- **It installs Chronicle** into a program folder of its own, `program` inside the store folder,
  from the plugin's copy of the code. Chronicle's three packages come from the Python Package
  Index, so this step needs the network.
- **It runs `chronicle local setup`** with your two answers (see [On your own computer](local.md#on-your-own-computer)).
- **It connects Claude Code** to the service for every project: `claude mcp add` at user scope,
  with the program folder's own Python. Claude Code starts a tool server that a plugin declares
  without a shell, and on Windows that cannot be counted on to find bash, so setup connects it
  this way on every system.

The plugin's hooks then give each new session the journal as it starts, and keep the conversation
copies. Until Chronicle is set up they do nothing, except that a session start says in one line
that it is not set up yet.

For a Chronicle of your own in the cloud, tell the session so when you ask it to set Chronicle up.
The setup tool then installs the program and connects Claude Code the same way, runs no service on
your computer, and hands you one line to run in your own terminal, where you give the token (see
[Claude Code and Codex](cloud.md#claude-code-and-codex) under [In your own cloud account](cloud.md#in-your-own-cloud-account)).

- **New sessions only.** Chronicle's tools and the journal come with the next session you start.
- **Updating.** After the plugin is updated, a session start says that the plugin and the program
  are different versions. Ask to set up Chronicle again: it installs the new code and keeps the
  store, the token and every choice, whether Claude Code and Codex are connected among them (see
  [Codex](#codex)). On a computer whose Python has gone, the same request builds the program folder
  again.
- **Checking and removing.** Ask your session for either. From a copy of this repository, the
  setup tool runs the same way by hand:

  ```bash
  python3 skills/setup/chronicle_setup.py status
  ```

  ```bash
  python3 skills/setup/chronicle_setup.py remove
  ```

  `remove` takes Claude Code's connection and the login entry away and stops the service. It
  leaves the store and the program folder where they are. The plugin itself is removed in Claude
  Code, with `/plugin`. Until then, its hooks do nothing: a session start says in one line that
  Chronicle was removed, and nothing starts the service (see [After a remove](local.md#after-a-remove)). To use
  Chronicle again, ask to set it up: it keeps the store, the token and every choice.
- **Without the claude command.** When `claude` is not on the PATH, setup prints the one line to
  run where it is.
- **Installing the plugin.** Once Chronicle is public, the plugin is listed with the other Parsica
  plugins. Until then, a copy of this repository can be loaded for one session with
  `claude --plugin-dir` and the copy's folder.
- **What was checked.** On Linux, for real: Claude Code's own `claude plugin validate`; the setup
  tool from a first install to remove, in a throwaway home folder, with pip fetching the real
  packages; `claude mcp list` connecting to the bridge it registered; the hook launcher against
  that install; and the setup tool on Python 3.8 and 3.9, where it found a newer Python by itself.
  Not checked: a Claude Code session with the plugin loaded, and a Mac or Windows computer, where
  the launcher and the setup tool are tested against stand-ins only.

### Without the plugin

**Claude Code.** One line, which `chronicle local setup` prints with the full path for your
computer filled in:

```bash
claude mcp add --scope user chronicle -- chronicle mcp
```

`--scope user` makes it available in every project. With that alone a session has Chronicle's tools.

**The hooks** give a Claude Code session the journal as it starts, and keep the conversation
copies. They go in your Claude Code settings, `~/.claude/settings.json`:

```json
{
  "hooks": {
    "SessionStart": [
      { "matcher": "startup|resume|clear|compact|fork",
        "hooks": [{ "type": "command", "command": "chronicle hook start", "timeout": 30 }] }
    ],
    "UserPromptSubmit": [
      { "hooks": [{ "type": "command", "command": "chronicle hook turn", "timeout": 10, "async": true }] }
    ],
    "Stop": [
      { "hooks": [{ "type": "command", "command": "chronicle hook turn", "timeout": 10, "async": true }] }
    ],
    "SessionEnd": [
      { "hooks": [{ "type": "command", "command": "chronicle hook end", "timeout": 10 }] }
    ]
  }
}
```

- **Written for you.** `chronicle claude connect` writes these hooks into Claude Code's settings
  (`$CLAUDE_CONFIG_DIR/settings.json` when that is set), each running the program's own Python, so
  the full path is filled in. Nothing else in the file changes, and before it is first changed it is
  kept as it was, as `settings.json.before-chronicle`, which only you can read. On Windows each hook
  is written as the program and its words apart, which Claude Code runs without a shell, so that
  Git Bash and PowerShell read it alike. The setup tool runs it when Chronicle is set up from Codex
  (see [Codex](#codex)). `chronicle claude status` says which of Chronicle's hooks are there and
  whether the Claude Code plugin is installed, and `chronicle claude disconnect` takes out what
  connect put in. A `settings.json` that is a link, as a dotfiles folder makes, is left alone:
  connect and disconnect follow no link, change nothing, and say which file it links to, so that you
  can put the hooks above in that file by hand. Running connect with `CLAUDE_CONFIG_DIR` set to
  that file's folder is no way round it: connect would look there for Claude Code's record of its
  plugins, which is not there, and would write a `settings.json` there whatever the file the link
  points to is called.
- **Never twice.** When the Claude Code plugin is installed for every project and switched on, it
  brings these hooks itself, so `chronicle claude connect` writes none, and takes out the ones it
  wrote before. It reads that from Claude Code's own record, `plugins/installed_plugins.json`, and
  the `enabledPlugins` setting. A plugin loaded for one session with `claude --plugin-dir` is
  recorded nowhere, so connect writes the hooks beside it, and the session reads the journal once
  all the same (see "The journal once a start" below). When the record cannot be read, connect
  writes them and says so.
- **What a hook prints.** `chronicle hook start` prints the journal, for the session to read.
  `chronicle hook turn` and `chronicle hook end` print nothing.
- **Every start.** The start hook runs when a session starts, when it is resumed, after `/clear`,
  after a compaction, and when a session is forked, as Codex's does. A compaction keeps its session:
  the same id and project, nothing new registered, and the journal read again as it stands. A fork
  is "a new session forked from an existing one" (Claude Code's hooks reference, under
  "SessionStart"), from `--fork-session`, `/fork` or `/branch`: it has an id of its own, and reads
  the journal as any new session does.
- **The journal once a start.** When two sets of Chronicle's hooks run for the same start, the
  plugin's and these, or a plugin loaded for one session beside them, the session reads the journal
  once. A second start of the same session and the same kind (a start, a resume, a `/clear`, a
  compaction) within 30 seconds, with no end of the session between, is answered with nothing to
  read. Each prompt and each reply is kept once as well. The service keeps this in memory only, so
  a restart forgets it, and nothing of it is stored.
- **A hook never gets in a session's way.** Whatever goes wrong, it prints nothing and ends with
  status 0. A hook command that is itself written wrong says so and ends with status 1, and so does
  one stopped by Ctrl+C.
- **When the service is down.** A session start starts it, and waits for it and for the journal
  until 25 seconds from the hook's own start, inside the 30 its client gives a start, so a computer
  slow to start it from cold still gets the journal. A service that cannot start holds no session
  up. A turn does not wait: it starts the service for the turns after it, and that one turn's copy
  is not kept.
- **The full path.** If `chronicle` is not on the PATH your tools see, write each command with its
  full path, as setup prints it for the bridge.
- **The journal without the copies.** Leave out the `UserPromptSubmit` and `Stop` hooks, or run
  `chronicle copies off` (see [Conversation copies](features.md#conversation-copies)).

**Any other tool** that can start a local MCP server, the Claude desktop app among them, can start
`chronicle mcp` the same way.

**What was checked.** The bridge and the hook commands were run for real against the local
service on Linux: the bridge as a child process fed one JSON message a line, as a client feeds it,
and the hook commands with the JSON Claude Code sends. Claude Code's own client connected to the
bridge with the `claude mcp add` line (see [The Claude Code plugin](#the-claude-code-plugin)). A Claude Code session itself
was not run against it.

### The Codex plugin

This repository is a Codex plugin too, with the same setup skill and the same code as the Claude
Code plugin. Install it, then ask a new Codex session to set up Chronicle. The skill asks the same
questions as in Claude Code, connects Codex (see [Codex](#codex)), and, where Claude Code is on the
computer, asks whether to connect it too.

- **Installing the plugin.** Chronicle's repository is a Codex marketplace of its own, with the one
  plugin in it. Once Chronicle is public, `codex plugin marketplace add` with the repository's name
  adds it, and `/plugins` in Codex installs the plugin. Until then, a copy of this repository works
  the same way: `codex plugin marketplace add` with the copy's folder. The skill comes with the next
  session you start.
- **What setup asks of Codex.** Setup fetches Chronicle's packages from the network, and writes
  outside the project: Chronicle's store folder, and Codex's and Claude Code's settings folders.
  Codex's sandbox allows neither by default, so the skill asks to run setup with the permissions it
  needs, and Codex asks you to approve.
- **No hooks in the plugin.** Codex's hooks stay where `chronicle codex connect` writes them, in
  Codex's own settings, for the desktop app and the command line alike. A plugin's own hooks run
  only in the desktop app, for a plugin installed by hand, and a plugin with hooks cannot be listed
  in OpenAI's plugin directory. The plugin's manifest names no hooks, so Codex never runs the
  Claude Code plugin's `hooks/hooks.json` from it.
- **Its files.** The manifest is `plugin.json` at the repository's root, in OpenAI's portable form,
  beside Claude Code's `.claude-plugin/plugin.json`. The marketplace is
  `.agents/plugins/marketplace.json`. Both name the same plugin, `parsica-chronicle`, at the same
  version as the Claude Code plugin.
- **Checking and removing** work as with the Claude Code plugin: ask your session. The plugin itself
  is removed in Codex with `/plugins`.
- **What was checked.** The manifest and the marketplace, by tests, against OpenAI's documentation.
  On Windows, with Codex 0.170.0, in throwaway profiles:
  `codex plugin marketplace add` with a copy's folder; `/plugins` installing the plugin, which listed
  its setup skill and started nothing by itself; a new session with no hooks from the plugin and no
  trust prompt for any; and, signed in, the skill's guided setup, which asked about Claude Code and
  ran the setup tool with the answer. Not checked: Codex on a Mac or on Linux.

### Codex

One command connects every Codex session on your computer: Chronicle's tools, the journal as a
session starts, and the conversation copies, as for Claude Code. With the plugin, ask your Claude
Code session to connect Codex too. Without Claude Code, from a copy of this repository:

```bash
python3 skills/setup/chronicle_setup.py install --codex --no-claude
```

That sets Chronicle up as [The Claude Code plugin](#the-claude-code-plugin) describes, and then connects Codex. With
Claude Code on the same computer and no Chronicle plugin in it, `--claude-hooks` in place of
`--no-claude` connects Claude Code fully too: its tools, and Chronicle's hooks in its own settings
(see [Without the plugin](#without-the-plugin)), none while its own plugin is installed and on. The
setup skill does the same from a Codex session: it connects Codex, and asks whether Claude Code
should get the journal and tools too, so that a person who sets up from Codex first can set up
Claude Code from there as well.

Setup keeps these answers, `--no-claude` or `--claude-hooks`, and `--codex` or `--codex-project`,
in the store folder's settings. The install line run again with none of them, to update Chronicle
or to set it up again after a remove, connects Claude Code and Codex as they were chosen, from
either one; an answer given again takes the place of the one kept. `chronicle clients` says what is
kept, and changes an answer: `--claude yes` or `no`, and `--codex every`, a project folder's full
path, or `no`. It connects and disconnects nothing itself; setup does, each time it runs.

On a computer where Chronicle is set up already:

```bash
chronicle codex connect
```

- **What it writes.** In Codex's settings folder, `$CODEX_HOME` or else `~/.codex`: Chronicle's
  tool server in `config.toml`, `[features] hooks = true` there, which turns Codex's hooks on, and
  Chronicle's hooks in `hooks.json`. Nothing else in either file changes. Before a file is first
  changed, it is kept as it was, as `config.toml.before-chronicle` or `hooks.json.before-chronicle`,
  which only you can read. A file connect makes can be read by you alone, on Windows too; one that
  was there keeps who could read it, on Windows its own access list as well, which connect keeps by
  replacing the file the way Windows itself does (`ReplaceFileW`). Windows moves the file as it was
  to a name beside it, starting `.~`, while the new one takes its place, and connect then takes it
  away. Another program that holds it for a moment, such as a virus scan, is waited for, about a
  second in all. If it is still held then, the new file stands, and connect says which file it
  left there; that file can be deleted. When connect stops on an error, it says the same of every
  file it left: those of a file it wrote before the one it stopped at, and above all a file Windows
  moved aside and would not move back. That one is the file as it was, under its `.~` name alone,
  and connect says where it is and to rename it back.
- **Another tool server named `chronicle`** is left alone, and connect stops and says so. A file
  that cannot be read as TOML or JSON is left alone the same way, and so is a file that is a link,
  as a dotfiles folder makes: connect and disconnect follow no link, write neither file, and say
  which file it links to, so that you can change that file by hand. When `config.toml` and
  `hooks.json` are both links, each to a file of its own name in one folder, connect names that
  folder too: run it again with `CODEX_HOME` set to it, and it writes both files there, which Codex
  reads through the links. With one file a link alone, or a link to a file of another name,
  `CODEX_HOME` would have connect write a file where Codex never reads it, so connect does not
  offer it.
- **One project instead.** `--project` and a folder writes the same into that project's `.codex`
  folder, for that project's sessions alone.
- **Trust.** When a Codex session next starts, Codex says the hooks need review, and offers to
  review them, to trust them all, or to go on without them. Hooks that are not trusted do not run;
  Chronicle's tools work either way. With `--project`, Codex reads that project's settings once
  the project itself is trusted.
- **A session's project** is its folder's name, as for Claude Code, written in the letters a Codex
  session's project takes: lowercase letters, digits, dots, dashes and underscores, with anything
  else made a dash. A session started in a cloud session's `/workspace`, or in a folder whose name
  has none of those letters, has no project, as a Claude Code session there has none. No label is
  given automatically, so that one can be given later: `memory_open` with `subject` gives it one.
  A session whose folder is named `general` has the project `general`, as for Claude Code.
- **What a Codex session reads** is what a Claude Code session on the same project reads, read for
  read:
  - **The opening and `memory_open`:** the board with every project's open items, every pin, the
    latest handoff of its project and of each other project, the notes for it from every project,
    and recent checkpoints: in the opening its project's first, then other sessions'; in
    `memory_open` the newest from every session. `memory_open` adds recent records from every
    project.
  - **`journal_read`:** the board with every project's open items and the notes for it from every
    project, then the latest handoff and the checkpoints of its own project only, or of every
    project for a session with none. `journal_read` with `subject` reads another project's.
  - **`memory_open` with another project** switches what that reply is about, as for Claude Code.
    A session with a project keeps it; one with none takes the project named.
  - **Focus mode** keeps a Codex session to its own project as it does a Claude Code one (see
    [Focus mode](../README.md#focus-mode)).
- **Each event is stored once.** An event Codex sends twice is kept once. Two turns with the same
  words are kept as two. A session's start and end carry the time the hook saw them, so a session
  that is resumed, ends and is resumed again in the same words opens again: each resume and each
  end is its own, not an earlier one sent twice.
- **The journal once a start.** Two sets of Chronicle's hooks for the same start each see it at
  their own moment, so both starts are kept, and the session reads the journal once, as a Claude
  Code session does (see [Without the plugin](#without-the-plugin)).
- **An interrupt and a session's end are never lost.** Codex gives these two hooks 3 seconds,
  the program's own start among them. Chronicle's hook keeps the event first, before the rest of
  the program loads, in `outbox`, a folder in the store folder that only you can read: a folder
  for each Chronicle it sends to, and one small file an event. Then it sends it. The hook gives
  itself a second and a quarter from its own start, so that Codex's 3 seconds keep room for the
  launch, PowerShell's and Python's on Windows: its request has a second to go out, and once the
  whole of it is out, the hook waits a quarter of a second for the answer, and ends. The file goes only
  when the service answers that it took the event. Any other answer, or none, leaves it: the
  service may be busy, down or out of reach, or may not know the session yet. The next hook on
  this computer that has time (a session start, a prompt or a reply, from Codex or Claude Code)
  sends what waits before its own event, the oldest first, up to 20 within a second, and the
  service keeps each one once: late at worst. One the service refused, with an answer such as
  400 that says no to the event itself, waits before it is sent again, as long again as it had
  waited and an hour at most, so that an event the service never takes cannot hold up the rest.
- **The outbox fits Windows' path limit, and a keep that fails is said.** Without long paths turned
  on, Windows takes a path of 259 characters at most, and it counts a letter past the basic plane,
  such as an emoji, as two. No path the outbox makes is longer by that count, whatever the store
  folder. When the store folder's own path is too long for that (more than 125 characters), the
  outbox is in `.chronicle-outbox` in your home folder instead, a folder for each store folder, and
  only you can read it. With no home folder to be found, an event there has nowhere to be kept. An
  event the hook cannot keep is never silent: the hook still sends it, waits for the answer to the
  end of its second and a quarter, says on its error output what happened, and ends with status 1,
  which Codex reports and no session stops for.
- **A token that cannot be read just then.** When the hook cannot read the token at that moment,
  from its file or from the keychain, or cannot tell the keychain entry's name because no home
  folder can be found, the event is kept all the same and goes with a later hook that can read
  it. The hook says so on its error output and ends with status 0, since nothing is lost; with
  status 1 only when the event could not be kept either. A Codex session's start is kept the
  same way. A prompt or a reply, which nothing keeps, is said not sent. The keychain's answer, and
  a start of the service on this computer when it is found down, each have only the time the hook
  has left, so neither holds the hook past its second and a quarter.
- **Settings that cannot be read just then.** The store folder's `settings.json` says which
  Chronicle this computer sends to, and whether Chronicle was removed here. When a hook cannot read
  the settings at that moment, as on Windows while another command replaces the file or a scan
  holds it, it reads them again for a quarter of a second, which is nearly always enough. When it
  still cannot, no one can tell which Chronicle the event is for. A Codex interrupt, a session's
  end and a session's start are then kept aside, in a folder of their own in the outbox. The hook
  says so on its error output and ends with status 0, since nothing is lost; with status 1 only
  when the event could not be kept either. A prompt or a reply, which nothing keeps, is said not
  sent. The next hook that reads the settings moves what was kept aside to the folder of the
  Chronicle the settings name then, each event keeping its place in its session's order, and says
  which Chronicle on its error output. The hooks that follow send it there, and to no other. So an
  event kept aside while you switched Chronicles goes to the one you switched to. After
  `chronicle local remove` or `chronicle cloud remove`, nothing kept aside is filed or sent, and it
  stays as it is until Chronicle is set up again. A settings file that reads and cannot be used,
  one that is not valid JSON, say, is treated the same way: the events wait aside until it is put
  right.
- **No store folder to be found.** With no store folder named (no `--store` and no
  `CHRONICLE_STORE_PATH`) and no home folder to be found, the hook cannot tell which store folder
  is meant, nor read a `~` in one named. It says so in a sentence on its error output and ends with
  status 1, which no client stops a session for; nothing is kept or sent.
- **A session's events keep their order.** A Codex session's start is kept the same way until
  the service takes it, since a service refuses the events of a session it does not know. None
  of a session's events goes ahead of an older one of the same session that is still waiting,
  so an end kept while the service was down reaches it before the same session's resume. An
  event kept for one Chronicle is only ever sent to that one, and after `chronicle local remove`
  or `chronicle cloud remove` nothing is sent and the outbox stays as it is.
- **An end older than a resume does not close it.** A session's start or resume goes at once
  all the same, since it brings the session its journal. An end of that session still waiting
  when the service takes the resume is older than it, and goes marked so. The service stores it
  as it came, as an older end, and the session stays open until its own end.
- **The model goes with each event.** Chronicle's hook passes on the model Codex names with a
  session start, a prompt and a reply, and [Which model wrote it](features.md#which-model-wrote-it) says what is kept.
- **Checking and taking it out.** `chronicle codex status` says what is connected.
  `chronicle codex disconnect` takes out what connect put in, and leaves Codex's hooks turned on,
  since other hooks may need them. `remove` in the setup tool does it too. After
  `chronicle local remove` on its own, Codex stays connected, and its hooks and tools do nothing
  until Chronicle is set up again (see [After a remove](local.md#after-a-remove)).
- **What was checked.** On Windows, with the Codex desktop app and the Codex command line, in
  throwaway profiles: setup with `--codex`; the hooks in every session, and in a project's own
  `.codex` once the project was trusted; the trust prompt; the events and the fields each
  carries; what Codex takes back from a hook; Chronicle's tools; the journal reaching a new
  session's first request to the model; a prompt and its reply kept once; `chronicle codex status`
  and the setup tool's status; setup again leaving five hooks, not ten; and `remove` taking every
  one of Chronicle's hooks out and leaving another hook in place, after which a new session
  started nothing and kept nothing. On Linux, for real: connect, connect again with no change,
  and disconnect, on a Codex settings folder that held settings of its own; and the hook command,
  with Codex's hook JSON, against the real service, a repeated event stored once. Not checked:
  Codex on a Mac or on Linux.
