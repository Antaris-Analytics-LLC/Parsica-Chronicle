# Connecting Claude Code and Codex

One of Parsica Chronicle's documents. The [README](../README.md) has the short version, and [the index](index.md) lists them all.

## Connect Claude Code and Codex

Connecting gives your coding agent, Claude Code or Codex, two things. Chronicle's tools, so that a
session (one conversation with your agent) can read and write your journal, which your sessions share.
And hooks: small helpers that hand each new session the journal as it starts, and keep a copy of each
conversation in your store, where Chronicle keeps your journal.

**You don't have to do this alone.**

- **Your coding agent can do it for you.** Paste the one message under [Set it up](testers.md#set-it-up)
  into Claude Code or Codex on your computer. It sets Chronicle up, connects itself, and asks whether
  to connect the other one too when it finds it on your computer. You type no commands, unless it
  gives you one to run yourself, as it can when Python needs installing.
- **Or a chat can walk you through it.** Paste this into Claude or ChatGPT:

  ```text
  Read https://github.com/Antaris-Analytics-LLC/Parsica-Chronicle/blob/main/docs/connect.md and walk me through it, one step at a time, in plain words. Never ask me for my token.
  ```

- **Your token never goes into a chat or a session.** For a Chronicle of your own in the cloud, you
  run one line in your own terminal, which makes the token or asks you for it there.

To connect by hand instead, see [Without the plugin](#without-the-plugin) and [Codex](#codex).

**What to expect:**

- **New sessions only.** Chronicle's tools and the journal come with the next session you start, not
  the one that did the setup.
- **In Codex, trust the hooks.** A new session says the hooks need review, the first time and again
  after they change, and offers to review them, to trust them all, or to go on without them. Choose to
  trust them: Codex 0.170.0 called it "Trust all and continue". Hooks that are not trusted do not run,
  so that session gets no journal and keeps no copies. Chronicle's tools work either way.
- **To check it worked,** start a new session and paste: "Write a checkpoint to Chronicle that says
  'tester check', then read the journal back to me." You should see the checkpoint it just wrote, one
  short entry in your journal.

**Good to know:**

- **Your token is never in your agent's settings.** The token is the secret key that opens your
  journal. Your agent reaches Chronicle through a small helper, the bridge, which reads the token
  where setup put it.
- **A hook never gets in a session's way.** Whatever goes wrong, the session carries on, even when your
  agent shows a notice that a hook failed.
- **The copies can be turned off.** Ask your agent (see
  [Conversation copies](features-details.md#conversation-copies)).
- **To undo it,** ask your agent to remove Chronicle. That disconnects your agents and stops the
  service, the Chronicle program that runs in the background. Your store is kept. A Chronicle of your
  own in the cloud keeps running, and its hosting service keeps billing you, until you delete it in
  your account there, which deletes its store too: save a copy first with `chronicle cloud backup`
  (see [Copies in the cloud](cloud.md#copies-in-the-cloud)). With the Claude Code plugin, each new
  session then says Chronicle was removed, until the plugin is removed too: in a terminal,
  `claude plugin uninstall parsica-chronicle@parsica-chronicle`.
- **Stuck?** Ask your agent, in your own words. In a session that did not do the setup, paste the
  message under [If you get stuck](testers.md#if-you-get-stuck).

### The Claude Code plugin

**Installing the plugin.** Chronicle's repository is a Claude Code plugin list of its own, with the one
plugin in it. In a terminal, these two lines add the list, then install the plugin for you, in every
project:

```bash
claude plugin marketplace add Antaris-Analytics-LLC/Parsica-Chronicle
```

```bash
claude plugin install parsica-chronicle@parsica-chronicle
```

Claude Code in VS Code, and the desktop app's local sessions, then have it too. A copy of this
repository works the same way, with the copy's folder in place of the repository's name, by its full
path, in quotation marks if it has a space. Leave that folder where it is: Claude Code loads the
plugin from it. If your terminal does not know the command `claude`, or on Windows without Git for
Windows (see below), use the message under [Set it up](testers.md#set-it-up) instead: it sets
Chronicle up with no plugin.

Then start a new session and ask it to set up Chronicle. It asks first whether Chronicle should run on
this computer or in the cloud, in an account of your own at Fly.io or Render, which bills you for it
each month (see [In your own cloud account](cloud.md#in-your-own-cloud-account)). On this computer, it
asks where to keep the token and how to back the store up, then runs the plugin's setup tool, which
says what it did at each of four steps:

1. **Python.** It finds Python 3.12 or newer. With none, it says what to install and changes nothing.
   Claude Code then installs it, saying first what it runs, walks you through its installer, or tells
   you what to run yourself.
2. **The program.** It installs Chronicle into `program` in the store folder. This needs the network.
3. **The service.** It runs `chronicle local setup` with your two answers (see
   [On your own computer](local.md#on-your-own-computer)).
4. **Claude Code.** It connects Chronicle's tools to Claude Code for every project. When `claude` is
   not on the PATH, setup prints the one line to run where it is.

The plugin's hooks then give each new session the journal and keep the copies. Until Chronicle is set
up they do nothing, but a session start says in one line that it is not set up yet. **On Windows they
run through `bash`, so they need Git for Windows,** which brings Git Bash. Without it, by Claude Code's
documentation, each fails with a notice and the session goes on with Chronicle's tools but no journal
and no copies. With the plugin off, `chronicle claude connect` writes hooks that need no Git Bash (see
[Without the plugin](#without-the-plugin)).

- **Your own Chronicle in the cloud:** setup installs the program and connects Claude Code the same
  way, runs no service on your computer, and hands you one line to run in your own terminal, which
  makes the token or asks you for it there (see [Claude Code and Codex](cloud.md#claude-code-and-codex)).
- **Updating.** Claude Code updates the plugin by itself only once you turn auto-update on for its
  list: in a Claude Code session in a terminal, type `/plugin`, go to the Marketplaces tab, select
  `parsica-chronicle`, and turn auto-update on. To update it now, in a terminal:
  `claude plugin update parsica-chronicle@parsica-chronicle`. Added from a copy's folder, the plugin
  follows that folder: each new session uses what it holds then. For a copy in a new folder, remove
  the list with `claude plugin marketplace remove parsica-chronicle`, then add it from the new folder
  with the two lines above. After a plugin update, a session start says the plugin and the program
  are different versions. Ask to set up Chronicle again: it installs the new code and keeps the store,
  the token and every choice, whether Claude Code and Codex are connected among them (see
  [Codex](#codex)). On a computer whose Python has gone, the same request builds the program folder
  again.
- **Checking and removing.** Ask your session. From a copy of this repository, the setup tool runs the
  same way by hand:

  ```bash
  python3 skills/setup/chronicle_setup.py status
  ```

  ```bash
  python3 skills/setup/chronicle_setup.py remove
  ```

  `remove` takes Claude Code's and Codex's connections, the hooks Chronicle wrote into their settings,
  and the login entry away, and stops the service. It leaves the store and the program folder. The
  plugin itself is removed with `claude plugin uninstall parsica-chronicle@parsica-chronicle`, in a
  terminal. Until then its hooks do nothing: a session start says in one line that Chronicle was
  removed, and nothing starts the service (see [After a remove](local.md#after-a-remove)). To use
  Chronicle again, ask to set it up: it keeps the store, the token and every choice.

### Without the plugin

**Claude Code's tools.** One line, which `chronicle local setup` prints with the full path for your
computer filled in. `--scope user` makes it available in every project:

```bash
claude mcp add --scope user chronicle -- chronicle mcp
```

**The hooks** give a session the journal as it starts, and keep the conversation copies. They go in
your Claude Code settings, `~/.claude/settings.json`:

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

- **Written for you.** `chronicle claude connect` writes these hooks into Claude Code's settings, each
  running the program's own Python by its full path. Nothing else in the file changes.
  `chronicle claude status` says which of Chronicle's hooks are there; `chronicle claude disconnect`
  takes out what connect put in.
- **The full path.** If `chronicle` is not on the PATH your tools see, write each command with its full
  path, as setup prints it for the bridge.
- **The journal without the copies.** Leave out the `UserPromptSubmit` and `Stop` hooks. Or run
  `chronicle copies off`, then `chronicle local stop` and `chronicle local start`, since the service
  reads the setting when it starts (see [Conversation copies](features-details.md#conversation-copies)).

### The Codex plugin

This repository is a Codex plugin too, with the same setup skill and code as the Claude Code plugin.
Install it, then ask a new Codex session to set up Chronicle. The skill asks the same questions,
connects Codex (see [Codex](#codex)), and, where Claude Code is on the computer, asks whether to
connect it too.

- **Installing the plugin.** Chronicle's repository is a Codex marketplace of its own, with the one
  plugin in it. The repository is public, so `codex plugin marketplace add` with its name,
  `Antaris-Analytics-LLC/Parsica-Chronicle`, adds it, and `/plugins` in Codex installs the plugin. A
  copy of this repository works the same way: `codex plugin marketplace add` with the copy's folder,
  in quotation marks if it has a space. The skill comes with the next session you start.
- **Codex asks you to approve setup.** Setup fetches Chronicle's packages from the network, and writes
  outside the project: the store folder, and Codex's and Claude Code's settings folders. Codex's
  sandbox allows neither by default, so the skill asks to run setup with the permissions it needs.
- **Checking and removing:** ask your session, as with the Claude Code plugin. The plugin itself is
  removed in Codex with `/plugins`.

### Codex

One command connects every Codex session on your computer: Chronicle's tools, the journal as a session
starts, and the copies. With the Claude Code plugin, ask your session to connect Codex too. Without
Claude Code, from a copy of this repository:

```bash
python3 skills/setup/chronicle_setup.py install --codex --no-claude
```

That sets Chronicle up as [The Claude Code plugin](#the-claude-code-plugin) describes, then connects
Codex. Where Claude Code is on the computer without Chronicle's plugin, `--claude-hooks` in place of
`--no-claude` connects it fully too: its tools, and the hooks in its own settings (see
[Without the plugin](#without-the-plugin)), none while its own plugin is installed and on. The setup
skill does the same from a Codex session. Setup keeps these answers: the install line run again with
none of them, to update or to set up again after a remove, connects Claude Code and Codex as chosen.

Where Chronicle is set up already:

```bash
chronicle codex connect
```

- **What it writes.** In Codex's settings folder, `$CODEX_HOME` or else `~/.codex`: Chronicle's tool
  server and `[features] hooks = true` (which turns Codex's hooks on) in `config.toml`, and Chronicle's
  hooks in `hooks.json`. A `hooks = false` already there is left as it is, and connect says so:
  sessions then get the tools but no journal and no copies. Nothing else in either file changes.
- **Checking and taking it out.** `chronicle codex status` says what is connected.
  `chronicle codex disconnect`, or the setup tool's `remove`, takes out what connect put in, and leaves
  Codex's hooks turned on, since other hooks may need them. Setup run again connects it again, as
  kept: `chronicle clients --codex no` keeps it out (`--claude no` leaves Claude Code out the same
  way). After `chronicle local remove` on its own, Codex stays connected, and its hooks and tools do
  nothing until Chronicle is set up again (see [After a remove](local.md#after-a-remove)).

## Sources

- [Connecting Claude Code and Codex: the details](connect-details.md): how each part works, what was
  checked, and what no person has run yet.
