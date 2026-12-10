"""Automated tests for scraper.py. Run with:  python -m unittest discover -s tests -v

The pages in tests/fixtures are trimmed copies of each bank's real rate section (October 2026),
so these tests check the scraper against the layouts the banks actually use."""
import json, os, sys, tempfile, unittest
from datetime import date, timedelta
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import scraper  # noqa: E402
from bs4 import BeautifulSoup  # noqa: E402

FIX = HERE / "fixtures"
PAGES = {
    "https://bmo.example/rates": (FIX / "bmo.html").read_text(),
    "https://cibc.example/rates": (FIX / "cibc.html").read_text(),
    "https://eq.example/rates": (FIX / "eq.html").read_text(),
}
LENDERS = """
- name: BMO
  url: https://bmo.example/rates
  mode: static
  rates:
    - product: 3-year fixed
      label: "3 year fixed (closed)"
    - product: 5-year fixed
      label: "5 year Smart Fixed (closed)"
    - product: 5-year variable
      label: "5 year Variable (closed)"
- name: CIBC
  url: https://cibc.example/rates
  mode: static
  rates:
    - product: 3-year fixed
      label: "3-year fixed"
    - product: 5-year fixed
      label: "5-year fixed"
    - product: 5-year variable
      label: "5 years"
      after: "CIBC Variable Flex Mortgage"
      nth: 2
- name: EQ Bank
  url: https://eq.example/rates
  mode: static
  rates:
    - product: 3-year fixed
      label: "Standard Mortgage Rate (Closed)"
      column: "3 Year Fixed"
    - product: 5-year fixed
      label: "Standard Mortgage Rate (Closed)"
      column: "5 Year Fixed"
    - product: 5-year variable
      label: "Standard Mortgage Rate (Closed)"
      column: "5 Year Adjustable"
      prime_label: "Equitable Prime Rate (P)"
"""
BOC = {"rate": 2.25, "as_of": "2026-10-15", "source": "https://www.bankofcanada.ca/", "fetched_at": "2026-10-18T12:00:00Z", "stale": False}


def fake_get_html(url, browser=False):
    if url not in PAGES:
        raise ConnectionError(f"net::ERR_HTTP2_PROTOCOL_ERROR at {url}")
    return PAGES[url]


class InTempFolder(unittest.TestCase):
    """Each test runs in an empty folder with the network replaced by the saved pages."""

    def setUp(self):
        self.old_cwd = os.getcwd()
        self.dir = tempfile.TemporaryDirectory()
        os.chdir(self.dir.name)
        Path("institutions.yaml").write_text(LENDERS)
        patches = [mock.patch.object(scraper, "get_html", side_effect=fake_get_html),
                   mock.patch.object(scraper, "robots_ok", return_value=True),
                   mock.patch.object(scraper, "policy_rate", return_value=dict(BOC)),
                   mock.patch.object(scraper, "prime_rate", return_value=dict(BOC, rate=4.45)),
                   mock.patch.object(scraper, "boc_history", return_value={})]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def tearDown(self):
        os.chdir(self.old_cwd)
        self.dir.cleanup()

    def run_scraper(self):
        with mock.patch("sys.stdout"), mock.patch("sys.stderr"):
            code = scraper.run()
        return code, json.loads(Path("rates.json").read_text())

    @staticmethod
    def rates(out):
        return {(r["institution"], r["product"]): r for r in out["rates"]}


class ValidData(InTempFolder):
    def test_reads_every_rate_from_the_real_layouts(self):
        code, out = self.run_scraper()
        got = {k: v["rate"] for k, v in self.rates(out).items()}
        self.assertEqual(code, 0)
        self.assertEqual(got, {
            ("BMO", "3-year fixed"): 4.94, ("BMO", "5-year fixed"): 5.14, ("BMO", "5-year variable"): 4.10,
            ("CIBC", "3-year fixed"): 5.09, ("CIBC", "5-year fixed"): 5.34, ("CIBC", "5-year variable"): 4.20,
            ("EQ Bank", "3-year fixed"): 5.49, ("EQ Bank", "5-year fixed"): 5.59, ("EQ Bank", "5-year variable"): 4.79,
        })

    def test_each_rate_records_where_and_how_it_was_collected(self):
        _, out = self.run_scraper()
        r = self.rates(out)[("CIBC", "5-year fixed")]
        self.assertEqual(r["source"], "https://cibc.example/rates")
        self.assertEqual(r["method"], "automatic")
        self.assertFalse(r["stale"])
        self.assertTrue(r["checked_at"].endswith("Z"))

    def test_prime_plus_spread_uses_the_lenders_own_prime_not_a_script_or_reverse_mortgage_prime(self):
        soup = BeautifulSoup(PAGES["https://eq.example/rates"], "html.parser")
        rate, shown = scraper.extract(soup, {"label": "Standard Mortgage Rate (Closed)", "column": "5 Year Adjustable",
                                             "prime_label": "Equitable Prime Rate (P)"})
        self.assertEqual(rate, 4.79)
        self.assertIn("4.45", shown)

    def test_prime_minus_spread(self):
        soup = BeautifulSoup(PAGES["https://eq.example/rates"], "html.parser")
        rate, _ = scraper.extract(soup, {"label": "EQB Evolution Suite", "column": "5 Year Adjustable",
                                         "prime_label": "Equitable Prime Rate (P)"})
        self.assertEqual(rate, 3.6)

    def test_ignores_rates_inside_scripts(self):
        soup = BeautifulSoup(PAGES["https://bmo.example/rates"], "html.parser")
        with self.assertRaises(ValueError):
            scraper.rate_by_label(soup, '"rate"')

    def test_label_inside_a_longer_phrase_does_not_win_over_an_exact_cell(self):
        # "5 years" also appears inside "Amortizations 25 years or less" on CIBC's page
        soup = BeautifulSoup(PAGES["https://cibc.example/rates"], "html.parser")
        self.assertEqual(scraper.rate_by_label(soup, "5 years", nth=2, after="CIBC Variable Flex Mortgage")[0], 4.20)


