"""Command line: python -m parsica_chronicle <command>

    serve      run the service (reads CHRONICLE_* from the environment)
    import     seed the store from one or more memory export JSON files
    stats      print the store's counts, the refs metric, the enrichment backlog and API usage as JSON
    enrich     --check, --compare or --backfill: the enrichment models, side by side or over the store
               (only with the background work on: CHRONICLE_PROVIDER names the API). --check asks the
               main model alone; --check --fallbacks asks every model in the chain, each a paid call
    archive    move Claude Code turns older than 14 days to turns_archive (nightly timer)
    links      backfill: hold every record to the link rule, oldest first, and propose its links (free)
    rebuild    rebuild the FTS5 indexes from the tables
    token      print a fresh token for CHRONICLE_TOKENS
    oauth      list the clients and grants of the OAuth door (the ChatGPT connector), or revoke a grant
    jobs       failed: the failed jobs with their clear marks; clear: mark failed jobs cleared by hand
    redo       queue failed checkpoint and ingest jobs again; --dry-run lists them, --run works them here
    reread     queue a reading of the middles of long turns that older readings left out; --dry-run lists them
    dedup      --report: the close pairs the duplicate check cannot see, counted, a sample labeled by the
               background work's first model; read only, written to dedup/ in the store directory

The background work's settings, one command each (commands.py). Given no value, each shows the current one:
    settings   every setting, its value, and where it comes from
    provider   the provider the background work calls
    model      the main model
    fallbacks  the models tried after it
    effort     how hard the model is asked to think
    address    the provider's address, where it differs by account or machine
    price      the main model's price, in US dollars per million tokens
    key        a provider's key, typed at a hidden prompt and saved in this computer's keychain

And one that stands apart from the background work:
    copies     whether the hooks keep each prompt and reply (the conversation copies); on by default

On a person's own computer (local.py, bridge.py):
    local      setup, start, stop, status and remove: one service for this computer, reached only from it
    mcp        the bridge: a local MCP server a client on this computer starts for itself
    hook       hand one Claude Code or Codex hook to this computer's service

Copies of the store, wherever it is (backup.py):
    backup     make a whole, checked copy of the store now, in the backups folder beside it
    restore    name a copy to put back the next time the service starts; with none named, list the copies

In a person's own cloud account (cloud.py):
    cloud      run: the service itself, as a container at a hosting service runs it
"""

from __future__ import annotations

import os
import sys

if __name__ == "__main__" and sys.argv[1:2] == ["hook"] and not os.environ.get("CHRONICLE_RUN_AS", "").strip():
    # A hook goes to quick.py before anything else of the program loads: Codex counts the program's start in the 3
    # seconds it gives an Interrupt or a SessionEnd. In a container that asks to stop being root first
    # (cloud.run_as), main runs instead, as for every other command.
    from .quick import main as _hook_main
    sys.exit(_hook_main(sys.argv[2:]))

import argparse  # noqa: E402 - after a hook's own way out, above
import json  # noqa: E402
import secrets  # noqa: E402
from typing import Any, Callable  # noqa: E402

from . import __version__, backup, bridge, claudecode, clients, cloud, codex, commands, local  # noqa: E402
from .config import STORE_HELP, ConfigError, for_command, load  # noqa: E402
from .extras import program  # noqa: E402


def _config(args: argparse.Namespace, *, need_tokens: bool, usual: bool = True):
    """A command's configuration. Given no --store it uses CHRONICLE_STORE_PATH, else the usual folder in the home
    folder where a Chronicle is there (config.for_command). The service asks with usual=False: for it the variable
    has no default on purpose."""
    return load(for_command(args, usual=usual), need_tokens=need_tokens)


# What --run says where no folder was named. It works a store's queue in this process, which is for a copy where
# no service runs, and the usual folder is where a service on this computer runs.
RUN_NAMES_ITS_FOLDER = ("--run works the queue in this process, for a restored copy where no service runs, so it is "
                        "never given the usual folder, where a service may be running. Name the copy's folder with "
                        "--store, or set CHRONICLE_STORE_PATH")


def _run_without_a_folder(args: argparse.Namespace) -> bool:
    """Whether --run was given with no store folder named, on the command line or in the environment."""
    return bool(args.run) and not args.store and not os.environ.get("CHRONICLE_STORE_PATH", "").strip()


