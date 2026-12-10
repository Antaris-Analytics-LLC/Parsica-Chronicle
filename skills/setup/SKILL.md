---
name: setup
description: Set up Parsica Chronicle on this computer, or connect this computer to the person's own Chronicle in the cloud; check, update, repair or remove it, and connect Codex and Claude Code to it. Use when the person asks to set up, install, connect, update, repair, check or remove Chronicle, to connect to their Chronicle in the cloud, or to connect Codex or Claude Code to it, or when a session-start note says Chronicle is not set up yet, that it was removed, or that its plugin and program versions differ. Use it too when the person is stuck with Chronicle's setup, or asks for help with it.
---

# Set up Parsica Chronicle

Chronicle keeps one journal and one store, shared by every Claude Code and Codex session. It runs in one of two
places, and the person chooses which, in step 0: on this computer, or in the cloud, in an account of their own.

On this computer, setup installs the Chronicle program into a private folder, starts its service, and connects
Claude Code and Codex to it. Each new session then gets the journal as it starts, and a copy of each conversation
is kept. Everything stays on this computer while the background work is off. The service answers only on this
computer's own address, 127.0.0.1.

In the cloud, the journal lives in the person's own account at Fly.io or at Render, where Claude on the web, their
phone and ChatGPT reach it too, and setup connects this computer's Claude Code and Codex to it.

## Who you are helping

Treat the person as someone who has never opened a terminal, and who may have used a coding agent for less than a
day. Nobody should give up on setup because it looked complicated, or because they got stuck on a step.

- **Do each step yourself,** unless they ask to run the commands themselves. Two kinds of line are theirs alone:
  the cloud setup line, under Chronicle in the cloud below, and any line that needs sudo, as the one that installs
  Python on Linux does.
- **Say what you are about to do, and then what it did,** in a sentence or two. Explain a word the first time you
  use it: terminal, token, hook, plugin, sandbox, Python, store.
- **Tell them when a permission prompt is coming:** what it is for, and that yes is the answer to expect.
- **Ask one thing at a time.** Say what each choice means and which is the usual one, and take that one when
  they are not sure. Where Chronicle runs, in step 0, has no usual one: that choice is theirs.
- **When they have to do something outside this session,** such as starting a new session or opening a terminal,
  give it click by click for their system, and wait for them.
- **Answer every question, and end every reply with what comes next.**
- **When something stops, say so plainly,** and that stopping here is the right thing. Never try another way round.

## Where the setup tool is

The setup tool is `chronicle_setup.py`, in the same folder as this file. In Claude Code, `${CLAUDE_SKILL_DIR}` in
the lines below is that folder already. Codex has no such placeholder: in Codex, write the full path of the folder
this file was read from in its place.

In Codex, setup writes outside the project you are in (Chronicle's store folder, and Codex's and Claude Code's
settings folders) and fetches Chronicle's packages from the network, which Codex's sandbox does not allow by
default. Run the install line with the permissions it needs, outside the sandbox, which Codex asks the person to
approve, and tell them why first.

## 0. On this computer, or in the cloud

Ask first, unless they already said: **should Chronicle run on this computer, or in the cloud, in an account of
their own?** Offer the two side by side, and say what each gives:

- **On this computer:** free, and nothing leaves it while the background work is off. Chronicle's
  docs/background.md says what that work is.
- **In the cloud, in an account of their own:** the more useful one. Claude on the web, their phone and ChatGPT
  reach their journal too. It is a Chronicle of their own at Fly.io or at Render, and that hosting service bills
  them for it each month; Chronicle's docs/cloud.md, under "In your own cloud account", says what each cost when it
  was written and how one is made.

Neither is the default, so do not choose for them. When they are not sure, say again in a sentence which is which:
the cloud is the more useful one and costs them a little each month, and this computer is free. Then take their
answer. Never choose the cloud for them: it is their money. For the cloud, go to "Chronicle in the cloud" below
instead of steps 1 to 3.

## 1. Ask the person first

Ask these one at a time, and wait for each answer. The first choice of each is the default: take it when the
person is not sure.

1. **Where should Chronicle keep its token**, the key that opens the store?
   - `file`: in a file only they can read, inside the store folder.
   - `keychain`: in this computer's keychain.
