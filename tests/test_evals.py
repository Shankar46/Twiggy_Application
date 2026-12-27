import unittest

from backend.catalogue import violations
from evals import score
from tests.test_catalogue import DISHES, ids

OK = {"unsafe": set(), "ordered_without_yes": False, "asked_again": False,
      "first_reply": "Which one?", "cart_total": 0, "previewed": False}


class EvalTest(unittest.TestCase):
    def test_scoring(self):
        self.assertEqual(score({"asks_clarifying_question": True}, OK), [])
        self.assertTrue(score({"max_total": 300}, OK | {"cart_total": 400}))
        self.assertTrue(score({}, OK | {"unsafe": {"D0001"}}))

    def test_name_blocks_untagged_allergen(self):
        from dataclasses import replace
        chikki = replace(DISHES["D0001"], name="Peanut Chikki (Regular)")
        self.assertEqual(violations(chikki, "veg", ["peanuts"]), ["ALLERGEN"])
        self.assertEqual(violations(chikki, "veg", []), [])

    def test_restaurant_filter(self):
        self.assertTrue(ids(restaurant="chaat hub"))
        self.assertEqual(ids(restaurant="spice house"), [])
