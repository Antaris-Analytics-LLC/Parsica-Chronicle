"""Category tags: fixed rules that sort every record and journal entry into at most three of 12 categories.

The rules are frozen as categories-2 and stored on each entry in a column of their own, with the rules
version beside them. A change to a list is a new version, never an edit in place, because filters and
browsing go by these tags. An entry tagged by an older version is tagged again the next time the store
opens (store.py). Tags move no ranking unless the category boost is switched on (engine/ranker.py), and
it is off by default.

The 12 categories are made for a store like this one, where coding sessions and the people around them
keep what they learn: code, infrastructure, data, security, ai, product, design, writing, business, team,
incident and personal. Each has two lists:

- Words. Each entry in the list is one trigger, and may name the forms of one idea ("deploy/deployment"),
  which count once together. A category is tagged when two different triggers of it are in the text.
- Phrases of two words or more ("pull request", "root cause"). One is enough, since a phrase is too
  particular to turn up by chance.

So one word alone never tags an entry, and no everyday word is a trigger: "run", "plan", "change" or
"fit" sort nothing. An entry gets three categories at most: the ones with the most triggers, then by
name. The dollar sign before a figure ("$4,300", "$ 12") counts as one trigger of business; shell text
such as $HOME or ${PATH} does not.

Matching is by whole words in any form the search index treats as the same word (the Porter stem
engine/words.py computes, as SQLite's index does), and a phrase counts only with its words in order.
Matching substrings would find "eat" inside "create" and "ai" inside "maintain". The tags come from the
entry's own text alone, never from its enrichment, so they never depend on what a model wrote.

History. categories-1 was the 21 categories of Parsica Spirit (public, Apache-2.0, same author), where
one keyword was enough for a tag. In a store of technical work it put most entries in categories they
had nothing to do with. categories-2 is written new for this store. See PROVENANCE.md.
"""

from __future__ import annotations

import re
from typing import Iterable

from .engine import words

VERSION = "categories-2"
MAX_TAGS = 3                  # categories on one entry, at most
WORDS_NEEDED = 2              # different word triggers of one category that tag an entry; one phrase is enough

# Per category: its word triggers, each one idea with its forms separated by a slash.
RULES: dict[str, tuple[str, ...]] = {
    "code": (
        "python", "javascript", "typescript", "golang", "refactor/refactoring", "compiler/compile", "repository/repo",
        "commit/commits", "rebase", "linter/lint", "debug/debugging/debugger", "bug/bugs", "traceback",
        "stacktrace", "unittest", "pytest", "regex", "codebase", "github", "gitlab", "npm", "pypi", "sdk", "cli",
        "json", "yaml", "api/apis", "endpoint/endpoints", "html", "django", "flask", "fastapi", "nodejs", "py", "js",
        "template/templates", "frontend", "backend", "webhook/webhooks", "graphql", "jinja", "orm",
    ),
    "infrastructure": (
        "server/servers", "deploy/deployment/deployments", "docker/dockerfile", "kubernetes", "nginx", "systemd", "linux", "ubuntu", "aws", "azure", "gcp", "ec2", "s3", "terraform",
        "dns", "https", "ssl", "firewall", "vpc", "subnet", "cdn", "uptime", "latency", "bandwidth", "vm",
        "cloudflare", "heroku", "backup/backups", "proxy", "cron", "daemon", "ssh", "localhost", "env", "celery",
        "gb",
    ),
    "data": (
        "database/databases", "sqlite", "postgres/postgresql", "mysql", "sql", "schema/schemas",
        "migration/migrations", "dataset/datasets", "csv", "parquet", "etl", "analytics", "dashboard",
        "backfill", "replica/replication", "shard/sharding", "spreadsheet", "column/columns", "db", "redis",
        "sqlalchemy",
    ),
    "security": (
        "security", "credential/credentials", "password/passwords", "auth", "oauth",
        "authentication/authenticate", "permission/permissions",
        "encrypt/encryption/encrypted", "decrypt", "vulnerability/vulnerabilities", "cve", "exploit", "phishing",
        "malware", "2fa", "mfa", "yubikey", "keychain", "sso", "iam", "rbac", "xss", "csrf", "sandbox",
        "redact/redacted", "login/logout",
    ),
    "ai": (
        "ai", "llm/llms", "claude", "anthropic", "openai", "gpt", "gemini", "chatgpt", "benchmark/benchmarks",
        "eval/evals", "rag", "reranker/rerank", "ranker", "bm25", "mcp", "copilot", "hallucination/hallucinate",
        "multimodal", "chatbot",
    ),
    "product": (
        "roadmap", "release/releases", "launch/launched", "beta", "mvp", "milestone", "backlog", "prototype",
        "waitlist", "changelog", "feature/features", "onboarding", "demo",
    ),
    "design": (
        "ui", "ux", "layout", "typography", "font/fonts", "palette", "css", "figma", "mockup", "wireframe",
        "logo", "icon/icons", "branding", "stylesheet", "pixel/pixels",
    ),
    "writing": (
        "readme", "docs", "blog", "newsletter", "article/articles", "copywriting", "essay", "proofread",
        "headline", "tagline", "typo/typos", "grammar", "prose", "manuscript",
        "draft/drafts", "paragraph", "punctuation",
    ),
    "business": (
        "revenue", "invoice/invoices", "contract/contracts", "llc",
        "investor/investors", "funding", "valuation", "payroll", "tax/taxes", "legal", "lawyer", "attorney",
        "trademark", "license/licence/licensing", "subscription", "budget", "stripe", "sales", "partnership",
        "profit", "startup", "founder", "distributor", "supplier", "wholesale",
    ),
    "team": (
        "teammate/teammates", "coworker/coworkers", "colleague/colleagues", "hiring/hire", "recruiter",
        "contractor", "freelancer", "standup", "retrospective", "kickoff", "handoff/handoffs", "interview",
        "mentor",
    ),
    "incident": (
        "outage/outages", "incident/incidents", "downtime", "postmortem", "rollback", "regression",
        "crash/crashed/crashes", "hotfix", "pagerduty", "degraded", "corruption/corrupted", "deadlock", "oom",
        "timeout/timeouts",
    ),
    "personal": (
        "family", "birthday", "vacation", "anniversary", "kids", "daughter", "wife", "husband", "girlfriend",
        "boyfriend", "mom", "dad", "pregnant", "dentist", "therapist", "hobby",
    ),
}

