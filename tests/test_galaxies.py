"""A photometry table of a galaxy: its brightness in the four bands of the WISE survey, in one ellipse.
How it is fetched, checked and read, and its fixed measure: the share of the starlight that comes
back as heat. Against stand-ins on this machine; nothing goes to the network. Every number here is
made up; the measures were worked out by the lot's builder, which shares no code with the client.

    python3 -m unittest tests/test_galaxies.py
"""
import hashlib
import json
import math
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from test_ozma import npy  # noqa: E402
from test_photometry import Case as ThreeKinds, f32, ozma  # noqa: E402

NAN = float("nan")
BANDS = ["W1", "W2", "W3", "W4"]
COLUMNS = ["mag", "mag_err", "snr"]
DUSTY = [[11.2, 0.01, NAN], [11.05, 0.012, NAN], [7.6, 0.02, NAN], [5.4, 0.05, NAN]]
BARE = [[11.2, 0.01, NAN], [11.21, 0.012, NAN], [10.95, 0.02, NAN], [9.9, 0.05, NAN]]
HOT = [[11.2, 0.01, NAN], [10.1, 0.012, NAN], [6.9, 0.02, NAN], [5.9, 0.05, NAN]]
NO_W4 = [[11.2, 0.01, NAN], [11.1, 0.012, NAN], [9.0, 0.02, NAN], [9.9, 0.05, NAN]]
FLAGS = {"cc_flags": "0000", "gflg": [0, 1, 0, 0], "na": 0, "nb": 1, "ph_qual": "AAAA", "sat": [0.0, 0.0, 0.0, 0.0]}
EXPECTED = {"w1_w3": 0.3, "w1_w4": 1.5}
GALAXY = {"format": "ozma-galaxy-v1", "id": "g-00002", "shape": [4, 3], "columns": COLUMNS, "bands": BANDS,
          "wavelength_um": [3.3526, 4.6028, 11.5608, 22.0883], "flags": FLAGS, "expected": EXPECTED,
          "search": {"program": "heat share, version 1", "threshold": 0.12, "hits": [{"share": 0.199768, "temperature": 447.8, "w1_w2": 1.099999}]}}
NPY, JSON = "/units/g-00002.npy", "/units/g-00002.json"


def a_galaxy(table, **changes):
    """A table made by hand, for the measure alone."""
    told = dict(GALAXY, **changes)
    return ozma.GalaxyTable({"id": "g-00002", "target": None, "metadata": {"bands": 4}}, {}, told, (4, 3), [f32(n) for row in table for n in row])


class Case(ThreeKinds):
    def setUp(self):
        super().setUp()
        self.files[NPY], self.files[JSON] = npy((4, 3), [n for row in HOT for n in row]), json.dumps(GALAXY).encode()

    def lease(self, **changes):
        unit = {"id": "g-00002", "target": None, "bundle_url": self.host.address, "metadata": {"bands": 4},
                "payload_sha256": hashlib.sha256(self.files[NPY] + self.files[JSON]).hexdigest()}
        unit.update(changes)
        return ozma.Lease({"lease": 71, "expires_at": "2027-01-10T12:20:00+00:00", "qualifying": False, "campaign": "galaxies",
                           "unit_format": "photometry", "instruction_sha256": "ef" * 32, "unit": unit})


class Fetching(Case):
    def test_a_galaxy_s_table_is_fetched_checked_and_read(self):
        galaxy = self.client().unit(self.lease())
        self.assertIsInstance(galaxy, ozma.GalaxyTable)
        self.assertIsInstance(galaxy, ozma.Photometry)          # the kind is the same: all that asks "is it a table?" still holds
        self.assertEqual((galaxy.shape, galaxy.bands, galaxy.columns), ((4, 3), BANDS, COLUMNS))
        self.assertEqual(galaxy.mag("W3"), f32(6.9))
        self.assertTrue(math.isnan(galaxy.snr("W1")))
        self.assertEqual(galaxy.flags["gflg"], [0, 1, 0, 0])
        self.assertEqual(galaxy.hits, GALAXY["search"]["hits"])
        self.assertEqual(sorted(galaxy.files), ["json", "npy"])

    def test_a_table_of_another_size_than_its_file_names_is_refused(self):
        self.files[JSON] = json.dumps(dict(GALAXY, format="ozma-photometry-v1")).encode()
        with self.assertRaises(ozma.Mismatch):
            self.client().unit(self.lease())

    def test_the_bands_must_be_the_four_and_the_site_must_say_four(self):
        self.files[JSON] = json.dumps(dict(GALAXY, bands=["W1", "W2", "W4", "W3"])).encode()
        with self.assertRaises(ozma.Mismatch):
            self.client().unit(self.lease())
        self.files[JSON] = json.dumps(GALAXY).encode()
        with self.assertRaises(ozma.Mismatch):
            self.client().unit(self.lease(metadata={"bands": 7}))

    def test_a_galaxy_s_file_without_what_the_measure_reads_is_refused(self):
        for broken in ({"expected": {"w1_w3": 0.3}}, {"expected": {"w1_w3": "0.3", "w1_w4": 1.5}}, {"flags": "none"},
                       {"search": {"hits": "none"}}, {"wavelength_um": [3.4, 4.6, 12]}):
            self.files[JSON] = json.dumps(dict(GALAXY, **broken)).encode()
            with self.assertRaises(ozma.Mismatch, msg=str(broken)):
                self.client().unit(self.lease())

    def test_what_is_shown_of_a_galaxy_is_what_is_shown_of_a_star(self):
        self.assertIn("expected", ozma.shown_of(a_galaxy(HOT)))


class Measure(unittest.TestCase):
    def test_the_share_the_temperature_and_the_colour(self):
        dusty = a_galaxy(DUSTY)
        self.assertAlmostEqual(dusty.share(), 0.11807693636259928, places=12)
        self.assertAlmostEqual(dusty.temperature(), 227.0520634634854, places=8)
        self.assertAlmostEqual(dusty.w1_w2(), 0.14999961853027344, places=12)
        hot = a_galaxy(HOT)
        self.assertAlmostEqual(hot.share(), 0.19976804381304747, places=12)
        self.assertAlmostEqual(hot.temperature(), 447.7981014785503, places=8)
        self.assertAlmostEqual(hot.w1_w2(), 1.0999994277954102, places=12)

    def test_nothing_beyond_the_starlight_is_a_share_of_nought_and_no_temperature(self):
        bare = a_galaxy(BARE)
        self.assertEqual(bare.share(), 0.0)
        self.assertIsNone(bare.temperature())

    def test_light_beyond_the_stars_at_w3_only_is_taken_at_the_hottest(self):
        only = a_galaxy(NO_W4)
        self.assertEqual(only.temperature(), 600.0)
        self.assertAlmostEqual(only.share(), 0.04342977389028244, places=12)

    def test_a_table_with_a_number_missing_has_no_measure(self):
        missing = a_galaxy([[11.2, 0.01, NAN], [11.05, 0.012, NAN], [NAN, NAN, NAN], [5.4, 0.05, NAN]])
        self.assertIsNone(missing.share())
        self.assertIsNone(missing.temperature())

    def test_the_measure_of_a_star_is_not_taken_of_a_galaxy(self):
        galaxy = a_galaxy(HOT)
        self.assertIsNone(galaxy.sigma("W3"))
        self.assertIsNone(galaxy.excess("W4"))
        with self.assertRaises(KeyError):
            galaxy.sigma("Ks")

    def test_a_star_has_no_share(self):
        from test_photometry import a_star
        self.assertFalse(hasattr(a_star(), "share"))


if __name__ == "__main__":
    unittest.main()