def cmd_serve(args: argparse.Namespace) -> int:
    # Fail here, with the reason, rather than inside uvicorn. The service is never given the usual folder.
    _config(args, need_tokens=True, usual=False)
    import uvicorn

    uvicorn.run("parsica_chronicle.asgi:app", host=args.host, port=args.port, log_level="info", proxy_headers=True,
                access_log=False)
    return 0


def cmd_import(args: argparse.Namespace) -> int:
    from .importer import import_files
    from .store import Store

    config = _config(args, need_tokens=False)
    store = Store(config.db_path, secrets=config.tokens)   # refuse the server's own tokens, when they are set
    report = import_files(store, args.files)
    print(report.summary())
    return 0


def cmd_stats(args: argparse.Namespace) -> int:
    from .enrich import PROMPT_VERSION
    from .store import Store

    config = _config(args, need_tokens=False)
    store = Store(config.db_path)
    out = store.stats()
    out["provider"] = config.provider
    out["enrichment"] = store.enrichment_backlog(config.model, PROMPT_VERSION)
    out["jobs_by_kind"] = store.job_counts()
    out["failed_jobs"] = store.failed_jobs(20)
    out["failed_open"] = store.failed_open()
    out["usage"] = store.usage_by_day(args.days)
    print(json.dumps(out, indent=2))
    return 0


def _names(raw: str | None, *, lower: bool = False) -> tuple[str, ...]:
    """A comma separated option as the names in it, each once. A model's name is kept as typed."""
    names = (part.strip() for part in (raw or "").split(","))
    return tuple(dict.fromkeys(name.lower() if lower else name for name in names if name))


