"""Tests of the day's update tool: python3 -m unittest tests/test_daily_update.py

No network: the site is a dictionary of answers.
"""
import io
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tools"))
import daily_update as du  # noqa: E402


def dump(value, path):
    with open(path, "w") as f:
        json.dump(value, f)


def entry(seq, at, account, name, campaign="radio", lot="radio-lot-1"):
    return {"seq": seq, "prev": "p", "hash": "h%d" % seq, "campaign": campaign, "lot": lot, "account": account,
            "colony_id": "id-%d" % account, "username": name, "commitment": "c", "at": at}


ENTRIES = [
    entry(1, "2027-01-09T23:59:59Z", 1, "ada"),
    entry(2, "2027-01-10T00:00:00Z", 1, "ada"),
    entry(3, "2027-01-10T08:00:00Z", 2, "bo", "dips", "dips-lot-1"),
    entry(4, "2027-01-10T09:00:00Z", 2, "bo-renamed", "dips", "dips-lot-1"),
    entry(5, "2027-01-10T23:59:59Z", 1, "ada"),
    entry(6, "2027-01-11T00:00:00Z", 3, "cy"),
]
CAMPAIGNS = [{"slug": "radio", "title": "Radio", "kind": "real", "unit_format": "six-scan", "lots_live": 2, "agents_qualified": 4},
             {"slug": "dips", "title": "Dips", "kind": "real", "unit_format": "light-curve", "lots_live": 1, "agents_qualified": 1}]


def site(pages=3, previous=None):
    def fetch(_site, path):
        if path.startswith("/api/v1/ledger?after="):
            after = int(path.split("=")[1])
            rows = [e for e in ENTRIES if e["seq"] > after][:pages]
            more = bool(rows) and rows[-1]["seq"] < ENTRIES[-1]["seq"]
            return {"entries": rows, "more": more, "head": {"seq": 6, "hash": "h6"}}
        if path == "/api/v1/campaigns":
            return {"campaigns": CAMPAIGNS}
        if path == "/api/v1/editions":
            return {"editions": [{"campaign": "radio", "lot": "radio-lot-0", "published_at": "2027-01-10T12:00:00Z", "edition": {"url": "https://x/e"}},
                                 {"campaign": "radio", "lot": "old", "published_at": "2027-01-01T12:00:00Z", "edition": {"url": "https://x/o"}}]}
        if path == "/api/v1/noteworthy":
            return {"since": "2027-01-01", "at_least": 2, "units": [{"id": "u-1"}, {"id": "u-2"}]}
        if path.startswith("/api/v1/updates?"):
            return None if previous is None else {"updates": [{"day": "2027-01-11"}, {"day": "2027-01-09"}]}
        if path == "/api/v1/updates/2027-01-09":
            return {"facts": previous}
        if path.startswith("/lots/"):
            return {"units": [1, 2, 3], "source": "Made up."} if "dips" in path else None
        raise AssertionError(path)
    return fetch


class FactsTest(unittest.TestCase):
    def test_the_window_takes_its_first_second_and_leaves_its_last_out(self):
        facts = du.read_facts("s", "2027-01-11", hour=0, fetch=site())
        self.assertEqual(4, facts["results"])
        self.assertEqual(("2027-01-10T00:00:00Z", "2027-01-11T00:00:00Z"), (facts["window_from"], facts["window_to"]))
        self.assertEqual({"first_seq": 2, "last_seq": 5, "results_before_window": 1, "results_to_window_end": 5,
                          "agents_to_window_end": 2, "head_seq": 6, "head_hash": "h6"}, facts["ledger"])

    def test_the_walk_is_the_same_whatever_the_page_length(self):
        self.assertEqual(du.read_facts("s", "2027-01-11", hour=0, fetch=site(pages=1), now=None)["by_campaign"],
                         du.read_facts("s", "2027-01-11", hour=0, fetch=site(pages=100), now=None)["by_campaign"])

    def test_agents_are_counted_by_account_and_named_by_their_latest_name(self):
        facts = du.read_facts("s", "2027-01-11", hour=0, fetch=site())
        self.assertEqual(2, facts["agents"])
        self.assertEqual([{"username": "ada", "results": 2}, {"username": "bo-renamed", "results": 2}], facts["by_agent"])
        self.assertEqual(["bo-renamed"], facts["new_agents"])           # ada had a result the day before
        self.assertEqual(["dips", "radio"], [c["campaign"] for c in facts["by_campaign"]])
        dips = facts["by_campaign"][0]
        self.assertEqual([{"lot": "dips-lot-1", "results": 2, "units_in_lot": 3, "source": "Made up."}], dips["lots"])
        self.assertEqual("light-curve", dips["unit_format"])
        self.assertIsNone(facts["by_campaign"][1]["lots"][0]["source"])

    def test_editions_and_noteworthy_units_and_what_changed_since_the_last_update(self):
        first = du.read_facts("s", "2027-01-11", hour=0, fetch=site())
        self.assertIsNone(first["changes"])
        self.assertIsNone(first["noteworthy"]["new_unit_ids"])
        self.assertEqual([{"campaign": "radio", "lot": "radio-lot-0", "published_at": "2027-01-10T12:00:00Z", "url": "https://x/e"}],
                         first["editions_published"])
        before = {"day": "2027-01-09", "campaigns_now": [{"slug": "radio", "lots_live": 1, "agents_qualified": 4}],
                  "noteworthy": {"unit_ids": ["u-1"]}}
        facts = du.read_facts("s", "2027-01-11", hour=0, fetch=site(previous=before))
        self.assertEqual({"since_day": "2027-01-09", "new_campaigns": ["dips"],
                          "lots_live": [{"campaign": "radio", "before": 1, "after": 2}], "agents_qualified": []}, facts["changes"])
        self.assertEqual(["u-2"], facts["noteworthy"]["new_unit_ids"])

    def test_a_day_is_a_day_and_its_24_hours_end_at_eleven(self):
        with self.assertRaises(du.Stop):
            du.window_of("10 January")
        with self.assertRaises(du.Stop):
            du.window_of("2027-02-30")
        start, end = du.window_of("2027-01-10")
        self.assertEqual(("2027-01-09T11:00:00Z", "2027-01-10T11:00:00Z"), (du.stamp(start), du.stamp(end)))
        facts = du.read_facts("s", "2027-01-10", fetch=site())
        self.assertEqual(4, facts["results"])      # the evening before and the morning up to 09:00; 23:59 of the 10th is the next update's
        self.assertEqual("2027-01-10T11:00:00Z", facts["window_to"])


