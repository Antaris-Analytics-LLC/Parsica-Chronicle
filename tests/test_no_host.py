"""A service that was never told its public hostname. No built-in name stands in for it.

The journal page builds its links from the address the request came to, the OAuth door stays shut, and a 401
from /mcp carries the bare Bearer challenge, with no discovery document to follow.
"""

import unittest

from starlette.testclient import TestClient

from parsica_chronicle import look
from parsica_chronicle.app import create_app
from parsica_chronicle.config import load
from parsica_chronicle.store import Store

from helpers import TOKEN, temp_store_path


class NoHostTests(unittest.TestCase):
    def setUp(self):
        self.config = load({"CHRONICLE_STORE_PATH": temp_store_path(), "CHRONICLE_TOKENS": TOKEN})
        self.store = Store(self.config.db_path)
        self.client = TestClient(create_app(self.config, self.store))
        self.auth = {"Authorization": "Bearer " + TOKEN}

    def test_the_setting_is_absent_and_health_says_so(self):
        self.assertIsNone(self.config.host)
        body = self.client.get("/health", headers=self.auth).json()
        self.assertTrue(body["ok"])
        self.assertIsNone(body["host"])

    def test_the_journal_page_links_to_the_address_the_request_came_to(self):
        sid = self.store.mint_session("code")["id"]
        for i in range(3):
            self.store.insert_journal(kind="note", text=f"note number {i}", subject="website", session=sid,
                                      surface="code")
        text = self.client.get("/journal.md?limit=1", headers=self.auth).text
        self.assertIn("http://testserver/journal.md?", text)
        self.assertNotIn("https://", text)
        page = self.client.get("/journal.md?limit=1", headers={**self.auth, "Accept": "text/html"}).text
        self.assertIn('href="http://testserver/journal.md?', page)
        self.assertNotIn("https://", page.replace(f'href="{look.PARSICA}"', ""))   # but the one link to the rest of Parsica

    def test_the_oauth_door_is_shut(self):
        for path in ("/.well-known/oauth-authorization-server", "/.well-known/oauth-protected-resource",
                     "/.well-known/oauth-protected-resource/mcp", "/oauth/authorize"):
            with self.subTest(path=path):
                self.assertEqual(self.client.get(path).status_code, 404)
        for path in ("/oauth/register", "/oauth/token", "/oauth/revoke"):
            with self.subTest(path=path):
                self.assertEqual(self.client.post(path, json={"redirect_uris": ["https://client.example/cb"]}).status_code,
                                 404)

    def test_a_401_carries_the_bare_challenge(self):
        response = self.client.post("/mcp", json={})
        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.headers["www-authenticate"], "Bearer")
        self.assertEqual(response.content, b"")

    def test_the_static_token_still_opens_the_tools(self):
        response = self.client.post("/mcp", headers=self.auth, json={
            "jsonrpc": "2.0", "id": 1, "method": "initialize",
            "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "test", "version": "1"}}})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["result"]["serverInfo"]["name"], "chronicle")


if __name__ == "__main__":
    unittest.main()