def cmd_enrich(args: argparse.Namespace) -> int:
    from datetime import datetime, timezone

    from . import compare, enrich
    from .config import PROVIDERS, Target, key_variable
    from .llm import sdk_missing, transport_for
    from .render import counted
    from .store import Store

    config = _config(args, need_tokens=False)
    if not config.background:
        names = ", ".join(name for name in PROVIDERS if name != "none")
        if config.switched_off:         # the variable is set: a saved none switched it off, and wins over it
            print(f"chronicle: the background work is off ({config.why_off}), so no model is called and nothing "
                  f"is queued. To use this command, switch it on again: {program()} provider NAME ({names}). The "
                  "provider the environment names is then the one that runs.", file=sys.stderr)
            return 2
        print("chronicle: the background work is off, so no model is called and nothing is queued. To use this "
              f"command, set CHRONICLE_PROVIDER to the provider it should call ({names}) and give it that "
              "provider's key.", file=sys.stderr)
        return 2
    main = config.endpoints[0]
    rates = {config.model: config.price} if config.price else {}       # the price settings are the main model's
    # --models names models on the main provider. Without it, the check asks the main model alone, since every
    # model asked is a paid call: --fallbacks has it ask every model in the chain, each through its own provider.
    # The compare runs the main provider's.
    named = _names(args.models)
    if args.fallbacks and not args.check:
        print("chronicle: --fallbacks goes with --check: it has the check ask every fallback too", file=sys.stderr)
        return 2
    if args.fallbacks and named:
        print("chronicle: give --models or --fallbacks, not both: --models names the models the check asks, and "
              "--fallbacks has it ask the chain that is set", file=sys.stderr)
        return 2

    if args.backfill:
        store = Store(config.db_path)
        result = enrich.queue_backfill(store, config.model, include_failed=args.retry_failed, dry_run=args.dry_run)
        cost = enrich.estimate(store, config.model, result["entries"], rate=config.price, provider=config.provider)
        verb = "would queue" if args.dry_run else "queued"
        # Every count of one is said in the singular, by the pages' own helper.
        words = {"record": ("record", "records"), "journal": ("journal entry", "journal entries")}
        tables = ", ".join(counted(n, *words.get(t, (t, t))) for t, n in sorted(result["by_table"].items()))
        print(f"{counted(result['entries'], 'entry', 'entries')} {'needs' if result['entries'] == 1 else 'need'} "
              f"enrichment with {config.model} and prompt {enrich.PROMPT_VERSION} ({tables or 'none'}).")
        if result["by_session"]:
            theirs = "carries metadata its" if result["by_session"] == 1 else "carry metadata their"
            print(f"{result['by_session']:,} of them {theirs} own session wrote; the model's replaces it.")
        if not args.dry_run:
            were = "was" if result["already_queued"] == 1 else "were"
            print(f"{verb} {result['queued']:,}; {result['already_queued']:,} {were} already queued.")
        dollars = "unknown (no price for this model)" if cost["dollars"] is None else f"about ${cost['dollars']:.2f}"
        print(f"Estimate: {dollars} at {cost['per_call_tokens'][0]} in and {cost['per_call_tokens'][1]} out per call,"
              f" from {cost['from']}. The service's worker drains the queue; /health shows the backlog.")
        return 0

    if not config.api_keys:
        print(f"chronicle: no API key is configured ({key_variable(config.provider)})", file=sys.stderr)
        return 2
    missing = next((found for found in (sdk_missing(endpoint.provider) for endpoint in config.endpoints) if found),
                   None)
    if missing:
        print(f"chronicle: {missing}", file=sys.stderr)
        return 2

    if args.check:
        rows: list[dict] = []
        asked = config.chain if args.fallbacks else config.chain[:1]
        for endpoint in config.endpoints:
            if named:
                targets = [Target(main.provider, name) for name in named] if endpoint is main else []
            else:
                targets = [target for target in asked if target.provider == endpoint.provider]
            if not targets:
                continue
            if not endpoint.keys:
                rows += [{"model": config.label(target), "outcome": "error", "seconds": 0.0,
                          "detail": f"no API key is configured ({endpoint.key_var})"} for target in targets]
                continue
            found = compare.run_check([target.model for target in targets], transport=transport_for(endpoint),
                                      keys=endpoint.keys, effort=endpoint.effort, provider=endpoint.provider,
                                      rates=rates if endpoint is main else None)
            rows += [{**row, "model": config.label(target)} for target, row in zip(targets, found)]
        for row in rows:
            tokens = f"{row.get('input_tokens', 0)} in, {row.get('output_tokens', 0)} out" if "input_tokens" in row else ""
            cost = "" if row.get("cost_usd") is None else f", ${row['cost_usd']:.5f}"
            detail = f" ({row['detail']})" if row.get("detail") else ""
            print(f"{row['model']}: {row['outcome']}{detail}  {tokens}{cost}  {row['seconds']}s")
        left = [] if named else [config.label(target) for target in config.chain if target not in asked]
        if left:
            fallbacks = "fallback was" if len(left) == 1 else "fallbacks were"
            print(f"Only the main model was asked. The {fallbacks} not: {', '.join(left)}. To ask every one, each a "
                  f"paid call: {program()} enrich --check --fallbacks")
        return 0 if all(r["outcome"] == "ok" for r in rows) else 1

    models = named or tuple(target.model for target in config.chain if target.provider == main.provider)
    store = Store(config.db_path)
    entries = compare.sample(store.enrich_pool(), args.sample, seed=args.seed,
                             subjects=_names(args.subjects, lower=True))
    report = compare.run_compare(entries, models, transport=transport_for(main), keys=main.keys,
                                 effort=main.effort, known_subjects=store.known_subjects(),
                                 concurrency=config.worker_concurrency, provider=main.provider, rates=rates)
    now = datetime.now(timezone.utc)
    md_path, json_path = compare.write_report(report, args.out or config.store_path / "compare",
                                              now.strftime("%Y%m%dT%H%M%SZ"),
                                              now.strftime("%Y-%m-%d %H:%M UTC"))
    for model in models:
        t = report["totals"][model]
        cost = "unknown" if t["cost_usd"] is None else f"${t['cost_usd']:.4f}"
        print(f"{model}: {t['ok']} ok, {t['refused']} refused, {t['errors']} errors, {cost}")
    print(f"Side by side: {md_path}\nAll of it: {json_path}")
    return 0


def cmd_rebuild(args: argparse.Namespace) -> int:
    from .engine.fts import FtsEngine
    from .store import Store

    config = _config(args, need_tokens=False)
    FtsEngine(Store(config.db_path)).rebuild()
    print("indexes rebuilt")
    return 0


def cmd_archive(args: argparse.Namespace) -> int:
    from .store import Store

    config = _config(args, need_tokens=False)
    moved = Store(config.db_path).archive_turns(days=args.days)
    print(f"{moved} turns older than {args.days} days moved to turns_archive")
    return 0


