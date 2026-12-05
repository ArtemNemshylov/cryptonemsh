import tempfile, time, unittest
import bot

PRICES = [100 + 10 * __import__("math").sin(i / 7) + i * 0.05 for i in range(500)]


class Account(unittest.TestCase):
    def test_long_round_trip_costs_money_at_flat_price(self):
        a = bot.new_account()
        bot.trade_to(a, 1, 100, "spot")
        self.assertGreaterEqual(a["cash"], 0)
        bot.trade_to(a, 0, 100, "spot")
        self.assertAlmostEqual(bot.equity(a, 100), 100 - 0.24, delta=0.01)

    def test_short_profits_when_price_falls(self):
        a = bot.new_account()
        bot.trade_to(a, -1, 100, "linear")
        self.assertAlmostEqual(bot.equity(a, 90), 110, delta=0.2)

    def test_spot_never_shorts_and_leverage_is_capped(self):
        a = bot.new_account()
        bot.trade_to(a, -1, 100, "spot")
        self.assertEqual(a["qty"], 0)
        bot.trade_to(a, 5, 100, "linear")
        self.assertLessEqual(a["qty"] * 100, 100)

    def test_funding_sign(self):
        a = bot.new_account()
        bot.trade_to(a, 1, 100, "linear")
        before = a["cash"]
        bot.apply_funding(a, 0.001, 100)
        self.assertLess(a["cash"], before)
        bot.trade_to(a, -1, 100, "linear")
        before = a["cash"]
        bot.apply_funding(a, 0.001, 100)
        self.assertGreater(a["cash"], before)

    def test_stop_halts_account_for_good(self):
        a = bot.new_account()
        bot.step(a, 1, 100, "linear")
        bot.step(a, 1, 75, "linear")
        self.assertTrue(a["halted"])
        self.assertEqual(a["qty"], 0)
        self.assertFalse(bot.step(a, -1, 75, "linear"))

    def test_unchanged_signal_does_not_trade(self):
        a = bot.new_account()
        bot.step(a, 1, 100, "spot")
        bot.step(a, 1, 105, "spot")
        self.assertEqual(a["trades"], 1)


class Signals(unittest.TestCase):
    def test_no_lookahead_and_bounds(self):
        for name, (_, _, signal) in bot.STRATEGIES.items():
            full, part = signal(PRICES), signal(PRICES[:400])
            self.assertEqual(full[:400], part, name)
            self.assertTrue(all(-1 <= w <= 1 for w in full), name)


class EndToEnd(unittest.TestCase):
    """Fake exchange: checks tick(), state file, report and backtest without network."""

    def setUp(self):
        self.orig = (bot.candles, bot.price, bot.funding_since, bot.DATA)
        now = int(time.time())
        bot.candles = lambda m, tf, n: [(now - (500 - i) * bot.TF[tf], p) for i, p in enumerate(PRICES)][-n:]
        bot.price = lambda m: PRICES[-1]
        bot.funding_since = lambda start: []
        self.tmp = tempfile.TemporaryDirectory()
        bot.DATA = self.tmp.name

    def tearDown(self):
        bot.candles, bot.price, bot.funding_since, bot.DATA = self.orig
        self.tmp.cleanup()

    def test_tick_persists_and_second_tick_is_idle(self):
        s = bot.load()
        bot.tick(s)
        trades = {n: a["trades"] for n, a in s["accounts"].items()}
        s = bot.load()
        bot.tick(s)
        self.assertEqual(len(s["accounts"]), 10)
        self.assertEqual(trades, {n: a["trades"] for n, a in s["accounts"].items()})
        self.assertIn("01_hold_benchmark", bot.report(s))

    def test_backtest_runs(self):
        bot.backtest()


if __name__ == "__main__":
    unittest.main()