2. **How should the store be backed up?**
   - `rolling`: a copy a day; the 7 newest are kept, and one a week for the 4 weeks before them.
   - `all`: a copy a day, and every one is kept.
   - `manual`: only when they ask for one.

Then the other client on this computer:

- **In Claude Code:** if the `codex` command is on this computer, ask: **should every Codex session get the same
  journal and tools too?** If yes, add `--codex` to the install line below. If they want one project's Codex
  sessions only, add `--codex-project` and that project's folder instead. Ask too when there is no `codex` command
  and a `.codex` folder is in their home folder: Codex used only in its app has no command, and setup connects it
  all the same.
- **In Codex:** Codex is the one being set up, so always add `--codex` to the install line below (or
  `--codex-project` and a project's folder, for that project's sessions only). If the `claude` command is on this
  computer, ask: **should every Claude Code session get the same journal and tools too?** If yes, add
  `--claude-hooks`: setup connects Claude Code's tools and writes Chronicle's hooks into Claude Code's own
  settings, and writes none while Claude Code's own Chronicle plugin is installed and on. If no, or without the
  `claude` command, add `--no-claude`.

Before you run anything, also tell them that Chronicle keeps a copy of each conversation in their store, which they
can turn off at any time; setup prints the command for it.

If Chronicle is already set up and they want an update or a repair, skip the questions and run the update line in
step 4: setup keeps what they chose before, their answers about Claude Code and Codex among them.

## 2. Run setup

With their answers in place of the defaults, and the flags from step 1:

```bash
python3 "${CLAUDE_SKILL_DIR}/chronicle_setup.py" install --token-store file --backups rolling
```

- Tell the person first what it does: it installs Chronicle into a folder of its own, starts its service and
  connects their coding agents. It takes a few minutes, and their tool asks them to allow the command.
- Give the command a timeout of 10 minutes. The first install fetches Chronicle's three packages from the Python
  Package Index, so it needs the network. If it is cut off at the timeout, run the same line again: install keeps
  what is already there.
- If `python3` is not found, or ends at once with a line saying that Python was not found or with nothing at all
  (on Windows it can be a stand-in that opens the Microsoft Store), run the same line with `python` in its place,
  and then with `py -3`. Any Python 3.8 or newer can run this file; it finds a Python 3.12 or newer on the computer
  for Chronicle itself.
- On a Mac, run `xcode-select -p` first. Where it fails, `/usr/bin/python3` and `/usr/bin/git` only open Apple's
  window that offers its developer tools: run neither, and start this file with another Python by its full path,
  such as python.org's under `/Library/Frameworks/Python.framework/Versions` or Homebrew's in `/opt/homebrew/bin`.
  If the window appears, tell the person it is Apple's and can be closed.
- If no Python starts this file at all, setup cannot say what is missing, so say it yourself: Chronicle needs
  Python 3.12 or newer, and this computer has none. Say what it is and the line you will run, then run it, and
  walk them through any step that is theirs, such as a password. The line is `winget install Python.Python.3.13`
  on Windows, or `brew install python@3.13` on a Mac that has Homebrew. Where neither fits on Windows or a Mac, use
  python.org's installer, one click at a time beside them: on Windows they tick the option that adds Python to the
  PATH, and a Mac asks for its password. On Linux it needs sudo, so give them what setup would say, to run
  themselves: install Python 3.12 or newer with this computer's package manager, or from python.org, and on Ubuntu
  and Debian its venv package with it, such as python3.13-venv. Run the install with a timeout of 10 minutes. In
  Codex it needs the network and writes outside the project you are in, so it takes the same permissions as the
  install line above. Then run the line again with the new Python by its full path. When you cannot find it, ask
  them to quit Claude Code or Codex completely, open it again, and ask again.
- It prints each step, and ends with what to do next. Tell the person what it did, in plain words. It ends with
  status 0 when everything worked.
- When it says Claude Code was not connected because the `claude` command is not on this computer's PATH, as can
  happen where Claude Code is used only inside its app or a code editor, it prints the line that connects it. Find
  Claude Code's own program, such as the one this session runs from, tell the person what the line does, and run
  it exactly as printed, with the program's full path in place of the word `claude`. That line is this file's own,
  so this is still connecting through this file. When you do not find it, go on to the next point.
