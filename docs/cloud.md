# Chronicle in your own cloud account

One of Parsica Chronicle's documents. The [README](../README.md) has the short version and an index of them all.

## In your own cloud account

Chronicle can also run at a hosting service, in an account of your own there. Claude on the web,
Claude's desktop and phone apps and ChatGPT then reach your journal at an address of your own. The
service, its store and its token are all in your account: nobody else runs it or holds any of it.

It runs on Render, or on Fly.io.

What you get:

- **An address of your own,** such as `https://chronicle-abcd.onrender.com`, over HTTPS.
- **A disk for the store,** which keeps it through restarts and updates.
- **A token made for you,** by Render, or at Fly.io on your own computer, and kept as a secret of
  your account there. It is not in the code, the container or any address, and Chronicle never
  shows it.
- **Copies of the store,** three ways (see [Copies in the cloud](#copies-in-the-cloud) below).

What it costs: Render's smallest paid machine and a 2 GB disk, $7.00 and $0.50 a month, as Render's
pricing page gave them in late 2026. Check that page for today's prices. Render's free machine
cannot hold a disk, so a store on it would not survive a restart. At Fly.io, its smallest machine
and a 2 GB volume, $2.19 and $0.30 a month, as Fly.io's pricing page gave them in December 2026;
with a card on the account, Fly.io's own free plan gave $5 of use a month, which covers it. With the
background work off, which is the default, Chronicle calls no model and costs nothing more.

### Set it up on Render

You need a Render account with a payment method on it, since the machine is a paid one.

1. Click the Deploy to Render button, under [Start here](../README.md#start-here) in the README.
2. Sign in to Render if it asks. Render shows what it will make: one web service named
   `chronicle`, and its disk. Give the Blueprint a name if it asks for one, then click **Deploy
   Blueprint**.
3. Wait for the first deploy, a few minutes. The service's page says **Live** when it is ready.
4. Copy your address. It is at the top of the service's page, and ends in `.onrender.com`.
5. Find your token. On the service's page, open **Environment**. `CHRONICLE_TOKENS` is there, its
   value hidden: the eye button beside it shows it, and the copy button copies it. Keep it in a
   password manager, or wherever you keep secrets. Anyone who has it can read and write your
   journal.
6. Turn the Blueprint's **Auto Sync** off. In Render, open **Blueprints**, then the Blueprint you
   just made, then its **Settings**, and set **Auto Sync** to **No**. Render's form says that
   changes to the Blueprint's file sync by themselves and may change costs: by Render's own
   documentation, a push that changes `render.yaml` on the branch the Blueprint came from deploys
   the service again. With **Auto Sync** off, nothing changes until you choose (see [Updates in the
   cloud](#updates-in-the-cloud)).

To check that it works, open your address with `/journal.md` at the end, such as
`https://chronicle-abcd.onrender.com/journal.md`. The browser asks for a name and a password: any
name, and the token as the password. The journal stays empty until a session writes to it.

The service is in Render's Oregon region, as the Blueprint leaves it, and a region cannot be changed
once a service is made. For another one, deploy a copy of the code whose `render.yaml` names it (see
[From a copy of the code](#from-a-copy-of-the-code) below).

### Set it up on Fly.io

Fly.io has no button. `chronicle cloud setup` makes it for you from your own terminal, with Fly.io's
own tool, `fly`: the app, its volume and its token. Fly.io's dashboard offers "Launch from GitHub":
that is not how Chronicle is set up, so close it. Setup deploys from a folder on your computer, and
Fly.io needs no access to your GitHub repositories for it. You need a Fly.io account with a card on
it, and Chronicle on your computer: the setup skill puts it there (see
[Claude Code and Codex](#claude-code-and-codex) below) and hands you the line to run.

Without a card, a Fly.io account is on Fly.io's trial: every machine is stopped 5 minutes after it
starts (`fly logs` shows "Trial machine stopping"), and the trial ends after 7 days, or sooner once
its one-time $1 of credit is used. Chronicle's machine is meant to be always on, so it needs the
card. With a card, Fly.io's Free plan gives $5 of use a month, which covers Chronicle's machine and
volume. Those are Fly.io's terms in December 2026; its
[Free plan](https://docs.fly.io/about/free-plan) page has today's. `fly` cannot tell whether an
account has a card, so setup says this before it makes anything. Billing, in Fly.io's dashboard,
shows it.

1. Install `fly`, as Fly.io's documentation says. On a Mac, `brew install flyctl`. On Linux,
   `curl -L https://fly.io/install.sh | sh`, then open a new terminal. On Windows, in PowerShell,
   `powershell -Command "iwr https://fly.io/install.ps1 -useb | iex"`. It puts `flyctl.exe` in
   `$HOME\.fly\bin` and adds that folder to the PATH of new windows only, so then open a new
   PowerShell window, or run this line in the same one:

   ```powershell
   $env:Path += ";$HOME\.fly\bin"
   ```

   With a Python virtual environment in that window, run that line after activating it, and again
   after each later `Activate.ps1`: each run of `Activate.ps1` puts the PATH back as it was when the
   environment was first activated there, which drops the folder if it was added since. Check it
   with `flyctl version`. Where `fly` is not found and `flyctl` is, type `flyctl` in its
   place: they are the same tool. Chronicle's setup uses `fly` or `flyctl`, whichever is there, and
   when neither is on the PATH it looks where Fly.io's installers put it: the `bin` folder of
   `FLYCTL_INSTALL`, when that is set, and `.fly/bin` in your home folder. So it needs no new
   window. The new window, or the line above, is for the `fly` commands you type yourself.
2. Run the line the setup skill gave you. By hand, with the folder of a copy of Chronicle's code:

   ```bash
   chronicle cloud setup --host fly --code /path/to/a/copy/of/chronicle
   ```

3. It shows which Fly.io account this computer is signed in to, by its email, and signs you in to
   Fly.io in your browser if it is not signed in yet, and says what the account's card is for
   (above). Then it asks two things: a name, which is also your address, `https://NAME.fly.dev`; and
   the region your Chronicle runs in, which is where your store lives. Nothing is chosen for you.
   Then it makes the app and its 2 GB volume, makes the token on your computer and gives it to
   Fly.io as the app's secret, and deploys the code. Fly.io builds it on its own machines, a few
   minutes the first time.
4. When your address answers and takes the token, your computer is connected, as at the end of
   Render's steps, and it gives the steps for Claude and ChatGPT with your address filled in.

- **The token** is made on your computer and never shown. It is kept there, in a file only you can
  read in the store folder, `local-token`, or in the keychain, as you chose. Fly.io keeps it as a
  secret of your account and never shows it again. The end of setup says where it is, and
  [Copying the token](#copying-the-token) below gives every way to copy it.
- **One machine, always on.** The store is one file on one volume, and a volume belongs to one
  machine, so there is one. It is never stopped while idle, since a session's hook waits only a
  second or two for the journal. On an account with no card, Fly.io's trial stops it all the same, 5
  minutes after each start, and a request wakes it again a few seconds late (above).
- **Fly.io can move the machine** to another of its hosts, when it chooses and without asking. The
  machine keeps its ID. The volume does not: Fly.io copies it to the new host, and the copy has a
  new ID. The copy holds the store, and keeps the volume's settings, a snapshot a day kept for seven
  days. So a volume's ID is never one to write down. Look it up each time you need it, with
  `fly volumes list --app NAME`. The volume left behind waits to be destroyed: `fly volumes list`
  shows it no longer (`fly volumes list --app NAME --all` does, as `pending_destroy`), and Fly.io's
  dashboard may go on counting it for a while, so the dashboard can show more storage than your one
  2 GB volume. In a test in December 2026, Fly.io moved a new machine twice in its first hour, and
  the dashboard showed 6 GB.
- **A step that stops** says what `fly` said and what to do. Run the same line again: nothing made
  is made twice, and it goes on from the step that stopped. Where the token is kept is asked once:
  the answer is kept as soon as it is given, before anything is made, so a run taken up again does
  not ask for it. `--token-store` on the line names another place. When Fly.io does not make the
  volume, the region is not kept, and the next run asks for it again, so a region Fly.io has none
  of, such as a slip of the keyboard, is never tried for good. `fly platform regions` lists every
  one.
- **The settings Fly.io deploys with** are your own copy of the repository's `fly.toml`, kept in the
  store folder with your app's name and region in it. Its `dockerfile` setting takes a relative path
  or a web address alone, and your copy lives away from the code, so it names no Dockerfile: setup
  names the code's own to `fly deploy` with `--dockerfile`, as Fly.io's documentation gives it.

#### Copying the token

Connecting Claude or ChatGPT asks for the token once, and so does setting up a second computer. It
was made on your computer, and nobody has seen it. Copy it in your own terminal or editor, never in
a Claude Code or Codex session, where it would become part of the conversation:

- **Kept in the file:** it is the one line in `local-token`, in your store folder. The end of setup
  names the file in full. Only you can read it.
- **Kept in the keychain:** it is the password saved there for `parsica-chronicle`. Windows'
  Credential Manager does not show one: there, copy it from Fly.io, below.
- **From Fly.io:** your running machine has it, and your own sign-in to Fly.io reaches it. With
  your app's name:

  ```bash
  fly ssh console --app NAME -C "printenv CHRONICLE_TOKENS"
  ```

  It prints the token, so run it only in your own terminal. It reaches nothing your Fly.io account
  cannot reach already.

### Connect Claude

Claude on the web, Claude's desktop app and its phone app share one connection. Add it once, on the
web at claude.ai:

1. Open **Customize**, then **Connectors**.
2. Click **Add**, then **Add custom connector**.
3. Name it `Chronicle`. For the server's address, give your address with `/mcp` at the end, such as
   `https://chronicle-abcd.onrender.com/mcp`. Click **Continue** if it is there, keep the settings
   marked **Detected**, and click **Add**. If Claude says it **Couldn't check** the server, choose
   **Continue anyway**, then **Sign in now** and **Register automatically**. Chronicle registers
   Claude's client itself, and does not read Claude's published identity, which that screen has
   picked for you.
4. Click **Connect**. A page of your own Chronicle opens. It names Claude, says where Claude will be
   sent back to, and asks for the token. Paste the token, then click **Allow**.

Claude keeps a key of its own to your journal from then on, and never holds your token. To take that
key away, see [OAuth for ChatGPT and Claude](#oauth-for-chatgpt-and-claude) below. On a Team plan, **Add custom connector** was in
the same place, under **Customize**, then **Connectors**, when this was tried. Claude's help also
describes an organization's owner adding a connector for everyone in it, under **Organization
settings**, then **Connectors**, after which each member clicks **Connect**. On the Free plan, Claude
allows one custom connector.

### Connect ChatGPT

In ChatGPT: **Settings**, **Connectors**, **Create**. Give your address with `/mcp` at the end, and
OAuth for the authentication. ChatGPT opens the same page of your own Chronicle: paste the token, then
click **Allow**. Which ChatGPT plans can add a connector of their own, and whether it needs ChatGPT's
developer mode, is ChatGPT's to say: see its own help pages.

### Claude Code and Codex

They reach your Chronicle in the cloud through your own computer, the way they reach a local one,
and their own settings never hold the token. In a Claude Code session with Chronicle's plugin, ask
it to set up Chronicle and say it is in the cloud: the setup skill installs Chronicle's program,
connects Claude Code (and Codex, if you want it), and hands you one line to run in your own
terminal. With Chronicle installed by hand, that line is:

```bash
chronicle cloud setup
```

It asks first whether your Chronicle is running yet. If it is not, it asks where it should run: for
Render it gives the steps above, and at Fly.io it makes it for you (see [Set it up on
Fly.io](#set-it-up-on-flyio) above). Then it asks for your address, then for your token at a hidden
prompt, and checks both; at Fly.io it already has both. It asks for the
token only once your address has answered with Chronicle's own sign-in challenge, and only where
your terminal can hide what you type; anywhere else it stops before you paste anything. Nothing you
type there is shown, and the token never passes through a conversation. It keeps both in the store
folder in your home folder, the token in a file only you can read or in your keychain, and says
what comes next: the line that connects Claude Code (`claude mcp add`), the one for Codex
(`chronicle codex connect`), and the steps for Claude and ChatGPT with your address filled in. New
Claude Code sessions then open with the journal.

- `chronicle cloud status` says whether it answers, whether it takes this computer's token, and
  what it holds. Its "Copies in the cloud" line counts the copies on the service's disk by kind,
  each day's, those you asked for and those made before a layout change, and names the newest.
- `chronicle cloud backup` saves a whole, checked copy on your computer (see [Copies in the cloud](#copies-in-the-cloud)).
- `chronicle cloud remove` switches Chronicle's tools and hooks off on this computer until setup
  is run again. The service in the cloud, and everything in it, is untouched, and your computer
  keeps the address and the token, so setting it up again asks nothing.
- `chronicle cloud setup --new-token` asks for the token again, after you change it, and
  `--address` gives another address. At Fly.io, `--new-token` makes a new token and gives it to
  Fly.io, with `--code` for the deploy that puts it in use.

How it reaches the service: over HTTPS, with the certificate checked against your computer's own
trust store, through your computer's proxy when it has one, and never following a redirect, so the
token goes to your address and nowhere else. Plain http is taken only for your computer's own
address, for a container you run there. Nothing runs as a service on your computer. One store
folder is one or the other: a Chronicle on your computer, or a connection to one in the cloud. To
switch, remove the one (`chronicle local remove` or `chronicle cloud remove`) and set up the
other. Nothing is deleted.

### OAuth for ChatGPT and Claude

Both connect through the same small door in the service, for one person. The page they open shows the
connector's name and where it will be sent back, and takes the token as its password. Five wrong
passwords in fifteen minutes lock the page for a while. Each connection then holds a key of its own,
kept in the store as a hash. It opens the tools and `/health` and nothing else, and it lasts until it
is taken away. In Render's **Shell** (see below):

```bash
chronicle oauth list
```

```bash
chronicle oauth revoke g_0123456789ab
```

The first lists every connection with its id, the second takes one away by its id. That connector
then asks to be approved again. A connector gives its own name and the addresses it is sent back to,
so the list shows each with every character a person cannot see in it, such as a line break, as an
escape, as the log does: one line for each connector and for each connection.

If **Allow** is sent twice, by a double click or a page sent again, the list shows a second grant for
the same connector, with no keys and no uses. It opens nothing. `chronicle oauth revoke` with its id
marks it revoked, if you would rather it did not stand there.

### Copies in the cloud

Three kinds, each guarding against something else:

1. **A copy a day, on the service's own disk.** The service makes one each day, keeps the 7 newest
   and one a week for the 4 weeks before them, and removes the rest, as `rolling` does on your own
   computer (see [Backups](local.md#backups)). It guards against a damaged store and a mistake. To keep every copy,
   or none, set `CHRONICLE_BACKUPS` to `all` or `manual` on the service's **Environment** page.
2. **Render's snapshots** of the whole disk, once a day, kept for seven days. They guard against
   losing the service's files. One is put back from the service's **Disk** page, and whatever was
   written after it is lost. At Fly.io, its snapshots of the volume, once a day, kept for seven days
   (`snapshot_retention` in `fly.toml`). `fly volumes list --app NAME` shows your volume's ID, and
   `fly volumes snapshots list` with that ID lists its snapshots. Look the ID up each time: it
   changes when Fly.io moves the machine, and the snapshots are listed under the new one (see
   [Set it up on Fly.io](#set-it-up-on-flyio) above). A volume made from one
   (`fly volumes create` with `--snapshot-id`) brings the store back as it was then.
3. **A copy on your own computer,** when you ask for one. It guards against losing the Render
   account. With your computer connected (see [Claude Code and Codex](#claude-code-and-codex) above):

   ```bash
   chronicle cloud backup
   ```

   It saves a whole copy of the store in the `backups` folder of the store folder in your home
   folder, readable by you alone from the moment it is made, named for the time and ending in
   `-cloud.db`. It keeps a copy only when the service said how long it is and all of it came, it
   passes SQLite's own check, and it is a Chronicle store. `--to` names another folder. Two copies
   made at once never share a name.

   Without Chronicle on your computer, on a Mac or Linux, or in Git Bash on Windows, in a
   terminal, first:

   ```bash
   stty -echo; printf 'Enter token here (input is hidden): '; read -r CHRONICLE_TOKEN; stty echo; echo
   ```

   Paste the token and press Enter. It is not shown. If you stop it with Ctrl+C, type `stty echo`
   and press Enter to see your typing again. Then, with your address in place of the one here:

   ```bash
   printf 'Authorization: Bearer %s\n' "$CHRONICLE_TOKEN" | curl -fsS -H @- -o chronicle-copy.db https://chronicle-abcd.onrender.com/backup
   ```

   ```bash
   unset CHRONICLE_TOKEN
   ```

   `chronicle-copy.db` is then a whole, checked copy of the store. It holds everything, so keep it
   somewhere private. The token went to `curl` through a pipe, so it was on no command line. Each
   copy handed out is written down in the store folder's `downloads.log`, with when and how big,
   and `/health` counts them.

The service also makes a copy of its own before an update changes the store's layout, and keeps it
(see [Updates in the cloud](#updates-in-the-cloud)).

What `GET /backup` takes: the token in the `Authorization` header, as `Bearer` and the token, or in
`X-Auth-Token`, and nothing else. Not the token in the address, not the browser's login, and not a
key that ChatGPT or Claude holds. A copy that would not fit beside the store, or that cannot be
written down, is not handed out: the answer says why, with status 507.

### The shell

Render gives a paid service a **Shell** page, a terminal inside the running service. Chronicle's
commands are there as `chronicle`, and run as the account the service runs as, so whatever they
write belongs to it:

```bash
chronicle backup
```

```bash
chronicle restore
```

The first makes a copy now, the second lists the copies there are. A shell session ends when the
service restarts. At Fly.io, the shell is `fly ssh console --app NAME`, with your app's name, and the
same commands run there.

### Put a copy back in the cloud

1. On the service's page, open **Shell**, and name the copy to put back. `chronicle restore` alone
   lists them first.

   ```bash
   chronicle restore chronicle-2027-03-09.db
   ```

2. Restart the service: on its page, **Manual Deploy**, then **Restart service**. At Fly.io:
   `fly apps restart NAME`, on your own computer. In a Fly.io machine, the command's own line says
   so, with your app's name in it.

As the service starts, it moves the present store into a folder of its own, named for the time, in
`set-aside`, and puts the copy in its place. Nothing is deleted. To call the restore off before the
restart, run `chronicle restore --cancel`. [Backups](local.md#backups) says what is refused, and why.

### Updates in the cloud

Nothing updates by itself: the Blueprint turns Render's automatic deploys of new code off, and
**Auto Sync** off, step 6 of [Set it up on Render](#set-it-up-on-render), keeps a change to `render.yaml` from deploying
the service.

1. When a new version is out, on the service's page: **Manual Deploy**, then **Deploy latest
   commit**. If the new version's notes say that `render.yaml` changed, apply that change too: on
   the Blueprint's page, **Manual sync**.
2. The service is away for a few seconds while the new one starts, since a service with a disk is
   stopped before the new one comes up.
3. If the new version changes the store's layout, the service copies the store first, as
   `chronicle-2027-03-09T101500Z-before-layout-24.db`, checks the copy, and keeps it. Nothing
   removes it. If that copy cannot be made, the service does not start, and its log on Render says
   why.

At Fly.io, run `chronicle cloud setup` again with `--code` and the folder of the new version's code,
and say yes to deploying it; or deploy it yourself: `fly deploy` with that folder, `--config` with
the `fly.toml` in your store folder, and `--dockerfile` with the `Dockerfile` in that folder. The
service is away for a few seconds, and makes the same copy before a change of layout.

**The way back:** in the **Shell**, name the copy the update made with `chronicle restore`, then
**Manual Deploy**, **Deploy a specific commit**, and pick the version before. The older version
puts the copy back as it starts. This works when the version you go back to is this one or a later
one, since earlier versions do not put a copy back by themselves.

### From a copy of the code

The button deploys the public repository. To deploy a copy of the code instead, such as one shared
with you before Chronicle is public, or one with another region in its `render.yaml`:

1. Make a new repository on GitHub for the copy, and keep it empty. On GitHub's page for a new
   repository:
   - **Owner:** your own account, not an organization, unless you mean an organization to hold it.
   - **Private.**
   - Leave **Add a README file** off, and set **.gitignore** and **License** to **None**. GitHub
     offers each of these, and any of them puts a first commit of its own in the repository.
2. Put the copy in it as its main branch. From a terminal in the copy's folder, with your account's
   name and the repository's name in place of the capitals:

   ```bash
   git push https://github.com/YOUR-ACCOUNT/YOUR-REPOSITORY.git HEAD:main
   ```

   If the repository already holds a first commit of GitHub's, push the copy to a branch of its own
   instead, such as `HEAD:chronicle`, and pick that branch in Render's form below.
3. In Render: **New**, then **Blueprint**. Connect your GitHub account if Render asks, and let
   Render's GitHub app read that one repository.
4. Click **Connect** beside the repository. Render's form asks for a name for the Blueprint and the
   branch to use, and shows the service and its disk with their prices. Render asks for a card if
   your account has none, and holds a dollar on it to check it. Click **Deploy Blueprint**.

Everything after the button above is the same from there.

### On any other Docker host

The container runs anywhere Docker does. It needs a volume for `/data`, the token in
`CHRONICLE_TOKENS`, and a front door that serves it over HTTPS, such as Caddy. From a copy of the
code:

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

The third line makes a token and keeps it in your shell, unseen. Keep it somewhere private too, since
it is needed again whenever the container is made again. `-e CHRONICLE_TOKENS` hands it to the
container by its name, so it is on no command line. `CHRONICLE_HOST` is your HTTPS address: the
page ChatGPT and Claude sign in on needs it. Your front door then passes `https://journal.example.com`
to `127.0.0.1:8000`.

### What the container does by itself

| What | How |
| --- | --- |
| Where the store is | `/data`, the disk Render keeps (`CHRONICLE_STORE_PATH`). |
| The port | The one the hosting service names in `PORT`; 8000 when it names none. |
| Its public address | `CHRONICLE_HOST` when you set it. On Render, the address Render gave the service. |
| Copies a day | `CHRONICLE_BACKUPS`, `rolling` unless you set it. |
| Not as root | A hosting service starts a container as root, and a new disk is root's. The container gives the disk to its own account, named in `CHRONICLE_RUN_AS`, and becomes that account before it reads a setting or opens the store. Each `chronicle` command in the shell does the same. |
| The caller's address | Not taken from the headers the hosting service's front door adds, which a caller can write too. Behind Render, requests reach the service from several of Render's own addresses, and the sign-in page's limits on wrong passwords and on new connectors count each of those addresses on its own. The token's 256 random bits keep guessing it out of reach either way. |
| Health | Render checks that the port answers. `/health` still needs the token. |
| The token in an address | Never. The `/t/<token>/` door, made for a connector that can send no header, is left out, as on your own computer. Claude and ChatGPT sign in, and every other client sends the token in a header. |
| Its packages | One exact version each, checked against its hashes (`deploy/requirements.txt`). Anthropic's and OpenAI's SDKs are among them, so the background work is a setting away. |

### What was checked

- **The suite,** on every pull request: the container's start with stand-ins for Render and for its
  account; the copies a day, the copy before a layout change, and putting a copy back, each refusal
  among them; `GET /backup`, each door it does not open, and what it writes down; no door with the
  token in the address; and that the container's files agree with each other and hold no secret.
- **The container,** on GitHub's own Linux machine for every pull request (the "container"
  workflow, `tools/container_check.py`): built from the Dockerfile and run as a hosting service runs
  it. Its disk given to root at first, as a new one is; the service running as its own account;
  writing and reading the journal; a copy asked for in its shell; a copy over the network; a new
  container on the same disk with the journal still there; a restore; and the token in no log.
- **By hand on Render,** from a private copy of the code, as [From a copy of the code](#from-a-copy-of-the-code) says: the
  deploy and its start; the token on the **Environment** page; the journal page; Claude's connector
  on the web and on the phone; one ChatGPT connector used by GPT Work and by Codex; `chronicle oauth
  list`, `chronicle backup` and `chronicle restore` in the **Shell**; a copy downloaded to a
  computer, the same size as on the server; a restart, with the journal still there; and a restore,
  after which what was written after the copy was gone and what came before it stayed. Render
  showed the machine and the disk at $7.00 and $0.50 a month, charged by the second.
- **Not checked:** the button itself, which waits for the public repository to hold the release.