class MissingRates(InTempFolder):
    def test_a_missing_label_is_reported_and_nothing_is_invented(self):
        Path("institutions.yaml").write_text(LENDERS.replace('"5 year Variable (closed)"', '"10 year Variable (closed)"'))
        code, out = self.run_scraper()
        self.assertEqual(code, 1)
        self.assertNotIn(("BMO", "5-year variable"), self.rates(out))
        self.assertIn(("BMO", "5-year fixed"), self.rates(out))

    def test_a_missing_column_is_reported(self):
        soup = BeautifulSoup(PAGES["https://eq.example/rates"], "html.parser")
        with self.assertRaisesRegex(ValueError, "no column"):
            scraper.extract(soup, {"label": "Standard Mortgage Rate (Closed)", "column": "7 Year Fixed"})

    def test_a_cell_without_a_rate_is_reported(self):
        soup = BeautifulSoup(PAGES["https://eq.example/rates"], "html.parser")
        with self.assertRaisesRegex(ValueError, "no rate"):
            scraper.extract(soup, {"label": "Standard Mortgage Rate (Closed)", "column": "6 Month"})

    def test_an_implausible_rate_is_rejected(self):
        soup = BeautifulSoup("<table><tr><td>5-year fixed</td><td>45.0%</td></tr></table>", "html.parser")
        with self.assertRaisesRegex(ValueError, "plausible"):
            scraper.extract(soup, {"label": "5-year fixed"})


class FailedRequests(InTempFolder):
    def test_a_blocked_page_is_reported_not_worked_around(self):
        Path("institutions.yaml").write_text(LENDERS.replace("https://bmo.example/rates", "https://blocked.example/rates"))
        with mock.patch("sys.stdout"), mock.patch("sys.stderr") as err:
            code = scraper.run()
        self.assertEqual(code, 1)
        self.assertIn("ERR_HTTP2_PROTOCOL_ERROR", "".join(str(c) for c in err.write.call_args_list))
        out = json.loads(Path("rates.json").read_text())
        self.assertFalse(any(r["institution"] == "BMO" for r in out["rates"]))

    def test_a_failed_bank_of_canada_request_keeps_the_last_value_flagged_stale(self):
        self.run_scraper()
        with mock.patch.object(scraper, "policy_rate", side_effect=ConnectionError("timeout")):
            code, out = self.run_scraper()
        self.assertEqual(code, 1)
        self.assertTrue(out["policy_rate"]["stale"])
        self.assertEqual(out["policy_rate"]["rate"], 2.25)


class StaleData(InTempFolder):
    def test_a_rate_that_fails_later_keeps_its_last_value_but_is_flagged_stale(self):
        self.run_scraper()
        Path("institutions.yaml").write_text(LENDERS.replace("https://cibc.example/rates", "https://blocked.example/rates"))
        code, out = self.run_scraper()
        r = self.rates(out)[("CIBC", "5-year fixed")]
        self.assertEqual(code, 1)
        self.assertEqual(r["rate"], 5.34)
        self.assertTrue(r["stale"])

    def manual(self, days_old, rate=5.25):
        checked = (date.fromisoformat(scraper.today()) - timedelta(days=days_old)).isoformat()
        Path("manual_rates.yaml").write_text(f"- institution: BMO\n  product: 5-year fixed\n  rate: {rate}\n  checked: {checked}\n")
        Path("institutions.yaml").write_text(LENDERS.replace("https://bmo.example/rates", "https://blocked.example/rates"))

    def test_a_recent_manual_rate_fills_in_when_collection_fails(self):
        self.manual(days_old=2)
        _, out = self.run_scraper()
        r = self.rates(out)[("BMO", "5-year fixed")]
        self.assertEqual((r["rate"], r["method"], r["stale"]), (5.25, "manual", False))

    def test_an_old_manual_rate_is_never_shown_as_current(self):
        self.manual(days_old=scraper.MANUAL_MAX_DAYS + 1)
        code, out = self.run_scraper()
        r = self.rates(out)[("BMO", "5-year fixed")]
        self.assertTrue(r["stale"])
        self.assertEqual(code, 1)

    def test_an_automatic_rate_always_beats_a_manual_one(self):
        self.manual(days_old=0)
        Path("institutions.yaml").write_text(LENDERS)
        _, out = self.run_scraper()
        r = self.rates(out)[("BMO", "5-year fixed")]
        self.assertEqual((r["rate"], r["method"]), (5.14, "automatic"))

    def test_a_bad_manual_entry_is_skipped(self):
        Path("manual_rates.yaml").write_text("- institution: BMO\n  product: 5-year fixed\n  rate: 55\n  checked: 2026-10-18\n")
        with mock.patch("sys.stderr"):
            self.assertEqual(scraper.load_manual(), {})


