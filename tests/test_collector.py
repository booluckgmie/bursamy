import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from scraper import collect

FIX = Path(__file__).parent / "fixtures"


def fixture(name):
    return (FIX / name).read_text(encoding="utf-8", errors="replace")


class Parsers(unittest.TestCase):
    def test_listing_rows(self):
        rows = collect.parse_listing(fixture("newsroom_page.html"))
        self.assertEqual(len(rows), 20)
        first = rows[0]
        self.assertEqual(first["id"], "2639791")
        self.assertEqual(first["published_date"], "2026-12-23")
        self.assertEqual(first["year"], 2026)
        self.assertEqual(first["url"], "https://bursa.listedcompany.com/news.html/id/2639791")
        self.assertIn("Employees Provident Fund", first["title"])
        self.assertEqual(len({r["id"] for r in rows}), 20)

    def test_year_page_filtered_by_category(self):
        rows = collect.parse_listing(fixture("year_2025_cat10820.html"))
        self.assertEqual(len(rows), 4)
        self.assertTrue(all(r["published_date"].startswith("2025") for r in rows))

    def test_pager_offsets(self):
        offs = collect.skip_offsets(fixture("newsroom_page.html"))
        self.assertEqual(offs[0], 20)
        self.assertEqual(offs[-1], 3480)

    def test_detail_shareholding(self):
        d = collect.parse_detail(fixture("detail_shareholding.html"))
        self.assertIn("Employees Provident Fund", d["title"])
        self.assertIn("Particulars of substantial Securities Holder", d["body_text"])
        self.assertNotIn("<", d["body_text"])
        self.assertNotIn("rownum", d["body_text"])          # inline <script> is dropped

    def test_detail_quarterly(self):
        d = collect.parse_detail(fixture("detail_quarterly.html"))
        self.assertIn("SUMMARY OF KEY FINANCIAL INFORMATION", d["body_text"])
        self.assertIsInstance(d["attachments"], list)

    def test_not_an_article(self):
        self.assertIsNone(collect.parse_detail("<html><body><main>Welcome</main></body></html>"))

    def test_hashes_depend_on_attachments(self):
        a = {"body_text": "x", "attachments": [{"url": "u1"}]}
        b = {"body_text": "x", "attachments": [{"url": "u2"}]}
        self.assertEqual(collect.hashes(a)[0], collect.hashes(b)[0])
        self.assertNotEqual(collect.hashes(a)[1], collect.hashes(b)[1])


class FakeClient:
    """Answers list and detail paths from a dict; records every request."""
    def __init__(self, listing, details):
        self.listing, self.details, self.calls = listing, details, []

    def get(self, path):
        path = path.replace(collect.BASE, "")
        self.calls.append(path)
        if path.startswith("/newsroom.html/year/"):
            return self._resp(self._rows(self.listing))
        if path.startswith("/newsroom.html/cat/"):
            return self._resp(self._rows([]))
        nid = path.rsplit("/", 1)[-1]
        if nid in self.details and self.details[nid] is not None:
            return self._resp(f'<h2>T {nid}</h2><div class="news_body">{self.details[nid]}</div>')
        return SimpleNamespace(status_code=404, text="not found")

    @staticmethod
    def _resp(html):
        return SimpleNamespace(status_code=200, text=html)

    @staticmethod
    def _rows(items):
        return "<table>" + "".join(
            f'<tr><td><div class="ir_newsDate_all">{d}</div></td><td><div class="ir_newsTitle_all">'
            f'<a href="/news.html/id/{i}">Title {i}</a></div></td></tr>' for i, d in items) + "</table>"


