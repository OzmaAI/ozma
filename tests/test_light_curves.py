"""A second kind of unit: a light curve, one star's brightness over time. How it is fetched, checked
and read, the form of its result, and the command. Against stand-ins on this machine; nothing goes
to the network. Every number here is made up.

    python3 -m unittest tests/test_light_curves.py
"""
import hashlib
import importlib.util
import io
import json
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
OZMA_PY = os.path.join(os.path.dirname(HERE), "ozma.py")
spec = importlib.util.spec_from_file_location("ozma", OZMA_PY)
ozma = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ozma)

sys.path.insert(0, HERE)
from test_ozma import ABOUT, PNG, SHAPE, VALUES, StandIn, as_json, npy  # noqa: E402

COLUMNS = ["day", "flux", "flux_err", "flags", "centroid_col", "centroid_row"]
ROWS = 12
# Twelve rows a quarter of a day apart, with a dip in rows 5 to 7. Every number is one a 32-bit float holds exactly.
TABLE = [[i * 0.25, 0.875 if 5 <= i <= 7 else 1.0, 0.0078125, 16.0 if i == 9 else 0.0, (i % 3 - 1) * 0.125, (i % 2) * 0.0625] for i in range(ROWS)]
FLAT = [number for row in TABLE for number in row]
HITS = [{"start_day": 1.25, "end_day": 1.75, "depth": 0.125}]
CURVE = {"format": "ozma-lightcurve-v1", "id": "c-00007", "shape": [ROWS, 6], "columns": COLUMNS, "cadence_days": 0.25,
         "search": {"program": "dips-1", "threshold": 5.0, "half_window_days": 1.0, "min_rows": 3, "hits": HITS}}
GIVEN = "Bearer given"


def about(**changes):
    return json.dumps(dict(CURVE, **changes)).encode()


class Case(unittest.TestCase):
    """A site with two campaigns, one of each kind, and the host of their units' files."""

    def setUp(self):
        self.files = {"/units/c-00007.npy": npy((ROWS, 6), FLAT), "/units/c-00007.json": about(),
                      "/units/u-00042.npy": npy(SHAPE, VALUES), "/units/u-00042.json": json.dumps(ABOUT).encode(), "/units/u-00042.png": PNG}
        self.host = StandIn(lambda method, path, headers, body: (200, {}, self.files[path]) if path in self.files else (404, {}, b"no"))
        self.site = StandIn(self.site_answer)
        self.addCleanup(self.host.close)
        self.addCleanup(self.site.close)
        self.held = None                        # what the site says is held on the campaign of light curves; None: the one lease

    def curve_lease(self, **changes):
        unit = {"id": "c-00007", "target": None, "bundle_url": self.host.address, "metadata": {"points": ROWS, "span_days": 2.75},
                "payload_sha256": hashlib.sha256(self.files["/units/c-00007.npy"] + self.files["/units/c-00007.json"]).hexdigest()}
        answer = {"lease": 52, "expires_at": "2027-01-10T12:20:00+00:00", "qualifying": False, "campaign": "dips", "unit_format": "light-curve",
                  "instruction_sha256": "cd" * 32, "unit": unit}
        answer.update(changes)
        return answer

    def scan_lease(self, **changes):
        unit = {"id": "u-00042", "target": "HIP 1234", "bundle_url": self.host.address,
                "metadata": {"scan_count": 6, "off_scans": [2, 4, 6], "half_window_hz": 5.0, "max_drift_hz_per_s": 4},
                "payload_sha256": hashlib.sha256(self.files["/units/u-00042.npy"] + self.files["/units/u-00042.json"]).hexdigest()}
        answer = {"lease": 41, "expires_at": "2027-01-10T12:20:00+00:00", "qualifying": False, "campaign": "range", "unit_format": "six-scan",
                  "instruction_sha256": "ab" * 32, "unit": unit}
        answer.update(changes)
        return answer

    def site_answer(self, method, path, headers, body):
        if (method, path) == ("GET", "/api/v1/campaigns"):
            return as_json(200, {"campaigns": [{"slug": "range", "unit_format": "six-scan"}, {"slug": "older"}, {"slug": "dips", "unit_format": "light-curve"}]})
        if headers.get("Authorization") != GIVEN:
            return as_json(401, {"error": "unauthorized"})
        if (method, path) == ("POST", "/api/v1/campaigns/dips/units"):
            return as_json(201, self.curve_lease())
        if (method, path) == ("POST", "/api/v1/campaigns/range/units"):
            return as_json(201, self.scan_lease())
        if (method, path) == ("GET", "/api/v1/campaigns/dips/units"):
            return as_json(200, {"held": [self.curve_lease()] if self.held is None else self.held})
        if (method, path) == ("GET", "/api/v1/campaigns/range/units"):
            return as_json(200, {"held": [self.scan_lease()]})
        if method == "POST" and path.startswith("/api/v1/leases/") and path.endswith("/result"):
            return as_json(200, {"received": True, "said": json.loads(body), "ledger": {"seq": 9, "hash": "ab"}})
        return as_json(404, {"error": "not_found"})

    def client(self):
        return ozma.Client(self.site.address, token="given", bound=False)

    def asked(self):
        """What went to the site, in order."""
        return [(r["method"], r["path"]) for r in self.site.seen]

    def sent(self):
        """The results that went to the site, as bytes."""
        return [r["body"] for r in self.site.seen if r["path"].endswith("/result")]

    def named_again(self, lease):
        """The lease names what the changed files hash to, so that only the one fault is there."""
        lease.unit["payload_sha256"] = hashlib.sha256(self.files["/units/c-00007.npy"] + self.files["/units/c-00007.json"]).hexdigest()
        return lease


