"""The OAuth door for the ChatGPT connector, end to end on a temporary store with the test client.

Discovery, registration, the approval page and its password gate, the authorization code with PKCE, the token
endpoint with rotation and reuse detection, access tokens that never expire, revocation by the client
and from the command line, what an issued token opens and what it does not, the static tokens untouched, schema 7,
nothing secret in any log, and every open grant ended when a static token is gone, when it went its days with no
call, and when a copy of the store is put back. No network.
"""

import base64
import hashlib
import html
import io
import json
import re
import secrets
import sqlite3
import time
import unittest
from contextlib import closing, redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
from unittest import mock
from urllib.parse import parse_qs, urlsplit

from starlette.testclient import TestClient

from parsica_chronicle import backup, oauth
from parsica_chronicle.__main__ import main as cli
from parsica_chronicle.app import create_app
from parsica_chronicle.config import ConfigError
from parsica_chronicle.mcp_http import surface_from_client
from parsica_chronicle.store import SCHEMA_VERSION, Store, iso, parse_iso, utcnow, visible

from helpers import TOKEN, make_config, rewind

REDIRECT = "https://chatgpt.com/connector_platform_oauth_redirect"
OTHER_REDIRECT = "https://example.com/callback?app=1"


def pkce() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).rstrip(b"=").decode()
    return verifier, challenge


class OAuthCase(unittest.TestCase):
    def setUp(self):
        self.config = make_config()
        self.store = Store(self.config.db_path)
        self.app = create_app(self.config, self.store)
        self.client = TestClient(self.app, follow_redirects=False)

    # ---------------------------------------------------------------- helpers

    def register(self, name="ChatGPT", method="none", redirects=(REDIRECT,), **extra):
        body = {"client_name": name, "redirect_uris": list(redirects), "token_endpoint_auth_method": method, **extra}
        response = self.client.post("/oauth/register", json=body)
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()

    def authorize(self, reg, *, password=TOKEN, decision="approve", state="xyz", redirect=REDIRECT, **changes):
        verifier, challenge = pkce()
        params = {"response_type": "code", "client_id": reg["client_id"], "redirect_uri": redirect,
                  "code_challenge": challenge, "code_challenge_method": "S256", "state": state, "scope": "journal"}
        params.update(changes)
        params = {k: v for k, v in params.items() if v is not None}
        page = self.client.get("/oauth/authorize", params=params)
        if page.status_code != 200:
            return page, verifier
        response = self.client.post("/oauth/authorize", data={**params, "password": password, "decision": decision})
        return response, verifier

    def code_of(self, response) -> dict[str, str]:
        self.assertEqual(response.status_code, 302, response.text)
        return {k: v[0] for k, v in parse_qs(urlsplit(response.headers["location"]).query).items()}

    def onward(self, response, redirect=REDIRECT) -> dict[str, str]:
        """What the page after a good token sends on with Continue, for a connector whose last key ended: the
        fields added to *redirect*, its registered callback, and any query of the callback's own."""
        self.assertEqual(response.status_code, 200, response.text)
        link = re.search(r'<a class="go" href="([^"]+)">Continue</a>', response.text)
        self.assertIsNotNone(link, response.text)
        onward = html.unescape(link.group(1))
        self.assertTrue(onward.startswith(redirect + ("&" if "?" in redirect else "?")), onward)
        return {k: v[0] for k, v in parse_qs(urlsplit(onward).query).items()}

    def exchange(self, reg, code, verifier, *, redirect=REDIRECT, secret=None, basic=False):
        data = {"grant_type": "authorization_code", "code": code, "code_verifier": verifier,
                "client_id": reg["client_id"]}
        if redirect is not None:
            data["redirect_uri"] = redirect
        headers = {}
        if secret and basic:
            headers["Authorization"] = "Basic " + base64.b64encode(f"{reg['client_id']}:{secret}".encode()).decode()
        elif secret:
            data["client_secret"] = secret
        return self.client.post("/oauth/token", data=data, headers=headers)

    def flow(self, **register_args):
        reg = self.register(**register_args)
        response, verifier = self.authorize(reg)
        fields = self.code_of(response)
        self.assertEqual(fields["state"], "xyz")
        tokens = self.exchange(reg, fields["code"], verifier)
        self.assertEqual(tokens.status_code, 200, tokens.text)
        return reg, fields, verifier, tokens.json()

    def mcp(self, token, method="ping", params=None, msg_id=1):
        body = {"jsonrpc": "2.0", "id": msg_id, "method": method}
        if params is not None:
            body["params"] = params
        return self.client.post("/mcp", json=body, headers={"Authorization": f"Bearer {token}"})

    def expire(self, token: str, at=None):
        """Set a token's expiry: a second ago unless *at* says when."""
        with self.store.connect() as conn:
            conn.execute("UPDATE oauth_tokens SET expires_at = ? WHERE hash = ?",
                         (iso(at or utcnow() - timedelta(seconds=1)), oauth.token_hash(token)))

    def row(self, token: str):
        with self.store.connect() as conn:
            return dict(conn.execute("SELECT * FROM oauth_tokens WHERE hash = ?", (oauth.token_hash(token),)).fetchone())

    def refresh(self, reg, refresh_token: str):
        return self.client.post("/oauth/token", data={"grant_type": "refresh_token", "refresh_token": refresh_token,
                                                      "client_id": reg["client_id"]})


