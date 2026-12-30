"""A second table of the kind "spectrum": a stretch of one spectrum that several exposures were
added into, as six rows by its pixels (the wavelengths, the light, its uncertainty, a model of it,
the width of a line, the flagged pixels). How it is fetched, checked and read, that it is never
read by reference, that the table of three exposures is read as before, and the command. Against
stand-ins on this machine; nothing goes to the network. Every number here is made up.

    python3 -m unittest tests/test_spectrum_fit.py
"""
import hashlib
import io
import json
import os
import random
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from test_ozma import as_json, npy  # noqa: E402
from test_photometry import f32, ozma  # noqa: E402
import test_spectra  # noqa: E402

ROWS = ["wavelength", "flux", "sigma", "model", "line_width", "flagged"]
PIXELS, CENTRE = 65, 32
F_NPY, F_JSON = "/units/sf-00009.npy", "/units/sf-00009.json"
RNG = random.Random(20261230)
TABLE = [
    [f32(5000.0 + 0.8 * i) for i in range(PIXELS)],
    [f32(12.0 + RNG.gauss(0.0, 0.4) + (9.0 if i == CENTRE else 0.0)) for i in range(PIXELS)],
    [f32(0.4 + 0.001 * i) for i in range(PIXELS)],
    [f32(12.0 + 0.01 * i) for i in range(PIXELS)],
    [f32(1.9 + 0.002 * i) for i in range(PIXELS)],
    [1.0 if i in (3, 60) else 0.0 for i in range(PIXELS)],
]
SEARCH = {"program": "excess over the model, version 1", "threshold": 5,
          "hits": [{"pixel": CENTRE, "wavelength": 5025.6, "strength": 21.5}],
          "elsewhere": {"stars": 412, "with_an_excess_here": 1},
          "others": [5003.2, 5047.9]}


def flat(rows):
    return [x for row in rows for x in row]


def about_of(**changes):
    told = {"format": "ozma-spectrum-fit-v1", "id": "sf-00009", "shape": [6, PIXELS], "rows": ROWS, "centre": CENTRE,
            "velocity_km_s": -212.4, "exposures": 4, "search": json.loads(json.dumps(SEARCH))}
    told.update(changes)
    return told


class Case(test_spectra.Case):
    """The site of the four kinds, with one campaign more: spectra of the second table."""

    def setUp(self):
        super().setUp()
        self.files[F_NPY], self.files[F_JSON] = npy((6, PIXELS), flat(TABLE)), json.dumps(about_of()).encode()

    def fit_lease(self, **changes):
        unit = {"id": "sf-00009", "target": "made-009", "payload_sha256": hashlib.sha256(self.files[F_NPY] + self.files[F_JSON]).hexdigest(),
                "bundle_url": self.host.address, "metadata": {"exposures": 1, "pixels": PIXELS}}
        answer = {"lease": 91, "expires_at": "2027-01-10T12:20:00+00:00", "qualifying": False, "campaign": "added", "unit_format": "spectrum",
                  "instruction_sha256": "0b" * 32, "unit": unit}
        answer.update(changes)
        return answer

    def site_answer(self, method, path, headers, body):
        if headers.get("Authorization") == "Bearer given":
            if (method, path) == ("POST", "/api/v1/campaigns/added/units"):
                return as_json(201, self.fit_lease())
            if (method, path) == ("GET", "/api/v1/campaigns/added/units"):
                return as_json(200, {"held": [self.fit_lease()]})
        return super().site_answer(method, path, headers, body)


