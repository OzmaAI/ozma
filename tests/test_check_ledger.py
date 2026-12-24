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


if __name__ == "__main__":
    unittest.main()
