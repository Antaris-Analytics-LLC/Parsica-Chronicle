# Chronicle in your own cloud account: the details

One of Parsica Chronicle's documents, beside [Chronicle in your own cloud account](cloud.md), which
leads to the setup and has the steps that come after it. This page has the rest, for looking things
up. The [README](../README.md) has the short version, and [the index](index.md) lists them all.

## How your computer reaches it

`chronicle cloud setup` asks for the token only once your address has answered with Chronicle's own
sign-in challenge, and only where your terminal can hide what you type: anywhere else it stops
before you paste anything.

Chronicle on your computer reaches the service over HTTPS, the certificate checked against your
computer's own trust store, through its proxy when it has one, and never follows a redirect, so the
token goes to your address alone. Plain http is taken only for your computer's own address, for a
container run there.

## Copies and the shell, in more detail

`chronicle cloud backup` names each copy for the time, so two made at once never share a name. It
keeps a copy only when the service said how long it is and all of it came, it passes SQLite's own
check, and it is a Chronicle store.

In the shell, Chronicle's commands run as the account the service runs as, so whatever they write
belongs to it.

A restore puts back the journal and the memories, and not the keys that ChatGPT and Claude hold:
those carry over from the store it replaces, with the service's record of its tokens and its rule
for keys that go unused. So a key that ended after the copy was made stays ended, and one approved
since keeps working. A key that only the copy holds, as when the store was lost and the service
started on a fresh one before the copy went back, cannot be kept: it ends, with the restore as the
reason, and its connector stays listed, so it asks to connect again, with the token, and the page
after you paste the token says the restore ended its key. Every key ends where none can be carried:
where there is no store to take them from, the store cannot be read, the store or the copy is from
before Chronicle kept keys in its store, or the copy keeps them in another form. Before anything is
done, where a connector holds a key, `chronicle restore` with the copy's name says that the keys are
kept, how many only the copy holds, or why none can be. If the keys cannot be written into the copy
at the restart, the copy goes in as it was and every key in it ends. Wherever every key ends, a
connector added after the copy was made is gone too, since only the copy's connectors are in it.
If Chronicle's page answers it with `unknown client_id`, remove it in ChatGPT or Claude and add it
again. `chronicle restore` alone says what the last restore did with the keys.

Going back a version, from 1.0.0b2 on, happens only where the update moved the store to a newer
layout. It carries the keys over the same way, and where they cannot be carried, every key ends and
the log says why. It puts back only the copy the update made, which the update wrote down in
`updates.log` in the store folder. What was written after the update stays in the newer store it
set aside. When the newer version starts again, its log says at each start where that store is and
how to get it back: `chronicle restore` with that store's path, then a restart. `chronicle restore`
alone says so too. Getting it back sets the store in use aside first, and nothing is deleted. The
two are not joined: what was written since the older version started, by either version, stays in
the set-aside folder.

1.0.0b1 has none of this. It opens a store that 1.0.0b2 kept in the same layout as it is, and
refuses one of a newer layout. A copy it puts back goes in as it was made, keys and all. A key
approved after the copy was made is gone, so its connector asks to connect again, and a connector
added after the copy was made is gone too: remove it in ChatGPT or Claude and add it again. A
connection ended after the copy was made is open again until `chronicle oauth revoke` ends it.

## A copy without Chronicle on your computer

Without Chronicle on your computer, in a terminal on a Mac or Linux, or in Git Bash on Windows,
first:

```bash
stty -echo; printf 'Enter token here (input is hidden): '; read -r CHRONICLE_TOKEN; stty echo; echo
```

Paste the token and press Enter: it is not shown. If you stop it with Ctrl+C, type `stty echo`
and press Enter to see your typing again. Then, with your own address:

```bash
printf 'Authorization: Bearer %s\n' "$CHRONICLE_TOKEN" | curl -fsS -H @- -o chronicle-copy.db https://chronicle-abcd.onrender.com/backup
```

```bash
unset CHRONICLE_TOKEN
```

`chronicle-copy.db` is then a whole, checked copy. It holds everything, so keep it somewhere
private. The token went to `curl` through a pipe, so it was on no command line.

`GET /backup` takes the token only in the `Authorization` header, as `Bearer` and the token, or in
`X-Auth-Token`: not in the address, not as the browser's login, and not as a key ChatGPT or Claude
holds. Each copy it hands out is written down in the store folder's `downloads.log`, with when and
how big, and `/health` counts them. A copy that would not fit beside the store, or cannot be written
down, is not handed out: the answer, status 507, says why. The service also keeps the copy it makes
before an update changes the store's layout.

## Updating at Fly.io by hand