class History(unittest.TestCase):
    out = {"rates": [{"institution": "BMO", "product": "5-year fixed", "rate": 5.14, "stale": False},
                     {"institution": "CIBC", "product": "5-year fixed", "rate": 5.34, "stale": True}],
           "policy_rate": {"rate": 2.25, "stale": False}}

    def test_adds_one_point_per_day_and_skips_stale_rates(self):
        h = scraper.update_history({}, self.out, day="2026-10-17")
        h = scraper.update_history(h, self.out, day="2026-10-18")
        self.assertEqual(h["series"]["BMO|5-year fixed"], [["2026-10-17", 5.14], ["2026-10-18", 5.14]])
        self.assertNotIn("CIBC|5-year fixed", h["series"])
        self.assertEqual(h["series"]["policy_rate"][-1], ["2026-10-18", 2.25])

    def test_a_later_run_on_the_same_day_replaces_that_days_value(self):
        h = scraper.update_history({}, self.out, day="2026-10-18")
        changed = json.loads(json.dumps(self.out))
        changed["rates"][0]["rate"] = 4.99
        h = scraper.update_history(h, changed, day="2026-10-18")
        self.assertEqual(h["series"]["BMO|5-year fixed"], [["2026-10-18", 4.99]])

    def test_bank_of_canada_history_keeps_only_changes_and_merges_with_later_days(self):
        fake = {"observations": [
            {"d": "2025-10-01", "V39079": {"v": "2.50"}, "V80691311": {"v": "4.70"}, "V80691334": {"v": "6.05"}, "V80691335": {"v": "6.09"}},
            {"d": "2025-10-08", "V39079": {"v": "2.50"}, "V80691311": {"v": "4.70"}, "V80691334": {"v": "6.05"}, "V80691335": {"v": "6.09"}},
            {"d": "2025-10-30", "V39079": {"v": "2.25"}},
            {"d": "2025-11-05", "V39079": {"v": "2.25"}, "V80691311": {"v": "4.45"}, "V80691334": {"v": "6.05"}, "V80691335": {"v": "6.09"}},
            {"d": "2026-10-14", "V39079": {"v": "2.25"}, "V80691311": {"v": "4.45"}, "V80691334": {"v": "6.05"}, "V80691335": {"v": "6.19"}}]}
        resp = mock.Mock(); resp.json.return_value = fake
        with mock.patch("requests.get", return_value=resp):
            found = scraper.boc_history(day="2026-10-18")
        self.assertEqual(found["policy_rate"], [["2025-10-01", 2.5], ["2025-10-08", 2.5], ["2025-10-30", 2.25], ["2026-10-14", 2.25]])  # flat until the change
        self.assertEqual(found["posted|5-year fixed"], [["2025-10-01", 6.09], ["2025-11-05", 6.09], ["2026-10-14", 6.19]])
        h = {"series": {"prime_rate": [["2026-10-17", 4.45], ["2026-10-18", 4.45]], "BMO|5-year fixed": [["2026-10-18", 5.14]]}}
        h = scraper.merge_boc_history(h, found)
        self.assertEqual(h["series"]["prime_rate"][0], ["2025-10-01", 4.7])
        self.assertEqual(h["series"]["prime_rate"][-2:], [["2026-10-17", 4.45], ["2026-10-18", 4.45]])
        self.assertEqual(h["series"]["BMO|5-year fixed"], [["2026-10-18", 5.14]])

    def test_a_failed_history_download_doesnt_fail_the_run(self):
        with tempfile.TemporaryDirectory() as d:
            old = os.getcwd(); os.chdir(d)
            try:
                Path("institutions.yaml").write_text(LENDERS)
                with mock.patch.object(scraper, "get_html", side_effect=fake_get_html), \
                        mock.patch.object(scraper, "robots_ok", return_value=True), \
                        mock.patch.object(scraper, "policy_rate", return_value=dict(BOC)), \
                        mock.patch.object(scraper, "prime_rate", return_value=dict(BOC, rate=4.45)), \
                        mock.patch.object(scraper, "boc_history", side_effect=ConnectionError("down")), \
                        mock.patch("sys.stdout"), mock.patch("sys.stderr"):
                    self.assertEqual(scraper.run(), 0)
                self.assertIn("EQ Bank|3-year fixed", json.loads(Path("history.json").read_text())["series"])
            finally:
                os.chdir(old)

    def test_the_scraper_writes_history_json(self):
        with tempfile.TemporaryDirectory() as d:
            old = os.getcwd()
            os.chdir(d)
            try:
                Path("institutions.yaml").write_text(LENDERS)
                with mock.patch.object(scraper, "get_html", side_effect=fake_get_html), \
                        mock.patch.object(scraper, "robots_ok", return_value=True), \
                        mock.patch.object(scraper, "policy_rate", return_value=dict(BOC)), \
                        mock.patch.object(scraper, "prime_rate", return_value=dict(BOC, rate=4.45)), \
                        mock.patch.object(scraper, "boc_history", return_value={}), \
                        mock.patch("sys.stdout"), mock.patch("sys.stderr"):
                    scraper.run()
                h = json.loads(Path("history.json").read_text())
                self.assertEqual(h["series"]["EQ Bank|5-year variable"][-1][1], 4.79)
                self.assertEqual(h["series"]["prime_rate"][-1][1], 4.45)
            finally:
                os.chdir(old)


