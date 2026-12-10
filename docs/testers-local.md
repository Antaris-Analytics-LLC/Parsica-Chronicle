# For Chronicle's first testers: on this computer

One of Parsica Chronicle's documents. The [README](../README.md) has the short version, and [the index](index.md) lists them all.

## On this computer

Your journal lives on your own computer: free, and nothing leaves it while the
[background work](background.md) is off. Claude Code and Codex on this computer reach it. Claude on
the web, your phone and ChatGPT do not: for them, choose the cloud, in
[Set it up](testers.md#set-it-up).

**You don't have to do this alone.** Ask your agent about any step, in your own words. Or ask Claude
or ChatGPT, in a chat, to read this page and walk you through it. Paste this there:

```text
Read https://github.com/Antaris-Analytics-LLC/Parsica-Chronicle/blob/main/docs/testers-local.md, the guide to setting up Chronicle on my own computer, and walk me through it one step at a time, in plain words. Never ask me for my token.
```

Never paste your token into a chat or a session.

### Set it up on this computer

You need Claude Code or Codex, signed in, on your own computer. Chronicle runs on Python 3.12 or
newer: if that is missing, your agent says what it will run to install it, runs it, and walks you
through any step that is yours, such as a password.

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

Stuck? Ask your agent, in your own words. [If you get stuck](testers.md#if-you-get-stuck) has a
message to paste.

## Sources

- [For Chronicle's first testers](testers.md): the cloud, updating and removing, what to send Jake
  when something goes wrong, and the rules your coding agent follows.
- [Chronicle on your own computer](local.md): the service on this computer, its pages in a browser,
  and its backups.
- [Chronicle's background work](background.md): what it does and sends, and what it costs, if you
  switch it on.
