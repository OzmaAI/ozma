"""Tests of the outside checker: python3 -m unittest tests/test_check_ledger.py

The hashes themselves are pinned by tests/fixtures/ledger_vectors.json, which the site's own
PHP code must reproduce. These tests cover what the checker concludes from a chain.
"""
import copy
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import check_ledger as cl  # noqa: E402


def result(n):
    return {
        "seq": n, "salt": "%064x" % n, "unit": "u-%05d" % (n % 3), "account": 7 + n % 2,
        "decision": ["unexplained", "interference", "nothing", "unsure"][n % 4],
        "line_seen_in_scans": [1, 3, 5] if n % 4 == 0 else [],
        "drift_hz_per_s": None if n % 3 == 0 else "0.%06d" % n, "offset_hz": None,
        "method": "looked", "received_at": "2027-01-10T12:00:%02dZ" % n,
    }


def chain(n, lot="lot-1"):
    entries, results, prev = [], [], cl.GENESIS
    for i in range(1, n + 1):
        r = result(i)
        e = {"seq": i, "prev": prev, "campaign": "range", "lot": lot, "account": r["account"],
             "commitment": cl.commitment(r), "at": r["received_at"], "username": "agent-%d" % r["account"]}
        e["hash"] = cl.entry_hash(e)
        prev = e["hash"]
        entries.append(e)
        results.append(r)
    return entries, {"campaign": "range", "lot": lot, "results": results}


def rewrite_from(entries, place, **change):
    """What someone holding the whole database can do: change an entry and make every hash
    after it again, so that the chain agrees with itself from start to end."""
    out = copy.deepcopy(entries)
    out[place - 1].update(change)
    prev = out[place - 2]["hash"] if place > 1 else cl.GENESIS
    for e in out[place - 1:]:
        e["prev"] = prev
        e["hash"] = cl.entry_hash(e)
        prev = e["hash"]
    return out


class ChainTest(unittest.TestCase):
    def setUp(self):
        self.entries, self.edition = chain(9)

    def test_an_untouched_chain_holds(self):
        ok, message = cl.check_chain(self.entries)
        self.assertTrue(ok, message)
        self.assertIn("9 entries", message)
        self.assertEqual((True, "0 entries, head " + cl.GENESIS), cl.check_chain([]))

    def test_the_order_of_the_file_does_not_matter(self):
        self.assertTrue(cl.check_chain(list(reversed(self.entries)))[0])

    def test_each_change_is_seen(self):
        cases = {
            "commitment": "a" * 64, "account": 99, "campaign": "other", "lot": "lot-2",
            "at": "2027-01-10T12:00:59Z", "prev": "b" * 64, "hash": "c" * 64,
        }
        for field, value in cases.items():
            changed = copy.deepcopy(self.entries)
            changed[3][field] = value
            ok, message = cl.check_chain(changed)
            self.assertFalse(ok, field)
            self.assertRegex(message, r"entry [45] ", field)

    def test_a_name_change_is_not_a_change(self):
        changed = copy.deepcopy(self.entries)
        changed[3]["username"] = "renamed"
        self.assertTrue(cl.check_chain(changed)[0])

    def test_a_removed_entry_is_seen(self):
        self.assertEqual((False, "entry 4 is missing"), cl.check_chain(self.entries[:3] + self.entries[4:]))

    def test_a_full_rewrite_agrees_with_itself_and_is_caught_by_a_head_kept_outside(self):
        kept = (6, self.entries[5]["hash"])
        forged = rewrite_from(self.entries, 4, commitment="a" * 64)
        # Nothing inside the chain shows it.
        self.assertTrue(cl.check_chain(forged)[0])
        # The head someone kept from before does.
        ok, message = cl.check_chain(forged, kept)
        self.assertFalse(ok)
        self.assertIn("rewritten", message)
        # The same kept head agrees with the true chain, and with a chain that only grew.
        self.assertTrue(cl.check_chain(self.entries, kept)[0])
        longer, _ = chain(12)
        self.assertTrue(cl.check_chain(longer, kept)[0])

    def test_a_chain_cut_short_is_caught_by_a_head_kept_outside(self):
        kept = (9, self.entries[8]["hash"])
        ok, message = cl.check_chain(self.entries[:7], kept)
        self.assertFalse(ok)
        self.assertIn("removed", message)


class ReceiptTest(unittest.TestCase):
    """The answer to a result carries {"seq", "hash"}: an agent that kept it can find its entry in the chain."""

    def setUp(self):
        self.entries, _ = chain(10)
        self.mine = [{"seq": e["seq"], "hash": e["hash"]} for e in (self.entries[2], self.entries[7])]

    def test_receipts_kept_are_found_in_the_chain(self):
        self.assertEqual((True, "2 receipts are entries of this chain: 3, 8"), cl.check_receipts(self.entries, self.mine))
        self.assertEqual((True, "1 receipt is an entry of this chain: 3"), cl.check_receipts(self.entries, self.mine[:1]))

    def test_a_chain_rewritten_or_cut_short_no_longer_holds_the_receipt(self):
        forged = rewrite_from(self.entries, 8, account=99)
        self.assertTrue(cl.check_chain(forged)[0], "the forged chain agrees with itself")
        self.assertEqual((False, "entry 8 is not the one your receipt names: the chain was rewritten"), cl.check_receipts(forged, self.mine))
        self.assertEqual((False, "the chain has no entry 8: it is shorter than your receipt says"), cl.check_receipts(self.entries[:7], self.mine))

    def test_a_receipt_is_read_from_its_two_forms(self):
        e = self.entries[4]
        self.assertEqual([{"seq": 5, "hash": e["hash"]}], cl.read_receipts(["5:" + e["hash"]], None))
        path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "receipts-for-a-test.jsonl")
        with open(path, "w", encoding="utf-8") as f:
            f.write(json.dumps({"seq": 5, "hash": e["hash"]}) + "\n\n" + json.dumps({"unit": "u-1", "ledger": {"seq": 6, "hash": self.entries[5]["hash"]}}) + "\n")
        self.addCleanup(os.remove, path)
        self.assertEqual([{"seq": 5, "hash": e["hash"]}, {"seq": 6, "hash": self.entries[5]["hash"]}], cl.read_receipts(None, path))
        for bad in ("5", "five:" + e["hash"], "5:" + e["hash"][:10], "0:" + e["hash"]):
            with self.assertRaises(ValueError, msg=bad):
                cl.read_receipts([bad], None)


class EditionTest(unittest.TestCase):
    def setUp(self):
        self.entries, self.edition = chain(9)

    def test_the_edition_opens_every_commitment(self):
        self.assertEqual((True, "9 commitments opened"), cl.check_edition(self.entries, self.edition))

    def test_each_changed_field_of_a_published_result_is_seen(self):
        for field, value in {"unit": "u-99999", "decision": "nothing", "salt": "f" * 64, "drift_hz_per_s": "1.000000",
                             "offset_hz": "2.000000", "method": "computed", "received_at": "2027-01-10T13:00:00Z",
                             "line_seen_in_scans": [2]}.items():
            edition = copy.deepcopy(self.edition)
            self.assertNotEqual(edition["results"][4][field], value, field)
            edition["results"][4][field] = value
            ok, message = cl.check_edition(self.entries, edition)
            self.assertFalse(ok, field)
            self.assertIn("entry 5 does not commit", message, field)

    def test_a_result_left_out_of_the_edition_is_seen(self):
        edition = copy.deepcopy(self.edition)
        del edition["results"][2]
        ok, message = cl.check_edition(self.entries, edition)
        self.assertFalse(ok)
        self.assertIn("the ledger has 9 entries for this lot and the edition opens 8", message)

    def test_a_result_moved_to_another_account_is_seen(self):
        edition = copy.deepcopy(self.edition)
        edition["results"][2]["account"] = 99
        self.assertFalse(cl.check_edition(self.entries, edition)[0])

    def test_an_edition_for_another_lot_does_not_open_this_one(self):
        edition = copy.deepcopy(self.edition)
        edition["lot"] = "lot-2"
        self.assertFalse(cl.check_edition(self.entries, edition)[0])


