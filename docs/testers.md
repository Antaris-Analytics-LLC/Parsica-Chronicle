# For Chronicle's first testers

One of Parsica Chronicle's documents. The [README](../README.md) has the short version and an index of them all.

## For the first testers

This guide is for the first people outside the project to set Chronicle up. You fetch a copy of the
code from its public repository, and you have a coding agent: Claude Code, Codex, or both. You do not
set Chronicle up by hand. You open your agent in the folder of the copy and ask it to set Chronicle up
for you, or to help you do it yourself. The agent asks you a few questions, runs the setup tool that
comes with the copy, and tells you what it did.

There are two setups, and you start with one:

- **On your own computer.** One Chronicle service on your computer, for that computer only. It costs
  nothing, and nothing leaves the computer.
- **In your own cloud account,** at Fly.io. Your Chronicle runs in an account of your own there, and
  Claude Code and Codex on your computer reach it. It costs a few dollars a month, which Fly.io's own
  Free plan covered in December 2026 (see [What it costs](#what-it-costs)).

All Jake asks is that you try it and tell him what happened, above all where it went wrong.
[When something goes wrong, what to send Jake](#when-something-goes-wrong-what-to-send-jake) says how,
and where to write if you are not one of the three testers he asked. Nothing in this guide asks you
for your token, the key that opens your store, and nothing you send should ever hold it.

Before you start, read [Before you rely on it](../README.md#before-you-rely-on-it) in the README. Two of
its lines matter on the first day: one token is the whole access model, and Chronicle keeps a copy of
each conversation of a connected session in your store, which you can turn off at any time.

### What has had a real run, and what has not

Read this first, so that you know which steps are well trodden and which you are the first to walk.

- **The cloud setup at Fly.io has had one real run by a person:** Jake's own, on Windows, on a real
  Fly.io account.
- **The local setup has not had a real run by a person yet.** You are the first, on Windows and on a
  Mac alike. If it goes wrong, [what to send Jake](#when-something-goes-wrong-what-to-send-jake) is
  exactly what he needs to fix it.
- **Run on Windows only:** the cloud setup at Fly.io, the Codex plugin with its guided setup, and
  Claude Code's hooks. None of those three has run on a Mac.
- **On a Mac,** the one thing that has run is a script that sets the local service up and takes it
  away again, on one of GitHub's own Macs. Expect to be the first at every step, and tell Jake what
  you saw even where it worked.

What has been run, and where:

| What | Run for real | Not yet |
| --- | --- | --- |
| The line you run in your own terminal for Fly.io, `chronicle cloud setup`: the account, the card's lines, the name, the region, the app, its volume, its token and the deploy, then an update, a restart, a copy and a restore | Jake, on Windows, on a real Fly.io account | On a Mac. And the agent's part before it, the install that hands you that line, which only the tests have run |
| Codex with the plugin from a copy's folder: `codex plugin marketplace add`, `/plugins`, the guided setup on the computer, the hooks trusted, the journal in a new session, a prompt and its reply kept once | A Codex session on a Windows computer, Codex 0.170.0, in profiles made for the check | On a Mac. By a person, in their own everyday profile |
| Claude Code's hooks, as setup writes them into Claude Code's own settings | The same Windows computer, Claude Code 2.1.334: a new session's start got the journal, about 8 seconds after a cold start and under a second after that | A signed-in session: it was signed out there, so no model ran. On a Mac |
| Claude Code with the plugin loaded by `claude --plugin-dir`, and asking it to set Chronicle up | Nowhere | Everywhere. You are the first |
| The local service itself: setup, the login entry, the service, the journal in a browser, stop, start and remove | A script, on GitHub's own Mac and Windows machines. On Linux, the service and every command, on the machines it was built on | By a person, on their own computer |
| Chronicle's whole test suite | On Linux and on Windows, on every change | On a Mac |

### What it costs

- **On your own computer:** nothing.
- **At Fly.io:** Chronicle's machine and its 2 GB volume, $2.19 and $0.30 a month, about $2.49
  together, as Fly.io's pricing page gave them in December 2026. With a card on the account, Fly.io's
  Free plan gave $5 of use a month then, which covers it. The account needs the card all the same:
  without one it is on Fly.io's trial, which stops every machine 5 minutes after it starts, and ends
  after 7 days, or sooner once its one-time $1 of credit is used. Fly.io's
  [Free plan](https://docs.fly.io/about/free-plan) page has today's terms. The account is your own, and
  so is its bill.
- **At Render,** the other host Chronicle runs on: its smallest paid machine and a 2 GB disk, $7.00
  and $0.50 a month, as Render's pricing page gave them in late 2026. This guide walks through
  Fly.io, the one that has had a real run from the terminal. Now that the code is in a public
  repository, the README's Deploy to Render button can deploy it as written, though no person has
  clicked it yet. [Set it up on Render](cloud.md#set-it-up-on-render) has the steps.
- **Nothing more.** Chronicle's background work, which calls a paid model on an API key of your own,
  is off unless you turn it on, and setup never turns it on. With it off, Chronicle calls no model.
- **To stop paying,** end the app at Fly.io (see [Update, back up and remove](#update-back-up-and-remove)).

### What you need

- **Claude Code or Codex,** installed and signed in. The Windows runs above used Claude Code 2.1.334
  and Codex 0.170.0.
- **Python 3.12 or newer.** When there is none, setup says exactly what to install, and changes
  nothing. Install it, then ask your agent again.
- **The network,** for the first install: Chronicle's three packages, and what they bring with them,
  come from the Python Package Index, which takes a few minutes.
- **A terminal:** PowerShell on Windows, Terminal on a Mac.
- **In PowerShell, a line that begins with a quotation mark needs `& ` in front of it,** an ampersand
  and a space. Without it PowerShell reads the line as text, not as a command, and refuses it.
  A path is quoted when a folder on the way has a space in its name, as a home folder named
  `Jane Doe` has, or a Python under `C:\Program Files`. On Windows, setup puts the `& ` in front of
  each line it prints that begins with such a path, so type the line as setup printed it, `& ` and
  all: `& "C:\Users\Jane Doe\.chronicle\program\Scripts\chronicle.exe" local open`. Do not add a
  second one. This is PowerShell's own rule, and Chronicle's lines have not been tried in
  PowerShell yet, so tell Jake if PowerShell refused one.
- **Git for Windows,** which brings Git Bash, is not needed by setup, and not by the hooks setup
  writes into Claude Code's settings. Those name the program and its words apart, which Claude Code
  runs with no shell: in a Windows check, a session started from PowerShell with Git Bash off the
  PATH got the journal. One place does use it. In Claude Code, the copy's plugin,
  loaded for the one setup session, runs its own hooks through `bash`. On a Windows computer without
  Git for Windows, that session may show a notice that a hook failed, as it opens and perhaps again
  as it goes on. No one has run that: it is read from Claude Code's documentation, by which a hook
  that fails this way does not stop the session. Setup still runs, and later sessions do not use the
  plugin's hooks.
- **For the cloud setup only:** a Fly.io account with a card on it, and Fly.io's own tool, `fly`.
  Step 1 of [Set it up on Fly.io](cloud.md#set-it-up-on-flyio) says how to install it on each system.

### Get the copy

Chronicle's code is at https://github.com/Antaris-Analytics-LLC/Parsica-Chronicle, its public
repository. Fetch it in one of two ways:

- **With Git:** in a terminal, go to the folder you want the copy in, and run:

  ```bash
  git clone https://github.com/Antaris-Analytics-LLC/Parsica-Chronicle
  ```

- **Without Git:** open that address in a browser, click **Code**, then **Download ZIP**, and unpack
  the file. On Windows, **Extract All** makes a folder with one more folder inside it, and the code is
  in that inner one.

You end with one folder on your computer that holds the code, with `README.md`, `docs` and `skills` in
it. This guide calls it the copy's folder.

- **Keep the folder,** and do not move it after setup. Setup installs Chronicle from it, Fly.io
  builds from it, and your agent reads this guide in it.
- **Use this copy only.** Do not ask your agent to fetch Chronicle's code from anywhere else.

### Ask your coding agent

Open a terminal in the copy's folder, start your agent there as the steps below say, and paste one of
these.

For Chronicle on your own computer:

```text
Set up Chronicle on this computer for me. I am one of its first testers. Before you run anything, read docs/testers.md in this folder, the part headed "For your coding agent", and follow it.
```

For Chronicle in your own cloud account:

```text
Connect this computer to a Chronicle of my own in the cloud, at Fly.io. I am one of its first testers. Before you run anything, read docs/testers.md in this folder, the part headed "For your coding agent", and follow it.
```

To do it yourself with the agent beside you, add this line to either:

```text
Do not run the commands yourself: give me each one, tell me what it does, and wait while I run it.
```

What the agent asks you, and what each answer means:

- **Where Chronicle keeps its token:** in a file only you can read, in the store folder, or in your
  computer's keychain. The file is the usual answer.
- **How the store is backed up** (on your own computer only): a copy a day with the older ones
  thinned out, a copy a day with every one kept, or only when you ask. The first is the usual answer.
- **Your other agent:** with Claude Code and Codex both on the computer, whether the other one
  should get the same journal and tools. Say yes if you use both.

Before it runs anything it tells you that Chronicle keeps a copy of each conversation in your store.
You can turn that off at any time: [Conversation copies](features.md#conversation-copies) says how,
and on your own computer setup prints the command for it.

### The local setup, step by step

**In Claude Code:**

1. In a terminal, go to the copy's folder and start Claude Code with the copy loaded as its plugin for
   this one session:

   ```bash
   claude --plugin-dir .
   ```

   The session may open with one line saying that Chronicle's plugin is installed and Chronicle is not
   set up yet. That is expected. On Windows without Git for Windows it may show a notice that a hook
   failed in its place (see [What you need](#what-you-need)). Go on to step 2 all the same, and tell
   Jake what the notice said.
2. Paste the words for your own computer, from [Ask your coding agent](#ask-your-coding-agent).
3. Answer its questions, and allow the install command when Claude Code asks. The first install takes
   a few minutes.
4. It ends with what it did, and with a few lines under "Next:". Close the session.
5. Start a new session the ordinary way, `claude`, in any project. New sessions have Chronicle's
   tools and open with the journal. A session that was open before setup gets them when it is next
   started.

**In Codex:**

1. In a terminal, add the copy's folder to Codex as a place it can install plugins from, with the
   folder's full path:

   ```bash
   codex plugin marketplace add /full/path/to/the/copy
   ```

2. Start Codex, type `/plugins`, and install `parsica-chronicle`. On Windows, Codex 0.170.0 said "No
   additional app authentication is required." and started nothing by itself.
3. Start a new Codex session in the copy's folder, and paste the words for your own computer.
4. Codex asks you to approve running setup with more permissions than its sandbox gives. Setup fetches
   Chronicle's packages from the network, and writes outside the project: Chronicle's store folder,
   and Codex's and Claude Code's settings folders. Approve it.
5. Start a new Codex session. Codex says that hooks need review: Codex 0.170.0 said "5 hooks are new
   or changed". Trust them. Hooks that are not trusted do not run, so the session would get no journal
   as it starts and keep no conversation copies; Chronicle's tools work either way.

If your agent does not find the setup skill, nothing is lost: the words you pasted tell it where the
skill and the setup tool are in the copy's folder.

### The cloud setup at Fly.io, step by step

Have your Fly.io account, with its card, ready first (see [What it costs](#what-it-costs)).

1. Start your agent as in [The local setup, step by step](#the-local-setup-step-by-step), steps 1 and
   2 for Claude Code, or 1 to 3 for Codex, and paste the words for the cloud instead.
2. Answer its questions. It installs Chronicle's program on your computer and connects your agent.
   Nothing runs as a service on your computer.
3. It ends with one line for you, under the words "One step is yours, in your own terminal". Copy
   that line. Your agent does not run it, and must not: it is where the token is made, and the token
   must never pass through a conversation.
4. Open a terminal of your own, a new PowerShell window on Windows, and run the line as setup printed
   it. On Windows it may begin with `& `: that is part of the line
   (see [What you need](#what-you-need)). It asks, in this order:
   - **"Is your Chronicle already running?"** Press Enter, for no.
   - **"Where should it run?"** Type `2`, then Enter, for Fly.io. Enter alone takes Render.
   - **"Where should Chronicle keep its token on this computer?"** It asks this only when the line
     does not name the place already, with `--token-store`, and no place was chosen on this computer
     before. Enter takes the file.
   - If `fly` is not on your computer, it stops here, says so, and gives the line that installs it.
     Install it, then run the same line again.
   - It signs you in to Fly.io in your browser if you are not signed in, then shows which Fly.io
     account this computer is signed in to, by its email.
   - It says what the account's card is for. It says this on every such run, since `fly` cannot tell
     whether an account has a card.
   - **A name.** One is offered. The name is also your address, `https://NAME.fly.dev`.
   - **The region** your Chronicle runs in, by its three letters. Your store lives there.
     `fly platform regions` lists every one.
5. Then it works for a few minutes: it makes the app and its 2 GB volume, makes the token on your
   computer and gives it to Fly.io as the app's secret, deploys the code, which Fly.io builds on its
   own machines, and looks at your address until it answers. The token is never shown.
6. It ends with the connected lines and what comes next. Where it lists lines that connect Claude
   Code and Codex, your agent's install has made those connections already.
7. Start a new session in your agent. It opens with the journal.

Claude on the web and ChatGPT can reach the same Chronicle as well. That is outside this guide:
[Connect Claude](cloud.md#connect-claude) and [Connect ChatGPT](cloud.md#connect-chatgpt) have the
steps, and [Copying the token](cloud.md#copying-the-token) says how to copy the token for them without
it passing through a session.

### What went wrong in the first runs

Each of these happened, in Jake's run at Fly.io on Windows or in the Windows check of Codex and
Claude Code. Where the code was changed for it since, the line says so.

- **Windows: `fly` was installed and then not found.** Fly.io's installer puts `flyctl.exe` in
  `$HOME\.fly\bin` and adds that folder to the PATH of new windows only. Chronicle's setup now finds
  it there without a new window. For the `fly` commands you type yourself, open a new PowerShell
  window, or run `$env:Path += ";$HOME\.fly\bin"` in the same one. Where `fly` is not found and
  `flyctl` is, type `flyctl`: they are the same tool.
- **Fly.io's dashboard offered "Launch from GitHub".** That is not how Chronicle is set up, so close
  it. Setup deploys from the copy's folder, and Fly.io needs no access to your GitHub.
- **No card on the account.** Fly.io's trial stopped the machine 5 minutes after each start, and
  `fly logs` showed "Trial machine stopping". Chronicle's machine is meant to be always on, so the
  account needs the card.
- **A region Fly.io does not have,** such as a slip of the keyboard. The app is made, Fly.io refuses
  the volume, and setup says that the region is not kept. Run the same line again: nothing made is
  made twice, and it asks for the region again.
- **Ctrl+C at one of its questions** printed a long Python error. Nothing is harmed by it. Run the
  line again. It now says so in one line instead, `chronicle: stopped by Ctrl+C`.
- **Fly.io moved the machine twice in its first hour.** Each move gave the volume a new id, and for
  a while Fly.io's dashboard counted the old ones too: it showed 6 GB for the one 2 GB volume. The
  store was whole each time. `fly volumes list --app NAME` shows the volume in use.
  [Set it up on Fly.io](cloud.md#set-it-up-on-flyio) says why it happens, and how to see the
  volumes left behind.
- **Adding the connector at claude.ai, Claude said it "Couldn't check" the server.** Choose
  **Continue anyway**, then **Sign in now** and **Register automatically**
  (see [Connect Claude](cloud.md#connect-claude)).
- **Windows: the first session after a cold start was slow.** Before a fix, a session's start gave
  up after 15 seconds while the service was still starting, and that session opened with no journal.
  A start now waits up to 25 seconds, and took about 8 on that computer. If a session opens with no
  journal, start another.
- **Codex was signed out,** and the guided setup stopped with "Missing bearer or basic
  authentication in header". Sign in to Codex first.
- **Codex offered its own Windows sandbox setup,** and an Enter meant for something else accepted
  it. That question is Codex's, not Chronicle's, and Chronicle needs neither answer. Read what Codex
  asks before you press Enter.

### Check that it works

1. Start a new session in your agent, in any project folder.
2. Ask it:

   ```text
   Write a checkpoint to Chronicle that says "tester check", then read the journal back to me.
   ```

   It should show the checkpoint it just wrote.
3. With both agents connected, start a new session in the other one and ask it to read Chronicle's
   journal. It should show the same checkpoint.
4. In a terminal, in the copy's folder, run the setup tool's `status`:

   ```bash
   python3 skills/setup/chronicle_setup.py status
   ```

   On Windows, `python` or `py -3` in place of `python3`. It says what is set up, whether the service
   answers, and which of your agents is connected. An agent can run the line for you, in a session
   started in the copy's folder. Asking a session to "check Chronicle" may not run it: the setup skill
   comes with the plugin, and an ordinary Claude Code session does not have it.
5. On your own computer, setup printed a line after "The journal in a browser:". Run it in your
   terminal as it was printed, with the `& ` in front if setup put one there, and the journal page
   opens in your browser, signed in.

### When something goes wrong, what to send Jake

Stop where it went wrong. You do not need to find the cause, and you should not let your agent try
other ways round that change your settings by hand. If you are one of the three testers Jake asked,
send him these, the way you already talk with him. Anyone else puts them in an issue in the public
repository:

1. **Which setup:** on your own computer, or in the cloud at Fly.io.
2. **Your computer:** Windows or a Mac, and its version.
3. **Your agent and its version:** what `claude --version` or `codex --version` prints.
4. **The step you were on,** by its heading and number in this guide.
5. **What was on the screen:** the text setup printed, or your agent's own message, copied as text
   from the first line of that step to the last. Setup's own lines never hold the token. What the
   line in your own terminal printed also shows your Fly.io account's email and your app's name:
   leave either out if you would rather, and both out of an issue.
6. **What `status` says.** Run it yourself from the copy's folder, or have an agent, in a session
   started in that folder, run this line and show you what it printed:

   ```bash
   python3 skills/setup/chronicle_setup.py status
   ```

   On Windows, `python` or `py -3` in place of `python3`.
7. **For an install that stopped while it fetched Chronicle's packages:** the last 30 lines of
   `setup.log`, in the store folder. It holds one thing only: the command that installed the packages,
   and what that command printed. Everything else setup printed was on your screen, which is item 5.
8. **For the local setup,** since no person has run it before you: say also what the agent asked
   you and what you answered, whether a new session opened with the journal, and what step 2 of
   [Check that it works](#check-that-it-works) showed.

The store folder is `.chronicle` in your home folder, unless you named another.

Never send any of these, to Jake or to anyone, and never paste them into a session. This holds most of
all for an issue, which anyone can read:

- **The token:** the line in `local-token`, the password in your keychain, or anything
  `printenv CHRONICLE_TOKENS` printed.
- **The store, or any copy of it:** `chronicle.db` and every file in `backups`. They hold your whole
  journal and every conversation copy.
- **`sign-in.html`,** or a sign-in link.
- **Your agents' own settings files,** or the copies Chronicle kept of them beside them, whose names
  end in `.before-chronicle`. They can hold other secrets of yours.
- **A picture of a page that shows a secret's value,** such as Render's **Environment** page with
  the eye button pressed.

Jake may ask for more, such as the end of `local.log` in the store folder, the service's own log.
Chronicle never writes the token there. Read what you send first, and leave out what you would rather
keep.

If the token did get out, into a session or a picture, tell Jake that it happened, never the token
itself. At Fly.io, the line you ran in your own terminal makes a new one when `--new-token` is added
to it (see [Claude Code and Codex](cloud.md#claude-code-and-codex)).

A security problem, such as the token showing where it should not, never goes in an issue. The three
testers tell Jake. Anyone else reports it privately: the **Security and quality** tab on the public
repository's page, then **Report a vulnerability**.

### Update, back up and remove

- **Update.** Fetch the code again into a folder of its own, and leave the older folder where it is.
  With Git, name the new folder at the end of the line from [Get the copy](#get-the-copy):

  ```bash
  git clone https://github.com/Antaris-Analytics-LLC/Parsica-Chronicle Parsica-Chronicle-2
  ```

  Without Git, unpack the new ZIP into a new folder. Start your agent in the new folder: Claude Code
  as in step 1 of [The local setup, step by step](#the-local-setup-step-by-step), Codex as a new
  session there. In Codex, do not run steps 1 and 2 again. The plugin Codex has stays the older
  copy's, and the words below send your agent past it, to the skill and the setup tool in the new
  folder. Whether Codex takes a second copy's plugin in place of the first has not been tried. Paste:

  ```text
  Update Chronicle on this computer from the copy in this folder. I am one of its first testers. Before you run anything, read docs/testers.md in this folder, the part headed "For your coding agent", and follow it.
  ```

  It keeps the store, the token and every answer you gave. In Claude Code, your agent may say that
  the plugin and the program are different versions: that is the update you are about to ask for. No
  one has run an update from a second copy yet, so tell Jake what happened. At Fly.io, the code that
  runs in the cloud is updated by the line you ran in your own terminal, run again with the new
  folder after `--code`: it asks whether to deploy that copy, and `y` deploys it
  (see [Updates in the cloud](cloud.md#updates-in-the-cloud)).
- **Back up.** On your own computer the service makes copies by itself, as you chose
  (see [Backups](local.md#backups)). For a Chronicle in the cloud, `chronicle cloud backup` saves a
  whole, checked copy on your computer (see [Copies in the cloud](cloud.md#copies-in-the-cloud)).
- **Remove.** Start your agent in the copy's folder, as for setup, and ask it to remove Chronicle, or
  run `python3 skills/setup/chronicle_setup.py remove` there yourself. On Windows, `python` or
  `py -3` in place of `python3`. It takes Claude Code's and Codex's connections and the hooks away,
  and on your own computer it stops the service. It never deletes your store. In Codex, the plugin
  itself is removed with `/plugins`.
- **End the app at Fly.io.** `fly apps destroy NAME`, with your app's name, removes the app with its
  machine, its volume and the store on it, and ends what it costs. This is the one step that deletes
  your store in the cloud. It is yours alone to run, in your own terminal: Chronicle never runs it,
  and your agent should not. Save a copy first if you want to keep what is in it.

### For your coding agent

This part is for the Claude Code or Codex session a tester asked to set Chronicle up. The setup skill,
`skills/setup/SKILL.md` in this copy, says what to ask and what to run. Follow it, with these rules on
top. Where a rule here and the skill differ, this one stands on a tester's computer.

1. **Read the skill first, the one in this copy:** `skills/setup/SKILL.md` in the copy's folder,
   the folder that holds `README.md` and this guide's `docs` folder. Open that file and follow it as
   written, also when a plugin handed you a skill already: the plugin's may be an older copy's, as it
   is in Codex after the tester fetches a newer one.
2. **Run the setup tool that is in this copy,** `skills/setup/chronicle_setup.py` in the copy's
   folder, by its full path, for every install, update, status and remove. Where the skill writes
   `${CLAUDE_SKILL_DIR}`, or says to use the folder its own file was read from, use `skills/setup` in
   the copy's folder. A plugin's own cached copy of the tool installs the code it was cached with,
   which is the older code after the tester fetches a newer one.
3. **When you are Claude Code, add `--claude-hooks` to the install line.** On a tester's computer
   Claude Code's Chronicle plugin is loaded for one session at most, so it cannot bring the hooks to
   later sessions. `--claude-hooks` writes them into Claude Code's own settings, and setup keeps that
   answer. In Codex, the skill already adds it when the person says yes to Claude Code.
4. **Never show, copy, print, read or ask for the token.** Never run `chronicle cloud setup`
   yourself: hand the person the line that install prints, and say why. Never ask them to paste what
   that line printed into the session. Hand over every line as setup printed it: on Windows, setup
   puts `& ` in front of a line that begins with a quotation mark, as PowerShell needs, so keep it,
   and never add a second one.
5. **Never turn on Chronicle's background work** during setup.
6. **Install nothing but Chronicle.** When Python 3.12 or newer is missing, tell the person exactly
   what setup said to install, and wait. Never run setup with sudo.
7. **Use this copy only.** Do not fetch Chronicle's code from anywhere else.
8. **Say what each step did, in plain words,** and that Chronicle's tools and the journal come with
   new sessions, not this one.
9. **When a step fails, stop.** Do not edit Claude Code's or Codex's settings by hand, and do not try
   another way round. Show the person what the tool printed, and help them gather what
   [When something goes wrong, what to send Jake](#when-something-goes-wrong-what-to-send-jake) lists,
   and nothing that section says never to send.