class UnitTest(Case):
    def test_the_kind_has_a_second_table_with_its_own_name_and_rows(self):
        self.assertEqual("ozma-spectrum-fit-v1", ozma.SPECTRUM_FIT_FORMAT)
        self.assertEqual(tuple(ROWS), ozma.SPECTRUM_FIT_ROWS)
        self.assertEqual("spectrum", ozma._KIND_OF_FILE["ozma-spectrum-fit-v1"])
        # The first table and the kinds are as they were.
        self.assertEqual(("ozma-spectrum-v1", ("exposure 1", "exposure 2", "exposure 3"), (64, 4608)), (ozma.SPECTRUM_FORMAT, ozma.SPECTRUM_ROWS, ozma.SPECTRUM_PIXELS))
        self.assertEqual(("six-scan", "light-curve", "photometry", "spectrum"), ozma.UNIT_FORMATS)
        # The file of six rows is the size the site says a unit of it is: 128 bytes and four a number.
        self.assertEqual(128 + 24 * 4001, len(npy((6, 4001), [0.0] * (6 * 4001))))
        self.assertEqual(128 + 24 * 4607, len(npy((6, 4607), [0.0] * (6 * 4607))))

    def test_a_spectrum_of_six_rows_is_fetched_checked_and_read(self):
        site = self.client()
        lease = site.ask("added")
        self.assertEqual((91, "added", "spectrum"), (lease.id, lease.campaign, lease.unit_format))
        said = []
        spectrum = site.unit(lease, progress=lambda *numbers: said.append(numbers))
        self.assertIsInstance(spectrum, ozma.SpectrumFit)
        self.assertNotIsInstance(spectrum, ozma.Spectrum)
        # Two files from the site's host, no picture, and nothing of the archive.
        self.assertEqual([F_JSON, F_NPY], [r["path"] for r in self.host.seen])
        self.assertEqual(([], [], []), (self.archive.seen, said, self.slept))
        self.assertEqual(("sf-00009", "made-009", {"exposures": 1, "pixels": PIXELS}, (6, PIXELS), PIXELS), (spectrum.id, spectrum.target, spectrum.metadata, spectrum.shape, spectrum.pixels))
        self.assertEqual((ROWS, CENTRE, -212.4, 4), (spectrum.row_names, spectrum.centre, spectrum.velocity_km_s, spectrum.exposures))
        self.assertEqual((about_of(), SEARCH, SEARCH["hits"]), (spectrum.about, spectrum.search, spectrum.hits))
        self.assertEqual((CENTRE, {"stars": 412, "with_an_excess_here": 1}, [5003.2, 5047.9]), (spectrum.marked(), spectrum.elsewhere(), spectrum.others))
        self.assertEqual({"npy": self.files[F_NPY], "json": self.files[F_JSON]}, spectrum.files)
        self.assertEqual(TABLE, [spectrum.row(name) for name in ROWS])
        self.assertEqual(TABLE[1][CENTRE], spectrum.row("flux")[spectrum.marked()])
        # A row is asked for by its name, and by nothing else.
        for name in ("Flux", "exposure 1", 1, None, "counts"):
            with self.assertRaisesRegex(KeyError, "no row"):
                spectrum.row(name)
        with tempfile.TemporaryDirectory() as d:
            paths = spectrum.save(os.path.join(d, "units"))
            self.assertEqual({"npy": os.path.join(d, "units", "sf-00009.npy"), "json": os.path.join(d, "units", "sf-00009.json")}, paths)
            for kind, path in paths.items():
                with open(path, "rb") as f:
                    self.assertEqual(self.files["/units/sf-00009." + kind], f.read())
        try:
            import numpy  # noqa: F401
        except ImportError:
            return
        self.assertEqual(((6, PIXELS), TABLE[1][5]), (spectrum.numpy().shape, float(spectrum.numpy()[1, 5])))

    def test_a_spectrum_of_three_exposures_is_read_as_before(self):
        site = self.client()
        spectrum = site.unit(site.ask("lines"))
        self.assertIs(ozma.Spectrum, type(spectrum))
        self.assertEqual(((3, test_spectra.WIDTH), 3, test_spectra.MARK), (spectrum.shape, spectrum.exposures, spectrum.marked()))
        self.assertEqual(test_spectra.PLANTED, [spectrum.row(k) for k in (1, 2, 3)])
        self.assertEqual(test_spectra.ruled(test_spectra.PLANTED, test_spectra.MARK, 0)[0], spectrum.rule()["word"])
        # And one by reference: three ranges of the archive, as before.
        self.real = True
        spectrum = site.unit(site.ask("lines"))
        self.assertIs(ozma.Spectrum, type(spectrum))
        self.assertEqual((test_spectra.FITS, test_spectra.REAL), ([r["path"] for r in self.archive.seen], [spectrum.row(k) for k in (1, 2, 3)]))

    def test_a_lease_that_does_not_name_its_kind_is_read_by_what_its_json_file_says(self):
        lease = ozma.Lease({k: v for k, v in self.fit_lease().items() if k != "unit_format"})
        spectrum = self.client().unit(lease)
        self.assertIsInstance(spectrum, ozma.SpectrumFit)
        self.assertEqual(TABLE[3], spectrum.row("model"))

    def test_it_is_never_read_by_reference(self):
        # Its .json file names rows of the archive's files as the first table's would: the table is still the site's file.
        source = json.loads(self.files[test_spectra.R_JSON])["source"]
        self.files[F_JSON] = json.dumps(about_of(source=source)).encode()
        spectrum = self.client().unit(ozma.Lease(self.fit_lease()))
        self.assertIsInstance(spectrum, ozma.SpectrumFit)
        self.assertEqual([F_JSON, F_NPY], [r["path"] for r in self.host.seen])
        self.assertEqual([], self.archive.seen)
        self.assertEqual(TABLE[0], spectrum.row("wavelength"))

    def test_the_fingerprint_of_the_two_files_is_held(self):
        lease = ozma.Lease(self.fit_lease())
        self.files[F_NPY] = npy((6, PIXELS), [1.5] + flat(TABLE)[1:])
        with self.assertRaisesRegex(ozma.Mismatch, "payload_sha256"):
            self.client().unit(lease)

    def test_the_site_names_one_added_spectrum_of_the_table_s_pixels(self):
        for metadata, said in (({"exposures": 3, "pixels": PIXELS}, "the site says it has 3 exposures of 65 pixels, and its table of six rows is one added spectrum of 65 pixels"),
                               ({"exposures": 4, "pixels": PIXELS}, "the site says it has 4 exposures"),
                               ({"exposures": 6, "pixels": PIXELS}, "the site says it has 6 exposures"),
                               ({"exposures": 1, "pixels": PIXELS + 2}, "the site says it has 1 exposures of 67 pixels"),
                               ({"exposures": 1}, "of None pixels"), ({"pixels": PIXELS}, "None exposures"),
                               ({"exposures": True, "pixels": PIXELS}, "True exposures"), ({"exposures": 1.5, "pixels": PIXELS}, "1.5 exposures"),
                               ({"exposures": 1, "pixels": str(PIXELS)}, "of '65' pixels"), ({"exposures": 1, "pixels": True}, "of True pixels"),
                               (None, "None exposures")):
            lease = ozma.Lease(self.fit_lease())
            lease.unit["metadata"] = metadata
            with self.assertRaisesRegex(ozma.Mismatch, said, msg=metadata):
                self.client().unit(lease)
        lease = ozma.Lease(self.fit_lease())
        del lease.unit["metadata"]
        with self.assertRaisesRegex(ozma.Mismatch, "exposures"):
            self.client().unit(lease)
        # A table of three exposures under the metadata of the second table is refused as before.
        lease = ozma.Lease(self.spectrum_lease())
        lease.unit["metadata"] = {"exposures": 1, "pixels": test_spectra.WIDTH}
        with self.assertRaisesRegex(ozma.Mismatch, "the site says it has 1 exposures of 64 pixels, and its table has 3 rows of 64"):
            self.client().unit(lease)

    def test_a_spectrum_of_six_rows_that_is_not_what_was_named_is_refused(self):
        told = about_of()
        search = told["search"]

        def json_file(**changes):
            return lambda: self.files.__setitem__(F_JSON, json.dumps(dict(told, **changes)).encode())

        def table(shape, values):
            return lambda: self.files.__setitem__(F_NPY, npy(shape, values))

        def without(name):
            return lambda: self.files.__setitem__(F_JSON, json.dumps({k: v for k, v in told.items() if k != name}).encode())

        def searched(**changes):
            return json_file(search=dict(search, **changes))

        def search_without(name):
            return json_file(search={k: v for k, v in search.items() if k != name})

        def not_a_number(name, text):
            # JSON as Python writes it may hold NaN and Infinity: a number that is not finite is refused where one is read.
            return lambda: self.files.__setitem__(F_JSON, json.dumps(told).replace('"%s": -212.4' % name, '"%s": %s' % (name, text)).encode())

        def other_not_a_number(text):
            return lambda: self.files.__setitem__(F_JSON, json.dumps(told).replace("[5003.2, 5047.9]", "[5003.2, %s]" % text).encode())

        same, six = "do not describe the same thing", "not a table of six rows"
        long_enough = lambda count: [0.0] * (6 * count)
        cases = [
            # The table: six rows by an odd number of pixels from 64 to 4608.
            (six, table((6 * PIXELS,), flat(TABLE))),
            (six, table((6, PIXELS, 1), flat(TABLE))),
            (six, table((5, PIXELS), flat(TABLE)[:5 * PIXELS])),
            (six, table((7, PIXELS), flat(TABLE) + TABLE[0])),
            (six, table((3, 2 * PIXELS), flat(TABLE))),
            (six, table((6, 63), long_enough(63))),
            (six, table((6, 64), long_enough(64))),
            (six, table((6, 66), long_enough(66))),
            (six, table((6, 4609), long_enough(4609))),
            ("not 32-bit floats", lambda: self.files.__setitem__(F_NPY, npy((6, PIXELS), flat(TABLE), descr="<f8"))),
            # The .json file's shape and rows.
            (same, json_file(shape=[6, PIXELS + 2])), (same, json_file(shape=[PIXELS, 6])), (same, json_file(shape=[3, PIXELS])), (same, without("shape")),
            ("rows are not the six", json_file(rows=["wavelength", "flux", "sigma", "model", "flagged", "line_width"])),
            ("rows are not the six", json_file(rows=ROWS[:5])),
            ("rows are not the six", json_file(rows=ROWS + ["counts"])),
            ("rows are not the six", json_file(rows=["exposure 1", "exposure 2", "exposure 3"])),
            ("rows are not the six", without("rows")),
            # The centre: a whole number, a pixel of the window.
            (same, without("centre")), (same, json_file(centre=-1)), (same, json_file(centre=PIXELS)), (same, json_file(centre=32.0)),
            (same, json_file(centre="32")), (same, json_file(centre=True)), (same, json_file(centre=None)),
            # The velocity: a finite number.
            (same, without("velocity_km_s")), (same, json_file(velocity_km_s="-212.4")), (same, json_file(velocity_km_s=None)), (same, json_file(velocity_km_s=True)),
            (same, not_a_number("velocity_km_s", "NaN")), (same, not_a_number("velocity_km_s", "Infinity")), (same, not_a_number("velocity_km_s", "-Infinity")),
            # How many exposures were added: a whole number, one at least.
            (same, without("exposures")), (same, json_file(exposures=0)), (same, json_file(exposures=-3)), (same, json_file(exposures=4.0)),
            (same, json_file(exposures="4")), (same, json_file(exposures=True)), (same, json_file(exposures=None)),
            # The search: at least one hit, the first at a pixel of the window.
            (same, without("search")), (same, json_file(search=[])), (same, json_file(search=None)),
            (same, searched(hits=[])), (same, searched(hits=None)), (same, search_without("hits")), (same, searched(hits=[[CENTRE]])),
            (same, searched(hits={"pixel": CENTRE})),
            (same, searched(hits=[{"wavelength": 5025.6, "strength": 21.5}])), (same, searched(hits=[{"pixel": PIXELS}])), (same, searched(hits=[{"pixel": -1}])),
            (same, searched(hits=[{"pixel": float(CENTRE)}])), (same, searched(hits=[{"pixel": True}])), (same, searched(hits=[{"pixel": "32"}])),
            (same, searched(hits=search["hits"] + [CENTRE])),
            # What the search read elsewhere: two whole numbers, nought or more.
            (same, searched(elsewhere=None)), (same, search_without("elsewhere")), (same, searched(elsewhere=[412, 1])),
            (same, searched(elsewhere={"stars": 412})), (same, searched(elsewhere={"with_an_excess_here": 1})),
            (same, searched(elsewhere={"stars": 412, "with_an_excess_here": 0.5})), (same, searched(elsewhere={"stars": 412, "with_an_excess_here": True})),
            (same, searched(elsewhere={"stars": 412, "with_an_excess_here": -1})), (same, searched(elsewhere={"stars": -1, "with_an_excess_here": 1})),
            (same, searched(elsewhere={"stars": "412", "with_an_excess_here": 1})), (same, searched(elsewhere={"stars": 412.0, "with_an_excess_here": 1})),
            # The names of the first table's numbers from elsewhere are not these.
            (same, searched(elsewhere={"star_nights": 29, "with_a_spike_here": 0})),
            # The others: a list of finite numbers, which may be empty.
            (same, search_without("others")), (same, searched(others=None)), (same, searched(others=5003.2)), (same, searched(others={"at": 5003.2})),
            (same, searched(others=[5003.2, "5047.9"])), (same, searched(others=[5003.2, None])), (same, searched(others=[True])), (same, searched(others=[[5003.2]])),
            (same, other_not_a_number("NaN")), (same, other_not_a_number("Infinity")),
            ("is not JSON", lambda: self.files.__setitem__(F_JSON, b"{not json")),
        ]
        for number, (said, change) in enumerate(cases):
            self.setUp()
            before = (self.files[F_NPY], self.files[F_JSON])
            change()
            self.assertNotEqual(before, (self.files[F_NPY], self.files[F_JSON]), "case %d changes nothing" % number)
            with self.assertRaisesRegex(ozma.Mismatch, said, msg="case %d: %s" % (number, said)):
                self.client().unit(ozma.Lease(self.fit_lease()))
            self.doCleanups()
        # What is let through: no others at all; further hits after the first; a centre at either end; one exposure; a whole number as the velocity.
        for change, read in ((searched(others=[]), lambda s: s.others == []),
                             (searched(hits=search["hits"] + [{"pixel": 9, "wavelength": 5007.2, "strength": 6.1}]), lambda s: (s.marked(), len(s.hits)) == (CENTRE, 2)),
                             (json_file(centre=0), lambda s: s.centre == 0), (json_file(centre=PIXELS - 1), lambda s: s.centre == PIXELS - 1),
                             (searched(hits=[{"pixel": 0, "wavelength": 5000.0, "strength": 7.0}]), lambda s: s.marked() == 0),
                             (searched(hits=[{"pixel": PIXELS - 1, "wavelength": 5051.2, "strength": 7.0}]), lambda s: s.marked() == PIXELS - 1),
                             (json_file(exposures=1), lambda s: s.exposures == 1), (json_file(velocity_km_s=0), lambda s: s.velocity_km_s == 0),
                             (searched(elsewhere={"stars": 0, "with_an_excess_here": 0}), lambda s: s.elsewhere() == {"stars": 0, "with_an_excess_here": 0})):
            self.setUp()
            change()
            self.assertTrue(read(self.client().unit(ozma.Lease(self.fit_lease()))))
            self.doCleanups()
        # The widest table there is, and the narrowest.
        for pixels in (65, 4607):
            self.setUp()
            self.files[F_NPY], self.files[F_JSON] = npy((6, pixels), long_enough(pixels)), json.dumps(about_of(shape=[6, pixels])).encode()
            lease = ozma.Lease(self.fit_lease())
            lease.unit["metadata"] = {"exposures": 1, "pixels": pixels}
            self.assertEqual((6, pixels), self.client().unit(lease).shape)
            self.doCleanups()

    def test_the_lease_and_the_json_file_must_name_the_same_kind(self):
        for named in ("light-curve", "photometry", "six-scan"):
            with self.assertRaisesRegex(ozma.Mismatch, "the site says it is a %s unit, and its .json file says another kind" % named):
                self.client().unit(ozma.Lease(self.fit_lease(unit_format=named)))
        # A name this client does not know is no spectrum's: nothing of it is read as one.
        self.files[F_JSON] = json.dumps(about_of(format="ozma-spectrum-fit-v2")).encode()
        with self.assertRaises(ozma.Mismatch):
            self.client().unit(ozma.Lease(self.fit_lease()))


