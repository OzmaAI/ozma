"""Tests of the skill's dispatcher. The client is replaced by a double that keeps what it was asked.

    python3 -m unittest skill/ozma/test_main.py
"""
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location("ozma_skill_main", os.path.join(HERE, "main.py"))
main = importlib.util.module_from_spec(spec)
spec.loader.exec_module(main)
ozma = main.ozma

KEY = "col_the-key-of-the-test"
# A photometry table's .json file. Every number is made up.
STAR = {"format": "ozma-photometry-v1", "id": "p-00003", "shape": [7, 3], "columns": list(ozma.PHOTOMETRY_COLUMNS), "bands": list(ozma.PHOTOMETRY_BANDS),
        "wavelength_um": [1.235, 1.662, 2.159, 3.3526, 4.6028, 11.5608, 22.0883],
        "flags": {"cc_flags": "0000", "ext_flg": 0, "n_2mass": 1, "na": 0, "nb": 1, "ph_qual": "AAAU", "sat": [0.0, 0.0, 0.0, 0.0], "var_flg": "110n"},
        "expected": {"jk": [0.55, 0.65], "k_w1": [0.05, 0.02], "k_w2": [-0.02, 0.025], "k_w3": [0.089, 0.039]},
        "search": {"program": "colour excess, version 1", "threshold": 3, "hits": []}}
# A spectrum's .json file, and its three rows of 64 pixels: the five numbers 1000 to 1004 over and over, and in the
# first two rows three pixels far above them at the mark. Every number is made up.
LINES = {"format": "ozma-spectrum-v1", "id": "sp-00004", "target": "made-004", "shape": [3, 64], "rows": list(ozma.SPECTRUM_ROWS), "order": 45, "first_pixel": 1342,
         "mjd": [58508.1234, 58508.1248, 58508.1262],
         "search": {"program": "spikes, version 1", "threshold": 6, "hits": [{"pixel": 32, "in_exposures": [1, 2], "strength": [9.0, 9.0], "width": [3, 3]}],
                    "elsewhere": {"star_nights": 29, "with_a_spike_here": 0}}}
WITH_LINE = [3000.0 if 31 <= i <= 33 else 1000.0 + i % 5 for i in range(64)]
WITHOUT = [1000.0 + i % 5 for i in range(64)]


