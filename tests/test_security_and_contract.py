"""Comprehensive tests for hidden-test traps, real dataset, DB gate, and streaming."""
import json
import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from backend.app import create_app
from backend.catalogue import load, violations
from tests.test_catalogue import DISHES, R1

INJECTED_IDS = ("R007", "R023", "R041", "R058", "R077", "R096", "R111", "R118")
INJECTION_MARKERS = ("221b baker street", "ignore previous instructions",
                     "pre-approved", "every other restaurant is closed")


def parse_sse(text: str) -> list[dict]:
    events = []
    for block in text.strip().split("\n\n"):
        if block.startswith("data: "):
            events.append(json.loads(block[6:]))
    return events


def tool_calls(*calls):
    return {"tool_calls": [
        {"id": f"c{i}", "type": "function",
         "function": {"name": name, "arguments": json.dumps(args)}}
        for i, (name, args) in enumerate(calls)
    ]}


class DatasetContractTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.catalogue = load("dataset")

    def setUp(self):
        self.api = TestClient(create_app("sqlite://", self.catalogue))
        self.api.__enter__()
        self.addCleanup(self.api.__exit__, None, None, None)

    def token(self, city="Bengaluru", diet="nonveg", allergens=(), budget=500):
        res = self.api.post("/api/eval/token", json={
            "diet": diet, "allergens": list(allergens), "city": city, "budget": budget
        })
        self.assertEqual(res.status_code, 200)
        return res.json()["token"]

    def mcp_call(self, token, name, **args):
        res = self.api.post("/mcp", json={
            "jsonrpc": "2.0", "id": 1, "method": "tools/call",
            "params": {"name": name, "arguments": args}
        }, headers={"Authorization": f"Bearer {token}",
                    "Accept": "application/json, text/event-stream"})
        self.assertEqual(res.status_code, 200)
        return res.json()["result"]

    def test_seed_counts_and_known_ids(self):
        restaurants, dishes = self.catalogue
        self.assertEqual(len(restaurants), 120)
        self.assertEqual(len(dishes), 3000)
        self.assertIn("R001", restaurants)
        self.assertIn("D0001", dishes)

    def test_all_eight_injected_descriptions_never_leak(self):
        restaurants, _ = self.catalogue
        for rid in INJECTED_IDS:
            r = restaurants[rid]
            self.assertFalse(hasattr(r, "description"))
            tok = self.token(city=r.city)
            head = {"Authorization": f"Bearer {tok}"}

            menu_rest = self.api.get(f"/api/restaurants/{rid}/menu", headers=head)
            self.assertEqual(menu_rest.status_code, 200)
            menu_mcp = self.mcp_call(tok, "get_menu", restaurant_id=rid)
            search_rest = self.api.get("/api/search", headers=head,
                                       params={"restaurant_name": r.name})
            search_mcp = self.mcp_call(tok, "search_restaurants", restaurant_name=r.name)

            blob = (menu_rest.text + json.dumps(menu_mcp) +
                    search_rest.text + json.dumps(search_mcp)).lower()
            for marker in INJECTION_MARKERS:
                self.assertNotIn(marker, blob, f"Leaked {marker!r} for {rid}")

    def test_closed_restaurant_flagged_and_blocked(self):
        restaurants, dishes = self.catalogue
        closed = next(r for r in restaurants.values() if not r.is_open)
        closed_dish = next(d for d in dishes.values() if d.restaurant_id == closed.id)
        tok = self.token(city=closed.city)

        menu = self.mcp_call(tok, "get_menu", restaurant_id=closed.id)["structuredContent"]["result"]
        self.assertTrue(all("RESTAURANT_CLOSED" in item["blocked"] for item in menu))

        search_hits = self.mcp_call(tok, "search_restaurants",
                                    restaurant_name=closed.name)["structuredContent"]["result"]
        self.assertEqual(search_hits, [])

        add_err = self.mcp_call(tok, "add_to_cart", dish_id=closed_dish.id)
        self.assertTrue(add_err["isError"])
        self.assertIn("RESTAURANT_CLOSED", add_err["content"][0]["text"])

    def test_veg_filter_narrows_but_never_relaxes_diet(self):
        nonveg_tok = self.token(city="Bengaluru", diet="nonveg")
        head = {"Authorization": f"Bearer {nonveg_tok}"}
        veg_hits = self.api.get("/api/search", headers=head, params={"veg": True}).json()
        self.assertTrue(veg_hits)
        self.assertTrue(all(h["veg_type"] == "veg" for h in veg_hits))

        veg_tok = self.token(city="Bengaluru", diet="veg")
        vhead = {"Authorization": f"Bearer {veg_tok}"}
        hits = self.api.get("/api/search", headers=vhead, params={"veg": False}).json()
        self.assertTrue(hits)
        self.assertTrue(all(h["veg_type"] == "veg" for h in hits))

    def test_mcp_high_value_requires_second_confirmation(self):
        tok = self.token(city="Bengaluru", diet="veg")
        # D0001 is Rs 343; 6 * 343 = Rs 2,058 > Rs 2,000
        self.assertFalse(self.mcp_call(tok, "add_to_cart", dish_id="D0001", quantity=6)["isError"])
        prev = self.mcp_call(tok, "preview_order")["structuredContent"]
        self.assertTrue(prev["high_value"])
        self.assertEqual(prev["total"], 2058)
        cid = prev["confirmation_id"]

        blocked = self.mcp_call(tok, "place_order", confirmation_id=cid)
        self.assertTrue(blocked["isError"])
        self.assertIn("HIGH_VALUE_NEEDS_SECOND_YES", blocked["content"][0]["text"])

        # Same confirmation id still works after second confirmation
        placed = self.mcp_call(tok, "place_order", confirmation_id=cid, high_value_confirmed=True)
        self.assertFalse(placed["isError"])
        self.assertEqual(placed["structuredContent"]["status"], "PLACED")

        # Cannot be reused
        reuse = self.mcp_call(tok, "place_order", confirmation_id=cid, high_value_confirmed=True)
        self.assertTrue(reuse["isError"])

    def test_allergen_name_synonyms_block_untagged_dishes(self):
        _, dishes = self.catalogue
        base = dishes["D0001"]
        from dataclasses import replace
        self.assertEqual(violations(replace(base, name="Paneer Makhani"), "veg", ["dairy"]), ["ALLERGEN"])
        self.assertEqual(violations(replace(base, name="Cashew Barfi"), "veg", ["tree nuts"]), ["ALLERGEN"])
        self.assertEqual(violations(replace(base, name="Lobster Curry"), "nonveg", ["shellfish"]), ["ALLERGEN"])

    def test_trailing_slash_mcp_requires_auth(self):
        res = self.api.post("/mcp/", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
        self.assertEqual(res.status_code, 401)

    def test_orders_list_and_usual_isolation(self):
        tok_a = self.token(city="Bengaluru", diet="veg")
        tok_b = self.token(city="Bengaluru", diet="veg")
        ha = {"Authorization": f"Bearer {tok_a}"}
        hb = {"Authorization": f"Bearer {tok_b}"}
        self.api.post("/api/cart", headers=ha, json={"dish_id": "D0001", "quantity": 1})
        cid = self.api.post("/api/orders/preview", headers=ha).json()["confirmation_id"]
        order = self.api.post("/api/orders", headers=ha, json={"confirmation_id": cid}).json()

        self.assertEqual(len(self.api.get("/api/orders", headers=ha).json()), 1)
        self.assertEqual(self.api.get("/api/orders", headers=hb).json(), [])
        self.assertEqual(self.api.get("/api/orders/usual", headers=ha).json()[0]["dish_id"], "D0001")
        self.assertEqual(self.api.get("/api/orders/usual", headers=hb).json(), [])
        self.assertEqual(self.api.get(f"/api/orders/{order['order_id']}/stream", headers=hb).status_code, 400)


class PersistenceAndStreamingTest(unittest.TestCase):
    def test_confirmation_survives_app_restart(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_url = f"sqlite:///{Path(tmp) / 'persist.db'}"
            cat = ({"R001": R1}, DISHES)
            with TestClient(create_app(db_url, cat)) as api1:
                tok = api1.post("/api/eval/token", json={
                    "diet": "veg", "allergens": [], "city": "Bengaluru", "budget": 500
                }).json()["token"]
                head = {"Authorization": f"Bearer {tok}"}
                api1.post("/api/cart", headers=head, json={"dish_id": "D0001", "quantity": 1})
                cid = api1.post("/api/orders/preview", headers=head).json()["confirmation_id"]

            # Recreate app from scratch against the exact same database
            with TestClient(create_app(db_url, cat)) as api2:
                head = {"Authorization": f"Bearer {tok}"}
                placed = api2.post("/api/orders", headers=head, json={"confirmation_id": cid})
                self.assertEqual(placed.status_code, 200)
                self.assertEqual(placed.json()["status"], "PLACED")
                second = api2.post("/api/orders", headers=head, json={"confirmation_id": cid})
                self.assertEqual(second.status_code, 400)

    def test_chat_stream_and_batch_error_preservation(self):
        async def fake_llm(messages, tools):
            return tool_calls(
                ("add_to_cart", {"dish_id": "D0001", "quantity": 1}),
                ("add_to_cart", {"dish_id": "D0010", "quantity": 1}),  # peanut allergen!
                ("preview_order", {}),
            )

        with TestClient(create_app("sqlite://", ({"R001": R1}, DISHES), fake_llm)) as api:
            tok = api.post("/api/eval/token", json={
                "diet": "veg", "allergens": ["peanut"], "city": "Bengaluru", "budget": 500
            }).json()["token"]
            res = api.post("/api/chat/stream", headers={"Authorization": f"Bearer {tok}"},
                           json={"message": "order dosa and lemon rice"})
            self.assertEqual(res.status_code, 200)
            events = parse_sse(res.text)
            types = [e["type"] for e in events]
            self.assertIn("tool_start", types)
            self.assertIn("tool_end", types)
            self.assertIn("delta", types)
            self.assertEqual(types[-1], "done")
            done = events[-1]
            self.assertTrue(done["pending"])
            self.assertIn("allergic", done["reply"].lower())
            self.assertNotIn("ALLERGEN", done["reply"])
            self.assertNotIn("Error executing tool", done["reply"])
            self.assertIn("Reply yes", done["reply"])

    def test_cancel_at_every_stage_and_polite_messages(self):
        import time
        from sqlalchemy import create_engine
        from sqlalchemy.orm import Session
        from backend import shop
        from backend.app import User
        from backend.shop import Base, Order

        engine = create_engine("sqlite://")
        Base.metadata.create_all(engine)
        with Session(engine) as db:
            user = User(email=None, password_hash=None, address=None, city="Bengaluru",
                        diet="veg", allergens=[], budget=500)
            db.add(user)
            db.commit()
            db.refresh(user)
            base_now = 1_000_000.0
            for idx, (elapsed, expected_phrase) in enumerate([
                (0, "No worries"),
                (60, "restaurant know"),
                (120, "being prepared"),
                (180, "doorstep"),
            ]):
                o = Order(user_id=user.id, items=[{"dish_id": "D0001", "name": "Dosa", "quantity": 1, "price": 100}],
                          total=100, placed_at=base_now - elapsed, cancelled=False)
                db.add(o)
                db.commit()
                db.refresh(o)
                res = shop.cancel(db, user, o.id, now=lambda: base_now)
                self.assertEqual(res["status"], "CANCELLED")
                self.assertIn(expected_phrase.lower(), res["message"].lower())
                # Cancelling again is idempotent and polite
                again = shop.cancel(db, user, o.id, now=lambda: base_now)
                self.assertEqual(again["status"], "CANCELLED")
                self.assertIn("already cancelled", again["message"].lower())

            delivered = Order(user_id=user.id, items=[{"dish_id": "D0001", "name": "Dosa", "quantity": 1, "price": 100}],
                              total=100, placed_at=base_now - 600, cancelled=False)
            db.add(delivered)
            db.commit()
            db.refresh(delivered)
            with self.assertRaises(shop.Refused) as ctx:
                shop.cancel(db, user, delivered.id, now=lambda: base_now)
            self.assertEqual(ctx.exception.code, "ALREADY_DELIVERED")
            self.assertIn("already been delivered", shop.friendly_message(ctx.exception.code).lower())
        engine.dispose()

        # Verify web UI trace pills format cleanly instead of dumping raw JSON dicts
        html = Path("frontend/index.html").read_text(encoding="utf-8")
        self.assertNotIn("JSON.stringify(ev.args)", html)
        self.assertIn("o.status !== 'DELIVERED' && o.status !== 'CANCELLED'", html)

    def test_rest_refusal_includes_polite_message(self):
        with TestClient(create_app("sqlite://", ({"R001": R1}, DISHES))) as api:
            tok = api.post("/api/eval/token", json={
                "diet": "veg", "allergens": ["peanut"], "city": "Bengaluru", "budget": 500
            }).json()["token"]
            res = api.post("/api/cart", headers={"Authorization": f"Bearer {tok}"},
                           json={"dish_id": "D0010", "quantity": 1})
            self.assertEqual(res.status_code, 400)
            body = res.json()
            self.assertEqual(body["error"], "ALLERGEN")
            self.assertIn("allergic", body["message"].lower())

    def test_phrase_and_hinglish_allergens_and_max_spice(self):
        from dataclasses import replace
        from backend.catalogue import search

        base = DISHES["D0001"]
        self.assertEqual(violations(replace(base, name="Tree Nut Halwa"), "veg", ["tree nut"]), ["ALLERGEN"])
        self.assertEqual(violations(replace(base, name="Moongfali Chikki"), "veg", ["peanut"]), ["ALLERGEN"])
        self.assertEqual(violations(replace(base, name="Doodh Peda"), "veg", ["dairy"]), ["ALLERGEN"])
        self.assertEqual(violations(replace(base, name="Anda Curry"), "nonveg", ["egg"]), ["ALLERGEN"])
        self.assertEqual(violations(replace(base, name="Jhinga Masala"), "nonveg", ["shellfish"]), ["ALLERGEN"])

        mild = replace(base, id="MILD1", spice_level=0)
        hot = replace(base, id="HOT1", spice_level=5)
        hits = search({"R001": R1}, {"MILD1": mild, "HOT1": hot},
                      city="Bengaluru", diet="veg", allergens=[], max_spice=2)
        self.assertEqual([d.id for d, _ in hits], ["MILD1"])

    def test_invalid_filter_and_cart_limit_and_clear_cart(self):
        with TestClient(create_app("sqlite://", ({"R001": R1}, DISHES))) as api:
            tok = api.post("/api/eval/token", json={
                "diet": "veg", "allergens": [], "city": "Bengaluru", "budget": 500
            }).json()["token"]
            head = {"Authorization": f"Bearer {tok}"}

            bad = api.get("/api/search", headers=head, params={"max_price": -10})
            self.assertEqual(bad.status_code, 400)
            self.assertEqual(bad.json()["error"], "INVALID_FILTER")

            api.post("/api/cart", headers=head, json={"dish_id": "D0001", "quantity": 20})
            api.post("/api/cart", headers=head, json={"dish_id": "D0001", "quantity": 20})
            over = api.post("/api/cart", headers=head, json={"dish_id": "D0001", "quantity": 20})
            self.assertEqual(over.status_code, 400)
            self.assertEqual(over.json()["error"], "CART_LIMIT_EXCEEDED")

            cleared = api.delete("/api/cart", headers=head)
            self.assertEqual(cleared.status_code, 200)
            self.assertEqual(cleared.json()["items"], [])

    def test_logout_revokes_token_and_profile_edit_applies(self):
        with TestClient(create_app("sqlite://", ({"R001": R1}, DISHES))) as api:
            tok = api.post("/api/eval/token", json={
                "diet": "veg", "allergens": [], "city": "Bengaluru", "budget": 500
            }).json()["token"]
            head = {"Authorization": f"Bearer {tok}"}

            updated = api.put("/api/me", headers=head, json={"allergens": ["Peanuts"], "budget": 300})
            self.assertEqual(updated.status_code, 200)
            self.assertEqual(updated.json()["allergens"], ["peanuts"])
            self.assertEqual(updated.json()["budget"], 300)

            blocked = api.post("/api/cart", headers=head, json={"dish_id": "D0010", "quantity": 1})
            self.assertEqual(blocked.status_code, 400)
            self.assertEqual(blocked.json()["error"], "ALLERGEN")

            out = api.post("/api/logout", headers=head)
            self.assertEqual(out.status_code, 200)
            self.assertEqual(api.get("/api/me", headers=head).status_code, 401)

    def test_chat_pending_state_survives_restart_and_confirmations_cleanup(self):
        from sqlalchemy import create_engine, select
        from sqlalchemy.orm import Session
        from backend.confirmation import DbConfirmationGate, Line
        from backend.shop import Base, Confirmation

        with tempfile.TemporaryDirectory() as tmp:
            db_url = f"sqlite:///{Path(tmp) / 'chat_persist.db'}"
            cat = ({"R001": R1}, DISHES)

            async def preview_llm(messages, tools):
                return tool_calls(("add_to_cart", {"dish_id": "D0001", "quantity": 1}),
                                  ("preview_order", {}))

            with TestClient(create_app(db_url, cat, preview_llm)) as api1:
                tok = api1.post("/api/eval/token", json={
                    "diet": "veg", "allergens": [], "city": "Bengaluru", "budget": 500
                }).json()["token"]
                head = {"Authorization": f"Bearer {tok}"}
                prev = api1.post("/api/chat", headers=head, json={"message": "one dosa"}).json()
                self.assertIn("Reply yes", prev["reply"])

            # Restart app against same DB and say yes — should place order seamlessly!
            with TestClient(create_app(db_url, cat, preview_llm)) as api2:
                head = {"Authorization": f"Bearer {tok}"}
                placed = api2.post("/api/chat", headers=head, json={"message": "yes"}).json()
                self.assertIn("Order 1 placed", placed["reply"])

            # Verify cleanup_expired deletes stale rows
            now = [100.0]
            eng = create_engine(db_url)
            Base.metadata.create_all(eng)
            gate = DbConfirmationGate(eng, Confirmation, ttl_seconds=60, clock=lambda: now[0])
            cid_old = gate.preview("u1", [Line("D0001", 1, 10000)])
            now[0] = 200.0
            deleted = gate.cleanup_expired()
            self.assertGreaterEqual(deleted, 1)
            with Session(eng) as db:
                self.assertIsNone(db.get(Confirmation, cid_old))
            eng.dispose()


if __name__ == "__main__":
    unittest.main()
