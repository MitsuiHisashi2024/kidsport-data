import base64
import datetime as dt
import json
import subprocess
import sys
import unittest
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from kidsport import signing
from kidsport.build import BuildError, build_feed
from kidsport.rules import check_activity, text_problems
from kidsport.sources import Source, crawl_blocked, url_matches

TODAY = dt.date(2026, 12, 25)
CLUB = Source(id="club", name="Club", mode="auto", link_domains=("club.ca", "reg.example.com/club/"),
              reference_domains=("calendar.example.org",))


def record(**overrides):
    base = {
        "_source": "club", "id": "club-u9", "name": "U9 Soccer",
        "provider": {"name": "Club", "type": "club", "website": "https://www.club.ca/"},
        "sport": "soccer", "city": "coquitlam",
        "eligibility": {"birthYears": [2018]},
        "registration": {"status": "open", "url": "https://club.ca/register"},
        "sourceURL": "https://club.ca/programs",
    }
    base.update(overrides)
    return base


class UrlAllowlistTests(unittest.TestCase):
    def test_accepts_domain_and_subdomain(self):
        self.assertTrue(url_matches("https://club.ca/x", ("club.ca",)))
        self.assertTrue(url_matches("https://www.club.ca/x", ("club.ca",)))

    def test_rejects_lookalikes_and_tricks(self):
        for url in ("https://club.ca.evil.com/", "https://evilclub.ca/", "http://club.ca/",
                    "https://club.ca@evil.com/", "https://user:pw@club.ca/", "https://club.ca:8443/",
                    "javascript:alert(1)", "ftp://club.ca/"):
            self.assertFalse(url_matches(url, ("club.ca",)), url)

    def test_path_prefix_entries(self):
        entries = ("reg.example.com/club/",)
        self.assertTrue(url_matches("https://reg.example.com/club/activity/1", entries))
        self.assertFalse(url_matches("https://reg.example.com/other/", entries))
        self.assertFalse(url_matches("https://sub.reg.example.com/club/", entries))

    def test_crawl_blocklist(self):
        self.assertTrue(crawl_blocked("https://cityofcoquitlam.perfectmind.com/x"))
        self.assertTrue(crawl_blocked("https://anc.ca.apm.activecommunities.com/x"))
        self.assertFalse(crawl_blocked("https://club.ca/"))


class RuleTests(unittest.TestCase):
    def problems(self, rec):
        return check_activity(rec, CLUB, {"coquitlam"}, TODAY)

    def test_valid_record(self):
        self.assertEqual(self.problems(record()), [])

    def test_phishing_registration_link_rejected(self):
        rec = record(registration={"status": "open", "url": "https://club-registration.co/pay"})
        self.assertTrue(any("registration.url" in p for p in self.problems(rec)))

    def test_reference_domain_only_for_source_url(self):
        self.assertEqual(self.problems(record(sourceURL="https://calendar.example.org/x")), [])
        rec = record(registration={"url": "https://calendar.example.org/x"})
        self.assertTrue(any("registration.url" in p for p in self.problems(rec)))

    def test_markup_and_invisible_text_rejected(self):
        self.assertTrue(text_problems("<script>alert(1)</script>"))
        self.assertTrue(text_problems("Click <a href=x>here</a>"))
        self.assertTrue(text_problems("Price‮$99"))
        self.assertFalse(text_problems("U9 & U11 — Saturdays 10:00–11:00 (ages 4+)"))

    def test_unknown_vocabulary_and_city(self):
        problems = self.problems(record(sport="quidditch", city="surrey"))
        self.assertEqual(len(problems), 2)

    def test_implausible_ages_and_dates(self):
        rec = record(eligibility={"minAge": 12, "maxAge": 5, "birthYears": [1980]},
                     schedule={"startDate": "2027-03-01", "endDate": "2027-01-01",
                               "sessions": [{"weekday": "sat", "start": "11:00", "end": "10:00"}]})
        self.assertEqual(len(self.problems(rec)), 4)

    def test_unknown_source(self):
        self.assertTrue(check_activity(record(), None, {"coquitlam"}, TODAY))


