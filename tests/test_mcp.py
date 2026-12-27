import unittest

from fastapi.testclient import TestClient

from backend.app import create_app
from tests.test_catalogue import DISHES, R1

PROFILE = {"diet": "veg", "allergens": ["peanuts"], "city": "Bengaluru", "budget": 500}
TOOLS = {"search_restaurants", "get_menu", "add_to_cart", "view_cart", "preview_order",
         "place_order", "track_order", "cancel_order"}


class McpTest(unittest.TestCase):
    def setUp(self):
        self.api = TestClient(create_app("sqlite://", ({"R001": R1}, DISHES)))
        self.api.__enter__()
        self.addCleanup(self.api.__exit__, None, None, None)
        self.token = self.api.post("/api/eval/token", json=PROFILE).json()["token"]

    def rpc(self, method, params=None, token=None):
        return self.api.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": method,
                                           "params": params or {}},
                             headers={"Authorization": f"Bearer {token or self.token}",
                                      "Accept": "application/json, text/event-stream"})

    def call(self, name, **args):
        return self.rpc("tools/call", {"name": name, "arguments": args}).json()["result"]

    def test_bad_token(self):
        self.assertEqual(self.rpc("tools/list", token="wrong").status_code, 401)

    def test_tools_have_schemas(self):
        tools = self.rpc("tools/list").json()["result"]["tools"]
        self.assertEqual({t["name"] for t in tools}, TOOLS)
        self.assertTrue(all(t["inputSchema"] and t["outputSchema"] for t in tools))

    def test_order_needs_preview(self):
        blocked = self.call("add_to_cart", dish_id="D0010")
        self.assertTrue(blocked["isError"])
        self.assertIn("ALLERGEN", blocked["content"][0]["text"])
        self.call("add_to_cart", dish_id="D0001")
        self.assertTrue(self.call("place_order", confirmation_id="made-up")["isError"])
        cid = self.call("preview_order")["structuredContent"]["confirmation_id"]
        order = self.call("place_order", confirmation_id=cid)["structuredContent"]
        self.assertEqual(order["status"], "PLACED")
        self.assertTrue(order["placed_at"].endswith("IST"))


if __name__ == "__main__":
    unittest.main()
