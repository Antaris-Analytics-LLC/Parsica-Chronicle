"""The OAuth door for the ChatGPT connector, end to end on a temporary store with the test client.

Discovery, registration, the approval page and its password gate, the authorization code with PKCE, the token
endpoint with rotation and reuse detection, access tokens that never expire, revocation by the client
and from the command line, what an issued token opens and what it does not, the static tokens untouched, schema 7, and
nothing secret in any log. No network.
"""

import base64
import hashlib
import io
import secrets
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import timedelta
from unittest import mock
from urllib.parse import parse_qs, urlsplit

from starlette.testclient import TestClient

from parsica_chronicle import oauth
from parsica_chronicle.__main__ import main as cli
from parsica_chronicle.app import create_app
from parsica_chronicle.mcp_http import surface_from_client
from parsica_chronicle.store import SCHEMA_VERSION, Store, iso, utcnow, visible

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
        self.assertEqual(health.json()["oauth"], {"clients": 1, "grants_active": 1, "grants_revoked": 0})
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
        _reg, _fields, _verifier, tokens = self.flow()
        with mock.patch("parsica_chronicle.oauth.utcnow", return_value=utcnow() + timedelta(days=36500)):   # a century on
            self.assertEqual(self.mcp(tokens["access_token"]).status_code, 200)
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