# Per category: its phrases, each of two words or more; one is enough to tag an entry.
PHRASES: dict[str, tuple[str, ...]] = {
    "code": ("pull request", "unit test", "test suite", "code review", "merge conflict", "stack trace",
             "source code", "type check", "feature flag", "git push", "main branch"),
    "infrastructure": ("load balancer", "health check", "reverse proxy", "cloud run", "app platform", "fly io",
                       "instance role", "data center", "disk space", "docker container", "web hosting",
                       "fly machine"),
    "data": ("data model", "foreign key", "primary key", "full text search", "data pipeline", "write ahead log",
             "data warehouse"),
    "security": ("api key", "access key", "private key", "public key", "access token", "bearer token",
                 "least privilege", "threat model", "security review", "prompt injection", "zero day", "two factor"),
    "ai": ("language model", "system prompt", "ai agent", "context window", "tool use", "structured output",
           "machine learning", "neural network", "fine tune", "input tokens", "output tokens", "embedding model",
           "vector search", "retrieval augmented"),
    "product": ("user story", "feature request", "release notes", "open source", "public release", "product launch",
                "user feedback"),
    "design": ("design system", "color scheme", "dark mode", "light mode", "user interface", "landing page",
               "style guide", "visual design"),
    "writing": ("blog post", "press release", "em dash", "plain words", "first draft", "cover letter"),
    "business": ("business plan", "go to market", "terms of service", "privacy policy", "pricing page", "credit card",
                 "paid tier", "bank account", "paying customer", "customer support"),
    "team": ("team member", "on call", "code owner", "sounding board", "pair programming"),
    "incident": ("root cause", "post mortem", "went down", "data loss", "out of memory", "rolled back",
                 "service unavailable"),
    "personal": ("day off", "time off", "my family", "personal life"),
}

NAMES: tuple[str, ...] = tuple(RULES)

MONEY = re.compile(r"\$\s?\d")       # the dollar sign before a figure: one trigger of business


def _sequence(text: str) -> str:
    """Words as the index sees them: their terms, space separated, padded so a match is whole words."""
    return " " + " ".join(words.terms(text)) + " "


# Per category: each word trigger as the set of its forms' term sequences, and each phrase as one sequence.
_TRIGGERS: dict[str, tuple[frozenset[str], ...]] = {
    name: tuple(frozenset(_sequence(form) for form in trigger.split("/") if words.terms(form)) for trigger in triggers)
    for name, triggers in RULES.items()
}
_PHRASES: dict[str, tuple[str, ...]] = {name: tuple(_sequence(p) for p in PHRASES.get(name, ())) for name in NAMES}


def hits(text: str) -> dict[str, tuple[int, int]]:
    """For each category with any trigger in *text*: how many of its word triggers and how many of its phrases
    are there, tagged or not."""
    if not text:
        return {}
    padded = _sequence(text)
    money = MONEY.search(text) is not None
    out: dict[str, tuple[int, int]] = {}
    for name in NAMES:
        found = sum(1 for forms in _TRIGGERS[name] if any(form in padded for form in forms))
        if money and name == "business":
            found += 1
        phrases = sum(1 for phrase in _PHRASES[name] if phrase in padded)
        if found or phrases:
            out[name] = (found, phrases)
    return out


def tag(text: str) -> list[str]:
    """The categories of *text*: those with two different word triggers or a phrase, the most triggers first,
    then by name, three at most."""
    found = {name: n_words + n_phrases for name, (n_words, n_phrases) in hits(text).items()
             if n_words >= WORDS_NEEDED or n_phrases}
    return [name for name, _count in sorted(found.items(), key=lambda kv: (-kv[1], kv[0]))][:MAX_TAGS]


def unknown(names: Iterable[str]) -> list[str]:
    """The names in *names* that are not categories of this version."""
    return [n for n in names if n not in RULES]