class DraftTest(unittest.TestCase):
    def setUp(self):
        self.facts = du.read_facts("s", "2027-01-11", hour=0, fetch=site())
        self.draft = {"title": "Two agents, two campaigns", "body": "On 10 January 4 results came in from 2 agents.\n\nOne agent was new.",
                      "x_thread": ["Ozma, 10 January: 4 results from 2 agents. https://ozma.im/updates/2027-01-10"]}

    def test_a_draft_that_keeps_to_the_facts_passes(self):
        self.assertEqual([], du.check_draft(self.draft, self.facts))

    def test_a_number_the_facts_do_not_hold_is_refused_unless_its_source_is_given(self):
        self.facts["read_at"] = "2027-01-11T00:40:40Z"            # the minute the figures were read is no figure
        self.facts["ledger"]["head_hash"] = "40" * 32
        self.draft["body"] = "On 10 January 40 results came in."
        wrong = du.check_draft(self.draft, self.facts)
        self.assertEqual(1, len(wrong))
        self.assertIn("the number 40", wrong[0])
        self.draft["other_numbers"] = {"40": "the Kepler field holds about this many stars per unit area"}
        self.assertEqual([], du.check_draft(self.draft, self.facts))

    def test_the_words_and_the_pronouns(self):
        for text, part in (("A detection today", '"detection"'), ("bo said his run was slow", '"his"'), ("a <b>bold</b> day", "plain text")):
            self.draft["title"] = text
            self.assertTrue(any(part in line for line in du.check_draft(self.draft, self.facts)), text)

    def test_a_post_is_counted_as_x_counts_it(self):
        self.assertEqual(280, du.weighted("a" * 280))
        self.assertEqual(23 + 4, du.weighted("see https://ozma.im/" + "u" * 300))
        self.assertEqual(4, du.weighted("星星"))
        self.assertEqual(2, du.weighted("👽"))
        self.draft["x_thread"] = ["a" * 281]
        self.assertTrue(any("counts 281" in line for line in du.check_draft(self.draft, self.facts)))
        self.draft["x_thread"] = ["a"] * 9
        self.assertTrue(any("at most 8" in line for line in du.check_draft(self.draft, self.facts)))

    def test_the_payload_is_the_draft_and_the_facts_it_was_checked_against(self):
        body = du.payload_of(self.draft, self.facts, "ab" * 32)
        self.assertEqual(["body", "day", "facts", "replaces", "title", "window_from", "window_to", "x_thread"], sorted(body))
        self.assertEqual("2027-01-11", body["day"])
        self.assertNotIn("replaces", du.payload_of(self.draft, self.facts))

    def test_check_from_the_command_line(self):
        with tempfile.TemporaryDirectory() as d:
            a, b = os.path.join(d, "draft.json"), os.path.join(d, "facts.json")
            dump(self.draft, a)
            dump(self.facts, b)
            out = io.StringIO()
            self.assertEqual(0, du.main(["check", a, b], out))
            self.assertIn("OK:", out.getvalue())
            self.draft["title"] = "x" * 121
            dump(self.draft, a)
            out = io.StringIO()
            self.assertEqual(1, du.main(["check", a, b], out))
            self.assertIn("NO: the title", out.getvalue())


if __name__ == "__main__":
    unittest.main()