class DiscoveryTests(OAuthCase):
    def test_the_two_documents_are_public_and_name_the_endpoints(self):
        for path in ("/.well-known/oauth-protected-resource", "/.well-known/oauth-protected-resource/mcp"):
            response = self.client.get(path)
            self.assertEqual(response.status_code, 200, path)
            self.assertEqual(response.json(), {
                "resource": "https://chronicle.example.com/mcp",
                "authorization_servers": ["https://chronicle.example.com"],
                "scopes_supported": ["journal"], "bearer_methods_supported": ["header"]})
        doc = self.client.get("/.well-known/oauth-authorization-server").json()
        self.assertEqual(doc["issuer"], "https://chronicle.example.com")
        self.assertEqual(doc["authorization_endpoint"], "https://chronicle.example.com/oauth/authorize")
        self.assertEqual(doc["token_endpoint"], "https://chronicle.example.com/oauth/token")
        self.assertEqual(doc["registration_endpoint"], "https://chronicle.example.com/oauth/register")
        self.assertEqual(doc["revocation_endpoint"], "https://chronicle.example.com/oauth/revoke")
        self.assertEqual(doc["response_types_supported"], ["code"])
        self.assertEqual(doc["grant_types_supported"], ["authorization_code", "refresh_token"])
        self.assertEqual(doc["code_challenge_methods_supported"], ["S256"])
        self.assertEqual(doc["token_endpoint_auth_methods_supported"], ["none", "client_secret_post", "client_secret_basic"])
        self.assertEqual(doc["scopes_supported"], ["journal"])
        self.assertEqual(self.client.get("/.well-known/openid-configuration").status_code, 404)

    def test_the_401_on_the_bearer_door_names_the_document_and_nowhere_else_does(self):
        response = self.client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "ping"})
        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.headers["www-authenticate"],
                         'Bearer resource_metadata="https://chronicle.example.com/.well-known/oauth-protected-resource"')
        self.assertEqual(response.content, b"")
        self.assertEqual(self.client.get("/health").headers["www-authenticate"][:6], "Bearer")
        self.assertTrue(self.client.get("/journal.md").headers["www-authenticate"].startswith("Basic"))
        wrong = self.client.post("/t/not-the-token/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "ping"})
        self.assertEqual(wrong.status_code, 401)
        self.assertNotIn("www-authenticate", {k.lower() for k in wrong.headers})
        hook = self.client.post("/hooks/turn", json={"session_id": "x", "hook_event_name": "Stop"})
        self.assertEqual(hook.status_code, 401)
        self.assertNotIn("www-authenticate", {k.lower() for k in hook.headers})

    def test_the_hostname_comes_from_the_configuration(self):
        app = create_app(make_config(CHRONICLE_HOST="memory.example.net"))
        doc = TestClient(app).get("/.well-known/oauth-authorization-server").json()
        self.assertEqual(doc["issuer"], "https://memory.example.net")
        self.assertEqual(doc["token_endpoint"], "https://memory.example.net/oauth/token")


class RegistrationTests(OAuthCase):
    def test_a_public_client_registers_and_gets_an_id_and_no_secret(self):
        reg = self.register()
        self.assertTrue(reg["client_id"].startswith("c_"))
        self.assertEqual(len(reg["client_id"]), 26)
        self.assertNotIn("client_secret", reg)
        self.assertEqual(reg["redirect_uris"], [REDIRECT])
        self.assertEqual(reg["token_endpoint_auth_method"], "none")
        self.assertEqual(reg["grant_types"], ["authorization_code", "refresh_token"])
        self.assertEqual(reg["scope"], "journal")
        self.assertEqual(reg["client_name"], "ChatGPT")
        self.assertEqual(oauth.get_client(self.store, reg["client_id"])["redirect_uris"], [REDIRECT])

    def test_a_confidential_client_gets_a_secret_once_and_the_store_keeps_its_hash(self):
        reg = self.register(method="client_secret_post")
        secret = reg["client_secret"]
        self.assertEqual(len(secret), 43)
        self.assertEqual(reg["client_secret_expires_at"], 0)
        with self.store.connect() as conn:
            row = conn.execute("SELECT secret_hash FROM oauth_clients WHERE id = ?", (reg["client_id"],)).fetchone()
        self.assertEqual(row["secret_hash"], oauth.token_hash(secret))
        self.assertNotIn(secret, row["secret_hash"])

    def test_registration_refuses_what_it_must(self):
        bad = [
            ({"redirect_uris": ["http://chatgpt.com/cb"]}, "invalid_redirect_uri"),
            ({"redirect_uris": ["https://chatgpt.com/cb#frag"]}, "invalid_redirect_uri"),
            ({"redirect_uris": []}, "invalid_redirect_uri"),
            ({"redirect_uris": "https://chatgpt.com/cb"}, "invalid_redirect_uri"),
            ({"redirect_uris": [f"https://x.example/{i}" for i in range(11)]}, "invalid_redirect_uri"),
            ({"redirect_uris": ["https://user:pw@chatgpt.com/cb"]}, "invalid_redirect_uri"),
            ({"redirect_uris": ["https://chat gpt.com/cb"]}, "invalid_redirect_uri"),
            ({"redirect_uris": ["https://chatgpt.com:abc/cb"]}, "invalid_redirect_uri"),
            ({"redirect_uris": ["https://[::1]/cb"]}, "invalid_redirect_uri"),
            ({"redirect_uris": ["https://chatgpt.com;/cb"]}, "invalid_redirect_uri"),
            ({"redirect_uris": [REDIRECT], "token_endpoint_auth_method": "private_key_jwt"}, "invalid_client_metadata"),
            ({"redirect_uris": [REDIRECT], "scope": "journal admin"}, "invalid_client_metadata"),
        ]
        for i, (body, error) in enumerate(bad):
            if i and i % 8 == 0:
                self.setUp()        # a refused attempt counts toward the ten-an-hour limit: a fresh service every eight
            with self.subTest(body=body):
                response = self.client.post("/oauth/register", json=body)
                self.assertEqual(response.status_code, 400)
                self.assertEqual(response.json()["error"], error)
        self.setUp()
        response = self.client.post("/oauth/register", content=b"not json", headers={"Content-Type": "application/json"})
        self.assertEqual((response.status_code, response.json()["error"]), (400, "invalid_client_metadata"))
        self.assertEqual(oauth.clients(self.store), [])

    def test_registration_is_rate_limited_per_address(self):
        for _ in range(10):
            self.register()
        response = self.client.post("/oauth/register", json={"redirect_uris": [REDIRECT]})
        self.assertEqual(response.status_code, 429)
        self.assertEqual(len(oauth.clients(self.store)), 10)


class ApprovalPageTests(OAuthCase):
    def test_the_page_shows_the_client_escaped_and_runs_nothing(self):
        reg = self.register(name="<b>Evil</b> & Co")
        _verifier, challenge = pkce()
        page = self.client.get("/oauth/authorize", params={
            "response_type": "code", "client_id": reg["client_id"], "redirect_uri": REDIRECT,
            "code_challenge": challenge, "code_challenge_method": "S256", "state": "s"})
        self.assertEqual(page.status_code, 200)
        self.assertIn("&lt;b&gt;Evil&lt;/b&gt; &amp; Co", page.text)
        self.assertNotIn("<b>Evil</b>", page.text)
        self.assertIn("chatgpt.com", page.text)
        self.assertIn('type="password"', page.text)
        self.assertNotIn("<script", page.text)
        self.assertEqual(page.headers["cache-control"], "no-store")
        self.assertIn("form-action 'self' https://chatgpt.com;", page.headers["content-security-policy"])
        self.assertIn("frame-ancestors 'none'", page.headers["content-security-policy"])
        self.assertIn("default-src 'none'", page.headers["content-security-policy"])
        self.assertNotIn(TOKEN, page.text)

    def test_the_policy_names_the_registered_callback_origin_and_nothing_else(self):
        # Chrome applies form-action to the redirect that follows a form post, so the page's policy must name the
        # origin the approval is carried to: the registered redirect's, derived from host and port alone.
        self.assertEqual(oauth.redirect_origin(REDIRECT), "https://chatgpt.com")
        self.assertEqual(oauth.redirect_origin(OTHER_REDIRECT), "https://example.com")
        self.assertEqual(oauth.redirect_origin("https://cb.example:8443/x?y=1"), "https://cb.example:8443")
        self.assertEqual(oauth.redirect_origin("https://CB.Example:443/x"), "https://cb.example")
        for bad in ("https://user:pw@chatgpt.com/cb", "https://[::1]/cb", "http://chatgpt.com/cb", "https:///cb"):
            with self.assertRaises(oauth.OAuthError):
                oauth.redirect_origin(bad)
        with self.assertRaises(ValueError):
            oauth.redirect_origin("https://chatgpt.com:abc/cb")

        def policy_of(reg, redirect, **changes):
            _verifier, challenge = pkce()
            params = {"response_type": "code", "client_id": reg["client_id"], "redirect_uri": redirect,
                      "code_challenge": challenge, "code_challenge_method": "S256", "state": "s", **changes}
            response = self.client.get("/oauth/authorize", params=params)
            return response, response.headers["content-security-policy"]

        reg = self.register(redirects=(OTHER_REDIRECT, "https://cb.example:8443/x"))
        page, policy = policy_of(reg, OTHER_REDIRECT)
        self.assertEqual(page.status_code, 200)
        self.assertIn("form-action 'self' https://example.com;", policy)
        self.assertNotIn("chatgpt", policy)
        self.assertNotIn("?", policy)
        self.assertIn("default-src 'none'", policy)
        self.assertIn("frame-ancestors 'none'", policy)
        _page, policy = policy_of(reg, "https://cb.example:8443/x")
        self.assertIn("form-action 'self' https://cb.example:8443;", policy)
        # The page without a form (a bad client) lets no form go anywhere.
        refused, policy = policy_of(reg, "https://evil.example/steal")
        self.assertEqual(refused.status_code, 400)
        self.assertIn("form-action 'none';", policy)
        # The page shown again after a wrong password carries the same allowance, so the next try can still land.
        wrong, _ = self.authorize(reg, password="not-it", redirect=OTHER_REDIRECT)
        self.assertEqual(wrong.status_code, 403)
        self.assertIn("form-action 'self' https://example.com;", wrong.headers["content-security-policy"])
        # And the approval itself still goes to the registered address as a 302, a GET for the browser.
        approved, _ = self.authorize(reg, redirect=OTHER_REDIRECT)
        self.assertEqual(approved.status_code, 302)
        self.assertTrue(approved.headers["location"].startswith(OTHER_REDIRECT + "&code="))

    def test_a_bad_client_or_redirect_is_answered_on_the_page_not_by_a_redirect(self):
        reg = self.register()
        _verifier, challenge = pkce()
        base = {"response_type": "code", "code_challenge": challenge, "code_challenge_method": "S256", "state": "s"}
        unknown = self.client.get("/oauth/authorize", params={**base, "client_id": "c_nobody", "redirect_uri": REDIRECT})
        self.assertEqual(unknown.status_code, 400)
        self.assertIn("unknown client_id", unknown.text)
        elsewhere = self.client.get("/oauth/authorize", params={**base, "client_id": reg["client_id"],
                                                                 "redirect_uri": "https://evil.example/steal"})
        self.assertEqual(elsewhere.status_code, 400)
        self.assertNotIn("location", {k.lower() for k in elsewhere.headers})
        self.assertIn("not one this client registered", elsewhere.text)

    def test_other_faults_go_back_to_the_registered_redirect_with_the_state(self):
        reg = self.register()
        cases = [
            ({"code_challenge_method": "plain"}, "invalid_request"),
            ({"code_challenge": "short"}, "invalid_request"),
            ({"code_challenge": None}, "invalid_request"),
            ({"response_type": "token"}, "unsupported_response_type"),
            ({"scope": "journal admin"}, "invalid_scope"),
            ({"resource": "https://elsewhere.example/mcp"}, "invalid_target"),
        ]
        for changes, error in cases:
            with self.subTest(changes=changes):
                response, _ = self.authorize(reg, **changes)
                fields = self.code_of(response)
                self.assertEqual(fields["error"], error)
                self.assertEqual(fields["state"], "xyz")
                self.assertNotIn("code", fields)
                self.assertTrue(response.headers["location"].startswith(REDIRECT + "?"))
        self.assertEqual(oauth.grants(self.store), [])

    def test_deny_sends_access_denied_and_issues_nothing(self):
        reg = self.register()
        response, _ = self.authorize(reg, decision="deny", password="")
        self.assertEqual(self.code_of(response), {"error": "access_denied", "error_description": "denied", "state": "xyz"})
        self.assertEqual(oauth.grants(self.store), [])

    def test_a_wrong_password_issues_nothing_and_five_of_them_lock_the_page_for_a_while(self):
        reg = self.register()
        for _ in range(5):
            response, _ = self.authorize(reg, password="not-the-token-at-all")
            self.assertEqual(response.status_code, 403)
            self.assertIn("That is not the token.", response.text)
            self.assertNotIn("location", {k.lower() for k in response.headers})
        self.assertEqual(oauth.grants(self.store), [])
        locked, _ = self.authorize(reg)             # the right password, but the address is at its limit
        self.assertEqual(locked.status_code, 429)
        self.assertIn("Too many wrong passwords", locked.text)
        self.assertEqual(oauth.grants(self.store), [])

    def test_the_state_is_optional_and_a_registered_single_redirect_may_be_left_out(self):
        reg = self.register()
        response, verifier = self.authorize(reg, state=None, redirect=None)
        fields = self.code_of(response)
        self.assertNotIn("state", fields)
        self.assertTrue(response.headers["location"].startswith(REDIRECT + "?code="))
        tokens = self.exchange(reg, fields["code"], verifier, redirect=None)
        self.assertEqual(tokens.status_code, 200, tokens.text)

    def test_a_redirect_with_a_query_keeps_it(self):
        reg = self.register(redirects=(OTHER_REDIRECT,))
        response, _ = self.authorize(reg, redirect=OTHER_REDIRECT)
        self.assertTrue(response.headers["location"].startswith(OTHER_REDIRECT + "&code="))


class TokenTests(OAuthCase):
    def test_the_code_flow_issues_tokens_that_open_mcp_and_health_with_the_chatgpt_surface(self):
        reg, fields, verifier, tokens = self.flow()
        self.assertEqual(tokens["token_type"], "Bearer")
        self.assertNotIn("expires_in", tokens)                                   # it never expires
        self.assertEqual(self.row(tokens["access_token"])["expires_at"], oauth.NEVER)
        self.assertEqual(tokens["scope"], "journal")
        self.assertEqual(len(tokens["access_token"]), 43)
        self.assertEqual(len(tokens["refresh_token"]), 43)
        self.assertNotEqual(tokens["access_token"], tokens["refresh_token"])
        ping = self.mcp(tokens["access_token"])
        self.assertEqual(ping.json(), {"jsonrpc": "2.0", "id": 1, "result": {}})
        opened = self.mcp(tokens["access_token"], "tools/call", {"name": "memory_open", "arguments": {}}).json()["result"]
        self.assertFalse(opened["isError"])
        self.assertIn("(chatgpt, no subject), new", opened["content"][0]["text"])
        health = self.client.get("/health", headers={"Authorization": f"Bearer {tokens['access_token']}"})
        self.assertEqual(health.status_code, 200)
        self.assertEqual(health.json()["oauth"], {"clients": 1, "grants_active": 1, "grants_revoked": 0,
                                                  "idle_days": 90})
        [grant] = oauth.grants(self.store)
        self.assertEqual((grant["client_id"], grant["scope"], grant["resource"]),
                         (reg["client_id"], "journal", "https://chronicle.example.com/mcp"))
        self.assertIsNone(grant["revoked_at"])
        self.assertEqual((grant["live_access"], grant["live_refresh"]), (1, 1))
        self.assertEqual(grant["uses"], 3)
        self.assertIsNotNone(grant["last_used_at"])
        with self.store.connect() as conn:
            stored = [r[0] for r in conn.execute("SELECT hash FROM oauth_tokens").fetchall()]
        for value in (tokens["access_token"], tokens["refresh_token"], fields["code"]):
            self.assertNotIn(value, stored)
            self.assertIn(oauth.token_hash(value), stored)

    def test_an_issued_token_opens_nothing_else(self):
        _reg, _fields, _verifier, tokens = self.flow()
        access = tokens["access_token"]
        hook = {"session_id": "0f1e2d3c-4b5a-6978-8a9b-0c1d2e3f4a5b", "cwd": "/w/Chronicle", "hook_event_name": "SessionStart"}
        self.assertEqual(self.client.post("/hooks/start", json=hook, headers={"Authorization": f"Bearer {access}"}).status_code, 401)
        self.assertEqual(self.client.get("/journal.md", headers={"Authorization": f"Bearer {access}"}).status_code, 401)
        self.assertEqual(self.client.post(f"/t/{access}/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "ping"}).status_code, 401)
        self.assertEqual(self.client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "ping"},
                                          headers={"X-Auth-Token": access}).status_code, 401)
        self.assertEqual(self.mcp(tokens["refresh_token"]).status_code, 401)      # a refresh token is not an access token

    def test_the_static_tokens_still_open_every_door(self):
        self.flow()
        body = {"jsonrpc": "2.0", "id": 1, "method": "ping"}
        self.assertEqual(self.client.post("/mcp", json=body, headers={"Authorization": f"Bearer {TOKEN}"}).status_code, 200)
        self.assertEqual(self.client.post(f"/t/{TOKEN}/mcp", json=body).status_code, 200)
        self.assertEqual(self.client.post("/mcp", json=body, headers={"X-Auth-Token": TOKEN}).status_code, 200)
        self.assertEqual(self.client.get("/health", headers={"X-Auth-Token": TOKEN}).status_code, 200)
        basic = base64.b64encode(f"sam:{TOKEN}".encode()).decode()
        self.assertEqual(self.client.get("/journal.md", headers={"Authorization": f"Basic {basic}"}).status_code, 200)

    def test_a_code_presented_twice_revokes_its_grant(self):
        reg, fields, verifier, tokens = self.flow()
        again = self.exchange(reg, fields["code"], verifier)
        self.assertEqual((again.status_code, again.json()["error"]), (400, "invalid_grant"))
        self.assertEqual(self.mcp(tokens["access_token"]).status_code, 401)
        [grant] = oauth.grants(self.store)
        self.assertEqual(grant["revoked_by"], "reuse")

    def test_the_verifier_the_redirect_the_client_and_the_clock_are_checked(self):
        reg = self.register()
        other = self.register(name="Other")
        response, verifier = self.authorize(reg)
        code = self.code_of(response)["code"]
        wrong = self.exchange(reg, code, secrets.token_urlsafe(48))
        self.assertEqual((wrong.status_code, wrong.json()["error"]), (400, "invalid_grant"))
        mismatch = self.exchange(reg, code, verifier, redirect="https://chatgpt.com/other")
        self.assertEqual(mismatch.json()["error"], "invalid_grant")
        stolen = self.exchange(other, code, verifier)
        self.assertEqual(stolen.json()["error"], "invalid_grant")
        for value in ("", "short", "x" * 43):
            self.assertEqual(self.exchange(reg, value, verifier).json()["error"], "invalid_grant")
        self.expire(code)
        expired = self.exchange(reg, code, verifier)
        self.assertEqual(expired.json()["error"], "invalid_grant")
        self.assertEqual(oauth.grants(self.store)[0]["live_access"], 0)

    def test_an_unknown_grant_type_and_an_unknown_client_are_refused(self):
        reg = self.register()
        response = self.client.post("/oauth/token", data={"grant_type": "password", "client_id": reg["client_id"]})
        self.assertEqual((response.status_code, response.json()["error"]), (400, "unsupported_grant_type"))
        response = self.client.post("/oauth/token", data={"grant_type": "authorization_code", "client_id": "c_nobody"})
        self.assertEqual((response.status_code, response.json()["error"]), (401, "invalid_client"))
        self.assertEqual(response.headers["cache-control"], "no-store")

    def test_refresh_rotates_and_a_reused_refresh_token_revokes_the_grant(self):
        reg, _fields, _verifier, first = self.flow()
        refreshed = self.client.post("/oauth/token", data={"grant_type": "refresh_token", "refresh_token": first["refresh_token"],
                                                           "client_id": reg["client_id"]})
        self.assertEqual(refreshed.status_code, 200, refreshed.text)
        second = refreshed.json()
        self.assertNotEqual(second["access_token"], first["access_token"])
        self.assertNotEqual(second["refresh_token"], first["refresh_token"])
        self.assertNotIn("expires_in", second)
        self.assertEqual(self.mcp(second["access_token"]).status_code, 200)
        self.assertEqual(self.mcp(first["access_token"]).status_code, 200)       # ten more minutes for the old one
        [grant] = oauth.grants(self.store)
        self.assertEqual((grant["live_access"], grant["live_refresh"]), (2, 1))
        self.assertIsNotNone(self.row(first["access_token"])["replaced_at"])
        self.assertEqual(self.row(second["access_token"])["expires_at"], oauth.NEVER)
        reused = self.client.post("/oauth/token", data={"grant_type": "refresh_token", "refresh_token": first["refresh_token"],
                                                        "client_id": reg["client_id"]})
        self.assertEqual((reused.status_code, reused.json()["error"]), (400, "invalid_grant"))
        self.assertEqual(self.mcp(second["access_token"]).status_code, 401)      # the whole grant is gone
        self.assertEqual(self.mcp(first["access_token"]).status_code, 401)
        self.assertEqual(oauth.grants(self.store)[0]["revoked_by"], "reuse")

    def test_an_expired_refresh_or_access_token_is_refused(self):
        reg, _fields, _verifier, tokens = self.flow()
        self.expire(tokens["access_token"])
        self.assertEqual(self.mcp(tokens["access_token"]).status_code, 401)
        self.expire(tokens["refresh_token"])
        response = self.client.post("/oauth/token", data={"grant_type": "refresh_token", "refresh_token": tokens["refresh_token"],
                                                          "client_id": reg["client_id"]})
        self.assertEqual(response.json()["error"], "invalid_grant")
        self.assertIsNone(oauth.grants(self.store)[0]["revoked_at"])           # expiry is not reuse

    def test_an_access_token_never_expires_and_ends_with_its_grant(self):
        """The key itself has no last day. What ends an unused one is the idle rule (IdleTests), switched off here."""
        _reg, _fields, _verifier, tokens = self.flow()
        self.assertEqual(self.row(tokens["access_token"])["expires_at"], oauth.NEVER)
        kept = create_app(make_config(str(self.config.store_path), CHRONICLE_OAUTH_IDLE_DAYS="off"), self.store)
        with mock.patch("parsica_chronicle.oauth.utcnow", return_value=utcnow() + timedelta(days=36500)):   # a century on
            answer = TestClient(kept).post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "ping"},
                                           headers={"Authorization": f"Bearer {tokens['access_token']}"})
        self.assertEqual(answer.status_code, 200)
        [grant] = oauth.grants(self.store)
        self.assertTrue(oauth.revoke_grant(self.store, grant["id"]))
        self.assertEqual(self.mcp(tokens["access_token"]).status_code, 401)

    def test_a_refresh_closes_the_access_tokens_it_replaces_ten_minutes_later(self):
        reg, _fields, _verifier, first = self.flow()
        second = self.refresh(reg, first["refresh_token"]).json()
        with mock.patch("parsica_chronicle.oauth.utcnow", return_value=utcnow() + oauth.REPLACED_GRACE - timedelta(minutes=1)):
            self.assertEqual(self.mcp(first["access_token"]).status_code, 200)    # a request already on its way lands
        with mock.patch("parsica_chronicle.oauth.utcnow", return_value=utcnow() + oauth.REPLACED_GRACE + timedelta(minutes=1)):
            self.assertEqual(self.mcp(first["access_token"]).status_code, 401)
            self.assertEqual(self.mcp(second["access_token"]).status_code, 200)
        self.assertIsNone(oauth.grants(self.store)[0]["revoked_at"])            # closing a token is not revoking

    def test_a_token_issued_with_an_expiry_keeps_its_day_and_its_refresh_brings_one_that_never_expires(self):
        reg, _fields, _verifier, old = self.flow()
        self.expire(old["access_token"], at=utcnow() + timedelta(hours=3))       # issued as the 24-hour tokens were
        self.assertEqual(self.mcp(old["access_token"]).status_code, 200)
        self.expire(old["access_token"])                                          # its day is over
        self.assertEqual(self.mcp(old["access_token"]).status_code, 401)
        new = self.refresh(reg, old["refresh_token"])                             # what the connector does next, unasked
        self.assertEqual(new.status_code, 200, new.text)
        self.assertNotIn("expires_in", new.json())
        self.assertEqual(self.row(new.json()["access_token"])["expires_at"], oauth.NEVER)
        self.assertEqual(self.mcp(new.json()["access_token"]).status_code, 200)
        [grant] = oauth.grants(self.store)
        self.assertEqual((grant["live_access"], grant["live_refresh"], grant["revoked_at"]), (1, 1, None))

    def test_a_confidential_client_authenticates_by_body_or_by_basic_header(self):
        reg = self.register(method="client_secret_basic")
        secret = reg["client_secret"]
        response, verifier = self.authorize(reg)
        code = self.code_of(response)["code"]
        no_secret = self.exchange(reg, code, verifier)
        self.assertEqual((no_secret.status_code, no_secret.json()["error"]), (401, "invalid_client"))
        wrong = self.exchange(reg, code, verifier, secret="x" * 43, basic=True)
        self.assertEqual(wrong.json()["error"], "invalid_client")
        tokens = self.exchange(reg, code, verifier, secret=secret, basic=True)
        self.assertEqual(tokens.status_code, 200, tokens.text)
        reg2 = self.register(method="client_secret_post")
        response2, verifier2 = self.authorize(reg2)
        tokens2 = self.exchange(reg2, self.code_of(response2)["code"], verifier2, secret=reg2["client_secret"])
        self.assertEqual(tokens2.status_code, 200, tokens2.text)
        refreshed = self.client.post("/oauth/token", data={"grant_type": "refresh_token", "refresh_token": tokens2.json()["refresh_token"],
                                                           "client_id": reg2["client_id"]})
        self.assertEqual(refreshed.json()["error"], "invalid_client")             # the refresh needs the secret too


