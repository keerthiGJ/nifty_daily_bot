import unittest
from bot import costs


class TestCosts(unittest.TestCase):
    def test_paper_fill_spread(self):
        px = costs.paper_fill_price(100.0, "BUY", slippage_points=1.0, spread_points=0.5, volatility_multiplier=2.0)
        self.assertEqual(px, 102.0)  # 1 + 1.0
    def test_net_pnl(self):
        g, c, n = costs.net_trade_pnl(100.0, 102.0, 10, charges_enabled=False)
        self.assertEqual(g, 20.0)
        self.assertEqual(c, 0.0)
        self.assertEqual(n, 20.0)


if __name__ == "__main__":
    unittest.main(verbosity=2)