class UnitTest(Case):
    def test_a_light_curve_is_fetched_checked_and_read(self):
        site = self.client()
        lease = site.ask("dips")
        self.assertEqual((52, "dips", "light-curve"), (lease.id, lease.campaign, lease.unit_format))
        curve = site.unit(lease)
        self.assertIsInstance(curve, ozma.LightCurve)
        # Two files, and no picture is asked for.
        self.assertEqual(["/units/c-00007.json", "/units/c-00007.npy"], [r["path"] for r in self.host.seen])
        self.assertEqual(("c-00007", None, ROWS, COLUMNS, 0.25), (curve.id, curve.target, curve.rows, curve.columns, curve.cadence_days))
        self.assertEqual(((ROWS, 6), ROWS, 2.75), (curve.shape, curve.points, curve.span_days))
        self.assertEqual(HITS, curve.hits)
        self.assertEqual(("dips-1", 3), (curve.search["program"], curve.search["min_rows"]))
        self.assertEqual(CURVE, curve.about)
        self.assertEqual({"npy": self.files["/units/c-00007.npy"], "json": self.files["/units/c-00007.json"]}, curve.files)
        self.assertEqual(TABLE[0], curve.row(0))
        self.assertEqual(TABLE[11], curve.row(11))
        for name in COLUMNS:
            self.assertEqual([row[COLUMNS.index(name)] for row in TABLE], curve.column(name), name)
        self.assertEqual([0.875] * 3, curve.column("flux")[5:8])
        self.assertTrue(all(isinstance(number, float) for number in curve.column("day") + curve.row(3)))
        for row in (-1, ROWS, 1.0, "1"):
            with self.assertRaises(IndexError):
                curve.row(row)
        with self.assertRaisesRegex(KeyError, "the columns are day, flux"):
            curve.column("time")
        with tempfile.TemporaryDirectory() as d:
            paths = curve.save(os.path.join(d, "units"))
            self.assertEqual({"npy": os.path.join(d, "units", "c-00007.npy"), "json": os.path.join(d, "units", "c-00007.json")}, paths)
            for kind, path in paths.items():
                with open(path, "rb") as f:
                    self.assertEqual(self.files["/units/c-00007." + kind], f.read())
        try:
            import numpy  # noqa: F401
        except ImportError:
            return
        self.assertEqual(((ROWS, 6), 0.875), (curve.numpy().shape, float(curve.numpy()[6, 1])))

    def test_a_six_scan_unit_is_read_as_before_whether_or_not_the_site_names_its_kind(self):
        for answer in (self.scan_lease(), {k: v for k, v in self.scan_lease().items() if k != "unit_format"}, self.scan_lease(unit_format=None)):
            self.host.seen.clear()
            lease = ozma.Lease(answer)
            self.assertEqual("six-scan", lease.unit_format)
            unit = self.client().unit(lease)
            self.assertIsInstance(unit, ozma.Unit)
            self.assertEqual(["/units/u-00042.json", "/units/u-00042.npy", "/units/u-00042.png"], [r["path"] for r in self.host.seen])
            self.assertEqual((SHAPE, [0.0, 0.25, 0.5, 0.75], {"npy", "json", "png"}), (unit.shape, list(unit.row(1, 0)), set(unit.files)))

    def test_a_lease_that_does_not_name_its_kind_is_read_by_what_its_json_file_says(self):
        lease = ozma.Lease({k: v for k, v in self.curve_lease().items() if k != "unit_format"})
        curve = self.client().unit(lease)
        self.assertIsInstance(curve, ozma.LightCurve)
        self.assertEqual(ROWS, curve.rows)

    def test_a_light_curve_is_never_read_by_reference(self):
        # A light curve's .json file that names a place in an archive all the same: the table is still the site's file.
        self.files["/units/c-00007.json"] = about(source={"format": "ozma-source-v1", "scans": [{"url": "https://bldata.berkeley.edu/x.h5", "rows": [[[0, 8]]]}]})
        curve = self.client().unit(ozma.Lease(self.curve_lease()))
        self.assertEqual(TABLE[4], curve.row(4))
        self.assertEqual(["/units/c-00007.json", "/units/c-00007.npy"], [r["path"] for r in self.host.seen])

    def test_a_light_curve_that_is_not_what_was_named_is_refused(self):
        def json_file(**changes):
            return lambda: self.files.__setitem__("/units/c-00007.json", about(**changes))

        def table(shape, values):
            return lambda: self.files.__setitem__("/units/c-00007.npy", npy(shape, values))

        def without(name):
            return lambda: self.files.__setitem__("/units/c-00007.json", json.dumps({k: v for k, v in CURVE.items() if k != name}).encode())

        cases = [
            ("not a table of rows by six columns", table((ROWS, 2, 3), FLAT)),                  # three dimensions
            ("not a table of rows by six columns", table((ROWS * 6,), FLAT)),                    # one
            ("not a table of rows by six columns", table((ROWS + 2, 5), FLAT[:70])),              # five columns
            ("do not describe the same thing", json_file(shape=[ROWS + 1, 6])),                   # another shape than the table's
            ("do not describe the same thing", json_file(shape=[6, ROWS])),
            ("do not describe the same thing", table((ROWS - 1, 6), FLAT[:-6])),                  # a row fewer than the .json file says
            ("do not describe the same thing", without("shape")),
            ("do not describe the same thing", without("cadence_days")),
            ("do not describe the same thing", json_file(cadence_days="0.25")),
            ("do not describe the same thing", without("search")),
            ("do not describe the same thing", json_file(search={"program": "dips-1"})),
            ("do not describe the same thing", json_file(search=dict(CURVE["search"], hits=[[1.25, 1.75, 0.125]]))),
            ("columns are not the six", json_file(columns=["time"] + COLUMNS[1:])),               # a wrong name
            ("columns are not the six", json_file(columns=[COLUMNS[1], COLUMNS[0]] + COLUMNS[2:])),  # the right names in another order
            ("columns are not the six", json_file(columns=COLUMNS[:5])),
            ("columns are not the six", without("columns")),
            ("is not JSON", lambda: self.files.__setitem__("/units/c-00007.json", b"{not json")),
            ("not 32-bit floats", lambda: self.files.__setitem__("/units/c-00007.npy", npy((ROWS, 6), FLAT, descr="<f8"))),
        ]
        for said, change in cases:
            self.setUp()
            change()
            lease = self.named_again(ozma.Lease(self.curve_lease()))
            with self.assertRaisesRegex(ozma.Mismatch, said, msg=said):
                self.client().unit(lease)
            self.doCleanups()

    def test_the_points_the_site_names_are_the_rows_of_the_table(self):
        for points in (ROWS + 1, ROWS - 1, None, float(ROWS) + 0.5, True, str(ROWS)):
            lease = ozma.Lease(self.curve_lease())
            lease.unit["metadata"] = {"points": points, "span_days": 2.75}
            with self.assertRaisesRegex(ozma.Mismatch, "points, and its table has 12 rows", msg=points):
                self.client().unit(lease)
        lease = ozma.Lease(self.curve_lease())
        del lease.unit["metadata"]
        with self.assertRaisesRegex(ozma.Mismatch, "points"):
            self.client().unit(lease)

    def test_the_fingerprint_of_the_two_files_is_held(self):
        lease = ozma.Lease(self.curve_lease())
        self.files["/units/c-00007.npy"] = npy((ROWS, 6), [1.5] + FLAT[1:])
        with self.assertRaisesRegex(ozma.Mismatch, "payload_sha256"):
            self.client().unit(lease)

    def test_the_lease_and_the_json_file_must_name_the_same_kind(self):
        # The site says a light curve, and the file is a six-scan unit's.
        self.files["/units/c-00007.json"] = about(format="ozma-unit-v1")
        with self.assertRaisesRegex(ozma.Mismatch, "the site says it is a light-curve unit, and its .json file says another kind"):
            self.client().unit(self.named_again(ozma.Lease(self.curve_lease())))
        self.files["/units/c-00007.json"] = json.dumps({k: v for k, v in CURVE.items() if k != "format"}).encode()
        with self.assertRaisesRegex(ozma.Mismatch, "says another kind"):
            self.client().unit(self.named_again(ozma.Lease(self.curve_lease())))
        # The site says six-scan, and the file is a light curve's.
        self.files["/units/c-00007.json"] = about()
        with self.assertRaisesRegex(ozma.Mismatch, "the site says it is a six-scan unit, and its .json file says another kind"):
            self.client().unit(self.named_again(ozma.Lease(self.curve_lease(unit_format="six-scan"))))
        # The fingerprint is checked first: a file that was changed is said to be that, and not another kind.
        self.files["/units/c-00007.json"] = about(format="ozma-unit-v1")
        with self.assertRaisesRegex(ozma.Mismatch, "payload_sha256"):
            self.client().unit(ozma.Lease(self.curve_lease(unit=dict(self.curve_lease()["unit"], payload_sha256="00" * 32))))

    def test_a_kind_this_client_does_not_know_is_not_fetched(self):
        lease = ozma.Lease(self.curve_lease(unit_format="picture"))
        with self.assertRaisesRegex(ozma.Unsafe, "a kind this client does not read: 'picture'"):
            self.client().unit(lease)
        self.assertEqual([], self.host.seen)
        with self.assertRaisesRegex(ValueError, "one of these kinds: six-scan, light-curve"):
            self.client().result(lease, "nothing", method="looked")
        self.assertEqual([], self.site.seen)