def cmd_links(args: argparse.Namespace) -> int:
    """links backfill: every record, oldest first, held to the rule that proposes updates and challenges as records
    are written (linkrules.py). Free: no model is called. --dry-run counts and writes nothing.

    links check: queue the model's check (linkcheck.py) of every live update and challenge the rule proposed that
    nothing has confirmed. Paid, once the worker runs them. --dry-run gives the count and the estimate first and
    queues nothing."""
    from . import linkcheck, linkrules
    from .llm import cost_usd
    from .store import Store

    config = _config(args, need_tokens=False)
    if args.action == "check":
        store = Store(config.db_path)
        waiting = store.links_awaiting_check(linkcheck.CHECKED_KINDS)
        kinds = ", ".join(f"{sum(link['kind'] == kind for link in waiting)} {kind}" for kind in linkcheck.CHECKED_KINDS)
        print(f"{len(waiting)} links the rule proposed await the model's check ({kinds}).")
        if not config.background:
            print(f"The background work is off ({config.why_off}), so no model checks them. Nothing was queued.")
            return 0 if args.dry_run else 2
        dollars = cost_usd(config.model, len(waiting) * linkcheck.TOKENS_IN, len(waiting) * linkcheck.TOKENS_OUT,
                           rate=config.price, provider=config.provider)
        print(f"Estimate: {'unknown (no price for this model)' if dollars is None else f'about ${dollars:,.4f}'} "
              f"with {config.model} and prompt {linkcheck.PROMPT_VERSION}, at about {linkcheck.TOKENS_IN} in and "
              f"{linkcheck.TOKENS_OUT} out per link.")
        if args.dry_run:
            print("Nothing was queued.")
            return 0
        queued = linkcheck.queue(store, waiting)
        print(f"Queued {queued}; {len(waiting) - queued} were already queued. The service's worker runs them; "
              "/health shows the backlog.")
        return 0

    counts = linkrules.backfill(Store(config.db_path), dry_run=args.dry_run)
    found = (f"{counts['updates']} updates, {counts['challenges']} challenges and {counts['related']} related links "
             f"among {counts['records']} records")
    if args.dry_run:
        print(f"Would propose {found}. Nothing was written.")
    else:
        print(f"Proposed {found}, by rule and marked inferred. Each shows on its two entries' pages in the store "
              "viewer. In search, a record another one updates now sits right below it, and a challenged pair sits "
              "together; a related link changes nothing about how search ranks.")
    return 0


def cmd_token(args: argparse.Namespace) -> int:
    print(secrets.token_urlsafe(36))
    return 0


def cmd_jobs(args: argparse.Namespace) -> int:
    """jobs failed: the newest failed jobs, each with its clear mark when it has one, after the count still open.
    jobs clear: the explicit clear, by hand: the failed jobs named, or every open one with --all, marked cleared by
    hand with the reason. Nothing is deleted; a cleared job stays in the table and on the list. A later job of the
    same kind and target that finishes clears a failure on its own."""
    from .gates import first_credential
    from .store import Store

    config = _config(args, need_tokens=False)
    store = Store(config.db_path)
    if args.action == "failed":
        rows = store.failed_jobs(args.limit)
        open_ = store.failed_open()
        kinds = ", ".join(f"{n} {kind}" for kind, n in open_["by_kind"].items())
        print(f"{open_['count']} failed job(s) not cleared" + (f" ({kinds})" if kinds else "")
              + f"; showing the newest {len(rows)}")
        for row in rows:
            mark = f"cleared {row['cleared_at']} {row['cleared_by']}" if row["cleared_at"] else "open"
            print(f"job {row['id']}  {row['kind']} {row['target']}  failed {row['done_at']}  attempts {row['attempts']}"
                  f"  {mark}\n    {row['last_error'] or ''}")
        return 0
    if not args.ids and not args.all:
        print("chronicle: jobs clear needs job ids or --all (jobs failed shows the ids)", file=sys.stderr)
        return 2
    reason = (args.reason or "").strip()
    found = first_credential([("reason", reason)], config.tokens)
    if found:
        print(f"chronicle: refused: the reason contains what looks like {found[1]}; nothing was cleared",
              file=sys.stderr)
        return 2
    cleared = store.clear_failed(None if args.all else args.ids, reason=reason)
    if not cleared:
        print("nothing to clear: no open failed job matches (jobs failed shows them)")
        return 0
    print(f"cleared {len(cleared)} failed job(s): {', '.join(str(i) for i in cleared)}; the rows stay, marked"
          f" cleared by hand{': ' + reason if reason else ''}")
    return 0


