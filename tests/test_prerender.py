"""Tests for prerender.py, which writes today's rates into the pages at deploy. Run with:  python -m unittest discover -s tests -v"""
import json, shutil, sys, tempfile, unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT))
import prerender  # noqa: E402

RATES = {"updated_at": "2026-12-18T01:08:31Z", "demo": False, "rates": [
    {"institution": "BMO", "product": "5-year fixed", "rate": 4.59, "stale": False},
    {"institution": "CIBC", "product": "5-year fixed", "rate": 4.59, "stale": False},
    {"institution": "TD Canada Trust", "product": "5-year fixed", "rate": 5.245, "stale": True},
    {"institution": "TD Canada Trust", "product": "1-year GIC", "rate": 3.0, "stale": False},
    {"institution": "BMO", "product": "1-year GIC", "rate": 3.5, "stale": False},
]}


class Prerender(unittest.TestCase):
    def setUp(self):
        self.site = Path(tempfile.mkdtemp())
        for f in ("site.js", "index.html", "5-year-fixed-mortgage-rates.html", "1-year-gic-rates.html", "td-mortgage-rates.html", "about.html"):
            shutil.copy(ROOT / f, self.site / f)
        (self.site / "rates.json").write_text(json.dumps(RATES))

    def tearDown(self):
        shutil.rmtree(self.site)

    def read(self, f):
        return (self.site / f).read_text()

    def test_formats_like_site_js(self):
        self.assertEqual(prerender.pct(4.59), "4.59%")
        self.assertEqual(prerender.pct(5.245), "5.245%")
        self.assertEqual(prerender.pct(4.6), "4.60%")
        self.assertEqual(prerender.ordinal(21), "21st")
        self.assertEqual(prerender.ordinal(12), "12th")
        self.assertEqual(prerender.updated_text("2026-12-18T01:08:31Z"), "Last updated Dec 17, 2026, 8:08 p.m. Toronto time")

    def test_rate_type_page(self):
        self.assertEqual(prerender.prerender(self.site), 4)
        s = self.read("5-year-fixed-mortgage-rates.html")
        self.assertNotIn("Loading rates…", s)
        self.assertNotIn("These are sample numbers", s)
        self.assertIn("(from 4.59%) | What's the rate?</title>", s)
        self.assertIn('content="Lowest 5-year fixed rate on Dec 17, 2026: 4.59% at BMO, CIBC, of 3 lenders. ', s)
        self.assertIn('<a href="td-mortgage-rates.html">TD Canada Trust</a>', s)
        self.assertIn("<td class=\"rk\">1</td>", s)
        self.assertEqual(s.count('<td class="rk">1</td>'), 2)  # tie shares the rank
        self.assertIn('<td class="rk">3</td>', s)
        self.assertIn('id="stalenote">', s)  # a stale rate shows the note
        g = self.read("1-year-gic-rates.html")
        self.assertIn("(up to 3.50%)", g)
        self.assertIn("Highest 1-year GIC rate on Dec 17, 2026: 3.50% at BMO", g)

    def test_lender_and_home_pages(self):
        prerender.prerender(self.site)
        td = self.read("td-mortgage-rates.html")
        self.assertIn("3rd lowest of 3 lenders. Lowest: 4.59%", td)
        self.assertIn('<section id="depsec">', td)
        self.assertIn("2nd highest of 2. Highest: 3.50%", td)
        self.assertIn('content="TD Canada Trust on Dec 17, 2026: 5-year fixed 5.245%, 1-year GIC 3.00%. ', td)
        home = self.read("index.html")
        self.assertIn("Lowest today: 4.59%</small>", home)
        self.assertIn("Lowest rates on Dec 17, 2026: 5-year fixed 4.59%.", home)
        self.assertEqual(self.read("about.html"), (ROOT / "about.html").read_text())  # other pages untouched

    def test_demo_rates_are_left_alone(self):
        (self.site / "rates.json").write_text(json.dumps(dict(RATES, demo=True)))
        self.assertEqual(prerender.prerender(self.site), 0)


if __name__ == "__main__":
    unittest.main()