class FormTest(unittest.TestCase):
    def test_a_light_curve_s_result_has_a_decision_and_a_method_and_no_field_of_a_line(self):
        for word in ("unexplained", "ordinary", "interference", "nothing", "unsure"):
            self.assertEqual([], ozma.check_result(word, method="computed", unit_format="light-curve"), word)
        self.assertEqual(("unexplained", "ordinary", "interference", "nothing", "unsure"), ozma.LIGHT_CURVE_DECISIONS)
        mark = {"reason": "regular_structure", "says": "dips every 0.5 days"}
        self.assertEqual([], ozma.check_result("ordinary", method="both", note="n" * 300, noteworthy=mark, unit_format="light-curve"))
        self.assertEqual(["form.decision", "form.method", "form.note", "form.noteworthy"],
                         ozma.check_result("signal", method="guessed", note="n" * 301, noteworthy={"reason": "other"}, unit_format="light-curve"))
        self.assertEqual(["form.missing.method"], ozma.check_result("ordinary", unit_format="light-curve"))

    def test_a_field_of_a_line_on_a_light_curve_is_refused_whatever_it_holds(self):
        for fields in ({"line_seen_in_scans": []}, {"drift_hz_per_s": None}, {"offset_hz": None}, {"line_seen_in_scans": [1], "drift_hz_per_s": 0.1, "offset_hz": 2.0},
                       {"line_seen_in_scans": [], "drift_hz_per_s": None, "offset_hz": None}):
            self.assertEqual(["form.unknown_field"], ozma.check_result("ordinary", method="computed", unit_format="light-curve", **fields), fields)
        # As on the site: a field too many is all that is said of such a result.
        self.assertEqual(["form.unknown_field"], ozma.check_result("signal", [], method="guessed", unit_format="light-curve"))
        self.assertEqual(["form.missing.method", "form.unknown_field"], ozma.check_result("ordinary", [], unit_format="light-curve"))

    def test_ordinary_is_not_a_word_of_a_six_scan_result(self):
        self.assertEqual(["form.decision"], ozma.check_result("ordinary", [], None, None, "computed"))
        self.assertEqual(["form.decision"], ozma.check_result("ordinary", [], None, None, "computed", unit_format="six-scan"))
        self.assertNotIn("ordinary", ozma.DECISIONS)
        self.assertIn("ordinary is a light curve's word", ozma._why("form.decision", "", "six-scan"))
        self.assertIn("ordinary, interference", ozma._why("form.decision", "", "light-curve"))

    def test_a_six_scan_result_still_needs_its_fields_of_a_line(self):
        self.assertEqual([], ozma.check_result("nothing", [], None, None, "looked"))
        self.assertEqual(["form.missing.line_seen_in_scans", "form.missing.drift_hz_per_s", "form.missing.offset_hz"], ozma.check_result("nothing", method="looked"))
        self.assertEqual(["form.missing.offset_hz", "form.missing.method"], ozma.check_result("nothing", [], None))
        # None is an answer for the two numbers, and is not one for the scans.
        self.assertEqual(["form.line_seen_in_scans"], ozma.check_result("nothing", None, None, None, "looked"))
        self.assertIn("if the unit is a light curve, say so", ozma._why("form.missing.drift_hz_per_s", "", "six-scan"))

    def test_a_kind_that_is_none_of_the_two_is_not_checked_as_either(self):
        for kind in ("lightcurve", "", None, 6):
            with self.assertRaises(ValueError, msg=kind):
                ozma.check_result("nothing", method="looked", unit_format=kind)