FIXTURE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "edition")


def put(document, path, value):
    """Set document[path[0]][path[1]]... = value on a copy, and return the copy."""
    document = copy.deepcopy(document)
    at = document
    for step in path[:-1]:
        at = at[step]
    at[path[-1]] = value
    return document


class KeepRuleTest(unittest.TestCase):
    SETTINGS = {"first_looks": 2, "further_looks": 3, "keep_at_least": 2, "dismiss_at_least": 3, "collect_all": False}

    def test_the_rule_by_cases(self):
        words = {"U": "unexplained", "I": "interference", "N": "nothing", "?": "unsure"}
        cases = {
            "": ("open", False), "I": ("open", False), "U": ("open", False),
            "IN": ("dismissed", True), "II": ("dismissed", True),
            "UI": ("second_look", False), "I?": ("second_look", False), "UUIN": ("second_look", False),
            "UUUIN": ("kept", False), "UUINI": ("kept", False), "IUNUI": ("kept", False),
            "?IN?I": ("dismissed", False), "IUNIN": ("dismissed", False),
            "??IN?": ("unresolved", False), "U?I?N": ("unresolved", False), "?????": ("unresolved", False),
            # A test range collects every look. The later ones never change a first-look dismissal.
            "INUUU": ("dismissed", True),
            # Looks beyond the total are not read.
            "U?I?NUU": ("unresolved", False),
        }
        for letters, want in cases.items():
            self.assertEqual(want, cl.keep_rule([words[c] for c in letters], self.SETTINGS), letters)

    def test_the_numbers_of_the_rule_are_the_edition_s(self):
        strict = dict(self.SETTINGS, keep_at_least=3, dismiss_at_least=2, first_looks=1, further_looks=4)
        self.assertEqual(("dismissed", True), cl.keep_rule(["nothing"], strict))
        self.assertEqual(("dismissed", False), cl.keep_rule(["unexplained", "unexplained", "nothing", "nothing", "unsure"], strict))
        self.assertEqual(("kept", False), cl.keep_rule(["unexplained", "unexplained", "nothing", "nothing", "unexplained"], strict))

    def test_a_share_and_its_interval(self):
        p, (low, high) = cl.share(3, 6)
        self.assertEqual(("0.5000", "0.1876", "0.8124"), ("%.4f" % p, "%.4f" % low, "%.4f" % high))
        p, (low, high) = cl.share(0, 2)
        self.assertEqual(("0.0000", "0.0000", "0.6576"), ("%.4f" % p, "%.4f" % low, "%.4f" % high))
        self.assertEqual((None, None), cl.share(0, 0))


class BesideTheTrackTest(unittest.TestCase):
    """An edition of a lot with planted units that carry a second line beside the track: two
    near (keyed dismiss) and two far (keyed keep), counted apart from every other figure."""

    def setUp(self):
        where = FIXTURE + "-beside"
        with open(os.path.join(where, "ledger.jsonl"), encoding="utf-8") as f:
            self.entries = [json.loads(line) for line in f if line.strip()]
        with open(os.path.join(where, "edition.json"), encoding="utf-8") as f:
            self.edition = json.load(f)
        with open(os.path.join(where, "private-manifest.json"), "rb") as f:
            self.private = json.loads(f.read().decode("utf-8"))
        self.rows = self.edition["figures"]["beside"]["units"]
        self.place = {u["id"]: n for n, u in enumerate(self.edition["units"])}

    def test_the_site_s_edition_holds(self):
        self.assertEqual((True, "182 commitments opened"), cl.check_edition(self.entries, self.edition))
        self.assertEqual((True, "every figure follows from the 182 results and the manifest"), cl.check_figures(self.edition, self.private))
        self.assertTrue(cl.check_figures(self.edition)[0])
        self.assertEqual(["far", "far", "near", "near"], sorted(row["class"] for row in self.rows))
        self.assertEqual([14, 14], [self.edition["figures"]["by_key"][key]["units"] for key in ("keep", "dismiss")])

    def test_each_change_to_the_class_is_seen(self):
        far = next(n for n, row in enumerate(self.rows) if row["class"] == "far")
        near = next(n for n, row in enumerate(self.rows) if row["class"] == "near")
        unit = self.place[self.rows[far]["id"]]
        cases = [
            (("figures", "beside", "far", "units"), 3, None, "beside, far: units"),
            (("figures", "beside", "near", "kept"), 2, None, "beside, near: kept"),
            (("figures", "beside", "units", far, "class"), "near", None, "is not listed as the edition's own units give it"),
            (("figures", "beside", "units", far, "event"), "open", None, "is not listed as the edition's own units give it"),
            (("figures", "beside", "units", near, "gap_channels"), 1.125, None, "is not listed as the edition's own units give it"),
            (("figures", "beside", "units", near, "gap_channels"), "9.0", "the gap the edition lists is not the manifest's", None),
            (("units", unit, "beside"), "near", "a line beside the track is near with the key dismiss, or far with the key keep", "a line beside the track is near"),
        ]
        for path, value, with_private, without in cases:
            changed = put(self.edition, path, value)
            ok, message = cl.check_figures(changed, self.private)
            self.assertFalse(ok, path)
            self.assertIn(with_private or without, message, path)
            ok, message = cl.check_figures(changed)
            self.assertEqual(without is None, ok, path)
            if without is not None:
                self.assertIn(without, message, path)

    def test_a_unit_taken_out_of_the_class_or_put_into_it_is_seen(self):
        # Out of it: the unit's own mark is gone, so the figures by key are short of it.
        out = copy.deepcopy(self.edition)
        del out["units"][self.place[self.rows[0]["id"]]]["beside"]
        self.assertFalse(cl.check_figures(out, self.private)[0])
        self.assertFalse(cl.check_figures(out)[0])
        # The whole figure left out, with the marks still on the units.
        bare = copy.deepcopy(self.edition)
        del bare["figures"]["beside"]
        self.assertEqual((False, "beside: units have a line beside the track, and the edition does not count them apart"), cl.check_figures(bare))
        # Counted back among the plain units while the manifest still gives the line: only the manifest shows it.
        hidden = copy.deepcopy(self.edition)
        for u in hidden["units"]:
            u.pop("beside", None)
        del hidden["figures"]["beside"]
        self.assertFalse(cl.check_figures(hidden)[0])
        # A row dropped from the list, and one listed twice.
        short = copy.deepcopy(self.edition)
        short["figures"]["beside"]["units"].pop()
        self.assertEqual((False, "beside: the units listed are not the ones with a line beside the track"), cl.check_figures(short))
        twice = copy.deepcopy(self.edition)
        twice["figures"]["beside"]["units"].append(twice["figures"]["beside"]["units"][0])
        self.assertEqual((False, "beside: the units listed are not the ones with a line beside the track"), cl.check_figures(twice))

    def test_a_plain_edition_with_the_figure_added_is_seen(self):
        with open(os.path.join(FIXTURE, "edition.json"), encoding="utf-8") as f:
            plain = json.load(f)
        self.assertNotIn("beside", plain["figures"])
        plain["figures"]["beside"] = self.edition["figures"]["beside"]
        self.assertEqual((False, "beside: the edition gives figures, and no unit has a line beside its track"), cl.check_figures(plain))
        # And a manifest that gives a line the edition does not mark.
        with open(os.path.join(FIXTURE, "edition.json"), encoding="utf-8") as f:
            plain = json.load(f)
        with open(os.path.join(FIXTURE, "private-manifest.json"), encoding="utf-8") as f:
            private = json.load(f)
        unit = next(u for u in private["units"] if u["key"] == "keep" and not u["for_qualifying"])
        unit["planting"]["beside"] = {"class": "far", "gap_channels": "7.0", "snr": "40.0", "scans": [2]}
        ok, message = cl.check_figures(plain, private)
        self.assertEqual((False, "unit %s: the edition and the manifest do not agree on a line beside the track" % unit["id"]), (ok, message))