class RevocationTests(OAuthCase):
    def test_the_client_revokes_by_either_token_and_a_strangers_token_changes_nothing(self):
        reg, _fields, _verifier, tokens = self.flow()
        other = self.register(name="Other")
        stranger = self.client.post("/oauth/revoke", data={"token": tokens["access_token"], "client_id": other["client_id"]})
        self.assertEqual(stranger.status_code, 200)
        self.assertEqual(self.mcp(tokens["access_token"]).status_code, 200)
        own = self.client.post("/oauth/revoke", data={"token": tokens["refresh_token"], "client_id": reg["client_id"]})
        self.assertEqual(own.status_code, 200)
        self.assertEqual(self.mcp(tokens["access_token"]).status_code, 401)
        [grant] = oauth.grants(self.store)
        self.assertEqual(grant["revoked_by"], "client")
        nothing = self.client.post("/oauth/revoke", data={"token": "not-a-token", "client_id": reg["client_id"]})
        self.assertEqual(nothing.status_code, 200)
        unknown = self.client.post("/oauth/revoke", data={"token": tokens["access_token"], "client_id": "c_nobody"})
        self.assertEqual((unknown.status_code, unknown.json()["error"]), (401, "invalid_client"))

    def test_the_command_line_lists_and_revokes_without_printing_a_secret(self):
        reg, fields, _verifier, tokens = self.flow()
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = cli(["oauth", "list", "--store", str(self.config.store_path)])
        self.assertEqual(code, 0)
        listing = out.getvalue()
        self.assertIn("1 client(s), 1 grant(s)", listing)
        self.assertIn(f"client {reg['client_id']}  ChatGPT  none", listing)
        [grant] = oauth.grants(self.store)
        self.assertIn(f"grant {grant['id']}  client {reg['client_id']} (ChatGPT)", listing)
        self.assertIn("active  live tokens: 1 access, 1 refresh", listing)
        for secret in (tokens["access_token"], tokens["refresh_token"], fields["code"], TOKEN):
            self.assertNotIn(secret, listing)
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(cli(["oauth", "revoke", grant["id"], "--store", str(self.config.store_path)]), 0)
        self.assertEqual(out.getvalue(), f"grant {grant['id']} revoked\n")
        self.assertEqual(self.mcp(tokens["access_token"]).status_code, 401)
        self.assertEqual(oauth.grants(self.store)[0]["revoked_by"], "operator")
        err = io.StringIO()
        with redirect_stderr(err):
            self.assertEqual(cli(["oauth", "revoke", "g_nothing", "--store", str(self.config.store_path)]), 1)
            self.assertEqual(cli(["oauth", "revoke", "--store", str(self.config.store_path)]), 2)
        self.assertIn("no grant g_nothing", err.getvalue())
        self.assertEqual(oauth.counts(self.store), {"clients": 1, "grants_active": 0, "grants_revoked": 1})

    def test_the_command_line_shows_what_a_client_wrote_visibly(self):
        """A client writes its own name and its redirect addresses, so oauth list shows them visibly (visible()), and
        each client and each grant on a line of its own. Printed as given, a line break in one began a line of the
        client's own, and a terminal's escape sequence in one reached the terminal."""
        name = "Chat\ngrant g_made_up  client c_made_up (ChatGPT)  active\x1b[2K\u202eTPGtahC"
        odd = "https://example.com/call\u200bback\nhere\x1b[31m"
        reg, _fields, _verifier, _tokens = self.flow(name=name, redirects=(REDIRECT, odd))
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(cli(["oauth", "list", "--store", str(self.config.store_path)]), 0)
        listing = out.getvalue()
        [grant] = oauth.grants(self.store)
        self.assertEqual(listing.count("\n"), 3, ascii(listing))        # the counts, the client and the grant
        self.assertTrue(f"client {reg['client_id']}  {visible(name)}  none" in listing, ascii(listing))
        self.assertTrue(f"  redirects {REDIRECT}, {visible(odd)}\n" in listing, ascii(listing))
        self.assertTrue(f"grant {grant['id']}  client {reg['client_id']} ({visible(name)})" in listing, ascii(listing))
        for unseen in ("\x1b", "\u202e", "\u200b"):
            with self.subTest(f"U+{ord(unseen):04X}"):
                self.assertFalse(unseen in listing, ascii(listing))


OTHER_TOKEN = "another-token-of-the-same-service-0123456789"
THIRD_TOKEN = "a-third-token-of-the-same-service-0123456789"


class TokenGoneTests(OAuthCase):
    """A grant is approved with a static token as its password and does not record which. So when a static token
    is changed or taken away, the service ends every grant still open as it starts, and each connector asks to
    connect again. What it keeps to see the change is a slow salted hash of each token, never a token."""

    def setUp(self):
        super().setUp()
        self.rounds = mock.patch.object(oauth, "MARK_ROUNDS", 1000)     # the real count is checked once, below
        self.rounds.start()
        self.addCleanup(mock.patch.stopall)

    def start(self, *tokens):
        """What the service does as it starts with these tokens."""
        return oauth.end_grants_of_a_token_gone(self.store, tokens)

    def kept(self):
        return json.loads(self.store.meta_get(oauth.TOKEN_MARKS))

    def revoked_by(self):
        return [grant["revoked_by"] for grant in oauth.grants(self.store)]

    def test_the_first_start_only_remembers_and_the_same_token_ends_nothing(self):
        _reg, _fields, _verifier, tokens = self.flow()
        self.assertIsNone(self.store.meta_get(oauth.TOKEN_MARKS))
        self.assertEqual(self.start(TOKEN), 0)                      # the first start after the update
        kept = self.kept()
        self.assertEqual((sorted(kept), kept["rounds"], len(kept["marks"])), (["marks", "rounds", "salt"], 1000, 1))
        self.assertEqual(self.start(TOKEN), 0)
        self.assertEqual(self.kept(), kept)                         # nothing changed: nothing written anew
        self.assertEqual(self.mcp(tokens["access_token"]).status_code, 200)
        self.assertEqual(self.revoked_by(), [None])

    def test_a_token_changed_ends_every_open_grant_and_the_command_line_says_by_what(self):
        reg, _fields, _verifier, first = self.flow()
        _reg, _fields, _verifier, second = self.flow(name="Claude")
        _reg, _fields, _verifier, third = self.flow(name="An old one")
        grants = {grant["client_name"]: grant["id"] for grant in oauth.grants(self.store)}
        self.assertTrue(oauth.revoke_grant(self.store, grants["An old one"]))      # ended before, by the person
        self.assertEqual(self.start(TOKEN), 0)
        with self.assertLogs("parsica_chronicle.oauth", level="WARNING") as logs:
            self.assertEqual(self.start(OTHER_TOKEN), 2)            # the two still open, and not the third again
        said = "\n".join(logs.output)
        self.assertIn("a token this service started with before is gone or changed; 2 open grant(s) revoked. Each "
                      "connector asks to connect again, with a token that still opens the service.", said)
        for secret in (TOKEN, OTHER_TOKEN, first["access_token"], second["access_token"]):
            self.assertNotIn(secret, said)
        for tokens in (first, second, third):
            self.assertEqual(self.mcp(tokens["access_token"]).status_code, 401)
        refused = self.refresh(reg, first["refresh_token"])
        self.assertEqual((refused.status_code, refused.json()["error"]), (400, "invalid_grant"))
        by = {grant["client_name"]: grant["revoked_by"] for grant in oauth.grants(self.store)}
        self.assertEqual(by, {"ChatGPT": "token", "Claude": "token", "An old one": "operator"})
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(cli(["oauth", "list", "--store", str(self.config.store_path)]), 0)
        self.assertEqual(out.getvalue().count(": the Chronicle token was changed or taken away  live tokens:"), 2)
        self.assertEqual(out.getvalue().count(": it was ended by hand, from the service's command line  live tokens:"), 1)
        self.assertEqual(self.start(OTHER_TOKEN), 0)                # the new token is the one remembered now
        self.assertEqual(oauth.counts(self.store), {"clients": 3, "grants_active": 0, "grants_revoked": 3})

    def test_a_token_added_ends_nothing_and_one_taken_away_ends_them_all(self):
        self.flow()
        self.assertEqual(self.start(TOKEN), 0)
        self.assertEqual(self.start(TOKEN, OTHER_TOKEN), 0)         # a second token for a changeover: nothing ends
        self.assertEqual(len(self.kept()["marks"]), 2)
        self.assertEqual(self.start(OTHER_TOKEN, TOKEN), 0)         # their order is nothing
        self.assertEqual(self.revoked_by(), [None])
        self.assertEqual(self.start(OTHER_TOKEN), 1)                # the first is taken away
        self.assertEqual((self.revoked_by(), len(self.kept()["marks"])), (["token"], 1))

    def test_one_of_two_tokens_changed_for_another_ends_them_all(self):
        self.flow()
        self.assertEqual(self.start(TOKEN, OTHER_TOKEN), 0)
        self.assertEqual(self.start(TOKEN, THIRD_TOKEN), 1)         # as many tokens as before, and one of them is gone
        self.assertEqual(self.revoked_by(), ["token"])

    def test_a_grant_approved_after_the_change_stays_open(self):
        self.assertEqual(self.start(TOKEN), 0)
        with self.assertLogs("parsica_chronicle.oauth", level="INFO") as logs:
            self.assertEqual(self.start(OTHER_TOKEN), 0)
        self.assertIn("a token this service started with before is gone or changed; no grant was open, so none was "
                      "revoked.", logs.output[0])
        _reg, _fields, _verifier, tokens = self.flow()
        self.assertEqual(self.start(OTHER_TOKEN), 0)
        self.assertEqual(self.mcp(tokens["access_token"]).status_code, 200)

    def test_what_is_kept_is_a_slow_salted_hash_and_never_a_token(self):
        self.assertEqual(self.start(TOKEN, OTHER_TOKEN), 0)
        kept = self.kept()
        raw = self.store.meta_get(oauth.TOKEN_MARKS)
        for token in (TOKEN, OTHER_TOKEN):
            self.assertNotIn(token, raw)
            self.assertNotIn(hashlib.sha256(token.encode()).hexdigest(), raw)       # not a plain hash of it either
        salt = bytes.fromhex(kept["salt"])
        self.assertEqual(len(salt), 16)
        self.assertEqual(sorted(kept["marks"]),
                         sorted(hashlib.pbkdf2_hmac("sha256", token.encode(), salt, 1000).hex()
                                for token in (TOKEN, OTHER_TOKEN)))
        other = Store(make_config().db_path)                        # another store: another salt, other marks
        oauth.end_grants_of_a_token_gone(other, (TOKEN, OTHER_TOKEN))
        theirs = json.loads(other.meta_get(oauth.TOKEN_MARKS))
        self.assertNotEqual(theirs["salt"], kept["salt"])
        self.assertFalse(set(theirs["marks"]) & set(kept["marks"]))

    def test_the_count_of_rounds_is_what_owasp_asks_for_pbkdf2_with_sha256(self):
        self.rounds.stop()
        self.assertEqual(oauth.MARK_ROUNDS, 600_000)
        self.assertEqual(self.start(TOKEN), 0)
        self.assertEqual(self.kept()["rounds"], 600_000)

    def test_marks_kept_with_another_count_are_read_with_it_and_kept_again_with_todays(self):
        self.flow()
        self.assertEqual(self.start(TOKEN), 0)
        before = self.kept()
        with mock.patch.object(oauth, "MARK_ROUNDS", 2000):
            self.assertEqual(self.start(TOKEN), 0)                  # the same token: nothing ends
            after = self.kept()
            self.assertEqual(after["rounds"], 2000)
            self.assertNotEqual((after["salt"], after["marks"]), (before["salt"], before["marks"]))
            self.assertEqual(self.start(OTHER_TOKEN), 1)            # and a change is still seen
        self.assertEqual(self.revoked_by(), ["token"])

    def test_marks_that_cannot_be_read_end_every_open_key_and_the_keys_say_that(self):
        for number, kept in enumerate(("not json", "[]", json.dumps({"salt": "00" * 16, "rounds": 10 ** 9,
                                                                     "marks": ["0" * 64]}),
                                       json.dumps({"salt": "00" * 16, "rounds": 1000, "marks": []}),
                                       json.dumps({"salt": "zz", "rounds": 1000, "marks": ["0" * 64]}),
                                       json.dumps({"salt": "00" * 16, "rounds": True, "marks": ["0" * 64]}))):
            with self.subTest(kept=kept):
                _reg, _fields, _verifier, tokens = self.flow(name=f"client {number}")
                self.store.meta_set(oauth.TOKEN_MARKS, kept)
                with self.assertLogs("parsica_chronicle.oauth", level="WARNING") as logs:
                    self.assertEqual(self.start(TOKEN), 1)
                self.assertIn("the record of the tokens this service started with before could not be read, so "
                              "every open key is ended to be safe; 1 open grant(s) revoked. Each connector asks to "
                              "connect again, with a token that still opens the service.", "\n".join(logs.output))
                refused = self.mcp(tokens["access_token"])
                self.assertEqual(refused.status_code, 401)
                self.assertEqual(self.revoked_by()[0], "record")    # and not a token changed, which nobody knows
                self.assertIn(": the service could not read its record of its tokens, so it ended every key to be "
                              "safe. Connect again, with the token.", refused.json()["error_description"])
                self.assertEqual(self.kept()["rounds"], 1000)       # new marks are kept
                self.assertEqual(self.start(TOKEN), 0)

    # The record of the tokens exactly as this version writes it, for the test token: a later version has to read
    # this, or carry it over, and end no key over it. A change to the form that cannot read it fails here.
    RECORD = ('{"salt": "000102030405060708090a0b0c0d0e0f", "rounds": 600000, "marks": '
              '["1bc5ccf97c9c50e9a6b15e6e24dc2409ab279a4b1ab52696140e68925cbab304"]}')

    def test_the_record_as_this_version_writes_it_is_still_read_and_ends_no_key(self):
        self.rounds.stop()
        _reg, _fields, _verifier, tokens = self.flow()
        self.store.meta_set(oauth.TOKEN_MARKS, self.RECORD)
        self.assertEqual(self.start(TOKEN), 0)                      # the same token: read, and nothing ends
        self.assertEqual(self.store.meta_get(oauth.TOKEN_MARKS), self.RECORD)       # and it is left as it was
        self.assertEqual(self.mcp(tokens["access_token"]).status_code, 200)
        fresh = Store(make_config().db_path)                        # and it is what this version writes today
        with mock.patch.object(oauth.secrets, "token_bytes", lambda n: bytes(range(n))):
            oauth.end_grants_of_a_token_gone(fresh, (TOKEN,))
        self.assertEqual(fresh.meta_get(oauth.TOKEN_MARKS), self.RECORD)
        self.assertEqual(self.start(OTHER_TOKEN), 1)                # a change is still seen through it

    def test_with_no_token_nothing_is_ended_and_nothing_is_kept(self):
        self.flow()
        self.assertEqual(self.start(), 0)
        self.assertIsNone(self.store.meta_get(oauth.TOKEN_MARKS))

    def test_the_service_does_it_as_it_starts_before_it_answers_anyone(self):
        _reg, _fields, _verifier, tokens = self.flow()
        with TestClient(self.app):                                  # a start with the token it always had
            pass
        self.assertEqual(self.mcp(tokens["access_token"]).status_code, 200)
        changed = make_config(str(self.config.store_path), CHRONICLE_TOKENS=OTHER_TOKEN)
        with self.assertLogs("parsica_chronicle.oauth", level="WARNING"):
            with TestClient(create_app(changed, self.store), follow_redirects=False) as client:
                body = {"jsonrpc": "2.0", "id": 1, "method": "ping"}
                old = client.post("/mcp", json=body, headers={"Authorization": f"Bearer {tokens['access_token']}"})
                self.assertEqual(old.status_code, 401)              # the first request it answers
                new = client.post("/mcp", json=body, headers={"Authorization": f"Bearer {OTHER_TOKEN}"})
                self.assertEqual(new.status_code, 200)
                health = client.get("/health", headers={"X-Auth-Token": OTHER_TOKEN}).json()
                self.assertEqual(health["oauth"], {"clients": 1, "grants_active": 0, "grants_revoked": 1,
                                                   "idle_days": 90})
        self.assertEqual(self.revoked_by(), ["token"])


