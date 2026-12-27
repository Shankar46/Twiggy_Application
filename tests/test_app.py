import unittest

from fastapi.testclient import TestClient

from backend.app import create_app
from backend.lifecycle import STATUSES, next_status

PROFILE = {"diet": "jain", "allergens": ["Peanuts "], "city": "Indore", "budget": 500}


class AppTest(unittest.TestCase):
    def setUp(self):
        self.api = TestClient(create_app("sqlite://"))

    def me(self, token):
        return self.api.get("/api/me", headers={"Authorization": f"Bearer {token}"})

    def eval_user(self, **changes):
        return self.api.post("/api/eval/token", json=PROFILE | changes).json()["token"]

    def test_eval_token_makes_fresh_isolated_users(self):
        a = self.me(self.eval_user()).json()
        b = self.me(self.eval_user(diet="veg")).json()
        self.assertNotEqual(a["id"], b["id"])
        self.assertEqual((a["diet"], b["diet"]), ("jain", "veg"))
        self.assertEqual(a["allergens"], ["peanuts"])

    def test_bad_profile_rejected(self):
        for change in ({"diet": "vegan"}, {"budget": 0}):
            r = self.api.post("/api/eval/token", json=PROFILE | change)
            self.assertEqual(r.status_code, 422)

    def test_bad_token_rejected(self):
        self.assertEqual(self.api.get("/api/me").status_code, 401)
        self.assertEqual(self.me("made-up").status_code, 401)

    def test_signup_and_login(self):
        body = PROFILE | {"email": "A@x.in", "password": "long-pass-1", "address": "1 MG Road"}
        self.assertEqual(self.api.post("/api/signup", json=body).status_code, 201)
        self.assertEqual(self.api.post("/api/signup", json=body).status_code, 409)
        ok = self.api.post("/api/login", json={"email": "a@x.in", "password": "long-pass-1"})
        self.assertEqual(self.me(ok.json()["token"]).json()["email"], "a@x.in")
        bad = self.api.post("/api/login", json={"email": "a@x.in", "password": "wrong"})
        self.assertEqual(bad.status_code, 401)


class LifecycleTest(unittest.TestCase):
    def test_full_path_and_terminal_state(self):
        seen = ["PLACED"]
        for _ in range(4):
            seen.append(next_status(seen[-1]))
        self.assertEqual(seen, STATUSES)
        self.assertEqual(next_status("DELIVERED"), "DELIVERED")




class DeployTest(unittest.TestCase):
    def test_database_url_and_health(self):
        from backend.app import database_url
        self.assertEqual(database_url("postgresql://u:p@h/db?sslmode=require"),
                         "postgresql+psycopg://u:p@h/db?sslmode=require")
        self.assertEqual(database_url("postgres://u:p@h/db"), "postgresql+psycopg://u:p@h/db")
        self.assertEqual(database_url("sqlite:///x.db"), "sqlite:///x.db")
        self.assertEqual(TestClient(create_app("sqlite://")).get("/health").json(), {"ok": True})


if __name__ == "__main__":
    unittest.main()
