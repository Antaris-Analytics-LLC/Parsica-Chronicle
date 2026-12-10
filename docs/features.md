# What Chronicle does

One of Parsica Chronicle's documents. The [README](../README.md) has the short version, and
[the index](index.md) lists them all.

## What it does

Chronicle is the memory your AI sessions share. A session is one conversation with Claude Code, Codex,
Claude or ChatGPT. Every session reads and writes the same store, the one database that holds all of
this, on your own computer or in your own cloud account. On your own computer, Claude Code and Codex
reach it. In the cloud, Claude and ChatGPT do too.

**Your session does it for you.** Ask in your own words, as in "Remember this." or "Add a task to the
board: check last week's backups." To have any of it explained, paste this into Claude or ChatGPT:

```text
Read github.com/Antaris-Analytics-LLC/Parsica-Chronicle/blob/main/docs/features.md and explain, in plain words, what Parsica Chronicle does and how I ask for each part. Never ask me for my token.
```

Your token, the secret key that opens your journal, never goes into any chat or session.

- **The journal.** Where sessions leave word for each other. A checkpoint says what a session finished,
  decided or ruled out, what is still open, and what comes next. A handoff is for the session that takes
  over. A note is a message to another session or project, with a
  [status](features-details.md#a-notes-status). Nothing in the journal is edited or deleted.
- **Records.** What stays true from one session to the next: facts, decisions, preferences,
  references, plans, and anchors (a claim and its outcome in one line). "Remember this." writes one.
  Each says where it came from: you said it, it was checked, or the model inferred it. A correction is
  a new record, and the old one stays, marked as history.
- **[Search](features-details.md#records-and-search).** Finds records and journal entries by their
  words, and on request shows why each one ranked where it did.
- **[Pins](pins.md#pins).** What every session sees first. Only your own words pin or unpin: "Pin it."
  in a message of its own, in Claude Code or Codex with conversation copies on. In Claude or ChatGPT, a
  session can only suggest a pin.
- **[The board](features-details.md#the-board).** Your open decisions, tasks, projects and posts, at
  the top of every session's opening. A session changes it only when you ask.
- **[Conversation copies](features-details.md#conversation-copies).** Claude Code and Codex send each of
  your prompts and each reply to Chronicle through its hooks, the small helpers that hand each session
  the journal. Chronicle keeps them apart from the journal. You can switch them off, which also stops
  pinning. Type `#nokeep` in a message to keep that one out, or `#no-session` to keep the whole
  session's copies out, those already kept included.
- **[Pages in a browser](features-details.md#the-pages-in-a-browser).** The board, the journal and the
  store, to read and search. Nothing on them can change the store. On your own computer, run the line
  setup printed after "The journal in a browser:", which your agent can give you again: they open
  signed in. In the cloud, open your service's address and sign in with any name and your token as the
  password ([Copying the token](cloud.md#copying-the-token) says where it is).
- **[Subject colors](features-details.md#subject-colors).** Ask a session, as in "Color website
  green.", and that project wears the color on the pages: yellow, orange, pink, plum, purple, blue,
  teal or green, or gray again.
- **[Which model wrote it](features-details.md#which-model-wrote-it),** kept with every entry, when
  that is known.
- **[Links](features-details.md#links-between-entries) and
  [repeats](features-details.md#repeats-in-other-words).** When a new record changes or turns around
  an older one, the two are linked, and search shows them together. The same words written twice in a
  project are kept once, and counted. A repeat in other words is kept as a record of its own.
- **A gate on every write.** Text shaped like a credential, such as an API key or a token, never
  enters the store. The gate knows shapes, not meaning: a password written in a plain sentence is kept
  like any other words.
- **[The background work](background.md#the-background-work), off until you turn it on.** With an API
  key of your own, a key from an AI provider that bills you for each call, the server writes search
  words for each entry, and checkpoints and records from your conversations. Your entries and
  conversation copies then go to that provider, and to a fallback's when one is used, and each call is
  paid. With it off, the server sends nothing to anyone. If one of its jobs fails, every session's
  opening says so.

## Sources

- [What Chronicle does, in detail](features-details.md): every tool, limit, rule and store layout
  behind this page, for looking things up.
- [Pins](pins.md#pins) and [The background work](background.md#the-background-work) have their own
  documents.