if __name__ == "__main__":
    unittest.main()


class TestBefore(unittest.TestCase):
    def test_before_stops_reading_at_marker(self):
        from bs4 import BeautifulSoup
        html = ('<h2>Fixed Rate Mortgages</h2><div><div>3 Year</div><div>5.94%</div><div>4.59%</div></div>'
                '<div><div>5 Year (Conventional)<sup>1</sup></div><div>6.09%</div><div>4.79%</div></div>'
                '<h2>Servus No Frills Mortgage</h2><div><div>5 Year (Conventional)</div><div>6.09%</div><div>4.64%</div></div>')
        soup = BeautifulSoup(html, "html.parser")
        item = {"label": "5 Year (Conventional)", "nth": 2, "after": "Fixed Rate Mortgages", "before": "No Frills"}
        self.assertEqual(scraper.extract(soup, item)[0], 4.79)
        self.assertEqual(scraper.extract(soup, {"label": "3 Year", "nth": 2, "after": "Fixed Rate Mortgages", "before": "No Frills"})[0], 4.59)
        with self.assertRaises(ValueError):
            scraper.extract(soup, {"label": "5 Year (Conventional)", "before": "Not on this page"})


class TestNewLenders(unittest.TestCase):
    """Mock pages laid out like each lender's real rate page (October 2026), read with the real institutions.yaml entries."""
    PAGES = {
        "Manulife Bank": '<nav><a>Manulife One</a><a>Manulife Bank Select</a></nav><h2>Special rates</h2>'
            '<div class="c"><p>5-year closed fixed-rate</p><p>As low as 4.89%* (APR)</p><p>Manulife One</p><p>(New clients only)</p></div>'
            '<div class="c"><p>5-year closed fixed-rate</p><p>As low as 4.94%** (APR)</p><p>Manulife Bank Select Mortgage</p><p>(New clients only)</p></div>'
            '<div class="c"><p>5-year closed fixed-rate</p><p>As low as 4.79%&dagger; (APR)</p><p>Manulife Bank Select High Ratio mortgage</p></div>'
            '<h2>Current rates</h2><h3>Manulife One</h3><table><tr><td>Manulife One Base Rate</td><td>4.95%</td></tr>'
            '<tr><td>3-year closed</td><td>5.29%</td></tr><tr><td>5-year closed</td><td>5.39%</td></tr></table>'
            '<h3>Manulife Bank Select</h3><table><tr><td>Manulife Bank Prime Rate</td><td>4.45%</td></tr>'
            '<tr><th>Variable-rate terms</th><th>APR (%)</th></tr><tr><td>5-year closed (Manulife Bank prime + 0.00%)</td><td>4.45%</td></tr>'
            '<tr><td>5-year open (Manulife Bank prime + 1.00%)</td><td>5.45%</td></tr>'
            '<tr><th>Fixed-rate terms</th><th>APR (%)</th></tr><tr><td>3-year closed</td><td>5.19%</td></tr><tr><td>5-year closed</td><td>5.39%</td></tr></table>',
        "Vancity": '<h2>High-ratio insured mortgages.</h2><table><tr><td>3-year fixed-term fixed-rate insured residential</td><td>4.70%</td><td>4.73%</td></tr></table>'
            '<h2>Fixed-term fixed-rate mortgages.</h2><table><tr><th></th><th>Rates as of 2026-10-01</th></tr>'
            '<tr><td>3-year fixed-term fixed-rate (special offer)</td><td>4.75%**</td><td>4.78%**</td></tr>'
            '<tr><td>5-year fixed-term fixed-rate (special offer)</td><td>4.84%**</td><td>4.86%**</td></tr>'
            '<tr><td>3-year fixed-term residential</td><td>4.80%</td><td>4.83%</td></tr></table>'
            '<h2>Variable rate mortgages.</h2><table><tr><td>5-year variable rate fixed-term (Vancity homeprime rate - 0.50%)&dagger;&dagger;</td><td>3.95%</td><td>3.97%</td></tr></table>',
        "Meridian": '<nav><a>Mortgage and borrowing rates</a></nav><p>The current Meridian Prime Rate is 4.45%</p>'
            '<div><b>4.74% (4.76% APR1)</b><span>Fixed-rate mortgage</span><span>5-Year Closed</span></div>'
            '<div role="tablist"><button>Fixed rates</button><button>Variable rates</button></div>'
            '<h3>Special offers</h3><table><tr><td>3-Year Closed (special offer)</td><td>4.49%</td><td>4.52% APR<sup>1</sup></td></tr>'
            '<tr><td>3-Year Closed High Ratio<sup>2</sup> (special offer)</td><td>4.34%</td><td>4.37% APR</td></tr>'
            '<tr><td>5-Year Closed (special offer)</td><td>4.74%</td><td>4.76% APR</td></tr></table>'
            '<h3>Posted rates</h3><table><tr><td>3-Year Closed</td><td>6.54%</td></tr><tr><td>5-Year Closed</td><td>6.49%</td></tr>'
            '<tr><td>10-Year Closed</td><td>6.99%</td><td>7.00% APR</td></tr></table>'
            '<table><tr><td>5-Year Closed</td><td>3.64% (Prime - 0.81%)</td><td>3.66% APR</td></tr>'
            '<tr><td>5-Year Closed High Ratio<sup>2</sup></td><td>3.44% (Prime - 1.01%)</td></tr></table>',
        "First National": '<nav><a>Adjustable rate mortgages</a></nav><p>Rates effective as of Friday, October 16, 2026</p>'
            '<h3>Fixed rate mortgages – closed terms</h3><table><tr><th>Mortgage type</th><th>1 year</th><th>2 year</th><th>3 year</th>'
            '<th>4 year</th><th>5 year</th><th>7 year</th><th>10 year</th></tr>'
            '<tr><td>Insured</td><td>5.69</td><td>5.34</td><td>5.28</td><td>5.24</td><td>4.99</td><td>5.44</td><td>5.74</td></tr>'
            '<tr><td>Conventional</td><td>5.69</td><td>5.34</td><td>5.28</td><td>5.24</td><td>5.31</td><td>5.44</td><td>5.74</td></tr></table>'
            '<h3>Adjustable rate mortgages</h3><table><tr><th>Mortgage type</th><th>5 year</th></tr>'
            '<tr><td>Insured</td><td>Prime - 0.75% for the entire term</td></tr>'
            '<tr><td>Conventional</td><td>Prime - 0.31% for the entire term</td></tr></table>'
            '<p><b>First National Prime Rate: 4.45</b></p>',
        "Libro Credit Union": '<div role="table"><div role="rowgroup"><div role="row"><div role="columnheader">Range</div><div role="columnheader">Rate</div></div></div>'
            '<div role="rowgroup"><div role="row"><div role="cell">1st Mortgage Variable 5 Year Closed from (Prime - 0.30%)</div><div role="cell">4.150% Open option + 0.80%</div></div>'
            '<div role="row"><div role="cell">3 Year Closed</div><div role="cell">5.090%</div></div><div role="row"><div role="cell">3 Year Closed - High-Ratio</div><div role="cell">4.390%</div></div>'
            '<div role="row"><div role="cell">5 Year Closed</div><div role="cell">5.140%</div></div></div></div>',
        "ICICI Bank Canada": '<table><tr><th>Term</th><th>iGlobal Rates</th><th>Posted Rates</th></tr>'
            '<tr><td>3-Year Fixed Closed</td><td>** Contact our Mortgage Specialist</td><td>6.14%</td></tr>'
            '<tr><td>5-Year Fixed Closed</td><td>** Contact our Mortgage Specialist</td><td>6.14%</td></tr>'
            '<tr><td>5-Year Variable Closed</td><td>** Contact our Mortgage Specialist</td><td>Prime<sup>6</sup> + 1.00%</td></tr></table>'
            '<p>ICICI Bank Canada Prime Rate is 4.45% as of October 30, 2025.</p>',
        "Access Credit Union": '<table><tr><th>Mortgages</th><th>Rates</th></tr><tr><td>3 Year Fixed</td><td>4.19%</td></tr><tr><td>5 Year Fixed</td><td>4.39%</td></tr>'
            '<tr><td>Variable Open (Prime)</td><td>4.45%</td></tr><tr><td>Variable Closed (Prime - 0.90%)</td><td>3.55%</td></tr></table>',
        "Steinbach Credit Union": '<table><tr><td>High-Ratio Fixed 3-year Mortgage</td><td></td><td>4.09%</td></tr><tr><td>High-Ratio Closed Variable Mortgage</td><td></td><td>3.55%</td></tr>'
            '<tr><td>Conventional Fixed 3-year Mortgage</td><td></td><td>4.19%</td></tr><tr><td>Conventional Fixed 5-year Mortgage</td><td></td><td>4.39%</td></tr>'
            '<tr><td>Conventional Closed Variable Mortgage</td><td></td><td>3.55%</td></tr></table>',
        "Tru Cooperative Bank": '<h3>Featured mortgage rates</h3><p>5-Year Fixed Closed - Insured 4.59%</p><h2>Fixed mortgage rates</h2><table>'
            '<tr><td>3 year fixed rate (closed)<sup>2</sup></td><td>4.64%</td><td>4.67%</td></tr><tr><td>4 year fixed rate (closed)<sup>2</sup></td><td>4.69%</td><td>4.72%</td></tr>'
            '<tr><td>5 year fixed rate (closed) - insured<sup>3</sup></td><td>4.59%</td><td>4.61%</td></tr><tr><td>5 year fixed rate (closed)<sup>2</sup></td><td>4.74%</td><td>4.76%</td></tr></table>'
            '<h2>Variable mortgage rates</h2><p>Open/closed Mortgage Rates</p><table>'
            '<tr><td>5 year variable rate (closed) - insured<sup>3</sup></td><td>3.70%</td><td>3.72%</td></tr><tr><td>5 year variable rate (closed)<sup>2</sup></td><td>3.85%</td><td>3.87%</td></tr></table>',
    }
    WANT = {
        "Manulife Bank": {"3-year fixed": 5.19, "5-year fixed": 4.94, "5-year variable": 4.45},
        "Vancity": {"3-year fixed": 4.75, "5-year fixed": 4.84, "5-year variable": 3.95},
        "Meridian": {"3-year fixed": 4.49, "5-year fixed": 4.74, "5-year variable": 3.64},
        "First National": {"3-year fixed": 5.28, "5-year fixed": 5.31, "5-year variable": 4.14},
        "Libro Credit Union": {"3-year fixed": 5.09, "5-year fixed": 5.14, "5-year variable": 4.15, "3-year fixed insured": 4.39},
        "ICICI Bank Canada": {"3-year fixed": 6.14, "5-year fixed": 6.14, "5-year variable": 5.45},
        "Access Credit Union": {"3-year fixed": 4.19, "5-year fixed": 4.39, "5-year variable": 3.55},
        "Steinbach Credit Union": {"3-year fixed": 4.19, "5-year fixed": 4.39, "5-year variable": 3.55, "3-year fixed insured": 4.09, "5-year variable insured": 3.55},
        "Tru Cooperative Bank": {"3-year fixed": 4.64, "5-year fixed": 4.74, "5-year variable": 3.85, "5-year fixed insured": 4.59, "5-year variable insured": 3.70},
    }

    def test_new_lenders_read_the_right_rates(self):
        import yaml
        conf = {l["name"]: l for l in yaml.safe_load((HERE.parent / "institutions.yaml").read_text())}
        for name, html in self.PAGES.items():
            soup = BeautifulSoup(html, "html.parser")
            for item in scraper.active(conf[name]):
                if item["product"] not in self.WANT[name]:
                    continue  # e.g. insured rates, which these mock pages don't include
                with self.subTest(lender=name, product=item["product"]):
                    self.assertEqual(scraper.extract(soup, item)[0], self.WANT[name][item["product"]])

    def test_plain_numbers_only_when_asked(self):
        soup = BeautifulSoup('<table><tr><th>Type</th><th>5 year</th></tr><tr><td>Conventional</td><td>5.31</td></tr></table>', "html.parser")
        with self.assertRaises(ValueError):
            scraper.extract(soup, {"label": "Conventional", "column": "5 year"})
        self.assertEqual(scraper.extract(soup, {"label": "Conventional", "column": "5 year", "plain": True})[0], 5.31)


