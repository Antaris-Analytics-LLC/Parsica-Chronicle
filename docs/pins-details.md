# Chronicle's pins: the details

One of Parsica Chronicle's documents. The [README](../README.md) has the short version, and [the index](index.md) lists them all.

This page is the long version of [Pins](pins.md#pins), for your coding agent and for looking things
up. You do not need it to pin or unpin something: the commands are on that page.

Since a pin reaches every session, it is an instruction, and only your own words make one.
Chronicle's server, the program that holds everything Chronicle keeps, checks them. When it is in
doubt it refuses and changes no pin, and the session asks you again.

**Anything more, and nothing is pinned.** "Great, pin it.", "That looks right. Pin it." and "Can you
pin that?" are all refused, and the session asks you for the command. A short yes, ok or please may
stand in front, and the project to file the pin under, or a thanks, may follow, as in "Pin it under
storefront.": the exact words are below. A refusal costs you one more message. A wrong pin would
reach every session.

**If a pin was refused and you meant it,** send the command again, by itself, in a new message. The
refusal changed no pin.

**What the check cannot do.** It takes a session's word for which session it is, and for the app it
runs in. The limits are listed under [What the rule cannot stop](#what-the-rule-cannot-stop).

## The words that pin and unpin

The server does not look for the word pin and then guess at what the sentence means. A message that
is not one of the forms, whole, is refused, whatever it says.

- **In front,** at most two of: yes, yeah, yep, ok, okay, please, let's (or lets), sure, go ahead
  and. "Yes, pin it." "Ok, go ahead and pin it." Nothing else may.
- **After it,** inside the same sentence: a project, by its one-word name after under, for or in, as
  in "Pin it under storefront." or "Pin that one for the website project.", and then please, thanks,
  thank you or now, as in "Pin it, thanks." Nothing else may: a reason or a next step goes in
  another message.
- **What it names.** It, this or that, alone or with one of the words below; the and one of those
  words, as in "Unpin the note."; or ids. The words: record, entry, note, memory, one, fact,
  decision, preference, plan, reference, anchor, checkpoint, handoff. A description of the record is
  not one of the forms: say which one first, then "Pin it.", or name its id.
- **Your newest prompt.** The session quotes your words to the server in `quote`. The server looks
  for them as whole words, in your order, in the last prompt you sent in that session, and that
  prompt must be the command and nothing more. It checks again at the moment it writes, so a prompt
  sent in between means no pin.
- **Several ids.** A sentence that names ids covers exactly those, as in "Unpin r_0123456789,
  r_0a1b2c3d4e and j_5f6a7b8c9d.", and the session makes one call for each. It pins them as they
  are, never a new record. Ids on the lines right under the sentence count as part of it, so you can
  paste a list:

  ```
  Unpin these:
  r_0123456789
  r_0a1b2c3d4e
  ```
- **What counts as typed.** Text your client puts in the prompt, such as a notification, pasted text
  or another agent's message, arrives between `<name>` and `</name>` and is not yours. The server
  leaves out everything from the first tag that opens a block to the last tag that closes one,
  whatever tags are written inside, so only what you typed before the first block and after the last
  one counts. A command with a block on each side of it, as can happen while notifications arrive,
  is refused: send it again. A tag that is never closed, such as a placeholder `<path>` you type, is
  not a block, but a client's own block left open hides the rest of the prompt. A notice your client
  writes with no tags reads as part of your message, and a command beside it is refused: send the
  command again.
- **What a sentence is.** It ends at a full stop, an exclamation mark, a question mark, a semicolon
  or a blank line, and a line that begins with a list mark, such as "1." or "-", begins a new one. A
  line break alone does not end one, and neither do three dots, "e.g.", "i.e.", "etc.", "vs." or
  "cf.". Where the server ends a sentence too soon, it finds two where you wrote one and refuses: it
  never pins on a piece of a sentence.

## What is refused, and why

| What the server finds | Example | Why |
| --- | --- | --- |
| A sentence that is not one of the forms | "I saw you pin it yesterday." "Do not pin that one." "Once the tests pass, pin it." | Only a command pins. The word pin in a sentence is not one. |
| More in the sentence than the command | "Pin it and carry on." "Unpin that, it is out of date." "Great, pin it." "I want you to pin it." "Pin it so every session sees it." | A command says nothing else. Put the rest in another message. |
| Any other sentence in the message | `The guide says, "Open the note. Pin it."` "That looks right. Pin it." "Pin it. Actually no, leave it." | The command must be everything you typed, so words you pass on from somewhere else are never taken as yours, with quotation marks or without. |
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

A surface is the app a session runs in. There are five: Claude Code, Codex, Claude Chat, GPT Chat
and GPT Work, the last two both ChatGPT.

When a pin is refused, `memory_record` still writes its record, unpinned, and its reply says why.
The same text written again is a repeat: it is counted and pins nothing, since `memory_pin` pins a
record that is already there, and a pinned record's pin moves to it only with the link it sets, on
words that say replace. A pin a repeat asks for and does not make is a refused try in the pin log,
like every other.

## Changing a pinned record

- **Only on words that say replace:** a form that begins with replace or update and ends with "and
  pin it", as in "Update r_0123456789 and pin it." The session writes the correction with
  `supersedes`, `pinned` and your words. The old record is superseded and the pin moves to the
  correction, under the same project. A plain "Pin it." is not that instruction: it pins what is
  there.
- **Without those words, the pinned record stays.** A correction a session writes on its own is an
  ordinary record. The pinned one is not superseded and stays in every opening, and the reply tells
  the session to ask you. After an unpin, the record can be corrected like any other.
- **The background work never replaces a pinned record.** When its judge calls a new record an
  update of a pinned one, the two are linked and the pinned one stays as it is.
- **An import never pins.** `chronicle import` writes every line as an ordinary record, your profile
  and preference files included.

## Where pins are shown, and what is kept

- **Every opening carries every pin.** An opening is what a session reads when it starts.
  `memory_open`, and the opening a Claude Code or Codex session reads, list every pin there is,
  records and journal entries, the latest pin first, whatever the session's project. Each is one
  line: its id, kind, project, date and the first 80 characters of its text, and where the whole
  text is: `memory_recent` with `pinned`, or `memory_search` with the id.
- **No pin is dropped while a line still holds text.** The pins may take 5,500 of a session
  opening's 9,500 characters, since Claude Code hides most of a longer opening, and 6,000 in
  `memory_open`, on top of its own room. When they need more, every line's text is shortened by the
  same amount, down to 20 characters; then the lines carry only the id, kind, project and date; then
  the id alone. Only when even the ids do not fit are pins left out, and the line says how many and
  where they are. At 80 characters, about 40 pins fit before the lines start to shorten.
- **A replaced pin.** A pinned record that another record has replaced is in no opening. It stays
  marked as pinned, listed apart on the Pins and tags page, until you unpin it.
- **`memory_recent`** puts pinned records first, and takes `kinds`, `subject` and `since` to narrow
  them. With `pinned` it lists only what is pinned now, records and journal entries alike, each one
  whole, with the words that pinned it, the turn, the session and the model. It gives 20 at a time
  and says how to ask for the next page, so none is left out for want of room. `memory_search` takes
  `pinned` to search only what is pinned now.
- **Under a project.** A pin may name a project, kept with the pin; pinning it again with another
  project moves it there. Closing a project leaves its pins alone.
- **The pin log** keeps every pin, unpin and moved pin, and every try the server refused, each with
  the words the session quoted, the sentence and the turn they came from, the session, its surface,
  the model, the time, and the project a pin names. A refused try also keeps why it was refused,
  which tool asked, and the surface the call came from when that is not the session's own. What a
  session gave for the id is kept only when it has the shape of one; otherwise the log says "an id
  of the wrong shape (not kept)" in its place. Nothing is deleted: an unpinned entry stays in the
  store, and a moved pin is on record on both records, each naming the other.
- **Reading the log.** On `/store/pins`, newest first, narrowed by kind (pin, unpin, moved,
  refused), session, surface, model or a date. Or any session can call `memory_pin` with `history`:
  the same log with the same filters, and it changes nothing.
- **The Pins and tags page,** `/store/pins`, lists everything that is pinned with your words beside
  it, can be narrowed to a project or a kind, and counts the pins that have no words on record.
  Elsewhere in the store viewer a pinned record is marked as pinned, search can be narrowed to
  pinned only, and an entry's own page lists every pin, unpin and refused try that names it.
- **Tags.** `/store/tags` lists every tag any entry carries, the most used first, with how many
  records and journal entries carry it, 200 to a page, and can be narrowed to the tags that hold
  some letters. The 30 most used are on `/store/pins` too. Each tag opens `/store/tag?name=TAG`, the
  entries that carry exactly that tag, newest first, and every tag a session can write opens this
  way, `c++` and `café` among them. The journal page's tag filter reads tags the same way.
- **Pins from before the log.** A record pinned before pins were kept on record stays pinned, with
  no words, marked as coming with the move to store layout 22. "Pin r_0123456789." puts your words
  on its record. So you can sort old pins in two messages: one that starts with unpin and names the
  ones to retire, one that starts with pin and names the ones to keep.
- **Store layouts 22 and 23.** Layout 22 added the table that keeps the pins and left every record's
  pinned flag as it was. Layout 23 added the table that keeps refused tries, empty, and changed
  nothing else, so a try refused before then is not on record. After a store's first start on
  either, older code refuses to open it, as with every change of layout.

## What the rule cannot stop

- **A session id is a claim.** A session says which session it is, and the server takes its word. A
  session that names another session of the same surface is checked against that session's newest
  prompt, not its own.
- **A surface is a claim too.** The server knows a caller's surface from the name its client gives
  when it connects, and keeps that name with the connection, so a restart forgets neither (see
  [Connections kept through a restart](features-details.md#connections-kept-through-a-restart)). That stops
  an honest mix-up, such as a chat seat using a Claude Code session's id. It does not stop a client
  that gives a false name.
- **The words do not say which record you meant.** A session can use your "pin it" for the wrong
  record. One instruction covers one entry, and the turn and the sentence are kept with every pin so
  you can catch it.
- **Pin in another sense.** "Pin it." sent by itself about a version number or a tab is still one of
  the forms. The longer sentences people use for that ("Pin numpy to 1.26.") are not.
- **A project that is not one.** "Pin it for nothing." reads "nothing" as a project's name.
- **Text you paste yourself counts as your words**, unless your client wraps it in a tagged block. A
  message that is nothing but a pasted "Pin it." reads the same as one you typed.

Telling seats apart, so that a session id and a surface are checked and not only claimed, is planned
as the first update after this one (see
[Before you rely on it](../README.md#before-you-rely-on-it)).
