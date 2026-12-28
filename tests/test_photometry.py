"""A third kind of unit: a photometry table, one star's brightness in seven bands of the infrared.
How it is fetched, checked and read, its fixed measure, the form of its result, and the command.
Against stand-ins on this machine; nothing goes to the network. Every number here is made up,
except those of the instruction's own worked examples.

    python3 -m unittest tests/test_photometry.py
"""
import hashlib
import importlib.util
import io
import json
import math
import os
import struct
import sys
import tempfile
import unittest
import unittest.mock

HERE = os.path.dirname(os.path.abspath(__file__))
OZMA_PY = os.path.join(os.path.dirname(HERE), "ozma.py")
spec = importlib.util.spec_from_file_location("ozma", OZMA_PY)
ozma = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ozma)

sys.path.insert(0, HERE)
from test_ozma import as_json, npy  # noqa: E402
from test_light_curves import Case as TwoKinds  # noqa: E402

NAN = float("nan")
BANDS = ["J", "H", "Ks", "W1", "W2", "W3", "W4"]
COLUMNS = ["mag", "mag_err", "snr"]
# The second worked example of the instruction: an excess at W3 and at W4, W1 and W2 at the star's own.
TABLE = [[9.512, 0.022, NAN], [9.105, 0.02, NAN], [8.95, 0.019, NAN], [8.9, 0.023, 45.5], [8.96, 0.02, 52.25], [8.21, 0.021, 40.0], [6.9, 0.09, 12.5]]
FLAT = [number for row in TABLE for number in row]
FLAGS = {"cc_flags": "0000", "ext_flg": 0, "n_2mass": 1, "na": 0, "nb": 1, "ph_qual": "AAAB", "sat": [0.0, 0.0, 0.0, 0.0], "var_flg": "1100"}
EXPECTED = {"jk": [0.55, 0.65], "k_w1": [0.05, 0.02], "k_w2": [-0.02, 0.025], "k_w3": [0.089, 0.039]}
HITS = [{"band": "W3", "excess_mag": 0.651, "sigma": 10.158802}, {"band": "W4", "excess_mag": 1.961, "sigma": 9.081828}]
STAR = {"format": "ozma-photometry-v1", "id": "p-00003", "shape": [7, 3], "columns": COLUMNS, "bands": BANDS,
        "wavelength_um": [1.235, 1.662, 2.159, 3.3526, 4.6028, 11.5608, 22.0883], "flags": FLAGS, "expected": EXPECTED,
        "search": {"program": "colour excess, version 1", "threshold": 3, "hits": HITS}}
NPY, JSON = "/units/p-00003.npy", "/units/p-00003.json"


def f32(value):
    """The number a 32-bit float holds for it: what the table gives back."""
    return struct.unpack("<f", struct.pack("<f", value))[0]


def about(**changes):
    return json.dumps(dict(STAR, **changes)).encode()


def a_star(table=TABLE, **changes):
    """A Photometry made by hand, for the measure alone."""
    told = dict(STAR, **changes)
    return ozma.Photometry({"id": "p-00003", "target": None, "metadata": {"bands": 7}}, {}, told, (7, 3), [f32(n) for row in table for n in row])


class Case(TwoKinds):
    """A site with three campaigns, one of each kind, and the host of their units' files."""

    def setUp(self):
        super().setUp()
        self.files[NPY], self.files[JSON] = npy((7, 3), FLAT), about()
        self.held_stars = None                  # what the site says is held on the campaign of photometry; None: the one lease

    def client(self):
        return ozma.Client(self.site.address, token="given", bound=False)

    def star_lease(self, **changes):
        unit = {"id": "p-00003", "target": None, "bundle_url": self.host.address, "metadata": {"bands": 7},
                "payload_sha256": hashlib.sha256(self.files[NPY] + self.files[JSON]).hexdigest()}
        answer = {"lease": 63, "expires_at": "2027-01-10T12:20:00+00:00", "qualifying": False, "campaign": "infrared", "unit_format": "photometry",
                  "instruction_sha256": "ef" * 32, "unit": unit}
        answer.update(changes)
        return answer

    def site_answer(self, method, path, headers, body):
        if (method, path) == ("GET", "/api/v1/campaigns"):
            return as_json(200, {"campaigns": [{"slug": "range", "unit_format": "six-scan"}, {"slug": "older"}, {"slug": "dips", "unit_format": "light-curve"},
                                               {"slug": "infrared", "unit_format": "photometry"}]})
        if headers.get("Authorization") == "Bearer given":
            if (method, path) == ("POST", "/api/v1/campaigns/infrared/units"):
                return as_json(201, self.star_lease())
            if (method, path) == ("GET", "/api/v1/campaigns/infrared/units"):
                return as_json(200, {"held": [self.star_lease()] if self.held_stars is None else self.held_stars})
        return super().site_answer(method, path, headers, body)

    def named_again(self, lease):
        """The lease names what the changed files hash to, so that only the one fault is there."""
        lease.unit["payload_sha256"] = hashlib.sha256(self.files[NPY] + self.files[JSON]).hexdigest()
        return lease