class IdleTests(OAuthCase):
    """A key never expired, so a connector nobody used any more stayed open for good. Now a grant with no call for
    CHRONICLE_OAUTH_IDLE_DAYS days ends by itself, as idle: 90 unless the setting says another number, and off
    switches the rule off. A connector in use never notices, and no client has to refresh anything. The days count
    from the start where the rule is new to a store or gets stricter, so no update ends a key for the days before
    it."""

    def days_on(self, days):
        return mock.patch("parsica_chronicle.oauth.utcnow", return_value=utcnow() + timedelta(days=days))

    def by(self):
        return {grant["client_name"]: grant["revoked_by"] for grant in oauth.grants(self.store)}

    def started(self, days=90):
        """What the service does about idle grants as it starts, with the rule at *days*."""
        return oauth.end_idle_grants(self.store, days)

    def in_force(self, days_ago, days=90):
        """The store as a service left it that has had the rule at *days* for *days_ago* days."""
        self.store.meta_set(oauth.IDLE_RULE, json.dumps({"days": days, "since": iso(utcnow() - timedelta(days=days_ago))}))

    def approved(self, name, days_ago):
        with self.store.connect() as conn:
            conn.execute("UPDATE oauth_grants SET approved_at = ? WHERE client_id ="
                         " (SELECT id FROM oauth_clients WHERE name = ?)", (iso(utcnow() - timedelta(days=days_ago)), name))

    def kept(self):
        return json.loads(self.store.meta_get(oauth.IDLE_RULE))

    def test_the_setting_is_ninety_days_unless_it_says_another_number_or_off(self):
        self.assertEqual(self.config.oauth_idle_days, 90)
        for raw, days in (("", 90), ("  ", 90), ("30", 30), (" 365 ", 365), ("1", 1), ("3650", 3650), ("off", None),
                          (" OFF ", None)):
            with self.subTest(raw=raw):
                self.assertEqual(make_config(CHRONICLE_OAUTH_IDLE_DAYS=raw).oauth_idle_days, days)
        for raw in ("0", "-1", "3651", "36500", "1.5", "ninety", "never", "none", "on", "٣٠"):
            with self.subTest(raw=raw), self.assertRaises(ConfigError) as caught:
                make_config(CHRONICLE_OAUTH_IDLE_DAYS=raw)
            self.assertIn("CHRONICLE_OAUTH_IDLE_DAYS must be a number of days from 1 to 3650, or off, got ",
                          str(caught.exception))

    def test_a_key_with_no_call_for_ninety_days_ends_as_idle_and_one_in_use_never_notices(self):
        self.assertEqual(self.started(), 0)
        _reg, _fields, _verifier, used = self.flow()
        _reg, _fields, _verifier, unused = self.flow(name="Claude")
        with self.days_on(60):
            self.assertEqual(self.mcp(used["access_token"]).status_code, 200)        # a call, written on its key
            self.assertEqual(oauth.end_idle_grants(self.store, 90), 0)
        with self.days_on(89):
            self.assertEqual(oauth.end_idle_grants(self.store, 90), 0)               # not ninety days yet, for either
        with self.days_on(91), self.assertLogs("parsica_chronicle.oauth", level="WARNING") as logs:
            self.assertEqual(oauth.end_idle_grants(self.store, 90), 1)               # never called since it was approved
            self.assertEqual(oauth.end_idle_grants(self.store, 90), 0)               # ended once
            self.assertEqual(self.mcp(unused["access_token"]).status_code, 401)
            self.assertEqual(self.mcp(used["access_token"]).status_code, 200)        # 31 days since its last call
        said = "\n".join(logs.output)
        self.assertIn("1 grant(s) had no call for 90 days and ended as idle. Each connector asks to connect again, "
                      "with the token.", said)
        for secret in (TOKEN, used["access_token"], unused["access_token"]):
            self.assertNotIn(secret, said)
        self.assertEqual(self.by(), {"ChatGPT": None, "Claude": "idle"})
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(cli(["oauth", "list", "--store", str(self.config.store_path)]), 0)
        self.assertEqual(out.getvalue().count(": it had no call for 91 days  live tokens:"), 1)
        self.assertEqual(out.getvalue().count("  active, ends "), 1)
        self.assertEqual(self.mcp(unused["access_token"]).status_code, 401)          # and it stays ended today

    def test_a_key_past_its_days_opens_nothing_even_before_the_service_has_looked(self):
        """Between two looks, the key itself is checked as it is presented, and its grant ends there."""
        self.assertEqual(self.started(), 0)
        _reg, _fields, _verifier, tokens = self.flow()
        with self.days_on(30):
            self.assertEqual(self.mcp(tokens["access_token"]).status_code, 200)
        with self.days_on(121):                                     # 91 days after its last call, and no look since
            self.assertEqual(self.mcp(tokens["access_token"]).status_code, 401)
            self.assertEqual(self.client.get("/health", headers={"Authorization": f"Bearer {tokens['access_token']}"})
                             .status_code, 401)
        self.assertEqual(self.by(), {"ChatGPT": "idle"})
        self.assertEqual(self.row(tokens["access_token"])["uses"], 1)                # the refused calls are not counted
        self.assertEqual(self.mcp(tokens["access_token"]).status_code, 401)

    def test_a_refresh_is_not_a_call_and_an_idle_grant_is_not_refreshed(self):
        self.assertEqual(self.started(), 0)
        reg, _fields, _verifier, tokens = self.flow()
        with self.days_on(50):
            fresh = self.refresh(reg, tokens["refresh_token"])
            self.assertEqual(fresh.status_code, 200, fresh.text)
        with self.days_on(91):                                      # 41 days after the refresh, and never a call
            refused = self.refresh(reg, fresh.json()["refresh_token"])
            self.assertEqual((refused.status_code, refused.json()["error"]), (400, "invalid_grant"))
            self.assertEqual(self.mcp(fresh.json()["access_token"]).status_code, 401)
        self.assertEqual(self.by(), {"ChatGPT": "idle"})

    def test_another_number_of_days_and_the_rule_switched_off_and_on_again(self):
        """Off ends nothing. On again is a stricter rule than off, so its days count from when it came back."""
        _reg, _fields, _verifier, tokens = self.flow()
        body = {"jsonrpc": "2.0", "id": 1, "method": "ping"}
        key = {"Authorization": f"Bearer {tokens['access_token']}"}
        folder = str(self.config.store_path)
        off = TestClient(create_app(make_config(folder, CHRONICLE_OAUTH_IDLE_DAYS="off"), self.store))
        week = TestClient(create_app(make_config(folder, CHRONICLE_OAUTH_IDLE_DAYS="7"), self.store))
        self.assertIsNone(off.get("/health", headers=key).json()["oauth"]["idle_days"])
        self.assertEqual(self.kept()["days"], None)                                  # off is kept too
        self.assertEqual(week.get("/health", headers=key).json()["oauth"]["idle_days"], 7)      # a call, today
        self.assertEqual(self.kept()["days"], 7)
        with self.days_on(6):
            self.assertEqual(oauth.end_idle_grants(self.store, 7), 0)
        with self.days_on(8):
            self.assertEqual(oauth.end_idle_grants(self.store, None), 0)             # switched off: nothing ends
            self.assertEqual(off.post("/mcp", json=body, headers=key).status_code, 200)         # a call, on day 8
        with self.days_on(30):
            self.assertEqual(off.post("/mcp", json=body, headers=key).status_code, 200)         # 22 days on, and off
        with self.days_on(60), self.assertLogs("parsica_chronicle.oauth", level="INFO") as logs:
            self.assertEqual(oauth.end_idle_grants(self.store, 7), 0)                # on again, 30 days after a call
        self.assertIn("keys now end after 7 days with no call. For the 1 open now, the 7 days count from now.",
                      logs.output[0])
        with self.days_on(66):
            self.assertEqual(oauth.end_idle_grants(self.store, 7), 0)
        with self.days_on(68):
            self.assertEqual(week.post("/mcp", json=body, headers=key).status_code, 401)        # eight days after it
        self.assertEqual(self.by(), {"ChatGPT": "idle"})

    def test_a_grant_ended_another_way_keeps_what_ended_it(self):
        self.assertEqual(self.started(), 0)
        self.flow()
        self.assertTrue(oauth.revoke_grant(self.store, oauth.grants(self.store)[0]["id"]))
        [before] = oauth.grants(self.store)
        with self.days_on(200):
            self.assertEqual(oauth.end_idle_grants(self.store, 90), 0)
        [after] = oauth.grants(self.store)
        self.assertEqual((after["revoked_by"], after["revoked_at"]), ("operator", before["revoked_at"]))

    def test_the_service_looks_as_it_starts_and_again_while_it_runs(self):
        _reg, _fields, _verifier, tokens = self.flow()
        _reg, _fields, _verifier, later = self.flow(name="Claude")
        self.in_force(200)                                          # the rule has been this store's for 200 days
        self.approved("ChatGPT", 91)
        self.approved("Claude", 89)
        with mock.patch.object(oauth, "IDLE_LOOK_SECONDS", 0.05), TestClient(self.app) as client:
            self.assertEqual(self.by(), {"ChatGPT": "idle", "Claude": None})         # before it answered anyone
            health = client.get("/health", headers={"X-Auth-Token": TOKEN}).json()
            self.assertEqual(health["oauth"], {"clients": 2, "grants_active": 1, "grants_revoked": 1, "idle_days": 90})
            with self.store.connect() as conn:                      # two days pass for the other one
                conn.execute("UPDATE oauth_grants SET approved_at = ? WHERE revoked_at IS NULL",
                             (iso(utcnow() - timedelta(days=91)),))
            ends = time.monotonic() + 10
            while self.by()["Claude"] is None and time.monotonic() < ends:
                time.sleep(0.05)
            self.assertEqual(self.by(), {"ChatGPT": "idle", "Claude": "idle"})       # with no restart and no call

    # ---------------------------------------------------------------- where the days count from

    def test_the_rule_new_to_a_store_ends_nothing_and_counts_from_that_start(self):
        """The update that brings the rule: a store with keys unused for longer than its days, and no rule kept."""
        _reg, _fields, _verifier, unused = self.flow()
        _reg, _fields, _verifier, used = self.flow(name="Claude")
        self.approved("ChatGPT", 200)
        self.approved("Claude", 200)
        self.assertIsNone(self.store.meta_get(oauth.IDLE_RULE))
        self.assertIsNone(oauth.idle_rule(self.store))
        with self.assertLogs("parsica_chronicle.oauth", level="INFO") as logs, TestClient(self.app):
            self.assertEqual(self.by(), {"ChatGPT": None, "Claude": None})           # the start itself ended nothing
        self.assertIn("keys now end after 90 days with no call. For the 2 open now, the 90 days count from now.",
                      "\n".join(logs.output))
        self.assertEqual(self.mcp(unused["access_token"]).status_code, 200)          # and neither does a call
        kept = self.kept()
        self.assertEqual((sorted(kept), kept["days"]), (["days", "since"], 90))
        self.assertEqual(oauth.idle_rule(self.store), (90, kept["since"]))
        with self.days_on(50):
            self.assertEqual(self.mcp(used["access_token"]).status_code, 200)
        with self.days_on(89):
            self.assertEqual(oauth.end_idle_grants(self.store, 90), 0)
        with self.days_on(91):
            self.assertEqual(oauth.end_idle_grants(self.store, 90), 1)               # 91 days after its one call
        self.assertEqual(self.by(), {"ChatGPT": "idle", "Claude": None})
        self.assertEqual(self.kept(), kept)                                          # the same start all along

    def test_a_later_start_with_the_same_rule_does_not_start_the_days_again(self):
        self.flow()
        self.in_force(80)
        self.approved("ChatGPT", 80)
        before = self.store.meta_get(oauth.IDLE_RULE)
        for _ in range(3):                                          # three updates, or three restarts
            with self.assertNoLogs("parsica_chronicle.oauth", level="INFO"), TestClient(self.app):
                pass
        self.assertEqual(self.store.meta_get(oauth.IDLE_RULE), before)
        with self.days_on(9):
            self.assertEqual(oauth.end_idle_grants(self.store, 90), 0)               # 89 days
        with self.days_on(11):
            self.assertEqual(oauth.end_idle_grants(self.store, 90), 1)               # 91 days, the restarts or not

    def test_fewer_days_count_again_from_that_start(self):
        self.flow()
        self.in_force(80)
        self.approved("ChatGPT", 80)                                # 80 days with no call, under a rule of 90
        with self.assertLogs("parsica_chronicle.oauth", level="INFO") as logs:
            self.assertEqual(oauth.end_idle_grants(self.store, 30), 0)               # 30 would have ended it today
        self.assertIn("keys now end after 30 days with no call, where it was 90. For the 1 open now, the 30 days "
                      "count from now.", logs.output[0])
        with self.days_on(29):
            self.assertEqual(oauth.end_idle_grants(self.store, 30), 0)
        with self.days_on(31):
            self.assertEqual(oauth.end_idle_grants(self.store, 30), 1)
        self.assertEqual(self.by(), {"ChatGPT": "idle"})

    def test_more_days_start_nothing_again(self):
        self.flow()
        self.in_force(20, days=30)
        self.approved("ChatGPT", 20)
        since = self.kept()["since"]
        with self.assertLogs("parsica_chronicle.oauth", level="INFO") as logs:
            self.assertEqual(oauth.end_idle_grants(self.store, 90), 0)
        self.assertIn("keys now end after 90 days with no call, where it was 30. No key's days start again.",
                      logs.output[0])
        self.assertEqual(self.kept(), {"days": 90, "since": since})
        with self.days_on(69):
            self.assertEqual(oauth.end_idle_grants(self.store, 90), 0)               # 89 days since it was approved
        with self.days_on(71):
            self.assertEqual(oauth.end_idle_grants(self.store, 90), 1)

    def test_a_kept_rule_that_cannot_be_read_or_names_a_time_to_come_is_a_rule_new_to_the_store(self):
        later = iso(utcnow() + timedelta(days=400))
        for number, kept in enumerate(("not json", "[]", "{}", json.dumps({"days": 0, "since": iso()}),
                                       json.dumps({"days": True, "since": iso()}),
                                       json.dumps({"days": "90", "since": iso()}),
                                       json.dumps({"days": 90, "since": "yesterday"}),
                                       json.dumps({"days": 90, "since": "2026-01-01"}),
                                       json.dumps({"days": 90, "since": later}), json.dumps({"days": 90}))):
            with self.subTest(kept=kept):
                _reg, _fields, _verifier, tokens = self.flow(name=f"client {number}")
                self.approved(f"client {number}", 200)
                self.store.meta_set(oauth.IDLE_RULE, kept)
                self.assertIsNone(oauth.idle_rule(self.store))
                self.assertEqual(oauth.end_idle_grants(self.store, 90), 0)
                self.assertEqual(self.mcp(tokens["access_token"]).status_code, 200)
                now = self.kept()
                self.assertEqual(now["days"], 90)
                self.assertLess(utcnow() - parse_iso(now["since"]), timedelta(minutes=1))
                with self.days_on(91):
                    self.assertEqual(oauth.end_idle_grants(self.store, 90), 1)       # and the rule still ends it

    def test_reading_the_rule_keeps_nothing(self):
        self.flow()
        self.assertIsNone(oauth.idle_rule(self.store))
        self.assertIsNone(self.store.meta_get(oauth.IDLE_RULE))                      # the listing decides nothing
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(cli(["oauth", "list", "--store", str(self.config.store_path)]), 0)
        self.assertIsNone(self.store.meta_get(oauth.IDLE_RULE))