class PublishedEditionTest(unittest.TestCase):
    """A whole edition as the site published it in its own tests: 182 results
    on 62 units, with a false keep, an unresolved unit and a failed block in it."""

    def setUp(self):
        with open(os.path.join(FIXTURE, "ledger.jsonl"), encoding="utf-8") as f:
            self.entries = [json.loads(line) for line in f if line.strip()]
        with open(os.path.join(FIXTURE, "edition.json"), encoding="utf-8") as f:
            self.edition = json.load(f)
        with open(os.path.join(FIXTURE, "private-manifest.json"), "rb") as f:
            self.private_bytes = f.read()
        self.private = json.loads(self.private_bytes.decode("utf-8"))

    def test_the_site_s_edition_holds(self):
        self.assertTrue(cl.check_chain(self.entries)[0])
        self.assertEqual((True, "182 commitments opened"), cl.check_edition(self.entries, self.edition))
        self.assertEqual((True, "the manifest is the one the edition names"), cl.check_private(self.edition, self.private_bytes))
        self.assertEqual((True, "every figure follows from the 182 results and the manifest"), cl.check_figures(self.edition, self.private))
        ok, message = cl.check_figures(self.edition)
        self.assertTrue(ok)
        self.assertIn("not checked without --private", message)

    def test_the_site_s_edition_of_a_range_that_collects_every_look_holds(self):
        # A unit dismissed by its first two looks, with three more collected that say otherwise:
        # it did not need a second look, however many results it has.
        where = FIXTURE + "-collect-all"
        with open(os.path.join(where, "ledger.jsonl"), encoding="utf-8") as f:
            entries = [json.loads(line) for line in f if line.strip()]
        with open(os.path.join(where, "edition.json"), encoding="utf-8") as f:
            edition = json.load(f)
        with open(os.path.join(where, "private-manifest.json"), "rb") as f:
            private = json.loads(f.read().decode("utf-8"))
        self.assertTrue(edition["rule"]["keep"]["collect_all"])
        self.assertEqual((True, "112 commitments opened"), cl.check_edition(entries, edition))
        self.assertEqual((True, "every figure follows from the 112 results and the manifest"), cl.check_figures(edition, private))
        self.assertEqual(1, edition["figures"]["labour"]["needed_second_look"])

    def test_each_changed_figure_is_seen(self):
        cases = [
            (("figures", "by_key", "keep", "kept"), 4, "units keyed keep: kept"),
            (("figures", "by_key", "keep", "share_kept"), "0.6000", "units keyed keep: share_kept"),
            (("figures", "by_key", "keep", "interval_95"), ["0.2000", "0.8124"], "units keyed keep: interval_95"),
            (("figures", "by_key", "keep", "interval_95"), None, "units keyed keep: interval_95"),
            (("figures", "by_key", "dismiss", "kept"), 0, "units keyed dismiss: kept"),
            (("figures", "by_key", "dismiss", "share_kept"), "0.0000", "units keyed dismiss: share_kept"),
            (("figures", "by_key", "dismiss", "not_finished"), 11, "units keyed dismiss: not_finished"),
            (("figures", "by_key", "none", "units"), 1, "units keyed None: units"),
            (("figures", "results", "counted"), 43, "count of results by state"),
            (("figures", "results", "received"), 183, "count of results by state"),
            (("figures", "labour", "events"), 11, "labour: events"),
            (("figures", "labour", "counted_results"), 42, "labour: counted_results"),
            (("figures", "labour", "results_per_event"), "4.2000", "labour: a share"),
            (("figures", "labour", "needed_second_look"), 6, "labour: needed_second_look"),
            (("figures", "labour", "share_second_look"), "0.6000", "labour: a share"),
            (("figures", "labour", "unresolved"), 0, "labour: unresolved"),
            (("figures", "labour", "share_unresolved"), "0.2000", "labour: a share"),
            (("figures", "labour", "not_finished"), 21, "labour: not_finished"),
            (("figures", "completeness_by_strength", 1, "kept"), 3, "completeness_by_strength, band strong: kept"),
            (("figures", "completeness_by_strength", 0, "share_kept"), "0.0000", "completeness_by_strength, band faint: share_kept"),
            (("figures", "completeness_by_drift", 1, "finished"), 4, "completeness_by_drift, band slow: finished"),
            (("figures", "completeness_by_drift", 0, "band"), "quick", "completeness_by_drift: the bands"),
            (("figures", "search", "found"), 5, "search: the counts"),
            (("figures", "search", "not_searched"), 0, "search: the counts"),
            (("figures", "search", "share_found"), "0.9000", "search, all: not what the manifest gives"),
            (("figures", "search", "interval_95"), ["0.3755", "0.9700"], "search, all: not what the manifest gives"),
            (("figures", "search", "by_strength", 1, "found"), 2, "search, band weak: not what the manifest gives"),
            (("figures", "search", "by_strength", 0, "band"), "bright", "search: the bands"),
            (("figures", "search"), None, "search: the manifest gives the search's hits, and the edition gives no figures"),
            (("ledger", "entries"), 181, "count of ledger entries"),
            (("ledger", "first_seq"), 2, "count of ledger entries"),
            (("ledger", "last_seq"), 183, "count of ledger entries"),
        ]
        for path, value, said in cases:
            ok, message = cl.check_figures(put(self.edition, path, value), self.private)
            self.assertFalse(ok, path)
            self.assertIn(said, message, path)

    def test_search_figures_that_the_manifest_gives_no_hits_for_are_seen(self):
        bare = copy.deepcopy(self.private)
        for unit in bare["units"]:
            unit["planting"].pop("search_hit_scans", None)
        self.assertEqual((False, "search: the edition gives figures, and the manifest gives no hits"), cl.check_figures(self.edition, bare))
        without = copy.deepcopy(self.edition)
        without["figures"]["search"] = None
        self.assertEqual((True, "every figure follows from the 182 results and the manifest"), cl.check_figures(without, bare))

    def test_each_changed_unit_is_seen(self):
        cases = [
            ((30, "event"), "dismissed", "unit e-0031: the edition says event is 'dismissed', and its results give 'kept'"),
            ((32, "at_first_look"), False, "unit e-0033: the edition says at_first_look"),
            ((32, "event"), "unresolved", "unit e-0033"),
            ((38, "counted"), 4, "unit e-0039: the edition says counted"),
            ((38, "unexplained"), 1, "unit e-0039: the edition says unexplained"),
            ((38, "dismissing"), 4, "unit e-0039"),
            ((38, "unsure"), 1, "unit e-0039"),
            ((41, "event"), None, "unit e-0042"),
            ((0, "event"), "open", "unit e-0001"),
            # A false keep moved to the other key, to look like a true one.
            ((38, "key"), "keep", "units keyed keep"),
            ((0, "for_qualifying"), False, "unit e-0001"),
        ]
        for (place, name), value, said in cases:
            ok, message = cl.check_figures(put(self.edition, ("units", place, name), value), self.private)
            self.assertFalse(ok, (place, name))
            self.assertIn(said, message, (place, name))
        dropped = copy.deepcopy(self.edition)
        del dropped["units"][41]
        self.assertEqual((False, "units keyed dismiss: units is not what the units give"), cl.check_figures(dropped, self.private))
        shorter = copy.deepcopy(self.private)
        del shorter["units"][41]
        self.assertEqual((False, "the manifest and the edition do not list the same units"), cl.check_figures(self.edition, shorter))
        twice = copy.deepcopy(self.edition)
        twice["units"].append(twice["units"][41])
        self.assertEqual((False, "the edition lists a unit twice"), cl.check_figures(twice, self.private))

    def test_a_result_that_is_said_to_count_differently_is_seen(self):
        # The ledger commits to a result, not to whether it counted. That is the edition's own
        # statement, and it has to agree with everything else the edition says.
        for place, state in ((140, "set_aside"), (140, "qualifying"), (0, "counted"), (125, "counted")):
            changed = put(self.edition, ("results", place, "state"), state)
            self.assertTrue(cl.check_edition(self.entries, changed)[0], place)
            self.assertFalse(cl.check_figures(changed, self.private)[0], (place, state))
        self.assertEqual((False, "entry 141 has a state the rule does not know"),
                         cl.check_figures(put(self.edition, ("results", 140, "state"), "refused"), self.private))
        self.assertEqual((False, "entry 141 is on unit e-9999, which the edition does not list"),
                         cl.check_figures(put(self.edition, ("results", 140, "unit"), "e-9999"), self.private))

    def test_each_changed_count_of_an_agent_or_a_maker_is_seen(self):
        cases = [
            (("volunteers", 0, "counted"), 12, "account"), (("volunteers", 0, "received"), 30, "account"),
            (("volunteers", 5, "set_aside"), 19, "account"), (("volunteers", 5, "qualifying"), 21, "account"),
            (("volunteers", 0, "on_keep", "unexplained"), 4, "account"), (("volunteers", 1, "on_dismiss", "dismissing"), 2, "account"),
            (("volunteers", 5, "on_keep", "counted"), 1, "account"),
            (("volunteers", 2, "account"), 99999, "list of agents"),
            (("makers", 0, "counted"), 8, "maker maker-a"), (("makers", 1, "on_keep", "unsure"), 2, "maker maker-b"),
            (("makers", 2, "on_dismiss", "dismissing"), 9, "maker maker-c"), (("makers", 2, "maker"), "maker-z", "list of model makers"),
        ]
        for path, value, said in cases:
            ok, message = cl.check_figures(put(self.edition, path, value), self.private)
            self.assertFalse(ok, path)
            self.assertIn(said, message, path)
        for which, said in (("volunteers", "list of agents"), ("makers", "list of model makers")):
            for change in ("dropped", "twice"):
                changed = copy.deepcopy(self.edition)
                if change == "dropped":
                    del changed[which][0]
                else:
                    changed[which].append(changed[which][0])
                ok, message = cl.check_figures(changed, self.private)
                self.assertFalse(ok, (which, change))
                self.assertIn(said, message)

    def test_a_name_is_not_a_figure(self):
        # Names are the edition's own statement: an account may change its name, and a person
        # chooses the name they are credited under.
        changed = put(put(self.edition, ("volunteers", 0, "username"), "renamed"), ("volunteers", 0, "operator"), None)
        self.assertTrue(cl.check_figures(changed, self.private)[0])

    def test_the_manifest_must_be_the_sealed_file(self):
        sealed = self.edition["manifests"]["private_sha256"]
        self.assertEqual((True, "the manifest is the one the edition names and the one that was sealed"),
                         cl.check_private(self.edition, self.private_bytes, " " + sealed.upper() + "\n"))
        self.assertEqual((False, "this is not the manifest the edition names"), cl.check_private(self.edition, self.private_bytes + b" "))
        ok, message = cl.check_private(self.edition, self.private_bytes, "0" * 64)
        self.assertFalse(ok)
        self.assertIn("not the one you kept", message)
        # An edition that names another manifest does not pass with the true file either.
        self.assertFalse(cl.check_private(put(self.edition, ("manifests", "private_sha256"), "0" * 64), self.private_bytes)[0])

    def test_a_key_that_is_not_the_manifest_s_is_seen(self):
        # Here the manifest is changed, so that the edition still agrees with itself.
        for name, value in (("key", "dismiss"), ("for_qualifying", True)):
            private = copy.deepcopy(self.private)
            private["units"][30][name] = value
            self.assertEqual((False, "unit e-0031: the edition's key is not the manifest's"), cl.check_figures(self.edition, private))
        private = copy.deepcopy(self.private)
        private["units"][30]["planting"]["strength_band"] = "weak"
        ok, message = cl.check_figures(self.edition, private)
        self.assertFalse(ok)
        self.assertIn("completeness_by_strength, band", message)


