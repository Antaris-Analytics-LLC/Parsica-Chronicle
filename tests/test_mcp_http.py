import json
import re
import unittest

from starlette.testclient import TestClient

from parsica_chronicle.app import create_app
from parsica_chronicle.mcp_http import INVALID_REQUEST, METHOD_NOT_FOUND, PARSE_ERROR, surface_from_client

from helpers import TOKEN, make_config


def rpc(method, params=None, msg_id=1):
    body = {"jsonrpc": "2.0", "id": msg_id, "method": method}
    if params is not None:
        body["params"] = params
    return body


class TransportTests(unittest.TestCase):
    def setUp(self):
        self.config = make_config()
        self.app = create_app(self.config)
        self.client = TestClient(self.app)
        self.auth = {"Authorization": f"Bearer {TOKEN}"}

    def post(self, body, headers=None, path="/mcp"):
        return self.client.post(path, json=body, headers={**self.auth, **(headers or {})})

    # ---------------------------------------------------------------- doors

    def test_no_token_is_401_with_no_body(self):
        response = self.client.post("/mcp", json=rpc("ping"))
        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.content, b"")
        # The Bearer door's 401 names the OAuth discovery document and never asks a browser to prompt.
        self.assertTrue(response.headers["www-authenticate"].startswith("Bearer resource_metadata="))
        self.assertNotIn("Basic", response.headers["www-authenticate"])
        response = self.client.post("/mcp", json=rpc("ping"), headers={"Authorization": "Bearer wrong-" + "x" * 30})
        self.assertEqual(response.status_code, 401)
        response = self.client.post("/mcp", json=rpc("ping"), headers={"Authorization": f"Basic {TOKEN}"})
        self.assertEqual(response.status_code, 401)
        # Text that is not ASCII is refused like any wrong token, never a 500.
        response = self.client.post("/mcp", json=rpc("ping"), headers={"X-Auth-Token": "pässword".encode("latin-1")})
        self.assertEqual(response.status_code, 401)
        self.assertEqual(self.client.get("/health").status_code, 401)
        self.assertEqual(self.client.get("/mcp").status_code, 401)

    def test_three_doors_are_the_same_door(self):
        by_bearer = self.post(rpc("ping")).json()
        by_path = self.client.post(f"/t/{TOKEN}/mcp", json=rpc("ping")).json()
        by_x_auth = self.client.post("/mcp", json=rpc("ping"), headers={"X-Auth-Token": TOKEN}).json()
        self.assertEqual(by_bearer, by_path)
        self.assertEqual(by_bearer, by_x_auth)
        self.assertEqual(by_bearer, {"jsonrpc": "2.0", "id": 1, "result": {}})
        self.assertEqual(self.client.post("/t/not-the-token/mcp", json=rpc("ping")).status_code, 401)
        self.assertEqual(self.client.post("/mcp", json=rpc("ping"), headers={"X-Auth-Token": "wrong-" + "x" * 30}).status_code, 401)
        self.assertEqual(self.client.post("/mcp", json=rpc("ping"), headers={"X-Auth-Token": ""}).status_code, 401)
        self.assertEqual(self.client.get(f"/t/{TOKEN}/health").status_code, 200)
        self.assertEqual(self.client.get("/health", headers={"X-Auth-Token": TOKEN}).status_code, 200)

    def test_second_token_works_during_rotation(self):
        other = "rotation-token-" + "fedcba9876543210" * 2
        app = create_app(make_config(CHRONICLE_TOKENS=f"{TOKEN},{other}"))
        client = TestClient(app)
        for token in (TOKEN, other):
            self.assertEqual(client.post("/mcp", json=rpc("ping"), headers={"Authorization": f"Bearer {token}"}).status_code, 200)

    # ---------------------------------------------------------------- protocol

    def test_initialize(self):
        response = self.post(rpc("initialize", {
            "protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "claude-ai", "version": "1.0"},
        }))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["content-type"].split(";")[0], "application/json")
        result = response.json()["result"]
        self.assertEqual(result["protocolVersion"], "2025-06-18")
        self.assertEqual(result["serverInfo"]["name"], "chronicle")
        self.assertIn("tools", result["capabilities"])
        self.assertIn("memory_open first", result["instructions"])
        self.assertTrue(response.headers.get("mcp-session-id", "").startswith("t_"))

    def test_unknown_protocol_version_gets_the_latest_known(self):
        result = self.post(rpc("initialize", {"protocolVersion": "2099-01-01", "capabilities": {}})).json()["result"]
        self.assertEqual(result["protocolVersion"], "2025-06-18")

    def test_notifications_are_202_with_no_body(self):
        response = self.post({"jsonrpc": "2.0", "method": "notifications/initialized"})
        self.assertEqual(response.status_code, 202)
        self.assertEqual(response.content, b"")
        response = self.post({"jsonrpc": "2.0", "id": 9, "result": {}})   # a response from the client
        self.assertEqual(response.status_code, 202)

    def test_tools_list_has_the_eleven_and_not_the_retired_page_tools(self):
        tools = self.post(rpc("tools/list")).json()["result"]["tools"]
        self.assertEqual(len(tools), 11)
        self.assertEqual({t["name"] for t in tools} & {"memory_current_read", "memory_current_write"}, set())
        self.assertEqual({t["name"] for t in tools} >= {"memory_open", "memory_record", "journal_write"}, True)
        for tool in tools:
            self.assertIn("inputSchema", tool)

    def test_tools_call_returns_text_and_error_flag(self):
        result = self.post(rpc("tools/call", {"name": "memory_open", "arguments": {}})).json()["result"]
        self.assertFalse(result["isError"])
        text = result["content"][0]["text"]
        self.assertEqual(result["content"][0]["type"], "text")
        session = re.search(r"Session (s_[a-z0-9]+)", text).group(1)
        result = self.post(rpc("tools/call", {"name": "memory_record", "arguments": {
            "session": session, "kind": "fact", "text": "written over HTTP"}})).json()["result"]
        self.assertTrue(result["isError"])
        self.assertIn("source is required", result["content"][0]["text"])
        result = self.post(rpc("tools/call", {"name": "memory_record", "arguments": {
            "session": session, "kind": "fact", "text": "written over HTTP", "source": "stated"}})).json()["result"]
        self.assertFalse(result["isError"])
        self.assertIn("stored r_", result["content"][0]["text"])

    def test_tools_call_without_name_is_invalid_params(self):
        error = self.post(rpc("tools/call", {"arguments": {}})).json()["error"]
        self.assertEqual(error["code"], -32602)

    def test_unknown_method(self):
        error = self.post(rpc("completion/complete")).json()["error"]
        self.assertEqual(error["code"], METHOD_NOT_FOUND)

    def test_empty_lists_for_resources_and_prompts(self):
        self.assertEqual(self.post(rpc("resources/list")).json()["result"], {"resources": []})
        self.assertEqual(self.post(rpc("prompts/list")).json()["result"], {"prompts": []})

    def test_bad_json_and_bad_shapes(self):
        response = self.client.post("/mcp", content=b"{not json", headers={**self.auth, "content-type": "application/json"})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["error"]["code"], PARSE_ERROR)
        response = self.client.post("/mcp", content=b"", headers=self.auth)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["error"]["code"], INVALID_REQUEST)
        response = self.post([])
        self.assertEqual(response.status_code, 400)
        response = self.post(["not", "objects"])
        self.assertEqual(response.json()[0]["error"]["code"], INVALID_REQUEST)

    def test_batches_still_work(self):
        response = self.post([rpc("ping", msg_id=1), rpc("ping", msg_id=2),
                              {"jsonrpc": "2.0", "method": "notifications/initialized"}])
        self.assertEqual([r["id"] for r in response.json()], [1, 2])

    def test_get_is_405_and_delete_forgets(self):
        response = self.client.get("/mcp", headers=self.auth)
        self.assertEqual(response.status_code, 405)
        self.assertIn("POST", response.headers["allow"])
        init = self.post(rpc("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                             "clientInfo": {"name": "Claude Code", "version": "2"}}))
        transport = init.headers["mcp-session-id"]
        self.assertIsNotNone(self.app.state.mcp.transports.get(transport))
        response = self.client.delete("/mcp", headers={**self.auth, "Mcp-Session-Id": transport})
        self.assertEqual(response.status_code, 204)
        self.assertIsNone(self.app.state.mcp.transports.get(transport))

    def test_transport_session_gives_the_surface_hint(self):
        init = self.post(rpc("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                             "clientInfo": {"name": "claude-code", "version": "2"}}))
        transport = init.headers["mcp-session-id"]
        result = self.post(rpc("tools/call", {"name": "memory_open", "arguments": {}}),
                           headers={"Mcp-Session-Id": transport}).json()["result"]
        self.assertIn("(code, no subject), new", result["content"][0]["text"])
        result = self.post(rpc("tools/call", {"name": "memory_open", "arguments": {}}),
                           headers={"Mcp-Session-Id": "t_forgotten"}).json()["result"]
        self.assertIn("(unknown, no subject), new", result["content"][0]["text"])

    def test_surface_from_client_names(self):
        self.assertEqual(surface_from_client("claude-code"), "code")
        self.assertEqual(surface_from_client("Claude Code"), "code")
        self.assertEqual(surface_from_client("claude-ai"), "chat")
        self.assertEqual(surface_from_client("Claude"), "chat")
        self.assertIsNone(surface_from_client("mcp-inspector"))
        self.assertIsNone(surface_from_client(None))

    def test_health(self):
        body = self.client.get("/health", headers=self.auth).json()
        self.assertTrue(body["ok"])
        self.assertEqual(body["tools"], 11)
        self.assertEqual(body["host"], "chronicle.example.com")
        self.assertIn("verified_without_refs", body["stats"])
        self.assertEqual(json.dumps(body).count(chr(0x2014)), 0)


if __name__ == "__main__":
    unittest.main()