class EndingTests(OAuthCase):
    """Whatever ends a grant, it says when and why wherever the ending is met: in the 401 its connector gets back,
    in the answer to a refresh, on the page right after a good token when that connector connects again, in the
    listing and in the log. A value that was never a key of this store is told nothing."""

    DOOR = 'Bearer resource_metadata="https://chronicle.example.com/.well-known/oauth-protected-resource"'

    def setUp(self):
        super().setUp()
        rounds = mock.patch.object(oauth, "MARK_ROUNDS", 1000)
        rounds.start()
        self.addCleanup(rounds.stop)
        self.today = oauth.day(iso())

    def end(self, by, when=None):
        """Every open grant ended, as *by* ends one."""
        with self.store.connect() as conn:
            conn.execute("UPDATE oauth_grants SET revoked_at = ?, revoked_by = ? WHERE revoked_at IS NULL",
                         (iso(when), by))

    def listing(self):
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(cli(["oauth", "list", "--store", str(self.config.store_path)]), 0)
        return out.getvalue()

    def test_each_way_a_grant_ends_has_its_words_and_none_of_them_can_break_a_header(self):
        ways = {oauth.BY_TOKEN, oauth.BY_RECORD, oauth.BY_RESTORE, oauth.BY_REUSE, oauth.BY_CLIENT, oauth.BY_OPERATOR}
        self.assertEqual(set(oauth.REASONS), ways)
        self.assertEqual(oauth.BY_RESTORE, backup.BY_RESTORE)
        self.assertEqual(oauth.REASONS["token"], "the Chronicle token was changed or taken away")
        self.assertEqual(oauth.REASONS["record"],
                         "the service could not read its record of its tokens, so it ended every key to be safe")
        self.assertEqual(oauth.REASONS["restore"], "a copy of the store was put back and the keys could not be kept")
        said = [*oauth.REASONS.values(), oauth.IDLE_REASON.format(days=90), oauth.IDLE_REASON_ALONE, oauth.NO_REASON,
                oauth.CONNECT_AGAIN, *oauth.MONTHS]
        for words in said:
            with self.subTest(words=words):
                self.assertTrue(words and words.isascii() and words.isprintable())
                self.assertFalse(set(words) & set('"\\'))
        self.assertEqual(oauth.day("2026-12-08T23:59:59.999999Z"), "8 December 2026")
        self.assertEqual(oauth.day("2027-01-31T00:00:00.000000Z"), "31 January 2027")
        self.assertEqual(oauth.day(None), "a day that was not kept")
        self.assertEqual(oauth.reason("idle", "2026-12-08T00:00:00.000000Z", "2026-09-01T00:00:00.000000Z"),
                         "it had no call for 98 days")
        self.assertEqual(oauth.reason("idle"), "it went too long with no call")
        for by in (None, "", "something a later version writes"):
            self.assertEqual(oauth.reason(by), "the reason was not kept")

    def test_the_connector_of_an_ended_key_is_told_when_and_why_however_it_ended(self):
        for by, why in (("token", "the Chronicle token was changed or taken away"),
                        ("record", "the service could not read its record of its tokens, so it ended every key to be "
                                   "safe"),
                        ("restore", "a copy of the store was put back and the keys could not be kept"),
                        ("reuse", "a key of it that works once was presented a second time, as a copied key would be"),
                        ("client", "its connector ended it"),
                        ("operator", "it was ended by hand, from the service's command line"),
                        ("idle", "it went too long with no call"),
                        ("a way a later version has", "the reason was not kept"), (None, "the reason was not kept")):
            with self.subTest(by=by):
                _reg, _fields, _verifier, tokens = self.flow(name=f"ended by {by}")
                self.assertEqual(self.mcp(tokens["access_token"]).status_code, 200)
                self.end(by)
                refused = self.mcp(tokens["access_token"])
                words = f"This key ended on {self.today}: {why}. Connect again, with the token."
                self.assertEqual(refused.status_code, 401)
                self.assertEqual(refused.json(), {"error": "invalid_token", "error_description": words})
                self.assertEqual(refused.headers["www-authenticate"],
                                 f'{self.DOOR}, error="invalid_token", error_description="{words}"')
                self.assertEqual(refused.headers["cache-control"], "no-store")
                health = self.client.get("/health", headers={"Authorization": f"Bearer {tokens['access_token']}"})
                self.assertEqual((health.status_code, health.json()["error_description"]), (401, words))

    def test_each_ending_the_service_makes_itself_is_told_with_its_own_reason(self):
        reg, _fields, _verifier, by_hand = self.flow(name="by hand")
        self.assertTrue(oauth.revoke_grant(self.store, oauth.grants(self.store)[0]["id"]))
        self.assertIn(": it was ended by hand, from the service's command line. Connect",
                      self.mcp(by_hand["access_token"]).json()["error_description"])
        reg, _fields, _verifier, by_client = self.flow(name="by its connector")
        with self.assertLogs("parsica_chronicle.oauth", level="WARNING") as logs:
            self.assertEqual(self.client.post("/oauth/revoke", data={"token": by_client["refresh_token"],
                                                                    "client_id": reg["client_id"]}).status_code, 200)
        self.assertIn("revoked by its client", logs.output[0])
        self.assertIn(": its connector ended it. Connect", self.mcp(by_client["access_token"]).json()["error_description"])
        reg, _fields, _verifier, copied = self.flow(name="copied")
        self.assertEqual(self.refresh(reg, copied["refresh_token"]).status_code, 200)
        with self.assertLogs("parsica_chronicle.oauth", level="WARNING"):
            self.assertEqual(self.refresh(reg, copied["refresh_token"]).status_code, 400)       # the same one again
        self.assertIn(": a key of it that works once was presented a second time, as a copied key would be. Connect",
                      self.mcp(copied["access_token"]).json()["error_description"])
        self.assertEqual(oauth.end_idle_grants(self.store, 90), 0)
        _reg, _fields, _verifier, unused = self.flow(name="unused")
        with mock.patch("parsica_chronicle.oauth.utcnow", return_value=utcnow() + timedelta(days=95)):
            with self.assertLogs("parsica_chronicle.oauth", level="WARNING") as logs:
                refused = self.mcp(unused["access_token"])          # the key itself, presented past its days
            self.assertEqual(refused.status_code, 401)
            self.assertIn(": it had no call for 95 days. Connect", refused.json()["error_description"])
            self.assertIn("had no call for 90 days and ended as idle", logs.output[0])          # a warning now
        _reg, _fields, _verifier, changed = self.flow(name="token changed")
        self.assertEqual(oauth.end_grants_of_a_token_gone(self.store, (TOKEN,)), 0)
        self.assertEqual(oauth.end_grants_of_a_token_gone(self.store, (OTHER_TOKEN,)), 1)
        self.assertIn(": the Chronicle token was changed or taken away. Connect",
                      self.mcp(changed["access_token"]).json()["error_description"])

    def test_a_value_that_was_never_an_ended_key_gets_the_bare_401_it_always_got(self):
        reg, _fields, _verifier, tokens = self.flow()
        fresh = self.refresh(reg, tokens["refresh_token"]).json()   # its first access key is replaced, the grant open
        self.expire(tokens["access_token"])
        made_up = secrets.token_urlsafe(32)
        for value in (made_up, tokens["access_token"], "not a key", TOKEN + "x", ""):
            with self.subTest(value=value[:4]), self.assertNoLogs("parsica_chronicle.oauth", level="WARNING"):
                refused = self.mcp(value)
                self.assertEqual((refused.status_code, refused.content), (401, b""))
                self.assertEqual(refused.headers["www-authenticate"], self.DOOR)
        self.end("token")
        for value in (fresh["refresh_token"], made_up):             # a refresh token is not a key to /mcp, ended or not
            with self.subTest(value=value[:4]):
                refused = self.mcp(value)
                self.assertEqual((refused.status_code, refused.content), (401, b""))
                self.assertEqual(refused.headers["www-authenticate"], self.DOOR)
        wrong = self.client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "ping"},
                                 headers={"X-Auth-Token": fresh["access_token"]})     # not the door a key opens
        self.assertEqual((wrong.status_code, wrong.content), (401, b""))

    def test_what_goes_into_the_header_cannot_end_its_quotes_or_start_a_line(self):
        header = oauth.challenge_header(self.config, 'ended "today"\\ and\r\nSet-Cookie: x=1   café')
        self.assertEqual(header, f'{self.DOOR}, error="invalid_token", error_description="ended today andSet-Cookie: '
                                 'x=1  caf"')
        self.assertEqual(oauth.challenge_header(self.config), self.DOOR)
        bare = make_config(CHRONICLE_HOST="")
        self.assertEqual(oauth.challenge_header(bare), "Bearer")
        self.assertEqual(oauth.challenge_header(bare, "ended"), 'Bearer error="invalid_token", error_description="ended"')

    def test_the_answer_to_a_refresh_says_when_and_why(self):
        reg, _fields, _verifier, tokens = self.flow()
        self.assertTrue(oauth.revoke_grant(self.store, oauth.grants(self.store)[0]["id"]))
        refused = self.refresh(reg, tokens["refresh_token"])
        self.assertEqual(refused.status_code, 400)
        self.assertEqual(refused.json(), {
            "error": "invalid_grant",
            "error_description": f"This key ended on {self.today}: it was ended by hand, from the service's command "
                                 "line. Connect again, with the token."})
        reg, _fields, _verifier, tokens = self.flow(name="Claude")
        self.expire(tokens["refresh_token"])                        # past its 90 days, its grant still open
        refused = self.refresh(reg, tokens["refresh_token"])
        self.assertEqual(refused.json(), {"error": "invalid_grant", "error_description": "the refresh token has expired"})

    def test_the_approval_page_says_nothing_of_an_ended_key_to_one_who_has_given_no_token(self):
        """The page is shown before any token is given, to whoever names a connector's id and an address it
        registered, and neither is a secret: the id stands in the browser's address and in logs, and ChatGPT's and
        Claude's addresses are public. So the page is the same whether that connector's key is open or has ended,
        and a wrong token, too many wrong tokens and Deny change nothing but the page's own word for it. The day and
        the reason are for the one who holds the ended key (its 401), and for the person: in the listing, the log,
        and the page after a good token. A request the page refuses, and one sent back with an error,
        say nothing of it either, and nothing before the token logs the page after it."""
        reg, _fields, _verifier, tokens = self.flow()
        verifier, challenge = pkce()
        params = {"response_type": "code", "redirect_uri": REDIRECT, "code_challenge": challenge,
                  "code_challenge_method": "S256", "state": "xyz", "scope": "journal", "client_id": reg["client_id"]}
        before = self.client.get("/oauth/authorize", params=params)
        self.assertEqual(before.status_code, 200)
        self.end("token")
        self.assertEqual(self.mcp(tokens["access_token"]).json()["error_description"],
                         f"This key ended on {self.today}: the Chronicle token was changed or taken away. "
                         "Connect again, with the token.")              # the one who holds the key is told
        logs = self.enterContext(self.assertLogs("parsica_chronicle.oauth", level="INFO"))
        after = self.client.get("/oauth/authorize", params=params)
        self.assertEqual((after.status_code, after.text), (200, before.text))
        refused = self.client.get("/oauth/authorize", params={**params, "redirect_uri": OTHER_REDIRECT})
        self.assertEqual(refused.status_code, 400)                          # not an address it registered
        sent_back = self.client.post("/oauth/authorize", data={**params, "response_type": "token", "password": TOKEN,
                                                               "decision": "approve"})
        self.assertEqual(sent_back.status_code, 302)
        self.assertIn("error=unsupported_response_type", sent_back.headers["location"])
        wrong = self.client.post("/oauth/authorize", data={**params, "password": "not the token",
                                                           "decision": "approve"})
        self.assertEqual(wrong.status_code, 403)
        self.assertIn("That is not the token.", wrong.text)
        denied = self.client.post("/oauth/authorize", data={**params, "password": TOKEN, "decision": "deny"})
        self.assertEqual(denied.status_code, 302)
        for _ in range(oauth.PASSWORD_LIMIT[0] - 1):
            self.client.post("/oauth/authorize", data={**params, "password": "not the token", "decision": "approve"})
        held = self.client.post("/oauth/authorize", data={**params, "password": TOKEN, "decision": "approve"})
        self.assertEqual(held.status_code, 429)                                 # the right token, once too late
        self.assertIn("Too many wrong passwords", held.text)
        for said in (after.text, refused.text, sent_back.headers["location"], wrong.text, held.text,
                     denied.headers["location"], "\n".join(logs.output)):
            for word in (self.today, "changed or taken away", "last key", "key ended", "ended on", "Continue",
                         "page after the token"):
                self.assertNotIn(word, said)

    def test_after_a_good_token_a_short_page_says_when_and_why_the_connectors_last_key_ended(self):
        """Once the token is accepted, a connector whose last key ended is not sent straight back: a short page says
        when and why that key ended, in the words its 401 used, and Continue takes the person on to the connector's
        callback with the code and the state, which gives working keys. The page has no form, is never kept by a
        cache or framed, and sends no address on. Its Continue looks like Allow, with the same outline when it has
        the keyboard's focus. Once connected again, the next approval goes straight back, as it does for a
        connector whose key never ended."""
        reg, _fields, _verifier, tokens = self.flow()
        self.end("token")
        said = f"{self.today}: the Chronicle token was changed or taken away"
        self.assertEqual(self.mcp(tokens["access_token"]).json()["error_description"],
                         f"This key ended on {said}. Connect again, with the token.")
        with self.assertLogs("parsica_chronicle.oauth", level="INFO") as logs:
            response, verifier = self.authorize(reg, state="again")
        self.assertEqual(response.status_code, 200, response.text)
        self.assertNotIn("location", response.headers)
        page = response.text
        self.assertIn("<h1>Chronicle: access allowed</h1>", page)
        self.assertIn('<p class="who">ChatGPT</p>', page)
        self.assertIn(f"<p>This connector's last key ended on {said}.</p>", page)
        self.assertIn("<p>The token you gave connects it again. Continue to go back to <strong>chatgpt.com</strong>."
                      "</p>", page)
        self.assertNotIn("<form", page)
        self.assertEqual(response.headers["cache-control"], "no-store")
        self.assertEqual(response.headers["pragma"], "no-cache")                  # as the redirect it stands in for
        self.assertEqual(response.headers["referrer-policy"], "no-referrer")
        self.assertIn(".consent a.go:focus{outline:2px solid var(--gold);outline-offset:2px}", page)  # as Allow's
        self.assertIn("form-action 'none'", response.headers["content-security-policy"])
        self.assertIn("frame-ancestors 'none'", response.headers["content-security-policy"])
        self.assertIn(f"page after the token says its last key ended on {said}", "\n".join(logs.output))
        fields = self.onward(response)
        self.assertEqual(fields["state"], "again")
        keys = self.exchange(reg, fields["code"], verifier)
        self.assertEqual(keys.status_code, 200, keys.text)
        self.assertEqual(self.mcp(keys.json()["access_token"]).status_code, 200)
        again, _verifier = self.authorize(reg)
        self.assertIn("code", self.code_of(again))                             # its newest key is open: straight back

    def test_the_page_after_the_token_gives_each_reason_in_the_words_of_the_401_and_the_listing(self):
        """Every way a key ends, said on the page as the connector's 401 and `chronicle oauth list` say it: the day
        it ended, in UTC, and the reason, an idle one with its days."""
        rule = (90, iso())
        for number, by in enumerate((*oauth.REASONS, oauth.BY_IDLE, None)):
            with self.subTest(by=by):
                reg, _fields, _verifier, tokens = self.flow(name=f"Connector {number}")
                long_ago = iso(utcnow() - timedelta(days=91))
                with self.store.connect() as conn:
                    conn.execute("UPDATE oauth_grants SET revoked_at = ?, revoked_by = ?, approved_at = ?"
                                 " WHERE client_id = ?", (iso(), by, long_ago, reg["client_id"]))
                    conn.execute("UPDATE oauth_tokens SET last_used_at = NULL WHERE grant_id IN"
                                 " (SELECT id FROM oauth_grants WHERE client_id = ?)", (reg["client_id"],))
                [grant] = [g for g in oauth.grants(self.store) if g["client_id"] == reg["client_id"]]
                why = oauth.reason(by, grant["revoked_at"], grant["approved_at"])
                if by == oauth.BY_IDLE:
                    self.assertEqual(why, "it had no call for 91 days")
                self.assertEqual(oauth.state(grant, rule), f"ended {grant['revoked_at']}: {why}")     # the listing
                self.assertEqual(self.mcp(tokens["access_token"]).json()["error_description"],
                                 f"This key ended on {self.today}: {why}. Connect again, with the token.")  # the 401
                response, verifier = self.authorize(reg)
                self.assertIn(f"<p>This connector's last key ended on {html.escape(f'{self.today}: {why}')}.</p>",
                              response.text)                                     # the page after the token
                self.assertEqual(self.exchange(reg, self.onward(response)["code"], verifier).status_code, 200)

    def test_an_approval_that_gave_no_key_is_passed_over(self):
        """A grant whose code was never exchanged gave the connector no key. An Allow sent twice, by a double click
        or a page sent again, leaves one, and so does a code left to run out on the page after the token. The page
        looks past such a grant to the last key the connector was given: it shows on each Allow, with the reason the
        401 gave, until a code is used, and a stray grant ended by hand changes nothing it says."""
        reg, _fields, _verifier, tokens = self.flow()
        self.end("token")
        said = f"{self.today}: the Chronicle token was changed or taken away"
        shown = f"<p>This connector's last key ended on {said}.</p>"
        first, _verifier = self.authorize(reg)
        twice, _verifier = self.authorize(reg)                     # Allow sent again, as a double click sends it
        self.assertIn(shown, first.text)
        self.assertIn(shown, twice.text)
        with self.store.connect() as conn:
            newest = conn.execute("SELECT id FROM oauth_grants WHERE client_id = ? ORDER BY approved_at DESC,"
                                  " rowid DESC LIMIT 1", (reg["client_id"],)).fetchone()["id"]
        self.assertTrue(oauth.revoke_grant(self.store, newest))             # the newest stray, ended by hand
        after_hand, verifier = self.authorize(reg)
        self.assertIn(shown, after_hand.text)
        self.assertNotIn("by hand", after_hand.text)
        code = self.onward(after_hand)["code"]
        self.expire(code)                                                   # left to run out on the page
        self.assertEqual(self.exchange(reg, code, verifier).status_code, 400)
        again, verifier = self.authorize(reg)
        self.assertIn(shown, again.text)
        self.assertEqual(oauth.last_key_ended(self.store, reg["client_id"]), said)
        self.assertEqual(self.mcp(tokens["access_token"]).json()["error_description"],
                         f"This key ended on {said}. Connect again, with the token.")   # what the 401 says
        keys = self.exchange(reg, self.onward(again)["code"], verifier)
        self.assertEqual(keys.status_code, 200, keys.text)
        self.assertIsNone(oauth.last_key_ended(self.store, reg["client_id"]))
        self.assertIn("code", self.code_of(self.authorize(reg)[0]))         # a key was given: straight back

    def test_continue_keeps_the_callbacks_own_query_and_any_state_as_they_came(self):
        """A callback registered with a query of its own keeps it, and the code and the state go after it. A state
        with characters that mean something in an address or a page comes back to the connector as it was sent."""
        reg = self.register(redirects=(OTHER_REDIRECT,))
        response, verifier = self.authorize(reg, redirect=OTHER_REDIRECT)
        tokens = self.exchange(reg, self.code_of(response)["code"], verifier, redirect=OTHER_REDIRECT)
        self.assertEqual(tokens.status_code, 200, tokens.text)
        self.end("token")
        odd = 'a&b=c d+e%20<"\'>#?\u00e9'
        response, verifier = self.authorize(reg, redirect=OTHER_REDIRECT, state=odd)
        self.assertIn("Continue to go back to <strong>example.com</strong>.", response.text)
        self.assertIn(f'<a class="go" href="{html.escape(OTHER_REDIRECT)}&amp;code=', response.text)  # escaped
        self.assertNotRegex(re.search(r'<a class="go" href="([^"]+)"', response.text).group(1), r"&(?!amp;)")
        fields = self.onward(response, OTHER_REDIRECT)
        self.assertEqual(fields["app"], "1")
        self.assertEqual(fields["state"], odd)
        keys = self.exchange(reg, fields["code"], verifier, redirect=OTHER_REDIRECT)
        self.assertEqual(keys.status_code, 200, keys.text)

    def test_a_connector_whose_key_never_ended_goes_straight_back_after_the_token(self):
        """The page after the token is for a connector whose last key ended. One approved before whose key is open,
        and one never approved, go straight back to their callback with the code, as they always did, even while
        another connector's key has ended."""
        _ended, _fields, _verifier, _tokens = self.flow()
        self.end("operator")
        reg, _fields, _verifier, tokens = self.flow(name="Claude")                 # never approved before
        self.assertEqual(self.mcp(tokens["access_token"]).status_code, 200)
        response, verifier = self.authorize(reg)                                    # approved before, key open
        keys = self.exchange(reg, self.code_of(response)["code"], verifier)
        self.assertEqual(keys.status_code, 200, keys.text)
        self.assertIsNone(oauth.last_key_ended(self.store, reg["client_id"]))
        self.assertIsNone(oauth.last_key_ended(self.store, "c_nobody"))

    def test_the_listing_says_when_each_grant_ended_and_why_and_when_an_open_one_ends(self):
        _reg, _fields, _verifier, ended = self.flow()
        self.assertIn("  active  live tokens:", self.listing())     # no rule kept by a service yet: nothing to say
        self.assertEqual(oauth.end_idle_grants(self.store, 90), 0)
        since = oauth.idle_rule(self.store)[1]
        self.end("token")
        _reg, _fields, _verifier, open_one = self.flow(name="Claude")
        self.assertEqual(self.mcp(open_one["access_token"]).status_code, 200)
        rows = {grant["client_name"]: grant for grant in oauth.grants(self.store)}
        said = self.listing()
        self.assertEqual(said.count(f"  ended {rows['ChatGPT']['revoked_at']}: the Chronicle token was changed or "
                                    "taken away  live tokens:"), 1)
        ends = iso(parse_iso(rows["Claude"]["last_used_at"]) + timedelta(days=90))
        self.assertEqual(said.count(f"  active, ends {ends} unless it is used  live tokens:"), 1)
        self.assertNotIn(" revoked ", said)
        _reg, _fields, _verifier, unused = self.flow(name="Never used")     # counts from when it was approved
        row = {grant["client_name"]: grant for grant in oauth.grants(self.store)}["Never used"]
        self.assertIn(f"  active, ends {iso(parse_iso(row['approved_at']) + timedelta(days=90))} unless it is used",
                      self.listing())
        self.assertEqual(oauth.ends_at({"approved_at": "2020-01-01T00:00:00.000000Z"}, (90, since)),
                         iso(parse_iso(since) + timedelta(days=90)))                # never before the rule's start
        self.assertEqual(oauth.end_idle_grants(self.store, None), 0)                # the rule switched off
        self.assertEqual(self.listing().count("  active  live tokens:"), 2)
        self.assertIsNone(oauth.ends_at(row, None))

    def test_the_log_says_once_that_a_key_was_presented_after_its_grant_ended(self):
        _reg, _fields, _verifier, tokens = self.flow()
        [grant] = oauth.grants(self.store)
        self.end("token")
        with self.assertLogs("parsica_chronicle.oauth", level="WARNING") as logs:
            self.assertEqual(self.mcp(tokens["access_token"]).status_code, 401)
        self.assertEqual(len(logs.output), 1)
        self.assertIn(f"a key of grant {grant['id']} was presented after the grant ended on {self.today}: the "
                      "Chronicle token was changed or taken away. Its connector is told so, and to connect again, "
                      "with the token.", logs.output[0])
        self.assertNotIn(tokens["access_token"], logs.output[0])
        with self.assertNoLogs("parsica_chronicle.oauth", level="WARNING"):
            for _ in range(3):                                      # a connector that keeps trying fills no log
                self.assertEqual(self.mcp(tokens["access_token"]).status_code, 401)

    def test_the_log_says_a_week_before_a_key_ends_for_going_unused(self):
        def on(days):
            return mock.patch("parsica_chronicle.oauth.utcnow", return_value=start + timedelta(days=days))
        start = utcnow()
        self.assertEqual(oauth.end_idle_grants(self.store, 90), 0)
        _reg, _fields, _verifier, tokens = self.flow()
        [grant] = oauth.grants(self.store)
        with on(82), self.assertNoLogs("parsica_chronicle.oauth", level="WARNING"):
            self.assertEqual(oauth.end_idle_grants(self.store, 90), 0)               # eight days to go
        ends = oauth.day(iso(parse_iso(grant["approved_at"]) + timedelta(days=90)))
        with on(84), self.assertLogs("parsica_chronicle.oauth", level="WARNING") as logs:
            self.assertEqual(oauth.end_idle_grants(self.store, 90), 0)               # six days to go
        self.assertEqual(len(logs.output), 1)
        self.assertIn(f"the key of grant {grant['id']} (ChatGPT) ends on {ends} for going unused, unless it is used "
                      "before then.", logs.output[0])
        with on(85), self.assertNoLogs("parsica_chronicle.oauth", level="WARNING"):
            self.assertEqual(oauth.end_idle_grants(self.store, 90), 0)               # said once, not at every look
            self.assertEqual(self.mcp(tokens["access_token"]).status_code, 200)     # and it is used
            self.assertEqual(oauth.end_idle_grants(self.store, 90), 0)
        with on(85 + 85), self.assertLogs("parsica_chronicle.oauth", level="WARNING") as logs:
            self.assertEqual(oauth.end_idle_grants(self.store, 90), 0)               # its next ending is another day
        self.assertEqual(len(logs.output), 1)
        self.assertIn("for going unused, unless it is used before then.", logs.output[0])
        self.assertNotIn(f"ends on {ends} ", logs.output[0])

    def test_a_rule_of_a_week_or_less_says_nothing_before(self):
        self.assertEqual(oauth.end_idle_grants(self.store, 7), 0)
        self.flow()
        with mock.patch("parsica_chronicle.oauth.utcnow", return_value=utcnow() + timedelta(days=6)):
            with self.assertNoLogs("parsica_chronicle.oauth", level="WARNING"):
                self.assertEqual(oauth.end_idle_grants(self.store, 7), 0)


