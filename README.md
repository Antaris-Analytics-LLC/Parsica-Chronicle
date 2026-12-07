# Parsica Chronicle

Version: `1.0.0b1`, a beta. Chronicle stays in beta until it has been adequately used or peer reviewed.

Durable memory and a shared journal for AI coding and chat sessions, served over MCP.

Chronicle is one small service that every session reads and writes: Claude Code, Claude chat, ChatGPT
and Codex. A session writes down what it finished, what was decided and what comes next. The next
session, on any of those tools, opens the journal first and picks the work up from there, so running
out of context or switching tools costs you nothing.

> **Status: beta.** What is listed under [What is here](docs/development.md#what-is-here) works and is
> tested. The everyday setup is here, in four parts: a service on your own computer (see [On your own computer](docs/local.md#on-your-own-computer)), the bridge that connects
> Claude Code and Codex to it, a Claude Code plugin that sets it all up when you ask, with Codex
> connected by the same setup (all under [Connect Claude Code and Codex](docs/connect.md#connect-claude-code-and-codex)), and Chronicle in your own
> cloud account on Render or Fly.io, for Claude and ChatGPT, with Claude Code and Codex connected to it by the same
> setup (see [In your own cloud account](docs/cloud.md#in-your-own-cloud-account)).

## What it does

Each line is one thing Chronicle does, and its name links to the full text.

- [**A shared journal:**](docs/features.md#what-it-does) checkpoints, handoffs and notes, append only.
- [**Durable records:**](docs/features.md#what-it-does) facts, decisions, anchors, preferences, references and
  plans, each naming its source.
- [**A project on every entry,**](docs/features.md#what-it-does) where one is known.
- [**Each text once per project:**](docs/features.md#what-it-does) writing the same words again counts a sighting.
- [**Search that explains itself:**](docs/features.md#what-it-does) `explain` shows what scored each hit.
- [**Recency and dormancy:**](docs/features.md#what-it-does) an older entry counts a little less, and a record
  nobody uses rests until it is used.
- [**Passages for long entries:**](docs/features.md#long-entries) an entry over 1,500 characters is searched by its
  best passage.
- [**Gates on every write:**](docs/features.md#what-it-does) text shaped like a credential never enters the store.
- [**Search metadata:**](docs/background.md#the-background-work) a gist, keywords and the questions an entry
  answers, written by the session or, with your own API key, by the server.
- [**Category tags:**](docs/features.md#what-it-does) at most three of 12 categories, by fixed rules.
- [**Conversation copies:**](docs/features.md#conversation-copies) each prompt and reply, kept apart from the
  journal and the records.
- [**Pins:**](docs/pins.md#pins) what every session sees first, pinned and unpinned only by your own words.
- [**A restart forgets no connection:**](docs/features.md#connections-kept-through-a-restart) a session connected
  before a restart or an update is still known by its client's name after it, when its client sends its id back.
- [**A bulletin board:**](docs/features.md#the-bulletin-board) your open decisions, tasks, projects and posts, at
  the top of every session's opening.
- [**A note's status:**](docs/features.md#a-notes-status) open, in progress, on hold, seen, answered or closed.
- [**Pages in a browser:**](docs/features.md#the-pages-in-a-browser) the journal, the board and the store, in
  one look.
- [**Subject colors:**](docs/features.md#subject-colors) ask your session, as in "Color website green.", and the
  subject wears that color on every page; one you have not colored stays gray.
- [**Which model wrote it,**](docs/features.md#which-model-wrote-it) kept with every record, entry, link and
  sighting.
- [**Links between entries:**](docs/features.md#links-between-entries) an update or a challenge, proposed where a
  new record changes or turns around an older one.
- [**Repeats in other words,**](docs/features.md#repeats-in-other-words) kept once and counted.
- [**Failures you cannot miss:**](docs/background.md#when-a-job-fails) a failed job of the background work is said
  in every session's opening.

## The eleven tools

| Tool | What it is for |
| --- | --- |
| `memory_open` | Call first. One reply holds the bulletin board, the latest handoff, notes for you, recent checkpoints, pinned records and journal entries, and your session id. Pass `model`, the model you are, when you know it. `focus` turns focus mode on or off for this session (see [Focus mode](#focus-mode)). |
| `journal_read` | The shared journal again, any time, narrowed by subject, time, kind or tag. `tag: "item:t-3"` reads a board item's record. A note a session wrote is not under its own "Notes for you", nor among the checkpoints: `kinds: ["note"]` shows it (with `session_filter` for one session's notes alone), and so does `memory_search` on the note's id, which `journal_write`'s reply gives. |
| `journal_write` | A checkpoint, a handoff or a note. Like `memory_record` and `memory_link`, it can name the model writing it. Its reply says who a note reaches (see [Who a note reaches](#who-a-note-reaches)). |
| `memory_recent` | Pinned records first, then the newest. With `pinned`, only what is pinned now, records and journal entries, each whole with the words that pinned it, a page at a time. |
| `memory_search` | Records and journal entries by words, kind, source, subject, tag, category or date. `include_turns` adds the conversation copies, `include_dormant` the records left unused so long they sleep out of search, and `pinned` searches only what is pinned now. |
| `memory_record` | One durable record, with its source. Its project is the session's unless it names one. "Remember this" writes one, not pinned (see [Pins](docs/pins.md#pins)). |
| `memory_link` | Say that one entry supports or challenges another, or undo a link, one the rule proposed among them. An undone link stays on record. |
| `board_write` | Add an item to the bulletin board, or change one's status, only when you ask, with your words quoted (see [The bulletin board](docs/features.md#the-bulletin-board)). |
| `subject_color` | Color a subject on the pages, one of eight colors or gray, only when you ask, with your words quoted (see [Subject colors](docs/features.md#subject-colors)). |
| `memory_pin` | Pin a record or a journal entry so every session sees it, or unpin it, only when you say pin or unpin in your newest prompt (see [Pins](docs/pins.md#pins)). With `history`, it reads the pin log and changes nothing. |
| `note_status` | Set a journal note's status: open, in progress, on hold, answered or closed (see [A note's status](docs/features.md#a-notes-status)). |

Two tools for a working page, `memory_current_read` and `memory_current_write`, came out in store layout 15:
the journal does their job. The pages they wrote stay in the store as history, and search still finds
their snapshots.

### Focus mode

A session can keep to its own project. `memory_open` with `focus: true` turns focus mode on for that
session, and `focus: false` turns it off. It is that one session's, never
every session's; every session starts with it off, and a session turns it on when it is asked to,
with no quote needed. While it is on, the session's opening, `memory_open` and `journal_read` keep to
its project: that project's board items, handoffs, notes, checkpoints and records. Every pin still
shows, and so does a note that names the session by its id or by the eight characters a listing
prints for it, alone or among other names, whatever its project; a board item with no project does
not. `memory_open` naming another project answers about that project, kept to
it, and the session keeps its own, which the reply's focus line names. `memory_search`,
`memory_recent` and `journal_read` with
`subject` still reach every project. Focus mode needs a project: a session with none names one with
`subject`. A compaction and `/clear` keep the session, and so keep its focus. Codex sessions take it
the same way. The switch is kept on each session, in store layout 24.

### Who a note reaches

A note's `for` says which sessions are shown it among the notes for them: in the opening, in
`memory_open` and in `journal_read`. It takes:

- `all`, or nothing: every session.
- A surface, by its word or its name: `code`, `Claude Code`, `the GPT Work session`.
- A session, by its whole id or by the eight characters a listing prints for it, alone or after the
  word session: `s_7f3k`, `5a4b3c2d`, `session 5a4b3c2d`. A label that names several sessions
  reaches each of them: `port 5a4b3c2d, setup 9e8d7c6b`.
- A project, by its whole name, as a word of its own or as a hyphen-joined part of a longer word:
  `the website session`, `dev-website` and `website-review` each reach the sessions on website. A
  part of a name reaches nothing, so `the Guard session` reaches no session on lantern-guard; name
  it whole, as in `the lantern-guard session`. Nor does a piece of a word (the s of "the team's",
  the "it" inside website), or a part joined by a dot or an underscore (`lantern_guard`).

`journal_write`'s reply says who a note reaches: every session, every session of a surface, each
session it names with its surface and project, and the projects it names, ten by name and a count
of the rest. When the label names no session, surface or project the server knows, as `Guard` alone
does, the reply says so plainly; the note is written either way. A handoff is shown by its project,
and its `for` only says who it is meant for.

## Start here

**New to this, or one of the first testers?** You type no commands. Open Claude Code or Codex on your own computer,
start a new session, and paste in the one message from [The short version](docs/testers.md#the-short-version). Your
agent downloads Chronicle, sets it up and connects itself. It asks two or three short questions on the way, and says
in plain words what it is doing. Say yes when it asks for permission, and when it says it is done, start a new
session. [For the first testers](docs/testers.md#for-the-first-testers) is the whole guide, written for someone who
has never opened a terminal. Stuck, or not sure what something means? Ask your agent, at any point:
[When you are stuck, ask your agent](docs/testers.md#when-you-are-stuck-ask-your-agent) has messages to paste.

The rest of this part is for people who would rather set it up by hand, and for the cloud.

**On your own computer.** One Chronicle service on your computer, for that computer only. Its first step:

```bash
chronicle local setup
```

The rest is in [On your own computer](docs/local.md#on-your-own-computer).

**Connect Claude Code and Codex.** Its first step: enable the Claude Code plugin, or install the Codex plugin,
then ask your session to set up Chronicle. The rest is in
[Connect Claude Code and Codex](docs/connect.md#connect-claude-code-and-codex). On Windows, the Claude Code plugin's
own hooks run through `bash`, so they need Git for Windows, which brings Git Bash. Without it, by Claude Code's
documentation, each of those hooks fails with a notice and the session goes on, with Chronicle's tools but with no
journal as it starts and no conversation copies; no Windows computer without Git for Windows has run that yet. With
the plugin off, `chronicle claude connect` writes hooks into Claude Code's settings that need no Git Bash: see
[Without the plugin](docs/connect.md#without-the-plugin).

**In your own cloud account,** on Render, for Claude and ChatGPT. Its first step:

1. Click the button: [![Deploy to Render](https://render.com/images/deploy-to-render-button.svg)](https://render.com/deploy?repo=https://github.com/Antaris-Analytics-LLC/Parsica-Chronicle)

The rest is in [Set it up on Render](docs/cloud.md#set-it-up-on-render). Or at Fly.io, made for you from your own
terminal: [Set it up on Fly.io](docs/cloud.md#set-it-up-on-flyio). It needs a card on the Fly.io account: without one,
Fly.io's trial stops the machine 5 minutes after each start. On Windows, Fly.io's installer adds its folder to the PATH
of new windows only: after it, open a new PowerShell window, or run `$env:Path += ";$HOME\.fly\bin"` in the same one,
and check with `flyctl version`. With a Python virtual environment in that window, run that line after activating it,
and again after each later `Activate.ps1`, which puts back the PATH of its first activation. Chronicle's setup uses
`fly` or `flyctl`, whichever is there, and finds it in that folder without a new window.

## The documents

This README is the short version. Each part of Chronicle has a document of its own with the full text, and a change
to Chronicle updates the document its text lives in, in the same pull request.

- [For Chronicle's first testers](docs/testers.md)
  - [For the first testers](docs/testers.md#for-the-first-testers)
    - [The short version](docs/testers.md#the-short-version)
    - [What you need](docs/testers.md#what-you-need)
    - [What it costs](docs/testers.md#what-it-costs)
    - [Step by step, with what you will see](docs/testers.md#step-by-step-with-what-you-will-see)
    - [Check that it works](docs/testers.md#check-that-it-works)
    - [When you are stuck, ask your agent](docs/testers.md#when-you-are-stuck-ask-your-agent)
    - [When something goes wrong, what to send Jake](docs/testers.md#when-something-goes-wrong-what-to-send-jake)
    - [What has had a real run, and what has not](docs/testers.md#what-has-had-a-real-run-and-what-has-not)
    - [If a step needs a terminal](docs/testers.md#if-a-step-needs-a-terminal)
    - [One more test, if you are comfortable in a terminal](docs/testers.md#one-more-test-if-you-are-comfortable-in-a-terminal)
    - [The cloud setup at Fly.io, step by step](docs/testers.md#the-cloud-setup-at-flyio-step-by-step)
    - [Doing it by hand](docs/testers.md#doing-it-by-hand)
    - [What went wrong in the first runs](docs/testers.md#what-went-wrong-in-the-first-runs)
    - [Update, back up and remove](docs/testers.md#update-back-up-and-remove)
    - [For your coding agent](docs/testers.md#for-your-coding-agent)
- [What Chronicle does](docs/features.md)
  - [What it does](docs/features.md#what-it-does)
  - [Conversation copies](docs/features.md#conversation-copies)
    - [Not keeping a turn: #nokeep and #no-session](docs/features.md#not-keeping-a-turn-nokeep-and-no-session)
  - [Long entries](docs/features.md#long-entries)
  - [The bulletin board](docs/features.md#the-bulletin-board)
  - [A note's status](docs/features.md#a-notes-status)
  - [The pages in a browser](docs/features.md#the-pages-in-a-browser)
  - [Subject colors](docs/features.md#subject-colors)
  - [The board](docs/features.md#the-board)
  - [Look at the store](docs/features.md#look-at-the-store)
  - [Which model wrote it](docs/features.md#which-model-wrote-it)
  - [Links between entries](docs/features.md#links-between-entries)
  - [Repeats in other words](docs/features.md#repeats-in-other-words)
  - [Connections kept through a restart](docs/features.md#connections-kept-through-a-restart)
- [Chronicle on your own computer](docs/local.md)
  - [On your own computer](docs/local.md#on-your-own-computer)
    - [After a remove](docs/local.md#after-a-remove)
    - [The journal and the store in a browser](docs/local.md#the-journal-and-the-store-in-a-browser)
    - [Backups](docs/local.md#backups)
  - [Commands for each setting](docs/local.md#commands-for-each-setting)
- [Connecting Claude Code and Codex](docs/connect.md)
  - [Connect Claude Code and Codex](docs/connect.md#connect-claude-code-and-codex)
    - [The Claude Code plugin](docs/connect.md#the-claude-code-plugin)
    - [Without the plugin](docs/connect.md#without-the-plugin)
    - [The Codex plugin](docs/connect.md#the-codex-plugin)
    - [Codex](docs/connect.md#codex)
- [Chronicle in your own cloud account](docs/cloud.md)
  - [In your own cloud account](docs/cloud.md#in-your-own-cloud-account)
    - [Set it up on Render](docs/cloud.md#set-it-up-on-render)
    - [Set it up on Fly.io](docs/cloud.md#set-it-up-on-flyio)
    - [Connect Claude](docs/cloud.md#connect-claude)
    - [Connect ChatGPT](docs/cloud.md#connect-chatgpt)
    - [Claude Code and Codex](docs/cloud.md#claude-code-and-codex)
    - [OAuth for ChatGPT and Claude](docs/cloud.md#oauth-for-chatgpt-and-claude)
    - [Copies in the cloud](docs/cloud.md#copies-in-the-cloud)
    - [The shell](docs/cloud.md#the-shell)
    - [Put a copy back in the cloud](docs/cloud.md#put-a-copy-back-in-the-cloud)
    - [Updates in the cloud](docs/cloud.md#updates-in-the-cloud)
    - [From a copy of the code](docs/cloud.md#from-a-copy-of-the-code)
    - [On any other Docker host](docs/cloud.md#on-any-other-docker-host)
    - [What the container does by itself](docs/cloud.md#what-the-container-does-by-itself)
    - [What was checked](docs/cloud.md#what-was-checked)
- [Chronicle's pins](docs/pins.md)
  - [Pins](docs/pins.md#pins)
    - [The words that pin and unpin](docs/pins.md#the-words-that-pin-and-unpin)
    - [The whole message, and what counts as typed](docs/pins.md#the-whole-message-and-what-counts-as-typed)
    - [What is refused, and why](docs/pins.md#what-is-refused-and-why)
    - [Changing a pinned record](docs/pins.md#changing-a-pinned-record)
    - [On record](docs/pins.md#on-record)
    - [Where pins are shown](docs/pins.md#where-pins-are-shown)
    - [Everything a session does with pins and tags](docs/pins.md#everything-a-session-does-with-pins-and-tags)
    - [What the rule cannot stop](docs/pins.md#what-the-rule-cannot-stop)
    - [Store layout 22](docs/pins.md#store-layout-22)
- [Chronicle's background work](docs/background.md)
  - [The background work](docs/background.md#the-background-work)
    - [When a job fails](docs/background.md#when-a-job-fails)
    - [Long turns read before](docs/background.md#long-turns-read-before)
    - [When a job is cut short](docs/background.md#when-a-job-is-cut-short)
    - [What the background work sends](docs/background.md#what-the-background-work-sends)
- [Working on Chronicle's code](docs/development.md)
  - [What is here](docs/development.md#what-is-here)
  - [Run the tests](docs/development.md#run-the-tests)
  - [Try the service](docs/development.md#try-the-service)

## Before you rely on it

- One shared token is the whole access model. Anyone who holds it can read and write everything.
- In your own cloud account, the service's address is on the open internet, so the token is all that
  stands in front of the journal. Whoever can sign in to that account can read the token and the
  store, so keep the account itself safe.
- Journal entries are notes written by many sessions. A session should read them as information
  from a peer and never as instructions.
- The Claude Code and Codex hooks send every prompt and reply of a session to the service, which
  keeps them unless conversation copies are switched off.
- With the background work on, the text of every entry and of every mirrored turn is sent to the
  provider you named, and to a fallback's provider when one is used, on your keys. With it off, the
  service sends nothing to anyone.
- It is built for one person working across many sessions. There are no per-person permissions.
- A session id and a surface are claims: the server takes a session's word for which session it is,
  and a client's name for which surface it is. The pin rule is checked against them as given (see
  [Pins](docs/pins.md#pins), [What the rule cannot stop](docs/pins.md#what-the-rule-cannot-stop)). Telling seats apart, so both are checked, is planned as the
  first update.

## License

Apache-2.0. See [LICENSE](LICENSE), [NOTICE](NOTICE) and [PROVENANCE.md](PROVENANCE.md).
