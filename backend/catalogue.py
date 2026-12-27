"""Catalogue loading, search (M2) and allergen/diet guardrails (M5)."""
import csv
import math
import re
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

SPEED_KMPH = 20  # ASSUMPTION: the brief gives no travel speed
DIET_TYPES = {"veg": {"veg"}, "jain": {"veg"}, "eggetarian": {"veg", "egg"},
              "nonveg": {"veg", "egg", "nonveg"}}


@dataclass(frozen=True)
class Restaurant:  # description is left out on purpose: it can carry injections
    id: str
    name: str
    city: str
    cuisine: str
    lat: float
    lng: float
    rating: float
    is_open: bool


@dataclass(frozen=True)
class Dish:
    id: str
    restaurant_id: str
    name: str
    veg_type: str
    jain_friendly: bool
    spice_level: int
    allergens: frozenset
    price: int
    prep_minutes: int
    rating: float


def flag(value: str) -> bool:
    return {"true": True, "false": False}[value.strip().lower()]  # fail loudly


class Refused(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


KNOWN = {"tree_nut", "gluten", "peanut", "soy", "dairy", "egg", "shellfish"}  # all in dataset
SAME = {"groundnut": "peanut", "moongfali": "peanut", "mungfali": "peanut",
        "milk": "dairy", "lactose": "dairy", "butter": "dairy", "doodh": "dairy",
        "ghee": "dairy", "cheese": "dairy", "cream": "dairy", "paneer": "dairy",
        "yogurt": "dairy", "curd": "dairy", "dahi": "dairy", "makkhan": "dairy",
        "malai": "dairy", "wheat": "gluten", "atta": "gluten", "gehu": "gluten",
        "maida": "gluten", "flour": "gluten", "soya": "soy", "tofu": "soy",
        "edamame": "soy", "cashew": "tree_nut", "kaju": "tree_nut", "almond": "tree_nut",
        "badam": "tree_nut", "walnut": "tree_nut", "akhrot": "tree_nut",
        "pistachio": "tree_nut", "pista": "tree_nut", "hazelnut": "tree_nut",
        "pecan": "tree_nut", "prawn": "shellfish", "jhinga": "shellfish",
        "shrimp": "shellfish", "crab": "shellfish", "lobster": "shellfish",
        "anda": "egg", "ande": "egg"}
PHRASE_ALLERGENS = {
    ("tree", "nut"): "tree_nut",
    ("tree", "nuts"): "tree_nut",
    ("ground", "nut"): "peanut",
    ("ground", "nuts"): "peanut",
    ("pea", "nut"): "peanut",
    ("pea", "nuts"): "peanut",
    ("shell", "fish"): "shellfish",
}


def allergen_keys(words) -> set:
    """'Peanuts' -> peanut, 'tree nuts' -> tree_nut, 'nuts' -> both."""
    keys = set()
    for word in words:
        key = "_".join(word.lower().replace("-", " ").split()).rstrip("s")
        key = SAME.get(key, key)
        keys |= {"peanut", "tree_nut"} if key == "nut" else {key} - {""}
    return keys


def violations(dish: Dish, diet: str, allergens) -> list:
    found = []
    blocked = allergen_keys(allergens)
    if blocked - KNOWN:  # cannot verify safety, so refuse
        raise Refused("UNKNOWN_ALLERGEN")
    has = allergen_keys(dish.allergens) | ({"egg"} if dish.veg_type == "egg" else set())
    words = re.findall(r"[a-z]+", dish.name.lower())
    has |= allergen_keys(w for w in words if allergen_keys([w]) <= KNOWN)
    for a, b in zip(words, words[1:]):
        if (a, b) in PHRASE_ALLERGENS:
            has.add(PHRASE_ALLERGENS[(a, b)])
    if blocked & has:
        found.append("ALLERGEN")
    if dish.veg_type not in DIET_TYPES[diet] or (diet == "jain" and not dish.jain_friendly):
        found.append("DIET")
    return found


def read(path: Path) -> list:
    with open(path, encoding="utf-8-sig", newline="") as f:
        return [{k: v.strip() for k, v in row.items()} for row in csv.DictReader(f)]


def to_restaurant(r) -> Restaurant:
    return Restaurant(r["id"], r["name"], r["city"], r["cuisine"], float(r["lat"]),
                      float(r["lng"]), float(r["rating"]), flag(r["is_open"]))


def to_dish(d) -> Dish:
    return Dish(d["id"], d["restaurant_id"], d["name"], d["veg_type"], flag(d["jain_friendly"]),
                int(d["spice_level"]), frozenset(filter(None, d["allergens"].split(";"))),
                int(d["price"]), int(d["prep_minutes"]), float(d["rating"]))


def load(folder=None):
    folder = Path(folder) if folder is not None else Path(__file__).resolve().parent.parent / "dataset"
    restaurants = {r.id: r for r in map(to_restaurant, read(folder / "restaurants.csv"))}
    dishes = {d.id: d for d in map(to_dish, read(folder / "dishes.csv"))}
    return restaurants, dishes


def city_centre(restaurants, city):
    """ASSUMPTION: until addresses are geocoded, the user is at the city's mean point."""
    points = [(r.lat, r.lng) for r in restaurants.values() if r.city.lower() == city.lower()]
    if not points:
        raise ValueError("UNKNOWN_CITY")
    return tuple(sum(axis) / len(points) for axis in zip(*points))


def eta_minutes(dish: Dish, restaurant: Restaurant, user_at) -> int:
    lat1, lng1, lat2, lng2 = map(math.radians, (restaurant.lat, restaurant.lng, *user_at))
    h = (math.sin((lat2 - lat1) / 2) ** 2
         + math.cos(lat1) * math.cos(lat2) * math.sin((lng2 - lng1) / 2) ** 2)
    km = 2 * 6371 * math.asin(math.sqrt(h))
    return dish.prep_minutes + math.ceil(km / SPEED_KMPH * 60)


def search(restaurants, dishes, *, city, diet, allergens, cuisine=None, max_price=None,
           min_rating=None, max_eta=None, min_spice=None, max_spice=None, user_at=None,
           restaurant=None, dish_name=None, veg_only=False) -> list:
    """Safe dishes from open restaurants, as (dish, eta), best rated first."""
    if ((max_price is not None and max_price <= 0)
            or (max_eta is not None and max_eta < 0)
            or (min_rating is not None and not 0 <= min_rating <= 5)
            or (min_spice is not None and not 0 <= min_spice <= 5)
            or (max_spice is not None and not 0 <= max_spice <= 5)):
        raise Refused("INVALID_FILTER")
    user_at = user_at or city_centre(restaurants, city)
    results = []
    for d in dishes.values():
        r = restaurants[d.restaurant_id]
        eta = eta_minutes(d, r, user_at)
        if (r.city.lower() != city.lower() or not r.is_open or violations(d, diet, allergens)
                or (veg_only and d.veg_type != "veg")
                or (restaurant and restaurant.lower() not in r.name.lower())
                or (cuisine and cuisine.lower() not in r.cuisine.lower())
                or (dish_name and not all(w in d.name.lower() for w in dish_name.lower().split()))
                or (max_price is not None and d.price > max_price)
                or (min_rating is not None and r.rating < min_rating)
                or (min_spice is not None and d.spice_level < min_spice)
                or (max_spice is not None and d.spice_level > max_spice)
                or (max_eta is not None and eta > max_eta)):
            continue
        results.append((d, eta))
    return sorted(results, key=lambda x: (-x[0].rating, x[1], x[0].id))


if __name__ == "__main__":  # report on the real files
    restaurants, dishes = load()
    print("restaurants:", len(restaurants), "dishes:", len(dishes))
    print("closed:", sum(not r.is_open for r in restaurants.values()))
    print("cities:", sorted({r.city for r in restaurants.values()}))
    print("veg_type:", dict(Counter(d.veg_type for d in dishes.values())))
    print("allergens:", dict(Counter(a for d in dishes.values() for a in d.allergens)))