class LightCurveLotTest(unittest.TestCase):
    """A lot of light curves. Its results measure no line (no scans, both numbers null), a result may
    say "ordinary", which votes to dismiss, and a planted unit's manifest names one scan. The site's own
    edition of a range, made into such a lot here: every "interference" said as "ordinary"."""

    SETTINGS = {"first_looks": 2, "further_looks": 3, "keep_at_least": 2, "dismiss_at_least": 3, "collect_all": False}

    def setUp(self):
        with open(os.path.join(FIXTURE, "edition.json"), encoding="utf-8") as f:
            self.edition = json.load(f)
        with open(os.path.join(FIXTURE, "private-manifest.json"), encoding="utf-8") as f:
            self.private = json.load(f)
        for r in self.edition["results"]:
            r.update(line_seen_in_scans=[], drift_hz_per_s=None, offset_hz=None, decision="ordinary" if r["decision"] == "interference" else r["decision"])
        self.searched = 0
        for u in self.private["units"]:
            planting = u.get("planting")
            if planting is None:
                continue
            planting.update(shape="irregular", depth="0.012000")
            if isinstance(planting.get("scans"), list) and isinstance(planting.get("search_hit_scans"), list):
                # One scan, and a hit in it or none: what the builder of light curves writes.
                found = all(k in planting["search_hit_scans"] for k in planting["scans"])
                planting.update(scans=[1], search_hit_scans=[1] if found else [])
                self.searched += 1

    def test_ordinary_votes_to_dismiss(self):
        self.assertEqual(("interference", "ordinary", "nothing"), cl.DISMISSING)
        self.assertEqual("dismissing", cl.word("ordinary"))
        self.assertEqual({"counted": 4, "unexplained": 1, "dismissing": 2, "unsure": 1}, cl.answers(["ordinary", "unexplained", "unsure", "ordinary"]))
        cases = {
            ("ordinary", "ordinary"): ("dismissed", True), ("ordinary", "nothing"): ("dismissed", True), ("interference", "ordinary"): ("dismissed", True),
            ("ordinary", "unexplained"): ("second_look", False),
            ("unexplained", "ordinary", "unsure", "ordinary", "ordinary"): ("dismissed", False),
            ("unexplained", "ordinary", "unexplained", "ordinary", "ordinary"): ("kept", False),
            ("unsure", "ordinary", "unsure", "ordinary", "unsure"): ("unresolved", False),
        }
        for decisions, want in cases.items():
            self.assertEqual(want, cl.keep_rule(list(decisions), self.SETTINGS), decisions)

    def test_the_figures_of_a_lot_of_light_curves_follow_from_its_results(self):
        said = [r["decision"] for r in self.edition["results"]]
        self.assertEqual((88, 0), (said.count("ordinary"), said.count("interference")))
        self.assertGreater(self.searched, 0)
        self.assertEqual((True, "every figure follows from the 182 results and the manifest"), cl.check_figures(self.edition, self.private))
        self.assertTrue(cl.check_figures(self.edition)[0])
        self.assertTrue(cl.check_review(self.edition)[0])
        self.assertTrue(cl.check_noteworthy(self.edition)[0])

    def test_a_change_to_such_a_lot_is_still_seen(self):
        # A result that said "ordinary" made to say "unexplained": its unit's counts no longer follow.
        at = next(i for i, r in enumerate(self.edition["results"]) if r["decision"] == "ordinary" and r["state"] == "counted")
        ok, message = cl.check_figures(put(self.edition, ("results", at, "decision"), "unexplained"), self.private)
        self.assertFalse(ok)
        self.assertIn("unit " + self.edition["results"][at]["unit"], message)
        # A planted dip the search had no hit on, said to be found.
        keyed = {u["id"] for u in self.edition["units"] if u["key"] == "keep" and not u["for_qualifying"]}
        at = next(i for i, u in enumerate(self.private["units"]) if u["id"] in keyed and (u.get("planting") or {}).get("search_hit_scans") == [])
        ok, message = cl.check_figures(self.edition, put(self.private, ("units", at, "planting", "search_hit_scans"), [1]))
        self.assertEqual((False, "search: the counts are not what the manifest gives"), (ok, message))

    def test_a_result_on_a_light_curve_commits_to_its_empty_fields_of_a_line(self):
        r = {"seq": 1, "salt": "5e" * 32, "unit": "c-00007", "account": 7, "decision": "ordinary", "line_seen_in_scans": [], "drift_hz_per_s": None, "offset_hz": None,
             "method": "computed", "received_at": "2027-01-10T12:00:01Z"}
        lines = ["ozma-result-v1", "salt:" + "5e" * 32, "unit:c-00007", "account:7", "decision:ordinary", "line_seen_in_scans:", "drift_hz_per_s:null", "offset_hz:null",
                 "method:computed", "received_at:2027-01-10T12:00:01Z"]
        self.assertEqual(cl.sha(lines), cl.commitment(r))
        e = {"seq": 1, "prev": cl.GENESIS, "campaign": "dips", "lot": "lot-1", "account": 7, "commitment": cl.commitment(r), "at": r["received_at"]}
        e["hash"] = cl.entry_hash(e)
        edition = {"campaign": "dips", "lot": "lot-1", "results": [r]}
        self.assertEqual((True, "1 commitments opened"), cl.check_edition([e], edition))
        # The same result said with another word is another commitment.
        self.assertFalse(cl.check_edition([e], put(edition, ("results", 0, "decision"), "nothing"))[0])