class UnitTest(Case):
    def test_photometry_is_the_third_kind_and_has_no_line(self):
        self.assertEqual("photometry", ozma.PHOTOMETRY)
        self.assertEqual(("six-scan", "light-curve", "photometry"), ozma.UNIT_FORMATS[:3])
        self.assertEqual(("light-curve", "photometry"), ozma.NO_LINE_FORMATS[:2])
        self.assertEqual(("ozma-photometry-v1", tuple(COLUMNS), tuple(BANDS)), (ozma.PHOTOMETRY_FORMAT, ozma.PHOTOMETRY_COLUMNS, ozma.PHOTOMETRY_BANDS))

    def test_a_photometry_table_is_fetched_checked_and_read(self):
        site = self.client()
        lease = site.ask("infrared")
        self.assertEqual((63, "infrared", "photometry"), (lease.id, lease.campaign, lease.unit_format))
        star = site.unit(lease)
        self.assertIsInstance(star, ozma.Photometry)
        # Two files, and no picture is asked for.
        self.assertEqual([JSON, NPY], [r["path"] for r in self.host.seen])
        self.assertEqual(("p-00003", None, (7, 3), BANDS, COLUMNS), (star.id, star.target, star.shape, star.bands, star.columns))
        self.assertEqual(({"bands": 7}, STAR["wavelength_um"], FLAGS, EXPECTED, HITS), (star.metadata, star.wavelength_um, star.flags, star.expected, star.hits))
        self.assertEqual(("colour excess, version 1", 3), (star.search["program"], star.search["threshold"]))
        self.assertEqual(STAR, star.about)
        self.assertEqual({"npy": self.files[NPY], "json": self.files[JSON]}, star.files)
        self.assertEqual(212, len(star.files["npy"]))
        for band, row in zip(BANDS, TABLE):
            self.assertEqual((f32(row[0]), f32(row[1])), (star.mag(band), star.mag_err(band)), band)
            self.assertEqual([f32(row[0]), f32(row[1])], star.row(band)[:2], band)
            self.assertEqual(3, len(star.row(band)))
        # What the catalogue does not give is not-a-number, as the table holds it, and not None.
        for band in ("J", "H", "Ks"):
            self.assertTrue(isinstance(star.snr(band), float) and math.isnan(star.snr(band)), band)
            self.assertTrue(math.isnan(star.row(band)[2]), band)
        self.assertEqual([45.5, 52.25, 40.0, 12.5], [star.snr(band) for band in BANDS[3:]])
        self.assertEqual([f32(row[0]) for row in TABLE], star.column("mag"))
        self.assertEqual([f32(row[1]) for row in TABLE], star.column("mag_err"))
        for band in ("w3", "K", "W5", 5, None):
            with self.assertRaisesRegex(KeyError, "the bands are J, H, Ks, W1, W2, W3, W4", msg=band):
                star.row(band)
            with self.assertRaises(KeyError, msg=band):
                star.mag(band)
        with self.assertRaisesRegex(KeyError, "the columns are mag, mag_err, snr"):
            star.column("flux")
        with tempfile.TemporaryDirectory() as d:
            paths = star.save(os.path.join(d, "units"))
            self.assertEqual({"npy": os.path.join(d, "units", "p-00003.npy"), "json": os.path.join(d, "units", "p-00003.json")}, paths)
            for kind, path in paths.items():
                with open(path, "rb") as f:
                    self.assertEqual(self.files["/units/p-00003." + kind], f.read())
        try:
            import numpy  # noqa: F401
        except ImportError:
            return
        self.assertEqual(((7, 3), 40.0), (star.numpy().shape, float(star.numpy()[5, 2])))

    def test_a_limit_s_missing_uncertainty_is_read_as_not_a_number(self):
        table = [list(row) for row in TABLE]
        table[6] = [7.4, NAN, 1.25]
        self.files[NPY] = npy((7, 3), [n for row in table for n in row])
        self.files[JSON] = about(flags=dict(FLAGS, ph_qual="AAAU"))
        star = self.client().unit(self.named_again(ozma.Lease(self.star_lease())))
        self.assertTrue(math.isnan(star.mag_err("W4")))
        self.assertEqual((f32(7.4), 1.25), (star.mag("W4"), star.snr("W4")))
        self.assertIsNone(star.sigma("W4"))

    def test_the_other_two_kinds_are_read_as_before(self):
        site = self.client()
        self.assertIsInstance(site.unit(site.ask("dips")), ozma.LightCurve)
        self.assertIsInstance(site.unit(site.ask("range")), ozma.Unit)

    def test_a_lease_that_does_not_name_its_kind_is_read_by_what_its_json_file_says(self):
        lease = ozma.Lease({k: v for k, v in self.star_lease().items() if k != "unit_format"})
        star = self.client().unit(lease)
        self.assertIsInstance(star, ozma.Photometry)
        self.assertEqual(f32(8.95), star.mag("Ks"))

    def test_a_photometry_table_is_never_read_by_reference(self):
        self.files[JSON] = about(source={"format": "ozma-source-v1", "scans": [{"url": "https://bldata.berkeley.edu/x.h5", "rows": [[[0, 8]]]}]})
        star = self.client().unit(self.named_again(ozma.Lease(self.star_lease())))
        self.assertEqual(f32(8.21), star.mag("W3"))
        self.assertEqual([JSON, NPY], [r["path"] for r in self.host.seen])

    def test_a_photometry_table_that_is_not_what_was_named_is_refused(self):
        def json_file(**changes):
            return lambda: self.files.__setitem__(JSON, about(**changes))

        def table(shape, values):
            return lambda: self.files.__setitem__(NPY, npy(shape, values))

        def without(name):
            return lambda: self.files.__setitem__(JSON, json.dumps({k: v for k, v in STAR.items() if k != name}).encode())

        ones = [1.0] * 24
        cases = [
            ("not a table of seven bands by three columns", table((7, 3, 1), ones[:21])),             # three dimensions
            ("not a table of seven bands by three columns", table((21,), ones[:21])),                  # one
            ("not a table of seven bands by three columns", table((3, 7), ones[:21])),                 # turned
            ("not a table of seven bands by three columns", table((8, 3), ones)),                      # a band too many
            ("not a table of seven bands by three columns", table((6, 3), ones[:18])),
            ("not a table of seven bands by three columns", table((7, 2), ones[:14])),
            ("do not describe the same thing", json_file(shape=[3, 7])),
            ("do not describe the same thing", json_file(shape=[7, 3, 1])),
            ("do not describe the same thing", without("shape")),
            ("do not describe the same thing", without("flags")),
            ("do not describe the same thing", json_file(flags=["0000"])),
            ("do not describe the same thing", json_file(flags={k: v for k, v in FLAGS.items() if k != "ph_qual"})),
            ("do not describe the same thing", json_file(flags=dict(FLAGS, ph_qual="AAA"))),          # no letter for W4
            ("do not describe the same thing", json_file(flags=dict(FLAGS, ph_qual=["A", "A", "A", "A"]))),
            ("do not describe the same thing", without("expected")),
            ("do not describe the same thing", json_file(expected={k: v for k, v in EXPECTED.items() if k != "k_w3"})),
            ("do not describe the same thing", json_file(expected=dict(EXPECTED, k_w1=[0.05]))),
            ("do not describe the same thing", json_file(expected=dict(EXPECTED, k_w2=["-0.02", 0.025]))),
            ("do not describe the same thing", json_file(expected=dict(EXPECTED, k_w3=[0.089, True]))),
            ("do not describe the same thing", without("wavelength_um")),
            ("do not describe the same thing", json_file(wavelength_um=STAR["wavelength_um"][:6])),
            ("do not describe the same thing", without("search")),
            ("do not describe the same thing", json_file(search={"program": "colour excess, version 1"})),
            ("do not describe the same thing", json_file(search=dict(STAR["search"], hits=[["W3", 0.651, 10.158802]]))),
            ("columns are not the three", json_file(columns=["mag", "err", "snr"])),
            ("columns are not the three", json_file(columns=["mag_err", "mag", "snr"])),
            ("columns are not the three", json_file(columns=COLUMNS[:2])),
            ("columns are not the three", without("columns")),
            ("bands are not the seven", json_file(bands=["J", "H", "K"] + BANDS[3:])),
            ("bands are not the seven", json_file(bands=BANDS[3:] + BANDS[:3])),
            ("bands are not the seven", json_file(bands=BANDS[:6])),
            ("bands are not the seven", without("bands")),
            ("is not JSON", lambda: self.files.__setitem__(JSON, b"{not json")),
            ("not 32-bit floats", lambda: self.files.__setitem__(NPY, npy((7, 3), FLAT, descr="<f8"))),
        ]
        for said, change in cases:
            self.setUp()
            change()
            lease = self.named_again(ozma.Lease(self.star_lease()))
            with self.assertRaisesRegex(ozma.Mismatch, said, msg=said):
                self.client().unit(lease)
            self.doCleanups()

    def test_the_bands_the_site_names_are_the_rows_of_the_table(self):
        for bands in (6, 8, None, 7.5, True, "7"):
            lease = ozma.Lease(self.star_lease())
            lease.unit["metadata"] = {"bands": bands}
            with self.assertRaisesRegex(ozma.Mismatch, "bands, and its table has 7 rows", msg=bands):
                self.client().unit(lease)
        lease = ozma.Lease(self.star_lease())
        del lease.unit["metadata"]
        with self.assertRaisesRegex(ozma.Mismatch, "bands"):
            self.client().unit(lease)

    def test_the_fingerprint_of_the_two_files_is_held(self):
        lease = ozma.Lease(self.star_lease())
        self.files[NPY] = npy((7, 3), [9.5] + FLAT[1:])
        with self.assertRaisesRegex(ozma.Mismatch, "payload_sha256"):
            self.client().unit(lease)
        # The .npy file first, then the .json file: the other order is another fingerprint.
        self.setUp()
        lease = ozma.Lease(self.star_lease())
        lease.unit["payload_sha256"] = hashlib.sha256(self.files[JSON] + self.files[NPY]).hexdigest()
        with self.assertRaisesRegex(ozma.Mismatch, "payload_sha256"):
            self.client().unit(lease)

    def test_the_lease_and_the_json_file_must_name_the_same_kind(self):
        curve = json.loads(self.files["/units/c-00007.json"])
        for named, in_file in (("photometry", dict(STAR, format="ozma-lightcurve-v1")), ("photometry", dict(STAR, format="ozma-unit-v1")),
                               ("photometry", {k: v for k, v in STAR.items() if k != "format"}), ("photometry", dict(STAR, format=["ozma-photometry-v1"])),
                               ("photometry", curve), ("light-curve", STAR), ("six-scan", STAR)):
            self.host.seen.clear()
            self.files[JSON] = json.dumps(in_file).encode()
            with self.assertRaisesRegex(ozma.Mismatch, "the site says it is a %s unit, and its .json file says another kind" % named, msg=(named, in_file.get("format"))):
                self.client().unit(self.named_again(ozma.Lease(self.star_lease(unit_format=named))))
            # Whichever of the two is wrong, no picture was asked for on the way.
            self.assertEqual([JSON, NPY], [r["path"] for r in self.host.seen])
        # The fingerprint is checked first: a file that was changed is said to be that, and not another kind.
        self.files[JSON] = about(format="ozma-unit-v1")
        with self.assertRaisesRegex(ozma.Mismatch, "payload_sha256"):
            self.client().unit(ozma.Lease(self.star_lease(unit=dict(self.star_lease()["unit"], payload_sha256="00" * 32))))

    def test_a_kind_this_client_does_not_know_is_still_not_fetched(self):
        lease = ozma.Lease(self.star_lease(unit_format="picture"))
        with self.assertRaisesRegex(ozma.Unsafe, "a kind this client does not read: 'picture'"):
            self.client().unit(lease)
        self.assertEqual([], self.host.seen)
        with self.assertRaisesRegex(ValueError, "one of these kinds: six-scan, light-curve, photometry, spectrum; not 'picture'"):
            self.client().result(lease, "nothing", method="looked")
        self.assertEqual([], self.site.seen)