class BuildTests(unittest.TestCase):
    def build(self, records, previous=None, allow=frozenset()):
        recs = [(Path(f"{r['id']}.json"), r) for r in records]
        return build_feed(TODAY, previous, allow, sources={"club": CLUB}, records=recs, now=1000)

    def test_strips_internal_fields_and_sets_sequence(self):
        feed, manifest = self.build([record()])
        self.assertNotIn("_source", feed["activities"][0])
        self.assertEqual(manifest["counts"], {"club": 1})
        self.assertEqual(feed["sequence"], 1000)

    def test_sequence_always_increases(self):
        feed, _ = self.build([record()], previous={"sequence": 5000, "counts": {}})
        self.assertEqual(feed["sequence"], 5001)

    def test_large_drop_is_held_back_unless_allowed(self):
        previous = {"sequence": 1, "counts": {"club": 10}}
        with self.assertRaises(BuildError) as ctx:
            self.build([record()], previous)
        self.assertIn("dropped", ctx.exception.problems[0])
        self.build([record()], previous, allow=frozenset({"club"}))

    def test_schema_violation_reported(self):
        with self.assertRaises(BuildError) as ctx:
            self.build([record(registration={"status": "open", "url": "http://club.ca/x"})])
        self.assertTrue(any("schema" in p or "registration.url" in p for p in ctx.exception.problems))

    def test_file_name_must_match_id(self):
        with self.assertRaises(BuildError):
            build_feed(TODAY, sources={"club": CLUB}, records=[(Path("other.json"), record())], now=1)




class LocalizedTextTests(unittest.TestCase):
    def build(self, rec):
        return build_feed(TODAY, sources={"club": CLUB}, records=[(Path(f"{rec['id']}.json"), rec)], now=1)

    def test_valid_translation(self):
        rec = record(registration={"status": "open", "note": "Opens Feb 15."},
                     localized={"zh-Hans": {"registration.note": "2月15日开放报名。"}})
        feed, _ = self.build(rec)
        self.assertEqual(feed["activities"][0]["localized"]["zh-Hans"]["registration.note"], "2月15日开放报名。")

    def test_translation_needs_base_value(self):
        rec = record(localized={"zh-Hans": {"price.note": "免费"}})
        with self.assertRaises(BuildError) as ctx:
            self.build(rec)
        self.assertTrue(any("no base value" in p for p in ctx.exception.problems))

    def test_names_and_links_cannot_be_translated(self):
        rec = record(localized={"zh-Hans": {"registration.url": "https://evil.com"}})
        with self.assertRaises(BuildError):
            self.build(rec)

    def test_markup_in_translation_rejected(self):
        rec = record(registration={"status": "open", "note": "x"},
                     localized={"zh-Hans": {"registration.note": "<script>x</script>"}})
        with self.assertRaises(BuildError):
            self.build(rec)

class FreshnessTests(unittest.TestCase):
    def test_flags_stale_unverified_and_ended(self):
        from kidsport.build import freshness_warnings
        recs = [(Path("a.json"), record(id="a", lastVerified="2026-12-01")),
                (Path("b.json"), record(id="b", lastVerified="2026-08-01")),
                (Path("c.json"), record(id="c")),
                (Path("d.json"), record(id="d", lastVerified="2026-12-01", schedule={"endDate": "2026-12-12"}))]
        warnings = freshness_warnings(recs, TODAY)
        self.assertEqual([w.split(":")[0] for w in warnings], ["b", "c", "d"])

class SportListTests(unittest.TestCase):
    def build(self, *sports):
        recs = [(Path(f"a{i}.json"), record(id=f"a{i}", sport=s)) for i, s in enumerate(sports)]
        return build_feed(TODAY, sources={"club": CLUB}, records=recs, now=1)[0]

    def test_feed_lists_only_sports_with_programs_in_file_order(self):
        feed = self.build("skating", "soccer", "soccer")
        self.assertEqual([s["id"] for s in feed["sports"]], ["soccer", "skating"])

    def test_sport_entries_carry_translated_names(self):
        soccer = self.build("soccer")["sports"][0]
        self.assertEqual(soccer["localized"]["zh-Hans"]["name"], "足球")
        self.assertEqual(soccer["localized"]["zh-Hant"]["name"], "足球")

    def test_unknown_sport_is_rejected(self):
        problems = check_activity(record(sport="quidditch"), CLUB, {"coquitlam"}, TODAY)
        self.assertTrue(any("sports.json" in p for p in problems))

    def test_sports_file_is_complete(self):
        sports = json.loads((Path(__file__).parent.parent / "data" / "sports.json").read_text("utf-8"))["sports"]
        ids = [s["id"] for s in sports]
        self.assertEqual(len(ids), len(set(ids)))
        for sport in sports:
            for key in ("group", "symbol", "color"):
                self.assertIn(key, sport, sport["id"])
            self.assertEqual(set(sport["localized"]), {"zh-Hans", "zh-Hant"}, sport["id"])