class Lifecycle(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        collect.DATA = Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)

    def run_year(self, listing, details, **kw):
        events = []
        st = collect.process_year(FakeClient(listing, details), 2026, events, kw.get("since"), kw.get("all", False))
        return st, events, json.loads((collect.DATA / "notices" / "2026.json").read_text(encoding="utf-8"))

    def test_create_then_edit_keeps_old_version(self):
        L = [("1", "01 Dec 2026"), ("2", "02 Dec 2026")]
        st, ev, recs = self.run_year(L, {"1": "first text", "2": "other"})
        self.assertEqual(st["created"], 2)
        st, ev, recs = self.run_year(L, {"1": "EDITED text", "2": "other"}, all=True)
        self.assertEqual((st["updated"], [e["event_type"] for e in ev]), (1, ["notice.updated"]))
        rec = next(r for r in recs if r["id"] == "1")
        self.assertIn("EDITED", rec["body_text"])
        self.assertEqual(len(rec["versions"]), 1)
        self.assertIn("first text", rec["versions"][0]["body_text"])      # superseded text survives

    def test_retraction_is_captured_with_http_status(self):
        L = [(str(i), "01 Dec 2026") for i in range(1, 11)]
        self.run_year(L, {str(i): "t" for i in range(1, 11)})
        st, ev, recs = self.run_year(L[:-1], {str(i): "t" for i in range(1, 10)})   # id 10 leaves the list, page is 404
        self.assertEqual(st["removed"], 1)
        gone = next(r for r in recs if r["id"] == "10")
        self.assertFalse(gone["listed"])
        self.assertEqual(gone["removal_check"]["http_status"], 404)
        self.assertEqual(ev[0]["event_type"], "notice.removed")
        self.assertIn("body_text", gone)                                     # nothing is deleted

    def test_removed_item_that_returns_is_restored(self):
        L = [(str(i), "01 Dec 2026") for i in range(1, 11)]
        d = {str(i): "t" for i in range(1, 11)}
        self.run_year(L, d)
        self.run_year(L[:-1], d)
        st, ev, recs = self.run_year(L, d)
        self.assertEqual(st["restored"], 1)
        self.assertTrue(next(r for r in recs if r["id"] == "10")["listed"])

    def test_empty_listing_never_means_mass_retraction(self):
        L = [("1", "01 Dec 2026"), ("2", "02 Dec 2026")]
        self.run_year(L, {"1": "a", "2": "b"})
        with self.assertRaisesRegex(RuntimeError, "listing is empty"):
            self.run_year([], {})
        recs = json.loads((collect.DATA / "notices" / "2026.json").read_text(encoding="utf-8"))
        self.assertTrue(all(r["listed"] for r in recs))

    def test_a_vanishing_majority_is_a_broken_listing(self):
        L = [(str(i), "01 Dec 2026") for i in range(1, 21)]
        self.run_year(L, {str(i): "t" for i in range(1, 21)})
        with self.assertRaisesRegex(RuntimeError, "vanished at once"):
            self.run_year(L[:5], {})


class Blocking(unittest.TestCase):
    """Bursa's bot protection answers 202 + x-amzn-waf-action: challenge with an empty body."""
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        collect.DATA = Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)

    @staticmethod
    def challenge():
        return SimpleNamespace(status_code=202, text="", headers={"x-amzn-waf-action": "challenge"})

    def test_challenge_is_detected_and_not_retried(self):
        calls = []
        c = collect.Client(delay=0)
        c.s = SimpleNamespace(headers=SimpleNamespace(update=lambda *_: None),
                              get=lambda url, timeout=0: (calls.append(url), self.challenge())[1])
        with self.assertRaises(collect.Blocked):
            c.get("/newsroom.html/year/2026")
        self.assertEqual(len(calls), 1)          # no retries: don't hammer a site that said no

    def test_normal_page_is_not_a_challenge(self):
        ok = SimpleNamespace(status_code=200, text="x", headers={})
        self.assertFalse(collect.is_waf_challenge(ok))

    def run_main(self):
        orig = collect.Client
        collect.Client = lambda delay=0.6: SimpleNamespace(get=lambda path: (_ for _ in ()).throw(collect.Blocked("blocked")))
        try:
            return collect.main(["--years", "2026"])
        finally:
            collect.Client = orig

    def test_blocked_run_exits_zero_and_keeps_last_success(self):
        (collect.DATA).mkdir(exist_ok=True)
        (collect.DATA / "health.json").write_text(json.dumps({"ok": True, "last_success_at": "2026-12-23T00:00:00+00:00"}))
        self.assertEqual(self.run_main(), 0)
        h = json.loads((collect.DATA / "health.json").read_text())
        self.assertTrue(h["blocked"])
        self.assertFalse(h["ok"])
        self.assertEqual(h["last_success_at"], "2026-12-23T00:00:00+00:00")

    def test_repeated_block_does_not_rewrite_health(self):
        self.run_main()
        first = (collect.DATA / "health.json").read_text()
        self.run_main()
        self.assertEqual((collect.DATA / "health.json").read_text(), first)   # no commit churn while blocked


class Freshness(unittest.TestCase):
    NOW = __import__("datetime").datetime(2026, 12, 25, 12, 0, tzinfo=__import__("datetime").timezone.utc)

    def check(self, health):
        from scraper import check_freshness
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "health.json"
            if health is not None:
                p.write_text(json.dumps(health))
            return check_freshness.main(p, self.NOW)

    def test_recent_success_is_green_even_while_blocked(self):
        self.assertEqual(self.check({"blocked": True, "last_success_at": "2026-12-25T00:00:00+00:00"}), 0)

    def test_no_success_for_over_36_hours_is_red(self):
        self.assertEqual(self.check({"blocked": True, "problems": ["x"], "last_success_at": "2026-12-23T12:00:00+00:00"}), 1)

    def test_missing_or_never_succeeded_is_red(self):
        self.assertEqual(self.check(None), 1)
        self.assertEqual(self.check({"ok": False}), 1)


if __name__ == "__main__":
    unittest.main()
