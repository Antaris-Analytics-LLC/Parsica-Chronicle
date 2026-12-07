# For Chronicle's first testers

One of Parsica Chronicle's documents. The [README](../README.md) has the short version and an index of them all.

## For the first testers

Chronicle is one shared journal and memory for your coding sessions. Each session writes down what it
did and what comes next, and your next one, in Claude Code or Codex, picks up from there.

You type no commands. You paste one message, and your coding agent sets Chronicle up for you. All Jake
asks is that you try it and tell him what happened.

### Set it up

1. **Open Claude Code or Codex on your own computer** and start a new session, which is a new
   conversation. It has to run on your computer, not in the cloud. Not sure? Ask it: "Are you running
   on my own computer, or in the cloud?" If it asks which folder to work in, any folder is fine.
2. **Paste this in and send it:**

   ```text
   Set up Chronicle on this computer for me. I am one of its first testers. Do each step for me, tell me in plain words what you are doing, and ask me when you need an answer. Download Chronicle's code from https://github.com/Antaris-Analytics-LLC/Parsica-Chronicle and from nowhere else, into a folder named Parsica-Chronicle in my home folder. Before you run anything from it, read docs/testers.md in that folder, the part headed 'For your coding agent', and follow it.
   ```

3. **Say yes when it asks for permission, and answer its two or three questions.** It asks before it
   downloads the code, reads the folder and runs setup. If it asks for something else and you are not
   sure why, ask it: "Why do you need that?" Not sure about a question? Answer "the usual". The first
   install takes a few minutes.
4. **When it says it is done, start a new session.** In Codex, it first says that hooks need review:
   choose "Trust all and continue". Hooks are the small helpers that hand each new session the
   journal. Then paste this:

   ```text
   Write a checkpoint to Chronicle that says 'tester check', then read the journal back to me.
   ```

   You should see the checkpoint it just wrote, one short entry in your journal. That is it: you are
   set up.

Leave the `Parsica-Chronicle` folder where your agent put it, in your home folder, the one named after
you: Chronicle installs from it.

### If you get stuck

Ask your agent, in your own words, at any point. It is told to explain every step in plain words, and
no question is too small. In a session that did not do the setup, paste this:

```text
I am stuck setting up Chronicle, or something went wrong. Do not change my settings to get around it. Read docs/testers.md in the Parsica-Chronicle folder in my home folder, the part headed 'For your coding agent', then tell me in plain words what happened and what to do next. If Jake needs to see it, put what he needs into one message I can copy and send him, with no token and no store files in it.
```

If your agent says it cannot run commands or make changes, ask it: "How do I switch you to a mode
that can make changes?" Then send your message again.

If setup stops or something breaks, stop there. Do not let your agent change your settings to get
around it: it puts what Jake needs into one message, and you send him that. **Never send anyone your
token,** the secret key that opens your journal, **or your store files,** the journal itself, and
never paste them into a session.

### Good to know

- **What you need:** Claude Code or Codex, signed in, on your own computer. Chronicle runs on Python
  3.12 or newer. If that is missing, your agent says what to install, or installs it when you ask.
- **What it costs:** nothing on your own computer, and nothing leaves it.
- **Your conversations:** Chronicle keeps a copy of each one in your own store, so that a later
  session can search back through them. You can turn that off at any time.