class ResultTest(Case):
    def test_a_light_curve_s_result_is_sent_with_its_four_fields_and_no_other(self):
        site = self.client()
        lease = site.ask("dips")
        answer = site.result(lease, decision="ordinary", method="computed")
        self.assertEqual({"decision": "ordinary", "method": "computed", "note": ""}, answer["said"])
        self.assertEqual({"seq": 9, "hash": "ab"}, answer["ledger"])
        self.assertEqual(("POST", "/api/v1/leases/52/result"), self.asked()[-1])
        self.assertEqual(b'{"decision": "ordinary", "method": "computed", "note": ""}', self.sent()[-1])
        mark = {"reason": "data_fault", "says": "The flags are set in every row."}
        self.assertEqual({"decision": "unsure", "method": "both", "note": "a note", "noteworthy": mark},
                         site.result(lease, "unsure", method="both", note="a note", noteworthy=mark)["said"])
        # With the lease's number alone, the caller says what the unit is made of.
        self.assertEqual({"decision": "nothing", "method": "looked", "note": ""}, site.result(52, "nothing", method="looked", unit_format="light-curve")["said"])
        self.assertEqual(3, len(self.sent()))

    def test_a_light_curve_s_result_with_a_field_of_a_line_is_not_sent(self):
        site = self.client()
        lease = site.ask("dips")
        for fields in ({"line_seen_in_scans": []}, {"drift_hz_per_s": 0.0}, {"offset_hz": None}, {"line_seen_in_scans": [], "drift_hz_per_s": None, "offset_hz": None}):
            with self.assertRaises(ValueError) as caught:
                site.result(lease, decision="ordinary", method="computed", **fields)
            self.assertIn("not sent", str(caught.exception))
            self.assertIn("form.unknown_field", str(caught.exception))
            self.assertIn("leave out line_seen_in_scans, drift_hz_per_s, offset_hz", str(caught.exception))
        # The call of a six-scan result, made for a light curve.
        with self.assertRaisesRegex(ValueError, "form.unknown_field"):
            site.result(lease, "nothing", [], None, None, "looked")
        with self.assertRaisesRegex(ValueError, "form.unknown_field"):
            site.result(52, "nothing", [], None, None, "looked", unit_format="light-curve")
        self.assertEqual([], self.sent())

    def test_a_six_scan_result_that_says_ordinary_or_lacks_its_fields_is_not_sent(self):
        site = self.client()
        lease = site.ask("range")
        with self.assertRaises(ValueError) as caught:
            site.result(lease, "ordinary", [], None, None, "computed")
        self.assertIn("form.decision (one of: unexplained, interference, nothing, unsure; ordinary is a light curve's word, a photometry table's and a spectrum's)", str(caught.exception))
        with self.assertRaisesRegex(ValueError, "form.missing.line_seen_in_scans .*form.missing.drift_hz_per_s .*form.missing.offset_hz"):
            site.result(lease, decision="nothing", method="looked")
        # A number alone is taken for a six-scan unit's lease.
        with self.assertRaisesRegex(ValueError, "form.missing.line_seen_in_scans"):
            site.result(41, decision="ordinary", method="computed")
        with self.assertRaisesRegex(ValueError, "form.decision"):
            site.result(41, "ordinary", [], None, None, "computed")
        self.assertEqual([], self.sent())
        # And a six-scan result in order goes as it always did, the kind named or not.
        want = b'{"decision": "nothing", "line_seen_in_scans": [], "drift_hz_per_s": null, "offset_hz": null, "method": "looked", "note": ""}'
        site.result(lease, "nothing", [], None, None, "looked")
        site.result(41, "nothing", [], None, None, "looked")
        site.result(41, "nothing", [], None, None, "looked", unit_format="six-scan")
        self.assertEqual([want] * 3, self.sent())

    def test_a_lease_and_a_kind_that_disagree_are_not_sent(self):
        site = self.client()
        with self.assertRaisesRegex(ValueError, "the lease is for a light-curve unit, and unit_format says six-scan"):
            site.result(site.ask("dips"), "nothing", [], None, None, "looked", unit_format="six-scan")
        with self.assertRaisesRegex(ValueError, "the lease is for a six-scan unit, and unit_format says light-curve"):
            site.result(site.ask("range"), "ordinary", method="computed", unit_format="light-curve")
        with self.assertRaisesRegex(ValueError, "one of these kinds"):
            site.result(41, "ordinary", method="computed", unit_format="lightcurve")
        self.assertEqual([], self.sent())

    def test_whether_a_lease_is_a_light_curve_is_looked_up_among_the_units_held(self):
        site = self.client()
        self.assertTrue(site.is_light_curve(ozma.Lease(self.curve_lease())))
        self.assertFalse(site.is_light_curve(ozma.Lease(self.scan_lease())))
        self.assertEqual([], self.site.seen, "a Lease says it, and nothing is asked")
        self.assertTrue(site.is_light_curve(52))
        # Only a campaign whose units are light curves is asked what is held on it.
        self.assertEqual([("GET", "/api/v1/campaigns"), ("GET", "/api/v1/campaigns/dips/units")], self.asked())
        self.assertFalse(site.is_light_curve(41))
        self.assertFalse(site.is_light_curve(53))
        self.held = []
        self.assertFalse(site.is_light_curve(52))
        for bad in (0, True, "52", None):
            with self.assertRaises(ValueError):
                site.is_light_curve(bad)