class MeasureTest(unittest.TestCase):
    """The instruction's fixed measure: how many of its uncertainties the light beyond the star's own amounts to."""

    def test_the_measure_of_the_four_long_bands(self):
        star = a_star()
        # As the search program has them, to the six places it shows.
        self.assertEqual([0.651, 10.158802], [round(star.excess("W3"), 6), round(star.sigma("W3"), 6)])
        self.assertEqual([1.961, 9.081828], [round(star.excess("W4"), 6), round(star.sigma("W4"), 6)])
        self.assertEqual([0.01, 0.267368], [round(star.excess("W2"), 6), round(star.sigma("W2"), 6)])
        self.assertLess(abs(star.sigma("W1")), 0.001)
        for hit in star.hits:
            self.assertEqual((hit["excess_mag"], hit["sigma"]), (round(star.excess(hit["band"]), 6), round(star.sigma(hit["band"]), 6)))
        # The formula, written out once more beside the client's.
        ks, ks_err, w3, w3_err = f32(8.95), f32(0.019), f32(8.21), f32(0.021)
        more = 10 ** (0.4 * ((ks - w3) - 0.089)) - 1
        self.assertAlmostEqual(more / ((1 + more) * 0.9210340371976184 * math.sqrt(0.039 ** 2 + ks_err ** 2 + w3_err ** 2)), star.sigma("W3"), places=12)

    def test_the_first_worked_example_of_the_instruction(self):
        table = [list(row) for row in TABLE]
        table[2], table[5] = [9.412, 0.02, NAN], [9.33, 0.035, 30.0]
        star = a_star(table, expected=dict(EXPECTED, k_w3=[0.054, 0.039]), flags=dict(FLAGS, ph_qual="AAAU"))
        self.assertEqual((0.028, 0.5), (round(star.excess("W3"), 3), round(star.sigma("W3"), 1)))
        self.assertIsNone(star.sigma("W4"))
        self.assertIsNone(star.excess("W4"))

    def test_w4_has_a_measure_only_with_the_letter_a_or_b_and_takes_the_colour_of_w3(self):
        for letter, measured in (("A", True), ("B", True), ("C", False), ("U", False), ("X", False), ("Z", False), ("a", False), ("0", False)):
            star = a_star(flags=dict(FLAGS, ph_qual="UUU" + letter))
            self.assertEqual(measured, star.sigma("W4") is not None, letter)
            # The letters of the other three bands do not decide theirs.
            self.assertEqual(10.158802, round(star.sigma("W3"), 6), letter)
        # W4 by the two numbers of k_w3: with another usual colour there, both W3 and W4 move.
        other = a_star(expected=dict(EXPECTED, k_w3=[0.5, 0.039]))
        self.assertEqual((0.24, 1.55), (round(other.excess("W3"), 6), round(other.excess("W4"), 6)))
        # A band fainter than the star's own light measures below nought.
        self.assertLess(a_star(expected=dict(EXPECTED, k_w3=[1.0, 0.039])).sigma("W3"), 0)

    def test_a_band_without_a_measure_gives_none_and_a_name_that_is_no_band_is_an_error(self):
        star = a_star()
        for band in ("J", "H", "Ks"):
            self.assertIsNone(star.sigma(band), band)
            self.assertIsNone(star.excess(band), band)
        for band in ("w3", "W5", "", None, 5):
            with self.assertRaises(KeyError, msg=band):
                star.sigma(band)
        # An uncertainty the catalogue does not give leaves no measure to take.
        table = [list(row) for row in TABLE]
        table[5][1] = NAN
        self.assertIsNone(a_star(table).sigma("W3"))
        table[5][1], table[2][1] = 0.021, NAN
        self.assertIsNone(a_star(table).sigma("W3"))
        self.assertIsNone(a_star(table).sigma("W1"))
        # And nothing to divide by leaves none either.
        table[2][1] = table[5][1] = 0.0
        self.assertIsNone(a_star(table, expected=dict(EXPECTED, k_w3=[0.089, 0.0])).sigma("W3"))


