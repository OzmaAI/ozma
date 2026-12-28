"""A fourth kind of unit: a spectrum, a stretch of one order of a star's light in the three exposures
of one night. How it is fetched from the site or read by reference from the archive, checked and
read, its fixed measure and the rule of its instruction, the form of its result, and the command.
Against stand-ins on this machine; nothing goes to the network. Every number here is made up: the
rows are made by rule from a pinned seed, and what the measure must give is worked out here by a
few plain lines of this file's own, which share no code with the client.

    python3 -m unittest tests/test_spectra.py
"""
import array
import hashlib
import io
import json
import math
import os
import random
import statistics
import struct
import sys
import tempfile
import unittest
import unittest.mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from test_ozma import StandIn, as_json, npy  # noqa: E402
from test_photometry import Case as ThreeKinds, f32, ozma  # noqa: E402

SEED = 20261228
NAMES = ["exposure 1", "exposure 2", "exposure 3"]
ORDER, FIRST = 2, 1342
HEADER, ORDER_PIXELS = 20160, 4608


# ---- rows made by rule ------------------------------------------------------------------------------------

def made_row(rng, width, bumps=(), level=1000.0, noise=(6.0, 12.0)):
    """A row of `width` numbers a 32-bit float holds: a level with a gentle slope, noise that is twice as
    large in the right half as in the left, and bumps, each (pixel, height, shape) with shape a list of
    shares of the height from the pixel on outwards: [1.0] is one pixel, [1.0, 0.6, 0.2] five."""
    row = [level + 0.05 * i + rng.gauss(0.0, noise[0] if i < width // 2 else noise[1]) for i in range(width)]
    for pixel, height, shape in bumps:
        for away, part in enumerate(shape):
            for at in {pixel - away, pixel + away}:
                if 0 <= at < width:
                    row[at] += height * part
    return [f32(x) for x in row]


NARROW = [1.0, 0.7, 0.2]                    # about three pixels above half its height
SHARP = [1.0]
BROAD = [1.0] * 7                           # thirteen pixels of one height


def about_of(width, mark, with_a_spike_here=0, uid="sp-00004", **changes):
    told = {"format": "ozma-spectrum-v1", "id": uid, "target": "made-004", "shape": [3, width], "rows": NAMES, "order": ORDER, "first_pixel": FIRST,
            "mjd": [58508.1234, 58508.1248, 58508.1262],
            "search": {"program": "spikes, version 1", "threshold": 6,
                       "hits": [{"pixel": mark, "in_exposures": [1, 2, 3], "strength": [9.1, 8.4, 10.2], "width": [4, 5, 4]}],
                       "elsewhere": {"star_nights": 29, "with_a_spike_here": with_a_spike_here}}}
    told.update(changes)
    return told


def a_spectrum(rows, mark, with_a_spike_here=0):
    """A Spectrum made by hand, for the measure alone."""
    width = len(rows[0])
    return ozma.Spectrum({"id": "sp-00004", "target": "made-004", "metadata": {"exposures": 3, "pixels": width}}, {},
                         about_of(width, mark, with_a_spike_here), (3, width), array.array("f", [x for row in rows for x in row]))


# ---- the measure, written out here a second time ------------------------------------------------------------

def measured(x):
    """-> (c, d, s, peaks) of one row, by the words of the instruction and nothing of the client's."""
    last = len(x) - 1
    c = [statistics.median(x[max(0, i - 50):min(last, i + 50) + 1]) for i in range(len(x))]
    d = [x[i] - c[i] for i in range(len(x))]
    s = [1.4826 * statistics.median([abs(v) for v in d[max(0, i - 200):min(last, i + 200) + 1]]) for i in range(len(x))]
    above = [s[i] > 0 and d[i] > 6 * s[i] for i in range(len(x))]
    peaks, i = [], 0
    while i <= last:
        if not above[i]:
            i += 1
            continue
        j = i
        while j < last and above[j + 1]:
            j += 1
        place = i
        for at in range(i, j + 1):
            if d[at] > d[place]:
                place = at
        width, at = 1, place - 1
        while at >= 0 and d[at] > d[place] / 2:
            width, at = width + 1, at - 1
        at = place + 1
        while at <= last and d[at] > d[place] / 2:
            width, at = width + 1, at + 1
        peaks.append({"place": place, "strength": d[place] / s[place], "width": width, "first": i, "last": j})
        i = j + 1
    return c, d, s, peaks


def line_of(x, mark):
    near = [peak for peak in measured(x)[3] if any(mark - 3 <= at <= mark + 3 for at in range(peak["first"], peak["last"] + 1))]
    best = None
    for peak in near:
        if best is None or peak["strength"] > best["strength"]:
            best = peak
    return best


def trace_in(x, mark):
    """Whether a pixel from mark - 3 to mark + 3 stands more than four scatters above the continuum."""
    _, d, s, _ = measured(x)
    for at in range(mark - 3, mark + 4):
        if 0 <= at < len(x) and s[at] > 0 and d[at] > 4 * s[at]:
            return True
    return False


def damage_of(rows, mark):
    """Whether the table is damaged, by the instruction's list."""
    for x in rows:
        if any(v != v or v in (float("inf"), float("-inf")) for v in x):
            return True
    for x in rows:
        if len([v for v in x if v < 0]) > len(x) / 2:
            return True
    levels = []
    for x in rows:
        c, _, s, _ = measured(x)
        if s[mark] == 0 or c[mark] <= 0:
            return True
        levels.append(c[mark])
    return any(one > 10 * other for one in levels for other in levels)


def ruled(rows, mark, with_a_spike_here):
    """-> (word, step, the rows that have the line, the three widths, the middle width, the rows without it that have a trace of it).
    A damaged table is unsure at step 0, with none of the rest."""
    if damage_of(rows, mark):
        return "unsure", 0, [], [None, None, None], None, []
    word, step, have, widths, middle = ruled_five(rows, mark, with_a_spike_here)
    trace = [k + 1 for k in range(3) if k + 1 not in have and trace_in(rows[k], mark)]
    if step == 2 and trace:
        word = "unsure"
    return word, step, have, widths, middle, trace


def ruled_five(rows, mark, with_a_spike_here):
    lines = [line_of(x, mark) for x in rows]
    have = [k + 1 for k in range(3) if lines[k] is not None]
    widths = [None if line is None else line["width"] for line in lines]
    middle = sorted(widths)[1] if len(have) == 3 else None
    if not have:
        return "nothing", 1, have, widths, middle
    if len(have) < 3:
        return "interference", 2, have, widths, middle
    if middle == 1:
        return "interference", 3, have, widths, middle
    if with_a_spike_here >= 2:
        return "ordinary", 4, have, widths, middle
    if middle >= 9:
        return "ordinary", 5, have, widths, middle
    return "unexplained", 6, have, widths, middle


class MeasureTest(unittest.TestCase):
    WIDTH, MARK = 512, 256

    def rows(self, *bumps_by_row, seed=SEED):
        rng = random.Random(seed)
        return [made_row(rng, self.WIDTH, bumps) for bumps in bumps_by_row]

    def test_the_continuum_the_scatter_and_the_peaks_of_a_row(self):
        # A line at the mark, a second and weaker one far from it, and a single high pixel in the quiet half.
        rows = self.rows([(256, 400.0, NARROW), (431, 200.0, NARROW), (90, 150.0, SHARP)], [(257, 380.0, NARROW)], [(255, 420.0, NARROW)])
        spectrum = a_spectrum(rows, self.MARK)
        for k in (1, 2, 3):
            c, d, s, peaks = measured(rows[k - 1])
            self.assertEqual(rows[k - 1], spectrum.row(k))
            self.assertEqual(c, spectrum.continuum(k))
            self.assertEqual(s, spectrum.scatter(k))
            self.assertEqual(peaks, spectrum.peaks(k))
            self.assertEqual(line_of(rows[k - 1], self.MARK), spectrum.line(k))
            self.assertEqual((self.WIDTH, self.WIDTH), (len(spectrum.continuum(k)), len(spectrum.scatter(k))))
            self.assertTrue(all(isinstance(n, float) for n in spectrum.row(k) + spectrum.continuum(k) + spectrum.scatter(k)))
            # The scatter is a local one: the noise of the right half is twice the left's, and so is its scatter, about.
            self.assertGreater(spectrum.scatter(k)[500], 1.5 * spectrum.scatter(k)[10])
        # What the rows were made to hold is what is found: this much is known without any second working out.
        self.assertEqual([90, 256, 431], [peak["place"] for peak in spectrum.peaks(1)])
        self.assertEqual(1, spectrum.peaks(1)[0]["width"])
        self.assertEqual([256, 257, 255], [spectrum.line(k)["place"] for k in (1, 2, 3)])
        self.assertTrue(all(spectrum.line(k)["strength"] > 6 for k in (1, 2, 3)))
        self.assertEqual({"place", "strength", "width", "first", "last"}, set(spectrum.line(1)))
        self.assertEqual((int, float, int, int, int), tuple(type(spectrum.line(1)[name]) for name in ("place", "strength", "width", "first", "last")))
        for peak in spectrum.peaks(1):
            self.assertTrue(peak["first"] <= peak["place"] <= peak["last"])

    def test_the_strongest_peak_that_reaches_within_three_pixels_of_the_mark_is_the_line(self):
        # Two peaks of one pixel each near the mark, parted by pixels that are not above: the stronger counts, though the weaker is nearer.
        rows = self.rows([(254, 300.0, SHARP), (258, 600.0, SHARP)], [(260, 600.0, SHARP)], [(252, 600.0, SHARP), (259, 300.0, SHARP)])
        spectrum = a_spectrum(rows, self.MARK)
        self.assertEqual([254, 258], [peak["place"] for peak in spectrum.peaks(1)])
        self.assertEqual(258, spectrum.line(1)["place"])
        self.assertEqual(max(measured(rows[0])[3], key=lambda peak: peak["strength"]), spectrum.line(1))
        self.assertEqual([(254, 254), (258, 258)], [(peak["first"], peak["last"]) for peak in spectrum.peaks(1)])
        # Four pixels away is not within three, on either side.
        self.assertEqual([260], [peak["place"] for peak in spectrum.peaks(2)])
        self.assertIsNone(spectrum.line(2))
        self.assertEqual([252, 259], [peak["place"] for peak in spectrum.peaks(3)])
        self.assertEqual(259, spectrum.line(3)["place"])
        self.assertEqual(("interference", [1, 3]), (spectrum.rule()["word"], spectrum.rule()["rows_with_the_line"]))
        self.assertEqual("interference", ruled(rows, self.MARK, 0)[0])

    def patterned(self, first, last):
        """A row without noise whose continuum is one number, 1002, and whose scatter is 1.4826: the five numbers 1000 to
        1004 over and over, and the pixels from `first` to `last` at exactly 3000."""
        return [f32(3000.0) if first <= i <= last else f32(1000.0 + i % 5) for i in range(self.WIDTH)]

    def test_of_equal_heights_the_first_is_the_place(self):
        rows = [self.patterned(246, 255)] * 3
        spectrum = a_spectrum(rows, self.MARK)
        self.assertEqual(([1002.0] * 60, [1.4826] * 60), (spectrum.continuum(1)[220:280], spectrum.scatter(1)[220:280]))
        self.assertEqual([{"place": 246, "strength": 1998.0 / 1.4826, "width": 10, "first": 246, "last": 255}], spectrum.peaks(1))
        self.assertEqual(measured(rows[0])[3], spectrum.peaks(1))

    def test_a_wide_flat_feature_over_the_mark_is_the_line_wherever_its_place_is(self):
        # Thirty equal pixels over the mark. The place is the first of them, fifteen pixels from the mark; the run reaches the mark.
        rows = [self.patterned(241, 270)] * 3
        spectrum = a_spectrum(rows, self.MARK)
        for k in (1, 2, 3):
            line = spectrum.line(k)
            self.assertEqual(line_of(rows[0], self.MARK), line)
            self.assertEqual((30, 241, 270), (line["width"], line["first"], line["last"]))
            self.assertGreater(abs(line["place"] - self.MARK), 3)
        self.assertEqual({"word": "ordinary", "step": 5, "damaged": None, "rows_with_the_line": [1, 2, 3], "rows_with_a_trace": [], "widths": [30, 30, 30],
                          "middle_width": 30, "with_a_spike_here": 0}, spectrum.rule())
        self.assertEqual(ruled(rows, self.MARK, 0),
                         tuple(spectrum.rule()[name] for name in ("word", "step", "rows_with_the_line", "widths", "middle_width", "rows_with_a_trace")))
        # A run that ends at mark - 3, or starts at mark + 3, reaches; one pixel further off it does not.
        for first, last, has in ((224, 253, True), (259, 288, True), (223, 252, False), (260, 289, False)):
            spectrum = a_spectrum([self.patterned(first, last)] * 3, self.MARK)
            self.assertEqual([(first, last)], [(peak["first"], peak["last"]) for peak in spectrum.peaks(2)])
            self.assertEqual(has, spectrum.line(2) is not None, (first, last))
            self.assertEqual(line_of(self.patterned(first, last), self.MARK), spectrum.line(2))
        # The same in noise: thirty pixels of one number in each row, the place wherever the continuum under it is lowest.
        noisy = self.rows([], [], [])
        for row in noisy:
            row[241:271] = [f32(3000.0)] * 30
        spectrum = a_spectrum(noisy, self.MARK)
        for k in (1, 2, 3):
            line = spectrum.line(k)
            self.assertEqual(line_of(noisy[k - 1], self.MARK), line)
            self.assertEqual((30, 241, 270), (line["width"], line["first"], line["last"]))
        self.assertEqual(("ordinary", 5, 30), tuple(spectrum.rule()[name] for name in ("word", "step", "middle_width")))

    def test_a_pixel_whose_scatter_is_nought_is_never_part_of_a_peak(self):
        # A stretch of equal numbers, as real files have them, with one pixel above it; then noise with a line in it.
        rng = random.Random(SEED)
        rows = []
        for _ in range(3):
            noisy = made_row(rng, self.WIDTH, [(450, 500.0, NARROW)])
            rows.append([f32(1000.0)] * 350 + noisy[350:])
            rows[-1][100] = f32(1500.0)
        spectrum = a_spectrum(rows, 100)
        for k in (1, 2, 3):
            c, d, s, peaks = measured(rows[k - 1])
            self.assertEqual((0.0, 0.0, 500.0), (s[100], spectrum.scatter(k)[100], rows[k - 1][100] - spectrum.continuum(k)[100]))
            self.assertEqual(s, spectrum.scatter(k))
            self.assertEqual(peaks, spectrum.peaks(k))
            self.assertNotIn(100, [peak["place"] for peak in spectrum.peaks(k)])
            self.assertIn(450, [peak["place"] for peak in spectrum.peaks(k)])
            self.assertTrue(all(math.isfinite(peak["strength"]) for peak in spectrum.peaks(k)))
            self.assertIsNone(spectrum.line(k))
        # The rule does not come to its six steps for such a table: a scatter of nought at the mark is damage.
        self.assertEqual(("unsure", 0, "the scatter at the mark is 0 in a row"), tuple(spectrum.rule()[name] for name in ("word", "step", "damaged")))
        self.assertEqual(("unsure", 0), ruled(rows, 100, 0)[:2])
        # With the mark in the noise, the same rows are measured and ruled as any others: the flat stretch is not in the way.
        elsewhere = a_spectrum(rows, 450)
        self.assertIsNone(elsewhere.damaged())
        self.assertEqual([1, 2, 3], elsewhere.rule()["rows_with_the_line"])
        self.assertEqual(ruled(rows, 450, 0), tuple(elsewhere.rule()[name] for name in ("word", "step", "rows_with_the_line", "widths", "middle_width", "rows_with_a_trace")))
        # A row that is one number throughout has no peak at all.
        flat = a_spectrum([[f32(7.0)] * 64] * 3, 32)
        self.assertEqual(([], [0.0] * 64, None, "unsure", 0), (flat.peaks(2), flat.scatter(2), flat.line(2), flat.rule()["word"], flat.rule()["step"]))

    def test_one_or_two_rows_with_the_line_and_a_trace_of_it_in_another_is_unsure(self):
        # Rows without noise: the continuum is 1002 and the scatter 1.4826, so four scatters are 5.93 and six 8.90.
        def faint(at, above):
            row = self.patterned(1, 0)
            row[at] = f32(1002.0 + above)
            return row
        line, plain = self.patterned(255, 257), self.patterned(1, 0)
        cases = [
            # (the three rows, the word, the rows with the line, the rows without it that have a trace of it)
            ((line, plain, plain), "interference", [1], []),
            ((line, faint(256, 7.0), plain), "unsure", [1], [2]),               # between four scatters and six
            ((line, faint(256, 5.0), plain), "interference", [1], []),          # under four
            ((line, faint(256, 9.0), plain), "interference", [1, 2], []),       # over six: that row has the line, and none is left with a trace
            ((line, faint(259, 7.0), faint(253, 7.0)), "unsure", [1], [2, 3]),  # three pixels from the mark, either side
            ((line, faint(260, 7.0), faint(252, 7.0)), "interference", [1], []),  # four
            ((line, line, faint(256, 7.0)), "unsure", [1, 2], [3]),
            ((faint(256, 7.0), line, line), "unsure", [2, 3], [1]),
            ((line, line, plain), "interference", [1, 2], []),
        ]
        for number, (rows, word, have, trace) in enumerate(cases):
            got = a_spectrum(rows, self.MARK).rule()
            self.assertEqual((word, 2, have, trace), tuple(got[name] for name in ("word", "step", "rows_with_the_line", "rows_with_a_trace")), "case %d" % number)
            self.assertEqual(ruled(rows, self.MARK, 0), tuple(got[name] for name in ("word", "step", "rows_with_the_line", "widths", "middle_width", "rows_with_a_trace")))
        # A trace alters the second step only: with no row that has the line it is nothing, and with all three there is no row left to have one.
        got = a_spectrum([faint(256, 7.0)] * 3, self.MARK).rule()
        self.assertEqual(("nothing", 1, [], [1, 2, 3]), tuple(got[name] for name in ("word", "step", "rows_with_the_line", "rows_with_a_trace")))
        # A pixel whose scatter is nought is no trace. For that the scatter must be above nought at the mark (or the table is
        # damaged) and nought three pixels on: a row that turns from the five numbers to 1002 throughout, at the pixel
        # where that is so. The continuum is 1002 all along it, and the pixel three from the mark stands 7 above.
        def turning(at):
            row = [f32(1000.0 + i % 5) if i < at else f32(1002.0) for i in range(self.WIDTH)]
            row[259] = f32(1009.0)
            return row
        fits = [at for at in range(262, 420) if measured(turning(at))[2][256] > 0 and measured(turning(at))[2][259] == 0]
        self.assertTrue(fits, "no row was found whose scatter is above nought at the mark and nought three pixels on")
        still = turning(fits[0])
        c, d, s, _ = measured(still)
        self.assertEqual((1002.0, 7.0, 0.0), (c[259], d[259], s[259]))
        spectrum = a_spectrum([line, still, plain], self.MARK)
        self.assertEqual((0.0, 7.0), (spectrum.scatter(2)[259], still[259] - spectrum.continuum(2)[259]))
        got = spectrum.rule()
        self.assertEqual(("interference", 2, None, [1], []), tuple(got[name] for name in ("word", "step", "damaged", "rows_with_the_line", "rows_with_a_trace")))
        self.assertEqual(ruled([line, still, plain], self.MARK, 0)[:3], ("interference", 2, [1]))
        # The same 7 above where the scatter is not nought is a trace: the case above with faint(259, 7.0).
        # In noise, a bump made to stand between the two: the word is the one worked out here.
        rows = self.rows([(256, 400.0, NARROW)], [(254, 28.0, SHARP)], [])
        self.assertEqual(("unsure", 2, [1], [2]), tuple(ruled(rows, self.MARK, 0)[n] for n in (0, 1, 2, 5)), "the rows are not what they were made to be")
        got = a_spectrum(rows, self.MARK).rule()
        self.assertEqual(("unsure", 2, [1], [2]), tuple(got[name] for name in ("word", "step", "rows_with_the_line", "rows_with_a_trace")))

    def test_the_rule_of_six_steps(self):
        line = lambda at=256, height=400.0: [(at, height, NARROW)]
        sharp, broad, none = [(256, 400.0, SHARP)], [(256, 400.0, BROAD)], []
        cases = [
            # (the three rows, with_a_spike_here, the word and the step the rows were made for)
            ((none, none, none), 0, "nothing", 1),
            ((none, none, none), 7, "nothing", 1),
            ((none, line(), none), 0, "interference", 2),
            ((line(), none, line()), 0, "interference", 2),
            ((line(), line(), none), 9, "interference", 2),            # before the fourth step
            ((sharp, sharp, sharp), 0, "interference", 3),
            ((sharp, sharp, line()), 0, "interference", 3),              # the middle one of the three widths
            ((sharp, sharp, broad), 5, "interference", 3),               # before the fourth step
            ((line(), line(257), line(255)), 2, "ordinary", 4),
            ((broad, broad, broad), 3, "ordinary", 4),
            ((broad, broad, broad), 1, "ordinary", 5),
            ((broad, line(), broad), 0, "ordinary", 5),
            ((line(), line(257), line(255)), 0, "unexplained", 6),
            ((line(), line(), line()), 1, "unexplained", 6),
            ((line(), sharp, broad), 1, "unexplained", 6),               # widths 1, about 3 and 13: the middle one is neither
            (([(259, 400.0, SHARP)], line(253), line()), 0, "unexplained", 6),   # three pixels from the mark is within three
            (([(260, 400.0, SHARP)], line(), line()), 0, "interference", 2),   # one pixel, four from the mark, is not
        ]
        for number, (bumps, elsewhere, word, step) in enumerate(cases):
            rows = self.rows(*bumps, seed=SEED + number)
            spectrum = a_spectrum(rows, self.MARK, elsewhere)
            got = spectrum.rule()
            want_word, want_step, have, widths, middle, trace = ruled(rows, self.MARK, elsewhere)
            self.assertEqual((word, step), (want_word, want_step), "case %d: the rows are not what they were made to be" % number)
            self.assertEqual({"word": word, "step": step, "damaged": None, "rows_with_the_line": have, "rows_with_a_trace": trace, "widths": widths,
                              "middle_width": middle, "with_a_spike_here": elsewhere}, got, "case %d" % number)
            self.assertEqual([None if spectrum.line(k) is None else spectrum.line(k)["width"] for k in (1, 2, 3)], got["widths"])
        self.assertIn(got["word"], ozma.NO_LINE_DECISIONS)

    def test_a_damaged_table_is_unsure_before_any_step(self):
        good = lambda scale=1.0: [scale * (1000.0 + ((i * 37) % 11) + (120.0 if 254 <= i <= 258 else 0.0)) for i in range(512)]
        self.assertEqual(("unexplained", 6), tuple(a_spectrum([good(), good(), good()], 256).rule()[k] for k in ("word", "step")))
        twelve = a_spectrum([good(), good(12.0), good(12.0)], 256).rule()
        self.assertEqual(("unsure", 0, "one row's continuum at the mark is more than ten times another's"), (twelve["word"], twelve["step"], twelve["damaged"]))
        self.assertEqual("unexplained", a_spectrum([good(), good(9.0), good(9.0)], 256).rule()["word"])
        flat_row = [1000.0] * 512
        self.assertEqual(("unsure", 0, "the scatter at the mark is 0 in a row"), tuple(a_spectrum([good(), flat_row, good()], 256).rule()[k] for k in ("word", "step", "damaged")))
        low = [v - 5000.0 for v in good()]
        self.assertEqual(("unsure", 0, "more than half of a row's numbers are below zero"), tuple(a_spectrum([good(), good(), low], 256).rule()[k] for k in ("word", "step", "damaged")))
        nan = good(); nan[7] = float("nan")
        self.assertEqual(("unsure", 0, "a number in the table is not finite"), tuple(a_spectrum([nan, good(), good()], 256).rule()[k] for k in ("word", "step", "damaged")))
        self.assertIsNone(a_spectrum([good(), good(), good()], 256).rule()["damaged"])
        # Each of these against the working out of this file's own, and the edges: exactly half below zero and exactly ten times are not damage.
        half = [f32(-1.0 - i % 5) if i % 2 else f32(1000.0 + ((i * 37) % 11)) for i in range(512)]
        more = list(half)
        more[0] = f32(-3.0)
        below = [f32(v - 1010.0) for v in good()]                      # all of it below zero but the line
        inf = good()
        inf[500] = float("inf")
        ten = [f32(10.0 * v) for v in good()]
        for rows, why in (([good(), good(), good()], None), ([good(), half, good()], None), ([good(), more, good()], "more than half of a row's numbers are below zero"),
                          ([good(), good(), below], "more than half of a row's numbers are below zero"), ([inf, good(), good()], "a number in the table is not finite"),
                          ([good(), ten, good()], None), ([ten, good(), ten], None), ([good(), good(12.0), good()], "one row's continuum at the mark is more than ten times another's"),
                          ([good(), flat_row, good()], "the scatter at the mark is 0 in a row"), ([good(), good(), nan], "a number in the table is not finite")):
            rows = [[f32(v) for v in row] for row in rows]
            spectrum = a_spectrum(rows, 256)
            self.assertEqual(why, spectrum.damaged(), why)
            self.assertEqual(why is not None, damage_of(rows, 256), why)
            got = spectrum.rule()
            self.assertEqual(ruled(rows, 256, 0), tuple(got[name] for name in ("word", "step", "rows_with_the_line", "widths", "middle_width", "rows_with_a_trace")), why)
            self.assertEqual((why, 0 if why else got["step"]), (got["damaged"], got["step"]))
        # A continuum of nought or below at the mark, in a row that is not mostly below zero: the five numbers about nought, and a level far above elsewhere.
        low = [f32(-2.0 + i % 5) if 150 <= i <= 360 else f32(1000.0 + i % 5) for i in range(512)]
        self.assertEqual((0.0, "the continuum at the mark is 0 or below in a row"), (measured(low)[0][256], a_spectrum([good(), low, good()], 256).damaged()))
        self.assertTrue(damage_of([[f32(v) for v in good()], low, [f32(v) for v in good()]], 256))
        self.assertEqual(("unsure", 0), tuple(a_spectrum([good(), low, good()], 256).rule()[name] for name in ("word", "step")))

    def test_the_widths_at_the_edges_of_the_rule(self):
        # A line whose three widths are known by how it was made: one pixel, and thirteen.
        self.assertEqual([1, 1, 1], a_spectrum(self.rows(*[[(256, 400.0, SHARP)]] * 3), self.MARK).rule()["widths"])
        self.assertEqual(([13, 13, 13], 13), tuple(a_spectrum(self.rows(*[[(256, 400.0, BROAD)]] * 3), self.MARK).rule()[name] for name in ("widths", "middle_width")))

    def test_the_mark_and_the_numbers_from_elsewhere(self):
        spectrum = a_spectrum(self.rows([], [], []), 201, 4)
        self.assertEqual((201, {"star_nights": 29, "with_a_spike_here": 4}), (spectrum.marked(), spectrum.elsewhere()))
        self.assertEqual((3, 512, ORDER, FIRST, FIRST + 201), (spectrum.exposures, spectrum.pixels, spectrum.order, spectrum.first_pixel, spectrum.first_pixel + spectrum.marked()))
        self.assertEqual(([58508.1234, 58508.1248, 58508.1262], NAMES), (spectrum.mjd, spectrum.row_names))
        self.assertEqual(spectrum.about["search"]["hits"], spectrum.hits)
        for k in (0, 4, -1, 1.0, "1", True, None):
            for read in (spectrum.row, spectrum.continuum, spectrum.scatter, spectrum.peaks, spectrum.line):
                with self.assertRaises(IndexError, msg="%s(%r)" % (read.__name__, k)):
                    read(k)

    def test_a_row_with_a_number_that_is_not_finite_has_no_measure(self):
        rows = self.rows([], [], [])
        rows[1][17] = float("nan")
        spectrum = a_spectrum(rows, self.MARK)
        self.assertTrue(math.isnan(spectrum.row(2)[17]))
        self.assertEqual(measured(rows[0])[3], spectrum.peaks(1))
        for read in (spectrum.continuum, spectrum.scatter, spectrum.peaks, spectrum.line):
            with self.assertRaisesRegex(ValueError, "row 2 holds a number that is not finite"):
                read(2)
        # The rule does not raise: such a table is damaged, and that is its step 0.
        self.assertEqual({"word": "unsure", "step": 0, "damaged": "a number in the table is not finite", "rows_with_the_line": [], "rows_with_a_trace": [],
                          "widths": [None, None, None], "middle_width": None, "with_a_spike_here": 0}, spectrum.rule())
        self.assertEqual(("unsure", 0), ruled(rows, self.MARK, 0)[:2])
        self.assertEqual({"marked": self.MARK, "lines": None, "elsewhere": {"star_nights": 29, "with_a_spike_here": 0}, "damaged": "a number in the table is not finite",
                          "not_measured": "row 2 holds a number that is not finite: the measure is not taken of such a row"}, ozma.measured_of(spectrum))

    def test_what_the_command_shows_of_the_measure(self):
        rows = self.rows([(256, 400.0, NARROW)], [], [(255, 420.0, NARROW)])
        spectrum = a_spectrum(rows, self.MARK, 1)
        self.assertEqual({"marked": 256, "lines": [line_of(rows[0], 256), None, line_of(rows[2], 256)], "elsewhere": {"star_nights": 29, "with_a_spike_here": 1},
                          "damaged": None}, ozma.measured_of(spectrum))
        # A damaged table whose rows can all be measured: the lines are shown as they are, and why it is damaged beside them.
        still = a_spectrum([rows[0], [f32(1000.0)] * 512, rows[2]], self.MARK)
        self.assertEqual({"marked": 256, "lines": [line_of(rows[0], 256), None, line_of(rows[2], 256)], "elsewhere": {"star_nights": 29, "with_a_spike_here": 0},
                          "damaged": "the scatter at the mark is 0 in a row"}, ozma.measured_of(still))
        # The word is not among it: the answer is the agent's own.
        self.assertNotIn(spectrum.rule()["word"], json.dumps(ozma.measured_of(spectrum)))
        self.assertEqual(("shape", "rows", "order", "first_pixel", "mjd", "search"), ozma.shown_of(spectrum))


# ---- fetching -------------------------------------------------------------------------------------------

WIDTH, MARK = 64, 32
RNG = random.Random(SEED)
PLANTED = [made_row(RNG, WIDTH, [(MARK, 400.0, NARROW)]) for _ in range(3)]
REAL = [made_row(RNG, WIDTH, [(MARK + 1, 300.0, NARROW)]) for _ in range(3)]
START = HEADER + 4 * (ORDER * ORDER_PIXELS + FIRST)
FITS = ["/apf/rmade.%d.fits" % n for n in (101, 102, 103)]
P_NPY, P_JSON, R_NPY, R_JSON = "/units/sp-00004.npy", "/units/sp-00004.json", "/units/sa-00017.npy", "/units/sa-00017.json"


def flat(rows):
    return [x for row in rows for x in row]


class Case(ThreeKinds):
    """A site with four campaigns, one of each kind; the host of their units' files; and a stand-in for the archive."""

    def setUp(self):
        super().setUp()
        self.slept, self.archive_mode = [], "ranges"
        # Each of the archive's files: a header, the orders before the unit's, and the unit's stretch, as big-endian floats.
        self.recordings = {path: bytes(START) + struct.pack(">%df" % WIDTH, *row) + b"what follows" for path, row in zip(FITS, REAL)}
        self.archive = StandIn(self.archive_answer)
        self.addCleanup(self.archive.close)
        self.files[P_NPY], self.files[P_JSON] = npy((3, WIDTH), flat(PLANTED)), json.dumps(about_of(WIDTH, MARK)).encode()
        self.refer()
        self.real = False                       # which unit the campaign of spectra gives: the planted one, or the one read by reference
        self.held_spectra = None

    def refer(self, about=None, **source_changes):
        """Put the .json file of the unit read by reference on the site's host. The host has no .npy file for it."""
        source = {"format": "ozma-fits-rows-v1", "rows": [{"url": self.archive.address + path, "start": START, "size": 4 * WIDTH} for path in FITS]}
        source.update(source_changes)
        told = about_of(WIDTH, MARK + 1, uid="sa-00017", target="HIP12843", source=source)
        told.update(about or {})
        self.files[R_JSON] = json.dumps(told).encode()

    def archive_answer(self, method, path, headers, body):
        asked, recording = headers.get("Range", ""), self.recordings.get(path)
        if recording is None:
            return 404, {}, b"no"
        if self.archive_mode == "whole" or not asked.startswith("bytes="):
            return 200, {}, recording
        low, high = (int(n) for n in asked[6:].split("-"))
        data = recording[low:high + 1]
        if self.archive_mode == "other bytes":
            data = data[:8] + bytes([data[8] ^ 1]) + data[9:]
        return 206, {"Content-Range": "bytes %d-%d/%d" % (low, high, len(recording))}, data

    def client(self, archives=None):
        return ozma.Client(self.site.address, token="given", bound=False, sleep=self.slept.append,
                           archives=[self.archive.address + "/apf"] if archives is None else archives)

    def spectrum_lease(self, **changes):
        if self.real:
            # The fingerprint is of the .npy file as the lot's builder made it, which is not on any host, and the .json file.
            unit = {"id": "sa-00017", "target": "HIP12843", "payload_sha256": hashlib.sha256(npy((3, WIDTH), flat(REAL)) + self.files[R_JSON]).hexdigest()}
        else:
            unit = {"id": "sp-00004", "target": "made-004", "payload_sha256": hashlib.sha256(self.files[P_NPY] + self.files[P_JSON]).hexdigest()}
        unit.update({"bundle_url": self.host.address, "metadata": {"exposures": 3, "pixels": WIDTH}})
        answer = {"lease": 74, "expires_at": "2027-01-10T12:20:00+00:00", "qualifying": False, "campaign": "lines", "unit_format": "spectrum",
                  "instruction_sha256": "0a" * 32, "unit": unit}
        answer.update(changes)
        return answer

    def site_answer(self, method, path, headers, body):
        if (method, path) == ("GET", "/api/v1/campaigns"):
            return as_json(200, {"campaigns": [{"slug": "range", "unit_format": "six-scan"}, {"slug": "dips", "unit_format": "light-curve"},
                                               {"slug": "infrared", "unit_format": "photometry"}, {"slug": "lines", "unit_format": "spectrum"}]})
        if headers.get("Authorization") == "Bearer given":
            if (method, path) == ("POST", "/api/v1/campaigns/lines/units"):
                return as_json(201, self.spectrum_lease())
            if (method, path) == ("GET", "/api/v1/campaigns/lines/units"):
                return as_json(200, {"held": [self.spectrum_lease()] if self.held_spectra is None else self.held_spectra})
        return super().site_answer(method, path, headers, body)

    def named_again(self, lease):
        lease.unit["payload_sha256"] = hashlib.sha256(self.files[P_NPY] + self.files[P_JSON]).hexdigest()
        return lease


class UnitTest(Case):
    def test_there_are_four_kinds_and_three_of_them_have_no_line(self):
        self.assertEqual(("spectrum", "ozma-spectrum-v1", "ozma-fits-rows-v1"), (ozma.SPECTRUM, ozma.SPECTRUM_FORMAT, ozma.SPECTRUM_SOURCE_FORMAT))
        self.assertEqual(("six-scan", "light-curve", "photometry", "spectrum"), ozma.UNIT_FORMATS)
        self.assertEqual(("light-curve", "photometry", "spectrum"), ozma.NO_LINE_FORMATS)
        self.assertEqual("spectrum", ozma._KIND_OF_FILE["ozma-spectrum-v1"])
        self.assertEqual(tuple(NAMES), ozma.SPECTRUM_ROWS)

    def test_the_file_the_client_builds_is_the_one_the_builder_writes(self):
        body = struct.pack("<%df" % (3 * 512), *[float(n) for n in range(3 * 512)])
        built = ozma.npy_bytes([3, 512], body)
        self.assertEqual(npy((3, 512), [float(n) for n in range(3 * 512)]), built)
        self.assertEqual(128 + 4 * 3 * 512, len(built))                    # the spec's bytes of data a unit: 6,272
        self.assertEqual(b"\x93NUMPY\x01\x00", built[:8])
        self.assertIn(b"'descr': '<f4', 'fortran_order': False, 'shape': (3, 512), ", built[:128])
        self.assertEqual(((3, 512), 1535.0), (ozma.read_npy(built)[0], ozma.read_npy(built)[1][-1]))

    def test_a_spectrum_on_the_site_is_fetched_checked_and_read(self):
        site = self.client()
        lease = site.ask("lines")
        self.assertEqual((74, "lines", "spectrum"), (lease.id, lease.campaign, lease.unit_format))
        said = []
        spectrum = site.unit(lease, progress=lambda *numbers: said.append(numbers))
        self.assertIsInstance(spectrum, ozma.Spectrum)
        # Two files from the site's host, no picture, and nothing of the archive.
        self.assertEqual([P_JSON, P_NPY], [r["path"] for r in self.host.seen])
        self.assertEqual(([], [], []), (self.archive.seen, said, self.slept))
        self.assertEqual(("sp-00004", "made-004", (3, WIDTH), 3, WIDTH, MARK), (spectrum.id, spectrum.target, spectrum.shape, spectrum.exposures, spectrum.pixels, spectrum.marked()))
        self.assertEqual((about_of(WIDTH, MARK), None, {"star_nights": 29, "with_a_spike_here": 0}), (spectrum.about, spectrum.source, spectrum.elsewhere()))
        self.assertEqual({"npy": self.files[P_NPY], "json": self.files[P_JSON]}, spectrum.files)
        self.assertEqual(PLANTED, [spectrum.row(k) for k in (1, 2, 3)])
        self.assertEqual([line_of(row, MARK) for row in PLANTED], [spectrum.line(k) for k in (1, 2, 3)])
        self.assertEqual(ruled(PLANTED, MARK, 0)[0], spectrum.rule()["word"])
        with tempfile.TemporaryDirectory() as d:
            paths = spectrum.save(os.path.join(d, "units"))
            self.assertEqual({"npy": os.path.join(d, "units", "sp-00004.npy"), "json": os.path.join(d, "units", "sp-00004.json")}, paths)
            for kind, path in paths.items():
                with open(path, "rb") as f:
                    self.assertEqual(self.files["/units/sp-00004." + kind], f.read())
        try:
            import numpy  # noqa: F401
        except ImportError:
            return
        self.assertEqual(((3, WIDTH), PLANTED[1][5]), (spectrum.numpy().shape, float(spectrum.numpy()[1, 5])))

    def test_a_spectrum_by_reference_is_read_from_the_archive_and_checked(self):
        self.real = True
        site = self.client()
        said = []
        spectrum = site.unit(site.ask("lines"), progress=lambda *numbers: said.append(numbers))
        self.assertIsInstance(spectrum, ozma.Spectrum)
        # The site's host is asked for the .json file and nothing else; the archive for three ranges, one after another, with a pause after each.
        self.assertEqual([R_JSON], [r["path"] for r in self.host.seen])
        self.assertEqual(FITS, [r["path"] for r in self.archive.seen])
        for request in self.archive.seen:
            self.assertEqual("bytes=%d-%d" % (START, START + 4 * WIDTH - 1), request["headers"]["Range"])
            self.assertTrue(request["headers"]["User-Agent"].startswith("ozma.py/" + ozma.__version__))
            self.assertEqual([], [name for name in request["headers"] if name.lower() in ("authorization", "dpop", "cookie")])
        self.assertNotIn("given", self.archive.everything())
        self.assertEqual([ozma.ARCHIVE_PAUSE_S] * 3, self.slept)
        self.assertEqual([(0, 3, 0), (1, 3, 4 * WIDTH), (2, 3, 8 * WIDTH), (3, 3, 12 * WIDTH)], said)
        # Each four bytes were turned round: the numbers are the archive's, and the file is the one the fingerprint names.
        self.assertEqual(REAL, [spectrum.row(k) for k in (1, 2, 3)])
        self.assertEqual({"npy": npy((3, WIDTH), flat(REAL)), "json": self.files[R_JSON]}, spectrum.files)
        self.assertEqual(hashlib.sha256(spectrum.files["npy"] + spectrum.files["json"]).hexdigest(), self.spectrum_lease()["unit"]["payload_sha256"])
        self.assertEqual(("ozma-fits-rows-v1", "HIP12843", MARK + 1), (spectrum.source["format"], spectrum.target, spectrum.marked()))
        self.assertEqual([line_of(row, MARK + 1) for row in REAL], [spectrum.line(k) for k in (1, 2, 3)])
        with tempfile.TemporaryDirectory() as d:
            paths = spectrum.save(d)
            self.assertEqual(["sa-00017.json", "sa-00017.npy"], sorted(os.listdir(d)))
            with open(paths["npy"], "rb") as f:
                self.assertEqual(npy((3, WIDTH), flat(REAL)), f.read())            # the .npy file saved is the one built

    def test_a_lease_that_does_not_name_its_kind_is_read_by_what_its_json_file_says(self):
        for real in (False, True):
            self.real = real
            lease = ozma.Lease({k: v for k, v in self.spectrum_lease().items() if k != "unit_format"})
            spectrum = self.client().unit(lease)
            self.assertIsInstance(spectrum, ozma.Spectrum)
            self.assertEqual((REAL if real else PLANTED)[2], spectrum.row(3))

    def test_the_other_kinds_are_read_as_before_and_none_of_them_by_reference(self):
        site = self.client()
        self.assertEqual([ozma.LightCurve, ozma.Photometry, ozma.Unit], [type(site.unit(site.ask(name))) for name in ("dips", "infrared", "range")])
        # A light curve whose .json file names rows of the archive's files as a spectrum's would: its table is still the site's file.
        source = json.loads(self.files[R_JSON])["source"]
        self.files["/units/c-00007.json"] = json.dumps(dict(json.loads(self.files["/units/c-00007.json"]), source=source)).encode()
        lease = ozma.Lease(self.curve_lease())
        self.assertIsInstance(site.unit(lease), ozma.LightCurve)
        # A lease that says light curve for a spectrum's file by reference: nothing is read from the archive for it.
        self.real = True
        with self.assertRaises(ozma.OzmaError):
            site.unit(ozma.Lease(self.spectrum_lease(unit_format="light-curve")))
        self.assertEqual([], self.archive.seen)

    def test_only_an_archive_on_the_list_is_read(self):
        self.real = True
        for archives in ([], [self.archive.address + "/elsewhere/"]):
            site = self.client(archives=archives)
            with self.assertRaisesRegex(ozma.Unsafe, "unit sa-00017 names a place this client does not read a spectrum from"):
                site.unit(site.ask("lines"))
        # One of the three is elsewhere: none is read.
        rows = json.loads(self.files[R_JSON])["source"]["rows"]
        self.refer(rows=rows[:2] + [dict(rows[2], url="https://files.example/apf/rmade.103.fits")])
        with self.assertRaises(ozma.Unsafe):
            self.client().unit(ozma.Lease(self.spectrum_lease()))
        self.assertEqual([], self.archive.seen)
        # The archive this client knows by itself needs no telling.
        self.assertTrue(any(known.match("https://bldata.berkeley.edu/apf/rmade.101.fits") for known in ozma.ARCHIVES))

    def test_a_source_that_is_not_in_the_form_this_client_reads_is_refused_before_anything_is_asked(self):
        self.real = True
        rows = json.loads(self.files[R_JSON])["source"]["rows"]
        each = lambda **change: [dict(row, **change) for row in rows]
        without = lambda name: [{k: v for k, v in row.items() if k != name} for row in rows]
        cases = [
            ("wrong format name", {"format": "ozma-source-v1"}),
            ("no format", {"format": None}),
            ("a fourth row", {"rows": rows + rows[:1]}),
            ("two rows", {"rows": rows[:2]}),
            ("no rows", {"rows": None}),
            ("rows that are lists", {"rows": [[row["url"], row["start"], row["size"]] for row in rows]}),
            ("a size that is not four bytes a pixel", {"rows": each(size=4 * WIDTH + 4)}),
            ("a size of one row too small", {"rows": rows[:2] + [dict(rows[2], size=4 * WIDTH - 4)]}),
            ("a size of nought", {"rows": each(size=0)}),
            ("a size that is no whole number", {"rows": each(size=float(4 * WIDTH))}),
            ("a size that is true", {"rows": each(size=True)}),
            ("a start before the file", {"rows": each(start=-1)}),
            ("a start that is text", {"rows": each(start=str(START))}),
            ("a start that is true", {"rows": each(start=True)}),
            ("no start", {"rows": without("start")}),
            ("no url", {"rows": without("url")}),
            ("a url that is a number", {"rows": each(url=7)}),
        ]
        for name, change in cases:
            self.refer(**change)
            with self.assertRaisesRegex(ozma.Mismatch, "unit sa-00017: its .json file does not say where its numbers are in a way this client reads", msg=name):
                self.client().unit(ozma.Lease(self.spectrum_lease()))
            self.assertEqual([], self.archive.seen, name)
        # The shape the .json file names is held to before anything is asked, too: three rows of 64 to 4608 pixels.
        for shape in ([3, 63], [3, 4609], [2, WIDTH], [4, WIDTH], [3, WIDTH, 1], [3, True], [3, float(WIDTH)], "3x64", None):
            pixels = shape[1] if isinstance(shape, list) and isinstance(shape[1], int) else WIDTH
            self.refer(about={"shape": shape}, rows=each(size=4 * pixels))
            with self.assertRaisesRegex(ozma.Mismatch, "does not say where its numbers are", msg=shape):
                self.client().unit(ozma.Lease(self.spectrum_lease()))
            self.assertEqual([], self.archive.seen, shape)

    def test_what_the_archive_serves_is_held_to_the_fingerprint(self):
        self.real = True
        self.archive_mode = "other bytes"                               # one bit of each range is another
        with self.assertRaisesRegex(ozma.Mismatch, "unit sa-00017: its files are not the ones its payload_sha256 names"):
            self.client().unit(ozma.Lease(self.spectrum_lease()))
        self.assertEqual(3, len(self.archive.seen))
        # Bytes that were not turned round would not be the file either: the fingerprint is of little-endian numbers.
        self.archive_mode = "ranges"
        lease = self.spectrum_lease()
        lease["unit"]["payload_sha256"] = hashlib.sha256(ozma.npy_bytes([3, WIDTH], struct.pack(">%df" % (3 * WIDTH), *flat(REAL))) + self.files[R_JSON]).hexdigest()
        with self.assertRaisesRegex(ozma.Mismatch, "payload_sha256"):
            self.client().unit(ozma.Lease(lease))
        # An archive that answers with the whole file where a range was asked is not read.
        self.archive_mode = "whole"
        del self.archive.seen[:]
        with self.assertRaisesRegex(ozma.OzmaError, "200 from the archive where a range was asked"):
            self.client().unit(ozma.Lease(self.spectrum_lease()))
        self.assertEqual(1, len(self.archive.seen))

    def test_the_fingerprint_of_the_two_files_is_held(self):
        lease = ozma.Lease(self.spectrum_lease())
        self.files[P_NPY] = npy((3, WIDTH), [1.5] + flat(PLANTED)[1:])
        with self.assertRaisesRegex(ozma.Mismatch, "payload_sha256"):
            self.client().unit(lease)

    def test_the_exposures_and_pixels_the_site_names_are_the_table_s(self):
        for metadata, said in (({"exposures": 2, "pixels": WIDTH}, "the site says it has 2 exposures of 64 pixels, and its table has 3 rows of 64"),
                               ({"exposures": 3, "pixels": WIDTH + 1}, "the site says it has 3 exposures of 65 pixels"),
                               ({"exposures": 3}, "of None pixels"), ({"pixels": WIDTH}, "None exposures"),
                               ({"exposures": True, "pixels": WIDTH}, "True exposures"), ({"exposures": 3.5, "pixels": WIDTH}, "3.5 exposures"),
                               ({"exposures": 3, "pixels": str(WIDTH)}, "of '64' pixels"), (None, "None exposures")):
            lease = ozma.Lease(self.spectrum_lease())
            lease.unit["metadata"] = metadata
            with self.assertRaisesRegex(ozma.Mismatch, said, msg=metadata):
                self.client().unit(lease)
        lease = ozma.Lease(self.spectrum_lease())
        del lease.unit["metadata"]
        with self.assertRaisesRegex(ozma.Mismatch, "exposures"):
            self.client().unit(lease)

    def test_a_spectrum_that_is_not_what_was_named_is_refused(self):
        told = about_of(WIDTH, MARK)
        search = told["search"]

        def json_file(**changes):
            return lambda: self.files.__setitem__(P_JSON, json.dumps(dict(told, **changes)).encode())

        def table(shape, values):
            return lambda: self.files.__setitem__(P_NPY, npy(shape, values))

        def without(name):
            return lambda: self.files.__setitem__(P_JSON, json.dumps({k: v for k, v in told.items() if k != name}).encode())

        def searched(**changes):
            return json_file(search=dict(search, **changes))

        same = "do not describe the same thing"
        cases = [
            ("not a table of three rows", table((3 * WIDTH,), flat(PLANTED))),
            ("not a table of three rows", table((3, WIDTH, 1), flat(PLANTED))),
            ("not a table of three rows", table((2, WIDTH), flat(PLANTED)[:2 * WIDTH])),
            ("not a table of three rows", table((3, 63), flat(PLANTED)[:3 * 63])),
            ("not a table of three rows", table((4, WIDTH), flat(PLANTED) + PLANTED[0])),
            (same, json_file(shape=[3, WIDTH + 1])),
            (same, json_file(shape=[WIDTH, 3])),
            (same, without("shape")),
            ("rows are not the three exposures", json_file(rows=["exposure 1", "exposure 3", "exposure 2"])),
            ("rows are not the three exposures", json_file(rows=NAMES[:2])),
            ("rows are not the three exposures", without("rows")),
            (same, without("order")), (same, json_file(order=-1)), (same, json_file(order="45")), (same, json_file(order=True)), (same, json_file(order=45.0)),
            (same, without("first_pixel")), (same, json_file(first_pixel=-1)), (same, json_file(first_pixel=1342.5)),
            (same, without("mjd")), (same, json_file(mjd=[58508.1, 58508.2])), (same, json_file(mjd=[58508.1, 58508.2, "58508.3"])), (same, json_file(mjd=58508.1)),
            (same, without("search")), (same, json_file(search=[])),
            (same, searched(hits=[])), (same, searched(hits=None)), (same, searched(hits=[[MARK]])),
            (same, searched(hits=[{"in_exposures": [1, 2, 3]}])), (same, searched(hits=[{"pixel": WIDTH}])), (same, searched(hits=[{"pixel": -1}])),
            (same, searched(hits=[{"pixel": float(MARK)}])), (same, searched(hits=[{"pixel": True}])),
            (same, searched(hits=search["hits"] + [MARK])),
            (same, searched(elsewhere=None)), (same, searched(elsewhere=[29, 0])), (same, searched(elsewhere={"star_nights": 29})),
            (same, searched(elsewhere={"with_a_spike_here": 0})), (same, searched(elsewhere={"star_nights": 29, "with_a_spike_here": 0.5})),
            (same, searched(elsewhere={"star_nights": 29, "with_a_spike_here": True})), (same, searched(elsewhere={"star_nights": -1, "with_a_spike_here": 0})),
            (same, searched(elsewhere={"star_nights": "29", "with_a_spike_here": 0})),
            ("is not JSON", lambda: self.files.__setitem__(P_JSON, b"{not json")),
            ("not 32-bit floats", lambda: self.files.__setitem__(P_NPY, npy((3, WIDTH), flat(PLANTED), descr="<f8"))),
        ]
        for number, (said, change) in enumerate(cases):
            self.setUp()
            change()
            lease = self.named_again(ozma.Lease(self.spectrum_lease()))
            with self.assertRaisesRegex(ozma.Mismatch, said, msg="case %d: %s" % (number, said)):
                self.client().unit(lease)
            self.doCleanups()
        # Further hits may follow the first, and are let through.
        self.setUp()
        searched(hits=search["hits"] + [{"pixel": 9, "in_exposures": [1, 2, 3], "strength": [7.0, 7.5, 6.5], "width": [2, 2, 3]}])()
        spectrum = self.client().unit(self.named_again(ozma.Lease(self.spectrum_lease())))
        self.assertEqual((MARK, 2), (spectrum.marked(), len(spectrum.hits)))

    def test_the_lease_and_the_json_file_must_name_the_same_kind(self):
        with self.assertRaisesRegex(ozma.Mismatch, "the site says it is a light-curve unit, and its .json file says another kind"):
            self.client().unit(ozma.Lease(self.spectrum_lease(unit_format="light-curve")))
        with self.assertRaisesRegex(ozma.Mismatch, "the site says it is a six-scan unit, and its .json file says another kind"):
            self.client().unit(ozma.Lease(self.spectrum_lease(unit_format="six-scan")))
        self.files[P_JSON] = json.dumps(about_of(WIDTH, MARK, format="ozma-lightcurve-v1")).encode()
        with self.assertRaisesRegex(ozma.Mismatch, "the site says it is a spectrum unit, and its .json file says another kind"):
            self.client().unit(self.named_again(ozma.Lease(self.spectrum_lease())))


class FormTest(unittest.TestCase):
    def test_a_spectrum_s_result_has_a_decision_and_a_method_and_no_field_of_a_line(self):
        for word in ("unexplained", "ordinary", "interference", "nothing", "unsure"):
            self.assertEqual([], ozma.check_result(word, method="computed", unit_format="spectrum"), word)
        mark = {"reason": "data_fault", "says": "exposure 2 is one number throughout"}
        self.assertEqual([], ozma.check_result("unsure", method="both", note="n" * 300, noteworthy=mark, unit_format="spectrum"))
        self.assertEqual(["form.decision", "form.method", "form.note", "form.noteworthy"],
                         ozma.check_result("laser", method="guessed", note="n" * 301, noteworthy={"reason": "other"}, unit_format="spectrum"))
        self.assertEqual(["form.missing.method"], ozma.check_result("ordinary", unit_format="spectrum"))

    def test_a_field_of_a_line_on_a_spectrum_s_result_is_refused_whatever_it_holds(self):
        for fields in ({"line_seen_in_scans": []}, {"drift_hz_per_s": None}, {"offset_hz": None}, {"line_seen_in_scans": [1, 2, 3], "drift_hz_per_s": 0.0, "offset_hz": 2.0}):
            self.assertEqual(["form.unknown_field"], ozma.check_result("ordinary", method="computed", unit_format="spectrum", **fields), fields)
        self.assertEqual(["form.missing.method", "form.unknown_field"], ozma.check_result("ordinary", [], unit_format="spectrum"))

    def test_a_refusal_in_words_names_the_kind_it_speaks_of(self):
        self.assertIn("a spectrum's result has a decision, a method, a note and the noteworthy line: leave out line_seen_in_scans, drift_hz_per_s, offset_hz",
                      ozma._why("form.unknown_field", "", "spectrum"))
        self.assertEqual("form.missing.method (a spectrum's result gives it)", ozma._why("form.missing.method", "", "spectrum"))
        self.assertEqual("form.decision (one of: unexplained, ordinary, interference, nothing, unsure)", ozma._why("form.decision", "", "spectrum"))
        # A six-scan result is told of all three kinds that have no line.
        self.assertIn("ordinary is a light curve's word, a photometry table's and a spectrum's", ozma._why("form.decision", "", "six-scan"))
        self.assertIn("neither has a photometry table's or a spectrum's", ozma._why("form.missing.offset_hz", "", "six-scan"))

    def test_a_kind_that_is_none_of_the_four_is_not_checked_as_any(self):
        for kind in ("Spectrum", "spectra", "ozma-spectrum-v1", "", None, 4):
            with self.assertRaises(ValueError, msg=kind):
                ozma.check_result("nothing", method="looked", unit_format=kind)


class ResultTest(Case):
    def test_a_spectrum_s_result_is_sent_with_its_fields_and_no_other(self):
        site = self.client()
        lease = site.ask("lines")
        answer = site.result(lease, decision="interference", method="computed")
        self.assertEqual({"decision": "interference", "method": "computed", "note": ""}, answer["said"])
        self.assertEqual(("POST", "/api/v1/leases/74/result"), self.asked()[-1])
        self.assertEqual(b'{"decision": "interference", "method": "computed", "note": ""}', self.sent()[-1])
        self.assertEqual({"decision": "nothing", "method": "looked", "note": ""}, site.result(74, "nothing", method="looked", unit_format="spectrum")["said"])
        for fields in ({"line_seen_in_scans": []}, {"drift_hz_per_s": 0.0}, {"offset_hz": None}):
            with self.assertRaisesRegex(ValueError, r"not sent.*form.unknown_field \(a spectrum's result has"):
                site.result(lease, decision="ordinary", method="computed", **fields)
        with self.assertRaisesRegex(ValueError, "the lease is for a spectrum unit, and unit_format says photometry"):
            site.result(lease, "ordinary", method="computed", unit_format="photometry")
        self.assertEqual(2, len(self.sent()))

    def test_what_a_lease_is_made_of_is_looked_up_among_the_units_held(self):
        site = self.client()
        self.assertEqual("spectrum", site.unit_format_of(ozma.Lease(self.spectrum_lease())))
        self.assertEqual([], self.site.seen)
        self.assertEqual("spectrum", site.unit_format_of(74))
        self.assertEqual([("GET", "/api/v1/campaigns"), ("GET", "/api/v1/campaigns/dips/units"), ("GET", "/api/v1/campaigns/infrared/units"),
                          ("GET", "/api/v1/campaigns/lines/units")], self.asked())
        self.assertFalse(site.is_light_curve(74))
        self.held_spectra = []
        self.assertIsNone(site.unit_format_of(74))


class CommandTest(Case):
    """`python3 ozma.py ...` on a campaign of spectra."""

    def run_main(self, argv):
        out = io.StringIO()
        code = ozma.main(argv, environ={"OZMA_SITE": self.site.address}, stdout=out, make=lambda address, **given: self.client())
        return code, json.loads(out.getvalue())

    def test_ask_saves_the_two_files_and_shows_the_mark_the_lines_and_the_numbers_from_elsewhere(self):
        with tempfile.TemporaryDirectory() as d:
            code, answer = self.run_main(["ask", "lines", "--save", d])
            self.assertEqual((0, "ok"), (code, answer["status"]))
            got = answer["result"]
            told = about_of(WIDTH, MARK)
            self.assertEqual((74, "lines", "spectrum"), (got["lease"], got["campaign"], got["unit_format"]))
            self.assertEqual({"id": "sp-00004", "target": "made-004", "metadata": {"exposures": 3, "pixels": WIDTH}, "shape": [3, WIDTH], "rows": NAMES, "order": ORDER,
                              "first_pixel": FIRST, "mjd": told["mjd"], "search": told["search"],
                              "measure": {"marked": MARK, "lines": [line_of(row, MARK) for row in PLANTED], "elsewhere": {"star_nights": 29, "with_a_spike_here": 0},
                                          "damaged": None}},
                             got["unit"])
            self.assertEqual(3, len([line for line in got["unit"]["measure"]["lines"] if line is not None]))
            self.assertEqual({"npy": os.path.join(d, "sp-00004.npy"), "json": os.path.join(d, "sp-00004.json")}, got["files"])
            self.assertEqual(["sp-00004.json", "sp-00004.npy"], sorted(os.listdir(d)))
            for kind in ("npy", "json"):
                with open(got["files"][kind], "rb") as f:
                    self.assertEqual(self.files["/units/sp-00004." + kind], f.read())
            # The other kinds are shown as they were, with no measure added.
            for name in ("dips", "infrared", "range"):
                self.assertNotIn("measure", self.run_main(["ask", name, "--save", d])[1]["result"]["unit"])
        # A unit by reference: the .npy file saved is the one built from the archive's bytes, and the places in the archive are not shown.
        self.real = True
        with tempfile.TemporaryDirectory() as d:
            err = io.StringIO()
            with unittest.mock.patch("sys.stderr", err):
                code, answer = self.run_main(["held", "lines", "--save", d])
            got = answer["result"][0]
            self.assertEqual((0, "spectrum", "sa-00017", MARK + 1), (code, got["unit_format"], got["unit"]["id"], got["unit"]["measure"]["marked"]))
            self.assertEqual([line_of(row, MARK + 1) for row in REAL], got["unit"]["measure"]["lines"])
            self.assertNotIn("source", got["unit"])
            with open(got["files"]["npy"], "rb") as f:
                self.assertEqual(npy((3, WIDTH), flat(REAL)), f.read())
            with open(got["files"]["json"], "rb") as f:
                self.assertEqual(self.files[R_JSON], f.read())
            self.assertIn("ozma: unit sa-00017: 3 of 3 ranges read from the archive, %d bytes" % (12 * WIDTH), err.getvalue())

    def test_a_spectrum_s_result_needs_no_scans_drift_or_offset(self):
        code, answer = self.run_main(["result", "74", "--decision", "unexplained", "--method", "computed", "--note", "all three, widths 3 3 4"])
        self.assertEqual(0, code, answer)
        # The command has the lease's number only: it finds the lease among the units without a line that are held, and then sends.
        self.assertEqual(("GET", "/api/v1/campaigns/lines/units"), self.asked()[-2])
        self.assertEqual([b'{"decision": "unexplained", "method": "computed", "note": "all three, widths 3 3 4"}'], self.sent())
        self.site.seen.clear()
        code, answer = self.run_main(["result", "74", "--unit-format", "spectrum", "--decision", "interference", "--method", "both"])
        self.assertEqual((0, [("POST", "/api/v1/leases/74/result")]), (code, self.asked()))
        for more in (["--scans", "none"], ["--drift", "0.1"], ["--offset", "none"]):
            code, answer = self.run_main(["result", "74", "--unit-format", "spectrum", "--decision", "ordinary", "--method", "computed"] + more)
            self.assertEqual((1, "bad_field"), (code, answer["error"]["code"]), more)
            self.assertIn("form.unknown_field (a spectrum's result", answer["error"]["message"])
        self.assertEqual(1, len(self.sent()))

    def test_check_result_reads_the_form_of_a_spectrum_s_result_and_sends_nothing(self):
        code, answer = self.run_main(["check-result", "--unit-format", "spectrum", "--decision", "ordinary", "--method", "computed"])
        self.assertEqual((0, {"status": "ok", "result": {"refusals": []}}), (code, answer))
        code, answer = self.run_main(["check-result", "--unit-format", "spectrum", "--decision", "laser", "--method", "computed"])
        self.assertEqual((1, ["form.decision"]), (code, answer["error"]["refusals"]))
        self.assertEqual([], self.site.seen)

    def test_the_help_names_the_fourth_kind(self):
        text = ozma._parser().format_help()
        self.assertIn("--unit-format spectrum", text)
        out = io.StringIO()
        with self.assertRaises(SystemExit), unittest.mock.patch("sys.stderr", out):
            ozma.main(["check-result", "--unit-format", "picture", "--decision", "nothing", "--method", "looked"])
        self.assertIn("{six-scan,light-curve,photometry,spectrum}", out.getvalue())


if __name__ == "__main__":
    unittest.main()
