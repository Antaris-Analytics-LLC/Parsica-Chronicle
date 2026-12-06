import unittest

from starlette.testclient import TestClient

from parsica_chronicle.access_log import mask_path
from parsica_chronicle.app import create_app

from helpers import TOKEN, make_config


class MaskTests(unittest.TestCase):
    def test_mask_path(self):
        self.assertEqual(mask_path(f"/t/{TOKEN}/mcp"), "/t/***/mcp")
        self.assertEqual(mask_path(f"/t/{TOKEN}/health"), "/t/***/health")
        self.assertEqual(mask_path(f"/t/{TOKEN}"), "/t/***")
        self.assertEqual(mask_path("/mcp"), "/mcp")
        self.assertEqual(mask_path("/health"), "/health")
        self.assertEqual(mask_path(""), "")

    def test_a_token_that_holds_a_slash_is_masked_whole(self):
        # The token a hosting service such as Render makes is base64, which can hold a slash and a plus.
        slashed = "Qk9va3MgYXJl" + "/" + "b3Blbg+" + "ZG9vcnM="
        for route in ("/mcp", "/health", "/hooks/start", "/hooks/turn", "/hooks/end", "/mcp/"):
            self.assertEqual(mask_path(f"/t/{slashed}{route}"), f"/t/***{route}")
        for elsewhere in (f"/t/{slashed}", f"/t/{slashed}/other", f"/t/{slashed}/mcp/more", "/t/"):
            self.assertEqual(mask_path(elsewhere), "/t/***")
        self.assertEqual(mask_path("/tx/abc"), "/tx/abc")


class AccessLogTests(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(create_app(make_config()))

    def test_token_never_reaches_the_log(self):
        body = {"jsonrpc": "2.0", "id": 1, "method": "ping"}
        with self.assertLogs("parsica_chronicle.access", level="INFO") as captured:
            self.client.post(f"/t/{TOKEN}/mcp", json=body)
            self.client.post("/mcp", json=body, headers={"Authorization": f"Bearer {TOKEN}"})
            self.client.post("/mcp", json=body, headers={"X-Auth-Token": TOKEN})
            self.client.get(f"/t/{TOKEN}/health?probe={TOKEN}")
            self.client.get("/mcp")  # 401, still logged, still masked
        joined = "\n".join(captured.output)
        self.assertNotIn(TOKEN, joined)
        self.assertIn("POST /t/***/mcp 200", joined)
        self.assertIn("POST /mcp 200", joined)
        self.assertIn("GET /t/***/health 200", joined)
        self.assertIn("GET /mcp 401", joined)
        self.assertEqual(len(captured.output), 5)

    def test_no_piece_of_a_token_with_a_slash_reaches_the_log(self):
        pieces = ("Qk9va3MgYXJl", "b3Blbg+ZG9vcnM=")
        with self.assertLogs("parsica_chronicle.access", level="INFO") as captured:
            self.client.post("/t/" + "/".join(pieces) + "/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "ping"})
            self.client.get("/t/" + "/".join(pieces) + "/somewhere")
        joined = "\n".join(captured.output)
        for piece in pieces:
            self.assertNotIn(piece, joined)
        self.assertIn("POST /t/***/mcp 404", joined)
        self.assertIn("GET /t/*** 404", joined)


if __name__ == "__main__":
    unittest.main()
