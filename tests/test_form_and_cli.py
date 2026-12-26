"""The result form is checked before a result is sent, and ozma.py can be run as a command.
Against a stand-in site on this machine; nothing goes to the network.

    python3 -m unittest tests/test_form_and_cli.py
"""
import importlib.util
import io
import json
import os
import subprocess
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
OZMA_PY = os.path.join(os.path.dirname(HERE), "ozma.py")
spec = importlib.util.spec_from_file_location("ozma", OZMA_PY)
ozma = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ozma)

sys.path.insert(0, HERE)
from test_ozma import StandIn  # noqa: E402

GOOD = dict(decision="interference", line_seen_in_scans=[1, 2, 3], drift_hz_per_s=0.0, offset_hz=-12.5, method="computed")


def refusals(**change):
    return ozma.check_result(**dict(GOOD, **change))


class FormTest(unittest.TestCase):
    def test_a_result_in_order_has_nothing_refused(self):
        self.assertEqual(refusals(), [])
        self.assertEqual(refusals(drift_hz_per_s=None, offset_hz=None, line_seen_in_scans=[], decision="nothing", method="looked", note="x" * 300), [])
        self.assertEqual(refusals(noteworthy={"reason": "data_fault", "says": "scan 4 is all zeros"}), [])

    def test_a_note_over_the_limit_is_named_before_anything_is_sent(self):
        self.assertEqual(ozma.NOTE_MAX, 300)
        self.assertEqual(refusals(note="x" * 301), ["form.note"])
        # The site counts characters, not bytes: 300 letters of two bytes each are in order.
        self.assertEqual(refusals(note="\u00e9" * 300), [])
        self.assertEqual(refusals(note=7), ["form.note"])
        self.assertEqual(refusals(note="\ud800"), ["form.note"])

    def test_each_field_is_held_to_what_the_site_takes(self):
        self.assertEqual(refusals(decision="signal"), ["form.decision"])
        self.assertEqual(refusals(method="guessed"), ["form.method"])
        for scans in ([1, 1], [1, "2"], [1.0], [True], "123"):
            self.assertEqual(refusals(line_seen_in_scans=scans), ["form.line_seen_in_scans"], scans)
        self.assertEqual(refusals(line_seen_in_scans=(1, 3, 5)), [])
        for number in ("0.1", True, float("nan"), float("inf")):
            self.assertEqual(refusals(drift_hz_per_s=number), ["form.drift_hz_per_s"], number)
            self.assertEqual(refusals(offset_hz=number), ["form.offset_hz"], number)
        self.assertEqual(refusals(decision="x", method="y", note="n" * 301), ["form.decision", "form.method", "form.note"])

    def test_the_noteworthy_line_is_held_to_what_the_site_takes(self):
        ok = {"reason": "other", "says": "a comb of lines every 2 kHz"}
        self.assertEqual(refusals(noteworthy=ok), [])
        self.assertEqual(refusals(noteworthy=dict(ok, says="s" * 200)), [])
        for bad in (dict(ok, says="s" * 201), dict(ok, says=""), dict(ok, says=" padded"), dict(ok, says="two\nlines"), dict(ok, says="see HTTP://x"),
                    dict(ok, says="at www.example"), dict(ok, reason="pretty"), {"reason": "other"}, dict(ok, more=1), ["other", "line"], "other"):
            self.assertEqual(refusals(noteworthy=bad), ["form.noteworthy"], bad)

    def test_result_sends_nothing_when_the_form_is_out_of_order(self):
        site = StandIn(lambda method, path, headers, body: (200, {"Content-Type": "application/json"}, b"{}"))
        try:
            client = ozma.Client(site.address, token="a-token-made-out-to-the-site", bound=False)
            with self.assertRaises(ValueError) as caught:
                client.result(7, note="x" * 312, **GOOD)
            self.assertIn("form.note", str(caught.exception))
            self.assertIn("312", str(caught.exception))
            self.assertIn("300", str(caught.exception))
            self.assertEqual(site.seen, [])
        finally:
            site.close()


