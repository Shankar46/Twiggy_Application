import unittest
from dataclasses import replace

from backend.catalogue import Restaurant, search, to_dish, violations

R1 = Restaurant("R001", "Chaat Hub 1", "Bengaluru", "South Indian", 13.04221, 77.61355, 4.7, True)
COLS = "id,restaurant_id,name,veg_type,jain_friendly,spice_level,allergens,price,prep_minutes,rating"


def dish(line):
    return to_dish(dict(zip(COLS.split(","), line.split(","))))


ROWS = [dish(line) for line in (  # copied from dishes.csv
    "D0001,R001,Mysore Masala Dosa,veg,False,4,,343,10,4.1",
    "D0002,R001,Chettinad Chicken,nonveg,False,4,,286,18,3.3",
    "D0003,R001,Rava Upma,veg,True,1,gluten;tree_nut,343,10,4.6",
    "D0010,R001,Lemon Rice (Regular),veg,True,2,peanut,228,25,3.9",
)]
DISHES = {d.id: d for d in ROWS}


def ids(diet="nonveg", allergens=(), record=R1, **filters):
    found = search({"R001": record}, DISHES, city="Bengaluru", diet=diet,
                   allergens=allergens, **filters)
    return sorted(d.id for d, _ in found)


class CatalogueTest(unittest.TestCase):
    def test_peanut_spellings_are_blocked(self):
        for word in ("peanut", "Peanuts", " PEANUTS "):
            self.assertNotIn("D0010", ids(allergens=[word]))

    def test_nuts_blocks_both_kinds(self):
        self.assertEqual(ids(allergens=["nuts"]), ["D0001", "D0002"])
        self.assertNotIn("D0003", ids(allergens=["tree nuts"]))

    def test_diets(self):
        self.assertNotIn("D0002", ids("veg"))
        self.assertEqual(ids("jain"), ["D0003", "D0010"])

    def test_egg(self):
        egg = replace(DISHES["D0001"], veg_type="egg")
        self.assertEqual(violations(egg, "veg", []), ["DIET"])
        self.assertEqual(violations(egg, "eggetarian", []), [])
        self.assertEqual(violations(egg, "nonveg", ["eggs"]), ["ALLERGEN"])

    def test_closed_restaurant(self):
        self.assertEqual(ids(record=replace(R1, is_open=False)), [])

    def test_price_and_eta(self):
        self.assertEqual(ids(max_price=286), ["D0002", "D0010"])
        self.assertEqual(ids(max_eta=18), ["D0001", "D0002", "D0003"])  # user at the restaurant
        self.assertEqual(ids(max_eta=30, user_at=(13.2, 77.61355)), [])




class SearchByNameTest(unittest.TestCase):
    def test_dish_name_and_cuisine(self):
        self.assertEqual(ids(dish_name="rava upma"), ["D0003"])
        self.assertEqual(ids(dish_name="paneer biryani"), [])
        self.assertTrue(ids(cuisine="indian"))  # "South Indian" contains it


if __name__ == "__main__":
    unittest.main()
