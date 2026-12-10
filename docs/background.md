# Chronicle's background work

One of Parsica Chronicle's documents. The [README](../README.md) has the short version, and [the index](index.md) lists them all.

## The background work

The background work is optional, and off unless you switch it on. You do not have to do any of this
alone. Ask your coding agent: "Switch on Chronicle's background work as docs/background.md says, and
never ask me to paste a key into this session." It tells you when it needs you. Or paste this to
Claude or ChatGPT in a chat, and it walks you through:

```text
Read https://github.com/Antaris-Analytics-LLC/Parsica-Chronicle/blob/main/docs/background.md and walk me through switching on Chronicle's background work, one step at a time. Never ask me to paste a key or a token into this chat.
```

**Off,** Chronicle calls no AI model and sends nothing to anyone. An API key that is already set on
your computer changes nothing by itself.

**On,** a model you choose reads what your sessions write and does four jobs for you:

- **Search words** for every new entry, so a later search finds it in words it does not use.
- **Link checks,** when a newer entry updates or contradicts an older one.
- **Checkpoints:** a journal entry for about every ten turns of a Claude Code or Codex session, with
  what was done, what was decided and what is open. A turn is one prompt of yours and the reply to
  it.
- **Records:** every fact, decision and preference worth keeping from those turns.

The last two need conversation copies on, which they are unless you switched them off (see
[Conversation copies](features-details.md#conversation-copies)).

**It costs money.** You pay your provider, the company that runs the model, such as Anthropic or
OpenAI, for every call, at its prices, through your own API key, the secret code it gives you for
its paid service. There is a call for every entry written, the background work's own checkpoints and
records included; for every stretch of turns, a call for its checkpoint and one or more for its
records; and more to check links and repeats. A fallback, the next model in line, is tried only when
the main model refuses, fails or sends back an answer Chronicle cannot use, not on every call. With
the default models a fallback's prices are 10 to 30 times the main model's, and you can turn
fallbacks off (see [Switch it on](#switch-it-on)). Nothing already written is paid for, unless you
ask: `chronicle enrich --backfill` queues a call for every older entry, and `chronicle links check`
and `chronicle dedup --report` pay to check older links and pairs. `chronicle stats` shows the
calls, the tokens (the units of text a provider bills by) and the dollars, by day. The dollars are
Chronicle's own sum from the tokens each call reported, not your provider's bill.

**It sends your text to that provider:** every entry, and every turn Chronicle keeps a copy of (see
[What the background work sends](#what-the-background-work-sends)).

### Switch it on

On your own computer, where setup put Chronicle in `.chronicle` in your home folder:

1. Choose a provider from the table below, and get an API key from it. The key is yours alone: never
   paste it into a chat or a session.
2. Name the provider. This also installs what Chronicle needs to reach it, so it needs the internet,
   and it can take a minute. Your agent can run this one:

   ```bash
   chronicle provider anthropic
   ```

   For OpenAI, write `openai` in place of `anthropic`.

3. Give Chronicle the key. Run this one yourself, in your own terminal (see
   [If a step needs a terminal](testers.md#if-a-step-needs-a-terminal)). If Chronicle does not have
   what it needs for your computer's keychain yet, it installs that first, which needs the internet
   too. Then it asks for the key at a hidden prompt and keeps it in the keychain:

   ```bash
   chronicle key
   ```

4. Restart Chronicle, since it reads its settings when it starts:

   ```bash
   chronicle local stop
   ```

   ```bash
   chronicle local start
   ```

5. Check it. This sends one harmless note to the main model, and its line says `ok` when it
   answered. That is a paid call too, a very small one:

   ```bash
   chronicle enrich --check
   ```

Where a plain `chronicle` is not found, type its full path, `~/.chronicle/program/bin/chronicle`. On
Windows, it is `chronicle.exe`, in `.chronicle\program\Scripts` in your home folder.

**To keep every call on the main model,** turn fallbacks off, then restart Chronicle as in step 4:

```bash
chronicle fallbacks none
```

Then nothing is tried on another model. If the model refused the text, the job fails for good at
once. Otherwise the same model tries again, up to three more times: after 1 minute, then 3, then 5.
If those fail too, the job fails for good (see [When a job fails](#when-a-job-fails)).

**In the cloud,** the same settings go on your service's page at your hosting service:
`CHRONICLE_PROVIDER`, and the provider's key as a secret. `CHRONICLE_FALLBACK_MODELS` set to `none`
turns fallbacks off. Restart the service there, then run the check in
[The shell](cloud.md#the-shell).

| Provider | `CHRONICLE_PROVIDER` | Its key | What else it needs |
| --- | --- | --- | --- |
| Anthropic | `anthropic` | `ANTHROPIC_API_KEY` | No other setting. The model defaults to `claude-haiku-5-5`. |
| OpenAI | `openai` | `OPENAI_API_KEY` | No other setting. The model defaults to `gpt-6-luna`. |

Azure OpenAI and Amazon Bedrock are supported too, and each needs a little more. Five more providers
are in the code and not supported yet, so do not rely on them.
[The details](background-details.md#providers-and-settings) have all of them, with every other
setting.

### Switch it off

On your own computer:

```bash
chronicle provider none
```

Then restart Chronicle, as in step 4. In the cloud, set `CHRONICLE_PROVIDER` to `none` on your
service's page at your hosting service, and restart the service there. What the background work
wrote stays.

### When a job fails

When a job fails for good, every session starts with one line that counts the failures, until they
are cleared:

```text
Chronicle: 3 jobs failed and not cleared (2 checkpoint, 1 ingest), newest <day> <month>: checkpoint over the cap; details on /health.
```

Ask your agent what failed. Nothing is deleted. Do not let an agent change your settings to get
around a failure.

- `chronicle jobs failed` lists the failed jobs, each with its number after the word job.
- `chronicle redo` queues the failed checkpoints and records to run again. Those calls are paid like
  any others.
- A failure clears by itself when a later job for the same thing finishes.
  `chronicle jobs clear <id> --reason "..."` clears one by hand, where `<id>` is that number.

### What the background work sends

The text of every entry, and of every turn Chronicle keeps a copy of, goes to the provider you
named, and to a fallback's provider when one is used. Every prompt is in
[What the background work sends](background-prompts.md), word for word.

## Sources

- [The background work: the details](background-details.md): every provider and setting, how turns
  are read and calls counted, what happens when a job fails or is cut short, and what was checked.
- [What the background work sends](background-prompts.md): every prompt, word for word, with its
  version.
- [Commands for each setting](local.md#commands-for-each-setting): the commands that save a setting
  on your own computer.
