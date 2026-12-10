# For Chronicle's first testers: at Render

One of Parsica Chronicle's documents. The [README](../README.md) has the short version, and [the index](index.md) lists them all.

## At Render

Your journal lives in a Render account of your own, and Claude on the web, your phone and ChatGPT
reach it too.

**You don't have to do this alone.** Ask your agent about any step, in your own words. Or ask Claude
or ChatGPT, in a chat, to read this page and walk you through it. Paste this there:

```text
Read https://github.com/Antaris-Analytics-LLC/Parsica-Chronicle/blob/main/docs/testers-render.md, the guide to setting up Chronicle at Render, and walk me through it one step at a time, in plain words. Never ask me for my token.
```

Never paste your token into a chat or a session.

### Set it up on Render

You need a Render account with a payment method on it, and Claude Code or Codex, signed in, on your
own computer. Chronicle runs on Python 3.12 or newer: if that is missing, your agent says what it
will run to install it, runs it, and walks you through any step that is yours, such as a password.
Render's smallest paid machine and a 2 GB disk cost $7.00 and $0.50 a month, as Render's pricing
page gave them in late 2026. Render's free machine cannot hold a disk, so a store on it would not
survive a restart. The service goes in Render's Oregon region, in the United States, as the
Blueprint leaves it, and a region cannot be changed once a service is made. For another, deploy
[a copy of the code](cloud-details.md#from-a-copy-of-the-code) whose `render.yaml` names it.

1. **At Render, in your browser:** click the Deploy to Render button under
   [Start here](../README.md#start-here) in the README, and sign in if asked. Render shows what it
   will make, which it calls a Blueprint: one web service, `chronicle`, and its disk. Name the
   Blueprint if asked, and click **Deploy Blueprint**.
2. **Wait a few minutes, until the service's page says Live.** Then set **Auto Sync** to **No**:
   **Blueprints**, the Blueprint, **Settings**. Otherwise, by Render's own documentation, a push that
   changes `render.yaml` on the Blueprint's branch deploys the service again, and Render's form warns
   that such changes may change costs.
3. **Keep the service's page open.** Your address is at the top, ending in `.onrender.com`. Your
   token, which Render made for you, is `CHRONICLE_TOKENS`, under **Environment**: the eye button
   shows it, the copy button copies it. Keep it in a password manager, or wherever you keep secrets.
4. **Paste this into a new session on your own computer:**

   ```text
   Connect this computer to a Chronicle of my own in the cloud, at Render. I am one of its first testers. Do each step for me that you are allowed to, tell me in plain words what you are doing, and ask me when you need an answer. Download Chronicle's code from https://github.com/Antaris-Analytics-LLC/Parsica-Chronicle and from nowhere else, into a folder named Parsica-Chronicle in my home folder. Before you run anything from it, read docs/testers.md in that folder, the part headed 'For your coding agent', and follow it.
   ```

5. **Answer its questions.** It ends with one line for you, under the words "One step is yours, in
   your own terminal". Your agent does not run that line, and must not: it asks for your token,
   which must never pass through a conversation.
6. **Open a terminal of your own** (see [If a step needs a terminal](testers.md#if-a-step-needs-a-terminal)),
   and run the line as setup printed it. On Windows it may begin with `& `: that is part of the line.
   It asks for your service's web address: paste the one from the top of its page. Then it asks for
   the token: copy it with the copy button beside `CHRONICLE_TOKENS`, and paste it. It does not show
   as you paste, so press Enter after it. It checks both, and never shows the token. If the line
   stops, run it again: it keeps your address and token only once both check out.
7. **Where it ends with lines that connect Claude Code and Codex, run none of them:** your agent's
   install has made those connections already. Start a new session in your agent: it opens with the
   journal. For Claude on the web, your phone and ChatGPT, see [Connect Claude](cloud.md#connect-claude)
   and [Connect ChatGPT](cloud.md#connect-chatgpt): each asks for the token once.

Stuck in the terminal? Tell your agent what it says, in your own words, and never paste in anything
that shows the token. [If you get stuck](testers.md#if-you-get-stuck) has a message to paste.

## Sources

- [For Chronicle's first testers](testers.md): the other two ways, updating and ending the service at
  Render, what to send Jake when something goes wrong, and the rules your coding agent follows.
- [Chronicle in your own cloud account](cloud.md): Claude, ChatGPT, copying the token, copies, the
  shell and updates.
- [Chronicle in your own cloud account: the details](cloud-details.md): a copy of the code of your
  own, for another region, and what was checked.