class RestoreTests(OAuthCase):
    """Keys are not part of what a restore puts back. A copy of the store holds the grants as they stood when it
    was made: put back as they were, one revoked since was open again, one approved since was gone, and a refresh
    token used since worked a second time. So the keys carry over from the store being replaced, with the record
    of the tokens and the rule for idle keys. Where they cannot, every key ends, and the command says so first,
    with the reason."""

    NOON = datetime(2026, 11, 23, 12, 0, tzinfo=timezone.utc)
    KEPT = "The keys that ChatGPT and Claude hold are kept. A restore puts back the journal and the memories, not the keys."
    ADDED_AFTER = ("If Chronicle's page says \"unknown client_id\" instead of asking for the token, the copy does not "
                   "know that connector, since it was added after the copy was made: remove it in ChatGPT or Claude "
                   "and add it again.")
    END = ("Putting this copy back ends every key that ChatGPT or Claude holds. Each connector asks to connect again, "
           f"and you paste the token once in each. {ADDED_AFTER}")
    PING = {"jsonrpc": "2.0", "id": 1, "method": "ping"}

    def setUp(self):
        super().setUp()
        self.folder = self.config.store_path
        rounds = mock.patch.object(oauth, "MARK_ROUNDS", 1000)
        rounds.start()
        self.addCleanup(rounds.stop)
        self.today = oauth.day(iso())

    def by(self, database=None):
        with closing(sqlite3.connect(database or self.folder / backup.STORE_FILE)) as conn:
            return dict(conn.execute("SELECT c.name, g.revoked_by FROM oauth_grants g JOIN oauth_clients c"
                                     " ON c.id = g.client_id").fetchall())

    def command(self, *argv):
        with redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as err:
            code = cli([*argv, "--store", str(self.folder)])
        return code, out.getvalue(), err.getvalue()

    def start(self, folder=None, **settings):
        """The service started again on a store folder: the start that puts a waiting copy back."""
        self.folder = folder or self.folder
        self.config = make_config(str(self.folder), **settings)
        self.app = create_app(self.config)
        self.store = self.app.state.store
        self.client = TestClient(self.app, follow_redirects=False)

    def another_place(self, *, store=True):
        """A second store folder, with a store of its own that was started once, or with none."""
        config = make_config()
        if store:
            Store(config.db_path)
        else:
            config.store_path.mkdir(parents=True, exist_ok=True)
        return config.store_path

    def ended(self, token):
        """What a connector is told when it presents a key that has ended."""
        answer = self.mcp(token)
        self.assertEqual(answer.status_code, 401)
        return answer.json()["error_description"]

    def last(self):
        return backup.restore_state(self.folder)["last"]

    def test_a_restore_keeps_the_keys_as_the_store_it_replaces_holds_them(self):
        reg, _fields, _verifier, first = self.flow()
        _reg, _fields, _verifier, second = self.flow(name="Claude")
        _reg, _fields, _verifier, third = self.flow(name="An old one")
        grants = {grant["client_name"]: grant["id"] for grant in oauth.grants(self.store)}
        self.assertTrue(oauth.revoke_grant(self.store, grants["An old one"]))      # ended before the copy was made
        self.store.meta_set("a_note", "as it was")
        copy = backup.make(self.folder, backup.asked_name(self.NOON))
        self.store.meta_set("a_note", "written since")
        self.assertTrue(oauth.revoke_grant(self.store, grants["Claude"]))          # ended since: open in the copy
        _reg, _fields, _verifier, since = self.flow(name="Approved since")         # and one the copy never held
        fresh = self.refresh(reg, first["refresh_token"]).json()                    # a refresh token used since
        self.assertEqual((backup.open_grants(copy), backup.open_grants(self.config.db_path)), (2, 2))

        code, out, _err = self.command("restore", copy.name)
        self.assertEqual(code, 0)
        said = out.splitlines()
        self.assertEqual(said[2], self.KEPT)
        self.assertTrue(said[3].startswith("To finish, restart the service."))
        self.assertNotIn("add it again", out)                       # one added since is kept, so nothing is to do

        with self.assertLogs("parsica_chronicle.backup", level="INFO") as logs:
            self.start()                                                            # the start that puts it back
        self.assertIn("the keys that ChatGPT and Claude hold were kept: 2 open. A restore puts back the journal and "
                      "the memories, not the keys.", "\n".join(logs.output))
        self.assertFalse([line for line in logs.output if line.startswith("WARNING")])
        self.assertEqual(self.store.meta_get("a_note"), "as it was")               # the copy is what was put back
        self.assertEqual(self.by(), {"ChatGPT": None, "Claude": "operator", "An old one": "operator",
                                     "Approved since": None})
        for tokens in (fresh, since):                                               # working keys keep working
            self.assertEqual(self.mcp(tokens["access_token"]).status_code, 200)
        for tokens in (second, third):                                              # ended keys stay ended, and say
            self.assertEqual(self.ended(tokens["access_token"]),                    # what ended them, not the restore
                             f"This key ended on {self.today}: it was ended by hand, from the service's command "
                             "line. Connect again, with the token.")
        self.assertEqual(self.mcp(TOKEN).status_code, 200)
        health = self.client.get("/health", headers={"X-Auth-Token": TOKEN}).json()
        self.assertEqual(health["oauth"], {"clients": 4, "grants_active": 2, "grants_revoked": 2, "idle_days": 90})
        last = health["backups"]["restore"]["last"]
        self.assertEqual((last["keys"], last["grants_kept"], last["grants_ended"], last["grants_set_aside"]),
                         ("kept", 2, 0, 0))
        self.assertNotIn("keys_why", last)
        self.assertEqual(backup.open_grants(copy), 2)                               # the copy itself is as it was made
        self.assertEqual(self.by(copy), {"ChatGPT": None, "Claude": None, "An old one": "operator"})
        [aside] = (self.folder / backup.SET_ASIDE).iterdir()
        self.assertEqual(self.by(aside / backup.STORE_FILE), self.by())             # and so is the store set aside
        self.assertIn("The 2 key(s) that ChatGPT or Claude held were kept.\n", self.command("restore")[1])
        self.assertNotIn("unknown client_id", self.command("restore")[1])           # carried over: none is unknown

        self.start()                                                                # the next start: nothing waits
        self.assertEqual(self.mcp(since["access_token"]).status_code, 200)
        # The refresh token that was used since the copy was made is live in the copy. Put back as it was, it would
        # bring new keys. Carried over, it is one presented a second time, and that ends its grant.
        with self.assertLogs("parsica_chronicle.oauth", level="WARNING"):
            again = self.refresh(reg, first["refresh_token"])
        self.assertEqual((again.status_code, again.json()["error"]), (400, "invalid_grant"))
        self.assertEqual(self.by()["ChatGPT"], "reuse")

    def test_the_record_of_the_tokens_and_the_rule_for_idle_keys_come_from_the_store_replaced(self):
        """The check of the tokens at the next start runs against what this store kept, never against the copy's."""
        self.assertEqual(backup.KEY_RECORDS, (oauth.TOKEN_MARKS, oauth.IDLE_RULE))
        kept_by_oauth = sorted(value for name, value in vars(oauth).items()
                               if name.isupper() and isinstance(value, str) and value.startswith("oauth_"))
        self.assertEqual(kept_by_oauth, sorted(backup.KEY_RECORDS))
        with self.store.connect() as conn:
            tables = [row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND "
                                                     "name LIKE 'oauth%' ORDER BY name")]
        self.assertEqual(tables, sorted(backup.KEY_TABLES))
        self.assertEqual(backup._COPYS_KEYS_OUT,                    # what goes out of the working file, and no more
                         (*(f"DELETE FROM {table}" for table in reversed(backup.KEY_TABLES)),
                          "DELETE FROM meta WHERE key IN ({})".format(", ".join(f"'{key}'" for key in backup.KEY_RECORDS))))

        _reg, _fields, _verifier, old = self.flow()
        self.assertEqual(oauth.end_grants_of_a_token_gone(self.store, (TOKEN,)), 0)
        self.assertEqual(oauth.end_idle_grants(self.store, 30), 0)
        copy = backup.make(self.folder, backup.asked_name(self.NOON))               # made under the first token
        with self.assertLogs("parsica_chronicle.oauth", level="WARNING"):
            self.assertEqual(oauth.end_grants_of_a_token_gone(self.store, (OTHER_TOKEN,)), 1)
        self.assertEqual(oauth.end_idle_grants(self.store, 60), 0)
        marks, rule = self.store.meta_get(oauth.TOKEN_MARKS), self.store.meta_get(oauth.IDLE_RULE)
        backup.ask_restore(self.folder, copy.name, SCHEMA_VERSION)
        self.start(CHRONICLE_TOKENS=OTHER_TOKEN, CHRONICLE_OAUTH_IDLE_DAYS="60")
        self.assertEqual((self.store.meta_get(oauth.TOKEN_MARKS), self.store.meta_get(oauth.IDLE_RULE)), (marks, rule))
        with TestClient(self.app, follow_redirects=False) as client:                # the start, with its checks
            answer = client.post("/mcp", json=self.PING, headers={"Authorization": f"Bearer {old['access_token']}"})
            self.assertEqual(answer.json()["error_description"], f"This key ended on {self.today}: the Chronicle "
                             "token was changed or taken away. Connect again, with the token.")
        self.assertEqual(self.by(), {"ChatGPT": "token"})                           # as it ended, and not open again
        self.assertEqual((self.store.meta_get(oauth.TOKEN_MARKS), self.store.meta_get(oauth.IDLE_RULE)), (marks, rule))

        self.store.meta_set(oauth.TOKEN_MARKS, "")                                  # a store that kept neither
        with self.store.connect() as conn:
            conn.execute("DELETE FROM meta WHERE key IN (?, ?)", backup.KEY_RECORDS)
        backup.ask_restore(self.folder, copy.name, SCHEMA_VERSION)
        self.start(CHRONICLE_TOKENS=OTHER_TOKEN)
        self.assertEqual((self.store.meta_get(oauth.TOKEN_MARKS), self.store.meta_get(oauth.IDLE_RULE)), (None, None))

    def test_a_token_changed_before_the_restart_still_ends_every_key_at_that_start(self):
        _reg, _fields, _verifier, tokens = self.flow()
        with TestClient(self.app):                                  # a start, which keeps the record of its token
            pass
        copy = backup.make(self.folder, backup.asked_name(self.NOON))
        self.assertEqual(self.command("restore", copy.name)[1].splitlines()[2], self.KEPT)
        self.start(CHRONICLE_TOKENS=OTHER_TOKEN)                    # the copy goes back, and the keys with it
        self.assertEqual(self.by(), {"ChatGPT": None})
        with self.assertLogs("parsica_chronicle.oauth", level="WARNING"), \
                TestClient(self.app, follow_redirects=False) as client:
            answer = client.post("/mcp", json=self.PING,
                                 headers={"Authorization": f"Bearer {tokens['access_token']}"})
            self.assertEqual(answer.status_code, 401)
            self.assertEqual(answer.json()["error_description"], f"This key ended on {self.today}: the Chronicle "
                             "token was changed or taken away. Connect again, with the token.")
        self.assertEqual(self.by(), {"ChatGPT": "token"})

    def test_where_there_is_no_store_to_take_them_from_every_key_ends_and_the_command_says_so_first(self):
        _reg, _fields, _verifier, first = self.flow()
        _reg, _fields, _verifier, second = self.flow(name="Claude")
        copy = backup.make(self.folder, backup.asked_name(self.NOON))
        self.folder = self.another_place(store=False)
        code, out, _err = self.command("restore", str(copy))
        self.assertEqual(code, 0)
        said = out.splitlines()
        self.assertEqual(said[2], f"The keys cannot be kept: there is no store here to take them from. {self.END}")
        self.assertTrue(said[3].startswith("To finish, restart the service."))
        with self.assertLogs("parsica_chronicle.backup", level="WARNING") as logs:
            self.start()
        self.assertIn("the keys could not be kept: there is no store here to take them from. Putting the copy back "
                      "ended 2 key(s) that ChatGPT or Claude held: 2 open in the copy, and 0 in the store it replaced "
                      "that the copy does not hold. Each connector asks to connect again, with the token. "
                      + self.ADDED_AFTER, "\n".join(logs.output))
        self.assertEqual(self.by(), {"ChatGPT": "restore", "Claude": "restore"})
        for tokens in (first, second):
            self.assertEqual(self.ended(tokens["access_token"]), f"This key ended on {self.today}: a copy of the "
                             "store was put back and the keys could not be kept. Connect again, with the token.")
        self.assertEqual(self.mcp(TOKEN).status_code, 200)
        last = self.last()
        self.assertEqual((last["keys"], last["keys_why"], last["grants_kept"], last["grants_ended"],
                          last["grants_set_aside"]), ("ended", backup.NO_STORE, 0, 2, 0))
        self.assertEqual(backup.open_grants(copy), 2)                               # the copy itself is as it was made
        self.assertIn("The keys could not be kept: there is no store here to take them from. It ended 2 key(s) that "
                      f"ChatGPT or Claude held: each asks to connect again, with the token. {self.ADDED_AFTER}\n",
                      self.command("restore")[1])

    def test_where_the_keys_cannot_be_kept_a_connector_added_after_the_copy_is_removed_and_added_again(self):
        """The store that goes in holds the copy's connectors and no other. So a connector added after the copy was
        made is unknown to it: its key opens nothing, and Chronicle's page answers it with unknown client_id, where
        the token cannot connect it. The command says so before anything is done, and the log at the restart and
        chronicle restore after it say it again. Removed in ChatGPT or Claude and added again, it registers anew and
        the token connects it, while one the copy holds needs the token alone."""
        reg, _fields, _verifier, _first = self.flow()
        copy = backup.make(self.folder, backup.asked_name(self.NOON))
        added, _fields, _verifier, since = self.flow(name="Claude")                 # added after the copy was made
        with closing(sqlite3.connect(self.config.db_path)) as conn:                 # and keys kept in another form
            conn.execute("ALTER TABLE oauth_grants ADD COLUMN something_new TEXT")
            conn.commit()
        self.assertEqual(backup.keys_kept(self.config.db_path, copy), backup.ANOTHER_FORM)
        said = self.command("restore", copy.name)[1].splitlines()
        self.assertEqual(said[2], f"The keys cannot be kept: {backup.ANOTHER_FORM}. {self.END}")
        with self.assertLogs("parsica_chronicle.backup", level="WARNING") as logs:
            self.start()
        self.assertIn(f"Each connector asks to connect again, with the token. {self.ADDED_AFTER}",
                      "\n".join(logs.output))
        self.assertIn(f"The keys could not be kept: {backup.ANOTHER_FORM}. It ended 2 key(s) that ChatGPT or Claude "
                      f"held: each asks to connect again, with the token. {self.ADDED_AFTER}\n",
                      self.command("restore")[1])
        self.assertEqual(self.by(), {"ChatGPT": "restore"})                         # the copy's connectors alone
        self.assertEqual((self.last()["keys_why"], self.last()["grants_ended"], self.last()["grants_set_aside"]),
                         (backup.ANOTHER_FORM, 1, 1))
        self.assertEqual(self.mcp(since["access_token"]).status_code, 401)          # its key opens nothing,
        unknown, _verifier = self.authorize(added)                                  # and its page asks no token
        self.assertEqual(unknown.status_code, 400)
        self.assertIn("Chronicle: this request cannot be used", unknown.text)
        self.assertIn("unknown client_id", unknown.text)
        self.assertNotIn('name="password"', unknown.text)
        _again, _fields, _verifier, again = self.flow(name="Claude")                # removed, and added again
        self.assertEqual(self.mcp(again["access_token"]).status_code, 200)
        response, verifier = self.authorize(reg)                                    # one the copy holds: the token
        connected = self.exchange(reg, self.onward(response)["code"], verifier)     # alone connects it again
        self.assertEqual(self.mcp(connected.json()["access_token"]).status_code, 200)

    def test_a_store_that_cannot_be_read_ends_every_key_and_is_set_aside_whole(self):
        _reg, _fields, _verifier, tokens = self.flow()
        copy = backup.make(self.folder, backup.asked_name(self.NOON))
        self.folder = self.another_place(store=False)
        (self.folder / backup.STORE_FILE).write_bytes(b"this was a store once" * 500)
        self.assertEqual(backup.keys_kept(self.folder / backup.STORE_FILE, copy), backup.STORE_NOT_READ)
        said = self.command("restore", str(copy))[1].splitlines()
        self.assertEqual(said[2], f"The keys cannot be kept: the store this copy replaces could not be read. {self.END}")
        with self.assertLogs("parsica_chronicle.backup", level="WARNING"):
            self.start()
        self.assertEqual(self.by(), {"ChatGPT": "restore"})
        self.assertEqual(self.ended(tokens["access_token"]), f"This key ended on {self.today}: a copy of the store "
                         "was put back and the keys could not be kept. Connect again, with the token.")
        self.assertEqual((self.last()["keys"], self.last()["keys_why"]), ("ended", backup.STORE_NOT_READ))
        [aside] = (self.folder / backup.SET_ASIDE).iterdir()                        # and it is set aside, not deleted
        self.assertEqual((aside / backup.STORE_FILE).read_bytes(), b"this was a store once" * 500)

    def test_a_copy_with_no_key_in_it_says_so_even_where_the_store_cannot_be_read(self):
        """Where the store cannot be read, nobody can say it holds no key. So the command speaks, and after the
        restart the log and chronicle restore on its own say it again, though putting the copy back ended no key."""
        copy = backup.make(self.folder, backup.asked_name(self.NOON))
        self.folder = self.another_place(store=False)
        self.assertNotIn("ChatGPT", self.command("restore", str(copy))[1])          # no store, and no key in the copy
        self.assertEqual(self.command("restore", "--cancel")[0], 0)
        (self.folder / backup.STORE_FILE).write_bytes(b"this was a store once" * 500)
        self.assertIn(f"The keys cannot be kept: the store this copy replaces could not be read. {self.END}\n",
                      self.command("restore", str(copy))[1])
        with self.assertLogs("parsica_chronicle.backup", level="WARNING") as logs:
            self.start()                                                            # the start that puts it back
        self.assertIn(f"the keys could not be kept: {backup.STORE_NOT_READ}. Each connector asks to connect again, "
                      f"with the token. {self.ADDED_AFTER}", "\n".join(logs.output))
        self.assertEqual((self.last()["keys"], self.last()["keys_why"], self.last()["grants_ended"],
                          self.last()["grants_set_aside"]), ("ended", backup.STORE_NOT_READ, 0, 0))
        self.assertIn(f"The keys could not be kept: {backup.STORE_NOT_READ}. Each connector asks to connect again, "
                      f"with the token. {self.ADDED_AFTER}\n", self.command("restore")[1])

    def test_with_no_store_there_and_no_key_in_the_copy_nothing_is_said_of_the_keys_after_the_restart(self):
        """No store was there to hold a key, and the copy holds none, so the log and chronicle restore on its own
        say nothing of the keys after the restart, as chronicle restore NAME said nothing before it."""
        copy = backup.make(self.folder, backup.asked_name(self.NOON))
        self.folder = self.another_place(store=False)
        self.assertNotIn("cannot be kept", self.command("restore", str(copy))[1])
        with self.assertLogs("parsica_chronicle.backup", level="INFO") as logs:
            self.start()                                                            # the start that puts it back
        self.assertFalse([line for line in logs.output if line.startswith("WARNING")])     # no warning of any kind
        self.assertEqual((self.last()["keys"], self.last()["keys_why"], self.last()["grants_ended"],
                          self.last()["grants_set_aside"]), ("ended", backup.NO_STORE, 0, 0))
        self.assertNotIn("could not be kept", self.command("restore")[1])

    def test_a_key_only_the_copy_holds_ends_with_the_reason_and_its_connector_stays_known(self):
        """The store the copy came from is lost, the service was started on a fresh one, and the copy is put back.
        The fresh store knows nothing of the copy's keys, so they cannot be carried: they end, with the reason, and
        the connectors stay registered, so each only asks for the token again."""
        reg, _fields, _verifier, lost = self.flow()
        copy = backup.make(self.folder, backup.asked_name(self.NOON))
        only = ("The copy holds 1 key(s) that the store it replaces does not know. Those cannot be kept, so they "
                "end. Each of their connectors asks to connect again, and you paste the token once in each.")
        self.assertEqual(backup.ONLY_THE_COPYS.format(count=1), only)

        self.folder = self.another_place()
        self.assertEqual(self.command("restore", str(copy))[1].splitlines()[2], only)   # no key in the fresh store
        self.assertEqual(self.command("restore", "--cancel")[0], 0)
        self.start()
        _reg, _fields, _verifier, since = self.flow(name="Claude")                  # connected to the fresh store
        self.assertEqual(self.command("restore", str(copy))[1].splitlines()[2], f"{self.KEPT} {only}")

        with self.assertLogs("parsica_chronicle.backup", level="INFO") as logs:
            self.start()
        said = "\n".join(logs.output)
        self.assertIn("the keys that ChatGPT and Claude hold were kept: 1 open.", said)
        self.assertIn("WARNING:parsica_chronicle.backup:the copy held 1 key(s) that the store it replaced does not "
                      "know. They could not be kept, so they are ended. Each of their connectors asks to connect "
                      "again, with the token.", said)
        self.assertEqual(self.by(), {"ChatGPT": "restore", "Claude": None})
        self.assertEqual(self.mcp(since["access_token"]).status_code, 200)
        self.assertEqual(self.ended(lost["access_token"]), f"This key ended on {self.today}: a copy of the store was "
                         "put back and the keys could not be kept. Connect again, with the token.")
        refused = self.refresh(reg, lost["refresh_token"])
        self.assertEqual((refused.status_code, refused.json()["error"]), (400, "invalid_grant"))
        last = self.last()
        self.assertEqual((last["keys"], last["grants_kept"], last["grants_ended"], last["grants_set_aside"]),
                         ("kept", 1, 1, 0))
        out = self.command("restore")[1]
        self.assertIn("The 1 key(s) that ChatGPT or Claude held were kept.\n", out)
        self.assertIn("It ended 1 key(s) that only the copy held: each asks to connect again, with the token.\n", out)
        self.assertEqual(self.by(copy), {"ChatGPT": None})                          # the copy itself is as it was made

        response, verifier = self.authorize(reg)                                    # the connector is still known,
        self.assertIn(f"This connector's last key ended on {self.today}: a copy of the store was put back and the "
                      "keys could not be kept.", response.text)                     # is told why after the token,
        again = self.exchange(reg, self.onward(response)["code"], verifier)         # and connects again
        self.assertEqual(again.status_code, 200, again.text)
        self.assertEqual(self.mcp(again.json()["access_token"]).status_code, 200)

    def test_a_key_the_copy_holds_ended_and_the_store_does_not_know_stays_as_it_ended(self):
        _reg, _fields, _verifier, tokens = self.flow()
        [grant] = oauth.grants(self.store)
        self.assertTrue(oauth.revoke_grant(self.store, grant["id"]))
        copy = backup.make(self.folder, backup.asked_name(self.NOON))
        self.folder = self.another_place()
        self.assertNotIn("ChatGPT", self.command("restore", str(copy))[1])          # no key ends, so none is spoken of
        self.start()
        self.assertEqual(self.by(), {"ChatGPT": "operator"})
        self.assertEqual((self.last()["keys"], self.last()["grants_kept"], self.last()["grants_ended"]),
                         ("kept", 0, 0))
        self.assertIn("it was ended by hand", self.ended(tokens["access_token"]))

    def test_where_no_connector_holds_a_key_the_command_does_not_speak_of_one(self):
        copy = backup.make(self.folder, backup.asked_name(self.NOON))
        code, out, _err = self.command("restore", copy.name)
        self.assertEqual(code, 0)
        self.assertNotIn("ChatGPT", out)
        done = backup.apply_pending_restore(self.folder, SCHEMA_VERSION, self.NOON)
        self.assertEqual((done["keys"], done["grants_kept"], done["grants_ended"], done["grants_set_aside"]),
                         ("kept", 0, 0, 0))
        self.assertNotIn("ChatGPT", self.command("restore")[1])
        _reg, _fields, _verifier, tokens = self.flow()              # a key in the store, and none in the copy
        self.assertEqual(self.command("restore", copy.name)[1].splitlines()[2], self.KEPT)
        self.start()
        self.assertEqual(self.mcp(tokens["access_token"]).status_code, 200)

    def test_keys_that_cannot_be_written_into_the_copy_end_and_the_copy_is_left_as_it_was(self):
        """The carrying is one transaction. Where it fails part way, the working file is as the copy was, every key
        in it ends, and nothing of the store's keys is left half in it."""
        self.flow()
        copy = backup.make(self.folder, backup.asked_name(self.NOON))
        with closing(sqlite3.connect(copy)) as conn:                # a copy that takes no new row of a key
            conn.execute("CREATE TRIGGER none_written BEFORE INSERT ON oauth_tokens "
                         "BEGIN SELECT RAISE(ABORT, 'not written'); END")
            conn.commit()
        _reg, _fields, _verifier, since = self.flow(name="Approved since")
        self.assertIsNone(backup.keys_kept(self.config.db_path, copy))              # nothing tells beforehand
        backup.ask_restore(self.folder, copy.name, SCHEMA_VERSION)
        with self.assertLogs("parsica_chronicle.backup", level="WARNING") as logs:
            done = backup.apply_pending_restore(self.folder, SCHEMA_VERSION, self.NOON)
        self.assertEqual((done["keys"], done["keys_why"], done["grants_ended"], done["grants_set_aside"]),
                         ("ended", "the keys could not be written into the copy", 1, 1))
        self.assertIn("the keys could not be kept: the keys could not be written into the copy. Putting the copy back "
                      "ended 2 key(s) that ChatGPT or Claude held: 1 open in the copy, and 1 in the store it replaced "
                      "that the copy does not hold.", "\n".join(logs.output))
        self.assertEqual(self.by(), {"ChatGPT": "restore"})                         # the copy's own, and all of it
        self.assertEqual(self.mcp(since["access_token"]).status_code, 401)

    def test_a_copy_whose_keys_can_be_neither_kept_nor_ended_is_not_put_back(self):
        _reg, _fields, _verifier, tokens = self.flow()
        copy = backup.make(self.folder, backup.asked_name(self.NOON))
        backup.ask_restore(self.folder, copy.name, SCHEMA_VERSION)
        with mock.patch.object(backup, "_carry_keys", side_effect=backup._NotCarried(backup.NOT_WRITTEN)), \
                mock.patch.object(backup, "_end_grants", side_effect=sqlite3.OperationalError("disk I/O error")), \
                self.assertLogs("parsica_chronicle.backup", level="ERROR"):
            self.assertIsNone(backup.apply_pending_restore(self.folder, SCHEMA_VERSION, self.NOON))
        refused = backup.restore_state(self.folder)["refused"]
        self.assertEqual(refused["why"], f"the keys that ChatGPT and Claude hold in {copy.name} could not be ended "
                                         "(OperationalError), so it is not put back")
        self.assertFalse((self.folder / backup.SET_ASIDE).exists())                 # the store is as it was
        self.assertEqual(sorted(path.name for path in self.folder.glob(".restore*")), [])
        self.assertEqual(self.mcp(tokens["access_token"]).status_code, 200)

    def test_each_reason_the_keys_cannot_be_kept_and_a_layout_from_before_there_were_grants(self):
        store = self.config.db_path
        copy = backup.make(self.folder, backup.asked_name(self.NOON))
        self.assertIsNone(backup.keys_kept(store, copy))
        bare = self.folder / "bare.db"
        with closing(sqlite3.connect(bare)) as conn:
            conn.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT)")
            conn.commit()
        other = self.folder / "other.db"
        with closing(sqlite3.connect(copy)) as source, closing(sqlite3.connect(other)) as conn:
            source.backup(conn)
            conn.execute("ALTER TABLE oauth_grants ADD COLUMN something_new TEXT")
            conn.commit()
        self.assertEqual(backup.keys_kept(self.folder / "not there.db", copy), "there is no store here to take them from")
        self.assertEqual(backup.keys_kept(bare, copy),
                         "the store this copy replaces is from before Chronicle kept keys in its store")
        self.assertEqual(backup.keys_kept(store, bare), "the copy is from before Chronicle kept keys in its store")
        for present, held in ((store, other), (other, copy)):
            self.assertEqual(backup.keys_kept(present, held),
                             "the copy keeps its keys in another form than the store it replaces")
        for why in (backup.NO_STORE, backup.STORE_NOT_READ, backup.STORE_BEFORE_KEYS, backup.COPY_BEFORE_KEYS,
                    backup.ANOTHER_FORM, backup.NOT_WRITTEN):
            self.assertTrue(why.isascii() and why.isprintable() and not set(why) & set('"\\'))
        with self.assertRaises(backup._NotCarried) as caught:
            backup._carry_keys(store, other, self.NOON)
        self.assertEqual(str(caught.exception), backup.ANOTHER_FORM)
        self.assertEqual(backup._end_grants(bare, self.NOON), 0)
        self.assertEqual(backup.open_grants(bare), 0)
        self.assertEqual(backup.open_grants(self.folder / "not there.db"), 0)
        self.assertFalse((self.folder / "not there.db").exists())                   # and none is made by asking