class FormTest(unittest.TestCase):
    def test_a_photometry_result_has_a_decision_and_a_method_and_no_field_of_a_line(self):
        for word in ("unexplained", "ordinary", "interference", "nothing", "unsure"):
            self.assertEqual([], ozma.check_result(word, method="computed", unit_format="photometry"), word)
        self.assertEqual(("unexplained", "ordinary", "interference", "nothing", "unsure"), ozma.NO_LINE_DECISIONS)
        self.assertEqual(ozma.NO_LINE_DECISIONS, ozma.LIGHT_CURVE_DECISIONS)
        mark = {"reason": "data_fault", "says": "W1 is fainter than W4 by ten magnitudes"}
        self.assertEqual([], ozma.check_result("unexplained", method="both", note="n" * 300, noteworthy=mark, unit_format="photometry"))
        self.assertEqual(["form.decision", "form.method", "form.note", "form.noteworthy"],
                         ozma.check_result("excess", method="guessed", note="n" * 301, noteworthy={"reason": "other"}, unit_format="photometry"))
        self.assertEqual(["form.missing.method"], ozma.check_result("ordinary", unit_format="photometry"))

    def test_a_field_of_a_line_on_a_photometry_result_is_refused_whatever_it_holds(self):
        for fields in ({"line_seen_in_scans": []}, {"drift_hz_per_s": None}, {"offset_hz": None}, {"line_seen_in_scans": [1], "drift_hz_per_s": 0.1, "offset_hz": 2.0},
                       {"line_seen_in_scans": [], "drift_hz_per_s": None, "offset_hz": None}):
            self.assertEqual(["form.unknown_field"], ozma.check_result("ordinary", method="computed", unit_format="photometry", **fields), fields)
        self.assertEqual(["form.unknown_field"], ozma.check_result("excess", [], method="guessed", unit_format="photometry"))
        self.assertEqual(["form.missing.method", "form.unknown_field"], ozma.check_result("ordinary", [], unit_format="photometry"))

    def test_a_refusal_in_words_names_the_kind_it_speaks_of(self):
        self.assertIn("a photometry table's result has a decision, a method, a note and the noteworthy line: leave out line_seen_in_scans, drift_hz_per_s, offset_hz",
                      ozma._why("form.unknown_field", "", "photometry"))
        self.assertIn("a light curve's result has a decision", ozma._why("form.unknown_field", "", "light-curve"))
        self.assertEqual("form.missing.method (a photometry table's result gives it)", ozma._why("form.missing.method", "", "photometry"))
        self.assertEqual("form.missing.method (a light curve's result gives it)", ozma._why("form.missing.method", "", "light-curve"))
        self.assertEqual("form.missing.method (a six-scan result gives it)", ozma._why("form.missing.method", "", "six-scan"))
        self.assertEqual("form.decision (one of: unexplained, ordinary, interference, nothing, unsure)", ozma._why("form.decision", "", "photometry"))
        # A six-scan result is told of the kinds that have no line.
        self.assertIn("ordinary is a light curve's word, a photometry table's", ozma._why("form.decision", "", "six-scan"))
        said = ozma._why("form.missing.offset_hz", "", "six-scan")
        self.assertIn("if the unit is a light curve, say so", said)
        self.assertIn("photometry", said)

    def test_a_kind_that_is_none_of_the_three_is_not_checked_as_any(self):
        for kind in ("Photometry", "photometry-v1", "ozma-photometry-v1", "", None, 7):
            with self.assertRaises(ValueError, msg=kind):
                ozma.check_result("nothing", method="looked", unit_format=kind)


