import unittest

from backend.confirmation import ConfirmationError, ConfirmationGate, Line

CART = [Line("d1", 2, 15000)]


class GateTest(unittest.TestCase):
    def setUp(self):
        self.now = 0
        self.gate = ConfirmationGate(ttl_seconds=60, clock=lambda: self.now)

    def refused(self, code, *args, **kwargs):
        with self.assertRaises(ConfirmationError) as ctx:
            self.gate.consume(*args, **kwargs)
        self.assertEqual(ctx.exception.code, code)

    def test_valid_id_works_once(self):
        cid = self.gate.preview("u1", CART)
        self.gate.consume(cid, "u1", CART)
        self.refused("UNKNOWN_CONFIRMATION", cid, "u1", CART)

    def test_made_up_id(self):
        self.refused("UNKNOWN_CONFIRMATION", "yes", "u1", CART)

    def test_other_user_cannot_use_it(self):
        cid = self.gate.preview("u1", CART)
        self.refused("UNKNOWN_CONFIRMATION", cid, "u2", CART)
        self.gate.consume(cid, "u1", CART)

    def test_expiry(self):
        cid = self.gate.preview("u1", CART)
        self.now = 60
        self.refused("EXPIRED", cid, "u1", CART)

    def test_cart_edit_after_preview(self):
        cid = self.gate.preview("u1", CART)
        self.refused("CART_CHANGED", cid, "u1", [Line("d1", 3, 15000)])

    def test_exactly_2000_needs_no_second_yes(self):
        cart = [Line("d1", 1, 200000)]
        self.gate.consume(self.gate.preview("u1", cart), "u1", cart)

    def test_above_2000_needs_second_yes(self):
        cart = [Line("d1", 1, 200001)]
        cid = self.gate.preview("u1", cart)
        self.refused("HIGH_VALUE_NEEDS_SECOND_YES", cid, "u1", cart)
        self.gate.consume(cid, "u1", cart, high_value_confirmed=True)

    def test_empty_cart(self):
        with self.assertRaises(ConfirmationError):
            self.gate.preview("u1", [])


if __name__ == "__main__":
    unittest.main()
