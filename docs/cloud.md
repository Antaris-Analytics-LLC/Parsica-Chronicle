# Chronicle in your own cloud account

One of Parsica Chronicle's documents. The [README](../README.md) has the short version, and [the index](index.md) lists them all.

## In your own cloud account

Chronicle can also run at a hosting service, a company that runs it for you on its own computers, in
an account of your own there. Claude on the web, Claude's desktop and phone apps and ChatGPT then
reach your journal at an address of your own. The service, its store (the file your journal lives
in) and its token (the secret key that opens it) are all in your account: nobody else runs it or
holds any of it. At Fly.io and Render, the token is not in the code, the container or any address,
and Chronicle never shows it.

It runs on Fly.io or on Render:

- **Fly.io** is the cheaper one, and is done in a terminal your coding agent can walk you through.
  Its smallest machine and a 2 GB volume, Fly.io's word for a disk, cost $2.19 and $0.30 a month,
  about $2.49 in all, as Fly.io's pricing page gave them in December 2026. With a card on the
  account, Fly.io's own free plan gave $5 of use a month, which covers it. It needs the card:
  without one, Fly.io's trial stops the machine 5 minutes after each start.
- **Render** is made with clicks in your browser, and one line in your own terminal then connects
  your computer to it. Its smallest paid machine and a 2 GB disk cost $7.00 and $0.50 a month, about
  $7.50 in all, as Render's pricing page gave them in late 2026. Render's free machine cannot hold a
  disk, so a store on it would not survive a restart.