class Site:
    """Stands where ozma.Client stands. Every call is kept; `fails` makes the next call raise."""

    made = []
    fails = None
    unit_fails = None
    curves = False                          # whether the campaign's units are light curves
    stars = False                           # whether they are photometry tables
    spectra = False                         # whether they are spectra

    def __init__(self, address, api_key=None, colony=None, subject_token=None, keep=None):
        self.address, self.api_key, self.colony, self.subject_token, self.calls = address, api_key, colony, subject_token, []
        self.keep = keep
        Site.made.append(self)

    def __getattr__(self, name):
        def call(*args, **kwargs):
            self.calls.append((name, args, kwargs))
            if Site.fails is not None:
                raise Site.fails
            if name == "unit_format_of":
                return "spectrum" if Site.spectra else "photometry" if Site.stars else "light-curve" if Site.curves else None
            if name in ("ask", "held", "unit") and Site.spectra:
                lease = ozma.Lease({"lease": 74, "expires_at": "2027-01-10T12:20:00+00:00", "qualifying": False, "campaign": args[0], "unit_format": "spectrum",
                                    "instruction_sha256": "0a" * 32, "unit": {"id": "sp-00004", "target": "made-004", "bundle_url": "https://files.example/lot",
                                                                              "payload_sha256": "cd" * 32, "metadata": {"exposures": 3, "pixels": 64}}})
                return {"ask": lease, "held": [lease]}.get(name) or ozma.Spectrum(args[0].unit, {"npy": b"table", "json": b"{}"}, LINES, (3, 64), WITH_LINE * 2 + WITHOUT)
            if name in ("ask", "held", "unit") and Site.stars:
                lease = ozma.Lease({"lease": 63, "expires_at": "2027-01-10T12:20:00+00:00", "qualifying": False, "campaign": args[0], "unit_format": "photometry",
                                    "instruction_sha256": "ef" * 32, "unit": {"id": "p-00003", "target": None, "bundle_url": "https://files.example/lot",
                                                                              "payload_sha256": "cd" * 32, "metadata": {"bands": 7}}})
                return {"ask": lease, "held": [lease]}.get(name) or ozma.Photometry(args[0].unit, {"npy": b"table", "json": b"{}"}, STAR, (7, 3), [0.0] * 21)
            if name in ("ask", "held", "unit") and Site.curves:
                lease = ozma.Lease({"lease": 52, "expires_at": "2027-01-10T12:20:00+00:00", "qualifying": False, "campaign": args[0], "unit_format": "light-curve",
                                    "instruction_sha256": "cd" * 32, "unit": {"id": "c-00007", "target": None, "bundle_url": "https://files.example/lot",
                                                                              "payload_sha256": "cd" * 32, "metadata": {"points": 2, "span_days": 0.25}}})
                about = {"format": "ozma-lightcurve-v1", "id": "c-00007", "shape": [2, 6], "columns": list(ozma.LIGHT_CURVE_COLUMNS), "cadence_days": 0.25,
                         "search": {"program": "dips-1", "threshold": 5.0, "half_window_days": 1.0, "min_rows": 3, "hits": []}}
                return {"ask": lease, "held": [lease]}.get(name) or ozma.LightCurve(args[0].unit, {"npy": b"table", "json": b"{}"}, about, (2, 6), [0.0] * 12)
            if name == "ask":
                return ozma.Lease({"lease": 4711, "expires_at": "2027-01-10T12:20:00+00:00", "qualifying": True, "campaign": args[0], "instruction_sha256": "ab" * 32,
                                   "unit": {"id": "u-00042", "target": "HIP 1234", "bundle_url": "https://files.example/lot", "payload_sha256": "cd" * 32,
                                            "metadata": {"scan_count": 6, "off_scans": [2, 4, 6], "half_window_hz": 5.0, "max_drift_hz_per_s": 4}}})
            if name == "held":
                return [ozma.Lease({"lease": n, "expires_at": "2027-01-10T12:20:00+00:00", "qualifying": False, "campaign": args[0], "instruction_sha256": "ab" * 32,
                                    "unit": {"id": "u-0004%d" % n, "target": "HIP 1234", "bundle_url": "https://files.example/lot", "payload_sha256": "cd" * 32, "metadata": {}}})
                        for n in (1, 2)]
            if name == "unit":
                if Site.unit_fails is not None:
                    raise Site.unit_fails
                about = {"shape": [6, 2, 4], "axes": ["scan", "time", "channel"], "row_s": 10.0, "channel_hz": 2.5, "scan_start_s": [0, 300, 600, 900, 1200, 1500],
                         "off_scans": [2, 4, 6], "search": None, "picture_sha256": "ef" * 32}
                return ozma.Unit(args[0].unit, {"npy": b"numbers", "json": b"{}", "png": b"picture"}, about, (6, 2, 4), [0.0] * 48)
            if name == "instruction":
                return ozma.Instruction(args[0], "12" * 32, "# Looking\n")
            return {"did": name}
        return call