class TestAlertAndFeed(unittest.TestCase):
    def test_alert_waits_a_day_and_flags_old_manual_rates(self):
        import alert
        from datetime import datetime, timezone
        now = datetime(2026, 10, 21, 12, tzinfo=timezone.utc)
        data = {"rates": [
            {"institution": "A", "product": "5-year fixed", "stale": True, "method": "automatic", "checked_at": "2026-10-21T02:00:00Z"},
            {"institution": "B", "product": "5-year fixed", "stale": True, "method": "automatic", "checked_at": "2026-10-19T02:00:00Z"},
            {"institution": "C", "product": "3-year fixed", "stale": True, "method": "manual", "checked_at": "2026-10-10"},
            {"institution": "D", "product": "3-year fixed", "stale": False, "method": "automatic", "checked_at": "2026-10-01T00:00:00Z"}],
            "prime_rate": {"rate": 4.45, "stale": True}}
        found = alert.problems(data, now)
        self.assertEqual(len(found), 3)
        self.assertTrue(any("**B," in f for f in found) and any("**C," in f for f in found) and any("Prime rate" in f for f in found))
        self.assertFalse(any("**A," in f or "**D," in f for f in found))

    def test_feed_lists_recent_changes_newest_first(self):
        import feed
        from datetime import date
        h = {"series": {"X|5-year fixed": [["2026-10-01", 5.0], ["2026-10-02", 5.0], ["2026-10-03", 4.9]],
                        "Y|3-year fixed": [["2026-10-01", 4.5], ["2026-10-05", 4.6]],
                        "Z|3-year fixed": [["2025-01-01", 4.5], ["2026-10-05", 4.6]],   # a long gap is not a change we saw
                        "posted|5-year fixed": [["2026-10-01", 6.0], ["2026-10-04", 6.1]]}}
        c = feed.changes(h, today=date(2026, 10, 10))
        self.assertEqual([(x["lender"], x["date"]) for x in c], [("Y", "2026-10-05"), ("X", "2026-10-03")])
        self.assertIn("down 0.10", feed.entry_text(c[1])[0])
        import xml.dom.minidom
        xml.dom.minidom.parseString(feed.atom(c, "2026-10-05T12:00:00Z"))


