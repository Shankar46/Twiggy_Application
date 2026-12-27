import json
import unittest

from fastapi.testclient import TestClient

from backend.app import create_app
from tests.test_catalogue import DISHES, R1


def tool(name, **args):
    return {"tool_calls": [{"id": "c1", "type": "function",
                            "function": {"name": name, "arguments": json.dumps(args)}}]}


class GenieTest(unittest.TestCase):
    def start(self, *answers):
        script = list(answers)
        self.offered = []

        async def fake_llm(messages, tools):  # stands in for Groq
            self.offered = [t["function"]["name"] for t in tools]
            return script.pop(0)

        api = TestClient(create_app("sqlite://", ({"R001": R1}, DISHES), fake_llm))
        api.__enter__()
        self.addCleanup(api.__exit__, None, None, None)
        token = api.post("/api/eval/token", json={
            "diet": "veg", "allergens": [], "city": "Bengaluru", "budget": 500}).json()["token"]
        head = {"Authorization": f"Bearer {token}"}
        return lambda m: api.post("/api/chat", headers=head, json={"message": m}).json()

    def test_order_only_after_yes(self):
        say = self.start(tool("add_to_cart", dish_id="D0001"), tool("preview_order"))
        preview = say("order a dosa")
        self.assertIn("Reply yes", preview["reply"])
        self.assertNotIn("place_order", self.offered)
        self.assertIn("Order 1 placed", say("yes")["reply"])

    def test_model_cannot_place_order(self):
        say = self.start(tool("place_order", confirmation_id="x"), {"content": "No."})
        self.assertEqual(say("order now")["trace"], [])

    def test_above_2000_needs_two_yes(self):
        say = self.start(tool("add_to_cart", dish_id="D0001", quantity=6), tool("preview_order"))
        say("six dosas")
        self.assertIn("again", say("yes")["reply"])
        self.assertIn("placed", say("yes")["reply"])




class HinglishTest(GenieTest):
    def test_haan_places_the_order(self):
        say = self.start(tool("add_to_cart", dish_id="D0001"), tool("preview_order"))
        say("ek dosa chahiye")
        self.assertIn("placed", say("Haan karo!")["reply"])

    def test_other_words_do_not_place_it(self):
        say = self.start(tool("add_to_cart", dish_id="D0001"), tool("preview_order"), {"content": "ok"})
        say("one dosa")
        self.assertNotIn("placed", say("hmm theek hai")["reply"])


if __name__ == "__main__":
    unittest.main()
