import tempfile, unittest

import bot, scanner

NOW = 1_800_000_000 // 3600 * 3600 + 10      # just after a full hour


def series(n, price=lambda i: 100.0, volume=lambda i: 10.0, end=NOW // 300 * 300):
    return [(end - (n - i) * 300, price(i) * 1.001, price(i) * 0.999, price(i), volume(i)) for i in range(n)]


class Signals(unittest.TestCase):
    def test_breakout_needs_volume(self):
        up = lambda i: 105.0 if i == 59 else 100.0
        self.assertEqual(scanner.breakout_signal(series(60, up)), 0)
        self.assertEqual(scanner.breakout_signal(series(60, up, lambda i: 50 if i == 59 else 10)), 1)

    def test_rsi_extremes(self):
        self.assertEqual(scanner.rsi_signal(series(30, lambda i: 100 - i)), 1)
        self.assertEqual(scanner.rsi_signal(series(30, lambda i: 100 + i)), -1)

    def test_rotation_picks_both_ends(self):
        market = {f"C{k}": series(60, lambda i, k=k: 100 + (k - 4) * i * 0.01) for k in range(9)}
        t = scanner.rotation_targets(market)
        self.assertEqual((t["C8"], t["C0"], len(t)), (1, -1, 6))


class Book(unittest.TestCase):
    def test_round_trip_cost_and_stats(self):
        b = scanner.new_book()
        scanner.open_position(b, "X", 1, 100, 0, {"X": 100}, 6)
        e = scanner.close_position(b, "X", 100, 1, "test")
        self.assertLess(e["pnl"], 0)
        self.assertAlmostEqual(b["cash"], 100 + e["pnl"])
        self.assertEqual(b["stats"]["X"]["trades"], 1)

    def test_slots_cap_exposure(self):
        b, prices = scanner.new_book(), {f"C{i}": 10.0 for i in range(9)}
        for s in prices:
            scanner.open_position(b, s, 1, 10.0, 0, prices, 6)
        self.assertEqual(len(b["positions"]), 6)
        self.assertLessEqual(sum(p["qty"] * 10 for p in b["positions"].values()), 100)

    def test_stop_and_account_halt(self):
        b = scanner.new_book()
        scanner.open_position(b, "X", -1, 100, 0, {"X": 100}, 6)
        self.assertEqual(scanner.check_exits("breakout", b, {"X": 102}, 1)[0]["reason"], "stop")
        b["cash"] = 79
        scanner.check_exits("breakout", b, {}, 2)
        self.assertTrue(b["halted"])
        self.assertIsNone(scanner.open_position(b, "Y", 1, 1, 3, {"Y": 1}, 6))


class EndToEnd(unittest.TestCase):
    def setUp(self):
        self.orig = (scanner.tickers, scanner.klines, bot.DATA)
        self.market = {f"C{k}USDT": series(60, lambda i, k=k: 100 + (k - 4) * i * 0.05) for k in range(9)}
        scanner.tickers = lambda: {s: {"symbol": s, "lastPrice": str(c[-1][3]), "turnover24h": "1",
                                       "fundingRate": "0.0001", "nextFundingTime": str((NOW + 3600) * 1000)}
                                   for s, c in self.market.items()}
        scanner.klines = lambda s, bars, end=None: self.market[s]
        self.tmp = tempfile.TemporaryDirectory()
        bot.DATA = self.tmp.name

    def tearDown(self):
        scanner.tickers, scanner.klines, bot.DATA = self.orig
        self.tmp.cleanup()

    def test_tick_funding_persist_and_simulate(self):
        s = scanner.load()
        scanner.tick(s, NOW)
        s = scanner.load()
        self.assertEqual(len(s["books"]["rotation"]["positions"]), 6)
        scanner.tick(s, NOW + 5)
        self.assertEqual(len(s["books"]["rotation"]["positions"]), 6)
        scanner.tick(s, NOW + 3700)
        self.assertNotEqual(s["books"]["rotation"]["funding"], 0)
        books, _ = scanner.simulate(self.market, 0)
        self.assertEqual(set(books), set(scanner.STRATEGIES))


if __name__ == "__main__":
    unittest.main()