class ResultTest(Case):
    def test_a_photometry_result_is_sent_with_its_four_fields_and_no_other(self):
        site = self.client()
        lease = site.ask("infrared")
        answer = site.result(lease, decision="unexplained", method="computed", note="W3 +0.65 mag, 10 sigma; W1, W2 at the star's own")
        self.assertEqual({"decision": "unexplained", "method": "computed", "note": "W3 +0.65 mag, 10 sigma; W1, W2 at the star's own"}, answer["said"])
        self.assertEqual({"seq": 9, "hash": "ab"}, answer["ledger"])
        self.assertEqual(("POST", "/api/v1/leases/63/result"), self.asked()[-1])
        site.result(lease, decision="ordinary", method="computed")
        self.assertEqual(b'{"decision": "ordinary", "method": "computed", "note": ""}', self.sent()[-1])
        mark = {"reason": "data_fault", "says": "The seven magnitudes are all the same."}
        self.assertEqual({"decision": "unsure", "method": "both", "note": "", "noteworthy": mark}, site.result(lease, "unsure", method="both", noteworthy=mark)["said"])
        # With the lease's number alone, the caller says what the unit is made of.
        self.assertEqual({"decision": "nothing", "method": "computed", "note": ""}, site.result(63, "nothing", method="computed", unit_format="photometry")["said"])
        self.assertEqual({"decision": "nothing", "method": "computed", "note": ""}, site.result(lease, "nothing", method="computed", unit_format="photometry")["said"])
        self.assertEqual(5, len(self.sent()))

    def test_a_photometry_result_with_a_field_of_a_line_is_not_sent(self):
        site = self.client()
        lease = site.ask("infrared")
        for fields in ({"line_seen_in_scans": []}, {"drift_hz_per_s": 0.0}, {"offset_hz": None}, {"line_seen_in_scans": [], "drift_hz_per_s": None, "offset_hz": None}):
            with self.assertRaises(ValueError) as caught:
                site.result(lease, decision="ordinary", method="computed", **fields)
            self.assertIn("not sent", str(caught.exception))
            self.assertIn("form.unknown_field (a photometry table's result has", str(caught.exception))
            self.assertIn("leave out line_seen_in_scans, drift_hz_per_s, offset_hz", str(caught.exception))
        with self.assertRaisesRegex(ValueError, "form.unknown_field"):
            site.result(lease, "nothing", [], None, None, "looked")
        with self.assertRaisesRegex(ValueError, "form.unknown_field"):
            site.result(63, "nothing", [], None, None, "looked", unit_format="photometry")
        # A number alone is still taken for a six-scan unit's lease.
        with self.assertRaisesRegex(ValueError, "form.missing.line_seen_in_scans"):
            site.result(63, decision="ordinary", method="computed")
        self.assertEqual([], self.sent())

    def test_a_lease_and_a_kind_that_disagree_are_not_sent(self):
        site = self.client()
        with self.assertRaisesRegex(ValueError, "the lease is for a photometry unit, and unit_format says light-curve"):
            site.result(site.ask("infrared"), "ordinary", method="computed", unit_format="light-curve")
        with self.assertRaisesRegex(ValueError, "the lease is for a photometry unit, and unit_format says six-scan"):
            site.result(site.ask("infrared"), "nothing", [], None, None, "looked", unit_format="six-scan")
        with self.assertRaisesRegex(ValueError, "the lease is for a light-curve unit, and unit_format says photometry"):
            site.result(site.ask("dips"), "ordinary", method="computed", unit_format="photometry")
        with self.assertRaisesRegex(ValueError, "the lease is for a six-scan unit, and unit_format says photometry"):
            site.result(site.ask("range"), "ordinary", method="computed", unit_format="photometry")
        self.assertEqual([], self.sent())

    def test_what_a_lease_is_made_of_is_looked_up_among_the_units_held(self):
        site = self.client()
        self.assertEqual(["photometry", "light-curve", "six-scan"],
                         [site.unit_format_of(ozma.Lease(answer)) for answer in (self.star_lease(), self.curve_lease(), self.scan_lease())])
        self.assertEqual([], self.site.seen, "a Lease says it, and nothing is asked")
        self.assertEqual("photometry", site.unit_format_of(63))
        # Only the campaigns whose units have no line are asked what is held on them, in the site's order, until the lease is found.
        self.assertEqual([("GET", "/api/v1/campaigns"), ("GET", "/api/v1/campaigns/dips/units"), ("GET", "/api/v1/campaigns/infrared/units")], self.asked())
        self.site.seen.clear()
        self.assertEqual("light-curve", site.unit_format_of(52))
        self.assertEqual([("GET", "/api/v1/campaigns"), ("GET", "/api/v1/campaigns/dips/units")], self.asked())
        # A six-scan unit's lease, and one that is not held, are not found there.
        self.assertIsNone(site.unit_format_of(41))
        self.assertIsNone(site.unit_format_of(64))
        self.held_stars = []
        self.assertIsNone(site.unit_format_of(63))
        # A lease held on a campaign that says another kind than the lease does is not taken for either.
        self.held_stars = [self.star_lease(unit_format="light-curve")]
        self.assertIsNone(site.unit_format_of(63))
        for bad in (0, True, "63", None):
            with self.assertRaises(ValueError):
                site.unit_format_of(bad)

    def test_a_photometry_table_is_no_light_curve(self):
        site = self.client()
        self.assertFalse(site.is_light_curve(ozma.Lease(self.star_lease())))
        self.assertEqual([], self.site.seen)
        self.assertFalse(site.is_light_curve(63))
        # As before the third kind: only the campaigns of light curves are asked.
        self.assertEqual([("GET", "/api/v1/campaigns"), ("GET", "/api/v1/campaigns/dips/units")], self.asked())
        self.assertTrue(site.is_light_curve(52))