class GoingBackTests(OAuthCase):
    """An older version that goes back to the copy an update made (backup.go_back) settles the keys as a restore
    does: carried over from the newer store where it keeps them as the copy does, and ended where it does not.
    The next layout is made up: this version's store with the next number written in it."""

    NEXT = SCHEMA_VERSION + 1
    NOON = datetime(2026, 11, 23, 12, 0, tzinfo=timezone.utc)
    PING = {"jsonrpc": "2.0", "id": 1, "method": "ping"}

    def setUp(self):
        super().setUp()
        self.folder = self.config.store_path
        self.today = oauth.day(iso())
        _reg, _fields, _verifier, self.first = self.flow()
        _reg, _fields, _verifier, self.second = self.flow(name="Claude")
        self.copy = backup.copy_before_layout_change(self.folder, self.NEXT, self.NOON)    # what the update does first
        grants = {grant["client_name"]: grant["id"] for grant in oauth.grants(self.store)}
        self.assertTrue(oauth.revoke_grant(self.store, grants["Claude"]))      # then, under the newer version, a key
        _reg, _fields, _verifier, self.since = self.flow(name="Approved since")    # is ended and one is approved

    def updated(self, also=None):
        """The store as the next version's update leaves it, with one more change to it where *also* names one."""
        with closing(sqlite3.connect(self.config.db_path)) as conn:
            if also:
                conn.execute(also)
            conn.execute("UPDATE meta SET value = ? WHERE key = 'schema_version'", (str(self.NEXT),))
            conn.commit()

    def answers(self, app):
        client = TestClient(app, follow_redirects=False)
        return [client.post("/mcp", json=self.PING, headers={"Authorization": f"Bearer {tokens['access_token']}"})
                for tokens in (self.first, self.second, self.since)]

    def test_the_keys_carry_over_from_the_newer_store(self):
        self.updated()
        with self.assertLogs("parsica_chronicle.backup", level="INFO") as logs:
            app = create_app(make_config(str(self.folder)))
        said = "\n".join(logs.output)
        self.assertIn(f"The copy the update made, {self.copy.name}, is put back.", said)
        self.assertIn("the keys that ChatGPT and Claude hold were kept: 2 open.", said)
        first, second, since = self.answers(app)
        self.assertEqual((first.status_code, since.status_code), (200, 200))
        self.assertEqual(second.json()["error_description"], f"This key ended on {self.today}: it was ended by hand, "
                         "from the service's command line. Connect again, with the token.")
        last = backup.restore_state(self.folder)["last"]
        self.assertEqual((last["went_back_from"], last["keys"], last["grants_kept"], last["grants_ended"]),
                         (self.NEXT, "kept", 2, 0))

    def test_keys_the_newer_version_keeps_in_another_form_end_and_say_why(self):
        self.updated("ALTER TABLE oauth_grants ADD COLUMN something_new TEXT")
        with self.assertLogs("parsica_chronicle.backup", level="WARNING") as logs:
            app = create_app(make_config(str(self.folder)))
        self.assertIn("the keys could not be kept: the copy keeps its keys in another form than the store it "
                      "replaces. Putting the copy back ended 3 key(s) that ChatGPT or Claude held: 2 open in the copy, "
                      "and 1 in the store it replaced that the copy does not hold. Each connector asks to connect "
                      f"again, with the token. {RestoreTests.ADDED_AFTER}", "\n".join(logs.output))
        first, second, since = self.answers(app)
        for answer in (first, second):
            self.assertEqual(answer.json()["error_description"], f"This key ended on {self.today}: a copy of the "
                             "store was put back and the keys could not be kept. Connect again, with the token.")
        self.assertEqual(since.status_code, 401)                    # the copy never held it: it opens nothing
        last = backup.restore_state(self.folder)["last"]
        self.assertEqual((last["went_back_from"], last["keys"], last["keys_why"], last["grants_ended"],
                          last["grants_set_aside"]), (self.NEXT, "ended", backup.ANOTHER_FORM, 2, 1))
        with redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()):   # and chronicle restore, on
            self.assertEqual(cli(["restore", "--store", str(self.folder)]), 0)          # its own, says it again
        self.assertIn(f"The keys could not be kept: {backup.ANOTHER_FORM}. It ended 3 key(s) that ChatGPT or Claude "
                      f"held: each asks to connect again, with the token. {RestoreTests.ADDED_AFTER}\n", out.getvalue())


