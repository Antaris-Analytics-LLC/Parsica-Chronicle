"""The pin rule: which of the user's words make a pin, an unpin, or the replacing of a pinned record.

A pin puts an entry in front of every session, so it is an instruction, and only the user gives one. The rule
reads one prompt, the session's newest, and allows the action only on a command: everything the user typed in
that prompt is one sentence, and that sentence is one of a short list of forms. It does not look for the word pin
and then try to rule out the sentences that do not mean it; a message that is not one of the forms, whole, is
refused, whatever it says.

The forms. In front, at most two of OPENERS (yes, ok, please, let's, sure, go ahead and). Then:

  pin | unpin   it, this or that, with or without a noun          Pin it.  Unpin that note.
  pin | unpin   ids, with or without these, the records and such   Pin r_0123456789.  Unpin these: r_... r_...
  pin | unpin   the, this or that and a noun                       Unpin the note.
  pin           this or that, a colon, and the text to keep        Pin this: <text>. The text is not read.
  replace | update   what, and pin it                              Replace it and pin it.  Update r_... and pin it.

After it, at most a project (under storefront, for the website project) and one of CLOSERS (please, thanks, now).
A question is not a command. The replace forms are the only words a pinned record is replaced on: a plain pin
pins an entry as it is.

The command is the whole message. When the typed text holds any other sentence, nothing is allowed. So words the user
passes on from somewhere else (The guide says, "Open the note. Pin it.") are never taken as their own command, with
quotation marks or without; nor is a command they take back later in the message, or one under a heading that says not
to.

What the user typed (typed). Text a client put in the prompt stands in tagged blocks and is not the user's. The
blocks are taken as one span, from the first opening tag that is closed later to the last closing tag of any
name: what stands before the span and after it is typed, and nothing between two blocks is. A client's block left
open hides the rest of the prompt.

What is a sentence. A sentence ends at a full stop, an exclamation or question mark or a semicolon followed by a
space, and at a blank line. A single line break does not end one; three dots and e.g., i.e., etc., vs. and cf.
end none. A line that begins with a list mark (1. or -) begins a sentence. A line that holds nothing but ids
belongs to the sentence above it, so a list of ids can sit under its sentence. Where the rule ends a sentence
too soon it finds two where the user wrote one, and refuses.

One instruction covers one entry. A sentence that names record or journal ids covers exactly the ids it names.
check() reports the sentence and the ids; the caller (tools.py) holds an entry against them, and the store refuses
a second entry on a sentence that names none.

Text in, a verdict out: no store and no clock. When in doubt it refuses, and the seat asks the user again: a
refusal costs the user one more sentence, and a wrong pin reaches every session.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass

ACTIONS = ("pin", "unpin", "replace")
# What may stand in front of a command, at most two of them. Nothing else.
OPENERS = ("yes", "yeah", "yep", "ok", "okay", "please", "let's", "lets", "sure", "go ahead and")
CLOSERS = ("please", "thanks", "thank you", "now")
NOUNS = ("record", "entry", "note", "memory", "one", "fact", "decision", "preference", "plan", "reference", "anchor",
         "checkpoint", "handoff")
SENTENCE_MAX = 2000         # how much of the sentence a pin's event keeps
NOT_IN_PROMPT = "the quoted words are not in this session's newest prompt"
EXAMPLES = {"pin": "\"Pin it.\" or \"Pin r_0123456789.\"", "unpin": "\"Unpin it.\" or \"Unpin r_0123456789.\"",
            "replace": "\"Replace it and pin it.\""}

_ID = r"[rj]_[0-9a-f]{10}"
_IDS = rf"{_ID}(?:\s*(?:,\s*and\b|,|\band\b)?\s*{_ID})*"
_NOUN = (rf"(?:{'|'.join(NOUNS)}|records|entries|notes|memories|ones|facts|decisions|preferences|plans|references"
         r"|anchors|checkpoints|handoffs)")
_OPEN = rf"(?:(?:{'|'.join(re.escape(opener) for opener in OPENERS)})\s*,?\s+){{0,2}}"
_CLOSE = rf"(?:\s*,?\s*(?:{'|'.join(CLOSERS)}))?"
_PROJECT = r"(?:\s+(?:under|for|in)\s+(?:the\s+)?[\w-]+(?:\s+project)?)?"
_TARGET = (rf"(?:(?:it|this|that)(?:\s+{_NOUN})?"                                                   # pin it
           rf"|(?:(?:the|this|that|these|those)(?:\s+{_NOUN})?\s*:?\s*|{_NOUN}\s*:?\s*|them\s*:?\s*)?{_IDS}"   # ids
           rf"|(?:the|this|that)\s+{_NOUN})")                                                       # the note
_COMMAND = {action: re.compile(rf"{_OPEN}{action}\s+{_TARGET}{_PROJECT}{_CLOSE}") for action in ("pin", "unpin")}
_DICTATED = re.compile(rf"{_OPEN}pin\s+(?:this|that)\s*:\s*\S.*", re.DOTALL)
_REPLACE = re.compile(rf"{_OPEN}(?:replace|update)\s+(?:{_TARGET}\s+)?and\s+pin\s+(?:it|the new one){_PROJECT}{_CLOSE}")

# The tags of a block, whatever its name: <name ...> opens one and </name> closes one.
_OPEN_TAG = re.compile(r"<([A-Za-z][\w.-]*)(?:\s[^<>]*)?>")
_CLOSE_TAG = re.compile(r"</([A-Za-z][\w.-]*)\s*>")
# The blocks a client writes into a prompt. One left open (its closing tag never came) hides the rest of the prompt.
_MACHINE_OPEN = re.compile(
    r"<(?:task-notification|system-reminder|pasted_content|agent-message|command-message|command-name|command-args"
    r"|local-command-stdout|local-command-stderr|local-command-caveat|user-prompt-submit-hook|wake|event"
    r"|webhook-payload|child-session-event|untrusted_external_data)\b", re.IGNORECASE)
_WORD = re.compile(r"[^\W_]+(?:'[^\W_]+)?")
_ENTRY_ID = re.compile(r"(?<![\w-])[rj]_[0-9a-f]{10}(?![\w-])")
_UN_PIN = re.compile(r"\bun[-_\s]+pin\b")
_DASHES = "‐‑‒–—−"          # the hyphens and dashes a keyboard or a phone may put in un-pin
_APOSTROPHES = "’‘ʼ`´"       # and the marks one may put for an apostrophe
_STOP = re.compile(r"([.!?;])(\s+)")
_NOT_AN_END = re.compile(r"(?:\.\.\.|…|\b(?:e\.g|i\.e|etc|vs|cf)\.)$", re.IGNORECASE)
_LIST_MARK = re.compile(r"^(?:[-*•]|\(?\d{1,2}[.)]|\(?[a-z][.)])\s+", re.IGNORECASE)


@dataclass(frozen=True)
class Verdict:
    """What the rule says of one quote: *ok*, or *why* not, as the seat is told it. When ok: the *sentence* of the
    prompt that holds the words, as the user typed it, and *named*, the record and journal ids that sentence names."""
    ok: bool
    why: str = ""
    sentence: str = ""
    named: tuple[str, ...] = ()


def _plain(text: str) -> str:
    """Text as the rule compares it: case set aside, every mark for an apostrophe read as one and every dash as a
    hyphen, and un-pin read as unpin, so no way of typing it turns the user's unpin into a pin."""
    for mark in _APOSTROPHES:
        text = text.replace(mark, "'")
    for mark in _DASHES:
        text = text.replace(mark, "-")
    text = text.replace("“", '"').replace("”", '"')
    return _UN_PIN.sub("unpin", text.casefold())