class CommandTest(Case):
    """`python3 ozma.py ...` on a campaign of photometry."""

    def run_main(self, argv):
        out = io.StringIO()
        code = ozma.main(argv, environ={"OZMA_SITE": self.site.address}, stdout=out, make=lambda address, **given: ozma.Client(address, token="given", bound=False))
        return code, json.loads(out.getvalue())

    def test_ask_saves_the_two_files_and_shows_the_table_s_parts(self):
        with tempfile.TemporaryDirectory() as d:
            code, answer = self.run_main(["ask", "infrared", "--save", d])
            self.assertEqual((0, "ok"), (code, answer["status"]))
            got = answer["result"]
            self.assertEqual((63, "infrared", "photometry"), (got["lease"], got["campaign"], got["unit_format"]))
            self.assertEqual({"id": "p-00003", "target": None, "metadata": {"bands": 7}, "shape": [7, 3], "columns": COLUMNS, "bands": BANDS,
                              "wavelength_um": STAR["wavelength_um"], "flags": FLAGS, "expected": EXPECTED, "search": STAR["search"]}, got["unit"])
            self.assertEqual({"npy": os.path.join(d, "p-00003.npy"), "json": os.path.join(d, "p-00003.json")}, got["files"])
            self.assertEqual(["p-00003.json", "p-00003.npy"], sorted(os.listdir(d)))
            for kind in ("npy", "json"):
                with open(got["files"][kind], "rb") as f:
                    self.assertEqual(self.files["/units/p-00003." + kind], f.read())
            code, answer = self.run_main(["held", "infrared", "--save", d])
            self.assertEqual((0, ["photometry"], [BANDS]), (code, [got["unit_format"] for got in answer["result"]], [got["unit"]["bands"] for got in answer["result"]]))
            # A light curve is shown as it was.
            got = self.run_main(["ask", "dips", "--save", d])[1]["result"]
            self.assertEqual(("light-curve", 0.25), (got["unit_format"], got["unit"]["cadence_days"]))
            self.assertNotIn("bands", got["unit"])
            self.assertNotIn("flags", got["unit"])

    def test_a_photometry_result_needs_no_scans_drift_or_offset(self):
        code, answer = self.run_main(["result", "63", "--decision", "unexplained", "--method", "computed", "--note", "W3 +0.65 mag, 10 sigma"])
        self.assertEqual(0, code, answer)
        self.assertEqual({"seq": 9, "hash": "ab"}, answer["result"]["ledger"])
        # The command has the lease's number only: it finds the lease among the units without a line that are held, and then sends.
        self.assertEqual([("GET", "/api/v1/campaigns"), ("GET", "/api/v1/campaigns/dips/units"), ("GET", "/api/v1/campaigns/infrared/units"),
                          ("POST", "/api/v1/leases/63/result")], self.asked())
        self.assertEqual([b'{"decision": "unexplained", "method": "computed", "note": "W3 +0.65 mag, 10 sigma"}'], self.sent())
        # Told the kind, it looks nothing up.
        self.site.seen.clear()
        code, answer = self.run_main(["result", "63", "--unit-format", "photometry", "--decision", "unsure", "--method", "computed",
                                      "--noteworthy", "other", "--says", "W4 is brighter than W3 by five magnitudes"])
        self.assertEqual(0, code, answer)
        self.assertEqual([("POST", "/api/v1/leases/63/result")], self.asked())
        self.assertEqual({"decision": "unsure", "method": "computed", "note": "", "noteworthy": {"reason": "other", "says": "W4 is brighter than W3 by five magnitudes"}},
                         json.loads(self.sent()[0]))
        # A light curve's lease is still found, and a six-scan result without its fields is still not sent.
        self.site.seen.clear()
        self.assertEqual(0, self.run_main(["result", "52", "--decision", "ordinary", "--method", "computed"])[0])
        code, answer = self.run_main(["result", "41", "--decision", "nothing", "--method", "looked"])
        self.assertEqual((1, "bad_field"), (code, answer["error"]["code"]))
        self.assertIn("form.missing.line_seen_in_scans", answer["error"]["message"])
        self.assertEqual(1, len(self.sent()))

    def test_a_photometry_result_with_a_field_of_a_line_is_not_sent(self):
        for more in (["--scans", "none"], ["--drift", "0.1"], ["--scans", "none", "--drift", "none", "--offset", "none"]):
            code, answer = self.run_main(["result", "63", "--unit-format", "photometry", "--decision", "ordinary", "--method", "computed"] + more)
            self.assertEqual((1, "bad_field"), (code, answer["error"]["code"]), more)
            self.assertIn("form.unknown_field (a photometry table's result", answer["error"]["message"])
        self.assertEqual([], self.site.seen)

    def test_check_result_reads_the_form_of_a_photometry_result_and_sends_nothing(self):
        code, answer = self.run_main(["check-result", "--unit-format", "photometry", "--decision", "ordinary", "--method", "computed"])
        self.assertEqual((0, {"status": "ok", "result": {"refusals": []}}), (code, answer))
        code, answer = self.run_main(["check-result", "--unit-format", "photometry", "--decision", "ordinary", "--method", "computed", "--offset", "none"])
        self.assertEqual((1, ["form.unknown_field"]), (code, answer["error"]["refusals"]))
        self.assertIn("a photometry table's result", answer["error"]["message"])
        code, answer = self.run_main(["check-result", "--unit-format", "photometry", "--decision", "excess", "--method", "computed"])
        self.assertEqual((1, ["form.decision"]), (code, answer["error"]["refusals"]))
        self.assertEqual([], self.site.seen)

    def test_the_help_names_the_third_kind(self):
        text = ozma._parser().format_help()
        self.assertIn("--unit-format photometry", text)
        out = io.StringIO()
        with self.assertRaises(SystemExit), unittest.mock.patch("sys.stderr", out):
            ozma.main(["check-result", "--unit-format", "picture", "--decision", "nothing", "--method", "looked"])
        # How argparse writes the choices differs from one Python to the next; that it names them all does not.
        self.assertIn("{six-scan,light-curve,photometry,spectrum}", out.getvalue())


if __name__ == "__main__":
    unittest.main()
