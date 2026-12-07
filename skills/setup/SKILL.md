---
name: setup
description: Set up Parsica Chronicle on this computer, or connect this computer to the person's own Chronicle in the cloud; check, update, repair or remove it, and connect Codex and Claude Code to it. Use when the person asks to set up, install, connect, update, repair, check or remove Chronicle, to connect to their Chronicle in the cloud, or to connect Codex or Claude Code to it, or when a session-start note says Chronicle is not set up yet, that it was removed, or that its plugin and program versions differ.
---

# Set up Parsica Chronicle

Chronicle keeps one journal and one store on this computer, shared by every Claude Code and Codex session on it.
Setup installs the Chronicle program into a private folder, starts its service, and connects Claude Code and Codex
to it. Each new session then gets the journal as it starts, and a copy of each conversation is kept.

Everything stays on this computer. The service answers only on this computer's own address, 127.0.0.1.

## Where the setup tool is

The setup tool is `chronicle_setup.py`, in the same folder as this file. In Claude Code, `${CLAUDE_SKILL_DIR}` in
the lines below is that folder already. Codex has no such placeholder: in Codex, write the full path of the folder
this file was read from in its place.

In Codex, setup writes outside the project you are in (Chronicle's store folder, and Codex's and Claude Code's
settings folders) and fetches Chronicle's packages from the network, which Codex's sandbox does not allow by
default. Run the install line with the permissions it needs, outside the sandbox, which Codex asks the person to
approve, and tell them why first.

## 0. On this computer, or in the cloud

Ask first, unless they already said: **should Chronicle run on this computer, or connect to their own Chronicle in
the cloud?** On this computer is the default, and what most people want. In the cloud means a Chronicle of their
own at Render, which Claude on the web and the phone and ChatGPT reach as well; Chronicle's docs/cloud.md, under "In
your own cloud account", says how to make one. For the cloud, go to "Chronicle in the cloud" below instead of steps 1 to
3.

## 1. Ask the person first

Ask these, together if you can, and wait for the answers. The first choice of each is the default.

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
  sessions only, add `--codex-project` and that project's folder instead.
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

- Give the command a timeout of 10 minutes. The first install fetches Chronicle's three packages from the Python
  Package Index, so it needs the network, and it can take a few minutes.
- If `python3` is not found, or ends at once without printing anything (on Windows it can be a stand-in that opens
  the Microsoft Store), run the same line with `python` in its place, and then with `py -3`. Any Python 3.8 or newer
  can run this file; it finds a Python 3.12 or newer on the computer for Chronicle itself.
- It prints each step, and ends with what to do next. Tell the person what it did, in plain words. It ends with
  status 0 when everything worked.

If it stops, tell the person what it says and what it says to do. When it says no Python 3.12 or newer was found,
tell them exactly what it says to install, and offer to run setup again once they have. Do not install Python or
anything else yourself unless they ask you to, and never run setup with sudo.

## 3. After setup

Tell the person:

- Chronicle's tools and the journal come with **new** sessions. This session has neither, because Claude Code and
  Codex load them as a session starts. When a Codex session next starts, Codex says the hooks need review: they
  should trust them, or Chronicle's hooks do not run (its tools still work).
- If Claude Code was connected from Codex, new Claude Code sessions get the journal and tools too.
- The other commands setup printed: the journal in a browser, what is set up, and how to turn the conversation
  copies off. On Windows they are lines for PowerShell, the terminal Windows opens: one that begins with a quoted
  path has `&` and a space in front, which PowerShell needs to run it, so give each exactly as setup printed it.

## Chronicle in the cloud

1. Ask where this computer should keep the token: in a file only they can read (the default), or in this
   computer's keychain. Ask about the other client on this computer as in step 1.
2. Run the install line for the cloud, with their answers (`--token-store keychain`, and the flags from step 1):

   ```bash
   python3 "${CLAUDE_SKILL_DIR}/chronicle_setup.py" install --cloud --token-store file
   ```

   The same timeout, the same `python`, `py -3` fallbacks and, in Codex, the same permissions as in step 2 apply.
   It puts the program in place and connects Claude Code and Codex to it. Nothing runs as a service on this
   computer.
3. It ends with one line for the person to run in their own terminal. Give them that line exactly, and say why:
   it asks where their Chronicle runs. At Render it asks for its web address and then for the token at a hidden
   prompt, so the token never passes through this conversation. At Fly.io it makes the Chronicle for them with
   Fly.io's own tool, fly, which signs in in their browser, and makes the token on their computer without showing
   it; fly has to be installed first, and the line says how when it is not. Never run that line yourself: it
   refuses to run where nothing can hide what is typed, as in a session like this one. On Windows the line is for
   PowerShell, as in step 3.
4. When they say it worked, tell them that new sessions open with the journal and have Chronicle's tools. Run the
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
  keeps the answers for when Chronicle is set up again. The plugin itself is then removed in Claude Code with
  `/plugin`, or in Codex with `/plugins`.
- **Set it up again after a remove**, or when a session-start note says Chronicle was removed: run the update line
  above. It keeps the store, the token and every choice, switches the hooks and tools back on, and connects Claude
  Code and Codex as they were.

## Rules

- Never show, copy, print or ask for the token. Setup never prints it, and nothing here needs it.
- For a Chronicle in the cloud, the person types the token into their own terminal, at the prompt of the line
  install hands over. Never run `chronicle cloud setup` yourself, never read the token file, and never ask them to
  paste the token, or anything that prompt printed, into this conversation.
- Never turn on Chronicle's background work during setup: it calls a paid model with the person's own API key. If
  they ask about it, point them to "The background work" in Chronicle's docs/background.md.
- Connect Claude Code and Codex through this file only. Do not edit their settings files by hand.
