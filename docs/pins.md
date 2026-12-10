# Chronicle's pins

One of Parsica Chronicle's documents. The [README](../README.md) has the short version, and [the index](index.md) lists them all.

## Pins

A pin puts something in front of every session, which is every conversation you have with Claude
Code, Codex, Claude Chat or ChatGPT. You can pin a record, one thing Chronicle remembers, or a
journal entry, a note, checkpoint or handoff that a session wrote. Every session sees every pin when
it starts, so pins are for what all of them should remember, such as your preferences and standing
instructions.

You do not have to learn this page. Ask any session connected to Chronicle how to pin something, and
it gives you the words to send. Or paste this to Claude or ChatGPT in a chat, and it walks you
through:

```text
Read https://github.com/Antaris-Analytics-LLC/Parsica-Chronicle/blob/main/docs/pins.md and show me the exact words to pin and unpin something in Chronicle.
```

No session can pin for you. A pin reaches every session, so it is an instruction, and only your own
words make one. Chronicle's server checks them. When it is in doubt it refuses and changes no pin,
and the session asks you again.

**To pin, send the command by itself.** Your whole message is one sentence that starts with pin or
unpin:

| You say | What it does |
| --- | --- |
| "Pin it." "Pin this." "Pin that record." | Pins one entry: the one you and the session were just on. |
| "Pin r_0123456789." "Pin r_0123456789 and j_5f6a7b8c9d." | Pins exactly the entries it names. |
| "Pin this: clients never do development work." | Writes what follows the colon as a new record, pinned. The server does not read that text for meaning. |
| "Unpin it." "Unpin the note." "Unpin r_0123456789." | Unpins, the same way. |
| "Replace it and pin it." "Update r_0123456789 and pin it." | Replaces a pinned record with a correction and moves the pin to it. |

`r_0123456789` and `j_5f6a7b8c9d` are ids: a record's starts with `r_`, a journal entry's with `j_`.
Ask the session for one when you want to name an entry.

**A little more is allowed.** In front, up to two words such as yes, ok, sure or please, or go ahead
and, as in "Yes, pin it." or "Ok, go ahead and pin it." After it, a project by its one-word name, a
thanks, or both, as in "Pin it under storefront." or "Pin that one for the website project."

**Anything else, and nothing is pinned.** The session asks you again and shows you the words. Send
the command by itself, in a new message: the refusal changed no pin. These are all refused:

- A reason or a next step in the same sentence: "Pin it and carry on." "Unpin that, it is out of
  date." "Pin it so every session sees it."
- Other words around the command: "Great, pin it." "I want you to pin it." "That looks right. Pin
  it."
- A question, or a sentence that only mentions a pin: "Can you pin that?" "I saw you pin it
  yesterday."
- A description in place of it, this, that or an id: "Pin the deploy window decision."

A refusal costs you one more message. A wrong pin would reach every session.

**"Remember this" is not "pin it".** It saves an ordinary record, as durable and as easy to find as
any other, and the session asks whether you want it pinned. It becomes a pin when you answer with
the command.

**One command, one entry.** To pin or unpin several, name their ids in the one sentence. **To retire
a pin, say unpin:** the entry leaves the pinned list and stays in the store, where Chronicle keeps
everything.

**Which sessions can pin.** A prompt is a message you send to a session, and hooks are the small
helpers that pass each one to Chronicle. A Codex session connected with Chronicle's hooks pins and
unpins as a Claude Code session does: on the same words, with the same refusals. A session with none
of Chronicle's hooks, such as a Codex session on the plugin alone, keeps no prompts, so it can only
suggest a pin, as Claude Chat and ChatGPT do. To make that pin, ask it for the entry's id, then send
"Pin r_0123456789." with that id in a Claude Code session, or in a Codex session with Chronicle's
hooks. Your coding agent can give Codex the hooks with `chronicle codex connect` (see
[Codex](connect.md#codex)).

**To see your pins,** ask a session to list them, or ask your coding agent to open the Pins and tags
page, `/store/pins`, in the store viewer, Chronicle's pages in your browser (see
[Look at the store](features-details.md#look-at-the-store)).

### What the rule cannot stop

The check guards against mistakes. It is not a lock:

- **"Pin it." does not say which entry you meant,** and a session can use it for the wrong one. Name
  the id when it matters. Your words are kept with every pin, and shown beside it on the Pins and
  tags page, so you can catch it.
- **The server takes a session's word** for which session it is, and for the app it runs in.
  Checking both is planned as the first update after this one (see
  [Before you rely on it](../README.md#before-you-rely-on-it)).
- **Text you paste yourself counts as your words,** unless your app marks it as pasted. A message
  that is nothing but a pasted "Pin it." pins.
- **"Pin it." about something else still pins,** when it is sent by itself about a version number or
  a tab. The longer sentences people use for that ("Pin numpy to 1.26.") do not.

## Sources

- [Pins: the details](pins-details.md): every word the server takes and refuses, and why; changing a
  pinned record; where pins are shown and what is kept, the pin log among it; and every limit of the
  check.
- [Codex](connect.md#codex): giving a Codex session Chronicle's hooks.
- [Look at the store](features-details.md#look-at-the-store): Chronicle's pages in your browser.