def words(text: str) -> list[str]:
    """The whole words of a text, in order."""
    return _WORD.findall(_plain(text))


def typed(prompt: str) -> str:
    """The part of a prompt the user typed: what stands before the first tagged block and after the last one.

    The blocks are taken as one span. It begins at the first opening tag that is closed later, by a closing tag of
    its own name, and ends at the last closing tag of any name. A block's own tags are an opening tag closed later
    and a closing tag, so the span holds every block whole, and no tag written inside a block, or anywhere else,
    can make the span shorter: nothing in a block and nothing between two blocks is ever typed text. A tag that is
    never closed, such as a placeholder the user typed, begins no span. Where the tags do not pair up the rule
    keeps the less: nothing before a closing tag that no block opened, and nothing after a client's block left
    open."""
    text = prompt
    closing = list(_CLOSE_TAG.finditer(prompt))
    if closing:
        last = {tag.group(1).lower(): tag.start() for tag in closing}      # each name's last closing tag
        begins = 0                                                         # a closing tag no block opened
        for tag in _OPEN_TAG.finditer(prompt):
            if tag.start() > closing[0].start():
                break
            if last.get(tag.group(1).lower(), -1) > tag.start():
                begins = tag.start()
                break
        text = f"{prompt[:begins]} {prompt[closing[-1].end():]}"
    left_open = _MACHINE_OPEN.search(text)
    return text[:left_open.start()] if left_open else text


def named_ids(text: str) -> tuple[str, ...]:
    """The record and journal ids a text names, each once, in the order they come."""
    return tuple(dict.fromkeys(_ENTRY_ID.findall(text.lower())))


def _ids_only(part: str) -> bool:
    """Whether a line or a fragment holds ids and nothing else but separators and the word and."""
    return bool(_ENTRY_ID.search(part.lower())) and all(word == "and" for word in words(_ENTRY_ID.sub(" ", part.lower())))