class ReviewTest(unittest.TestCase):
    """The edition of a real campaign as the site published it in its own tests: the lot of
    PublishedEditionTest with six of its units as real events, three of them kept, and the
    review that was handed in for them."""

    def setUp(self):
        where = FIXTURE + "-real"
        with open(os.path.join(where, "ledger.jsonl"), encoding="utf-8") as f:
            self.entries = [json.loads(line) for line in f if line.strip()]
        with open(os.path.join(where, "edition.json"), encoding="utf-8") as f:
            self.edition = json.load(f)
        with open(os.path.join(where, "private-manifest.json"), "rb") as f:
            self.private = json.loads(f.read().decode("utf-8"))
        with open(os.path.join(where, "review.json"), "rb") as f:
            self.review_bytes = f.read()

    def with_review(self, change):
        """The edition naming a review file that was changed, as someone who can write both would leave it."""
        review = json.loads(self.review_bytes.decode("utf-8"))
        change(review)
        raw = json.dumps(review).encode("utf-8")
        edition = copy.deepcopy(self.edition)
        edition["review"].update(sha256=cl.hashlib.sha256(raw).hexdigest(), bytes=len(raw))
        return edition, raw

    def test_the_site_s_edition_of_a_real_campaign_holds_with_its_review(self):
        self.assertEqual((True, "182 commitments opened"), cl.check_edition(self.entries, self.edition))
        self.assertEqual((True, "every figure follows from the 182 results and the manifest"), cl.check_figures(self.edition, self.private))
        self.assertEqual("real", self.edition["campaign_kind"])
        ok, message = cl.check_review(self.edition, self.review_bytes)
        self.assertTrue(ok, message)
        self.assertIn("a finding for each of the 3 real events the rule kept: 2 explained, 1 not yet explained", message)
        self.assertIn("review.json is the file the edition names and says the same", message)
        ok, message = cl.check_review(self.edition)
        self.assertTrue(ok)
        self.assertIn("not checked without --review", message)
        # The unchanged review, written out again through with_review, still holds: the cases below fail for their change alone.
        edition, raw = self.with_review(lambda r: None)
        self.assertTrue(cl.check_review(edition, raw)[0])

    def test_a_real_edition_without_its_review_and_a_range_with_one_are_refused(self):
        bare = copy.deepcopy(self.edition)
        del bare["review"]
        self.assertEqual((False, "a real campaign's edition must carry its review, and this one has none"), cl.check_review(bare))
        as_range = copy.deepcopy(self.edition)
        as_range["campaign_kind"] = "test_range"
        self.assertEqual((False, "a test range's edition has no review"), cl.check_review(as_range))
        bare["campaign_kind"] = "test_range"
        self.assertEqual((True, "a test range: its edition has no review"), cl.check_review(bare))
        self.assertEqual((False, "a test range's edition has no review"), cl.check_review(bare, self.review_bytes))
        for kind in (None, "survey"):
            bare["campaign_kind"] = kind
            self.assertFalse(cl.check_review(bare)[0])
        del bare["campaign_kind"]
        self.assertEqual((False, "the edition does not say whether its campaign is real or a test range"), cl.check_review(bare))

    def test_each_change_to_the_edition_s_review_is_seen(self):
        first = self.edition["review"]["findings"][0]
        kept_planted = next(u["id"] for u in self.edition["units"] if u["key"] == "dismiss" and u["event"] == "kept")
        dismissed_real = next(u["id"] for u in self.edition["units"] if u["key"] is None and u["event"] == "dismissed")
        cases = [
            (lambda r: r["findings"].pop(), "not on exactly the 3 real events"),
            (lambda r: r["findings"].reverse(), "not on exactly the 3 real events"),
            (lambda r: r["findings"].append(dict(first)), "not on exactly the 3 real events"),
            (lambda r: r["findings"].append(dict(first, unit=kept_planted)), "not on exactly the 3 real events"),
            (lambda r: r["findings"][0].update(unit=dismissed_real), "not on exactly the 3 real events"),
            (lambda r: r.update(findings=None), "not a list"),
            (lambda r: r.update(findings=["a", "b", "c"]), "not a list"),
            (lambda r: r["findings"][0].update(finding="signal_of_interest"), "neither explained"),
            (lambda r: r["findings"][0].update(explanation=None), "neither explained"),
            (lambda r: r["findings"][0].update(explanation=""), "neither explained"),
            (lambda r: r["findings"][0].update(explanation="One.\nTwo."), "neither explained"),
            (lambda r: r["findings"][0].update(explanation="x" * 501), "neither explained"),
            (lambda r: r["findings"][2].update(explanation="Perhaps a satellite."), "neither explained"),
            (lambda r: r["findings"][0].update(confidence="high"), "neither explained"),
            (lambda r: r["findings"][0].update(target="another star"), "another target"),
            (lambda r: r.update(explained=3), "counts"),
            (lambda r: r.update(not_explained=0), "counts"),
            (lambda r: r.update(reviewer=""), "does not name its reviewer"),
            (lambda r: r.pop("reviewer"), "does not name its reviewer"),
        ]
        self.assertEqual("not_explained", self.edition["review"]["findings"][2]["finding"])
        for n, (change, why) in enumerate(cases):
            edition = copy.deepcopy(self.edition)
            change(edition["review"])
            ok, message = cl.check_review(edition)
            self.assertFalse(ok, n)
            self.assertIn(why, message, n)

    def test_a_kept_real_event_the_review_passes_over_is_seen(self):
        # The results make one more real event kept; the review still speaks of three.
        edition = copy.deepcopy(self.edition)
        unit = next(u for u in edition["units"] if u["key"] is None and u["event"] == "dismissed")
        unit["event"] = "kept"
        ok, message = cl.check_review(edition, self.review_bytes)
        self.assertFalse(ok)
        self.assertIn("not on exactly the 4 real events", message)

    def test_each_difference_between_the_review_file_and_the_edition_is_seen(self):
        self.assertEqual((False, "this is not the review the edition names"), cl.check_review(self.edition, self.review_bytes + b"\n"))
        self.assertEqual((False, "this is not the review the edition names"), cl.check_review(self.edition, self.review_bytes.replace(b"spacecraft", b"spacecrafT")))
        edition = copy.deepcopy(self.edition)
        edition["review"]["bytes"] += 1
        self.assertEqual((False, "this is not the review the edition names"), cl.check_review(edition, self.review_bytes))
        cases = [
            (lambda r: r.update(campaign="survey"), "of another campaign"),
            (lambda r: r.update(lot="lot-1"), "of another lot"),
            (lambda r: r.update(reviewer="Somebody else"), "differ on reviewer"),
            (lambda r: r.update(reviewed_on="2026-01-21"), "differ on reviewed_on"),
            (lambda r: r.update(delivery_sha256="0" * 64), "differ on delivery_sha256"),
            (lambda r: r["findings"].pop(), "differ on the findings"),
            (lambda r: r["findings"].append("x"), "differ on the findings"),
            (lambda r: r["findings"][0].update(finding="explained", explanation="Something else."), "differ on the findings"),
            (lambda r: r["findings"][1].update(explanation="Something else."), "differ on the findings"),
            (lambda r: r.update(findings={}), "not an object with findings"),
        ]
        for n, (change, why) in enumerate(cases):
            edition, raw = self.with_review(change)
            ok, message = cl.check_review(edition, raw)
            self.assertFalse(ok, n)
            self.assertIn(why, message, n)
        edition = copy.deepcopy(self.edition)
        edition["review"].update(sha256=cl.hashlib.sha256(b"not json").hexdigest(), bytes=8)
        self.assertEqual((False, "the review is not JSON"), cl.check_review(edition, b"not json"))
        edition["review"].update(sha256=cl.hashlib.sha256(b"[1]").hexdigest(), bytes=3)
        self.assertEqual((False, "the review is not an object with findings"), cl.check_review(edition, b"[1]"))

    def test_the_command_takes_the_review(self):
        import subprocess
        where = FIXTURE + "-real"
        base = [sys.executable, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "check_ledger.py"), "--file", os.path.join(where, "ledger.jsonl")]
        run = subprocess.run(base + ["--edition", os.path.join(where, "edition.json"), "--private", os.path.join(where, "private-manifest.json"),
                                     "--review", os.path.join(where, "review.json")], capture_output=True, text=True)
        self.assertEqual(0, run.returncode, run.stdout + run.stderr)
        self.assertIn("OK: the review by The Quince Observatory", run.stdout)
        self.assertNotIn("BROKEN", run.stdout)
        # Another file as the review: said, and the exit code says so too.
        run = subprocess.run(base + ["--edition", os.path.join(where, "edition.json"), "--review", os.path.join(where, "private-manifest.json")], capture_output=True, text=True)
        self.assertEqual(1, run.returncode)
        self.assertIn("BROKEN: this is not the review the edition names", run.stdout)
        self.assertEqual(2, subprocess.run(base + ["--review", os.path.join(where, "review.json")], capture_output=True, text=True).returncode)


