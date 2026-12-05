import os, unittest

from fastapi.testclient import TestClient

import scanner, test_bot, web


class Web(test_bot.EndToEnd):
    test_backtest_runs = None  # already covered in test_bot

    def setUp(self):
        super().setUp()
        os.environ["ADMIN_PASSWORD"] = "test-only"
        self.client = TestClient(web.app)

    def test_auth_required(self):
        self.assertEqual(self.client.get("/api/state").status_code, 401)
        self.assertEqual(self.client.get("/", auth=("admin", "nope")).status_code, 401)
        os.environ["ADMIN_PASSWORD"] = ""
        self.assertEqual(self.client.get("/", auth=("admin", "")).status_code, 503)

    def test_state_and_page(self):
        auth = ("admin", "test-only")
        self.assertEqual(self.client.get("/api/state", auth=auth).json()["strategies"], [])
        s = web.bot.load()
        web.bot.tick(s)
        d = self.client.get("/api/state", auth=auth).json()
        self.assertEqual(len(d["strategies"]), 10)
        self.assertFalse(d["stale"])
        self.assertTrue(d["trades"])
        self.assertEqual(len(d["strategies"][0]["history"]), 1)
        self.assertIn("Paper", self.client.get("/", auth=auth).text)

    def test_scan_endpoint(self):
        auth = ("admin", "test-only")
        self.assertEqual(self.client.get("/api/scan").status_code, 401)
        s = scanner.load()
        s["prices"] = {"XUSDT": 11.0}
        scanner.open_position(s["books"]["rsi"], "XUSDT", 1, 10.0, 0, s["prices"], 6)
        scanner.save(s)
        books = {b["name"]: b for b in self.client.get("/api/scan", auth=auth).json()["books"]}
        self.assertEqual(len(books), 3)
        self.assertGreater(books["rsi"]["positions"][0]["pnl"], 0)

    def test_analysis_and_export(self):
        auth = ("admin", "test-only")
        web.bot.tick(web.bot.load())
        for url in ("/api/analysis", "/api/export"):
            self.assertEqual(self.client.get(url).status_code, 401)
        self.assertEqual(len(self.client.get("/api/analysis", auth=auth).json()["strategies"]), 10)
        self.assertEqual(self.client.get("/api/export", auth=auth).content[:2], b"PK")


if __name__ == "__main__":
    unittest.main()