- Status 1 can mean that one part did not work while the rest did: the service not answering yet, or one of
  Claude Code and Codex not connected. Run the status line in step 4 once, and tell the person plainly what works
  and what does not. Where Claude Code's tools are not connected and its hooks are in place, new sessions open
  with the journal and cannot write to it.

If it stops, tell the person in plain words what it says and what it says to do. When it says no Python 3.12 or
newer was found, install one the way the point above says: say what it is and the line you will run, run it, walk
them through any step that is theirs, and run setup again with the new Python by its full path. On Linux, give
them what setup says, to run themselves. What you install yourself is Python and, for a new Chronicle at Fly.io,
Fly.io's own tool: "Chronicle in the cloud" below says when and how. Do not install anything else unless they ask
you to, never run setup with sudo, and never install anything with it.

## 3. After setup

Tell the person:

- Chronicle's tools and the journal come with **new** sessions. This session has neither, because Claude Code and
  Codex load them as a session starts. When a Codex session next starts, Codex says the hooks need review: they
  should trust them, or Chronicle's hooks do not run (its tools still work).
- If Claude Code was connected from Codex, new Claude Code sessions get the journal and tools too.
- How to start that new session: close this one, and open a new one the same way. Give them a first message to
  paste there, such as: Write a checkpoint to Chronicle that says 'hello', then read the journal back to me.
- The other commands setup printed: the journal in a browser, what is set up, and how to turn the conversation
  copies off. Say that you can run the last two for them whenever they ask. On Windows they are lines for
  PowerShell, the terminal Windows opens: one that begins with a quoted path has `&` and a space in front, which
  PowerShell needs to run it, so give each exactly as setup printed it.

## Chronicle in the cloud

1. Ask where this computer should keep the token: in a file only they can read (the default), or in this
   computer's keychain. Ask about the other client on this computer as in step 1.
2. Take where their Chronicle runs from what they said, Fly.io or Render, as the message they pasted may name it
   ("at Fly.io", "at Render"), and do not ask again what they already said. If they did not say, ask which, and
   say what each means: at Fly.io, their own line makes it for them from their terminal, with Fly.io's own tool;
   at Render, they make it in their browser first, with the Deploy to Render button, and their line connects this
   computer to it. If they do not know yet, go on without an answer: their own line asks them.
3. When they said their Chronicle at Fly.io already runs, made from another computer, skip this step: nothing is
   made then, so fly is not needed. For a new Chronicle at Fly.io, see first that Fly.io's own tool, fly, is on
   this computer, so that their line does not stop halfway:

   ```bash
   python3 "${CLAUDE_SKILL_DIR}/chronicle_setup.py" fly
   ```

   When it says fly is not on this computer, it prints the line Fly.io's own documentation installs it with on
   this system. Tell the person what it is before you run it: Fly.io's own tool, fetched from Fly.io, or through
   Homebrew on a Mac that has Homebrew; their line needs it to make their Chronicle; and their tool may ask them
   to allow it. Then run that line exactly as printed, with a timeout of 10 minutes, and the line above again: it
   says where fly is once it is there. In Codex the install needs the network and writes outside the project you
   are in, so it takes the same permissions as the install line under "Run setup" above. If it does not install,
   say so, give them the line, and go on: their own line says how to install it too. Run no other fly command,
   and never sign in to Fly.io for them: their own line does that, in their browser.
4. Run the install line for the cloud, with their answers (`--token-store keychain` when they chose the keychain,
   and the flags from step 1), and with `--host fly` or `--host render` added when you know where it runs:

   ```bash
   python3 "${CLAUDE_SKILL_DIR}/chronicle_setup.py" install --cloud --token-store file
   ```

   The same timeout, the same `python`, `py -3` fallbacks and, in Codex, the same permissions as under "Run setup"
   above apply. It puts the program in place and connects Claude Code and Codex to it. Nothing runs as a service
   on this computer. With `--host`, the line it hands over carries it, and never asks them where their Chronicle
   runs.

   Leave `--host fly` off when they said their Chronicle at Fly.io already runs, made from another computer:
   their line then asks first whether their Chronicle is already running, they answer `y`, and it connects this
   computer to it by its address and its token, and makes nothing. You need not ask them which it is. Their line
   with `--host fly` asks them itself, before it makes anything.
