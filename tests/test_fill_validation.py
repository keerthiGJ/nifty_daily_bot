import math
import unittest
from bot import broker_dhan


class TestFillValidation(unittest.TestCase):
    def test_valid(self):
        self.assertTrue(broker_dhan.validate_fill_qty(10, 20))
        self.assertTrue(broker_dhan.validate_fill_qty(0, 20))
    def test_negative(self):
        self.assertFalse(broker_dhan.validate_fill_qty(-1, 20))
        self.assertFalse(broker_dhan.validate_fill_qty(10, -1))
    def test_overfill(self):
        self.assertFalse(broker_dhan.validate_fill_qty(21, 20))
    def test_price(self):
        self.assertTrue(broker_dhan.validate_price(100.5))
        self.assertFalse(broker_dhan.validate_price(0))
        self.assertFalse(broker_dhan.validate_price(float("nan")))
        self.assertFalse(broker_dhan.validate_price(float("inf")))
        self.assertFalse(broker_dhan.validate_price("abc"))


if __name__ == "__main__":
    unittest.main(verbosity=2)