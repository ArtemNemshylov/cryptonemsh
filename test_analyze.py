import io, tempfile, unittest, zipfile

import analyze, bot, scanner


class Metrics(unittest.TestCase):
    def test_curve_drawdown_and_downtime(self):
        m = analyze.curve([(0, 100), (60, 110), (4000, 99)], 300)
        self.assertAlmostEqual(m["max_dd"], 0.1)
        self.assertGreater(m["downtime_h"], 1)
        self.assertIsNone(m["sharpe"])

    def test_trade_stats_and_verdicts(self):
        m = analyze.trade_stats([2, -1] * 60)
        self.assertEqual((m["closed"], m["profit_factor"]), (120, 2))
        base = {**m, "halted": False, "return": 0.5, "days": 30, "max_dd": 0.1}
        self.assertEqual(analyze.verdict(base), "кандидат на глибшу перевірку")
        self.assertEqual(analyze.verdict({**base, "closed": 5}), "мало даних")
        self.assertEqual(analyze.verdict({**base, "net_closed": -1}), "мінус після витрат")


class Files(unittest.TestCase):
    def setUp(self):
        self.orig, self.tmp = bot.DATA, tempfile.TemporaryDirectory()
        bot.DATA = self.tmp.name

    def tearDown(self):
        bot.DATA = self.orig
        self.tmp.cleanup()

    def test_empty_folder(self):
        self.assertEqual(analyze.collect()["strategies"], [])

    def test_report_breakdowns_and_export(self):
        s = scanner.load()
        scanner.save(s)
        scanner.append("scan_trades.csv", ["utc", "strategy", "symbol", "action", "side", "price", "pnl", "reason"], [
            ["2026-01-01 10:00:00", "rsi", "X", "open", "long", "1", "", "signal"],
            ["2026-01-01 10:30:00", "rsi", "X", "close", "long", "1", "0.5", "rsi 50"],
            ["2026-01-01 11:00:00", "rsi", "Y", "close"]])               # truncated line
        _, text = analyze.write_report()
        self.assertIn("rsi 50", text)
        rsi = next(m for m in analyze.collect()["strategies"] if m["name"] == "rsi")
        self.assertEqual((rsi["closed"], rsi["avg_minutes"], rsi["by"]["hour"][0]["key"]), (1, 30, 10))
        names = zipfile.ZipFile(io.BytesIO(analyze.export_bytes())).namelist()
        self.assertIn("report.md", names)
        self.assertIn("scan_trades.csv", names)


if __name__ == "__main__":
    unittest.main()
