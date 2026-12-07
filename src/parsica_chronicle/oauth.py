"""OAuth 2.1 for the one caller that cannot carry a token: the ChatGPT connector.

A minimal authorization server inside the service, for one user. Nothing here replaces the
static tokens: every other caller keeps its door, and a rotation of the static tokens leaves
issued tokens untouched. The routes, all on the service's own host:

    GET  /.well-known/oauth-protected-resource        RFC 9728, public: who the authorization server is
    GET  /.well-known/oauth-protected-resource/mcp     the same, at the path-specific address for /mcp
    GET  /.well-known/oauth-authorization-server       RFC 8414, public: the endpoints below
    POST /oauth/register                              RFC 7591, public, rate limited: a client registers itself
    GET  /oauth/authorize                             the approval page
    POST /oauth/authorize                             the approval (the Chronicle token as the password) or the denial
    POST /oauth/token                                 authorization_code with PKCE S256; refresh_token with rotation
    POST /oauth/revoke                                RFC 7009: the grant behind a token is revoked

Issued tokens are random, kept as SHA-256 hashes only, with an expiry and a revoked mark, never
deleted. They open /mcp and /health and nothing else: app._authorized asks client_for_request
for them after the static tokens. An access token never expires: a grant
lasts until it is revoked, from the server's command line or by its client. A refresh token still comes with it
and still rotates, for a client that asks; a refresh closes the access tokens it replaces ten
minutes later. A code presented twice, or a refresh token presented after its rotation,
revokes its whole grant, as OAuth 2.1 asks. The approval page runs no script,
loads nothing, escapes every word a client registered, and compares the password with
compare_digest against the configured tokens; a wrong password counts toward a per-address
limit. Its policy lets the form post to this host and lets the browser follow the approval
to the registered callback's origin, and nowhere else: Chrome applies form-action to the
redirect that follows a form post, so a policy of 'self' alone records the approval and
then refuses to carry the code to the client. Nothing here logs
a code, a token or the password.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import html
import json
import logging
import re
import secrets
import threading
import time
from collections import deque
from datetime import timedelta
from typing import Any, Iterable, Mapping
from urllib.parse import parse_qs, urlencode, urlsplit

from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from starlette.routing import Route

from . import look
from .config import Config
from .store import Store, iso, parse_iso, utcnow, visible

log = logging.getLogger("parsica_chronicle.oauth")

SCOPE = "journal"                       # the one scope: the journal and the memories, as the tools give them
CODE_TTL = timedelta(minutes=10)
# An access token's expiry. It never
# comes; a grant ends when it is revoked. Written as a time so every expiry check reads it the same way.
NEVER = "9999-12-31T23:59:59.999999Z"
REFRESH_TTL = timedelta(days=90)        # rotated on every use; a reused one revokes its grant
REPLACED_GRACE = timedelta(minutes=10)  # what a refresh leaves the access tokens it replaces, for requests on their way
REGISTER_LIMIT = (10, 3600)             # registrations an address may make in an hour
PASSWORD_LIMIT = (5, 900)               # wrong passwords an address may give in fifteen minutes
AUTH_METHODS = ("none", "client_secret_post", "client_secret_basic")
MOST_REDIRECTS = 10
TOKEN_CHARS = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_")
TOKEN_LENGTH = 43                       # secrets.token_urlsafe(32)
NO_STORE = {"Cache-Control": "no-store", "Pragma": "no-cache"}

# The approval page: the style every page shares (look.py) with a form on it, and the shared policy but for what a
# form needs: posting to this host, and the browser following the approval's redirect to the registered
# callback's origin, which Chrome checks against form-action too. No script, nothing loaded from elsewhere, never
# framed.
CONSENT_CSS = look.STYLE
CONSENT_STYLE = look.STYLE_SRC
# A host that can stand in a policy: labels of letters, digits and hyphens, joined by dots; nothing else.
_HOST = re.compile(r"[a-z0-9](?:[a-z0-9-]*[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]*[a-z0-9])?)*")


def _csp(form_action: str) -> str:
    """The page's policy: no script, the shared style, fonts and pictures from this service alone, never framed,
    and *form_action* for where a form on it may go, 'none' for a page without one."""
    return look.policy(form_action)


def _page_headers(form_action: str) -> dict[str, str]:
    return {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer",
            "Content-Security-Policy": _csp(form_action)}


def redirect_origin(redirect_uri: str) -> str:
    """A registered redirect URI's origin as a policy source expression: https, the host, the port when it is not
    443, and nothing else. This is the one place a client's registration reaches a header, so the host is held
    to the plain shape above even though registration checked it; anything else is an OAuthError, and a port
    that is not a number a ValueError."""
    parts = urlsplit(redirect_uri)
    host = (parts.hostname or "").lower()
    if parts.scheme != "https" or parts.username is not None or parts.password is not None or not _HOST.fullmatch(host):
        raise OAuthError("invalid_redirect_uri", "a redirect URI's host must be a plain hostname, with no user name or password")
    port = parts.port
    return f"https://{host}" + (f":{port}" if port and port != 443 else "")


class OAuthError(Exception):
    """An error in the RFC's shape: error, description, and the HTTP status it goes out with."""

    def __init__(self, error: str, description: str, status: int = 400):
        super().__init__(description)
        self.error = error
        self.description = description
        self.status = status