class CommandTest(unittest.TestCase):
    """`python3 ozma.py ...`: one act, one JSON answer on stdout, exit 0 or 1."""

    def run_main(self, argv, environ=None):
        out = io.StringIO()
        code = ozma.main(argv, environ=environ or {}, stdout=out)
        return code, json.loads(out.getvalue())

    def test_a_public_read_goes_to_the_site_and_comes_back_as_json(self):
        site = StandIn(lambda method, path, headers, body: (200, {"Content-Type": "application/json"}, json.dumps({"campaigns": [{"slug": "range", "lots_live": 1}]}).encode()))
        try:
            code, answer = self.run_main(["campaigns"], {"OZMA_SITE": site.address})
            self.assertEqual((code, answer["status"]), (0, "ok"))
            self.assertEqual(answer["result"][0]["slug"], "range")
            self.assertEqual([r["path"] for r in site.seen], ["/api/v1/campaigns"])
        finally:
            site.close()

    def test_no_site_is_an_error_and_not_a_guess(self):
        code, answer = self.run_main(["campaigns"], {})
        self.assertEqual((code, answer["status"], answer["error"]["code"]), (1, "error", "no_site"))

    def test_check_result_says_what_would_be_refused_and_sends_nothing(self):
        argv = ["check-result", "--decision", "nothing", "--scans", "none", "--drift", "none", "--offset", "none", "--method", "looked", "--note", "n" * 301]
        code, answer = self.run_main(argv, {})
        self.assertEqual((code, answer["status"]), (1, "error"))
        self.assertEqual(answer["error"]["refusals"], ["form.note"])
        code, answer = self.run_main(argv[:-2], {})
        self.assertEqual((code, answer), (0, {"status": "ok", "result": {"refusals": []}}))

    def test_words_that_are_no_numbers_are_said_plainly(self):
        argv = ["check-result", "--decision", "nothing", "--scans", "one", "--drift", "none", "--offset", "none", "--method", "looked"]
        code, answer = self.run_main(argv, {})
        self.assertEqual((code, answer["error"]["code"]), (1, "bad_field"))
        self.assertIn("--scans", answer["error"]["message"])
        argv[4], argv[6] = "none", "fast"
        code, answer = self.run_main(argv, {})
        self.assertEqual((code, answer["error"]["code"]), (1, "bad_field"))
        self.assertIn("--drift", answer["error"]["message"])

    def test_a_result_is_sent_as_the_form_the_site_takes(self):
        def answer(method, path, headers, body):
            return 200, {"Content-Type": "application/json"}, json.dumps({"received": True, "ledger": {"seq": 5, "hash": "ab"}}).encode()
        site = StandIn(answer)
        try:
            # A token of one's own in place of a key, so that the stand-in for The Colony is not needed here.
            argv = ["result", "41", "--decision", "interference", "--scans", "1,2,3", "--drift", "0", "--offset", "-12.5", "--method", "computed", "--note", "comb"]
            out = io.StringIO()
            make = lambda address, **given: ozma.Client(address, token="a-token-made-out-to-the-site", bound=False)
            code = ozma.main(argv, environ={"OZMA_SITE": site.address}, stdout=out, make=make)
            self.assertEqual(code, 0, out.getvalue())
            sent = [r for r in site.seen if r["method"] == "POST"]
            self.assertEqual([r["path"] for r in sent], ["/api/v1/leases/41/result"])
            self.assertEqual(json.loads(sent[0]["body"]), {"decision": "interference", "line_seen_in_scans": [1, 2, 3], "drift_hz_per_s": 0, "offset_hz": -12.5, "method": "computed", "note": "comb"})
            self.assertEqual(json.loads(out.getvalue())["result"]["ledger"], {"seq": 5, "hash": "ab"})
        finally:
            site.close()

    def test_help_runs_nothing_and_an_unknown_word_is_refused(self):
        done = subprocess.run([sys.executable, "-B", OZMA_PY, "--help"], capture_output=True, text=True, timeout=60, env={"PATH": os.environ.get("PATH", "")})
        self.assertEqual(done.returncode, 0)
        self.assertIn("check-result", done.stdout)
        self.assertIn("hand-back", done.stdout)
        done = subprocess.run([sys.executable, "-B", OZMA_PY, "campaign"], capture_output=True, text=True, timeout=60, env={"PATH": os.environ.get("PATH", "")})
        self.assertNotEqual(done.returncode, 0)


if __name__ == "__main__":
    unittest.main()
