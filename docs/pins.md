# Chronicle's pins

One of Parsica Chronicle's documents. The [README](../README.md) has the short version and an index of them all.

## Pins

A pin puts a record or a journal entry in front of every session: in every `memory_open` and
opening, for things all sessions should remember, such as your preferences and standing
instructions. Since a pin reaches every session, a pin is an instruction, and only your own words
make one. The server checks them. When it is in doubt it refuses, changes nothing, and the session
asks you again.

### The words that pin and unpin

A pin is made on a command, and the command is everything you type in that message: one sentence
that begins with pin, or with unpin, and says nothing else. The server does not look for the word
pin and then guess at what the sentence means. A message that is not one of the forms below, whole,
is refused, whatever it says. Any other sentence around the command means no pin: send the command
by itself.

| You say | What it does |
| --- | --- |
| "Pin it." "Pin this." "Pin that record." | Pins one entry: the one you and the session were just on. |
| "Pin r_0123456789." "Pin r_0123456789 and j_5f6a7b8c9d." | Pins exactly the entries it names. |
| "Pin this: clients never do development work." | Writes what follows the colon as a new record, pinned. The server does not read that text for meaning. |
| "Unpin it." "Unpin the note." "Unpin r_0123456789." | Unpins, the same way. |
| "Replace it and pin it." "Update r_0123456789 and pin it." | Replaces a pinned record with a correction and moves the pin to it. |

- **What may stand in front.** At most two of: yes, yeah, yep, ok, okay, please, let's (or lets),
  sure, go ahead and. "Yes, pin it." "Ok, go ahead and pin it." Nothing else may.
- **What may follow.** A project, as in "Pin it under storefront." or "Pin that one for the website
  project.", and then please, thanks or now, inside the same sentence: "Pin it, thanks." Nothing
  else may: a reason or a next step goes in another message.
- **What it may name.** It, this or that, with or without one of these words: record, entry, note,
  memory, one, fact, decision, preference, plan, reference, anchor, checkpoint, handoff. Or ids. A
  description of the record ("pin the deploy window decision") is not one of the forms: say which
  one first, then "Pin it.", or name its id.
- **"Remember this" is not "pin it".** When you say "remember this", the session saves an ordinary
  record, as durable and as easy to find as any other, and asks whether you want it pinned. It
  becomes a pin when you answer with a command.