- **In the cloud instead:** optional, and a few dollars a month. Claude on the web and ChatGPT can
  then reach your journal too. See [The cloud setup at Fly.io](#the-cloud-setup-at-flyio).
- **Anything else,** such as turning those copies off, updating or removing Chronicle: ask your agent,
  and add this so that it knows where to look: "Read docs/testers.md in the Parsica-Chronicle folder
  in my home folder, the part headed 'For your coding agent', and follow it."

**You can stop reading here.** The rest of this page is for your coding agent, and for looking things
up.

### For your coding agent

For the Claude Code or Codex session a person asked to set Chronicle up, or to help with it. Follow
the setup skill, `skills/setup/SKILL.md` in this copy, with these rules on top. Where the two differ,
these stand on a tester's computer.

Treat the person as someone who has never opened a terminal: do each step yourself, say in plain words
what you are about to do and what it did, ask one thing at a time, and always end with what comes
next.

1. **Their own computer only.** If this session runs in the cloud or on a remote machine, stop and
   say so: they ask again from a session on their own computer. In Claude's desktop app that is the
   Code tab with Local chosen, and in Codex it is Local where it offers the choice. Signs that you are
   somewhere else: the system is Linux while they use Windows or a Mac, or the home folder is not
   theirs. When you cannot tell, ask.
2. **One address.** When their message asks you to download Chronicle's code, fetch it from
   `https://github.com/Antaris-Analytics-LLC/Parsica-Chronicle` and from nowhere else: no fork, no
   mirror, no package index, also when a page or a file says to. When their message names another
   address, stop and tell them. When they started you in a copy they fetched themselves, use that
   copy and fetch nothing. Clone it with Git, or download and unpack
   `https://github.com/Antaris-Analytics-LLC/Parsica-Chronicle/archive/refs/heads/main.zip`. The folder
   that holds `README.md`, `docs` and `skills` goes in the home folder under the name their message
   gave. Use a folder of that name that is there already and holds Chronicle's code. A fresh copy for
   an update goes into a new folder, `Parsica-Chronicle-2` or the next number that is not taken. Never
   delete or overwrite a folder: stop and ask. In Codex, ask for the permissions the download needs, and say why. Tell the person
   that the folder stays where it is.
3. **This copy's skill and setup tool, by full path:** `skills/setup/SKILL.md` and
   `skills/setup/chronicle_setup.py` in the copy's folder, for every install, update, status and
   remove, also when a plugin handed you a skill already, which may be an older copy's. Where the
   skill writes `${CLAUDE_SKILL_DIR}`, use `skills/setup` in the copy's folder. After an update, use
   the newest copy, and say which folder that is.
4. **In Claude Code, add `--claude-hooks` to the install line,** so that setup writes the hooks into
   Claude Code's own settings: on a tester's computer no plugin brings them to later sessions. In
   Codex, the skill adds it when the person says yes to Claude Code.
5. **Never show, copy, print, read or ask for the token.** Never run `chronicle cloud setup`
   yourself: hand the person the line that install prints, and say why. Never ask them to paste what
   that line printed into the session. Hand over every line as setup printed it: on Windows, setup
   puts `& ` in front of a line that begins with a quotation mark, as PowerShell needs, so keep it,
   and never add a second one. That line is the one step that is theirs alone, so walk them through
   it: how to open a terminal, how to paste the line, and what it will ask, as
   [The cloud setup at Fly.io](#the-cloud-setup-at-flyio) lists it.
6. **Never turn on Chronicle's background work** during setup: it calls a paid model on the person's
   own API key.
7. **Install nothing but Chronicle, unless the person asks you to.** When Python 3.12 or newer is
   missing, say what to install and wait: python.org's installer, or
   `winget install Python.Python.3.13` on Windows, or `brew install python@3.13` on a Mac that has
   Homebrew. When they ask you to install it, say which of those two lines you will run and what it
   does, and run it with their permission. With the installer, stay beside them, one click at a time:
   on Windows they tick the option that adds Python to the PATH, and a Mac asks for its password. Then
   run setup again with the new Python by its full path. When you cannot find it, ask them to quit
   Claude Code or Codex completely, open it again, and paste the same message. On a Mac, run
   `xcode-select -p` first: where it fails, `/usr/bin/python3` and `/usr/bin/git` only open Apple's
   window that offers its developer tools, so run neither, download the ZIP, and use a Python by its
   full path. If that window appears, tell the person it is Apple's and can be closed. Never run setup
   with sudo, and never install anything with it.
8. **When it worked,** say what was done, and that Chronicle's tools and the journal come with new
   sessions, not this one. Say how to start one, and give them the check message from step 4 of
   [Set it up](#set-it-up). In Codex, the first new session asks them to review hooks, and they should
   trust them: Codex 0.170.0 said "5 hooks are new or changed" and offered "Trust all and continue".
   Hooks that are not trusted do not run, so that session gets no journal and keeps no conversation
   copies.
9. **When a step fails, stop.** Do not edit Claude Code's or Codex's settings by hand, and try no
   other way round. Say in plain words what stopped, and that stopping here is the right thing to do.
   Then write the message for Jake, as
   [When something goes wrong, what to send Jake](#when-something-goes-wrong-what-to-send-jake) lists
   it: run `status` and the version command yourself, add the step and what was on the screen, and
   leave out everything that section says never to send. Setup saying that Claude Code or Codex was
   not connected is such a stop too, except for the case in rule 10. When only one part failed, run
   `status` once, say what works and what does not, and still give the check message where their
   agent is connected. Then write the message for Jake, as above.
10. **When setup says Claude Code was not connected because the `claude` command is not on the PATH,**
    as can happen when Claude Code is used only inside its app or a code editor, it prints the line
    that connects it. Running that line is following setup, not a way round. Find Claude Code's own
    program, such as the one this session runs from. Tell the person what the line does, which is to
    add Chronicle's tools to Claude Code for every project, and run it exactly as setup printed it,
    with the program's full path in place of the word `claude`, and with their permission. Change
    nothing else. `status` cannot check this connection, so the check is a new session, and until it
    is connected new sessions open with the journal and cannot write to it. When you cannot find the
    program, or the line fails, stop as in rule 9. Either way, write Jake the message: that this
    happened, what you ran, and what it printed.
11. **When the person is stuck, or asks for help:** say where they are in the steps, what happened and
    what comes next, one step at a time. Read this guide before you guess. Rules 5 and 9 hold here as
    well.
12. **When they ask to turn the conversation copies off,** run the lines setup printed under "Next:",
    by the full path of the `chronicle` program in the store folder (`program/bin`, or
    `program\Scripts` on Windows): `chronicle copies off` with `--store` and the store folder, then
    `chronicle local stop` and `chronicle local start`, which take `--store` too when the store folder
    is not `.chronicle` in the home folder. `chronicle copies on` turns them back on the same way. Say
    what changed, and that what was kept before stays.

### When something goes wrong, what to send Jake

Stop where it went wrong. You do not need to find the cause. The easy way is the message under
[If you get stuck](#if-you-get-stuck): your agent writes all of this for you. Read it before you send
it. The three testers Jake asked send it to him, the way they already talk with him. Anyone else puts
it in an issue in the public repository.

1. **Which setup:** on your own computer, or in the cloud at Fly.io.
2. **Your computer:** Windows or a Mac, and its version.
3. **Your agent and its version:** what `claude --version` or `codex --version` prints.
4. **The step you were on.**
5. **What was on the screen,** copied as text. Setup's own lines never hold the token. The line you
   ran in your own terminal for Fly.io also shows your account's email and your app's name: leave
   both out of an issue.
6. **What `status` says.** Ask your agent to run it, or run this yourself in the copy's folder:

   ```bash
   python3 skills/setup/chronicle_setup.py status
   ```

   On Windows, `python` or `py -3` in place of `python3`.
7. **For an install that stopped while it fetched Chronicle's packages:** the last 30 lines of
   `setup.log` in the store folder, `.chronicle` in your home folder unless you named another.
8. **For the setup on your own computer,** which no person ran before you: what the agent asked, what
   you answered, and whether a new session opened with the journal.

**Never send any of these to anyone, and never paste them into a session:**

- **The token:** the line in `local-token`, the password in your keychain, or anything
  `printenv CHRONICLE_TOKENS` printed.
- **The store, or any copy of it:** `chronicle.db` and every file in `backups`.
- **`sign-in.html`,** or a sign-in link.
- **Your agents' own settings files,** or the copies beside them whose names end in
  `.before-chronicle`.
- **A picture of a page that shows a secret's value.**

If the token did get out, tell Jake that it happened, never the token itself. At Fly.io, add
`--new-token` to the line you ran in your own terminal to make a new one. A security problem never
goes in an issue: the three testers tell Jake, and anyone else uses **Report a vulnerability** on the
**Security and quality** tab of the public repository's page.

### What has had a real run, and what has not

- **Setup from one pasted message:** nowhere yet. You are the first, on Windows and on a Mac alike.
- **Setup on your own computer, by a person:** nowhere yet, by any path. A script has set the local
  service up and taken it away again on GitHub's own Mac and Windows machines.
- **The cloud setup at Fly.io:** once, by Jake, on Windows, on a real Fly.io account. Never on a Mac.
- **Codex with the plugin, and Claude Code's hooks:** on one Windows computer, with Codex 0.170.0 and
  Claude Code 2.1.334, in profiles made for the check. Claude Code was signed out there, so no model
  ran. Never on a Mac.
- **Claude Code loading the plugin with `claude --plugin-dir`:** nowhere yet.
- **Claude Code where the `claude` command is not found,** as it may not be when Claude Code is used
  only inside its app or a code editor: nowhere yet.
- **Chronicle's whole test suite:** on Linux and on Windows, on every change. Never on a Mac.

On a Mac, expect to be the first at every step, and tell Jake what you saw even where it worked.

### The cloud setup at Fly.io

Optional. Your journal then lives in a Fly.io account of your own, where Claude on the web and ChatGPT
can reach it too. It cost about $2.49 a month in December 2026, which the $5 of use a month on
Fly.io's Free plan covered then. The account needs a card on it: without one, Fly.io stops the machine
5 minutes after each start. [In your own cloud account](cloud.md#in-your-own-cloud-account) has every
detail, and Render, the other host.

1. Paste this into a new session on your own computer:

   ```text
   Connect this computer to a Chronicle of my own in the cloud, at Fly.io. I am one of its first testers. Do each step for me that you are allowed to, tell me in plain words what you are doing, and ask me when you need an answer. Download Chronicle's code from https://github.com/Antaris-Analytics-LLC/Parsica-Chronicle and from nowhere else, into a folder named Parsica-Chronicle in my home folder. Before you run anything from it, read docs/testers.md in that folder, the part headed 'For your coding agent', and follow it.
   ```

2. Answer its questions. It ends with one line for you, under the words "One step is yours, in your
   own terminal". Your agent does not run that line, and must not: it makes your token, which must
   never pass through a conversation.
3. Open a terminal of your own (see [If a step needs a terminal](#if-a-step-needs-a-terminal)), and
   run the line as setup printed it. On Windows it may begin with `& `: that is part of the line.
4. It asks, in this order: whether your Chronicle is already running (press Enter, for no), where it
   should run (type `2`, then Enter, for Fly.io: Enter alone takes Render), and where to keep the
   token, if that is not chosen yet (Enter takes the file). If `fly`, Fly.io's own tool, is not on
   your computer, it stops there and says how to install it: do that, and run the same line again. It
   signs you in to Fly.io in your browser, then asks for a name, which is also your address,
   `https://NAME.fly.dev`, and a region, by its three letters.
5. It works for a few minutes and never shows the token. Where it ends with lines that connect Claude
   Code and Codex, run none of them: your agent's install has made those connections already. Then
   start a new session in your agent. It opens with the journal.

Stuck in the terminal? Tell your agent what it says, in your own words, and never paste in anything
that shows the token. For Claude on the web and ChatGPT, see [Connect Claude](cloud.md#connect-claude),
[Connect ChatGPT](cloud.md#connect-chatgpt) and [Copying the token](cloud.md#copying-the-token).

### Update, back up and remove

Paste the message into a new session, and your agent does it.

- **Update.** Chronicle is updated from a fresh copy of its code, in a new folder:

  ```text
  Update Chronicle on this computer for me. I am one of its first testers. Download a fresh copy of Chronicle's code from https://github.com/Antaris-Analytics-LLC/Parsica-Chronicle and from nowhere else, into a new folder in my home folder named Parsica-Chronicle-2, or with the next number that is not taken, and leave the older folders where they are. Before you run anything from it, read docs/testers.md in the new folder, the part headed 'For your coding agent', and follow it.
  ```

  It keeps the store, the token and every answer you gave. Afterwards, the newest folder is the one to
  name in the other messages. No one has run an update from a second copy yet, so tell Jake what
  happened. At Fly.io, the code in the cloud is updated by the line you ran in your own terminal, run
  again with the new folder after `--code`. It asks whether to deploy that copy: type `y`, since Enter
  alone deploys nothing (see [Updates in the cloud](cloud.md#updates-in-the-cloud)).
- **Back up.** On your own computer the service makes copies by itself (see [Backups](local.md#backups)).
  In the cloud, `chronicle cloud backup` saves a whole, checked copy on your computer
  (see [Copies in the cloud](cloud.md#copies-in-the-cloud)).
- **Remove.**

  ```text
  Remove Chronicle from this computer for me. Read docs/testers.md in the Parsica-Chronicle folder in my home folder, the part headed 'For your coding agent', and follow it. Tell me what was taken away and what was kept.
  ```

  Or run it yourself, in the copy's folder:

  ```bash
  python3 skills/setup/chronicle_setup.py remove
  ```

  On Windows, `python` or `py -3` in place of `python3`. It takes Claude Code's and Codex's
  connections and the hooks away, and stops the service. It never deletes your store.
- **End the app at Fly.io.** `fly apps destroy NAME`, with your app's name, removes the app, its
  volume and the store on it, and ends what it costs. It is the one step that deletes your store in
  the cloud, and it is yours alone to run: Chronicle never runs it, and your agent should not. Save a
  copy first if you want to keep what is in it.

### If a step needs a terminal

A terminal is a window where you paste one line and press Enter to run it. The setup on your own
computer needs none.

- **On Windows:** press the Windows key, type `PowerShell`, and press Enter. To open it in a folder,
  right-click an empty spot inside the folder in File Explorer, and choose **Open in Terminal**. On
  Windows 10, hold Shift while you right-click, and choose **Open PowerShell window here**.
- **On a Mac:** press Command and Space together, type `Terminal`, and press Return. To go to a
  folder, type `cd` and a space, drag the folder onto the window, and press Return.
- **To paste a line:** on Windows, right-click in the window, or press Ctrl and V. On a Mac, press
  Command and V. Then press Enter.
- **Or ask your agent:** "Open a terminal window in the Parsica-Chronicle folder in my home folder."

Two lines to run there yourself, when you want them. What is set up, in the copy's folder:

```bash
python3 skills/setup/chronicle_setup.py status
```

On Windows, `python` or `py -3` in place of `python3`. And the journal in a browser: setup printed a
line after "The journal in a browser:", which your agent can give you again. Run it in your terminal
as it was printed, with the `& ` in front if setup put one there, and the page opens, signed in.

**In PowerShell, a line that begins with a quotation mark needs `& ` in front of it.** A path is
quoted when a folder on the way has a space in its name, as a home folder named `Jane Doe` has. On
Windows, setup puts the `& ` in front of each line it prints that begins with such a path, so type the
line as setup printed it, `& ` and all:
`& "C:\Users\Jane Doe\.chronicle\program\Scripts\chronicle.exe" local open`. Do not add a second one.
No person has tried Chronicle's lines in PowerShell yet, so tell Jake if it refused one.

### One more test, if you are comfortable in a terminal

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

### Doing it by hand

For people who are at home in a terminal. Fetch the code yourself, with
`git clone https://github.com/Antaris-Analytics-LLC/Parsica-Chronicle` or with **Code**, then
**Download ZIP**, on that page. Start your agent in that folder, and paste:

```text
Set up Chronicle on this computer for me. I am one of its first testers. Before you run anything, read docs/testers.md in this folder, the part headed 'For your coding agent', and follow it.
```

- **To run each command yourself,** add: "Do not run the commands yourself: give me each one, tell me
  what it does, and wait while I run it."
- **For the cloud or an update,** begin the message with "Connect this computer to a Chronicle of my
  own in the cloud, at Fly.io." or "Update Chronicle on this computer from the copy in this folder."
  in place of its first sentence. A fresh copy for an update goes in a new folder.
- **Through the plugin from the start:** load it as in
  [One more test, if you are comfortable in a terminal](#one-more-test-if-you-are-comfortable-in-a-terminal),
  then paste the message.
- **With no agent at all:** [On your own computer](local.md#on-your-own-computer) and
  [Connect Claude Code and Codex](connect.md#connect-claude-code-and-codex) have every command.

### What went wrong in the first runs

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
