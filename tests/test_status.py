"""Keyword-based registration status updates (kidsport.status). No network."""
import datetime as dt
import json
import tempfile
import unittest
from pathlib import Path

from kidsport import crawl, status

TODAY = dt.date(2027, 1, 5)
URL = "https://club.ca/register"


def record(rid="r1", source="club", reg_status="upcoming", url=URL, **reg):
    return {"_source": source, "id": rid, "sourceURL": url,
            "registration": {"status": reg_status, "url": url, **reg}, "lastVerified": "2026-12-01"}


def change(added, url=URL, source="club", new=False):
    return {"source": source, "mode": "manual", "url": url, "new": new, "added": added}


class ClassifyTests(unittest.TestCase):
    def test_common_phrases(self):
        cases = {
            "Registration is now open for the 2027 season!": {"open"},
            "2027 MITES/MINI Season registration is now open!": {"open"},
            "Now accepting registrations": {"open"},
            "Registration opens January 1": {"upcoming"},
            "2027 Box Lacrosse registration will open soon": {"upcoming"},
            "Registration is closed": {"closed"},
            "Registration has closed for FUN": {"closed"},
            "This camp is SOLD OUT": {"full"},
            "U9 division is full": {"full"},
            "Join the waitlist": {"waitlist"},
            "Wait-listed players will be contacted": {"waitlist"},
            "Equipment pickup is Jan 3": set(),
            "This camp is full day, 9am to 4pm": set(),
            "Payment is full price at checkout": set(),
            "Our clubhouse opens at 9am": set(),
            # Venue notices, not the program (Mt Seymour, 2026-12-28).
            "All lift tickets are sold out until 5.30pm this evening.": set(),
            "Parking is full, please take the shuttle": set(),
        }
        for line, expected in cases.items():
            with self.subTest(line=line):
                self.assertEqual(status.classify(line), expected)


class PlanTests(unittest.TestCase):
    def records(self, *items):
        return [(Path(f"/tmp/{r['id']}.json"), r) for r in items]

    def test_single_record_page_is_updated(self):
        result = status.plan([change(["Registration is now open!"])], self.records(record()), TODAY)
        self.assertEqual([(u["id"], u["from"], u["to"]) for u in result.updates], [("r1", "upcoming", "open")])
        self.assertEqual(result.hints, [])

    def test_same_status_is_not_an_update(self):
        result = status.plan([change(["Registration is now open!"])], self.records(record(reg_status="open")), TODAY)
        self.assertEqual(result.updates, [])

    def test_mixed_signals_only_hint(self):
        result = status.plan([change(["Registration is now open", "U11 is full"])], self.records(record()), TODAY)
        self.assertEqual(result.updates, [])
        self.assertIn("mixed", result.hints[0]["message"])

    def test_page_with_several_records_only_hints(self):
        recs = self.records(record("a"), record("b"))
        result = status.plan([change(["Registration is now open"])], recs, TODAY)
        self.assertEqual(result.updates, [])
        self.assertIn("2 records", result.hints[0]["message"])

    def test_other_sources_records_are_ignored(self):
        result = status.plan([change(["Registration is now open"])],
                             self.records(record(source="other")), TODAY)
        self.assertEqual(result.updates, [])

    def test_first_snapshot_is_baseline(self):
        result = status.plan([change(["Registration is now open"], new=True)], self.records(record()), TODAY)
        self.assertEqual((result.updates, result.review), ([], []))

    def test_every_changed_page_is_queued_for_review(self):
        result = status.plan([change(["Fees updated"])], self.records(record()), TODAY)
        self.assertEqual(result.review, [{"date": "2027-01-05", "source": "club", "url": URL}])

    def test_review_queue_keeps_first_date_once_per_page(self):
        old = [{"date": "2027-01-01", "source": "club", "url": URL}]
        merged = status.merge_review(old, [{"date": "2027-01-05", "source": "club", "url": URL},
                                           {"date": "2027-01-05", "source": "club", "url": URL + "/x"}])
        self.assertEqual([(e["date"], e["url"]) for e in merged], [("2027-01-01", URL), ("2027-01-05", URL + "/x")])


class ApplyTests(unittest.TestCase):
    def test_writes_status_and_verified_date(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "r1.json"
            path.write_text(json.dumps(record(opensOn="2027-01-01")), "utf-8")
            status.apply_updates([{"path": path, "id": "r1", "from": "upcoming", "to": "open", "evidence": []}], TODAY)
            saved = json.loads(path.read_text("utf-8"))
        self.assertEqual(saved["registration"]["status"], "open")
        self.assertNotIn("opensOn", saved["registration"])
        self.assertEqual(saved["lastVerified"], "2027-01-05")

    def test_summary_neutralises_page_text(self):
        result = status.Plan(updates=[{"id": "r1", "from": "upcoming", "to": "open",
                                       "evidence": ["Registration open `@someone` <b>now</b>"]}])
        text = status.summary(result)
        self.assertNotIn("`@someone`", text)
        self.assertIn("upcoming → open", text)


class BotCheckTests(unittest.TestCase):
    def test_challenge_pages_are_detected(self):
        for text in ["Please wait while your request is being verified...",
                     "Just a moment... Enable JavaScript and cookies to continue",
                     "Attention Required! | Cloudflare"]:
            self.assertTrue(crawl.is_bot_check(text), text)

    def test_real_pages_are_not(self):
        self.assertFalse(crawl.is_bot_check("Learn to Skate\nRegistration is now open"))
        self.assertFalse(crawl.is_bot_check("Just a moment... " + "real content " * 200))


class AddedLinesTests(unittest.TestCase):
    def test_only_new_lines(self):
        self.assertEqual(crawl.added_lines("a\nb\nc", "a\nRegistration is now open\nc\nd"),
                         ["Registration is now open", "d"])

    def test_capped(self):
        lines = crawl.added_lines("", "\n".join(f"line {i}" for i in range(500)))
        self.assertEqual(len(lines), crawl.MAX_ADDED_LINES)


if __name__ == "__main__":
    unittest.main()