class CommandTest(Case):
    """`python3 ozma.py ...` on a campaign of spectra of the second table."""

    def run_main(self, argv):
        out = io.StringIO()
        code = ozma.main(argv, environ={"OZMA_SITE": self.site.address}, stdout=out, make=lambda address, **given: self.client())
        return code, json.loads(out.getvalue())

    def test_ask_saves_the_two_files_and_shows_what_the_json_file_says(self):
        with tempfile.TemporaryDirectory() as d:
            code, answer = self.run_main(["ask", "added", "--save", d])
            self.assertEqual((0, "ok"), (code, answer["status"]))
            got = answer["result"]
            self.assertEqual((91, "added", "spectrum"), (got["lease"], got["campaign"], got["unit_format"]))
            # No measure is shown: the first table's fixed measure is of three exposures, and this table has none of them.
            self.assertEqual({"id": "sf-00009", "target": "made-009", "metadata": {"exposures": 1, "pixels": PIXELS}, "shape": [6, PIXELS], "rows": ROWS, "centre": CENTRE,
                              "velocity_km_s": -212.4, "exposures": 4, "search": SEARCH}, got["unit"])
            self.assertEqual({"npy": os.path.join(d, "sf-00009.npy"), "json": os.path.join(d, "sf-00009.json")}, got["files"])
            for kind in ("npy", "json"):
                with open(got["files"][kind], "rb") as f:
                    self.assertEqual(self.files["/units/sf-00009." + kind], f.read())
            # The first table is shown as it was, with its measure.
            first = self.run_main(["ask", "lines", "--save", d])[1]["result"]["unit"]
            self.assertEqual(test_spectra.MARK, first["measure"]["marked"])
            self.assertEqual([3, test_spectra.WIDTH], first["shape"])
        spectrum = self.client().unit(ozma.Lease(self.fit_lease()))
        self.assertEqual((("shape", "rows", "centre", "velocity_km_s", "exposures", "search"), None), (ozma.shown_of(spectrum), ozma.measured_of(spectrum)))

    def test_a_table_this_client_cannot_read_is_said_with_the_lease_still_shown(self):
        self.files[F_JSON] = json.dumps(about_of(centre=PIXELS)).encode()
        with tempfile.TemporaryDirectory() as d:
            code, answer = self.run_main(["ask", "added", "--save", d])
            self.assertEqual((0, None, "Mismatch"), (code, answer["result"]["files"], answer["result"]["files_error"]["code"]))
            self.assertEqual([], os.listdir(d))


if __name__ == "__main__":
    unittest.main()