To deploy a new version at Fly.io yourself, in place of running `chronicle cloud setup` again:
`fly deploy` with the folder of its code, `--config` with your own `fly.toml`, which setup keeps in
your store folder with your app's name and region, and `--dockerfile` with the `Dockerfile` in that
folder. Your `fly.toml` names no Dockerfile: it lives away from the code, and its `dockerfile`
setting takes only a relative path or a web address. The service is away for a few seconds, and
makes the copy before a change of layout that [Updates in the cloud](cloud.md#updates-in-the-cloud)
describes.

## From a copy of the code

The button deploys the public repository. To deploy a copy of the code instead, such as one with
another region in its `render.yaml`:

1. On GitHub, make a new, empty repository: **Owner** your own account, unless you mean an
   organization to hold it; **Private**; **Add a README file** off; **.gitignore** and **License**
   at **None**, since each of those puts a first commit of GitHub's own in it.
2. From a terminal in the copy's folder, push it as the main branch, with your names in place of the
   capitals:

   ```bash
   git push https://github.com/YOUR-ACCOUNT/YOUR-REPOSITORY.git HEAD:main
   ```

   If the repository already holds a first commit of GitHub's, push to a branch of its own instead,
   such as `HEAD:chronicle`, and pick that branch in Render's form.
3. In Render: **New**, then **Blueprint**. Connect your GitHub account if asked, and let Render's
   GitHub app read that one repository.
4. Click **Connect** beside it. Render's form asks for the Blueprint's name and branch, and shows
   the service and its disk with their prices. Render asks for a card if your account has none, and
   holds a dollar on it to check it. Click **Deploy Blueprint**. From there, it is the same as after
   the button.

## On any other Docker host

The container, Chronicle packed with all it needs to run, runs anywhere Docker does. It needs a
volume for `/data`, the token in `CHRONICLE_TOKENS`, and a front door that serves it over HTTPS,
such as Caddy. From a copy of the code:

```bash
docker build -t chronicle .
```

```bash
docker volume create chronicle-store
```

```bash
export CHRONICLE_TOKENS="$(docker run --rm chronicle chronicle token)"
```

```bash
docker run -d --name chronicle --restart unless-stopped -e CHRONICLE_TOKENS -e CHRONICLE_HOST=journal.example.com -v chronicle-store:/data -p 127.0.0.1:8000:8000 chronicle
```

The third line makes a token and keeps it in your shell, unseen. Keep it somewhere private too: it
is needed again whenever the container is made again. `-e CHRONICLE_TOKENS` passes it by its name,
so it is on no command line. `CHRONICLE_HOST` is your HTTPS address, which the page ChatGPT and
Claude sign in on needs. Your front door then passes `https://journal.example.com` to
`127.0.0.1:8000`.

## What the container does by itself

| What | How |
| --- | --- |
| Where the store is | `/data` (`CHRONICLE_STORE_PATH`), the volume at Fly.io, or the disk Render keeps. |
| The port | `PORT`, as the hosting service names it; 8000 when it names none. |
| Its public address | `CHRONICLE_HOST` when you set it; at Fly.io or Render, the address the service was given. |
| Copies a day | `CHRONICLE_BACKUPS`, `rolling` unless you set it. |
| Not as root | A hosting service starts a container as root, the account that may do anything, and a new disk is root's. The container gives the disk to its own account, named in `CHRONICLE_RUN_AS`, and becomes it before it reads a setting or opens the store, as each `chronicle` command in the shell does. |
| The caller's address | Not taken from the headers the front door adds, which a caller can write too. Behind Render, requests come from several Render addresses, and the sign-in page's limits on wrong passwords and new connectors count each apart. The token's 256 random bits keep guessing it out of reach either way. |
| Health | Fly.io and Render check that the port answers. `/health` still needs the token. |
| A connector's key | Ends after `CHRONICLE_OAUTH_IDLE_DAYS` days with no call, 90 unless you set it, never with `off`. A call is a request made with the key: a refresh is not one, and a key never used counts from the day it was approved. The days never count from before the rule. The service keeps the rule in its store. At the start where it is new there, comes back on after `off`, or gets fewer days, no key's days count from before that start. More days, or the same, keep the time the days count from. The service looks as it starts and once an hour, and refuses a key past its days the moment it is used, so `chronicle oauth list` can show one as active for up to an hour after its days are up. Where the days are more than 7, its log says 7 days ahead that a key is about to end unused. `/health` gives the days as `idle_days`, null for `off`. |
| The token in an address | Never: no `/t/<token>/` door for a connector that can send no header, as on your own computer. Claude and ChatGPT sign in; every other client sends the token in a header. |
| Its packages | One exact version each, checked against its hashes (`deploy/requirements.txt`), Anthropic's and OpenAI's SDKs among them, so the background work is a setting away. |

## What was checked

- **The suite,** on every pull request: the container's start, with stand-ins for Render and its
  account; the daily copies, the copy before a layout change and putting a copy back, refusals
  included; `GET /backup`, the doors it keeps shut and what it writes down; no door with the token
  in the address; and the container's files agreeing with each other and holding no secret.
- **The container,** on GitHub's own Linux machine for every pull request (the "container" workflow,
  `tools/container_check.py`), built from the Dockerfile and run as a hosting service runs it: a new
  disk root's, the service as its own account, the journal written and read, copies in its shell and
  over the network, a new container on the same disk with the journal still there, a restore, and
  the token in no log.
- **By hand at Fly.io:** the setup, once, on Windows, on a real Fly.io account, and never
  on a Mac ([What has had a real run, and what has
  not](testers-details.md#what-has-had-a-real-run-and-what-has-not)).
- **By hand on Render,** from a private copy of the code: the deploy; the token on the
  **Environment** page; the journal page; Claude's connector on the web and the phone; one ChatGPT
  connector used by GPT Work and by Codex; `chronicle oauth list`, `chronicle backup` and
  `chronicle restore` in the **Shell**; a downloaded copy the same size as on the server; a restart,
  with the journal still there; and a restore that kept what came before the copy and not what came
  after. Render showed the machine and the disk at $7.00 and $0.50 a month, charged by the second.
- **Not checked:** the button itself.
