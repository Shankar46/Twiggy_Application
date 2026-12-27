import unittest

from fastapi.testclient import TestClient

from backend.app import create_app
from tests.test_catalogue import DISHES, R1


class OrderFlowTest(unittest.TestCase):
    def setUp(self):
        self.api = TestClient(create_app("sqlite://", ({"R001": R1}, DISHES)))

    def user(self, *allergens, diet="veg"):
        body = {"diet": diet, "allergens": list(allergens), "city": "Bengaluru", "budget": 500}
        token = self.api.post("/api/eval/token", json=body).json()["token"]
        return {"Authorization": f"Bearer {token}"}

    def add(self, who, dish_id, quantity=1):
        return self.api.post("/api/cart", headers=who,
                             json={"dish_id": dish_id, "quantity": quantity})

    def test_guardrails(self):
        who = self.user("groundnut")
        self.assertEqual(self.add(who, "D0010").json()["error"], "ALLERGEN")
        self.assertEqual(self.add(who, "D0002").json()["error"], "DIET")
        self.assertEqual(self.add(self.user("sesame"), "D0001").json()["error"], "UNKNOWN_ALLERGEN")

    def test_order_flow_and_isolation(self):
        me, other = self.user(), self.user()
        self.add(me, "D0001")
        self.assertTrue(self.add(me, "D0001").json()["over_budget"])  # 686 > 500
        self.assertEqual(self.api.get("/api/cart", headers=other).json()["items"], [])
        cid = self.api.post("/api/orders/preview", headers=me).json()["confirmation_id"]
        place = lambda who: self.api.post("/api/orders", headers=who, json={"confirmation_id": cid})
        self.assertEqual(place(other).status_code, 400)
        order = place(me).json()
        self.assertEqual((order["total"], order["status"]), (686, "PLACED"))
        self.assertEqual(place(me).status_code, 400)
        url = f"/api/orders/{order['order_id']}"
        self.assertEqual(self.api.get(url, headers=other).status_code, 400)
        self.assertEqual(self.api.post(url + "/cancel", headers=me).json()["status"], "CANCELLED")


if __name__ == "__main__":
    unittest.main()