def sentences(text: str) -> list[str]:
    """Typed text as sentences, in order. A sentence ends at a full stop, a question or exclamation mark or a
    semicolon followed by a space, and at a blank line; three dots and e.g., i.e., etc., vs. and cf. end none. A
    single line break ends none: the line below carries the sentence on. Two kinds of line stand apart: one that
    begins with a list mark begins a sentence, and one that holds nothing but ids belongs to the sentence above
    it, and the line after it begins a sentence."""
    out: list[str] = []
    for paragraph in re.split(r"\n[ \t]*\n", text):
        units: list[str] = []
        closed = True                                   # whether the next plain line begins a unit
        for line in (raw.strip() for raw in paragraph.split("\n")):
            if not line:
                continue
            marked = _LIST_MARK.match(line)
            body = line[marked.end():] if marked else line
            if units and _ids_only(body):
                units[-1] = f"{units[-1]} {body}"
                closed = True
            elif marked or closed or not units:
                units.append(body)
                closed = False
            else:
                units[-1] = f"{units[-1]} {line}"
        for unit in units:
            start = 0
            for stop in _STOP.finditer(unit):
                piece = unit[start:stop.end(1)]
                if _NOT_AN_END.search(piece):
                    continue
                if piece.strip():
                    out.append(piece.strip())
                start = stop.end()
            if unit[start:].strip():
                out.append(unit[start:].strip())
    merged: list[str] = []
    for part in out:                                    # ids after a full stop still belong to the sentence above
        if merged and _ids_only(part):
            merged[-1] = f"{merged[-1]} {part}"
        else:
            merged.append(part)
    return merged


def _holds(run: list[str], wanted: list[str]) -> bool:
    return any(run[i:i + len(wanted)] == wanted for i in range(len(run) - len(wanted) + 1))


def in_any_prompt(quote: str, prompts: Sequence[str]) -> bool:
    """Whether *quote* is in one of *prompts* as whole words, read as the rule reads them. The pin rule asks it of a
    session's prompts only when check() found the words nowhere in the newest, so a prompt that holds them is an
    older one. Found by the Codex pin tests: the check before this read the prompts as plain text,
    so "pin" inside "spinning", or "pin that" inside "un-pin that", was said to be in an older prompt of a session
    that had none."""
    wanted = words(quote)
    return bool(wanted) and any(_holds(words(prompt), wanted) for prompt in prompts)


def _question(sentence: str) -> bool:
    return sentence.rstrip(" \t\"')]").endswith("?")


def is_command(action: str, sentence: str) -> bool:
    """Whether the whole sentence is one of the forms for *action*: pin, unpin or replace."""
    if _question(sentence):
        return False
    body = re.sub(r"\s+", " ", _plain(sentence).strip().rstrip(" \t.!\"')]")).strip()
    if action == "replace":
        return bool(_REPLACE.fullmatch(body))
    return bool(_COMMAND[action].fullmatch(body)) or (action == "pin" and bool(_DICTATED.fullmatch(body)))


def _not_a_command(action: str, sentence: str) -> str:
    if _question(sentence):
        return "the user's sentence is a question, not an instruction"
    if action == "replace":
        return ("the user's sentence does not say to replace it: a pinned record is replaced only on a sentence "
                f"that begins with replace or update and ends with and pin it, as in {EXAMPLES['replace']}")
    return (f"the user's sentence is not a plain command to {action}. One begins with {action}, with at most yes, "
            "ok, please, let's, sure or go ahead and in front; names it, this, that or ids; and says nothing else, "
            f"as in {EXAMPLES[action]}")


def _not_alone(action: str) -> str:
    made = {"pin": "a pin is made", "unpin": "an unpin is made", "replace": "a pinned record is replaced"}[action]
    return (f"the user's message holds more than the command: {made} only when the command is everything they typed "
            f"in that message, as in {EXAMPLES[action]}, and with any other sentence around it the server refuses, "
            "so that words they pass on from somewhere else are never taken as their own")


def check(action: str, quote: str, prompt: str) -> Verdict:
    """Whether *quote* is the user's command to *action* (pin, unpin or replace) in *prompt*, the session's newest."""
    if action not in ACTIONS:
        raise ValueError(f"unknown action {action!r}")
    word = "pin" if action == "replace" else action
    wanted = words(quote)
    if not wanted:
        return Verdict(False, "the quote holds no words")
    if word not in wanted:
        if action == "pin" and "unpin" in wanted:
            return Verdict(False, "the quoted words say unpin, and this call asks for a pin")
        if action == "replace":
            return Verdict(False, "the quoted words do not hold the word pin: a pinned record is replaced only when "
                                  f"the user says to replace it and pin it, as in {EXAMPLES['replace']}")
        return Verdict(False, f"the quoted words do not hold the word {action}: "
                              f"{'a pin' if action == 'pin' else 'an unpin'} is made only when the user says "
                              f"{action}")
    text = typed(prompt)
    every = sentences(text)
    found = [index for index, sentence in enumerate(every) if _holds(words(sentence), wanted)]
    if not found:
        if _holds(words(text), wanted):
            return Verdict(False, "the quoted words run across more than one sentence: a command is one sentence, "
                                  "and everything the user typed in that message")
        if _holds(words(prompt), wanted):
            return Verdict(False, "the quoted words are inside a notification, pasted text or another tagged "
                                  "block, which is not what the user typed")
        return Verdict(False, NOT_IN_PROMPT)
    for index in found:
        if not is_command(action, every[index]):
            return Verdict(False, _not_a_command(action, every[index]))
    if len(every) > 1:
        return Verdict(False, _not_alone(action))
    sentence = re.sub(r"\s+", " ", every[0]).strip()
    return Verdict(True, "", sentence[:SENTENCE_MAX], named_ids(sentence))