# ---------------------------------------------------------------------- small pieces

def issuer(config: Config) -> str:
    return f"https://{config.host}"


def resource_id(config: Config) -> str:
    return f"https://{config.host}/mcp"


def challenge_header(config: Config) -> str:
    """What a 401 from /mcp carries, so a client finds the door (MCP authorization, RFC 9728). A service
    with no public hostname has no door to point at, and its challenge is the bare scheme."""
    if not config.host:
        return "Bearer"
    return f'Bearer resource_metadata="{issuer(config)}/.well-known/oauth-protected-resource"'


def token_hash(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _looks_like_token(value: str) -> bool:
    return len(value) == TOKEN_LENGTH and all(c in TOKEN_CHARS for c in value)


def _verifier_ok(verifier: str, challenge: str) -> bool:
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    expected = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return hmac.compare_digest(expected, challenge)


def _valid_challenge(value: str) -> bool:
    return 43 <= len(value) <= 128 and all(c in TOKEN_CHARS or c in ".~" for c in value)


def _valid_verifier(value: str) -> bool:
    return 43 <= len(value) <= 128 and all(c in TOKEN_CHARS or c in ".~" for c in value)


class RateLimit:
    """Events per address in a sliding window, in memory, for the one process the service is."""

    def __init__(self, most: int, window_seconds: float):
        self.most = most
        self.window = window_seconds
        self._lock = threading.Lock()
        self._hits: dict[str, deque[float]] = {}

    def _prune(self, key: str, now: float) -> deque[float]:
        hits = self._hits.setdefault(key, deque())
        while hits and hits[0] <= now - self.window:
            hits.popleft()
        return hits

    def blocked(self, key: str) -> bool:
        with self._lock:
            return len(self._prune(key, time.monotonic())) >= self.most

    def note(self, key: str) -> bool:
        """Record one event; True when the address is now at or past its limit."""
        with self._lock:
            hits = self._prune(key, time.monotonic())
            hits.append(time.monotonic())
            return len(hits) > self.most


def _address(request: Request) -> str:
    return request.client.host if request.client and request.client.host else "unknown"


async def _form(request: Request) -> dict[str, str]:
    """A form-encoded body, without the multipart dependency: the last value of each field."""
    raw = await request.body()
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        return {}
    return {k: v[-1] for k, v in parse_qs(text, keep_blank_values=True).items()}


# ---------------------------------------------------------------------- the store's side

def _redirect_uris_ok(values: Any) -> list[str]:
    if not isinstance(values, list) or not values or len(values) > MOST_REDIRECTS:
        raise OAuthError("invalid_redirect_uri", f"redirect_uris must list 1 to {MOST_REDIRECTS} https addresses")
    out: list[str] = []
    for value in values:
        if not isinstance(value, str) or len(value) > 2000:
            raise OAuthError("invalid_redirect_uri", "a redirect URI must be a string")
        parts = urlsplit(value)
        if parts.scheme != "https" or not parts.netloc or parts.fragment or value != value.strip():
            raise OAuthError("invalid_redirect_uri", "a redirect URI must be https, with a host and no fragment")
        try:
            redirect_origin(value)          # its origin will stand in the approval page's policy
        except ValueError:
            raise OAuthError("invalid_redirect_uri", "a redirect URI's port must be a number") from None
        out.append(value)
    return out


def register_client(store: Store, metadata: Mapping[str, Any]) -> dict[str, Any]:
    """RFC 7591: a client registers itself and gets an id, and a secret when its method needs one. Registration
    grants nothing: no token exists without the approval page."""
    redirect_uris = _redirect_uris_ok(metadata.get("redirect_uris"))
    method = metadata.get("token_endpoint_auth_method") or "none"
    if method not in AUTH_METHODS:
        raise OAuthError("invalid_client_metadata", f"token_endpoint_auth_method must be one of {', '.join(AUTH_METHODS)}")
    name = metadata.get("client_name")
    name = str(name).strip()[:200] if isinstance(name, str) and name.strip() else None
    scope = metadata.get("scope")
    if isinstance(scope, str) and scope.strip() and set(scope.split()) - {SCOPE}:
        raise OAuthError("invalid_client_metadata", f"the one scope is {SCOPE}")
    client_id = "c_" + secrets.token_urlsafe(18)
    secret = secrets.token_urlsafe(32) if method != "none" else None
    stamp = iso()
    with store.connect() as conn, store.transaction(conn):
        conn.execute(
            "INSERT INTO oauth_clients (id, name, redirect_uris, auth_method, secret_hash, created_at, last_seen)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            (client_id, name, json.dumps(redirect_uris), method, token_hash(secret) if secret else None, stamp, stamp),
        )
    log.info("oauth: client %s registered (%s, %s)", client_id, visible(name) if name else "unnamed", method)
    out: dict[str, Any] = {
        "client_id": client_id, "client_id_issued_at": int(utcnow().timestamp()),
        "redirect_uris": redirect_uris, "token_endpoint_auth_method": method,
        "grant_types": ["authorization_code", "refresh_token"], "response_types": ["code"], "scope": SCOPE,
    }
    if name:
        out["client_name"] = name
    if secret:
        out["client_secret"] = secret
        out["client_secret_expires_at"] = 0
    return out


def get_client(store: Store, client_id: str | None) -> dict[str, Any] | None:
    if not client_id or len(client_id) > 80:
        return None
    with store.connect() as conn:
        row = conn.execute("SELECT * FROM oauth_clients WHERE id = ?", (client_id,)).fetchone()
    if row is None:
        return None
    client = dict(row)
    client["redirect_uris"] = json.loads(client["redirect_uris"])
    return client


def _authenticate_client(store: Store, form: Mapping[str, str], request: Request) -> dict[str, Any]:
    """The client behind a token or revoke request: by id alone for a public client, by id and secret for a
    confidential one, the secret in the body (client_secret_post) or in a Basic header (client_secret_basic)."""
    client_id = form.get("client_id")
    secret = form.get("client_secret")
    header = request.headers.get("authorization", "")
    scheme, _, value = header.partition(" ")
    if scheme.lower() == "basic":
        try:
            decoded = base64.b64decode(value.strip(), validate=True).decode("utf-8")
        except ValueError:
            raise OAuthError("invalid_client", "the Basic credential could not be read", 401) from None
        basic_id, colon, basic_secret = decoded.partition(":")
        if colon:
            client_id, secret = basic_id, basic_secret
    client = get_client(store, client_id)
    if client is None:
        raise OAuthError("invalid_client", "unknown client", 401)
    if client["auth_method"] != "none":
        if not secret or not client["secret_hash"] or not hmac.compare_digest(token_hash(secret), client["secret_hash"]):
            raise OAuthError("invalid_client", "the client secret is wrong or missing", 401)
    return client


def issue_code(store: Store, client: Mapping[str, Any], redirect_uri: str, challenge: str, scope: str,
               resource: str) -> str:
    """One approval: a grant, and the code that stands for it for ten minutes."""
    code = secrets.token_urlsafe(32)
    grant_id = "g_" + secrets.token_hex(6)
    now = utcnow()
    with store.connect() as conn, store.transaction(conn):
        conn.execute("INSERT INTO oauth_grants (id, client_id, scope, resource, approved_at) VALUES (?, ?, ?, ?, ?)",
                     (grant_id, client["id"], scope, resource, iso(now)))
        conn.execute(
            "INSERT INTO oauth_tokens (hash, grant_id, kind, redirect_uri, challenge, expires_at, created_at)"
            " VALUES (?, ?, 'code', ?, ?, ?, ?)",
            (token_hash(code), grant_id, redirect_uri, challenge, iso(now + CODE_TTL), iso(now)),
        )
        conn.execute("UPDATE oauth_clients SET last_seen = ? WHERE id = ?", (iso(now), client["id"]))
    log.info("oauth: grant %s approved for client %s", grant_id, client["id"])
    return code


def _revoke(conn, grant_id: str, by: str) -> None:
    conn.execute("UPDATE oauth_grants SET revoked_at = coalesce(revoked_at, ?), revoked_by = coalesce(revoked_by, ?)"
                 " WHERE id = ?", (iso(), by, grant_id))


def _revoke_apart(store: Store, grant_id: str, by: str) -> None:
    """A revocation in a transaction of its own, for the paths that then raise: the store rolls back a
    transaction an exception leaves, and this mark must land whatever the caller is told."""
    with store.connect() as conn, store.transaction(conn):
        _revoke(conn, grant_id, by)


def _issue_pair(conn, grant_id: str, now) -> dict[str, Any]:
    """An access token that never expires, and a refresh token for a client that asks for one. The reply names no
    expiry (RFC 6749 leaves expires_in out for a token without one), so a client has no reason to refresh; one
    that refreshes anyway gets a new pair, as before."""
    access = secrets.token_urlsafe(32)
    refresh = secrets.token_urlsafe(32)
    conn.execute("INSERT INTO oauth_tokens (hash, grant_id, kind, expires_at, created_at) VALUES (?, ?, 'access', ?, ?)",
                 (token_hash(access), grant_id, NEVER, iso(now)))
    conn.execute("INSERT INTO oauth_tokens (hash, grant_id, kind, expires_at, created_at) VALUES (?, ?, 'refresh', ?, ?)",
                 (token_hash(refresh), grant_id, iso(now + REFRESH_TTL), iso(now)))
    return {"access_token": access, "token_type": "Bearer", "refresh_token": refresh, "scope": SCOPE}


def _close_replaced(conn, grant_id: str, now) -> None:
    """A refresh replaces its grant's access tokens: each one still open is marked replaced and closes
    REPLACED_GRACE later, so requests already on their way land. Without this, tokens that never expire would pile
    up, one more open key to the grant with every refresh."""
    until = iso(now + REPLACED_GRACE)
    conn.execute("UPDATE oauth_tokens SET expires_at = ?, replaced_at = ? WHERE grant_id = ? AND kind = 'access'"
                 " AND expires_at > ?", (until, iso(now), grant_id, until))


def exchange_code(store: Store, client: Mapping[str, Any], code: str, verifier: str, redirect_uri: str | None
                  ) -> dict[str, Any]:
    """The code and its PKCE verifier for an access token and a refresh token. A code presented twice revokes
    the grant it stands for."""
    if not code or not _looks_like_token(code) or not verifier or not _valid_verifier(verifier):
        raise OAuthError("invalid_grant", "the code or the verifier is not one this server issued")
    now = utcnow()
    with store.connect() as conn, store.transaction(conn):
        row = conn.execute("SELECT t.*, g.client_id, g.revoked_at FROM oauth_tokens t JOIN oauth_grants g ON g.id = t.grant_id"
                           " WHERE t.hash = ? AND t.kind = 'code'", (token_hash(code),)).fetchone()
        if row is None or row["client_id"] != client["id"]:
            raise OAuthError("invalid_grant", "unknown code")
        live = (row["used_at"] is None and row["revoked_at"] is None and (parse_iso(row["expires_at"]) or now) > now)
        if live and (redirect_uri is None or redirect_uri == row["redirect_uri"]) and _verifier_ok(verifier, row["challenge"]):
            conn.execute("UPDATE oauth_tokens SET used_at = ? WHERE hash = ?", (iso(now), row["hash"]))
            pair = _issue_pair(conn, row["grant_id"], now)
            log.info("oauth: tokens issued for grant %s (code)", row["grant_id"])
            return pair
    # Every refusal is decided outside the transaction above, which the store rolls back on an exception.
    if row["used_at"] is not None:
        _revoke_apart(store, row["grant_id"], "reuse")
        log.warning("oauth: code presented twice; grant %s revoked", row["grant_id"])
        raise OAuthError("invalid_grant", "the code was already used; its grant is revoked")
    if not live:
        raise OAuthError("invalid_grant", "the code has expired or its grant is revoked")
    if redirect_uri is not None and redirect_uri != row["redirect_uri"]:
        raise OAuthError("invalid_grant", "redirect_uri does not match the one the code was issued to")
    raise OAuthError("invalid_grant", "the code verifier does not match the challenge")


def refresh_tokens(store: Store, client: Mapping[str, Any], refresh: str) -> dict[str, Any]:
    """A refresh token for a new pair; the old refresh token is replaced, and presenting it again revokes the grant.
    The grant's earlier access tokens close REPLACED_GRACE later (_close_replaced)."""
    if not refresh or not _looks_like_token(refresh):
        raise OAuthError("invalid_grant", "the refresh token is not one this server issued")
    now = utcnow()
    with store.connect() as conn, store.transaction(conn):
        row = conn.execute("SELECT t.*, g.client_id, g.revoked_at FROM oauth_tokens t JOIN oauth_grants g ON g.id = t.grant_id"
                           " WHERE t.hash = ? AND t.kind = 'refresh'", (token_hash(refresh),)).fetchone()
        if row is None or row["client_id"] != client["id"]:
            raise OAuthError("invalid_grant", "unknown refresh token")
        if row["replaced_at"] is None and row["revoked_at"] is None and (parse_iso(row["expires_at"]) or now) > now:
            conn.execute("UPDATE oauth_tokens SET replaced_at = ? WHERE hash = ?", (iso(now), row["hash"]))
            _close_replaced(conn, row["grant_id"], now)
            pair = _issue_pair(conn, row["grant_id"], now)
            log.info("oauth: tokens issued for grant %s (refresh)", row["grant_id"])
            return pair
    if row["replaced_at"] is not None:
        _revoke_apart(store, row["grant_id"], "reuse")
        log.warning("oauth: rotated refresh token presented again; grant %s revoked", row["grant_id"])
        raise OAuthError("invalid_grant", "the refresh token was already used; its grant is revoked")
    raise OAuthError("invalid_grant", "the refresh token has expired or its grant is revoked")


def revoke_token(store: Store, client: Mapping[str, Any], token: str) -> None:
    """RFC 7009: whatever token this is, access or refresh, its grant is revoked. A token that is not the
    client's own, or not one at all, changes nothing, and the answer is the same."""
    if not token or not _looks_like_token(token):
        return
    with store.connect() as conn, store.transaction(conn):
        row = conn.execute("SELECT t.grant_id, g.client_id FROM oauth_tokens t JOIN oauth_grants g ON g.id = t.grant_id"
                           " WHERE t.hash = ? AND t.kind IN ('access', 'refresh')", (token_hash(token),)).fetchone()
        if row is not None and row["client_id"] == client["id"]:
            _revoke(conn, row["grant_id"], "client")
            log.info("oauth: grant %s revoked by its client", row["grant_id"])


def revoke_grant(store: Store, grant_id: str) -> bool:
    """From the server's command line: `python -m parsica_chronicle oauth revoke <grant>`."""
    with store.connect() as conn, store.transaction(conn):
        row = conn.execute("SELECT id FROM oauth_grants WHERE id = ?", (grant_id,)).fetchone()
        if row is None:
            return False
        _revoke(conn, grant_id, "operator")
    log.info("oauth: grant %s revoked from the command line", grant_id)
    return True


def client_for_token(store: Store, token: str) -> dict[str, Any] | None:
    """The client behind a live access token, or None. Each use is counted on the token, which is what
    `oauth list` shows as the use log."""
    if not _looks_like_token(token):
        return None
    now = utcnow()
    with store.connect() as conn, store.transaction(conn):
        row = conn.execute(
            "SELECT t.hash, t.expires_at, g.revoked_at, c.* FROM oauth_tokens t"
            " JOIN oauth_grants g ON g.id = t.grant_id JOIN oauth_clients c ON c.id = g.client_id"
            " WHERE t.hash = ? AND t.kind = 'access'", (token_hash(token),)).fetchone()
        if row is None or row["revoked_at"] is not None or (parse_iso(row["expires_at"]) or now) <= now:
            return None
        conn.execute("UPDATE oauth_tokens SET last_used_at = ?, uses = uses + 1 WHERE hash = ?", (iso(now), row["hash"]))
    client = {k: row[k] for k in row.keys() if k not in ("hash", "expires_at", "revoked_at")}
    client["redirect_uris"] = json.loads(client["redirect_uris"])
    return client


def client_for_request(store: Store, request: Request) -> dict[str, Any] | None:
    """The OAuth client behind a request's Bearer header, when the header holds a live issued token."""
    header = request.headers.get("authorization", "")
    scheme, _, value = header.partition(" ")
    if scheme.lower() != "bearer":
        return None
    return client_for_token(store, value.strip())


def grants(store: Store) -> list[dict[str, Any]]:
    """Every grant with its client, its live tokens and its use, newest first: `oauth list`, and /health's counts."""
    with store.connect() as conn:
        rows = conn.execute(
            "SELECT g.*, c.name AS client_name,"
            " (SELECT count(*) FROM oauth_tokens t WHERE t.grant_id = g.id AND t.kind = 'access' AND t.expires_at > ?) AS live_access,"
            " (SELECT count(*) FROM oauth_tokens t WHERE t.grant_id = g.id AND t.kind = 'refresh' AND t.replaced_at IS NULL"
            "  AND t.expires_at > ?) AS live_refresh,"
            " (SELECT max(last_used_at) FROM oauth_tokens t WHERE t.grant_id = g.id) AS last_used_at,"
            " (SELECT coalesce(sum(uses), 0) FROM oauth_tokens t WHERE t.grant_id = g.id) AS uses"
            " FROM oauth_grants g JOIN oauth_clients c ON c.id = g.client_id ORDER BY g.approved_at DESC",
            (iso(), iso()),
        ).fetchall()
    return [dict(r) for r in rows]


def clients(store: Store) -> list[dict[str, Any]]:
    with store.connect() as conn:
        rows = conn.execute("SELECT id, name, redirect_uris, auth_method, created_at, last_seen FROM oauth_clients"
                            " ORDER BY created_at DESC").fetchall()
    out = []
    for row in rows:
        client = dict(row)
        client["redirect_uris"] = json.loads(client["redirect_uris"])
        out.append(client)
    return out


def counts(store: Store) -> dict[str, int]:
    with store.connect() as conn:
        n_clients = conn.execute("SELECT count(*) FROM oauth_clients").fetchone()[0]
        active = conn.execute("SELECT count(*) FROM oauth_grants WHERE revoked_at IS NULL").fetchone()[0]
        revoked = conn.execute("SELECT count(*) FROM oauth_grants WHERE revoked_at IS NOT NULL").fetchone()[0]
    return {"clients": n_clients, "grants_active": active, "grants_revoked": revoked}


# ---------------------------------------------------------------------- the approval page

def _page(title: str, body: str, status: int = 200, form_action: str = "'none'") -> HTMLResponse:
    esc = html.escape
    out = [*look.head(title), "<body>", '<div class="wrap">', look.brand_only(), "<header>",
           '<p class="eyebrow">Connect</p>', f"<h1>{esc(title)}</h1>", "</header>", "<main>",
           f'<div class="consent">{body}</div>', "</main>", look.footer(read_only=False), "</div>", "</body>", "</html>"]
    return HTMLResponse("\n".join(out), status_code=status, headers=_page_headers(form_action))


def _consent_page(client: Mapping[str, Any], params: Mapping[str, str], warning: str | None = None,
                  status: int = 200) -> HTMLResponse:
    esc = html.escape
    host = urlsplit(params["redirect_uri"]).netloc
    hidden = "".join(f'<input type="hidden" name="{esc(k)}" value="{esc(v)}">' for k, v in params.items() if v)
    body = [f'<p class="who">{esc(client.get("name") or "An unnamed client")}</p>',
            f"<p>asks to use Chronicle as you: the journal and the memories, through the tools. It will be sent "
            f"back to <strong>{esc(host)}</strong> with your answer.</p>"]
    if warning:
        body.append(f'<p class="warn">{esc(warning)}</p>')
    body.append('<form method="post" action="/oauth/authorize">' + hidden
                + '<label for="password">The Chronicle token</label>'
                + '<input id="password" type="password" name="password" autocomplete="current-password" required>'
                + '<div class="row"><button type="submit" name="decision" value="deny">Deny</button>'
                + '<button type="submit" name="decision" value="approve" class="allow">Allow</button></div></form>')
    return _page("Chronicle: allow access?", "".join(body), status,
                 form_action="'self' " + redirect_origin(params["redirect_uri"]))


def _redirect_with(redirect_uri: str, fields: Mapping[str, str]) -> Response:
    joiner = "&" if "?" in redirect_uri else "?"
    return RedirectResponse(redirect_uri + joiner + urlencode(fields), status_code=302, headers=NO_STORE)


def _authorize_params(config: Config, store: Store, raw: Mapping[str, str]) -> tuple[dict[str, Any], dict[str, str]]:
    """The client and the checked parameters of an authorization request. A bad client or redirect URI is an
    OAuthError with status 400, answered on the page; any other fault is an OAuthError the caller sends back
    to the redirect URI."""
    client = get_client(store, raw.get("client_id"))
    if client is None:
        raise OAuthError("invalid_request", "unknown client_id", 400)
    redirect_uri = raw.get("redirect_uri")
    if not redirect_uri:
        if len(client["redirect_uris"]) != 1:
            raise OAuthError("invalid_request", "redirect_uri is required for this client", 400)
        redirect_uri = client["redirect_uris"][0]
    if redirect_uri not in client["redirect_uris"]:
        raise OAuthError("invalid_request", "redirect_uri is not one this client registered", 400)
    params = {"client_id": client["id"], "redirect_uri": redirect_uri, "response_type": raw.get("response_type", ""),
              "code_challenge": raw.get("code_challenge", ""), "code_challenge_method": raw.get("code_challenge_method", ""),
              "state": raw.get("state", "")[:512], "scope": raw.get("scope", "").strip(), "resource": raw.get("resource", "")}
    if params["response_type"] != "code":
        raise OAuthError("unsupported_response_type", "response_type must be code", 302)
    if params["code_challenge_method"] != "S256":
        raise OAuthError("invalid_request", "code_challenge_method must be S256", 302)
    if not _valid_challenge(params["code_challenge"]):
        raise OAuthError("invalid_request", "code_challenge is missing or malformed", 302)
    if params["scope"] and set(params["scope"].split()) - {SCOPE}:
        raise OAuthError("invalid_scope", f"the one scope is {SCOPE}", 302)
    if params["resource"] and params["resource"] != resource_id(config):
        raise OAuthError("invalid_target", f"resource must be {resource_id(config)}", 302)
    return client, params


def _error_json(exc: OAuthError) -> JSONResponse:
    return JSONResponse({"error": exc.error, "error_description": exc.description}, status_code=exc.status,
                        headers=NO_STORE)


# ---------------------------------------------------------------------- the routes

def routes(config: Config, store: Store, token_ok) -> list[Route]:
    """The OAuth routes for the app. *token_ok* is the app's check of the static tokens, which the approval page
    uses as its password check. The door needs the service's public hostname (CHRONICLE_HOST): every address in
    its discovery documents is built from it, so without one there are no routes and the door stays shut."""
    if not config.host:
        return []
    registrations = RateLimit(*REGISTER_LIMIT)
    passwords = RateLimit(*PASSWORD_LIMIT)

    async def protected_resource(request: Request) -> Response:
        return JSONResponse({"resource": resource_id(config), "authorization_servers": [issuer(config)],
                             "scopes_supported": [SCOPE], "bearer_methods_supported": ["header"]})

    async def server_metadata(request: Request) -> Response:
        base = issuer(config)
        return JSONResponse({
            "issuer": base,
            "authorization_endpoint": f"{base}/oauth/authorize",
            "token_endpoint": f"{base}/oauth/token",
            "registration_endpoint": f"{base}/oauth/register",
            "revocation_endpoint": f"{base}/oauth/revoke",
            "response_types_supported": ["code"],
            "grant_types_supported": ["authorization_code", "refresh_token"],
            "code_challenge_methods_supported": ["S256"],
            "token_endpoint_auth_methods_supported": list(AUTH_METHODS),
            "revocation_endpoint_auth_methods_supported": list(AUTH_METHODS),
            "scopes_supported": [SCOPE],
        })

    async def register(request: Request) -> Response:
        if registrations.note(_address(request)):
            return JSONResponse({"error": "too_many_requests", "error_description": "try again later"}, status_code=429)
        raw = await request.body()
        try:
            metadata = json.loads(raw.decode("utf-8")) if raw else None
        except (UnicodeDecodeError, ValueError):
            metadata = None
        if not isinstance(metadata, dict):
            return _error_json(OAuthError("invalid_client_metadata", "the body must be a JSON object"))
        try:
            out = await run_in_threadpool(register_client, store, metadata)
        except OAuthError as exc:
            return _error_json(exc)
        return JSONResponse(out, status_code=201, headers=NO_STORE)

    async def authorize_get(request: Request) -> Response:
        try:
            client, params = await run_in_threadpool(_authorize_params, config, store, dict(request.query_params))
        except OAuthError as exc:
            if exc.status == 302:
                return _redirect_with(request.query_params.get("redirect_uri", ""),
                                      _error_fields(exc, request.query_params.get("state")))
            return _page("Chronicle: this request cannot be used", f"<p>{html.escape(exc.description)}</p>", 400)
        return _consent_page(client, params)

    async def authorize_post(request: Request) -> Response:
        form = await _form(request)
        try:
            client, params = await run_in_threadpool(_authorize_params, config, store, form)
        except OAuthError as exc:
            if exc.status == 302:
                return _redirect_with(form.get("redirect_uri", ""), _error_fields(exc, form.get("state")))
            return _page("Chronicle: this request cannot be used", f"<p>{html.escape(exc.description)}</p>", 400)
        if form.get("decision") != "approve":
            log.info("oauth: client %s denied on the page", client["id"])
            return _redirect_with(params["redirect_uri"], _error_fields(OAuthError("access_denied", "denied"), params["state"]))
        address = _address(request)
        if passwords.blocked(address):
            log.warning("oauth: client %s: the approval page is rate limited for an address", client["id"])
            return _consent_page(client, params, "Too many wrong passwords; try again in a few minutes.", 429)
        if not token_ok(form.get("password")):
            passwords.note(address)
            log.info("oauth: client %s: wrong password on the approval page", client["id"])
            return _consent_page(client, params, "That is not the token.", 403)
        code = await run_in_threadpool(issue_code, store, client, params["redirect_uri"], params["code_challenge"],
                                       params["scope"] or SCOPE, resource_id(config))
        fields = {"code": code}
        if params["state"]:
            fields["state"] = params["state"]
        return _redirect_with(params["redirect_uri"], fields)

    async def token(request: Request) -> Response:
        form = await _form(request)
        try:
            client = await run_in_threadpool(_authenticate_client, store, form, request)
            grant_type = form.get("grant_type")
            if grant_type == "authorization_code":
                out = await run_in_threadpool(exchange_code, store, client, form.get("code", ""),
                                              form.get("code_verifier", ""), form.get("redirect_uri"))
            elif grant_type == "refresh_token":
                out = await run_in_threadpool(refresh_tokens, store, client, form.get("refresh_token", ""))
            else:
                raise OAuthError("unsupported_grant_type", "grant_type must be authorization_code or refresh_token")
        except OAuthError as exc:
            return _error_json(exc)
        return JSONResponse(out, headers=NO_STORE)

    async def revoke(request: Request) -> Response:
        form = await _form(request)
        try:
            client = await run_in_threadpool(_authenticate_client, store, form, request)
        except OAuthError as exc:
            return _error_json(exc)
        await run_in_threadpool(revoke_token, store, client, form.get("token", ""))
        return Response(status_code=200, headers=NO_STORE)

    return [
        Route("/.well-known/oauth-protected-resource", protected_resource, methods=["GET"]),
        Route("/.well-known/oauth-protected-resource/mcp", protected_resource, methods=["GET"]),
        Route("/.well-known/oauth-authorization-server", server_metadata, methods=["GET"]),
        Route("/oauth/register", register, methods=["POST"]),
        Route("/oauth/authorize", authorize_get, methods=["GET"]),
        Route("/oauth/authorize", authorize_post, methods=["POST"]),
        Route("/oauth/token", token, methods=["POST"]),
        Route("/oauth/revoke", revoke, methods=["POST"]),
    ]


def _error_fields(exc: OAuthError, state: str | None) -> dict[str, str]:
    fields = {"error": exc.error, "error_description": exc.description}
    if state:
        fields["state"] = state[:512]
    return fields