- **Claude Code and Codex alike.** A Codex session connected with Chronicle's hooks pins and
  unpins as a Claude Code session does: on the same words, with the same refusals. The hooks give
  the server each prompt you type, and the server checks a pin's words against the newest. A
  session with none of Chronicle's hooks, such as a Codex session on the plugin alone, keeps no
  prompts, so it can only suggest a pin, as Claude Chat and ChatGPT do. `chronicle codex connect`
  gives Codex the hooks (see [Codex](connect.md#codex)).
- **In your newest prompt.** The session quotes your words to the server in `quote`. The server
  looks for them as whole words, in your order, in the last prompt you sent in that session, and
  that prompt must be the command and nothing more. Words from an earlier prompt do not count: an instruction counts in the turn you
  give it. The server holds your words a second time at the moment it writes: if you have sent
  another prompt in between, nothing is pinned.
- **One instruction covers one entry.** "Pin it" pins one record or one journal entry. A second
  one needs its own instruction.
- **To cover several, name them.** A sentence that names ids covers exactly the ids it names, as in
  "Unpin r_0123456789, r_0a1b2c3d4e and j_5f6a7b8c9d." The session makes one call for each id, and
  the server refuses any id the sentence does not name. A list of ids on the lines right under the
  sentence counts as part of it, so you can paste a list:

  ```
  Unpin these:
  r_0123456789
  r_0a1b2c3d4e
  ```

  A sentence that names ids pins those entries as they are. It never pins a new record.

### The whole message, and what counts as typed

**The command is the whole message.** The server reads everything you typed in your newest prompt.
If that is one sentence and the sentence is a command, it counts. If there is any other sentence,
before it or after it, nothing is pinned. So words you pass on from somewhere else are never taken
as your own command, with quotation marks or without: `The guide says, "Open the note. Pin it."`
pins nothing, and neither does "That looks right. Pin it." or "Pin it. Actually no, leave it."

What counts as typed:

- **Text your client puts in the prompt is not yours.** A notification, pasted text, another
  agent's message and the like arrive between `<name>` and `</name>`. The server takes all such
  blocks as one stretch, from the first tag that opens a block to the last tag that closes one, and
  leaves the whole stretch out. What you typed before the first block and after the last one
  counts. What stands between two blocks does not, whatever tags are written inside them.
- **So a command sent while notifications arrive may be refused.** When your client delivers your
  message with a block on each side of it, the server cannot tell your words from the blocks'
  words, and refuses. Send the command again in your next message.
- **A tag that is never closed is not a block.** A placeholder you type, such as `<path>`, changes
  nothing. A client's own block left open is another matter: it hides the rest of the prompt.
- **A notice your client writes with no tags reads as part of your message**, and a command beside
  it is refused. Send the command again.

What a sentence is:

- A sentence ends at a full stop, an exclamation mark, a question mark or a semicolon, and at a
  blank line. A line that begins with a list mark, such as "1." or "-", begins one.
- A line break alone does not end one, and neither do three dots, "e.g.", "i.e.", "etc.", "vs." or
  "cf.".
- Where the server ends a sentence too soon, it finds two where you wrote one, and refuses. It
  never pins on a piece of a sentence.

### What is refused, and why

| What the server finds | Example | Why |
| --- | --- | --- |
| A sentence that is not one of the forms | "I saw you pin it yesterday." "The plan was to pin it." "Do not pin that one." "Once the tests pass, pin it." "Pin numpy to 1.26." | Only a command pins. The word pin in a sentence is not one. |
| More in the sentence than the command | "Pin it and carry on." "Unpin that, it is out of date." "Great, pin it." | A command says nothing else. Put the rest in another message. |
| Any other sentence in the message | `The guide says, "Open the note. Pin it."` "That looks right. Pin it." "Pin it. Actually no, leave it." "Thanks. Pin it." | The command must be everything you typed in that message. Send it by itself. |
| A description where the forms name it, this, that or ids | "Pin the deploy window decision." | The forms are a short list. Say "Pin it." or name the id. |
| A question | "Should we pin this?" "Can you pin that?" | A question is not an instruction. |
| The word pin, or unpin, is not in the quoted words | "yes", "remember this", "I want this pinned", "remove the pin" | The session must quote your command. |
| A plain pin used to replace a pinned record | "Pin r_0123456789." sent with a correction of that record | To pin and to replace are two instructions. Say "Replace it and pin it." |
| A sentence that names ids used for a new record | "Pin r_0123456789." sent with a new record | It pins what it names, as it is. |
| Words from an earlier prompt | You said "pin it" two prompts ago | An instruction counts in the turn you give it. |
| A newer prompt before the write | You wrote again while the pin waited its turn | The server holds your words again when it writes. |
| Words that run across two sentences | "Yes. Pin it." quoted as "yes pin it" | A command is one sentence. |
| Words inside a tagged block, or between two | A notification, pasted text or another agent's message that holds "Pin it.", or "Pin it." with a block before it and a block after it | The server cannot take it as what you typed. |
| A newest turn that keeps no words | A prompt marked `#nokeep` | The server has nothing to check the quote against. |
| A call from another surface than the session's | A Claude Chat seat that names a Claude Code session | A pin is made only from the session whose own prompt asks for it. |
| A session that keeps no prompts | Claude Chat, ChatGPT, a session with none of Chronicle's hooks, such as a Codex session on the plugin alone, or any session with the conversation copies off | It can only suggest the pin to you. |
| An id the sentence does not name | "Pin r_0123456789." used for another record | A sentence that names ids covers exactly those. |
| A second entry on a sentence that names none | "Pin it." used for two records | One instruction covers one entry. |

This costs you some ordinary ways of saying it. "Great, pin it.", "I want you to pin it." and "Pin
it so every session sees it." are all refused, and so is a plain "Pin it." with anything else in
the same message. The session asks you for the command. A refusal costs one more message. A wrong
pin reaches every session.

A refused pin changes nothing. `memory_record` still writes its record, unpinned, and its reply
says why the pin was refused. The same text written again is a repeat: it is counted, and it pins
nothing, since `memory_pin` pins a record that is already there; a pinned record's pin moves to it
only with the link it sets, on words that say replace. A pin a repeat asks for and does not make is
a refused try in the pin log, like every other.

### Changing a pinned record

- **A pinned record is replaced only on words that say to replace it.** The form begins with
  replace or update and ends with "and pin it": "Replace it and pin it.", "Update r_0123456789 and
  pin it." A plain "Pin it." is not that instruction: it pins what is there. The session writes
  the correction with `supersedes`, `pinned` and your words. The old record is superseded and the
  pin moves to the correction, under the same project.
- **Without your words, the pinned record stays.** A session that writes a correction of a pinned
  record on its own gets an ordinary record. The pinned one is not superseded and stays in every
  opening, and the reply tells the session to ask you.
- **To retire a pin, say unpin.** The record leaves the pinned list and stays in the store, where
  it can be corrected like any other record.
- **The background work never replaces a pinned record.** When its judge calls a new record an
  update of a pinned one, the two are linked and the pinned one stays as it is.
- **An import never pins.** `chronicle import` writes every line as an ordinary record, your
  profile and preference files included.

### On record

- **Every pin, unpin and moved pin is kept**: your words as the session quoted them, the sentence
  they came from, the number of the turn you said them in, the session, its surface, the model, the
  time, and the project a pin names. Nothing is deleted: an unpinned entry leaves the pinned list
  and stays in the store. A moved pin is on record on both records, each naming the other.
- **Pins from before.** A record that was pinned before pins were kept on record stays pinned,
  marked as coming with the move to store layout 22 and with no words. Pinning it again on your
  words ("Pin r_0123456789.") puts your words on its record. So you can sort old pins in two
  messages: one that starts with unpin and names the ones to retire, one that starts with pin and
  names the ones to keep.
- **Under a project.** A pin may name a project, kept with the pin; pinning it again with another
  project moves it there. Closing a project leaves its pins alone.
- **Journal entries too.** A pinned journal entry shows in `memory_open` under "Pinned journal
  entries", with the project its pin names.

### Where pins are shown

- **Every opening carries every pin.** `memory_open`, and the opening a Claude Code or a Codex
  session reads when it starts, list every pin there is, records and journal entries, the latest
  pin first. Each is one line: its id, its kind, its project, its date and the first 80 characters
  of its text. The line says where the whole text is: `memory_recent` with `pinned`, or
  `memory_search` with the id.
- **Whatever the session's project.** A pin is your instruction for every session, so every session
  gets all of them, Codex and Claude Code alike.
- **No pin is dropped while a line still holds text.** The opening of a session is 9,500
  characters at most, since Claude Code hides most of a longer one, and the pins may take 5,500 of
  them. In `memory_open` they may take 6,000, on top of its own room, so they take nothing from the
  rest. When the pins need more than that, every line's text is shortened by the same amount, down
  to 20 characters. With still less room the lines carry no text, only the id, kind, project and
  date; then the id alone. Only when even the ids do not fit are pins left out, and the line says
  how many and where they are. At 80 characters, about 40 pins fit before the lines start to
  shorten.
- **A pinned record that another record has replaced is in no opening.** It shows on the Pins
  page, set apart, until you unpin it.
- **`memory_recent`** puts pinned records first, and takes `kinds`, `subject` and `since` to narrow
  them. With `pinned` it lists only what is pinned now, records and journal entries alike: each one
  whole, with the words that pinned it, the turn, the session and the model under it. It gives 20 at
  a time and says how to ask for the next page, so none is left out for want of room.
- **`memory_search`** takes `pinned` to search only what is pinned now.
- **The Pins and tags page,** `/store/pins` in the store viewer (see [Look at the store](features.md#look-at-the-store)), lists
  everything that is pinned with your words beside it, and can be narrowed to a project or a kind.
  Pins that have no words on record are counted there, and a pinned record that another record has
  replaced is listed apart: no opening shows it, and it stays marked as pinned until you unpin it.
- **The store viewer** marks a pinned record as pinned, its search can be narrowed to pinned only,
  and an entry's own page lists every pin, unpin and refused try that names it.

### Everything a session does with pins and tags

You can see and filter all of it.

- **The pin log** holds every pin, every unpin, every pin that moved to a correction, and every
  try the server refused, each with the words the session quoted, the sentence and the turn they
  came from, the session, its surface, the model and the time. A refused try also keeps why it was
  refused, which tool asked, and the surface the call came from when that is not the session's own.
  What a session gave for the id is kept only when it has the shape of one. When it does not, the
  log says "an id of the wrong shape (not kept)" where the id would be.
- **Where to read it.** On `/store/pins`, newest first, narrowed by kind (pin, unpin, moved,
  refused), session, surface, model or a date. Or ask any session: `memory_pin` with `history` reads
  the same log with the same filters and changes nothing.
- **Tags.** `/store/tags` lists every tag any entry carries, the most used first, with how many
  records and journal entries carry it, 200 to a page, and can be narrowed to the tags that hold
  some letters. The 30 most used are on `/store/pins` too. Each tag opens `/store/tag?name=TAG`,
  the entries that carry exactly that tag, newest first. Every tag a session can write can be
  opened this way, `c++` and `café` among them. The journal page's own tag filter reads tags the
  same way.
- **Refused tries came in store layout 23.** Its first start adds the table that keeps them, empty,
  and changes nothing else. Older code then refuses to open that store, as with every change of
  layout. A try refused before then is not on record.

### What the rule cannot stop

- **A session id is a claim.** A session says which session it is, and the server takes its word.
  A session that names another session of the same surface is checked against that session's
  newest prompt, not its own.
- **A surface is a claim too.** The server knows a caller's surface from the name its client gives
  when it connects, and keeps that name with the connection, so a restart forgets neither (see
  [Connections kept through a restart](features.md#connections-kept-through-a-restart)). That stops
  an honest mix-up, such as a chat seat using a Claude Code session's id. It does not stop a client
  that gives a false name.
- **The words do not say which record you meant.** A session can use your "pin it" for the wrong
  record. One instruction covers one entry, and the turn and the sentence are kept with every pin
  so you can catch it.
- **Pin in another sense.** "Pin it." sent by itself about a version number or a tab is still one
  of the forms. The longer sentences people use for that ("Pin numpy to 1.26.") are not.
- **A project that is not one.** "Pin it for nothing." reads "nothing" as a project's name.
- **Text you paste yourself counts as your words**, unless your client wraps it in a tagged block.
  A message that is nothing but a pasted "Pin it." reads the same as one you typed.

Telling seats apart, so that a session id and a surface are checked and not only claimed, is
planned as the first update after this one (see [Before you rely on it](../README.md#before-you-rely-on-it)).

### Store layout 22

Its first start adds the table that keeps the pins, with an entry for each record pinned before
it, marked as coming with the move and with no words, since none was asked for then. Every
record's pinned flag stays as it was. Older code then refuses to open that store, as with every
change of layout.