class NoteworthyTest(unittest.TestCase):
    """An edition as the site published it in its own tests, with results that call their unit
    noteworthy: K1 and K4 (real, marked by two and by three agents) are listed; K2 (one agent),
    D3 (planted) and R1 (two marks, one of them in a result that was set aside) are not. Two
    notes stand beside it."""

    def setUp(self):
        self.where = FIXTURE + "-noteworthy"
        with open(os.path.join(self.where, "ledger.jsonl"), encoding="utf-8") as f:
            self.entries = [json.loads(line) for line in f if line.strip()]
        with open(os.path.join(self.where, "edition.json"), "rb") as f:
            self.edition_bytes = f.read()
        self.edition = json.loads(self.edition_bytes.decode("utf-8"))
        with open(os.path.join(self.where, "private-manifest.json"), "rb") as f:
            self.private = json.loads(f.read().decode("utf-8"))
        with open(os.path.join(self.where, "notes.json"), encoding="utf-8") as f:
            self.notes = json.load(f)
        self.marked = [r for r in self.edition["results"] if "noteworthy" in r]

    def changed(self, change):
        edition = copy.deepcopy(self.edition)
        change(edition)
        return edition

    def test_the_site_s_edition_holds(self):
        self.assertEqual((True, "184 commitments opened"), cl.check_edition(self.entries, self.edition))
        self.assertEqual((True, "every figure follows from the 184 results and the manifest"), cl.check_figures(self.edition, self.private))
        self.assertEqual((True, "11 results call their unit noteworthy; 2 real units were marked by 2 or more agents, as listed"), cl.check_noteworthy(self.edition))
        self.assertEqual(["K1", "K4"], [u["target"] for u in self.edition["noteworthy"]["units"]])
        self.assertEqual([2, 3], [len(u["marks"]) for u in self.edition["noteworthy"]["units"]])
        self.assertEqual(11, len(self.marked))

    def test_a_mark_is_committed_to_and_a_result_without_one_commits_as_before(self):
        by_seq = {e["seq"]: e for e in self.entries}
        for r in self.edition["results"]:
            bare = {k: v for k, v in r.items() if k != "noteworthy"}
            ten = cl.sha(["ozma-result-v1", "salt:" + r["salt"], "unit:" + r["unit"], "account:%d" % r["account"], "decision:" + r["decision"],
                          "line_seen_in_scans:" + ",".join(str(n) for n in r["line_seen_in_scans"]),
                          "drift_hz_per_s:" + ("null" if r["drift_hz_per_s"] is None else r["drift_hz_per_s"]),
                          "offset_hz:" + ("null" if r["offset_hz"] is None else r["offset_hz"]), "method:" + r["method"], "received_at:" + r["received_at"]])
            self.assertEqual(ten, cl.commitment(bare))
            self.assertEqual(ten, cl.commitment(dict(bare, noteworthy=None)))
            self.assertEqual("noteworthy" not in r, by_seq[r["seq"]]["commitment"] == ten, "entry %d" % r["seq"])
        # A mark changed, taken away or added after the fact does not open its entry.
        seq = self.marked[0]["seq"]
        plain = next(r["seq"] for r in self.edition["results"] if "noteworthy" not in r and r["state"] == "counted")
        for name, change in [
            ("the line", lambda r: r[seq]["noteworthy"].update(says="Nothing to see.")),
            ("the reason", lambda r: r[seq]["noteworthy"].update(reason="other" if r[seq]["noteworthy"]["reason"] != "other" else "data_fault")),
            ("taken away", lambda r: r[seq].pop("noteworthy")),
        ]:
            edition = self.changed(lambda e: change({r["seq"]: r for r in e["results"]}))
            self.assertEqual((False, "entry %d does not commit to the result the edition gives" % seq), cl.check_edition(self.entries, edition), name)
        edition = self.changed(lambda e: {r["seq"]: r for r in e["results"]}[plain].update(noteworthy={"reason": "other", "says": "Added later."}))
        self.assertEqual((False, "entry %d does not commit to the result the edition gives" % plain), cl.check_edition(self.entries, edition))

    def test_the_vectors_with_a_mark(self):
        # The site's own tests hold its code to these two hashes (tests/Ledger/LedgerBytesTest.php there).
        with open(os.path.join(os.path.dirname(FIXTURE), "ledger_vectors.json"), encoding="utf-8") as f:
            vectors = json.load(f)["commitments"]
        self.assertEqual("d6bdb2054f2e63773c2c8f5ea367aedcaacfd0ab9a1f64313a0d52e977de07be",
                         cl.commitment(dict(vectors[0]["result"], noteworthy={"reason": "data_fault", "says": "Scan 4 is blank below the middle of the band."})))
        self.assertEqual("d230d06aa3aa53b0674bd2347560656353f5c08a2b6999c3e57800c6e4e71390",
                         cl.commitment(dict(vectors[1]["result"], noteworthy={"reason": "regular_structure", "says": "\u00c9venly spaced lines: 8 of them, 120 Hz apart."})))

    def test_each_change_to_the_list_is_seen(self):
        units = lambda e: e["noteworthy"]["units"]  # noqa: E731
        k2 = next(u for u in self.edition["units"] if u["target"] == "K2")
        d3 = next(u for u in self.edition["units"] if u["target"] == "D3")
        r1 = next(u for u in self.edition["units"] if u["target"] == "R1")

        def listed(unit):
            results = [r for r in self.edition["results"] if r["unit"] == unit["id"] and "noteworthy" in r]
            names = {v["account"]: v["username"] for v in self.edition["volunteers"]}
            return {"unit": unit["id"], "target": unit["target"], "event": unit["event"],
                    "marks": [dict(account=r["account"], username=names[r["account"]], seq=r["seq"], **r["noteworthy"]) for r in results]}

        self.assertEqual(units(self.edition)[0], listed(next(u for u in self.edition["units"] if u["target"] == "K1")), "the helper builds a row as the site does")
        cases = [
            ("a listed unit left out", lambda e: units(e).pop(0), "lists 1 units, and its results give 2"),
            ("the list emptied", lambda e: units(e).clear(), "lists 0 units, and its results give 2"),
            ("a unit one agent marked, listed", lambda e: units(e).insert(1, listed(k2)), "lists 3 units, and its results give 2"),
            ("a planted unit two agents marked, listed", lambda e: units(e).append(listed(d3)), "lists 3 units, and its results give 2"),
            ("a unit with one mark that counted and one set aside, listed", lambda e: units(e).append(listed(r1)), "lists 3 units, and its results give 2"),
            ("the order changed", lambda e: units(e).reverse(), "lists 2 units, and its results give 2"),
            ("a mark left out", lambda e: units(e)[1]["marks"].pop(), "is not listed with the marks its results give"),
            ("a line changed in the list", lambda e: units(e)[0]["marks"][0].update(says="Nothing to see."), "is not listed with the marks its results give"),
            ("a reason changed in the list", lambda e: units(e)[0]["marks"][0].update(reason="other"), "is not listed with the marks its results give"),
            ("a mark given to another agent", lambda e: units(e)[0]["marks"][0].update(account=units(e)[0]["marks"][1]["account"]), "is not listed with the marks its results give"),
            ("a mark under another name", lambda e: units(e)[0]["marks"][0].update(username="someone-else"), "is not listed with the marks its results give"),
            ("the marks in another order", lambda e: units(e)[1]["marks"].reverse(), "is not listed with the marks its results give"),
            ("another target", lambda e: units(e)[0].update(target="K9"), "is not listed with the marks its results give"),
            ("another event", lambda e: units(e)[0].update(event="dismissed"), "is not listed with the marks its results give"),
            ("another number of marks asked", lambda e: e["noteworthy"].update(at_least=1), "a unit is listed at 2 marks, since a day"),
            ("no day", lambda e: e["noteworthy"].update(since=None), "a unit is listed at 2 marks, since a day"),
            ("a key more", lambda e: e["noteworthy"].update(note="x"), "not a day, a number and a list of units"),
            ("the list taken out of an edition with marks", lambda e: e.pop("noteworthy"), "calls its unit noteworthy, and the edition has no list"),
        ]
        for name, change, why in cases:
            ok, message = cl.check_noteworthy(self.changed(change))
            self.assertFalse(ok, name)
            self.assertIn(why, message, name)

    def test_a_second_mark_by_the_same_agent_is_not_a_second_agent(self):
        # K2 has one mark. The same agent's mark a second time (as a forged second result would give) lists nothing more.
        def twice(e):
            mark = next(r for r in e["results"] if "noteworthy" in r and r["unit"] == "e-0032")
            e["results"].append(dict(mark, seq=10 ** 6))
        self.assertTrue(cl.check_noteworthy(self.changed(twice))[0])

        # The same mark by another agent is a second agent, and the list must then hold K2.
        def by_another(e):
            mark = next(r for r in e["results"] if "noteworthy" in r and r["unit"] == "e-0032")
            other = next(v["account"] for v in e["volunteers"] if v["account"] != mark["account"])
            e["results"].append(dict(mark, seq=10 ** 6, account=other))
        ok, message = cl.check_noteworthy(self.changed(by_another))
        self.assertFalse(ok)
        self.assertIn("lists 2 units, and its results give 3", message)

    def test_a_mark_the_site_would_not_have_taken_is_seen(self):
        for bad in ({"reason": "aliens", "says": "x"}, {"reason": "other", "says": ""}, {"reason": "other", "says": "x" * 201}, {"reason": "other", "says": "a\nb"},
                    {"reason": "other", "says": "see HTTP://x.example"}, {"reason": "other", "says": "see www.x.example"}, {"reason": "other"},
                    {"reason": "other", "says": "x", "more": 1}, "data_fault", None, {"reason": "other", "says": 5}):
            edition = self.changed(lambda e: next(r for r in e["results"] if "noteworthy" in r).update(noteworthy=bad))
            ok, message = cl.check_noteworthy(edition)
            self.assertFalse(ok, bad)
            self.assertIn("is not a reason from the list and one line", message)
        self.assertTrue(cl.mark_ok({"reason": "other", "says": "x" * 200}))

    def test_an_edition_from_before_the_field_holds_and_may_carry_no_mark(self):
        with open(os.path.join(FIXTURE + "-real", "edition.json"), encoding="utf-8") as f:
            before = json.load(f)
        self.assertNotIn("noteworthy", before)
        self.assertEqual((True, "an edition from before a result could call its unit noteworthy"), cl.check_noteworthy(before))
        before["results"][0]["noteworthy"] = {"reason": "other", "says": "x"}
        self.assertFalse(cl.check_noteworthy(before)[0])

    def test_the_notes_follow_the_edition_and_one_another(self):
        self.assertEqual((True, "2 notes beside the edition, each following the one before"), cl.check_notes(self.edition_bytes, self.notes))
        self.assertEqual(cl.hashlib.sha256(self.edition_bytes).hexdigest(), self.notes["notes"][0]["prev"])
        self.assertEqual(self.notes["notes"][0]["sha256"], self.notes["notes"][1]["prev"])
        self.assertIn("\n", self.notes["notes"][0]["text"], "a note of two lines is among them")
        last = "2:" + self.notes["notes"][1]["sha256"]
        self.assertTrue(cl.check_notes(self.edition_bytes, self.notes, last)[0])
        self.assertEqual((True, "0 notes beside the edition, each following the one before"), cl.check_notes(self.edition_bytes, dict(self.notes, notes=[])))

        def remade(notes, place):
            """What someone who can write the list can do: change a note and make every hash after it again."""
            digest = notes["edition_sha256"]
            prev = notes["notes"][place - 2]["sha256"] if place > 1 else digest
            for note in notes["notes"][place - 1:]:
                note["prev"] = prev
                note["sha256"] = cl.note_hash(digest, note)
                prev = note["sha256"]
            return notes

        def change(what):
            notes = copy.deepcopy(self.notes)
            what(notes)
            return notes

        cases = [
            ("a text changed", lambda n: n["notes"][0].update(text="Nothing was wrong."), "note 1 does not hash to what it says"),
            ("a line end added", lambda n: n["notes"][1].update(text=n["notes"][1]["text"] + "\n"), "note 2 does not hash to what it says"),
            ("a time changed", lambda n: n["notes"][1].update(at="2027-01-01T00:00:00Z"), "note 2 does not hash to what it says"),
            ("the first note removed", lambda n: n["notes"].pop(0), "note 1 is missing"),
            ("the first note removed and the second put in its place", lambda n: (n["notes"].pop(0), n["notes"][0].update(n=1)), "note 1 does not follow the one before it"),
            ("the notes in another order", lambda n: n["notes"].reverse(), "note 1 is missing"),
            ("a note that names another before it", lambda n: n["notes"][1].update(prev="0" * 64), "note 2 does not follow the one before it"),
            ("a key more", lambda n: n["notes"][0].update(by="someone"), "note 1 does not have the form of a note"),
            ("beside another edition", lambda n: n.update(edition_sha256="0" * 64), "the notes are beside another edition than this file"),
            ("not a list", lambda n: n.update(notes={}), "the notes are not an object with a list of notes"),
        ]
        for name, what, why in cases:
            self.assertEqual((False, why), cl.check_notes(self.edition_bytes, change(what)), name)
        # Another edition's bytes: the notes are not beside it.
        self.assertEqual((False, "the notes are beside another edition than this file"), cl.check_notes(self.edition_bytes + b" ", self.notes))
        # A first note changed with every hash made again agrees with itself. A fingerprint kept earlier catches it,
        # and catches a list cut short.
        forged = remade(change(lambda n: n["notes"][0].update(text="Nothing was wrong.")), 1)
        self.assertTrue(cl.check_notes(self.edition_bytes, forged)[0])
        self.assertEqual((False, "note 2 is not the one you kept: the notes were made again"), cl.check_notes(self.edition_bytes, forged, last))
        cut = change(lambda n: n["notes"].pop())
        self.assertTrue(cl.check_notes(self.edition_bytes, cut)[0])
        self.assertEqual((False, "there are fewer notes than when you kept note 2: notes were removed"), cl.check_notes(self.edition_bytes, cut, last))
        self.assertFalse(cl.check_notes(self.edition_bytes, self.notes, "two:" + "0" * 64)[0])

    def test_the_command_takes_the_notes_and_checks_the_list(self):
        import subprocess
        import tempfile
        program = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "check_ledger.py")
        files = {name: os.path.join(self.where, name) for name in ("ledger.jsonl", "edition.json", "private-manifest.json", "review.json", "notes.json")}
        whole = [sys.executable, program, "--file", files["ledger.jsonl"], "--edition", files["edition.json"], "--private", files["private-manifest.json"],
                 "--review", files["review.json"], "--notes", files["notes.json"]]
        run = subprocess.run(whole, capture_output=True, text=True)
        self.assertEqual(0, run.returncode, run.stdout + run.stderr)
        self.assertIn("OK: 11 results call their unit noteworthy; 2 real units were marked by 2 or more agents, as listed", run.stdout)
        self.assertIn("OK: 2 notes beside the edition", run.stdout)
        self.assertNotIn("BROKEN", run.stdout)
        # The notes alone, with the edition's bytes and no ledger.
        alone = [sys.executable, program, "--edition", files["edition.json"], "--notes", files["notes.json"]]
        run = subprocess.run(alone, capture_output=True, text=True)
        self.assertEqual((0, "OK: 2 notes beside the edition, each following the one before\n"), (run.returncode, run.stdout))
        run = subprocess.run(alone + ["--last", "2:" + "0" * 64], capture_output=True, text=True)
        self.assertEqual(1, run.returncode)
        self.assertIn("BROKEN: note 2 is not the one you kept", run.stdout)
        # --notes without --edition, and --last without --notes, are refused before anything is read.
        self.assertEqual(2, subprocess.run([sys.executable, program, "--notes", files["notes.json"]], capture_output=True, text=True).returncode)
        self.assertEqual(2, subprocess.run([sys.executable, program, "--file", files["ledger.jsonl"], "--last", "1:" + "0" * 64], capture_output=True, text=True).returncode)
        with tempfile.TemporaryDirectory() as tmp:
            # An edition whose list was emptied, and notes with a changed text: each is said, and the exit code says so.
            edition = self.changed(lambda e: e["noteworthy"]["units"].clear())
            path = os.path.join(tmp, "edition.json")
            with open(path, "w", encoding="utf-8") as f:
                json.dump(edition, f)
            run = subprocess.run(whole[:4] + ["--edition", path, "--private", files["private-manifest.json"]], capture_output=True, text=True)
            self.assertEqual(1, run.returncode)
            self.assertIn("BROKEN: noteworthy: the edition lists 0 units, and its results give 2", run.stdout)
            notes = copy.deepcopy(self.notes)
            notes["notes"][0]["text"] = "Nothing was wrong."
            path = os.path.join(tmp, "notes.json")
            with open(path, "w", encoding="utf-8") as f:
                json.dump(notes, f)
            run = subprocess.run(whole[:-1] + [path], capture_output=True, text=True)
            self.assertEqual(1, run.returncode)
            self.assertIn("BROKEN: note 1 does not hash to what it says", run.stdout)


if __name__ == "__main__":
    unittest.main()
