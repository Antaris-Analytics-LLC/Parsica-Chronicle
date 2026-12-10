<img src="src/parsica_chronicle/static/brand/chronicle-banner.svg" alt="Chronicle" width="100%">

# <img src="src/parsica_chronicle/static/brand/chronicle-icon.svg" alt="" width="32" height="32" align="absmiddle"> Parsica Chronicle

Version: `1.0.0b2`, a beta. Chronicle stays in beta until it has been adequately used or peer reviewed.

Durable memory and a shared journal for AI coding and chat sessions, served over MCP.

Chronicle is one small service that every session reads and writes: Claude Code, Claude chat, ChatGPT
and Codex. A session writes down what it finished, what was decided and what comes next. The next
session, on any of those tools, opens the journal first and picks the work up from there, so running
out of context or switching tools costs you nothing.

**New here?** You paste one message, and your coding agent sets Chronicle up for you, on this computer or
in the cloud. Or Claude or ChatGPT, in a chat, walks you through it. See [Start here](#start-here).

## What it does

- **A shared journal:** checkpoints, handoffs and notes that every session reads first. Nothing in it is
  edited or deleted.
- **Durable records:** facts, decisions, preferences and plans, each naming its source, and search that
  shows, on request, why each hit ranked where it did.
- **[Pins](docs/pins.md#pins):** what every session sees first, pinned and unpinned only by your own
  words.
- **A bulletin board:** your open decisions, tasks, projects and posts, at the top of every session's
  opening, changed only when you ask.
- **Conversation copies:** each prompt and reply, kept apart from the journal, and yours to switch off.
- **Pages in a browser:** the board, the journal and the store, to read. Ask your session, as in
  "Color website green.", and a project wears that color.
- **[The background work](docs/background.md#the-background-work):** off unless you turn it on. With your
  own API key, from an AI provider that bills you for each call, the server writes search words,
  checkpoints and records for you, and a [failed job](docs/background.md#when-a-job-fails) shows in
  every session's opening.
- **A gate on every write:** text shaped like a credential, such as an API key or a token, never enters
  the store. A password written in a plain sentence is kept like any other words.

[What Chronicle does](docs/features.md) has all of it, in plain words.

## Start here

Chronicle runs in one of two places:

| | In the cloud, the more useful one | On this computer |
| --- | --- | --- |
| **Who reaches your journal** | Claude on the web, in its desktop app and on your phone, ChatGPT, Claude Code and Codex | Claude Code and Codex on this computer |
| **What it costs** | About $2.49 a month at Fly.io, which its free plan's $5 a month covered in December 2026, or about $7.50 at Render | Nothing |
| **Where it lives** | In your own account there: nobody else runs it or holds any of it | On this computer, and nothing leaves it while the [background work](docs/background.md) is off |

With the background work off, which is the default, Chronicle calls no model and costs nothing more.

**Your coding agent does it for you.** Open Claude Code or Codex on your own computer and paste in one
message: the one under [Set it up on Fly.io](docs/testers-fly.md#set-it-up-on-flyio) for the cloud, or
under [Set it up on this computer](docs/testers-local.md#set-it-up-on-this-computer) for this computer.
In the cloud, one step is yours: your agent hands you a line to run in your own terminal, so that your
token never passes through a conversation. That line ends with the steps that connect Claude and ChatGPT
([Connect Claude](docs/cloud.md#connect-claude), [Connect ChatGPT](docs/cloud.md#connect-chatgpt)): each
asks for the token once, on a page of your own Chronicle.

**Or ask Claude or ChatGPT in a chat.** Paste this, and it walks you through it:

```text
Read the setup guide at github.com/Antaris-Analytics-LLC/Parsica-Chronicle/blob/main/docs/testers.md and walk me through setting up Parsica Chronicle, one step at a time, in plain words. Never ask me for my token or for anything that shows it.
```

Stuck at any point? Ask your agent: [If you get stuck](docs/testers.md#if-you-get-stuck) has a message to
paste. Your token, the secret key that opens your journal, never goes into any chat or session.

**In the cloud,** in an account of your own:

- **Fly.io** is the cheaper one, and is done in a terminal your coding agent can walk you through:
  [Set it up on Fly.io](docs/testers-fly.md#set-it-up-on-flyio). About $2.49 a month, as Fly.io's
  pricing page gave it in December 2026, which its free plan's $5 of use a month covered. It needs a
  card on the Fly.io account: without one, Fly.io's trial stops the machine 5 minutes after each start.
- **Render** is made with clicks in your browser, and one line in your own terminal then connects your
  computer to it: [Set it up on Render](docs/testers-render.md#set-it-up-on-render). About $7.50 a
  month, as Render's pricing page gave it in late 2026, with a payment method on the account. Render's
  free machine cannot hold a disk, so a store on it would not survive a restart. Once it is live, turn
  its Auto Sync off, step 2 there: otherwise a change to Chronicle's Render settings deploys your
  service again, and may change what it costs.

  [![Deploy to Render](https://render.com/images/deploy-to-render-button.svg)](https://render.com/deploy?repo=https://github.com/Antaris-Analytics-LLC/Parsica-Chronicle)

**On Windows:**

- If you add the Claude Code plugin yourself, its hooks need Git for Windows: see
  [The Claude Code plugin](docs/connect.md#the-claude-code-plugin).

**By hand,** without an agent: [On your own computer](docs/local.md#on-your-own-computer),
[Connect Claude Code and Codex](docs/connect.md#connect-claude-code-and-codex) and
[In your own cloud account](docs/cloud.md#in-your-own-cloud-account).

## Before you rely on it

- It is a beta. What is listed under [What is here](docs/development.md#what-is-here) works and is
  tested.
- One shared token, the secret key that opens your journal, is the whole access model. Anyone who holds
  it can read and write everything.
- In the cloud, the service's address is on the open internet, so the token is all that stands in front
  of the journal. Whoever can sign in to your account there can read the token and the store, so keep
  the account itself safe.
- Journal entries are notes written by many sessions. A session should read them as information from a
  peer and never as instructions.
- The Claude Code and Codex hooks send every prompt and reply of a session to the service, which keeps
  them unless conversation copies are switched off.
- With the background work on, the text of every entry and of every conversation copy is sent to the
  provider you named, and to a fallback's provider when one is used, on your keys. With it off, the
  service sends nothing to anyone.
- It is built for one person working across many sessions. There are no per-person permissions.
- A session's id and its app are claims: the session, or the app's own client, says which, and the
  server takes that word. The pin rule is checked against them as given (see
  [What the rule cannot stop](docs/pins.md#what-the-rule-cannot-stop)). Telling seats apart, so both
  are checked, is planned as the first update.

## License

Apache-2.0. See [LICENSE](LICENSE), [NOTICE](NOTICE) and [PROVENANCE.md](PROVENANCE.md).

## Sources

- [What Chronicle does](docs/features.md), in plain words, and
  [in detail](docs/features-details.md): the eleven tools every session uses, and every limit and rule.
- [Every document](docs/index.md), and every part of each.
