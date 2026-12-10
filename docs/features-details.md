# What Chronicle does, in detail

One of Parsica Chronicle's documents: everything behind [What Chronicle does](features.md), for looking
things up, by you or your coding agent. The [README](../README.md) has the short version, and
[the index](index.md) lists them all.

## The eleven tools

| Tool | What it is for |
| --- | --- |
| `memory_open` | Call first. One reply holds the bulletin board, the latest handoff, notes for you, recent checkpoints, pinned records and journal entries, and your session id. Pass `model`, the model you are, when you know it. `focus` turns focus mode on or off for this session (see [Focus mode](#focus-mode)). |
| `journal_read` | The shared journal again, any time, narrowed by subject, time, kind or tag. `tag: "item:t-3"` reads a board item's record. A note a session wrote is not under its own "Notes for you", nor among the checkpoints: `kinds: ["note"]` shows it (with `session_filter` for one session's notes alone), and so does `memory_search` on the note's id, which `journal_write`'s reply gives. |
| `journal_write` | A checkpoint, a handoff or a note. Like `memory_record` and `memory_link`, it can name the model writing it. Its reply says who a note reaches (see [Who a note reaches](#who-a-note-reaches)). |
| `memory_recent` | Pinned records first, then the newest. With `pinned`, only what is pinned now, records and journal entries, each whole with the words that pinned it, a page at a time. |
| `memory_search` | Records and journal entries by words, kind, source, subject, tag, category or date. `include_turns` adds the conversation copies, `include_dormant` the records left unused so long they sleep out of search, and `pinned` searches only what is pinned now. |
| `memory_record` | One durable record, with its source. Its project is the session's unless it names one. "Remember this" writes one, not pinned (see [Pins](pins.md#pins)). |
| `memory_link` | Say that one entry supports or challenges another, or undo a link, one the rule proposed among them. An undone link stays on record. |
| `board_write` | Add an item to the bulletin board, or change one's status, only when you ask, with your words quoted (see [The board](#the-board)). |
| `subject_color` | Color a subject on the pages, one of eight colors or gray, only when you ask, with your words quoted (see [Subject colors](#subject-colors)). |
| `memory_pin` | Pin a record or a journal entry so every session sees it, or unpin it, only when you say pin or unpin in your newest prompt (see [Pins](pins.md#pins)). With `history`, it reads the pin log and changes nothing. |
| `note_status` | Set a journal note's status: open, in progress, on hold, answered or closed (see [A note's status](#a-notes-status)). |

Two tools for a working page, `memory_current_read` and `memory_current_write`, were taken out in store
layout 15: the journal does their job. The pages they wrote stay in the store as history, and search
still finds their snapshots.

### Focus mode

A session can keep to its own project. `memory_open` with `focus: true` turns focus mode on for that
session, and `focus: false` turns it off. It is that one session's, never every session's; every session
starts with it off, and a session turns it on when it is asked to, with no quote needed. While it is on,
the session's opening, `memory_open` and `journal_read` keep to its project: that project's board items,
handoffs, notes, checkpoints and records. Every pin still shows, and so does a note that names the
session by its id or by the eight characters a listing prints for it, alone or among other names,
whatever its project; a board item with no project does not. `memory_open` naming another project answers
about that project, kept to it, and the session keeps its own, which the reply's focus line names.
`memory_search`, `memory_recent` and `journal_read` with `subject` still reach every project. Focus mode
needs a project: a session with none names one with `subject`. A compaction and `/clear` keep the
session, and so keep its focus. Codex sessions take it the same way. The switch is kept on each session,
in store layout 24.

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

`journal_write`'s reply says who a note reaches: every session, every session of a surface, each session
it names with its surface and project, and the projects it names, ten by name and a count of the rest.
When the label names no session, surface or project the server knows, as `Guard` alone does, the reply
says so plainly; the note is written either way. A handoff is shown by its project, and its `for` only
says who it is meant for.

## Records and search

- **Records** are facts, decisions, anchors (a claim and its outcome in one line), preferences,
  references and plans (what is to be done, with when and by whom when known). Each names its source:
  `stated` by the user, `verified` against something that can be pointed at, or `inferred` by the
  model. A correction supersedes the old record, which stays, marked as history.
- **A project on every entry, where one is known.** An entry takes its session's project (its subject)
  when the writer names none. One written before its session had a project gets it the next time the
  store opens, unless it is a record whose words are a record of that project already. An entry whose
  project is not known keeps none: no name is made up for it.
- **Each text once per project.** Within a project, the same words are one record, and writing them
  again counts a sighting of it. The same words written in a second project become that project's own
  record, so a search there finds them, linked to the first record with them as related, for browsing.
  A write with no project counts every project's records, as it always has. The store is looked at and
  the record written in one step, so two seats that write the same words at the same moment come one
  after the other: the second finds the first one's record, and counts a sighting of it or writes its
  own project's record with the link. Neither write fails. That holds for `memory_record`, for an import
  and for the background work. An enrichment that would move a record into a project where its words
  are a record already, or back to no project where they are, leaves the record where it is and writes
  everything else it found.
- **Search that explains itself.** SQLite's full-text search (FTS5) finds the candidates, and a BM25F
  ranker scores records and journal entries on one scale. `explain` shows what scored each hit and
  every rule that moved it.
- **Recency.** An entry keeps 75 to 100 percent of its score by its age, losing half of the rest every
  30 days for a journal entry or a record the background work wrote, 90 for an inferred record and 365
  for a stated or verified one. A pinned record, a preference a session recorded and a conversation
  copy keep their whole score; a preference the background work wrote fades like its other records.
  `explain` shows what age took.
- **Dormancy.** A record's strength starts at 1.0 stated or verified, 0.6 inferred and 0.4 written by
  the background work. Each sighting adds 0.1 and each use 0.2, to 1.5 at most, and it halves over the
  same half-lives since it was last seen or used. A record is used when a later entry names its id, or
  a session asks for it by its id with `memory_search`; no search is logged. Below 0.1 a record is
  dormant: left out of search unless a search asks for it (`include_dormant` on `memory_search`), still
  stored and shown in the store viewer, and woken by a sighting or a use. Unused, that takes about 2
  months for a record the background work wrote, 8 for an inferred one and 3 years for a stated one.
  Journal entries, pinned records and preferences a session recorded never go dormant.
- **Passages for long entries.** A record or journal entry over 1,500 characters is cut into passages
  of about 1,000, and the store keeps where each one starts and ends. Search scores such an entry by its
  best passage and shows that passage (see [Long entries](#long-entries)).
- **Switches.** Recency, dormancy, passages and the link order are each a switch in the ranker, all on
  in the service, measured off and on together before they were turned on; turning one off is for
  measuring what it earns.
- **Gates on every write.** Text shaped like a credential never enters the store. The same record
  written twice is counted once, and so is a near-identical rewording, unless the two differ in a
  negation or in a number.
- **Search metadata.** A one-line gist, keywords and the questions an entry answers, stored beside it
  and counted above its text, so a search in other words still finds it. By default the session that
  writes an entry writes these in the same call, with no API key and no model on the server. With your
  own API key the server can write them instead (see
  [The background work](background.md#the-background-work)).
- **Category tags.** At most three of 12 categories for each entry: code, infrastructure, data,
  security, ai, product, design, writing, business, team, incident and personal. The rules are fixed and
  need no model: two different words of a category's list in the entry, or one of its exact phrases,
  such as "pull request" or "root cause", and never one word alone or an everyday word. Tags narrow
  `memory_search` and browsing and never change how results rank. When the rules' version changes
  (categories-2 now), the store tags every entry again.
- **Store layouts.** A store's layout is the shape of its tables. A version of Chronicle that changes it
  moves a store in use to the new layout on its first start, and older code then refuses to open that
  store. Most parts below name the layout their feature came in. For this part: layout 16 brought
  plans, its first start making the records table again with the new kind, every record kept as it
  was, in one transaction; and 18 brought each text once per project, its first start changing only
  the rule, every record kept as it was.

## Long entries

A record or journal entry over 1,500 characters is cut into passages when it is written:

- **About 1,000 characters each.** The number of passages is the entry's length over 1,000,
  rounded, and at least two, so they come out even. Each cut falls near where an even share would
  put it, within 250 characters: at the end of a paragraph if there is one that near, else of a
  line, else of a sentence, else between two words. Only a run of characters with no space that
  near is cut where the even share falls.
- **Exact spans of the entry's own text.** The store keeps where each passage starts and ends, in
  characters, with the entry's id and the version of the rules, `passages-1`. The passages cover the
  text with no gap and no overlap. The text is not copied, since an entry's text never changes.
- **Search by the best passage.** Such an entry scores by its best passage: each passage is scored
  as the entry would be with that passage in place of its whole text, its gist, keywords and the
  rest as they are. `memory_search` then shows that passage, which one it is, and the call that
  returns the whole entry, and `explain` names the passage that scored.
- **In the store viewer.** An entry's page lists its passages and what each cut fell on, and the
  first page counts them.
- **Store layout 12.** The first start of this version cuts every long entry already in the store.
  Older code then refuses to open that store, as with every change of layout. A later version of
  the rules would cut every long entry again, and keep the passages the older one cut.
- **Conversation copies are not cut.** A turn is searched whole, as before.

## Conversation copies

With the hooks set up, a Claude Code or Codex session sends each prompt and each reply to the service,
which keeps them: the conversation copies. They sit apart from the journal and the records, search reads
them only when asked (`include_turns` on `memory_search`), and anything in them shaped like a
credential is masked before it is stored.

`CHRONICLE_CONVERSATION_COPIES=off`, or `chronicle copies off` on your own computer, switches them off
when the service next starts (`chronicle local stop`, then `chronicle local start`).
Then nothing of a turn is kept, not even a count of turns, though the session is still registered
and still gets the journal as its opening. What was kept before stays. The background work writes
its checkpoints and its `auto` records from the copies, so it writes neither; it still describes what
sessions write. The copies' setting and the background work's are separate: neither changes the other.

### Not keeping a turn: #nokeep and #no-session

- **`#nokeep` anywhere in a message** keeps that turn out: neither your message nor its reply is
  stored, and nothing from it reaches a checkpoint or a record. The turn keeps only its number and time,
  so the session's turns still count in order.
- **`#no-session` anywhere in a message** (or `#nokeep-session`) keeps the whole session out: that turn,
  every turn after it, and the turns it already had, live or archived, whose text is removed from the
  store.
- **How a mark is read:** in any case, at the start of a line, after a space or a bracket, before a full
  stop. A longer word that starts with it, such as `#nokeeper`, is no mark, and only what you type
  counts: a reply that mentions a mark marks nothing.
- **Removed means gone from the file.** Chronicle has SQLite overwrite what it removes, the search index
  drops the words too (on an SQLite older than 3.42, Chronicle rebuilds the index instead), and the
  write-ahead log is emptied after, so the text is left in neither file.
- **What stays.** Checkpoints and records already written from the session's turns stay in the store,
  and backups made before keep what they held. Codex's bookkeeping keeps a fingerprint of each message,
  a one-way hash, so that a message sent twice is not stored twice; the text cannot be read back from
  it.
- **The background work** sees a marked turn only as the words "Marked by the user not to keep", and a
  stretch of turns that are all marked costs no model call.
- **Store layout 14.** Its first start adds the marks to a store already in use and changes nothing it
  holds.

## The board

The bulletin board holds your open decisions, tasks, projects and posts, pinned at the top of every
session's opening (the `memory_open` reply, and the Claude Code and Codex openings), of `journal_read`,
and of the journal page's newest page. No session has to remember to look for them. Posted, on the
board, is every item that is not closed. A session sees every project's items, Codex and Claude Code
alike, or only its own project's with focus mode on (see [Focus mode](#focus-mode)).

- **An item** has an id the server makes from its type and a number (`d-1`, `t-1`, `p-1`, and `b-1`
  for a post, b for bulletin), never reused; a name, its title (80 characters at most); a status; a
  brief description (160 at most); the project it belongs to; and its links.
- **A post** is the board's catch-all, for anything you want tracked across sessions that is not a
  decision, a task or a project.
- **Links.** A new item can carry up to 8, each with a kind, a title (80 characters at most) and an
  address (300 at most: a URL, a path or an id). The kinds: document, repo, PR, page, issue, commit,
  branch, file, release, site, dataset, entry, record, item, session, chat, meeting and other.
  `memory_open` and `journal_read` show them with the item when there is room, and so does the
  journal page read as text. The journal page in a browser shows each item's type, name, status and
  id, its name opening the entries filed under it. A Claude Code or Codex opening, where room is short,
  shows at most 8 items, without their descriptions or links, and a count of the rest.
- **Statuses, by type.** A decision is open, in progress, settled or superseded; a task open, in
  progress, blocked or done; a project active, paused, done or retired; a post open, in progress, on
  hold, seen, answered or closed. A new item starts at its type's first. A closed item (a decision
  settled or superseded, a task done, a project done or retired, a post closed) leaves the board and
  stays on record; an open status brings it back.
- **Once made, only the status changes.** An item's name, description, project, type and links stay
  as they were written; `board_write` refuses to change them, and changes nothing. For anything
  else, add a new item and close the old one.
- **Changed only with your words.** `board_write` adds an item or changes its status, and `quote`
  is required: your own words that ask for the change, as you wrote them. Every change is kept, with
  the quote, the session, its surface and the model, and how the model is known (see [Which model
  wrote it](#which-model-wrote-it)). Where the store keeps the session's own prompts (a Claude Code or Codex session with
  the conversation copies on), the server looks for the quote among them and the record says
  whether it was found. Nothing is refused because it was not.
- **No form on the journal page or in the store viewer.** Board text reaches every session's
  opening, so only the tool changes it: a form would let in words you never gave a session.
- **Reserved tags.** A journal entry can be filed under an item: `item:t-3`, with `type:task` and
  `status:in progress`. The server checks each one; a tag that names no item, no type, or no
  status of that type is left off, the reply says why and what is allowed, and the entry is
  written either way. A tag never changes the board, and it never becomes an entry's project.
- **An item's record.** `journal_read` with `tag: "item:t-3"` shows the item, every change to it
  with your words and what the check found, and the entries filed under it.
- **Search is unchanged.** A status labels an item and moves nothing in `memory_search`.
- **Store layout 13.** The first start of this version adds the board's two tables to the store;
  nothing else changes. Older code then refuses to open that store, as with every change of
  layout.
- **Store layout 19.** Its first start makes room for posts in the board's table, every item kept as
  it was, and adds the links table. A decision stored as interim, the word before in progress, moves
  to in progress, with a change on its record that quotes your choice of the word ("in progress is
  the most obvious one for sure"); its earlier changes keep interim as they were written. Older
  code then refuses to open that store, as with every change of layout.

**The board's page.** Open the service's own address, `/`, in a browser, such as
`http://127.0.0.1:24766/`, behind the journal page's login: any name, and the token as the password. On
your own computer, `chronicle local open board` opens it signed in. It only reads, and it holds no form
and no script: nothing on it can change the store, by a person or otherwise. The journal page in a
browser opens its newest page with the board as well, as a short list, whether anything is posted or
not; read as text, it lists the board only when something is posted.

- **The board.** Every item that is posted, that is every item not closed, each with its id, type,
  status, project, description and links, and how many journal entries are filed under it, such as
  "3 entries filed under it". Its title and that count open those entries, its project that
  project's journal, and its tags (posted, its type, its status) the journal entries that carry
  each. Topic tags and categories never show here.
- **Pins under their projects.** Under a posted project, the records and journal entries whose pin
  names it. A closed project leaves the page, and its pins stay pinned.
- **Nothing posted yet?** The board says so, and how to post: tell any session, in your own words,
  such as "Add a task to the board: check last week's backups."
- **Then the newest.** The latest handoff of each project, and the newest notes with their status.
- **A link on an item** opens only when its address starts with http or https; any other address
  is shown as words.
- **The journal page's filter.** `/journal.md?tag=item:t-3` shows the entries filed under one item,
  `?tag=status:on hold` the entries that carry a tag, and `?tag=posted` every entry filed under an
  item still on the board. The filter stays on as you page, and `journal_read` takes the same
  `tag`. Any tag a session can write can be
  asked for, on the page and through the tool alike: a tag is read the way a write keeps it, with
  no `#` in front, in lowercase, 80 characters at most, so `c++` and `café` work as well as
  `release notes`. Narrowing to a subject or a seat stays inside the tag; "Every entry" leaves it.
  A page is built from one moment of the store, so an entry that leaves the filter while the page
  is being read is either on it whole or not on it.
- **The word posted is reserved.** As a filter it means "filed under an item on the board", so no
  new write may carry it as a tag: `journal_write` and `memory_record` refuse it, and a model's
  tag by that name is left off. An entry that carries it from before is still reached, by the
  exact spelling: an `=` in front of a tag, `?tag==posted` on the page and `tag: "=posted"` in
  `journal_read`, asks for the tag exactly as it was stored, whatever else the word means.

## A note's status

A journal note is a message from one session to another, so it has a status, the same six words a
post on the board takes: open, in progress, on hold, seen, answered, closed.

- **Open** until a change says otherwise. Every change is kept on record with the session, its
  surface and the model, and nothing is overwritten.
- **Seen is the server's, and it means the whole note was put in a response.** When a response
  the server builds for a session a note is for holds the whole note, in `memory_open`, in
  `journal_read`, in `memory_search` by the note's id or in the opening a Claude Code or Codex
  session reads, the server stamps it seen
  by that session: once for each session, only while the note is open or seen, and never for a
  note its own session wrote. A note shown in part is not seen. The opening cuts a long note at
  160 characters, and a reply past its room gives a note's first 400: for those nothing is
  stamped, and the note is stamped when a later response gives it whole. A note a reply had no
  room to show at all is not seen either. A note a session has moved on (in progress, on hold,
  answered, closed) stays where it is. Seen says the server put the note in front of a session. It
  cannot say that anyone read it.
- **Each note once in a reply, with one status.** A reply never lists a note twice, and every
  note in it shows the status it had before that reply: the stamps go in after the reply is built.
  So the reply that first gives a note says open, and the next one says seen. `journal_read` with
  `kinds` lists every note of the kind, and with a `tag` every note that carries it; either way it
  stamps the ones that are for the reader and that it gave whole, and no others. `memory_search`
  by a note's id gives it whole with its status, and stamps it when it is for the reader. The
  journal page stamps nothing.
- **A stamp never holds a response up.** When every note a response shows is stamped already,
  nothing is written. When a stamp is due and another writer holds the store, the response goes
  out and the stamp is left for the next response that shows the note.
- **Newer notes for other seats never hide a note for this one.** An opening, `memory_open` and
  `journal_read` look through every note of the last 48 hours, newest first, for the ones
  addressed to the session, however many were written to others in between.
- **Any session sets the rest,** with `note_status`, and no quote is needed, since a note is the
  sessions' own message, not yours. It needs the session that sets it: a call with no session, or
  with an id no session has, changes nothing. Seen cannot be set by hand.
- **Where it shows.** Each note in `memory_open`, `journal_read`, the journal page and the board
  page names its status.
- **Store layout 20.** Its first start adds the table that keeps the changes; every note already in
  the store starts open. Older code then refuses to open that store, as with every change of
  layout.

## The pages in a browser

Every page a browser reads, on your own computer and in the cloud alike, wears one look and carries
one way around:

- **The same header on every page.** The Chronicle wordmark, and four links: Board (`/`), Journal
  (`/journal.md`), Store (`/store`) and Search (`/store/search`). The page you are on is marked.
  The sign-in pages, and the page where you approve Claude or ChatGPT, carry the wordmark alone,
  since there is nowhere to go before you sign in. The wordmark's lettering stands at least as tall
  as the page's title at every width, counting a title's letters down to the line they stand on. On
  a narrow screen, where the wordmark fills the width, the title and the headings under it size
  themselves to the screen. That holds for a title drawn in the pages' own fonts, which carry the
  Latin and Latin Extended letters. The rule compares the letters themselves: a mark above a
  letter, such as the circumflex in ĥ, the accent in É or the dots in Ü, is not counted, as the
  tails below are not. A title in letters they do not carry, such as a tag in Hindi or in
  Vietnamese, is drawn in a font of your computer's own, and may stand a little taller.
- **Dark only, in the Parsica style.** The void, the gold and the white, with Cormorant Garamond for
  titles, Jost for everything else, the entries' text among it, and JetBrains Mono for ids and
  times. Only the seat tags and the subjects carry other colors: clay for Claude Code and Claude
  Chat, a soft blue for Codex, GPT Chat and GPT Work, and each subject the color you give it (see
  [Subject colors](#subject-colors)).
- **Nothing from anywhere else.** The fonts and the brand art come with Chronicle, and the service
  serves them itself at `/static/`, to anyone and without the token: the sign-in pages show them
  before anyone signs in, and they hold nothing private. Any other address under `/static/` gets
  404, and so does a file's own address with anything in it written in percent form, such as
  `%2f` for its slash. A page still runs no script, and its policy lets it load only its own style
  and those files.
- **The sign-in file too.** On macOS and Windows, `chronicle local open` hands the browser a file,
  `sign-in.html` in the store folder. It wears the same look from the file alone: the wordmark and
  the small mark are inside it, and its policy, in the page itself, lets in its style and those
  pictures and nothing else. A file cannot fetch the fonts, so it shows in your computer's own type
  for the moment before it goes on.
- **One link leaves the service:** "More from Parsica" at the foot of each page, to the Parsica
  website. It opens in a new tab and tells that site nothing of where it was followed from.

## Subject colors

A subject, the project an entry belongs to, wears a color of your choosing wherever it shows: the journal page's row of subjects and
each entry's label, the board page's cards, and the store's links to a project. There are eight,
like a pad of post-its, in the watercolor manner of the Parsica site: two soft washes of the
pigment laid a little apart, and a rim that pools darker along one edge. A subject you have not
colored is gray.

| Name | Color |
| --- | --- |
| `ochre` | yellow |
| `sienna` | orange |
| `rose` | pink |
| `wine` | plum |
| `violet` | purple |
| `ultramarine` | blue |
| `sea` | teal |
| `verdigris` | green |
| `gray` | gray: every subject until you color it, and what takes one back |

- **Ask your session.** "Color website green." The session takes your plain color to its name
  (green is `verdigris`) and calls `subject_color` with your words quoted. As with the board, it
  changes a color only when you ask, and it takes only the eight names and gray. "Make website gray
  again" takes a subject back.
- **Nothing is lost.** Each change is a row of its own, kept with your words, the session, its
  surface and model, and the time. A subject's newest row is its color; nothing is written over or
  deleted, and going back to gray is a new row too.
- **On the pages only.** No other tool's reply changes. The pages still run no script and load
  only their own style: a color reaches a page as one of the style's own classes, chosen from the
  eight names, and a name the style does not know shows gray.
- **Easy to read.** Each color's words are in its own light value, which reads on its wash. The
  subject a page is narrowed to keeps its gold, with a thin gold ring outside the color.
- **Long names.** In the store viewer, a project name with a word over 20 letters wraps in the
  type of the words around it, as a plain link would, with its color following the lines: in a
  table's cell, on an entry's own page and in search.
- **No picker on the page.** The pages only read, so a color is set by a session, on your words.
- **Store layout 25.** Its first start adds the table that keeps the colors, empty, and changes
  nothing else; every subject is gray until you color it. Older code then refuses to open that
  store, as with every change of layout.

## Look at the store

Open `/store` on the service in a browser, such as `http://127.0.0.1:24766/store`. The browser asks
for a user name and a password: any name, and the token as the password. On your own computer,
`chronicle local open store` opens them signed in, without the token. These pages only read. They
never change the store.

| Page | What it shows |
| --- | --- |
| `/store` | How much the store holds: by project, by kind and by source; what sessions wrote against what the background work wrote from conversations (tagged `auto`); how many links join entries, by kind, and how many were undone; which models wrote the entries, and how each is known; how many entries arrived each week, for the last 26 weeks, as a bar for each week with every number in a table under it; how many passages the long entries were cut into; how many records are dormant; how many bulletin board items are open and how many closed; and how many turns and sessions were marked not to keep. |
| `/store/project?name=NAME` | One project's records and journal entries together, newest first, 50 to a page. An empty name is the entries no one gave a project, shown as general. |
| `/store/entry/ID` | One record or journal entry with everything the store holds about it: its fields, the model that wrote it and how that is known, how it was described for search and by what, its passages when it is long, its versions, its links to other entries, every pin, unpin and refused try that names it, and, for a record, how often it was used, its strength, and every time it was written again. A record is used when a later entry names its id, or a session asks for it by its id with `memory_search`: a count and a time on the record, and no search is logged. A link says which entry makes the claim (one updates, challenges, supports or summarizes the other, or the two are related), who proposed it, how sure and why. An undone link stays on the page, with who undid it and why. A link the model checked shows which model, with which prompt, and why. An update or a challenge also sets where the two sit in search; no other kind of link changes how search ranks. |
| `/store/search?q=WORDS` | Search as `memory_search` ranks it, with `explain` on, so each hit shows what scored it. It can be narrowed to one project, some kinds or pinned only, and widened to the conversation copies and to dormant records. |
| `/store/pins` | Pins and tags. Everything pinned now, with the words that pinned it, the turn, the session and the model, narrowed by project or kind. The pin log: every pin, unpin, moved pin and refused try, newest first, narrowed by kind, session, surface, model or date. And the 30 most used tags. |
| `/store/tags` | Every tag in use, the most used first, with how many records and journal entries carry it, 200 to a page. `q` narrows it to the tags that hold those letters. |
| `/store/tag?name=TAG` | Every record and journal entry that carries exactly that tag, newest first, 50 to a page. |

The pages behave like the journal page. They run no script and load nothing from anywhere else:
their fonts and pictures come from the service itself (see [The pages in a browser](#the-pages-in-a-browser)).
The token never goes in the address, and no page is kept in a cache. Times are in UTC.

## Which model wrote it

Every record, journal entry, link and sighting keeps the model that wrote it, when that is known,
and how it is known:

- **Its client said.** Claude Code names the model in its hook when a session starts, and Codex
  with every prompt and reply. The session's entries carry it, and a Codex turn in the
  conversation copies keeps the model that answered it: the one named with its reply, whichever of
  its prompt and its reply reaches Chronicle first. A prompt that arrives after its reply is an
  older message: it changes neither the turn's model nor the session's, and gives either one a model
  only when it has none.
- **The session said.** A session can name its model with `model` on `memory_open`, and
  everything it writes then carries it. Where its client named one, the client's stands.
- **The write said.** `journal_write`, `memory_record` and `memory_link` take `model` too, for an
  entry written by another model than the session's.
- **The background work.** What it writes keeps the model that answered and the version of the
  prompt it was given: `checkpoint-3` for its checkpoints, `ingest-5` for the records it writes
  from conversations, and `enrich-1` for how it described an entry for search. The model is named
  as its provider named it in the reply, often a more specific snapshot id than the settings give
  (`claude-haiku-5-5-20261001` where the settings say `claude-haiku-5-5`). When the provider names
  none, or names what is not a model's name or looks like a credential, the settings' name is kept
  in its place. A model on another provider than the main one is named with its provider in front,
  `openai=...`: how it described an entry keeps that name, but a record, entry, link or sighting
  cannot, since `=` is not among the characters below, so those keep no model.

A session's word about its own model can be wrong, so search and the journal say which kind each
is: "claude-opus-5-5 per its client", "claude-opus-5-5 by its own word", or "claude-haiku-5-5 for
the background work, prompt ingest-5". The store viewer shows it on each entry's page, and on its
first page how many entries each model wrote.

- **What a name can be.** Up to 200 letters, digits and `. _ : / @ + [ ] -`, with no spaces, since
  a model's name shows up in every session's opening. A name that is not one, or that looks like a
  credential, is left off, the write goes ahead, and the reply says so.
- **Entries from before.** An entry written before this came in has no model, and none is guessed
  for it.
- **Not searched.** A model's name is not among the words search reads, so it changes nothing
  about how search ranks.
- **Store layout 10.** The first start of this version adds the columns to a store already in
  use. Older code then refuses to open that store, as with every change of layout.

## Links between entries

When a session or the background work writes a record, Chronicle holds it to the records of its
project written before it. Where the new one says the same thing as an older one with a value
changed, or turned around, it proposes a link:

- **Updates.** "The retry cap is 20" written after "The retry cap is 10": the newer one updates the
  older one, and is the current one.
- **Challenges.** "The restore test did not pass" written after "The restore test passed": the newer
  one challenges the older one. Both stay.

How it decides:

- **The same words.** The two must share at least 85 percent of their words, counted as the
  duplicate check counts them, once their figures, their negating words and the words that only
  say when ("now", "still") are set aside.
- **Values, not labels.** A number that names something is a label: a pull request or issue
  number, a version, an id, or the number of a part of something, after the noun that numbers it:
  chunk 2, step 3, round 4, layout 22. Two records whose labels differ are about different things,
  and nothing is proposed between them. A verb does not make a label: in "runs 3 times", 3 is a
  value. A value is a number, with its unit if it has one, a date or a time.
- **A value changed.** An update needs a value on each side, one changed into another. A value
  only added is not a value that changed: "The backup runs nightly at 4am" written after "The
  backup runs nightly" is no update.
- **The day it was said.** A date that falls on the day its record was written, or on the day
  either side, is the day it was said, not a value. So "Owner, 2026-03-02: every change is read
  twice", said again the next day with that day's date in front, is no update. If the second one
  turns the first around, it is a challenge, as it would be with no dates in front. The day either
  side, because Chronicle keeps the time a record was written in UTC, and its writer's own day can
  be a day behind that or ahead of it. A date in figures and a date with a month's name, before or
  after the day, are read this way. A date with slashes is read as before, since it is one day in
  one country and another day elsewhere.
- **The newest only.** Each record is linked to the newest earlier record that fits, so a value
  changed three times makes a chain. A record its writer said it supersedes is not linked again.

A proposed link is marked inferred and proposed by rule, and the session that wrote the record is
told in the reply. It shows on both entries' pages in the store viewer. A link that is undone is kept
on record, and the rule never proposes it again. In search, an updated record sits right below its
update, and a challenged pair sits together (the link order, below).

The rule also links a record to up to three earlier records of its project that share 60 to 85
percent of its words, the most alike first. These are **related** links, for browsing: they show on
both entries' pages in the store viewer, and the reply to the session that wrote the record names
them in one line. No ranking reads them.

With the background work on, the model checks the rule's work. Each update and challenge the rule
proposes goes to the background work's model once, with both entries; its prompt is under [What the
background work sends](background-prompts.md). The model answers confirm or reject. Confirm marks the link confirmed by
the model. Reject undoes it, by the model: it stays on record, and the rule never proposes it again.
Either way the link keeps the model that answered, the prompt's version and why, and both entries'
pages show them. Related links, the links sessions make themselves and the updates links the judge
proposes (see [Repeats in other words](#repeats-in-other-words)) are not checked.

A session links entries itself with `memory_link`:

- **Supports and challenges.** One entry backs another, or disputes it: a record or a journal entry
  either way. The session gives a source, as for a record, and a line on why.
- **Undo.** `undo` and a link's id takes back any link, one the rule proposed among them. The link
  stays on record, with who undid it, when and why.

Search lists a hit's live links under it, other than related ones, from the hit's own side
("supported by r_...", "updates r_..."), up to three, with who proposed each.

The ranker reads updates and challenges in its link order: an entry another one updates ranks right
below it, as a superseded record does, and of two entries where one challenges the other, the one
that ranked lower sits right below the other, so the two are read together. A record its writer
superseded follows that first. `explain` says which link moved a hit. No other kind of link changes
how search ranks.

For the records already in a store, the same rule runs over all of them, oldest first. It calls no
model. It adds links and takes none away: a link made before, by an earlier version of the rule,
stays as it is until someone undoes it. The first counts and writes nothing:

```bash
chronicle links backfill --dry-run
```

```bash
chronicle links backfill
```

A backfill proposes links and checks none, since each check is a paid call. For the links a store
holds that await the model's check, the first command counts them and gives an estimate of the
cost, and writes nothing. The second queues them for the worker, with the background work on:

```bash
chronicle links check --dry-run
```

```bash
chronicle links check
```

On your own computer, each finds the store in `~/.chronicle` by itself, unless `--store` or
`CHRONICLE_STORE_PATH` names another folder. An import does not run the rule: run the backfill after one.

## Repeats in other words

The duplicate check keeps one copy of a record written twice in a project, the same text or 85
percent of the same words with the same figures and negating words, in the same order, and counts a
sighting of it. In a second project the same words are that project's own record, linked to the
first (see "Each text once per project" above). Who did what to whom is part of a fact: "Cedar
sends the backups to Juniper" and "Juniper sends the backups to Cedar" share every word and are two
records. The order is checked strictly, at any length: when two of the shared words change places,
or one is said more often in one text than in the other, the two are kept as two records, and the
judge below can still call one a repeat. A write that names the record it supersedes is a
correction. It is written as its own record with the link, however alike it reads to the record it
names or to any third record, and is never counted as one more sighting of either: only the very
same text written again is a repeat then. The check sets the most common small words aside (to,
from, before, after and the like), so two texts that differ only in those still count as one: a
session that means a correction names the record in `supersedes`. A repeat in other words gets past
the check. Three things catch those, and none of them deletes anything.

- **The closest record, in the reply.** When a session writes a record and an earlier one shares
  half or more of its words, but less than the duplicate check's 85 percent, the reply names it:
  its id, the share of words, its date and its text. The write stands. When the new record was
  meant to replace it, the session writes the same text again with `supersedes` set to that id:
  the repeat is counted, not stored twice, and the link is set on the session's own earlier
  record. It is set once, never on another session's record, and never into a loop. A record the
  link rule names in the same reply as updated or challenged is not named again.
- **The judge, in the background work.** After the background work writes the records of a
  stretch of turns, each one is shown the three records search finds nearest to it in the
  session's project (in every project when the session has none), and the
  model says which of three it is: new; stored, when a shown record already says it in other
  words; or updates, when it is a newer state of a shown record. A stored one is kept as its own
  record with `repeats:<id>` among its refs, and the earlier record counts a sighting, once a
  stretch, with the new wording kept. An update gets an updates link to the earlier record,
  proposed by the model and written with the rest of the stretch; when the earlier record is
  automatic, from the same session and not pinned, the new one supersedes it too. A record a session wrote
  on purpose is never superseded this way. An update always runs from the newer record to the
  older: when the record the judge compared with is the newer of the two, because these turns are
  older and were read later, the link is written that way round and nothing is superseded. A large
  stretch is judged in as many calls as it takes: a reply that runs out of room is asked again for
  each half of its records, and one cut by the model's own thinking is asked again whole, with
  twice the room. When the judge still gives no answer (one record alone runs out of
  room, or every model fails), the records are kept, each as new, and their comparisons stay owed:
  the job is not done. It is tried again after a wait, asking the judge alone with no second
  reading of the turns, and after its fourth try it is a failed job on the line every session
  sees, which `chronicle redo` takes. A record counts one sighting a stretch whenever the judge
  answers: one the stretch already counted, for the very same words, is not counted again when
  the judge names it later for another wording. Its prompt is under [What the background work
  sends](background-prompts.md).
- **The duplicates report.** `chronicle dedup --report` reads the store and changes nothing. It
  lists the pairs of records in one project that share half or more of their words but less than
  85 percent, in two bands, 0.50 to 0.70 and 0.70 to 0.85, counted by project, kind and source.
  The background work's first model labels a sample of them, 120 by default, repeat, update or
  different, with a line of reason. The report goes to `dedup/` in the store directory as a
  Markdown file to read and a JSON file to keep. Both hold the store's text, with anything shaped
  like a credential masked, so they stay on your computer. With the background work off, or no
  key, the sample is listed unlabeled. Each labeled pair is one paid call, and the report says
  the tokens it spent. `--floor`, `--sample`, `--seed` and `--out` change the defaults.

```bash
chronicle dedup --report
```

On your own computer, it finds the store in `~/.chronicle` by itself, unless `--store` or
`CHRONICLE_STORE_PATH` names another folder.

## Connections kept through a restart

When a client, the app a session runs in, connects, the service gives the connection an id, and the client sends that id back
with every call. The service keeps each id with the name and version the client gave when it
connected, so a restart or an update of the service forgets none of them. A session connected
before a restart is still known by its client's name after it, and the pin rule, which places a call
by that name, still places it. That holds for a client that sends its id back, as the MCP standard
asks. A call that comes with no id is served without a client's name, before a restart and after.

- **What is kept.** The id, the client's name and version, the protocol the service answered, when
  the connection was made, when it was last used, and when it ended. No call, no address and no
  token.
- **Gated like every write.** A name or a version that holds what looks like a credential is not
  kept, and the connection is kept without it. Each is kept to its first 200 characters.
- **One name, one line.** A name or a version is kept and written as the client gave it, except
  that each character a person cannot see in it is shown as an escape, such as `\n` for a line
  break, and each backslash as two. That covers each line break and other control character, the
  zero width characters, the marks, embeddings and overrides that set which way text runs, the
  isolates, the byte order mark, a lone surrogate, every space but the plain one, the characters
  that show nothing on their own, such as a variation selector or a Hangul filler, and the marks
  that draw nothing of their own and only change the letters beside them. So a name is always one
  line in the log and in the store, nothing in it is dropped, and it reads back to exactly what the
  client gave. Everything else a client sends that the log writes is shown the same way, one line
  each: the protocol version it asks for, a tool's name and its session argument, a hook's fields
  and the session id it gives, an address and a path, and an OAuth client's name. `chronicle oauth
  list` shows an OAuth client's name and each of its addresses the same way.
- **The blank symbols and the stackers, by name.** Two kinds of character a person cannot see are
  few enough to name, and each one named here is shown as an escape. The five blank symbols:
  Braille pattern blank (U+2800), musical symbol null notehead (U+1D159), Egyptian hieroglyph full
  blank (U+13441), Egyptian hieroglyph half blank (U+13442) and Khitan small script filler
  (U+16FE4). And each mark that draws nothing of its own and only stacks, joins or thickens the
  letters beside it, as the zero width joiner does: Myanmar sign virama (U+1039), Khmer sign coeng
  (U+17D2), Tai Tham sign sakot (U+1A60), Sundanese sign virama (U+1BAB), Meetei Mayek virama
  (U+AAF6), Kharoshthi virama (U+10A3F), Chakma virama (U+11133), Tulu-Tigalari conjoiner
  (U+113D0), Dives Akuru virama (U+1193E), Zanabazar Square subjoiner (U+11A47), Soyombo subjoiner
  (U+11A99), Masaram Gondi virama (U+11D45), Gunjala Gondi virama (U+11D97), Kawi conjoiner
  (U+11F42), Brahmi number joiner (U+1107F) and Duployan thick letter selector (U+1BC9D). A name
  written in Khmer or Burmese, where everyday words hold such a mark, shows an escape where the
  mark stands and its letters as given.
- **Which client a name names.** A call is placed by the name as the client gave it, never by
  the letters of an escape. Before the service looks for a client's word in a kept name, it reads
  each escape back to the one character it stands for, so an escape neither begins nor ends a
  word. A name that begins with a zero width non-joiner and goes on `laude-code` is kept as
  `\u200claude-code`. It names no client, as the name the client gave names none.
- **A hook that fails.** Its line in the log names the path the access line names: the path the
  service routed, with the token masked and each character a person cannot see shown as an
  escape. A Host header a client sends changes neither line.
- **Nothing runs out.** A connection unused for days is known the same as one used a moment ago.
  When it was last used moves at most once a minute.
- **Nothing is deleted.** A client that ends its connection has it marked ended, and kept. A call
  with an ended id, or with one the service never gave, is served all the same, without a client's
  name, as before.
- **Never in the way of a call.** The id is advisory, and nothing about it fails a call. When
  another writer holds the store, a new connection, or the end of one, waits a quarter of a second
  at most and is then kept in memory until a later call finds the store free, and the client is
  answered all the same. One still in memory when the service stops is forgotten, as every
  connection was before layout 26. A call waits for another writer once at most: when it has just
  tried to write what waited in memory, when its connection was last used moves only if no writer
  holds the store at that moment, and is otherwise left for a later call. If the store cannot keep
  a connection at all, the client is answered without an id, and the log says why.
- **The log says which.** Each tool call's line in the service's log ends with the client its
  connection id names, such as `(client claude-code)`, or with `(unnamed client)` for a connection
  whose client gave no name, or a name that was not kept, or with `(unknown id)` for an id the
  service never gave or one ended, or with `(no id)` for a call that came without one. A pin or an
  unpin the service refuses because it cannot place the call says which of these it was.
- **Store layout 26.** Its first start adds the table that keeps the connections, empty, and
  changes nothing else. Older code then refuses to open that store, as with every change of
  layout. The connections made before the update were kept in memory only and went with the
  service that made them: a client connected before it is served without its name until it
  connects again. In a Claude Code session in the cloud, start a new session: such a session
  reaches the service through Anthropic's relay, which keeps the connection it already has, and a
  Reconnect there may not make a new one. A Claude Code that connects to the service itself
  connects again with `/mcp` and then Reconnect, or with a new session. In Codex, start a new
  session.