class TestDeposits(unittest.TestCase):
    def test_deposit_rates_can_be_low_and_come_from_their_own_page(self):
        from bs4 import BeautifulSoup
        soup = BeautifulSoup("<table><tr><td>High Interest Savings</td><td>0.05%</td></tr><tr><td>1 Year GIC</td><td>3.10%</td></tr></table>", "html.parser")
        self.assertEqual(scraper.extract(soup, {"product": "Savings", "label": "High Interest Savings"})[0], 0.05)
        with self.assertRaises(ValueError):  # a mortgage rate that low is a reading error
            scraper.extract(soup, {"product": "5-year fixed", "label": "High Interest Savings"})
        lender = {"name": "X", "url": "https://x/mortgage", "rates": [{"product": "5-year fixed", "label": "a"}, {"product": "1-year GIC", "label": "b", "url": "https://x/gic"}, {"product": "Savings", "label": "c", "url": "https://x/gic"}]}
        self.assertEqual(scraper.item_url(lender, lender["rates"][1]), "https://x/gic")
        seen = []
        orig = scraper.scrape_page
        scraper.scrape_page = lambda url, mode, items, BS: (seen.append((url, [i["product"] for i in items])) or ({}, {}))
        try:
            scraper.scrape_lender(lender)
        finally:
            scraper.scrape_page = orig
        self.assertEqual(seen, [("https://x/mortgage", ["5-year fixed"]), ("https://x/gic", ["1-year GIC", "Savings"])])


    def test_rbc_savings_promo_is_read_from_the_offer_line(self):
        # December 2026 layout: the promo is only in the offer line above the table (the "First 3 months" row now sits
        # in hidden template markup the scraper skips), and the visible table shows only the regular rate.
        html = ('<div><p class="mar-0 mobile-hidden">Earn 4.70% interest for 3 months</p><a>Open Account</a></div>'
                '<template><table><tr><td>First 3 months</td><td>9.99%</td></tr></table></template>'
                '<table><tr><th>Time</th><th>Rate</th></tr><tr><td>Thereafter</td><td>0.650%</td></tr></table>')
        soup = BeautifulSoup(html, "html.parser")
        promo = {"product": "Savings promo", "label": "interest for 3 months", "whole": True}
        self.assertEqual(scraper.extract(soup, promo)[0], 4.7)
        self.assertEqual(scraper.extract(soup, {"product": "Savings", "label": "Thereafter"})[0], 0.65)
        with self.assertRaises(ValueError):  # the old label no longer finds a visible rate
            scraper.extract(soup, {"product": "Savings promo", "label": "First 3 months"})