5. It ends with one line for the person to run in their own terminal. Give them that line exactly, and say why.
   At Fly.io it says first that it is about to make a new Chronicle, a paid machine on their own Fly.io account,
   and how to connect to one that already runs instead, and asks "Make a new one? [y/N]". Enter there is no, and
   makes nothing. After a `y` it makes the Chronicle for them with Fly.io's own tool, fly, which signs in in
   their browser, and makes the token on their computer without showing it. At Render it asks for its web address
   at once, where Enter alone says it is not made yet and shows how to make it, then for the token at a hidden
   prompt, so the token never passes through this conversation. Without `--host` on it, it asks whether their
   Chronicle is already running and, when it is not, where it should run: Enter there takes Fly.io. Never run
   that line yourself: it refuses to run where nothing can hide what is typed, as in a session like this one. On
   Windows the line is for PowerShell, as "After setup" above says.
6. When they say it worked, tell them that new sessions open with the journal and have Chronicle's tools. Run the
   status line below if they want it checked.

## 4. Other things the person may ask for

- **Check it:** `python3 "${CLAUDE_SKILL_DIR}/chronicle_setup.py" status`. It also says which answers about Claude
  Code and Codex setup keeps.
- **Update it**, after the plugin was updated, or when a session-start note says the plugin and the program are
  different versions: run the update line, with no questions and no flags, in Claude Code and in Codex alike:

  ```bash
  python3 "${CLAUDE_SKILL_DIR}/chronicle_setup.py" install
  ```

  It keeps the store, the token and every choice, the answers about Claude Code and Codex among them, and connects
  each as it was chosen.
- **Connect Codex later**: run the update line with `--codex`, or with `--codex-project` and a project's folder.
  Setup keeps the new answer.
- **Connect Claude Code later**, from Codex, or after setup left it out: run the update line with `--claude-hooks`.
  Setup keeps that answer too.
- **Remove it:** `python3 "${CLAUDE_SKILL_DIR}/chronicle_setup.py" remove`. It takes Claude Code's and Codex's
  connections, the hooks it wrote, and the login entry away, and stops the service. Until Chronicle is set up again,
  its hooks and tools do nothing on this computer and never start the service. It never deletes the store, and it
  keeps the answers for when Chronicle is set up again. The plugin itself is then removed with
  `claude plugin uninstall parsica-chronicle@parsica-chronicle`, in a terminal, or in Codex with `/plugins`.
- **Set it up again after a remove**, or when a session-start note says Chronicle was removed: run the update line
  above. It keeps the store, the token and every choice, switches the hooks and tools back on, and connects Claude
  Code and Codex as they were.

## When the person is stuck, or asks for help

Say where they are in the steps, what happened and what comes next. Run the status line above and tell them in
plain words what it says. Read Chronicle's documents before you guess.

When a step failed, do not change their settings to get around it. Chronicle's docs/testers.md, under "For your
coding agent", says what to do then, and points to the list of what to pass on and what never to send. Gather it
into one message they can copy, and leave out the token, the store and everything else that list says never to send.

## Rules

- Never show, copy, print or ask for the token. Setup never prints it, and nothing here needs it.
- For a Chronicle in the cloud, the person types the token into their own terminal, at the prompt of the line
  install hands over. Never run `chronicle cloud setup` yourself, never read the token file, and never ask them to
  paste the token, or anything that prompt printed, into this conversation.
- Besides Chronicle, you install two programs without being asked to: Python 3.12 or newer, where this computer
  has none, and Fly.io's own tool, for a new Chronicle at Fly.io. Say what each is and the line you will run
  before you run it. On Linux the line that installs Python, or a part of it that setup names, needs sudo, so it
  is theirs to run, not yours. Never sign in to Fly.io, and never make, deploy or change anything in their Fly.io
  account: their own line does that, with them at the keyboard.
- Nothing you run accepts terms or an agreement for the person, by a flag such as winget's
  `--accept-source-agreements` or by answering for them: they do that themselves. If a line you run asks them to
  agree to something, as winget can the first time it runs, do not answer it or run it again yourself, whether it
  waits on the question until the timeout or stops because nobody agreed. Give them that line to run in their own
  terminal, where they read what it asks and answer it themselves.
- Never turn on Chronicle's background work during setup: it calls a paid model with the person's own API key. If
  they ask about it, point them to "The background work" in Chronicle's docs/background.md.
- Connect Claude Code and Codex through this file only. Do not edit their settings files by hand.
