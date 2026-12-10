# For Chronicle's first testers: at Fly.io

One of Parsica Chronicle's documents. The [README](../README.md) has the short version, and [the index](index.md) lists them all.

## At Fly.io

Your journal lives in a Fly.io account of your own, and Claude on the web, your phone and ChatGPT
reach it too.

**You don't have to do this alone.** Ask your agent about any step, in your own words. Or ask Claude
or ChatGPT, in a chat, to read this page and walk you through it. Paste this there:

```text
Read https://github.com/Antaris-Analytics-LLC/Parsica-Chronicle/blob/main/docs/testers-fly.md, the guide to setting up Chronicle at Fly.io, and walk me through it one step at a time, in plain words. Never ask me for my token.
```

Never paste your token into a chat or a session.

### Set it up on Fly.io

`chronicle cloud setup` makes it for you from your own terminal, with Fly.io's own tool, `fly`: the
app, its volume and its token. Fly.io's dashboard offers "Launch from GitHub": that is not how
Chronicle is set up, so close it. Setup deploys from a folder on your computer, and Fly.io needs no
access to your GitHub repositories for it. You need a Fly.io account with a card on it, and Claude
Code or Codex, signed in, on your own computer. Chronicle runs on Python 3.12 or newer: if that is
missing, your agent says what it will run to install it, runs it, and walks you through any step that
is yours, such as a password.

Without a card, a Fly.io account is on Fly.io's trial: every machine is stopped 5 minutes after it
starts (`fly logs` shows "Trial machine stopping"), and the trial ends after 7 days, or sooner once
its one-time $1 of credit is used. Chronicle's machine is meant to be always on, so it needs the
card. With a card, Fly.io's Free plan gives $5 of use a month, which covers Chronicle's machine and
volume, about $2.49 a month. Those are Fly.io's terms in December 2026; its [Free
plan](https://docs.fly.io/about/free-plan) page has today's. `fly` cannot tell whether an account
has a card, so setup says this before it makes anything. Billing, in Fly.io's dashboard, shows it.

1. **Paste this into a new session on your own computer:**

   ```text
   Connect this computer to a Chronicle of my own in the cloud, at Fly.io. I am one of its first testers. Do each step for me that you are allowed to, tell me in plain words what you are doing, and ask me when you need an answer. Download Chronicle's code from https://github.com/Antaris-Analytics-LLC/Parsica-Chronicle and from nowhere else, into a folder named Parsica-Chronicle in my home folder. Before you run anything from it, read docs/testers.md in that folder, the part headed 'For your coding agent', and follow it.
   ```

   If `fly` is not on your computer yet, your agent says what it is and installs it. On Windows,
   Fly.io's installer puts `flyctl.exe` in `$HOME\.fly\bin` and adds the folder to the PATH of new
   windows only (the PATH lists where a terminal finds commands). Chronicle's setup uses `fly` or
   `flyctl`, whichever is there, and finds it where Fly.io's installers put it, so setup needs no new
   window. For the `fly` commands you type yourself, open a new PowerShell window, or run this line
   in the same one:

   ```powershell
   $env:Path += ";$HOME\.fly\bin"
   ```

   With a Python virtual environment in that window, run that line after activating it, and again
   after each later `Activate.ps1`, which puts back the PATH of its first activation. Check it with
   `flyctl version`. Where `fly` is not found, type `flyctl`: it is the same tool.
2. **Answer its questions.** If yours already runs at Fly.io, made from another computer, say so:
   nothing new is made then. It ends with one line for you, under the words "One step is yours, in
   your own terminal". Your agent does not run that line, and must not: it makes your token, or asks
   for it, and the token must never pass through a conversation.
3. **Open a terminal of your own** (see [If a step needs a terminal](testers.md#if-a-step-needs-a-terminal)),
   and run the line as setup printed it. On Windows it may begin with `& `: that is part of the line.
   First it asks "Make a new one?", since a new Chronicle is a paid machine on your Fly.io account:
   type `y`, then Enter. Enter alone makes nothing. If `fly` is not on your computer, it stops next
   and prints the line that installs it: run that one, then the same line again. It shows which
   Fly.io account this computer is signed in to, by its email, or signs you in to Fly.io in your
   browser, and says what the card is for. **If yours already runs,** made from another computer,
   and it asks "Make a new one?", answer no, and tell your agent so, rather than run the line it
   prints then. The line your agent gives you for that asks whether your Chronicle is running (type
   `y`), then for its address, `https://NAME.fly.dev` with your app's name, and the token: then go
   on at step 5.
4. **It asks for a name and a region.** The name is also your address, `https://NAME.fly.dev`, and
   Enter takes the one it offers. The region, by its three letters, is where your Chronicle and its
   store live, and it never chooses one for you. Then it makes the app, its 2 GB volume, Fly.io's
   word for a disk, and the token, gives the token to Fly.io as the app's secret, and deploys the
   code, which Fly.io builds on its own machines: a few minutes the first time.
5. **When your address answers and takes the token, your computer is connected.** Where the line
   ends with lines that connect Claude Code and Codex, run none of them: your agent's install has
   made those connections already. Start a new session in your agent: it opens with the journal. For
   Claude on the web, your phone and ChatGPT, see [Connect Claude](cloud.md#connect-claude) and
   [Connect ChatGPT](cloud.md#connect-chatgpt): each asks for the token once.

- **The token** is made on your computer and never shown. It is kept there, in the file or the
  keychain you chose. Fly.io keeps it as a secret of your account and never shows it again.
  [Copying the token](cloud.md#copying-the-token) says how to copy it without a session seeing it.
- **One machine, always on.** The store is one file on one volume, and a volume belongs to one
  machine. It is never stopped while idle, since a session's hook waits only a second or two for the
  journal. On an account with no card, Fly.io's trial stops it all the same, 5 minutes after each
  start, and a request wakes it again a few seconds late.
- **A step that stops** says what `fly` said and what to do. Run the same line again: nothing made
  is made twice, and it goes on from the step that stopped. A region Fly.io does not have, such as a
  slip of the keyboard, is asked for again. `fly platform regions` lists every region.

Stuck in the terminal? Tell your agent what it says, in your own words, and never paste in anything
that shows the token. [If you get stuck](testers.md#if-you-get-stuck) has a message to paste.

## Sources

- [For Chronicle's first testers](testers.md): the other two ways, updating and ending the app at
  Fly.io, what to send Jake when something goes wrong, and the rules your coding agent follows.
- [Chronicle in your own cloud account](cloud.md): Claude, ChatGPT, copying the token, copies, the
  shell and updates.
- [Chronicle in your own cloud account: the details](cloud-details.md): updating at Fly.io by hand,
  and what was checked.