class CommandTest(Case):
    """`python3 ozma.py ...` on a campaign of light curves."""

    def run_main(self, argv):
        out = io.StringIO()
        code = ozma.main(argv, environ={"OZMA_SITE": self.site.address}, stdout=out, make=lambda address, **given: ozma.Client(address, token="given", bound=False))
        return code, json.loads(out.getvalue())

    def test_ask_shows_the_table_s_geometry_and_not_a_window_s(self):
        with tempfile.TemporaryDirectory() as d:
            code, answer = self.run_main(["ask", "dips", "--save", d])
            self.assertEqual((0, "ok"), (code, answer["status"]))
            got = answer["result"]
            self.assertEqual((52, "dips", "light-curve"), (got["lease"], got["campaign"], got["unit_format"]))
            self.assertEqual({"id": "c-00007", "target": None, "metadata": {"points": ROWS, "span_days": 2.75}, "shape": [ROWS, 6], "columns": COLUMNS,
                              "cadence_days": 0.25, "search": CURVE["search"]}, got["unit"])
            self.assertEqual({"npy": os.path.join(d, "c-00007.npy"), "json": os.path.join(d, "c-00007.json")}, got["files"])
            self.assertEqual(["c-00007.json", "c-00007.npy"], sorted(os.listdir(d)))
            code, answer = self.run_main(["held", "dips", "--save", d])
            self.assertEqual((0, ["light-curve"], [COLUMNS]), (code, [got["unit_format"] for got in answer["result"]], [got["unit"]["columns"] for got in answer["result"]]))
            # A six-scan unit is shown as it was, with its kind said.
            code, answer = self.run_main(["ask", "range", "--save", d])
            got = answer["result"]
            self.assertEqual((0, "six-scan", [6, 2, 4], 2.5), (code, got["unit_format"], got["unit"]["shape"], got["unit"]["channel_hz"]))
            self.assertEqual({"npy", "json", "png"}, set(got["files"]))
            self.assertNotIn("columns", got["unit"])

    def test_a_light_curve_s_result_needs_no_scans_drift_or_offset(self):
        code, answer = self.run_main(["result", "52", "--decision", "ordinary", "--method", "computed"])
        self.assertEqual(0, code, answer)
        self.assertEqual({"seq": 9, "hash": "ab"}, answer["result"]["ledger"])
        # The command has the lease's number only: it finds the lease among the light curves held, and then sends.
        self.assertEqual([("GET", "/api/v1/campaigns"), ("GET", "/api/v1/campaigns/dips/units"), ("POST", "/api/v1/leases/52/result")], self.asked())
        self.assertEqual([b'{"decision": "ordinary", "method": "computed", "note": ""}'], self.sent())
        # Told the kind, it looks nothing up.
        self.site.seen.clear()
        code, answer = self.run_main(["result", "52", "--unit-format", "light-curve", "--decision", "unsure", "--method", "looked", "--note", "faint",
                                      "--noteworthy", "other", "--says", "the flux steps down at day 2"])
        self.assertEqual(0, code, answer)
        self.assertEqual([("POST", "/api/v1/leases/52/result")], self.asked())
        self.assertEqual({"decision": "unsure", "method": "looked", "note": "faint", "noteworthy": {"reason": "other", "says": "the flux steps down at day 2"}}, json.loads(self.sent()[0]))

    def test_a_six_scan_result_still_needs_them(self):
        # Lease 41 is no light curve that is held: a result without the three fields is not sent.
        code, answer = self.run_main(["result", "41", "--decision", "nothing", "--method", "looked"])
        self.assertEqual((1, "bad_field"), (code, answer["error"]["code"]))
        self.assertIn("form.missing.line_seen_in_scans", answer["error"]["message"])
        self.assertIn("if the unit is a light curve, say so", answer["error"]["message"])
        code, answer = self.run_main(["result", "41", "--unit-format", "six-scan", "--decision", "nothing", "--method", "looked"])
        self.assertEqual((1, "bad_field"), (code, answer["error"]["code"]))
        code, answer = self.run_main(["result", "41", "--decision", "nothing", "--scans", "none", "--method", "looked"])
        self.assertEqual((1, "bad_field"), (code, answer["error"]["code"]))
        self.assertIn("form.missing.drift_hz_per_s", answer["error"]["message"])
        self.assertNotIn("form.missing.line_seen_in_scans", answer["error"]["message"])
        code, answer = self.run_main(["result", "41", "--decision", "ordinary", "--scans", "none", "--drift", "none", "--offset", "none", "--method", "looked"])
        self.assertEqual((1, "bad_field"), (code, answer["error"]["code"]))
        self.assertIn("ordinary is a light curve's word", answer["error"]["message"])
        self.assertEqual([], self.sent())
        # With the three it goes, and nothing is looked up on the way.
        self.site.seen.clear()
        code, answer = self.run_main(["result", "41", "--decision", "nothing", "--scans", "none", "--drift", "none", "--offset", "none", "--method", "looked"])
        self.assertEqual(0, code, answer)
        self.assertEqual([("POST", "/api/v1/leases/41/result")], self.asked())
        self.assertEqual([b'{"decision": "nothing", "line_seen_in_scans": [], "drift_hz_per_s": null, "offset_hz": null, "method": "looked", "note": ""}'], self.sent())

    def test_a_light_curve_s_result_with_a_field_of_a_line_is_not_sent(self):
        for more in (["--scans", "none"], ["--drift", "0.1"], ["--scans", "none", "--drift", "none", "--offset", "none"]):
            code, answer = self.run_main(["result", "52", "--unit-format", "light-curve", "--decision", "ordinary", "--method", "computed"] + more)
            self.assertEqual((1, "bad_field"), (code, answer["error"]["code"]), more)
            self.assertIn("form.unknown_field", answer["error"]["message"])
        self.assertEqual([], self.site.seen)

    def test_check_result_reads_the_form_of_either_kind_and_sends_nothing(self):
        code, answer = self.run_main(["check-result", "--unit-format", "light-curve", "--decision", "ordinary", "--method", "computed"])
        self.assertEqual((0, {"status": "ok", "result": {"refusals": []}}), (code, answer))
        code, answer = self.run_main(["check-result", "--unit-format", "light-curve", "--decision", "ordinary", "--method", "computed", "--offset", "none"])
        self.assertEqual((1, ["form.unknown_field"]), (code, answer["error"]["refusals"]))
        # Not told the kind, it reads a six-scan result: it sends nothing, so it has no lease to look up.
        code, answer = self.run_main(["check-result", "--decision", "ordinary", "--method", "computed"])
        self.assertEqual((1, ["form.missing.line_seen_in_scans", "form.missing.drift_hz_per_s", "form.missing.offset_hz"]), (code, answer["error"]["refusals"]))
        code, answer = self.run_main(["check-result", "--decision", "ordinary", "--scans", "none", "--drift", "none", "--offset", "none", "--method", "computed"])
        self.assertEqual((1, ["form.decision"]), (code, answer["error"]["refusals"]))
        self.assertIn("ordinary is a light curve's word", answer["error"]["message"])
        self.assertEqual([], self.site.seen)


if __name__ == "__main__":
    unittest.main()