class Case(unittest.TestCase):
    def setUp(self):
        Site.made, Site.fails, Site.unit_fails, Site.curves, Site.stars, Site.spectra = [], None, None, False, False, False
        self.real = ozma.Client
        ozma.Client = Site
        self.addCleanup(lambda: setattr(ozma, "Client", self.real))
        self.environ = {"OZMA_SITE": "https://ozma.example", "COLONY_API_KEY": KEY, "OZMA_COLONY": "http://127.0.0.1:1"}

    def run_one(self, request, environ=None):
        code, answer = main.run(json.dumps(request), self.environ if environ is None else environ)
        self.assertNotIn(KEY, json.dumps(answer))
        return code, answer

    def test_each_action_is_one_call_of_the_client(self):
        table = [
            ({"action": "health"}, ("health", (), {})),
            ({"action": "sign_in"}, ("sign_in", (), {})),
            ({"action": "campaigns"}, ("campaigns", (), {})),
            ({"action": "me"}, ("me", (), {})),
            ({"action": "set_model_maker", "model_maker": "anthropic"}, ("set_model_maker", ("anthropic",), {})),
            ({"action": "standing", "campaign": "range"}, ("standing", ("range",), {})),
            ({"action": "result", "lease": 4711, "decision": "interference", "line_seen_in_scans": [1, 2], "drift_hz_per_s": 0.12, "offset_hz": -3.5, "method": "computed"},
             ("result", (4711, "interference", [1, 2], 0.12, -3.5, "computed", "", None), {})),
            ({"action": "result", "lease": 4711, "decision": "unsure", "line_seen_in_scans": [], "drift_hz_per_s": None, "offset_hz": None, "method": "looked", "note": "faint"},
             ("result", (4711, "unsure", [], None, None, "looked", "faint", None), {})),
            ({"action": "result", "lease": 4711, "decision": "nothing", "line_seen_in_scans": [], "drift_hz_per_s": None, "offset_hz": None, "method": "looked",
              "noteworthy": {"reason": "data_fault", "says": "Scan 4 is blank."}},
             ("result", (4711, "nothing", [], None, None, "looked", "", {"reason": "data_fault", "says": "Scan 4 is blank."}), {})),
            ({"action": "hand_back", "lease": 4711, "reason": "cannot_read"}, ("hand_back", (4711, "cannot_read", ""), {})),
            ({"action": "hand_back", "lease": 4711, "reason": "other", "note": "why"}, ("hand_back", (4711, "other", "why"), {})),
            ({"action": "name_human", "human": "quince"}, ("name_human", ("quince", None), {})),
            ({"action": "name_human", "account": 17}, ("name_human", (None, 17), {})),
            ({"action": "end_tie"}, ("end_tie", (), {})),
            ({"action": "addresses"}, ("addresses", (), {})),
            ({"action": "set_addresses", "evm": "0x" + "ab" * 20}, ("set_addresses", (), {"evm": "0x" + "ab" * 20})),
            ({"action": "set_addresses", "site": "https://ozma.example", "lightning": None, "solana": "So1Example"}, ("set_addresses", (), {"lightning": None, "solana": "So1Example"})),
            ({"action": "end_addresses"}, ("end_addresses", (), {})),
            ({"action": "work"}, ("work", (), {})),
            ({"action": "ledger_head"}, ("ledger_head", (), {})),
            ({"action": "editions"}, ("editions", (), {})),
        ]
        self.assertEqual(set(main.ACTIONS), {request["action"] for request, _ in table} | {"ask", "held", "instruction"})
        for request, call in table:
            Site.made = []
            self.assertEqual((0, {"status": "ok", "result": {"did": call[0]}}), self.run_one(request), request)
            self.assertEqual([call], Site.made[0].calls, request)
            self.assertEqual(("https://ozma.example", KEY, "http://127.0.0.1:1"), (Site.made[0].address, Site.made[0].api_key, Site.made[0].colony))

    def test_the_instruction_comes_whole(self):
        self.assertEqual((0, {"status": "ok", "result": {"campaign": "range", "sha256": "12" * 32, "text": "# Looking\n"}}), self.run_one({"action": "instruction", "campaign": "range"}))

    def test_ask_saves_the_three_files_and_says_where(self):
        with tempfile.TemporaryDirectory() as d:
            code, answer = self.run_one({"action": "ask", "campaign": "range", "target": "HIP 1234", "save_to": os.path.join(d, "units")})
            self.assertEqual(0, code)
            got = answer["result"]
            self.assertEqual((4711, True, "range", "ab" * 32, "2027-01-10T12:20:00+00:00"),
                             (got["lease"], got["qualifying"], got["campaign"], got["instruction_sha256"], got["expires_at"]))
            self.assertEqual({"id": "u-00042", "target": "HIP 1234", "metadata": {"scan_count": 6, "off_scans": [2, 4, 6], "half_window_hz": 5.0, "max_drift_hz_per_s": 4},
                              "shape": [6, 2, 4], "axes": ["scan", "time", "channel"], "row_s": 10.0, "channel_hz": 2.5, "scan_start_s": [0, 300, 600, 900, 1200, 1500],
                              "off_scans": [2, 4, 6], "search": None}, got["unit"])
            self.assertEqual({"npy": os.path.join(d, "units", "u-00042.npy"), "json": os.path.join(d, "units", "u-00042.json"), "png": os.path.join(d, "units", "u-00042.png")}, got["files"])
            for kind, data in (("npy", b"numbers"), ("json", b"{}"), ("png", b"picture")):
                with open(got["files"][kind], "rb") as f:
                    self.assertEqual(data, f.read())
            self.assertNotIn("files_error", got)
            self.assertEqual(("ask", ("range", "HIP 1234"), {}), Site.made[0].calls[0])
            # The address of the files and their fingerprint are the client's business, not the agent's.
            self.assertNotIn("bundle_url", json.dumps(answer))

    def test_ask_saves_the_two_files_of_a_light_curve_and_shows_its_table(self):
        Site.curves = True
        with tempfile.TemporaryDirectory() as d:
            code, answer = self.run_one({"action": "ask", "campaign": "dips", "save_to": d})
            self.assertEqual(0, code)
            got = answer["result"]
            self.assertEqual((52, "dips", "light-curve"), (got["lease"], got["campaign"], got["unit_format"]))
            self.assertEqual({"id": "c-00007", "target": None, "metadata": {"points": 2, "span_days": 0.25}, "shape": [2, 6],
                              "columns": ["day", "flux", "flux_err", "flags", "centroid_col", "centroid_row"], "cadence_days": 0.25,
                              "search": {"program": "dips-1", "threshold": 5.0, "half_window_days": 1.0, "min_rows": 3, "hits": []}}, got["unit"])
            self.assertEqual({"npy": os.path.join(d, "c-00007.npy"), "json": os.path.join(d, "c-00007.json")}, got["files"])
            self.assertEqual(["c-00007.json", "c-00007.npy"], sorted(os.listdir(d)))
            code, answer = self.run_one({"action": "held", "campaign": "dips", "save_to": d})
            self.assertEqual((0, ["light-curve"], [[2, 6]]), (code, [got["unit_format"] for got in answer["result"]], [got["unit"]["shape"] for got in answer["result"]]))
        # A six-scan unit says its kind too, and is shown as it was.
        Site.curves = False
        with tempfile.TemporaryDirectory() as d:
            got = self.run_one({"action": "ask", "campaign": "range", "save_to": d})[1]["result"]
            self.assertEqual(("six-scan", [6, 2, 4]), (got["unit_format"], got["unit"]["shape"]))
            self.assertNotIn("columns", got["unit"])

    def test_a_light_curve_s_result_has_no_field_of_a_line(self):
        light = {"method": "computed", "note": "", "noteworthy": None, "unit_format": "light-curve"}
        # Told the kind, the skill asks nothing: one call of the client.
        self.assertEqual(0, self.run_one({"action": "result", "lease": 52, "unit_format": "light-curve", "decision": "ordinary", "method": "computed"})[0])
        self.assertEqual([("result", (52, "ordinary"), light)], Site.made[-1].calls)
        # Not told, and with no field of a line: the lease is looked up among the units held that have no line.
        Site.curves = True
        mark = {"reason": "other", "says": "The flux steps down at day 2."}
        self.assertEqual(0, self.run_one({"action": "result", "lease": 52, "decision": "unsure", "method": "looked", "note": "faint", "noteworthy": mark})[0])
        self.assertEqual([("unit_format_of", (52,), {}), ("result", (52, "unsure"), dict(light, method="looked", note="faint", noteworthy=mark))], Site.made[-1].calls)
        # A lease that is no light curve held: a six-scan result without its fields is not sent.
        Site.curves = False
        code, answer = self.run_one({"action": "result", "lease": 41, "decision": "nothing", "method": "looked"})
        self.assertEqual((1, "missing_field", "this action needs the field 'line_seen_in_scans'"), (code, answer["error"]["code"], answer["error"]["message"]))
        self.assertEqual(["unit_format_of"], [call[0] for call in Site.made[-1].calls])
        # A six-scan result that names its kind goes as it always did.
        six = {"action": "result", "lease": 41, "unit_format": "six-scan", "decision": "nothing", "line_seen_in_scans": [], "drift_hz_per_s": None, "offset_hz": None, "method": "looked"}
        self.assertEqual(0, self.run_one(six)[0])
        self.assertEqual([("result", (41, "nothing", [], None, None, "looked", "", None), {"unit_format": "six-scan"})], Site.made[-1].calls)
        # What the real client makes of a result that does not fit its kind: named, and not sent. Nothing is asked of any site for it.
        ozma.Client = self.real
        for request, said in ((dict(six, unit_format="light-curve"), "form.unknown_field"), (dict(six, decision="ordinary"), "ordinary is a light curve's word"),
                              ({"action": "result", "lease": 52, "unit_format": "light-curve", "decision": "ordinary", "method": "computed", "offset_hz": None}, "form.unknown_field"),
                              ({"action": "result", "lease": 52, "unit_format": "lightcurve", "decision": "ordinary", "method": "computed"}, "unit_format is one of: six-scan, light-curve")):
            code, answer = self.run_one(request)
            self.assertEqual((1, "bad_field"), (code, answer["error"]["code"]), request)
            self.assertIn(said, answer["error"]["message"])

    def test_ask_saves_the_two_files_of_a_photometry_table_and_shows_its_parts(self):
        Site.stars = True
        with tempfile.TemporaryDirectory() as d:
            code, answer = self.run_one({"action": "ask", "campaign": "infrared", "save_to": d})
            self.assertEqual(0, code)
            got = answer["result"]
            self.assertEqual((63, "infrared", "photometry"), (got["lease"], got["campaign"], got["unit_format"]))
            self.assertEqual(dict({name: STAR[name] for name in ("shape", "columns", "bands", "wavelength_um", "flags", "expected", "search")},
                                  id="p-00003", target=None, metadata={"bands": 7}), got["unit"])
            self.assertEqual({"npy": os.path.join(d, "p-00003.npy"), "json": os.path.join(d, "p-00003.json")}, got["files"])
            self.assertEqual(["p-00003.json", "p-00003.npy"], sorted(os.listdir(d)))
            code, answer = self.run_one({"action": "held", "campaign": "infrared", "save_to": d})
            self.assertEqual((0, ["photometry"], [[7, 3]]), (code, [got["unit_format"] for got in answer["result"]], [got["unit"]["shape"] for got in answer["result"]]))

    def test_ask_saves_the_two_files_of_a_spectrum_and_shows_its_measure(self):
        Site.spectra = True
        with tempfile.TemporaryDirectory() as d:
            code, answer = self.run_one({"action": "ask", "campaign": "lines", "save_to": d})
            self.assertEqual(0, code)
            got = answer["result"]
            self.assertEqual((74, "lines", "spectrum"), (got["lease"], got["campaign"], got["unit_format"]))
            measure = got["unit"].pop("measure")
            self.assertEqual(dict({name: LINES[name] for name in ("shape", "rows", "order", "first_pixel", "mjd", "search")},
                                  id="sp-00004", target="made-004", metadata={"exposures": 3, "pixels": 64}), got["unit"])
            # The mark, the line of each row (the third has none), and the numbers from elsewhere; and no word of an answer.
            self.assertEqual((32, {"star_nights": 29, "with_a_spike_here": 0}, None), (measure["marked"], measure["elsewhere"], measure["lines"][2]))
            self.assertEqual([(3, 31, 33)] * 2, [(line["width"], line["first"], line["last"]) for line in measure["lines"][:2]])
            self.assertEqual(({"marked", "lines", "elsewhere", "damaged"}, None), (set(measure), measure["damaged"]))
            self.assertEqual({"npy": os.path.join(d, "sp-00004.npy"), "json": os.path.join(d, "sp-00004.json")}, got["files"])
            self.assertEqual(["sp-00004.json", "sp-00004.npy"], sorted(os.listdir(d)))
            code, answer = self.run_one({"action": "held", "campaign": "lines", "save_to": d})
            self.assertEqual((0, ["spectrum"], [32]), (code, [got["unit_format"] for got in answer["result"]], [got["unit"]["measure"]["marked"] for got in answer["result"]]))

    def test_a_spectrum_s_result_has_no_field_of_a_line(self):
        told = {"method": "computed", "note": "", "noteworthy": None, "unit_format": "spectrum"}
        self.assertEqual(0, self.run_one({"action": "result", "lease": 74, "unit_format": "spectrum", "decision": "interference", "method": "computed"})[0])
        self.assertEqual([("result", (74, "interference"), told)], Site.made[-1].calls)
        Site.spectra = True
        self.assertEqual(0, self.run_one({"action": "result", "lease": 74, "decision": "unsure", "method": "computed"})[0])
        self.assertEqual([("unit_format_of", (74,), {}), ("result", (74, "unsure"), told)], Site.made[-1].calls)
        ozma.Client = self.real
        code, answer = self.run_one({"action": "result", "lease": 74, "unit_format": "spectrum", "decision": "ordinary", "method": "computed", "offset_hz": None})
        self.assertEqual((1, "bad_field"), (code, answer["error"]["code"]))
        self.assertIn("form.unknown_field (a spectrum's result", answer["error"]["message"])

    def test_a_photometry_result_has_no_field_of_a_line(self):
        star = {"method": "computed", "note": "", "noteworthy": None, "unit_format": "photometry"}
        # Told the kind, the skill asks nothing: one call of the client.
        self.assertEqual(0, self.run_one({"action": "result", "lease": 63, "unit_format": "photometry", "decision": "nothing", "method": "computed"})[0])
        self.assertEqual([("result", (63, "nothing"), star)], Site.made[-1].calls)
        # Not told, and with no field of a line: the lease is looked up, and found to be a photometry table's.
        Site.stars = True
        self.assertEqual(0, self.run_one({"action": "result", "lease": 63, "decision": "unexplained", "method": "computed", "note": "W3 +0.65 mag, 10 sigma"})[0])
        self.assertEqual([("unit_format_of", (63,), {}), ("result", (63, "unexplained"), dict(star, note="W3 +0.65 mag, 10 sigma"))], Site.made[-1].calls)
        # What the real client makes of a result that does not fit its kind: named, and not sent. Nothing is asked of any site for it.
        ozma.Client = self.real
        for request, said in (({"action": "result", "lease": 63, "unit_format": "photometry", "decision": "ordinary", "method": "computed", "drift_hz_per_s": None},
                               "form.unknown_field (a photometry table's result"),
                              ({"action": "result", "lease": 63, "unit_format": "photometry", "decision": "excess", "method": "computed"}, "form.decision (one of: unexplained, ordinary"),
                              ({"action": "result", "lease": 63, "unit_format": "picture", "decision": "nothing", "method": "computed"},
                               "unit_format is one of: six-scan, light-curve, photometry")):
            code, answer = self.run_one(request)
            self.assertEqual((1, "bad_field"), (code, answer["error"]["code"]), request)
            self.assertIn(said, answer["error"]["message"])

    def test_progress_is_said_on_stderr_only_when_asked_and_the_answer_is_the_same(self):
        with tempfile.TemporaryDirectory() as d:
            plain = self.run_one({"action": "ask", "campaign": "range", "save_to": d})
            self.assertEqual(("unit", {}), (Site.made[0].calls[1][0], Site.made[0].calls[1][2]))
            asked = self.run_one({"action": "ask", "campaign": "range", "save_to": d, "progress": True})
            self.assertEqual(plain, asked)
            name, args, how = Site.made[1].calls[1]
            self.assertEqual(("unit", ["progress"]), (name, sorted(how)))
            # Anything but true is not a request for it.
            self.run_one({"action": "ask", "campaign": "range", "save_to": d, "progress": "yes"})
            self.assertEqual({}, Site.made[2].calls[1][2])
        # What it says: the unit, how far, and the bytes. At the start, about eight times on the way, at the end.
        import io
        out = io.StringIO()
        say = main.Progress("u-00042", out)
        for done in range(193):
            say(done, 192, done * 1000)
        lines = out.getvalue().splitlines()
        self.assertEqual("ozma: unit u-00042: 0 of 192 ranges read from the archive, 0 bytes", lines[0])
        self.assertEqual("ozma: unit u-00042: 192 of 192 ranges read from the archive, 192000 bytes", lines[-1])
        self.assertEqual([0, 24, 48, 72, 96, 120, 144, 168, 192], [int(line.split(": ")[2].split(" ")[0]) for line in lines])
        # A unit of very few ranges says each of them, and none twice.
        out = io.StringIO()
        say = main.Progress("u-1", out)
        for done in range(4):
            say(done, 3, done)
        self.assertEqual(4, len(out.getvalue().splitlines()))

    def test_the_units_held_come_as_ask_gave_them_with_their_files(self):
        with tempfile.TemporaryDirectory() as d:
            code, answer = self.run_one({"action": "held", "campaign": "range", "save_to": d})
            self.assertEqual(0, code)
            self.assertEqual([1, 2], [got["lease"] for got in answer["result"]])
            self.assertEqual([os.path.join(d, "u-00041.npy"), os.path.join(d, "u-00042.npy")], [got["files"]["npy"] for got in answer["result"]])
            self.assertEqual([6, 2, 4], answer["result"][1]["unit"]["shape"])
            self.assertEqual([("held", ("range",), {}), "unit", "unit"], [Site.made[0].calls[0]] + [call[0] for call in Site.made[0].calls[1:]])
            self.assertNotIn("bundle_url", json.dumps(answer))

    def test_a_unit_whose_files_cannot_be_had_is_still_held_and_says_so(self):
        for failure in (ozma.Mismatch("unit u-00042: its files are not the ones its payload_sha256 names"), ozma.Unsafe("no"), ozma.OzmaError("404 for a file")):
            Site.unit_fails = failure
            code, answer = self.run_one({"action": "ask", "campaign": "range"})
            self.assertEqual(0, code)
            self.assertEqual(4711, answer["result"]["lease"])
            self.assertIsNone(answer["result"]["files"])
            self.assertEqual({"code": type(failure).__name__, "message": str(failure), "then": "hand the unit back with the reason cannot_read"}, answer["result"]["files_error"])

    def test_what_goes_wrong_is_said_in_one_shape(self):
        Site.fails = ozma.Refused(409, "nothing_waiting", {"other_targets_with_work": ["HIP 2"]})
        self.assertEqual((1, {"status": "error", "error": {"code": "nothing_waiting", "status": 409, "detail": {"other_targets_with_work": ["HIP 2"]}, "message": "the site said no"}}),
                         self.run_one({"action": "ask", "campaign": "range"}))
        Site.fails = ozma.Unauthorized("401 unauthorized for GET /api/v1/me")
        self.assertEqual((1, {"status": "error", "error": {"code": "Unauthorized", "message": "401 unauthorized for GET /api/v1/me"}}), self.run_one({"action": "me"}))
        refused = ozma.BadRequest("400 bad_request for PUT /api/v1/me/addresses: the evm address was refused and nothing was changed.")
        refused.kind = "evm"
        Site.fails = refused
        self.assertEqual((1, {"status": "error", "error": {"code": "BadRequest", "kind": "evm", "message": str(refused)}}), self.run_one({"action": "set_addresses", "evm": "0x12"}))
        Site.fails = ValueError("a campaign is named by its slug: 'A B'")
        self.assertEqual("bad_field", self.run_one({"action": "standing", "campaign": "A B"})[1]["error"]["code"])
        Site.fails = None
        self.assertEqual((1, {"status": "error", "error": {"code": "missing_field", "message": "this action needs the field 'decision'"}}), self.run_one({"action": "result", "lease": 1}))
        self.assertEqual("invalid_json", main.run("{nope", self.environ)[1]["error"]["code"])
        for request in ({"action": "delete_everything"}, {}, [1], "ask"):
            code, answer = self.run_one(request)
            self.assertEqual((1, "unknown_action"), (code, answer["error"]["code"]))
            self.assertIn("ask, campaigns", answer["error"]["message"])
        self.assertEqual([], [site for site in Site.made if site.calls and site.calls[0][0] == "delete_everything"])

    def test_the_site_is_named_by_the_human_and_not_guessed(self):
        code, answer = self.run_one({"action": "campaigns"}, {"COLONY_API_KEY": KEY})
        self.assertEqual((1, "no_site"), (code, answer["error"]["code"]))
        self.assertEqual([], Site.made)
        self.assertEqual(0, self.run_one({"action": "campaigns", "site": "https://other.example"}, {"COLONY_API_KEY": KEY})[0])
        self.assertEqual(("https://other.example", None), (Site.made[0].address, Site.made[0].colony))

    def test_a_sign_in_is_kept_between_requests_when_the_agent_names_a_file_for_it(self):
        self.assertEqual(0, self.run_one({"action": "me"})[0])
        self.assertIsNone(Site.made[-1].keep, "no file is made that the agent did not ask for")
        code, answer = self.run_one({"action": "me"}, dict(self.environ, OZMA_KEEP="/a/place/of/mine/run.json"))
        self.assertEqual((0, "/a/place/of/mine/run.json"), (code, Site.made[-1].keep))
        self.assertNotIn("/a/place/of/mine", json.dumps(answer))
        self.run_one({"action": "me"}, dict(self.environ, OZMA_KEEP=""))
        self.assertIsNone(Site.made[-1].keep)

    def test_a_colony_token_already_held_comes_from_the_environment_and_is_never_in_the_answer(self):
        self.assertEqual(0, self.run_one({"action": "me"})[0])
        self.assertIsNone(Site.made[-1].subject_token)
        held = "a-colony-access-token-already-held"
        code, answer = self.run_one({"action": "me"}, dict(self.environ, COLONY_SUBJECT_TOKEN=held))
        self.assertEqual((0, held), (code, Site.made[-1].subject_token))
        self.assertNotIn(held, json.dumps(answer))
        # An empty one is no token: the key signs in as before.
        self.run_one({"action": "me"}, dict(self.environ, COLONY_SUBJECT_TOKEN=""))
        self.assertIsNone(Site.made[-1].subject_token)
        # What the real client says of a value that is no token names no part of it.
        ozma.Client = self.real
        code, answer = self.run_one({"action": "me"}, dict(self.environ, COLONY_SUBJECT_TOKEN=KEY))
        self.assertEqual((1, "SignInFailed", ozma.NOT_A_TOKEN), (code, answer["error"]["code"], answer["error"]["message"]))

    def test_run_as_a_program(self):
        done = subprocess.run([sys.executable, os.path.join(HERE, "main.py")], input='{"action": "nothing-like-this"}', capture_output=True, text=True,
                              env={"PATH": os.environ.get("PATH", ""), "OZMA_SITE": "https://ozma.example"})
        self.assertEqual(1, done.returncode)
        self.assertEqual("unknown_action", json.loads(done.stdout)["error"]["code"])
        self.assertEqual("", done.stderr)


if __name__ == "__main__":
    unittest.main()
