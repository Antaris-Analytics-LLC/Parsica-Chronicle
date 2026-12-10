# Chronicle's background work: the details

One of Parsica Chronicle's documents. The [README](../README.md) has the short version, and [the index](index.md) lists them all.

You do not need this page to switch the background work on or off:
[The background work](background.md#the-background-work) has those steps. This page holds the rest,
for your coding agent and for looking things up: every provider and setting, how turns are read and
calls counted, what happens when a job fails or is cut short, and what was checked. The prompts are
in [What the background work sends](background-prompts.md).

`chronicle` on this page is the same program as `python -m parsica_chronicle`. After setup on your
own computer it is in the store folder: `program/bin/chronicle`, or `program\Scripts\chronicle.exe`
on Windows. Each command uses the store folder `--store` names, else the one `CHRONICLE_STORE_PATH`
names, else `.chronicle` in your home folder when a Chronicle is there, but never on a computer that
connects to one in the cloud. In a folder that holds a connection to a Chronicle in the cloud, the
commands that set or show a setting refuse, and say where that Chronicle's settings are changed.
`--run`, on `redo` and `reread`, is for a copy of a store, so it never falls back to that usual
folder: name the copy's folder. With the background work off, each session describes its own entries
with `gist`, `keywords` and `search_queries` on `journal_write` and `memory_record`.

## Providers and settings

**The providers,** each with the name `CHRONICLE_PROVIDER` takes, its key, and what else it needs:

| Provider | `CHRONICLE_PROVIDER` | Its key | What else it needs |
| --- | --- | --- | --- |
| Anthropic | `anthropic` | `ANTHROPIC_API_KEY` | Nothing. The model defaults to `claude-haiku-5-5`. |
| OpenAI | `openai` | `OPENAI_API_KEY` | Nothing. The model defaults to `gpt-6-luna`. |
| Azure OpenAI | `azure` | `AZURE_OPENAI_API_KEY` | `CHRONICLE_MODEL`, which is the name of your deployment, and `CHRONICLE_BASE_URL`, which is your resource's address, such as `https://YOUR-RESOURCE-NAME.openai.azure.com` |
| Amazon Bedrock | `bedrock` | `AWS_BEARER_TOKEN_BEDROCK`, or AWS's own credentials | `CHRONICLE_MODEL`, as Bedrock names it, such as `us.anthropic.claude-haiku-5-5`, and your AWS region in `AWS_REGION` |
| Amazon Bedrock, Messages API | `bedrock-mantle` | `AWS_BEARER_TOKEN_BEDROCK`, or AWS's own credentials | `CHRONICLE_MODEL`, such as `anthropic.claude-haiku-5-5`, and `AWS_REGION` |
| Google Gemini | `google` | `GEMINI_API_KEY` | `CHRONICLE_MODEL` |
| OpenRouter | `openrouter` | `OPENROUTER_API_KEY` | `CHRONICLE_MODEL` |
| Groq | `groq` | `GROQ_API_KEY` | `CHRONICLE_MODEL` |
| Ollama | `ollama` | None needed. `OLLAMA_API_KEY` is read when it is set, for Ollama's own cloud. | `CHRONICLE_MODEL`. The server is this machine's unless `CHRONICLE_BASE_URL` gives another. |
| Any other server that speaks OpenAI's chat completions format | `custom` | `CHRONICLE_API_KEY`, when the server wants one | `CHRONICLE_MODEL` and `CHRONICLE_BASE_URL` |

**Supported:** the first five rows, which are Claude on Anthropic's API and on Amazon Bedrock, both
ways in, and OpenAI on its own API and on Azure. **Not supported yet:** Google Gemini, OpenRouter,
Groq, Ollama and a custom server. Those five rows are in the code, with tests that never call the
provider, and what this page says about them describes what the code does, not something that has
been checked against the live service. **What was checked:** each row against the provider's own
documentation, and the requests Chronicle sends against the SDKs. OpenAI and Google were also called
for real; the others were not.

**The other settings.** With `CHRONICLE_PROVIDER` unset or `none`, the default, no model is called
and no key is read; with it set, only the keys of the providers in use are read. On your own
computer the provider, its key and the first five settings below can be saved with a command instead
(see [Commands for each setting](local.md#commands-for-each-setting)), and a setting in the
environment wins over a saved one, but for a saved provider of `none`: it switches the background
work off even where the environment names a provider.

| Setting | What it does |
| --- | --- |
| `CHRONICLE_MODEL` | The main model, its name taken as you type it. |
| `CHRONICLE_FALLBACK_MODELS` | The models tried after it when it refuses or fails, in order, comma separated; `none` turns fallbacks off. One on another provider is written `provider=model` and uses that provider's own key, as in `claude-sonnet-5, openai=some-model`; a provider with no key left is passed over. With Anthropic the default is `claude-sonnet-5-5`, then `claude-sonnet-5`, then `claude-sonnet-4-6`; with OpenAI, `gpt-6.1-terra`, then `gpt-6.2-sol`, then `gpt-6.1-sol`; elsewhere there is none. Each fallback costs more for each call than the small model it follows. |
| `CHRONICLE_BASE_URL` | The provider's address, asked for only where it differs by account or machine. `CHRONICLE_<PROVIDER>_BASE_URL` gives it for one provider by name, which a fallback's provider needs. An address has to start with `https`, unless it is this machine or a private network address. |
| `CHRONICLE_EFFORT` | How hard the model is asked to think, as one of the values the provider takes. `default` sends none and leaves it to the model. Unset, Anthropic, OpenAI and Amazon Bedrock are sent `low`, and the others none. |
| `CHRONICLE_PRICE_IN`, `CHRONICLE_PRICE_OUT` | What the main model costs, in US dollars per million tokens in and out, for the dollar figures. Both or neither. They win over the prices Chronicle knows by itself. |
| `CHRONICLE_STRETCH_CHARS` | A stretch of a session's turns closes before its tenth turn once the clipped text of its turns reaches this many characters: 48,000 by default, from 12,000 to 120,000. A busy session's checkpoint then covers fewer turns, so it fits. |
| `CHRONICLE_WORKER_CONCURRENCY` | Worker threads: 2 by default, 16 at most. (`CHRONICLE_INGEST_CAP`, which capped the records written from one stretch of turns, is no longer read: there is no cap on the records. Where it is still set, `/health` says so.) |

- **The SDK,** the library that reaches a provider, is an extra, since on its defaults Chronicle
  calls no model: `pip install -e ".[anthropic]"` for Anthropic and Amazon Bedrock, and
  `pip install -e ".[openai]"` for every other provider, from a copy of the code. On your own
  computer, `chronicle provider NAME` installs it by itself, into the Python that runs Chronicle and
  from the Python Package Index, so that step needs the network. `chronicle fallbacks` does the same
  for a fallback on another provider. `chronicle key` installs the keyring package the same way,
  before it asks for a key: it is what reaches your computer's keychain. No SDK is installed with
  the background work off, and nothing at all where Chronicle was not installed with pip, as in the
  container, which is built with Anthropic's and OpenAI's SDKs. Where the one a provider needs is
  missing, the service still starts, the worker stays off and jobs wait in the queue; `/health` and
  `chronicle settings` name the package and the line that installs it.
- **Amazon Bedrock** serves Anthropic's models, through the Bedrock clients in Anthropic's SDK, two
  ways in. `bedrock` uses Bedrock's model call API, which serves every Claude model on Bedrock;
  newer models are named by an inference profile, such as `us.anthropic.claude-sonnet-5-5` or
  `global.anthropic.claude-fable-5-2`. `bedrock-mantle` uses Anthropic's Messages API on Bedrock,
  with names such as `anthropic.claude-haiku-5-5`, for the models Anthropic offers there. Which
  models each one serves, and in which regions, can change, and your account has to be given each
  model: `chronicle enrich --check --fallbacks` asks each model in the chain and says which
  answered. A refusal that says the account may not use a model (a private marketplace that has not
  approved it, or an agreement still being made) moves the job on to the next model, and the key
  stays in use; a key or signature that is refused is set aside, as on any provider.
- **Signing in to Bedrock.** A Bedrock API key is used when there is one, in
  `AWS_BEARER_TOKEN_BEDROCK`, or saved with `chronicle key bedrock`. It is the quickest way to
  start, but AWS says a long-term key is for trying things out, and a short-term one lasts 12 hours
  at most. With no key, each request is signed with AWS's own credentials, wherever AWS finds them:
  an instance role when Chronicle runs on AWS, a profile, or AWS's own variables. AWS and Anthropic
  recommend that way, and it leaves Chronicle holding no secret for Bedrock at all. It needs AWS's
  library beside Anthropic's SDK, and `pip install -e ".[bedrock]"` brings both. On your own
  computer, so does picking either one, with its model named in the same step:
  `chronicle provider bedrock --model NAME` or `chronicle provider bedrock-mantle --model NAME`. The
  region is AWS's own setting, `AWS_REGION` or the profile's.
- **JSON.** Chronicle asks each model for JSON that fits a schema. Where a server cannot hold an
  answer to a schema, Chronicle asks for plain JSON instead and checks the answer itself.
- **What is kept.** Requests to OpenAI and Azure are sent with `store` set to false, which asks the
  API not to save the response. Every checkpoint and record the background work writes keeps the
  model that answered, by the name its provider gave in the reply where it gave one, and its
  prompt's version (see [Which model wrote it](features-details.md#which-model-wrote-it)).
- **Dollars.** Chronicle knows the prices of Anthropic's, OpenAI's and Google's current models, and
  of the models Groq lists a public price for, each on its own provider's API, as that provider's
  price page gave them in late 2026. A price page changes, so check a figure that matters against
  the page. For any other main model, and for one on Azure, Amazon Bedrock, OpenRouter, Ollama or a
  server of your own, give the price with `chronicle price` or the two price settings. They price
  the main model only. A model with no price, a fallback included, has its calls counted in tokens,
  with no dollar figure.

## How turns are read, and every call counted

**Every turn is read whole**, a Codex turn exactly as a Claude Code turn: every character of every
prompt and reply reaches a model. One call is given at most 200,000 characters of turns, and a
stretch that holds more is split by its turns before any call is made.

- **Too much for one reply.** When a reply for the records runs out of room, the stretch is split in
  two by its turns and each half is read on its own, again and again if need be, before any later
  stretch of the same session, so the turns are always read in their order. One turn cannot be split
  by turns, so one whose records run out of room, or one over 200,000 characters, is read in parts,
  each part a call of its own, and its records are written together as one, each naming the model
  that answered its part. A part is cut in two again when it has to be, down to about 4,000
  characters; a part that small that still runs out of room fails the job, on the failures line
  every session sees, and nothing from that turn is written. `/health` counts the splits, and the
  turns read in parts as `turns_in_parts` under `ingest`.
- **A reply cut by thinking.** A model's thinking counts against the same limit as its answer. A
  reply counts as cut by thinking when it stopped at its limit and holds no answer at all, or when
  the provider reports that thinking took at least half of what the reply wrote. Nothing is split on
  it: the same model is asked once more with twice the room, and if thinking cuts that reply too,
  the next model is asked. A stretch that every model leaves that way is tried again after a wait,
  like any failed job. This holds for every call the background work makes, and `/health` counts
  those replies as `thinking_cuts`.

**Every call, counted.** One for each entry written, the server's own entries included. One for each
update or challenge the link rule proposes. For every stretch of mirrored turns, one for the
checkpoint and one for the records, with one more when a checkpoint has to be rewritten to fit, one
for the judge when any of the records has records near it, one more for each half when a reply for
the records runs out of room, one for each part of a turn read in parts, and one more when a reply
is cut by the model's thinking and asked again. A call that is refused or fails is tried again on
the next model. With the default models that next model costs more for each call than the first;
`CHRONICLE_FALLBACK_MODELS=none` keeps every call on the first. `/health` lists the calls, the
tokens and the dollars by day, as `chronicle stats` does.

**Switching it on never reaches back.** Turns mirrored while it was off get no checkpoint, and
entries written while it was off keep what their sessions gave them. One command does reach back,
and only when you run it: `chronicle enrich --backfill` queues the model for every entry it has not
described yet, the ones a session described included. Add `--dry-run` to see the count and an
estimate first.

## When a job fails, in full

A job fails for good when every model refuses it, when the credential gate refuses what a model
wrote, or after its fourth try. It stays in the store with its reason, on `/health` and in
`chronicle stats`, and until it is cleared every session's opening and every `memory_open` reply
starts with one line that counts the failures still open, for example:

```text
Chronicle: 3 jobs failed and not cleared (2 checkpoint, 1 ingest), newest <day> <month>: checkpoint over the cap; details on /health.
```

`<day> <month>` is the newest failure's day of the month and the month's short name, with its year
after them when that is not this year. A failure is cleared one of two ways, and nothing is deleted
either way:

- **On its own,** when a later job of the same kind and target finishes: the same stretch's
  checkpoint or ingest, or the same entry's enrichment. The row is marked cleared by that job and
  stays.
- **By hand:** `chronicle jobs failed` lists the failed jobs with their clear marks, and
  `chronicle jobs clear <id> ... --reason "..."` (or `--all`) marks them cleared, with the reason
  kept on each row. No tool clears one: a session cannot hide a failure from the next.

`chronicle redo` runs the failed checkpoint and ingest jobs again. It lists each one with its
stretch, where its turns are, the size of its input and the lengths the models wrote; then it queues
each again under its own stretch, the checkpoint with its ingest, for the service's worker to take.
`--dry-run` lists and queues nothing. `--run` also works the queue in that process, for a copy of a
store where no service runs, and prints every checkpoint it wrote; it needs the background work on,
with its key, and its calls are paid like any others. Each entry is dated at its stretch's last
turn. A redo that lands clears its failed job, so running it twice is safe.

**A job cut short.** A stop, a crash or an error in the middle of a job loses nothing, and nothing
is done twice.

- **Each write is whole,** in one transaction: a checkpoint with its enrichment job; a stretch's
  records with their sightings, the judge's links, their enrichment jobs, the stretch's counts on
  `/health` and its receipt. `memory_record` and `journal_write` put each entry in with its
  enrichment job the same way.
- **The job runs again.** One left running when the service stopped goes back to the queue when the
  service starts. One that raised an error is tried again after a wait, up to its fourth try.
- **A second run makes no second call.** It finds the checkpoint in the journal, or the stretch's
  receipt, and does only what the first run left undone: for each record the receipt names, the link
  rule's links, a check for each of them and an enrichment job, where it never had one; for a
  checkpoint, its enrichment job. An enrichment or a check that ran before, or failed, is not queued
  again.
- **The receipt is the only thing that says a stretch was read.** It is written with the stretch,
  for exactly those turns of that session, with the job that ran it, the model and the prompt, and
  also when the reply held nothing to keep, so an empty stretch is read once and counted once. A
  record or a sighting that names the same turns is no receipt: a session can write one by hand, and
  the stretch is still read. Turns that hold a receipt are never written a second time: a second run
  that read them while the first one wrote keeps nothing and ends. `chronicle redo` goes by the
  receipt as well.

**One gap remains.** No job runs a `memory_record` call again, so a crash right after its write
leaves the record without the link rule's links. `chronicle links backfill` adds them, and calls no
model.

**Store layouts 15 and 17.** Layout 15 added the clear mark, with every failure already there still
open. Layout 17 added the receipts, and its first start gives one to every stretch read before then:
each finished ingest job, and each job not finished whose stretch is in the store all the same,
going by the records or sightings the background work wrote for those turns, never by one written by
hand, whatever its tags, since any session can set `auto`. After a store's first start on either,
older code refuses to open it, as with every change of layout.

## Long turns read before

Until prompt `ingest-5`, the records job was given each prompt and each reply in at most 6,000
characters: the first 3,000 and the last 3,000. What only the middle of a long one says never
reached a model. `turns_clipped` on `/health` is how many turns were read that way, and nothing adds
to it now. Those turns are still in the store whole, live or archived, so the middles can be read
later.

**Reading them is not switched on in this version.** Two further readings of a turn are built and
both are off: the re-read of those middles, and the reading of a Codex message that arrives late.
They are not settings. Nothing in the configuration, the environment or the command line turns
either on; a later version switches them on. Until then nothing queues a further reading, no turn is
read a second time, and the table that keeps the readings stays empty. That table came with store
layout 21, whose first start adds it and changes nothing else; older code then refuses to open that
store, as with every change of layout.

- **What works now is the list,** `chronicle reread --dry-run`. It finds every turn with a prompt or
  a reply over 6,000 characters, sorted by where it stands: to read, already queued, already read,
  read whole (nothing was left out), never read at all, or left alone because its session has ingest
  off. It prints the count of turns and of characters for each, and one line for every turn the
  re-read would read. It prints no text from any turn. Without `--dry-run`, and with `--run` too, it
  prints the same list, says the re-read is not switched on, and queues nothing. A turn whose
  stretch was never read is not the re-read's, and the list says whose it is: `chronicle redo`'s
  where a failed job covers it (run that, and the stretch is queued again and read whole); otherwise
  it is read whole when its waiting job runs or its stretch closes.
- **Once the re-read is on,** it reads only the middle that was left out, once, from 300 characters
  back into what was read, so that no sentence is cut. The start and the end were read before and
  are not sent again, and a middle longer than one call is read in parts. It writes records like any
  others, tagged `auto`, through the duplicate check and the judge, each keeping the turn it came
  from and `reading:middle` in its refs. The checkpoints of those stretches were written from the
  same cut text and are not written again. `--run` works the queue in that process, for a copy of a
  store where no service runs; without it the service's worker takes the readings. `/health` shows
  `readings_due` go down and `middles_read` under `ingest` go up; until the re-read is on, both stay
  at 0.
- **A Codex message that arrives late.** Codex can report a turn as interrupted: the stretch is read
  with the gap, and the missing prompt or reply comes later. The server stores it on that turn, as
  it always has. Until its reading is switched on, what a late message says is in the conversation
  copy and in no record. Once on, the message queues a reading of that one turn, whole; its records
  keep `reading:late` in their refs, and `/health` counts them as `late_read` under `ingest`. A
  Claude Code turn cannot be filled in later, so this never happens there.

## What each job writes

Each prompt, with what it sends, is in [What the background work sends](background-prompts.md). This
is what becomes of each answer.

- **Enrichment, `enrich-1`.** It writes the entry's gist, keywords and search questions, in place of
  what a session gave. It adds tags, fills in a project the writer left out, except for a record
  whose words are a record of that project already, and keeps the names, claims and open items it
  found. It never changes the entry's text.
- **A checkpoint, `checkpoint-3`.** It writes one journal checkpoint, tagged `auto`. Each list has a
  line limit, and the whole a cap of 2,000 characters. A line longer than the 110 characters asked
  for is kept while the whole fits (since `checkpoint-3`; until then such a line was rejected even
  in a checkpoint that fit). A reply with a list over its limit, or over the cap, is rejected whole,
  never cut, and the same model gets one rewrite with the rewrite's message; a second miss moves the
  work to the next model.
- **Ingest, `ingest-5`.** It is queued with each checkpoint, right after it, so a checkpoint that
  fails holds none back. It writes every record the model returns, generously, with no cap on how
  many, tagged `auto` and marked inferred, in any of six kinds, `plan` among them. One the session's
  project holds already becomes a sighting of it; one that only another project holds is written
  here too, linked to that record; and the judge then sorts the repeats and updates among the rest
  (see [Repeats in other words](features-details.md#repeats-in-other-words)). Passing status (what is
  waiting on a review or a merge, test counts, where the work stopped) is left to the checkpoint.
- **The judge, `judge-2`.** It labels each record new, stored or updates, with the id of the record
  it repeats or updates. An id it was not shown counts as new.
- **The link check, `link-check-1`.** It confirms the link or undoes it, with the model's reason,
  and changes no entry. One check is about 300 tokens in and 60 out: on `claude-haiku-5-5`, at the
  price Chronicle knows for it, about 0.00006 dollars.
- **The duplicates label, `dedup-label-1`.** It labels the pair repeat, update or different with a
  line of reason, written to the report's files. Nothing in the store changes.