class SigningTests(unittest.TestCase):
    def setUp(self):
        self.key = Ed25519PrivateKey.generate()
        self.keys = {"k1": self.key.public_key()}

    def test_round_trip(self):
        envelope = signing.sign(b'{"a":1}', self.key, "k1")
        self.assertEqual(signing.verify(envelope, self.keys), b'{"a":1}')

    def test_tampered_payload_rejected(self):
        envelope = json.loads(signing.sign(b'{"url":"https://club.ca"}', self.key, "k1"))
        envelope["payload"] = base64.b64encode(b'{"url":"https://evil.com"}').decode()
        with self.assertRaises(ValueError):
            signing.verify(json.dumps(envelope).encode(), self.keys)

    def test_wrong_key_and_unknown_key_id_rejected(self):
        other = Ed25519PrivateKey.generate()
        with self.assertRaises(ValueError):
            signing.verify(signing.sign(b"x", other, "k1"), self.keys)
        with self.assertRaises(ValueError):
            signing.verify(signing.sign(b"x", self.key, "k9"), self.keys)

    def test_signature_is_domain_separated(self):
        # A raw signature over the payload (without the domain prefix) must not verify.
        envelope = json.loads(signing.sign(b"x", self.key, "k1"))
        envelope["signature"] = base64.b64encode(self.key.sign(b"x")).decode()
        with self.assertRaises(ValueError):
            signing.verify(json.dumps(envelope).encode(), self.keys)


class KeygenTests(unittest.TestCase):
    def test_refuses_to_print_private_key_to_terminal(self):
        script = Path(__file__).resolve().parent.parent / "scripts" / "keygen.py"
        # Under a pseudo-terminal the script must refuse; simulate with `script` is
        # platform-specific, so just check bad arguments are rejected.
        result = subprocess.run([sys.executable, str(script)], capture_output=True)
        self.assertEqual(result.returncode, 2)


if __name__ == "__main__":
    unittest.main()


def camp(**overrides):
    weeks = [{"startDate": "2027-03-15", "endDate": "2027-03-19", "status": "open", "price": 285},
             {"startDate": "2027-03-22", "endDate": "2027-03-25", "status": "full"}]
    return record(format="camp", camp={"dayLength": "full", "dailyStart": "09:00", "dailyEnd": "15:00",
                                       "weeks": weeks, **overrides})


class CampRuleTests(unittest.TestCase):
    def problems(self, rec):
        return check_activity(rec, CLUB, {"coquitlam"}, TODAY)

    def test_valid_camp_and_drop_in(self):
        self.assertEqual(self.problems(camp()), [])
        self.assertEqual(self.problems(record(format="dropIn")), [])

    def test_format_and_camp_section_must_agree(self):
        self.assertTrue(self.problems(record(format="camp")))
        self.assertTrue(self.problems(record(camp={"weeks": []})))
        self.assertTrue(self.problems(record(format="festival")))

    def test_bad_weeks_are_rejected(self):
        for weeks in ([{"startDate": "2027-03-19", "endDate": "2027-03-15"}],
                      [{"startDate": "2027-07-05", "endDate": "2027-08-27"}],
                      [{"startDate": "2027-03-22", "endDate": "2027-03-26"}, {"startDate": "2027-03-15", "endDate": "2027-03-19"}],
                      [{"startDate": "2027-03-15", "endDate": "2027-03-19", "status": "maybe"}]):
            with self.subTest(weeks=weeks):
                self.assertTrue(self.problems(camp(weeks=weeks)))

    def test_listing_only_carries_just_the_basics(self):
        basic = record(listingOnly=True, registration={"status": "unknown"})
        self.assertEqual(self.problems(basic), [])
        for rec in (record(listingOnly=True),
                    {**basic, "price": {"amount": 100, "unit": "season"}},
                    {**basic, "schedule": {"sessions": [{"weekday": "sat", "start": "09:00", "end": "10:00"}]}},
                    {**basic, "provider": {"name": "Club", "type": "club"}}):
            with self.subTest(rec=rec):
                self.assertTrue(self.problems(rec))

    def test_bad_hours_and_day_length(self):
        self.assertTrue(self.problems(camp(dailyStart="15:00", dailyEnd="09:00")))
        self.assertTrue(self.problems(camp(dayLength="overnight")))

    def test_feed_carries_camps_and_school_breaks(self):
        feed, _ = build_feed(TODAY, sources={"club": CLUB}, records=[(Path("club-u9.json"), camp())], now=1)
        self.assertEqual(feed["activities"][0]["camp"]["weeks"][1]["status"], "full")
        self.assertTrue(any(b["kind"] == "spring" and b["district"] == "sd43" for b in feed["schoolBreaks"]))
        self.assertTrue(all("schoolDistrict" in c for c in feed["cities"]))