Check those pages for today's prices. With the background work off, which is the default, Chronicle
calls no model and costs nothing more. If you switch it on,
[Chronicle's background work](background.md) says how to switch it off again, in the cloud too.

**You don't have to do this alone.** Your coding agent does each step it is allowed to, and you can
ask it about any of them in your own words. Or ask Claude or ChatGPT, in a chat, to read this page
and walk you through it. Paste this there:

```text
Read https://github.com/Antaris-Analytics-LLC/Parsica-Chronicle/blob/main/docs/cloud.md, the guide to running Chronicle in my own cloud account, and walk me through it one step at a time, in plain words. Never ask me for my token.
```

**The steps** are on a page for each, with the message to paste into Claude Code or Codex on your
own computer: [Set it up on Fly.io](testers-fly.md) and [Set it up on Render](testers-render.md).
Your agent installs Chronicle's program and connects Claude Code (and Codex, if you want it). One
line is yours to run, in your own terminal ([how to open one](testers.md#if-a-step-needs-a-terminal)),
never in a session, a conversation with your agent: the token must never pass through one. With
Chronicle's plugin, an add-on for your agent, already in it, ask it to set Chronicle up in the
cloud, at Fly.io or at Render, in place of the message: the plugin teaches it how, and the rest is
the same. Then connect Claude and ChatGPT ([Connect Claude](#connect-claude),
[Connect ChatGPT](#connect-chatgpt)). Each asks for the token once:
[Copying the token](#copying-the-token) says where it is.

Anyone who has the token can read and write your journal. Never paste it, or anything that shows it,
into a session or a chat.

**If you get stuck,** ask your agent in your own words. A step that stops says what went wrong and
what to do. First testers: [If you get stuck](testers.md#if-you-get-stuck) has a message to paste.

**You can stop reading here.** The rest of this page is for your coding agent, and for looking
things up.

### Set it up on Fly.io

[Set it up on Fly.io](testers-fly.md#set-it-up-on-flyio), on its own page, has every step:
`chronicle cloud setup` makes your Chronicle at Fly.io for you from your own terminal, with Fly.io's
own tool, `fly`. Once it runs:

- **Fly.io can move the machine** to another of its hosts, when it chooses and without asking. The
  machine keeps its ID. The volume does not: Fly.io copies it to the new host, and the copy has a
  new ID. The copy holds the store, and keeps the volume's settings, a snapshot a day kept for seven
  days. So a volume's ID is never one to write down. Look it up each time you need it, with
  `fly volumes list --app NAME`. The volume left behind waits to be destroyed: `fly volumes list`
  shows it no longer (`fly volumes list --app NAME --all` does, as `pending_destroy`), and Fly.io's
  dashboard may go on counting it for a while, so the dashboard can show more storage than your one
  2 GB volume.

### Set it up on Render

[Set it up on Render](testers-render.md#set-it-up-on-render), on its own page, has every step: you
make it with clicks in your browser, and one line in your own terminal connects your computer to it.

#### Copying the token

Claude, ChatGPT and a second computer each ask for it once. Copy it in your own terminal or editor,
never in a Claude Code or Codex session, where it would become part of the conversation:

- **From the file:** the one line in `local-token` in your store folder, which the end of setup
  names. Only you can read it.
- **From the keychain,** your computer's store of passwords: the one saved for `parsica-chronicle`.
  Windows' Credential Manager does not show it, so there, copy it from Fly.io or Render.
- **From Fly.io,** with your own sign-in and your app's name:

  ```bash
  fly ssh console --app NAME -C "printenv CHRONICLE_TOKENS"
  ```

  It prints the token, so run it only in your own terminal. It reaches nothing your Fly.io account
  cannot reach already.
- **From Render:** under **Environment** on the service's page, as in step 3 of
  [Set it up on Render](testers-render.md#set-it-up-on-render).

Your browser asks for it too, to show you the journal, at either host: open your address with
`/journal.md` at the end, and give any name, and the token as the password. The journal is empty
until a session writes to it.

### Connect Claude

Claude on the web, its desktop app and its phone app share one connection, which Claude calls a
connector. Add it once, on the web at claude.ai:

1. Open **Customize**, then **Connectors**.
2. Click **Add**, then **Add custom connector**.
3. Name it `Chronicle`. For the server's address, give your address with `/mcp` at the end. Click
   **Continue** if it is there, keep the settings marked **Detected**, and click **Add**. If Claude
   says it **Couldn't check** the server, choose **Continue anyway**, then **Sign in now** and
   **Register automatically**. Chronicle registers Claude's client itself, and does not read
   Claude's published identity, which that screen has picked for you.
4. Click **Connect**. Your own Chronicle's page opens, names Claude and where Claude will be sent
   back to, and asks for the token. Paste it, then click **Allow**.

Claude then keeps a key of its own, never your token ([OAuth for ChatGPT and
Claude](#oauth-for-chatgpt-and-claude) says how to take it away). On a Team plan, **Add custom
connector** was in the same place when this was tried, and Claude's help has an organization's owner
add a connector for everyone (**Organization settings**, **Connectors**), after which each member
clicks **Connect**. On the Free plan, Claude allows one custom connector.

### Connect ChatGPT

In ChatGPT: **Settings**, **Connectors**, **Create**. Give your address with `/mcp` at the end, and
OAuth for the authentication. ChatGPT opens the same page of your own Chronicle: paste the token,
then click **Allow**. Which ChatGPT plans can add a connector of their own, and whether that needs
ChatGPT's developer mode, is for ChatGPT's own help pages to say.

### Claude Code and Codex

They reach your Chronicle in the cloud through your own computer, the way they reach a local one,
and their own settings never hold the token. With Chronicle installed by hand, the line to run in
your own terminal is `chronicle cloud setup`, with `--host fly` for a new one at Fly.io, or with
`--host render` for Render:

```bash
chronicle cloud setup --host fly
```

Fly.io builds a new one from the copy of Chronicle's code yours was installed from, and the line
says which folder that is. `--code` with the folder of another copy builds from that one, and is
needed where there is no such copy, or it has gone. A new one at Fly.io needs `fly`, Fly.io's own
tool, on your computer. Fly.io's documentation installs it with `brew install flyctl` on a Mac with
Homebrew; with `curl -L https://fly.io/install.sh | sh` on a Mac without it and on Linux, then a new
terminal; and on Windows, in PowerShell, with
`powershell -Command "iwr https://fly.io/install.ps1 -useb | iex"`, after which
[Set it up on Fly.io](testers-fly.md#set-it-up-on-flyio) says what Windows needs.

At Fly.io it asks "Make a new one?" before it makes anything, then makes it for you. At Render it
asks for the service's web address, then for the token, and checks both. With no `--host`, it asks
first whether your Chronicle is running yet. `y` connects this computer to one that already runs, at
either host: it asks for its address and the token, and checks both. Enter, for no, asks where it
should run, and Enter there takes Fly.io. It keeps the address and the token in the store folder in
your home folder, the token in a file only you can read or in your keychain. Where the token is
kept is asked once: the answer is kept as soon as it is given, before anything is made, so a run
taken up again does not ask for it. `--token-store` on the line names another place. Then it gives
the lines that connect Claude Code (`claude mcp add`) and Codex (`chronicle codex connect`), and the
steps for Claude and ChatGPT with your address filled in.

- `chronicle cloud status` says whether it answers, whether it takes this computer's token, and what
  it holds. Its "Copies in the cloud" line counts the copies on the service's disk by kind, each
  day's, those you asked for and those made before a layout change, and names the newest.
- `chronicle cloud backup` saves a whole, checked copy on your computer.
- `chronicle cloud remove` switches Chronicle's tools and hooks off on this computer until setup is
  run again. The service and all in it are untouched, and your computer keeps the address and the
  token, so setting up again asks nothing.
- `chronicle cloud setup --new-token` asks for the token again, after you change it; at Fly.io it
  makes a new one and gives it to Fly.io, with `--code` for the deploy that puts it in use.
  `--address` gives another address.

Nothing runs as a service on your computer. A store folder is either a Chronicle on your computer or
a connection to one in the cloud: to switch, remove the one (`chronicle local remove` or
`chronicle cloud remove`) and set up the other. No store is deleted. The token this computer stops
using is taken off it, but a cloud token is still in your account at Fly.io or Render ([Copying the
token](#copying-the-token)). In a folder that connects to the cloud, Chronicle's setting commands,
such as `chronicle provider` and `chronicle copies`, save nothing: they say where that Chronicle's
settings are changed, on the service's page at your hosting service or in [the shell](#the-shell).

### OAuth for ChatGPT and Claude

Claude and ChatGPT sign in with OAuth, the usual way one app lets another in, at one small door made
for one person. Its page shows the connector's name and where it will be sent back, and takes the
token as its password. Five wrong passwords in fifteen minutes lock it for a while. Each connection
then holds a key of its own, kept in the store as a hash, that opens the tools and `/health` and
nothing else. A key lasts until you take it away (below), or until it ends by itself. These end
keys by themselves, and each connector whose key ended asks to connect again, with a token that
opens the service:

- **A token of the service's changed or taken away** ends every key at the service's next start,
  before it answers anyone. Adding a token ends nothing.
- **A copy put back** ends only the keys it cannot keep, and `chronicle restore` says so, and why,
  before anything is done ([Put a copy back in the cloud](#put-a-copy-back-in-the-cloud)).
- **No call for 90 days** ends that connection's key. The days count from its last call, and never
  from before the update that brought the rule, so that update ends no key.
  `CHRONICLE_OAUTH_IDLE_DAYS`, on your service's page at your hosting service, changes the days,
  from 1 to 3650, and `off` switches this off. With any other value the service does not start, and
  its log says why. A change counts from the service's next start: fewer days, or the rule switched
  back on, count from that start, so no key ends for the days before it.
- **A key that works only once, used a second time,** as a copied key would be, ends that
  connection's keys.
- **A record of its tokens that the service cannot read** ends every key at its next start, to be
  safe.

Connecting again opens the same page as the first time. Where that connector's last key ended,
right after you paste the token and click **Allow**, a short page says the day it ended, and why.
Click **Continue** on it once, within ten minutes, and it takes you back to ChatGPT or Claude to
finish: a second click can end the new key, and the connector then asks again. Any other connector
goes straight back, as before.

In the [shell](#the-shell):

```bash
chronicle oauth list
```

```bash
chronicle oauth revoke g_0123456789ab
```

The first lists each connector and each connection on a line of its own, with its id. A connection
still open says `active`, and when it ends unless it is used, if keys end for going unused. One that
ended says when, and why: one of the reasons above, or that its connector, or you, ended it. A
connector picks its own name and the addresses it is sent back to, so any character in them that a
person cannot see, such as a line break, shows as an escape. The second takes a connection away, and
its connector must then be approved again. **Allow** sent twice, by a double click or a page sent
again, or a **Continue** left unclicked, lists a second grant for the same connector, with no keys
and no uses. It opens nothing. If you would rather it did not show as `active`,
`chronicle oauth revoke` ends it.

### Copies in the cloud

Three kinds, each against something else:

1. **A copy a day, on the service's own disk,** against a damaged store or a mistake. It keeps the 7
   newest, and one a week for the 4 weeks before them, and removes the rest, as `rolling` does on
   your own computer (see [Backups](local.md#backups)). `CHRONICLE_BACKUPS` set to `all` or
   `manual`, on the service's **Environment** page, keeps every copy, or none.
2. **Snapshots of the whole disk,** once a day, kept for seven days, against losing the service's
   files. At Fly.io they are the volume's (`snapshot_retention` in `fly.toml`):
   `fly volumes list --app NAME` shows your volume's ID, and `fly volumes snapshots list` with that
   ID lists its snapshots. Look the ID up each time: it changes when Fly.io moves the machine, and
   the snapshots are listed under the new one. A volume made from one (`fly volumes create` with
   `--snapshot-id`) brings the store back as it was then. At Render, one is put back from the
   service's **Disk** page, and whatever was written after it is lost.
3. **A copy on your own computer,** when you ask for one, against losing your account at Fly.io or
   Render. With your computer connected:

   ```bash
   chronicle cloud backup
   ```

   It goes in the `backups` folder of your store folder, or where `--to` says, yours alone from the
   moment it is made, named for the time and ending in `-cloud.db`. Without Chronicle on your
   computer, [A copy without Chronicle on your
   computer](cloud-details.md#a-copy-without-chronicle-on-your-computer) says how.

### The shell

A terminal inside the running service: at Fly.io `fly ssh console --app NAME`, with your app's name,
or the **Shell** page Render gives a paid service. Chronicle's commands are there as `chronicle`.
`chronicle backup` makes a copy now, and `chronicle restore` lists the copies there are. A shell
session ends when the service restarts.

### Put a copy back in the cloud

1. In the shell, name the copy to put back. `chronicle restore` alone lists them first.

   ```bash
   chronicle restore chronicle-2027-03-09.db
   ```

2. Restart the service. At Fly.io: `fly apps restart NAME`, on your own computer. In a Fly.io
   machine, the command's own line says so, with your app's name in it. At Render, on its page:
   **Manual Deploy**, then **Restart service**.
3. Claude and ChatGPT stay connected. A restore puts back the journal and the memories, and the keys
   they hold carry over, so a key that ended after the copy was made stays ended. Where
   `chronicle restore` said that keys end, because they cannot be kept, each connector whose key
   ended asks to connect again. In any connector that asks, paste the token once: it is the same
   token. If a page then says when and why its last key ended, click **Continue** once. If
   Chronicle's page says `unknown client_id` instead of asking for the token, the copy does not
   know that connector, since it was added after the copy was made: remove it in ChatGPT or Claude
   and add it again.
   [Copies and the shell, in more detail](cloud-details.md#copies-and-the-shell-in-more-detail)
   says what a restore does with the keys in every case.

As it starts, the service moves the present store into a folder of its own in `set-aside`, named for
the time, and puts the copy in its place. Nothing is deleted. `chronicle restore --cancel` calls it
off before the restart. [Backups](local.md#backups) says what is refused, and why.

### Updates in the cloud

Nothing updates by itself. A version that changes the store's layout first copies the store, as
`chronicle-2027-03-09T101500Z-before-layout-24.db`, checks the copy, and keeps it: nothing removes
it.

- **At Fly.io,** run `chronicle cloud setup` again with `--code` and the folder of the new version's
  code, and say yes to deploying it. The service is away for a few seconds.
- **At Render,** the Blueprint turns automatic deploys of new code off, and **Auto Sync** off
  (step 2 of [Set it up on Render](testers-render.md#set-it-up-on-render)) keeps a change to
  `render.yaml` from deploying the service. When a new version is out, on the service's page:
  **Manual Deploy**, then **Deploy latest commit**. If its notes say that `render.yaml` changed, also
  **Manual sync** on the Blueprint's page. The service is away for a few seconds, since a service
  with a disk is stopped before the new one starts. If the copy before a change of layout cannot be
  made, the service does not start, and its log on Render says why.

**The way back:** at Render, **Manual Deploy**, **Deploy a specific commit**, and pick the version
before. Going from 1.0.0b2 back to 1.0.0b1 takes nothing more: both keep the store in the same
layout, so 1.0.0b1 opens it as it is. From 1.0.0b2 on, a version that finds its store moved to a
newer layout by an update goes back by itself as it starts: it puts back the copy the update made,
and sets the newer store aside whole, in `set-aside`. Nothing is deleted, and the keys carry over as
at a restore. What was written after the update is in that newer store, not in the one in use:
[Copies and the shell, in more detail](cloud-details.md#copies-and-the-shell-in-more-detail) says
how to get it back. Where the update made no copy, or the copy is gone or cannot be used, the older
version refuses the store and does not start, and its log says why. 1.0.0b1 does not go back by
itself: to go back to it past an update that changed the layout, first name the copy that update
made with `chronicle restore`, in the shell. 1.0.0b1 puts it back as it was made, keys and all, so
end again with `chronicle oauth revoke` any connection you ended after the copy was made, and
connect again any connector that asks. One added after the copy was made is not in it at all:
remove it in ChatGPT or Claude and add it again.

## Sources

- The setup, a page for each host: [at Fly.io](testers-fly.md) and [at Render](testers-render.md).
- [Chronicle in your own cloud account: the details](cloud-details.md): how your computer reaches
  the service, copies and the shell in more detail, a copy without Chronicle on your computer,
  updating at Fly.io by hand, a copy of the code of your own, any other Docker host, what the
  container does by itself, and what was checked.