class TestEvidence(unittest.TestCase):
    def test_only_automatic_fresh_changes_count(self):
        import evidence
        old = {("A", "5-year fixed"): {"rate": 4.5}, ("B", "5-year fixed"): {"rate": 4.6}}
        new = {("A", "5-year fixed"): {"rate": 4.4, "method": "automatic"},          # changed
               ("B", "5-year fixed"): {"rate": 4.6, "method": "automatic"},          # same
               ("C", "5-year fixed"): {"rate": 4.7, "method": "automatic"},          # new
               ("D", "5-year fixed"): {"rate": 4.8, "method": "manual"},             # hand-entered: skipped
               ("E", "5-year fixed"): {"rate": 4.9, "method": "automatic", "stale": True}}  # not refreshed: skipped
        self.assertEqual(evidence.changed_lenders(old, new), ["A", "C"])

    def test_last_capture_per_lender(self):
        import evidence
        with tempfile.TemporaryDirectory() as d:
            m = Path(d) / "manifest.csv"
            m.write_text("captured_at_utc,lender,url\n2026-10-01T00:00:00Z,A,u\n2026-10-20T00:00:00Z,A,u\n2026-10-05T00:00:00Z,B,u\n2026-10-07T00:00:00Z,A,g\n")
            last = evidence.last_captures(m)
            self.assertEqual(last[("A", "u")].day, 20)
            self.assertEqual(last[("A", "g")].day, 7)
            self.assertEqual(last[("B", "u")].day, 5)

    def test_changed_pages_keep_each_page(self):
        import evidence
        old = {("A", "5-year fixed"): {"rate": 4.5}, ("A", "1-year GIC"): {"rate": 3.0}}
        new = {("A", "5-year fixed"): {"rate": 4.5, "method": "automatic", "source": "m"},
               ("A", "1-year GIC"): {"rate": 3.1, "method": "automatic", "source": "g"}}
        self.assertEqual(evidence.changed_pages(old, new), [("A", "g")])