def cmd_reread(args: argparse.Namespace) -> int:
    """The re-read (reread.py): every turn with a prompt or a reply too long for the readings before ingest-5,
    listed by where it stands, with the characters never read. That list is all this version gives: reading the
    middles is built and not switched on (store.READINGS_ON), so without --dry-run it says so and queues nothing.
    No option here switches it on. Once it is on: unless --dry-run, a reading of each middle is queued, and with
    --run worked in this process. Exit 0, or 2 when it could not start."""
    from . import redo, reread
    from .store import READINGS_ON, Store

    if _run_without_a_folder(args):
        print(f"chronicle: {RUN_NAMES_ITS_FOLDER}", file=sys.stderr)
        return 2
    config = _config(args, need_tokens=False)
    if not config.db_path.exists():
        print(f"chronicle: no store at {config.db_path}", file=sys.stderr)   # never create one by re-reading
        return 2
    store = Store(config.db_path, secrets=config.tokens)
    items = reread.plan(store)
    print("\n".join(reread.report(items)))
    if args.dry_run:
        print("dry run: nothing was queued")
        return 0
    if not READINGS_ON.get("middle"):
        print("The re-read is not switched on in this version: nothing was queued, and no setting or option turns "
              f"it on. The list above is what it will read. {program()} reread --dry-run prints the same list.")
        return 0
    if not any(item["state"] == reread.TO_READ for item in items):
        return 0
    if args.run and not (config.background and config.api_keys):
        print("chronicle: --run needs the background work on, with its key (CHRONICLE_PROVIDER and the provider's "
              "key); nothing was queued", file=sys.stderr)
        return 2
    targets = reread.queue(store, items)
    print(f"queued the middle of {len(targets)} turn(s) to be read")
    if not args.run:
        if config.background:
            print("The service's worker takes them; /health shows them go, under ingest as middles_read.")
        else:
            print(f"The background work is off ({config.why_off}), so nothing reads them until it is on.")
        return 0
    outcome = redo.run(store, config)
    print(f"ran {outcome['ran']} job(s) in this process; {outcome['left']} left queued")
    return 0


def cmd_redo(args: argparse.Namespace) -> int:
    """The redo (redo.py): the failed checkpoint and ingest jobs not cleared, listed with their stretches and sizes;
    then queued again under their own targets, unless --dry-run; and worked in this process with --run, for a
    restored copy where no service runs. Exit 0 when nothing is left failed, 1 when a redo failed again, 2 when it
    could not start."""
    from . import redo
    from .store import Store

    if _run_without_a_folder(args):
        print(f"chronicle: {RUN_NAMES_ITS_FOLDER}", file=sys.stderr)
        return 2
    config = _config(args, need_tokens=False)
    if not config.db_path.exists():
        print(f"chronicle: no store at {config.db_path}", file=sys.stderr)   # never create one by redoing
        return 2
    store = Store(config.db_path, secrets=config.tokens)
    items = redo.failed_stretches(store)
    print("\n".join(redo.report(items)))
    if args.dry_run or not any(not i["problem"] and not i["done"] for i in items):
        return 0
    if args.run and not (config.background and config.api_keys):
        print("chronicle: --run needs the background work on, with its key (CHRONICLE_PROVIDER and the provider's "
              "key); nothing was queued", file=sys.stderr)
        return 2
    targets = redo.queue(store, items)
    print(f"queued {len(targets)} stretch(es) again: " + (", ".join(targets) if targets else "none; each was already waiting"))
    if not args.run:
        if config.background:
            print("The service's worker takes them; /health shows them go, and each that lands clears its failed job.")
        else:
            print(f"The background work is off ({config.why_off}), so nothing runs them until it is on.")
        return 0
    outcome = redo.run(store, config)
    print(f"ran {outcome['ran']} job(s) in this process; {outcome['left']} left queued"
          + (f"; worker {outcome['worker']['state']}: {outcome['worker'].get('reason', '')}"
             if outcome["worker"]["state"] != "on" and outcome["worker"].get("reason") else ""))
    failed = 0
    for landed in redo.landed(store, targets):
        if landed["entry"] is not None:
            print(f"\n{landed['target']}: checkpoint {landed['entry']['id']} dated {landed['entry']['created_at']}, "
                  f"{landed['records']} record(s) written\n{landed['entry']['text']}")
        elif landed["state"] == "done":
            print(f"\n{landed['target']}: the model found nothing to record; {landed['records']} record(s) written")
        else:
            failed += 1
            print(f"\n{landed['target']}: {landed['state']}: {landed['error'] or 'no error recorded'}")
    return 1 if failed else 0


