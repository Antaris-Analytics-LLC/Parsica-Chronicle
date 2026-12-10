# For Chronicle's first testers: the details

One of Parsica Chronicle's documents, beside [For Chronicle's first testers](testers.md), which
leads to the setup, a page for each way. This page has the rest, for looking things up. The
[README](../README.md) has the short version, and [the index](index.md) lists them all.

## What has had a real run, and what has not

- **Setup from one pasted message:** nowhere yet. You are the first, on Windows and on a Mac alike.
- **Setup on your own computer, by a person:** nowhere yet, by any path. A script has set the local
  service up and taken it away again on GitHub's own Mac and Windows machines.
- **The cloud setup at Fly.io:** once, by Jake, on Windows, on a real Fly.io account. Never on a Mac.
- **The cloud setup at Render:** by hand, by Jake, from a private copy of the code, as
  [What was checked](cloud-details.md#what-was-checked) lists it. That run came before the line you
  run in your own terminal existed, and no run of that line at Render is written down. The Deploy to
  Render button itself: not yet.
- **The journal and the store in a browser, on your own computer:** the whole sign-in, in a real
  Chromium on Linux, with the link in a file and as the address. Handing the file to the browser on
  macOS and Windows is tested against stand-ins, and the "real machines" workflow runs it on a real
  Mac and a real Windows machine when a person starts it. No person has opened those pages on a Mac
  or Windows yet.
- **Codex with the plugin, and Claude Code's hooks:** on one Windows computer, with Codex 0.170.0 and
  Claude Code 2.1.334, in profiles made for the check. Claude Code was signed out there, so no model
  ran. Never on a Mac.
- **Claude Code loading the plugin with `claude --plugin-dir`:** nowhere yet.
- **Claude Code where the `claude` command is not found,** as it may not be when Claude Code is used
  only inside its app or a code editor: nowhere yet.
- **An update from a second copy:** no one has run one yet, so tell Jake what happened.
- **A line with `& ` in front, in PowerShell:** no person has run one yet, so tell Jake if
  PowerShell refused one.
- **Chronicle's whole test suite:** on Linux and on Windows, on every change. Never on a Mac.

On a Mac, expect to be the first at every step, and tell Jake what you saw even where it worked.

## What went wrong in the first runs

Each of these happened, in Jake's run at Fly.io on Windows or in the Windows check of Codex and Claude
Code. Where the code was changed since, the line says so.

- **Windows: `fly` was installed and then not found.** Fly.io's installer adds it to the PATH of new
  windows only. Setup now finds it anyway. For `fly` commands you type yourself, open a new PowerShell
  window. Where `fly` is not found and `flyctl` is, type `flyctl`: they are the same tool.
- **Fly.io's dashboard offered "Launch from GitHub".** Close it: setup deploys from the copy's folder.
- **No card on the account.** Fly.io's trial stopped the machine 5 minutes after each start.
- **A region Fly.io does not have,** such as a slip of the keyboard. Run the same line again: nothing
  made is made twice.
- **Ctrl+C at one of its questions** printed a long Python error. Nothing is harmed by it. Run the
  line again. It now says so in one line instead, `chronicle: stopped by Ctrl+C`.
- **Fly.io moved the machine twice in its first hour,** and its dashboard showed 6 GB for the one 2 GB
  volume for a while. The store was whole each time
  (see [Set it up on Fly.io](cloud.md#set-it-up-on-flyio)).
- **Adding the connector at claude.ai, Claude said it "Couldn't check" the server.** Choose
  **Continue anyway**, then **Sign in now** and **Register automatically**.
- **Windows: the first session after a cold start opened with no journal.** A start now waits up to 25
  seconds. If a session opens with no journal, start another.
- **Codex was signed out,** and setup stopped with "Missing bearer or basic authentication in
  header". Sign in to Codex first.
- **Codex offered its own Windows sandbox setup,** and an Enter meant for something else accepted it.
  Read what Codex asks before you press Enter.

## One more test, if you are comfortable in a terminal

Optional, and after setup. Setup does not load Chronicle's plugin, and no person has loaded it from
the copy's folder yet. Tell Jake what you saw, even where it worked.

**In Claude Code.** Open a terminal in the copy's folder and run this. The dot at the end is part of
the line:

```bash
claude --plugin-dir .
```

The session should open with the journal. On Windows without Git for Windows it may show a notice
that a hook failed, because the plugin's own hooks run through `bash`: tell Jake what the notice said,
and go on. Then paste this, and tell him what it answered:

```text
Check Chronicle's setup with your setup skill, and tell me what it says.
```

**In Codex.** In a terminal, add the copy's folder by its full path, in quotation marks when it has a
space in it:

```bash
codex plugin marketplace add /full/path/to/the/copy
```

Then start Codex, type `/plugins`, and install Parsica Chronicle. Tell Jake whether it installed, and
what Codex said. `/plugins` removes it again.

## Doing it by hand

For people who are at home in a terminal. Fetch the code yourself, with
`git clone https://github.com/Antaris-Analytics-LLC/Parsica-Chronicle` or with **Code**, then
**Download ZIP**, on that page. Start your agent in that folder, and paste:

```text
Set up Chronicle on this computer for me. I am one of its first testers. Before you run anything, read docs/testers.md in this folder, the part headed 'For your coding agent', and follow it.
```

- **To run each command yourself,** add: "Do not run the commands yourself: give me each one, tell me
  what it does, and wait while I run it."
- **For the cloud or an update,** begin the message with "Connect this computer to a Chronicle of my
  own in the cloud, at Fly.io." (or "at Render."), or "Update Chronicle on this computer from the
  copy in this folder.", in place of its first sentence. At Render, make the service first, as in
  steps 1 to 3 of [Set it up on Render](testers-render.md#set-it-up-on-render). A fresh copy for an
  update goes in a new folder.
- **Through the plugin from the start:** load it as in
  [One more test, if you are comfortable in a terminal](#one-more-test-if-you-are-comfortable-in-a-terminal),
  then paste the message.
- **With no agent at all:** [On your own computer](local.md#on-your-own-computer) and
  [Connect Claude Code and Codex](connect.md#connect-claude-code-and-codex) have the commands you
  need, and their details pages the rest.