class TestAnnouncementDay(unittest.TestCase):
    """On the day the Bank of Canada announces a change, the policy rate comes from the Bank's own press release
    instead of waiting for its data feed to catch up. The prime rate comes only from the Bank's weekly figure."""
    def setUp(self):
        import scraper
        self.s = scraper
        self.pages = {}
        self._pt, self._valet = scraper._page_text, scraper.valet_rate
        scraper._page_text = lambda url: self.pages.get(url)
        self._ph = scraper._page_html
        scraper._page_html = lambda url: self.pages.get(url, "")
        scraper.valet_rate = lambda series, page: {"V39079": {"rate": 2.25, "as_of": "2026-10-27", "source": page},
                                                    "V80691311": {"rate": 4.45, "as_of": "2026-10-21", "source": page}}[series]
    def tearDown(self):
        self.s._page_text, self.s.valet_rate, self.s._page_html = self._pt, self._valet, self._ph
    def test_policy_from_the_press_release_prime_from_the_bank_only(self):
        self.pages["https://www.bankofcanada.ca/2026/10/fad-press-release-2026-10-28/"] = self.s.norm("The Bank of Canada today increased its target for the overnight rate by 25 basis points to 2.5%, with the Bank Rate at 2.75% and the deposit rate at 2.45%.")
        p = self.s.policy_rate("2026-10-28")
        self.assertEqual((p["rate"], p["as_of"]), (2.5, "2026-10-28"))
        self.assertEqual(self.s.prime_rate("2026-10-28")["rate"], 4.45)
        self.assertNotIn("upcoming", self.s.prime_rate("2026-10-28"))
    def test_banks_announcements_give_only_the_expected_prime(self):
        self.pages["https://www.bankofcanada.ca/2026/10/fad-press-release-2026-10-28/"] = self.s.norm("The Bank of Canada today increased its target for the overnight rate by 25 basis points to 2.5%.")
        self.pages["https://stories.td.com/ca/en/news/2026-10-28-td-canada-trust-announces-change-to-td-prime-rate"] = self.s.norm("TD Canada Trust announced today that it has increased its TD Prime Rate by 25 basis points to 4.70%, effective October 29, 2026.")
        pr = self.s.prime_rate("2026-10-28")
        self.assertEqual(pr["rate"], 4.45)  # the figure itself stays the Bank of Canada's
        self.assertEqual(pr["upcoming"], {"rate": 4.7, "effective": "2026-10-29"})
        self.assertNotIn("TD", str(pr))
    def test_no_announcement_keeps_the_feed(self):
        self.assertEqual(self.s.policy_rate("2026-10-28")["rate"], 2.25)


class TestJsonRates(unittest.TestCase):
    DATA = [{"rateProductCategory": "GIC", "registered": False, "rateType": "apy_rate", "term": {"value": 1},
             "interestRates": [{"tierFrom": None, "tierTo": "99999.99", "rateValue": 3.6}, {"tierFrom": "100000.00", "tierTo": None, "rateValue": 1}]},
            {"rateProductCategory": "GIC", "registered": False, "rateType": "annual_rate", "term": {"value": 1},
             "interestRates": [{"tierFrom": None, "tierTo": "99999.99", "rateValue": 3.542}]}]
    ITEM = {"product": "1-year GIC", "json": {"rateProductCategory": "GIC", "registered": False, "rateType": "apy_rate", "term.value": 1},
            "field": "interestRates[tierTo=99999.99].rateValue"}

    def test_reads_the_matching_entry(self):
        self.assertEqual(scraper.json_rate(self.DATA, self.ITEM)[0], 3.6)

    def test_duplicates_must_agree(self):
        self.assertEqual(scraper.json_rate(self.DATA * 2, self.ITEM)[0], 3.6)
        bad = [dict(self.DATA[0], interestRates=[{"tierTo": "99999.99", "rateValue": 4.0}])]
        with self.assertRaises(ValueError):
            scraper.json_rate(self.DATA + bad, self.ITEM)

    def test_no_match(self):
        with self.assertRaises(ValueError):
            scraper.json_rate(self.DATA, dict(self.ITEM, json={"rateProductCategory": "SAVINGS"}))