def cmd_dedup(args: argparse.Namespace) -> int:
    """dedup --report (dedup.py): the close pairs within a subject below the duplicate bar, in two bands, counted by
    subject, kind and source, and a sample labeled repeat, update or different by the background work's first
    model, written to dedup/ in the store directory. The store is only read; with the background work off, or no
    key, the sample goes unlabeled."""
    from datetime import datetime, timezone

    from . import dedup
    from .store import Store
    from .worker import chain_links

    config = _config(args, need_tokens=False)
    if not config.db_path.exists():
        print(f"chronicle: no store at {config.db_path}", file=sys.stderr)   # never create one by reading
        return 2
    if not 0 < args.floor < 1:
        print("chronicle: --floor is a share between 0 and 1, such as 0.5", file=sys.stderr)
        return 2
    if args.sample < 0:
        print("chronicle: --sample is a number of pairs, 0 or more", file=sys.stderr)
        return 2
    store = Store(config.db_path)
    data = dedup.report(store, floor=args.floor, sample_size=args.sample, seed=args.seed,
                        links=chain_links(config)[:1], why_off=config.why_off)
    now = datetime.now(timezone.utc)
    md_path, json_path = dedup.write_report(data, args.out or config.store_path / "dedup",
                                            now.strftime("%Y%m%dT%H%M%SZ"), now.strftime("%Y-%m-%d %H:%M UTC"))
    c = data["counts"]
    print(f"{c['records']:,} records; {c['pairs']:,} close pairs within a subject at or above {args.floor:.2f} and "
          f"below {data['bar']:.2f}" + (": " + ", ".join(f"{band} {n}" for band, n in sorted(c["by_band"].items()))
                                        if c["by_band"] else ""))
    if data["note"]:
        print(f"Sample of {len(data['sample'])}: {data['note']}.")
    elif data["sample"]:
        print(f"Sample of {len(data['sample'])} labeled by {data['model']}: "
              + ", ".join(f"{k} {n}" for k, n in sorted(data["sample_by_label"].items()))
              + f"; {data['tokens'][0]:,} tokens in, {data['tokens'][1]:,} out.")
    print(f"To read: {md_path}\nAll of it: {json_path}")
    return 0


def cmd_oauth(args: argparse.Namespace) -> int:
    """oauth list: every client and every grant, with its live tokens and its use, and for each grant whether it is
    active, and when it ends unless it is used, or ended, with when and why (oauth.state; the rule read is the one
    the service kept, and the listing ends nothing itself); oauth revoke <grant>: the grant
    is marked revoked and its tokens stop opening /mcp. Nothing printed is a secret: the store holds hashes. Nothing
    a client wrote is printed as given: its name and each of its redirect addresses are shown visibly (visible()),
    so each client and each grant stays on a line of its own and no escape sequence reaches the terminal."""
    from . import oauth
    from .store import Store, visible

    config = _config(args, need_tokens=False)
    store = Store(config.db_path)
    if args.action == "list":
        clients = oauth.clients(store)
        grants = oauth.grants(store)
        rule = oauth.idle_rule(store)
        print(f"{len(clients)} client(s), {len(grants)} grant(s)")
        for c in clients:
            name = visible(c["name"]) if c["name"] else "unnamed"
            print(f"client {c['id']}  {name}  {c['auth_method']}  registered {c['created_at']}"
                  f"  redirects {', '.join(visible(uri) for uri in c['redirect_uris'])}")
        for g in grants:
            state = oauth.state(g, rule)
            name = visible(g["client_name"]) if g["client_name"] else "unnamed"
            print(f"grant {g['id']}  client {g['client_id']} ({name})  approved {g['approved_at']}"
                  f"  {state}  live tokens: {g['live_access']} access, {g['live_refresh']} refresh"
                  f"  uses {g['uses']}  last used {g['last_used_at'] or 'never'}")
        return 0
    if not args.grant:
        print("chronicle: oauth revoke needs the grant id (oauth list shows them)", file=sys.stderr)
        return 2
    if oauth.revoke_grant(store, args.grant):
        print(f"grant {args.grant} revoked")
        return 0
    print(f"chronicle: no grant {args.grant}", file=sys.stderr)
    return 1