class GoingBackWhereTheKeysCannotBeReadTests(OAuthCase):
    """Going back (backup.go_back) where the newer store's layout can be read and its keys cannot. Nobody can say
    that store held no key, so the log and chronicle restore on its own say what to do, though the copy the update
    made holds no open key and going back ended none."""

    NEXT = SCHEMA_VERSION + 1
    NOON = datetime(2026, 11, 23, 12, 0, tzinfo=timezone.utc)

    @staticmethod
    def unreadable(database, table):
        """Overwrite the root page of *table* in *database*, and of each of its indexes, so that table cannot be
        read and the rest of the store, its layout among it, still can."""
        with closing(sqlite3.connect(database)) as conn:
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")                         # every page in the file itself
            roots = [row[0] for row in conn.execute("SELECT rootpage FROM sqlite_master WHERE tbl_name = ? "
                                                     "AND rootpage > 0", (table,))]
            size = conn.execute("PRAGMA page_size").fetchone()[0]
        with open(database, "r+b") as handle:
            for root in roots:
                handle.seek((root - 1) * size)
                handle.write(b"\xff" * size)

    def test_it_is_said_though_the_copy_holds_no_open_key_and_none_was_ended(self):
        folder = self.config.store_path
        self.flow()
        [grant] = oauth.grants(self.store)
        self.assertTrue(oauth.revoke_grant(self.store, grant["id"]))
        copy = backup.copy_before_layout_change(folder, self.NEXT, self.NOON)       # what the update does first,
        self.assertEqual(backup.open_grants(copy), 0)                                # with no key open in the store
        _reg, _fields, _verifier, since = self.flow(name="Approved since")          # then a key is approved,
        with closing(sqlite3.connect(self.config.db_path)) as conn:                 # the layout changes,
            conn.execute("UPDATE meta SET value = ? WHERE key = 'schema_version'", (str(self.NEXT),))
            conn.commit()
        self.unreadable(self.config.db_path, "oauth_grants")                        # and the keys cannot be read
        self.assertEqual(backup.layout_of(self.config.db_path), self.NEXT)
        said = (f"keys could not be kept: {backup.STORE_NOT_READ}. Each connector asks to connect again, with the "
                f"token. {RestoreTests.ADDED_AFTER}")
        with self.assertLogs("parsica_chronicle.backup", level="WARNING") as logs:
            app = create_app(make_config(str(folder)))
        self.assertIn(f"the {said}", "\n".join(logs.output))
        last = backup.restore_state(folder)["last"]
        self.assertEqual((last["went_back_from"], last["keys"], last["keys_why"], last["grants_ended"],
                          last["grants_set_aside"]), (self.NEXT, "ended", backup.STORE_NOT_READ, 0, 0))
        with redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()):   # and chronicle restore, on
            self.assertEqual(cli(["restore", "--store", str(folder)]), 0)              # its own, says it again
        self.assertIn(f"The {said}\n", out.getvalue())
        answer = TestClient(app, follow_redirects=False).post(                       # the key the newer store held
            "/mcp", json=GoingBackTests.PING, headers={"Authorization": f"Bearer {since['access_token']}"})
        self.assertEqual(answer.status_code, 401)                                    # opens nothing now


class HousekeepingTests(OAuthCase):
    def test_nothing_secret_reaches_a_log(self):
        with self.assertLogs("parsica_chronicle.oauth", level="INFO") as oauth_logs, \
             self.assertLogs("parsica_chronicle.access", level="INFO") as access_logs:
            reg, fields, verifier, tokens = self.flow()
            self.authorize(reg, password="wrong-password-value")
            self.mcp(tokens["access_token"])
        joined = "\n".join(oauth_logs.output + access_logs.output)
        for secret in (fields["code"], verifier, tokens["access_token"], tokens["refresh_token"], TOKEN, "wrong-password-value"):
            self.assertNotIn(secret, joined)
        self.assertIn("registered", joined)
        self.assertIn("approved", joined)
        self.assertIn("wrong password", joined)

    def test_nothing_secret_reaches_a_log_from_the_page_after_the_token(self):
        """The page after a good token, and the keys it leads to, keep the log as free of secrets as the first
        approval does: its line names the connector, the day and the reason, and no code, key or token."""
        with self.assertLogs("parsica_chronicle.oauth", level="INFO") as oauth_logs, \
             self.assertLogs("parsica_chronicle.access", level="INFO") as access_logs:
            reg, fields, verifier, tokens = self.flow()
            with self.store.connect() as conn:
                conn.execute("UPDATE oauth_grants SET revoked_at = ?, revoked_by = ? WHERE revoked_at IS NULL",
                             (iso(), oauth.BY_TOKEN))
            self.mcp(tokens["access_token"])
            again, verifier_again = self.authorize(reg, state="state-value-again")
            onward = self.onward(again)
            keys = self.exchange(reg, onward["code"], verifier_again).json()
            self.mcp(keys["access_token"])
        joined = "\n".join(oauth_logs.output + access_logs.output)
        for secret in (fields["code"], verifier, tokens["access_token"], tokens["refresh_token"], onward["code"],
                       verifier_again, keys["access_token"], keys["refresh_token"], TOKEN):
            self.assertNotIn(secret, joined)
        self.assertIn("the page after the token says its last key ended on", joined)

    def test_a_schema_6_store_moves_to_7_and_gets_the_tables(self):
        path = str(self.config.db_path)
        rewind(path, 6)
        reopened = Store(path)
        with reopened.connect() as conn:
            version = conn.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone()[0]
            tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()}
        self.assertEqual(int(version), SCHEMA_VERSION)
        self.assertEqual(SCHEMA_VERSION, 26)
        self.assertTrue({"oauth_clients", "oauth_grants", "oauth_tokens"} <= tables)
        self.assertEqual(oauth.counts(reopened), {"clients": 0, "grants_active": 0, "grants_revoked": 0})

    def test_the_surface_hint_reads_chatgpt_from_a_client_name(self):
        self.assertEqual(surface_from_client("openai-mcp"), "chatgpt")
        self.assertEqual(surface_from_client("ChatGPT"), "chatgpt")
        self.assertEqual(surface_from_client("codex-cli"), "codex")
        self.assertEqual(surface_from_client("claude-code"), "code")

    def test_the_mcp_client_name_wins_over_the_oauth_clients_name(self):
        _reg, _fields, _verifier, tokens = self.flow(name="A connector with no telling name")
        headers = {"Authorization": f"Bearer {tokens['access_token']}"}
        opened = self.client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                                "params": {"name": "memory_open", "arguments": {}}}, headers=headers)
        self.assertIn("(unknown, no subject), new", opened.json()["result"]["content"][0]["text"])
        init = self.client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
            "protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "openai-mcp", "version": "1"}}},
                                headers=headers)
        transport = init.headers["mcp-session-id"]
        opened = self.client.post("/mcp", json={"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                                                "params": {"name": "memory_open", "arguments": {}}},
                                  headers={**headers, "Mcp-Session-Id": transport})
        self.assertIn("(chatgpt, no subject), new", opened.json()["result"]["content"][0]["text"])

    def test_the_mcp_client_name_wins_over_an_oauth_client_name_that_names_another_surface(self):
        """The test above holds the MCP client's name only against an OAuth client's name that names no surface, so the
        two the other way round went unseen."""
        _reg, _fields, _verifier, tokens = self.flow(name="ChatGPT")
        headers = {"Authorization": f"Bearer {tokens['access_token']}"}

        def opened(extra):
            response = self.client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
                "name": "memory_open", "arguments": {}}}, headers={**headers, **extra})
            return response.json()["result"]["content"][0]["text"]

        self.assertIn("(chatgpt, no subject), new", opened({}))          # no MCP client's name: the OAuth client's
        init = self.client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
            "protocolVersion": "2025-06-18", "capabilities": {},
            "clientInfo": {"name": "codex-mcp-client", "version": "1"}}}, headers=headers)
        self.assertIn("(codex, no subject), new", opened({"Mcp-Session-Id": init.headers["mcp-session-id"]}))


if __name__ == "__main__":
    unittest.main()