def _ctrl_c_said(before: Callable[..., Any]) -> Callable[..., None]:
    """sys.excepthook for the program's own run: a Ctrl+C that ends a command is said in one
    plain line in place of Python's traceback, and Python then ends the program as it ends any program stopped so,
    by the signal itself on macOS and Linux and with Windows' own status for it there, so that a script that ran it
    stops too. Anything else goes to *before*, the hook there was."""
    def said(kind: type[BaseException], value: BaseException, traceback: Any) -> None:
        if issubclass(kind, KeyboardInterrupt):
            print(f"chronicle: {bridge.STOPPED}", file=sys.stderr)
        else:
            before(kind, value, traceback)
    return said


def main(argv: list[str] | None = None) -> int:
    if argv is None:        # the program's own run, not a caller with words of its own: a Ctrl+C said in one line
        sys.excepthook = _ctrl_c_said(sys.excepthook)
    parser = argparse.ArgumentParser(prog="chronicle", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--version", action="version", version=f"chronicle {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("serve", help="run the service")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8000)
    p.add_argument("--store", help="overrides CHRONICLE_STORE_PATH, which the service needs: it has no default")
    p.set_defaults(func=cmd_serve)

    p = sub.add_parser("import", help="seed the store from memory export JSON files")
    p.add_argument("files", nargs="+")
    p.add_argument("--store", help=STORE_HELP)
    p.set_defaults(func=cmd_import)

    p = sub.add_parser("stats", help="print store counts")
    p.add_argument("--days", type=int, default=7, help="days of API usage to show (default 7)")
    p.add_argument("--store", help=STORE_HELP)
    p.set_defaults(func=cmd_stats)

    p = sub.add_parser("enrich", help="check the models, compare them, or queue the backfill")
    mode = p.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true",
                      help="one harmless note to the main model, a paid call; --fallbacks adds the fallbacks")
    mode.add_argument("--compare", action="store_true", help="each model on the same sample, written side by side")
    mode.add_argument("--backfill", action="store_true",
                      help="queue every entry never enriched, or enriched with another model or prompt version")
    p.add_argument("--fallbacks", action="store_true",
                   help="check: ask every fallback too, each a paid call; without it only the main model is asked")
    p.add_argument("--models", help="models on the main provider, comma separated; the check asks these in place "
                                    "of the main model, and the compare runs these in place of the configured chain")
    p.add_argument("--sample", type=int, default=24, help="entries in the compare (default 24)")
    p.add_argument("--subjects", help="subjects the compare must include, comma separated")
    p.add_argument("--seed", type=int, default=1, help="the same seed picks the same sample")
    p.add_argument("--out", help="folder for the compare files (default: compare/ in the store directory)")
    p.add_argument("--retry-failed", action="store_true",
                   help="backfill: include entries whose last job failed")
    p.add_argument("--dry-run", action="store_true", help="backfill: count, queue nothing")
    p.add_argument("--store", help=STORE_HELP)
    p.set_defaults(func=cmd_enrich)

    p = sub.add_parser("rebuild", help="rebuild the FTS5 indexes")
    p.add_argument("--store", help=STORE_HELP)
    p.set_defaults(func=cmd_rebuild)

    p = sub.add_parser("archive", help="move turns older than N days to turns_archive")
    p.add_argument("--days", type=int, default=14)
    p.add_argument("--store", help=STORE_HELP)
    p.set_defaults(func=cmd_archive)

    p = sub.add_parser("links", help="propose the rule's links among the records already stored (free), or queue "
                                     "the model's check of them (paid)",
                       description="backfill holds every record, oldest first, to the rule that proposes updates "
                                   "and challenges as records are written, and proposes the links it finds. No model "
                                   "is called. A second run adds nothing the first did, and a link someone undid is "
                                   "not proposed again. check queues the background work's model to check each "
                                   "update and challenge the rule proposed that nothing has confirmed; it needs the "
                                   "background work on, and each check is a paid call.")
    p.add_argument("action", choices=["backfill", "check"])
    p.add_argument("--dry-run", action="store_true",
                   help="backfill: count what would be proposed; check: count and estimate; write nothing")
    p.add_argument("--store", help=STORE_HELP)
    p.set_defaults(func=cmd_links)

    p = sub.add_parser("token", help="print a fresh token")
    p.set_defaults(func=cmd_token)

    p = sub.add_parser("oauth", help="list the OAuth door's clients and grants, or revoke a grant")
    p.add_argument("action", choices=["list", "revoke"])
    p.add_argument("grant", nargs="?", help="revoke: the grant id, g_..., as oauth list shows it")
    p.add_argument("--store", help=STORE_HELP)
    p.set_defaults(func=cmd_oauth)

    p = sub.add_parser("jobs", help="failed: list the failed jobs with their clear marks; clear: mark them cleared by hand")
    p.add_argument("action", choices=["failed", "clear"])
    p.add_argument("ids", nargs="*", type=int, help="clear: the job ids, as jobs failed shows them")
    p.add_argument("--all", action="store_true", help="clear: every failed job not yet cleared")
    p.add_argument("--reason", help="clear: why, kept on each row")
    p.add_argument("--limit", type=int, default=20, help="failed: how many to show (default 20)")
    p.add_argument("--store", help=STORE_HELP)
    p.set_defaults(func=cmd_jobs)

    p = sub.add_parser("redo", help="queue the failed checkpoint and ingest jobs again (--dry-run lists, --run works them here)")
    p.add_argument("--dry-run", action="store_true", help="list the failed stretches with their sizes; queue nothing")
    p.add_argument("--run", action="store_true",
                   help="work the queue in this process, for a restored copy where no service runs; it needs "
                        "the copy's folder named, with --store or CHRONICLE_STORE_PATH")
    p.add_argument("--store", help=STORE_HELP)
    p.set_defaults(func=cmd_redo)

    p = sub.add_parser("reread", help="list the long turns whose middles older readings left out; reading them "
                                      "is not switched on in this version")
    p.add_argument("--dry-run", action="store_true", help="list the turns and the characters never read; queue nothing")
    p.add_argument("--run", action="store_true",
                   help="once the re-read is switched on: work the queue in this process, for a restored copy "
                        "where no service runs; it needs the copy's folder named, with --store or "
                        "CHRONICLE_STORE_PATH. It switches nothing on")
    p.add_argument("--store", help=STORE_HELP)
    p.set_defaults(func=cmd_reread)

    p = sub.add_parser("dedup", help="the duplicates report: close pairs below the duplicate bar, read only")
    p.add_argument("--report", action="store_true", required=True,
                   help="write the report to dedup/ in the store directory")
    p.add_argument("--floor", type=float, default=0.5, help="the lowest share of terms a pair holds (default 0.5)")
    p.add_argument("--sample", type=int, default=120, help="pairs the model labels (default 120)")
    p.add_argument("--seed", type=int, default=1, help="the same seed picks the same sample")
    p.add_argument("--out", help="folder for the report files (default: dedup/ in the store directory)")
    p.add_argument("--store", help=STORE_HELP)
    p.set_defaults(func=cmd_dedup)

    commands.add_parsers(sub)
    local.add_parsers(sub)
    bridge.add_parsers(sub)
    backup.add_parsers(sub)
    codex.add_parsers(sub)
    claudecode.add_parsers(sub)
    clients.add_parsers(sub)
    cloud.add_parsers(sub)

    words = sys.argv[1:] if argv is None else list(argv)
    try:
        # In a container that asks for it: stop being root before a setting is read or the store is touched, so
        # that nothing a command leaves in the store folder is root's. Anywhere else this does nothing.
        cloud.run_as(os.environ)
    except cloud.CloudError as exc:
        print(f"chronicle: {exc}", file=sys.stderr)
        return bridge.HOOK_MISTAKE if words[:1] == ["hook"] else 2
    try:
        args = parser.parse_args(argv)
    except SystemExit as stop:
        # A hook command that is written wrong says so and ends with a status no client stops a session for.
        if words[:1] == ["hook"] and stop.code not in (0, None):
            return bridge.HOOK_MISTAKE
        raise
    try:
        return args.func(args)
    except (ConfigError, commands.Refused, local.LocalError, codex.CodexError, claudecode.ClaudeError,
            cloud.CloudError) as exc:
        print(f"chronicle: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        if words[:1] != ["hook"]:
            raise                   # for Python to end the program with, in one line (_ctrl_c_said)
        print(f"chronicle: {bridge.STOPPED}", file=sys.stderr)   # a hook keeps its own status (quick.main)
        return bridge.HOOK_STOPPED


if __name__ == "__main__":
    sys.exit(main())
