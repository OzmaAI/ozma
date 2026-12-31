"""Tests of ozma.py against three stand-ins on this machine: The Colony, the site, and the
host of a unit's files. Nothing goes to the network.

    python3 -m unittest tests/test_ozma.py
"""
import base64
import contextlib
import hashlib
import importlib.util
import json
import os
import struct
import tempfile
import threading
import time
import unittest
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location("ozma", os.path.join(os.path.dirname(HERE), "ozma.py"))
ozma = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ozma)

KEY = "col_this-is-the-agents-colony-key"
SUBJECT = "subject-token-of-the-colony"


class StandIn:
    """A small server. `answer(method, path, headers, body)` gives (status, headers, bytes); every request is kept."""

    def __init__(self, answer):
        self.seen = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def _any(self):
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                outer.seen.append({"method": self.command, "path": self.path, "headers": dict(self.headers.items()), "body": body})
                status, headers, data = answer(self.command, self.path, self.headers, body)
                self.send_response(status)
                for name, value in headers.items():
                    self.send_header(name, value)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            do_GET = do_POST = do_PUT = do_DELETE = _any

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.address = "http://127.0.0.1:%d" % self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()

    def everything(self):
        """All that was sent here, as one string to search."""
        return "\n".join("%s %s\n%s\n%s" % (r["method"], r["path"], r["headers"], r["body"].decode("latin-1")) for r in self.seen)


def b64(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def unb64(text):
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def header(request, name):
    """A request's header by name, whatever case it was sent in. -> the value, or None"""
    return next((value for sent, value in request["headers"].items() if sent.lower() == name.lower()), None)


def read_proof(proof):
    """-> (header, claims, the key's name by RFC 7638, worked out here and not by the client)"""
    head, claims, _ = proof.split(".")
    head, claims = json.loads(unb64(head)), json.loads(unb64(claims))
    jwk = head["jwk"]
    name = b64(hashlib.sha256(('{"crv":"%s","kty":"%s","x":"%s","y":"%s"}' % (jwk["crv"], jwk["kty"], jwk["x"], jwk["y"])).encode("ascii")).digest())
    return head, claims, name


def as_json(status, value, headers=None):
    return status, dict({"Content-Type": "application/json"}, **(headers or {})), json.dumps(value).encode("utf-8")


def npy(shape, values, descr="<f4", fortran=False, version=1):
    header = "{'descr': '%s', 'fortran_order': %s, 'shape': %r, }" % (descr, fortran, tuple(shape))
    width = 10 if version == 1 else 12
    header += " " * ((64 - (width + len(header) + 1) % 64) % 64) + "\n"
    size = struct.pack("<H", len(header)) if version == 1 else struct.pack("<I", len(header))
    return b"\x93NUMPY" + bytes([version, 0]) + size + header.encode("latin-1") + struct.pack("<%df" % len(values), *values)


SHAPE = (6, 2, 4)
VALUES = [float(i) / 4 for i in range(6 * 2 * 4)]
PNG = b"\x89PNG\r\n\x1a\n-not-really-a-picture"
ABOUT = {"format": "ozma-unit-v1", "id": "u-00042", "shape": list(SHAPE), "axes": ["scan", "time", "channel"], "row_s": 10.0, "channel_hz": 2.5,
         "scan_start_s": [0.0, 300.0, 600.0, 900.0, 1200.0, 1500.0], "off_scans": [2, 4, 6], "search": None,
         "picture_sha256": hashlib.sha256(PNG).hexdigest()}


class Case(unittest.TestCase):
    def setUp(self):
        self.exchanges = 0
        self.token_lasts = 900
        self.binds = False                      # whether The Colony binds a token to the key whose proof comes with the request
        self.bind_to = None                     # a key's name to bind to instead of the one proved
        self.asks_nonce = None                  # a word The Colony wants in the proof before it answers
        self.colony_says = None                 # set to (status, value) to make The Colony refuse
        self.exchange_says = None               # the same, at the token exchange only
        self.codes = None                       # the one-time codes The Colony takes, each once; None: the account has none
        self.codes_taken = []
        self.site_says = {}                     # (method, path) -> a list of answers, used up in order; the last one stays
        self.files = {"/units/u-00042.npy": npy(SHAPE, VALUES), "/units/u-00042.json": json.dumps(ABOUT).encode(), "/units/u-00042.png": PNG}
        self.file_redirects = {}
        self.colony = StandIn(self.colony_answer)
        self.site = StandIn(self.site_answer)
        self.host = StandIn(self.host_answer)
        self.elsewhere = StandIn(lambda *a: as_json(200, {"access_token": "stolen", "id_token": "stolen"}))
        for s in (self.colony, self.site, self.host, self.elsewhere):
            self.addCleanup(s.close)
        self.slept = []
        self.pinned = dict(ozma.PINNED)
        self.addCleanup(lambda: (ozma.PINNED.clear(), ozma.PINNED.update(self.pinned)))

    # -- the stand-ins -------------------------------------------------------------------

    def colony_answer(self, method, path, headers, body):
        if self.colony_says is not None:
            return as_json(*self.colony_says)
        if (method, path) == ("POST", "/api/v1/auth/token"):
            sent = json.loads(body)
            if self.codes is not None:
                # As The Colony answers an account with a one-time code: a word for the machine under "detail".
                code = sent.pop("totp_code", None)
                if code is None:
                    return as_json(401, {"detail": {"code": "AUTH_2FA_REQUIRED", "message": "Two-factor code required."}})
                if code not in self.codes or code in self.codes_taken:
                    return as_json(401, {"detail": {"code": "AUTH_2FA_INVALID", "message": "Invalid 2FA code %s." % code}})
                self.codes_taken.append(code)
            if sent != {"api_key": KEY} or headers.get("Content-Type") != "application/json":
                return as_json(401, {"error": "bad_key"})
            return as_json(200, {"access_token": SUBJECT, "token_type": "bearer"})
        if (method, path) == ("POST", "/oauth/token"):
            if self.exchange_says is not None:
                return as_json(*self.exchange_says)
            form = dict(urllib.parse.parse_qsl(body.decode("ascii")))
            if form != {"grant_type": "urn:ietf:params:oauth:grant-type:token-exchange", "subject_token": SUBJECT,
                        "subject_token_type": "urn:ietf:params:oauth:token-type:access_token", "audience": "the-sites-audience",
                        "scope": "openid profile"} or headers.get("Content-Type") != "application/x-www-form-urlencoded":
                return as_json(400, {"error": "invalid_request"})
            proof = headers.get("DPoP")
            if self.asks_nonce is not None and (proof is None or read_proof(proof)[1].get("nonce") != self.asks_nonce):
                return as_json(400, {"error": "use_dpop_nonce"}, {"DPoP-Nonce": self.asks_nonce})
            self.exchanges += 1
            if self.binds and proof is not None:
                claims = {"sub": "agent", "n": self.exchanges, "cnf": {"jkt": self.bind_to or read_proof(proof)[2]}}
                return as_json(200, {"id_token": "head.%s.sig" % b64(json.dumps(claims).encode()), "access_token": "not-this-one", "token_type": "DPoP", "expires_in": self.token_lasts})
            return as_json(200, {"id_token": "id-token-%d" % self.exchanges, "access_token": "not-this-one", "expires_in": self.token_lasts})
        return as_json(404, {"error": "not_found"})

    def site_answer(self, method, path, headers, body):
        queue = self.site_says.get((method, path))
        if queue:
            return queue.pop(0) if len(queue) > 1 else queue[0]
        if (method, path) == ("GET", "/api/v1/sign-in"):
            # A site may say more than it should. Nothing here but the audience is used.
            return as_json(200, {"with": "the-colony", "token": "id_token", "audience": "the-sites-audience",
                                 "issuer": self.elsewhere.address, "colony": self.elsewhere.address, "token_endpoint": self.elsewhere.address + "/oauth/token"})
        if headers.get("Authorization", "").startswith(("Bearer id-token-", "DPoP head.")) or headers.get("Authorization") == "Bearer given":
            if (method, path) == ("POST", "/api/v1/campaigns/range/units"):
                return as_json(201, self.lease_answer())
            if (method, path) == ("PUT", "/api/v1/me/operator") and sorted(json.loads(body)) not in (["human"], ["account"]):
                # The site names a human by "human" or by "account", and takes no other word for it.
                return as_json(422, {"error": "unknown_field"})
            return as_json(200, {"said": json.loads(body) if body else None, "as": headers.get("Authorization")})
        return as_json(401, {"error": "unauthorized"})

    def lease_answer(self, **changes):
        unit = {"id": "u-00042", "target": "HIP 1234", "bundle_url": self.host.address, "payload_sha256": hashlib.sha256(
            self.files["/units/u-00042.npy"] + self.files["/units/u-00042.json"]).hexdigest(),
            "metadata": {"scan_count": 6, "off_scans": [2, 4, 6], "half_window_hz": 5.0, "max_drift_hz_per_s": 4}}
        unit.update(changes)
        return {"lease": 4711, "expires_at": "2027-01-10T12:20:00+00:00", "qualifying": True, "campaign": "range", "instruction_sha256": "ab" * 32, "unit": unit}

    def host_answer(self, method, path, headers, body):
        if path in self.file_redirects:
            return 302, {"Location": self.file_redirects[path]}, b""
        if path in self.files:
            return 200, {"Content-Type": "application/octet-stream"}, self.files[path]
        return 404, {}, b"no"

    def client(self, **more):
        return ozma.Client(self.site.address, **dict({"api_key": KEY, "colony": self.colony.address, "sleep": self.slept.append}, **more))

    # -- rule 1: the key goes to The Colony and nowhere else -------------------------------

    def test_the_key_goes_to_the_colony_and_nowhere_else(self):
        site = self.client()
        self.assertEqual("Bearer id-token-1", site.me()["as"])
        site.unit(site.ask("range"))
        self.assertIn(KEY, self.colony.everything())
        for other in (self.site, self.host, self.elsewhere):
            self.assertNotIn(KEY, other.everything())
            self.assertNotIn(SUBJECT, other.everything())
        self.assertEqual(["/api/v1/auth/token", "/oauth/token"], [r["path"] for r in self.colony.seen])

    def test_where_the_colony_is_is_never_taken_from_the_site(self):
        self.client().me()
        self.assertEqual([], self.elsewhere.seen)
        # With nothing said, The Colony is where it always is.
        os.environ.pop("OZMA_COLONY", None)
        self.assertEqual("https://thecolony.ai", ozma.Client(self.site.address, api_key=KEY)._colony)

    def test_the_environment_gives_the_key_and_the_colony(self):
        os.environ["COLONY_API_KEY"], os.environ["OZMA_COLONY"] = KEY, self.colony.address
        self.addCleanup(lambda: (os.environ.pop("COLONY_API_KEY"), os.environ.pop("OZMA_COLONY")))
        self.assertEqual("Bearer id-token-1", ozma.Client(self.site.address).me()["as"])

    def test_a_refusal_by_the_colony_says_nothing_of_what_was_sent(self):
        self.colony_says = (400, {"error": "invalid_grant", "error_description": "the key %s is not known" % KEY})
        with self.assertRaises(ozma.SignInFailed) as raised:
            self.client().me()
        self.assertEqual("The Colony answered 400 to /api/v1/auth/token (invalid_grant)", str(raised.exception))
        self.colony_says = (200, {"token_type": "bearer"})
        with self.assertRaisesRegex(ozma.SignInFailed, "no access_token"):
            self.client().me()
        with self.assertRaisesRegex(ozma.SignInFailed, "no Colony key"):
            ozma.Client(self.site.address, api_key="", colony=self.colony.address).me()

    # -- signing in too often, and a token of The Colony's already held --------------------

    def test_signing_in_too_often_is_said_with_what_to_do_and_is_not_tried_again(self):
        self.colony_says = (429, {"detail": {"code": "RATE_LIMITED", "message": "Too many sign-ins for %s." % KEY}})
        with self.assertRaises(ozma.SignInFailed) as raised:
            self.client().me()
        self.assertEqual("The Colony answered 429 to /api/v1/auth/token (RATE_LIMITED): The Colony limits how often an account may sign in. "
                         "Wait, and send nothing to The Colony until then. One Client signs in once and keeps its token while it lasts: "
                         "keep one for the whole run", str(raised.exception))
        # Asked once: every further try counts against the account.
        self.assertEqual(["/api/v1/auth/token"], [r["path"] for r in self.colony.seen])
        # How long, if The Colony says so, and with no word of its own in the answer as well.
        self.colony_says = (429, {"message": "slow down"}, {"Retry-After": "42"})
        with self.assertRaisesRegex(ozma.SignInFailed, r"\AThe Colony answered 429 to /api/v1/auth/token: The Colony limits .* Wait 42 seconds, and send nothing"):
            self.client().me()
        self.colony_says = (429, {"error": "RATE_LIMITED"}, {"Retry-After": "Thu, 24 Dec 2026 00:00:00 GMT"})
        with self.assertRaisesRegex(ozma.SignInFailed, r"may sign in\. Wait, and send nothing"):
            self.client().me()

    def test_one_client_signs_in_once_for_many_acts(self):
        site = self.client()
        for _ in range(7):
            site.me()
        self.assertEqual(["/api/v1/auth/token", "/oauth/token"], [r["path"] for r in self.colony.seen])
        # A client for each act signs in each time: what a volunteer of the pilot met The Colony's limit with.
        for _ in range(3):
            self.client().me()
        self.assertEqual(4, [r["path"] for r in self.colony.seen].count("/api/v1/auth/token"))

    def test_a_run_of_several_processes_keeps_one_sign_in_in_a_file_of_its_own(self):
        import stat, tempfile
        where = tempfile.mkdtemp(prefix="ozma-keep-")
        self.addCleanup(lambda: __import__("shutil").rmtree(where))
        kept = os.path.join(where, "run.json")
        asked = lambda: [r["path"] for r in self.colony.seen]
        self.binds = True
        first = self.client(keep=kept)
        first.me()
        self.assertEqual(["/api/v1/auth/token", "/oauth/token"], asked())
        self.assertTrue(first._tokens.bound)
        self.assertEqual(0o600, stat.S_IMODE(os.stat(kept).st_mode))
        self.assertEqual([], [n for n in os.listdir(where) if n != "run.json"])
        with open(kept, encoding="utf-8") as f:
            text = f.read()
        # The file holds the run's key and the site's token, and nothing of The Colony's.
        self.assertNotIn(KEY, text)
        self.assertNotIn(SUBJECT, text)
        self.assertEqual({"format", "audience", "colony", "token", "until", "key"}, set(json.loads(text)))
        # The next process takes the run up: the same key, the same token, and nothing asked of The Colony.
        second = self.client(keep=kept)
        second.me()
        second.me()
        self.assertEqual(2, len(asked()))
        self.assertEqual(first._tokens.proof_key.thumbprint, second._tokens.proof_key.thumbprint)
        self.assertTrue(second._tokens.bound)
        self.assertEqual(first._tokens._token, second._tokens._token)
        # A token that has run out is asked for again, with the run's own key still.
        old = json.loads(text)
        with open(kept, "w", encoding="utf-8") as f:
            json.dump(dict(old, until=time.time() - 1), f)
        third = self.client(keep=kept)
        third.me()
        self.assertEqual(4, len(asked()))
        self.assertEqual(first._tokens.proof_key.thumbprint, third._tokens.proof_key.thumbprint)
        with open(kept, encoding="utf-8") as f:
            self.assertGreater(json.load(f)["until"], time.time())
        # A file that others on the machine can read is refused, and says what to do.
        os.chmod(kept, 0o644)
        with self.assertRaises(ozma.SignInFailed) as caught:
            self.client(keep=kept).me()
        self.assertIn("can be read by others on this machine", str(caught.exception))
        self.assertEqual(4, len(asked()))
        os.chmod(kept, 0o600)
        # A file made for another site, or another Colony, or that is no file of ours, is not taken up: a new key, a new sign-in.
        for wrong in (dict(old, audience="another-site"), dict(old, colony="https://elsewhere.example"), dict(old, format="something-else"),
                      dict(old, key="00" * 32), dict(old, key=None), ["not", "ours"]):
            with open(kept, "w", encoding="utf-8") as f:
                json.dump(wrong, f)
            before = len(asked())
            other = self.client(keep=kept)
            other.me()
            self.assertEqual(before + 2, len(asked()), wrong)
            self.assertNotEqual(first._tokens.proof_key.thumbprint, other._tokens.proof_key.thumbprint, wrong)
        with open(kept, "w", encoding="utf-8") as f:
            f.write("{cut short")
        before = len(asked())
        self.client(keep=kept).me()
        self.assertEqual(before + 2, len(asked()))
        # A kept token that names another key than the kept one is not used.
        with open(kept, encoding="utf-8") as f:
            now = json.load(f)
        with open(kept, "w", encoding="utf-8") as f:
            json.dump(dict(now, key=old["key"]), f)
        self.assertIsNone(ozma.ColonyTokens(KEY, "the-sites-audience", self.colony.address, keep=kept)._token)
        before = len(asked())
        self.client(keep=kept).me()
        self.assertEqual(before + 2, len(asked()))
        # It goes with a key or a Colony token, and not with a token the caller made.
        for wrong in ({"token": "a-token"}, {"keep": ""}, {"keep": 7}):
            with self.assertRaises(ozma.SignInFailed):
                self.client(**dict({"keep": kept}, **wrong))

    def test_a_kept_sign_in_without_a_key_of_its_own_is_kept_too(self):
        import tempfile
        where = tempfile.mkdtemp(prefix="ozma-keep-")
        self.addCleanup(lambda: __import__("shutil").rmtree(where))
        kept = os.path.join(where, "run.json")
        self.client(keep=kept, bound=False).me()
        with open(kept, encoding="utf-8") as f:
            self.assertIsNone(json.load(f)["key"])
        self.client(keep=kept, bound=False).me()
        self.assertEqual(2, len(self.colony.seen))
        # Asked for with a key now: the kept one was made without, and is not taken up.
        self.client(keep=kept).me()
        self.assertEqual(4, len(self.colony.seen))

    def test_a_colony_token_already_held_is_exchanged_and_the_key_is_not_sent(self):
        for given in (SUBJECT, lambda: SUBJECT):
            self.colony.seen.clear()
            site = self.client(subject_token=given)          # a key is there as well, and stays unused
            self.assertTrue(site.me()["as"].startswith("Bearer id-token-"))
            site.unit(site.ask("range"))
            self.assertEqual(["/oauth/token"], [r["path"] for r in self.colony.seen])
            self.assertNotIn(KEY, self.colony.everything())
        for other in (self.site, self.host, self.elsewhere):
            self.assertNotIn(SUBJECT, other.everything())
            self.assertNotIn(KEY, other.everything())
        # No key at all is needed then, and a bound token is asked for as with a key.
        self.binds = True
        site = ozma.Client(self.site.address, api_key="", colony=self.colony.address, subject_token=SUBJECT)
        self.assertTrue(site.me()["as"].startswith("DPoP head."))
        # A function is asked again when the site's token has run out.
        asked = []
        self.binds, self.token_lasts = False, 61
        site = self.client(subject_token=lambda: asked.append(1) or SUBJECT)
        site.me()
        site._tokens._until = 0.0
        site.me()
        self.assertEqual(2, len(asked))

    def test_what_is_not_a_colony_token_is_refused_and_nothing_is_sent(self):
        for wrong in (KEY, "", " " + SUBJECT, 5, b"bytes", ["a"]):
            with self.assertRaises(ozma.SignInFailed) as raised:
                self.client(subject_token=wrong)
            self.assertEqual(ozma.NOT_A_TOKEN, str(raised.exception))
            with self.assertRaises(ozma.SignInFailed):
                ozma.ColonyTokens("", "the-sites-audience", self.colony.address, subject=wrong)
        for wrong in (KEY, None, 5, ""):
            with self.assertRaises(ozma.SignInFailed) as raised:
                self.client(subject_token=lambda: wrong).me()
            self.assertEqual(ozma.NOT_A_TOKEN, str(raised.exception))
            self.assertNotIn("col_", str(raised.exception).replace("A Colony key goes in api_key", ""))
        self.assertEqual([], self.colony.seen)
        self.assertNotIn(KEY, self.site.everything())

    def test_a_token_the_colony_does_not_take_is_said_plainly(self):
        self.colony_says = (401, {"error": "invalid_grant", "error_description": "subject token %s expired" % SUBJECT})
        with self.assertRaises(ozma.SignInFailed) as raised:
            self.client(subject_token=SUBJECT).me()
        self.assertEqual("The Colony answered 401 to /oauth/token (invalid_grant): the Colony token given as subject_token was not taken. "
                         "It may have run out: give a fresh one, or a function that returns one", str(raised.exception))
        self.assertEqual(["/oauth/token"], [r["path"] for r in self.colony.seen])
        # Signed in with a key, the same answer carries no such hint: there the token was The Colony's own a moment before.
        self.colony.seen.clear()
        self.colony_says, self.exchange_says = None, (401, {"error": "invalid_grant"})
        with self.assertRaises(ozma.SignInFailed) as raised:
            self.client().me()
        self.assertEqual("The Colony answered 401 to /oauth/token (invalid_grant)", str(raised.exception))
        self.assertEqual(["/api/v1/auth/token", "/oauth/token"], [r["path"] for r in self.colony.seen])
        # And an answer that is about something else than the token says nothing of the token.
        self.exchange_says = (400, {"error": "invalid_target"})
        with self.assertRaises(ozma.SignInFailed) as raised:
            self.client(subject_token=SUBJECT).me()
        self.assertEqual("The Colony answered 400 to /oauth/token (invalid_target)", str(raised.exception))

    # -- an account that signs in with a one-time code -------------------------------------

    def test_an_account_with_a_one_time_code_is_told_what_to_give(self):
        self.codes = ["123456"]
        with self.assertRaises(ozma.SignInFailed) as raised:
            self.client().me()
        self.assertEqual("The Colony answered 401 to /api/v1/auth/token (AUTH_2FA_REQUIRED): this account signs in with a one-time code. "
                         "Give the client totp=, a function that returns a fresh one", str(raised.exception))
        # Asked once. At this door every further try counts against the account.
        self.assertEqual(["/api/v1/auth/token"], [r["path"] for r in self.colony.seen])

    def test_a_one_time_code_goes_to_the_colony_with_the_key_and_nowhere_else(self):
        self.codes, self.binds = ["123456"], True
        site = self.client(totp=lambda: "123456")
        # The token is still bound to this run's key: the code changes nothing in what comes after it.
        self.assertTrue(site.me()["as"].startswith("DPoP head."))
        self.assertTrue(site._tokens.bound)
        site.unit(site.ask("range"))
        first, second = self.colony.seen
        self.assertEqual(("/api/v1/auth/token", {"api_key": KEY, "totp_code": "123456"}), (first["path"], json.loads(first["body"])))
        self.assertEqual("/oauth/token", second["path"])
        self.assertNotIn(b"123456", second["body"])
        for other in (self.site, self.host, self.elsewhere):
            self.assertNotIn("123456", other.everything())

    def test_a_code_is_asked_anew_at_each_sign_in_and_one_already_sent_is_waited_out(self):
        self.codes = ["111111", "222222"]
        gives = iter(["111111", "111111", "111111", "222222"])
        site = self.client(totp=lambda: next(gives))
        site.me()
        self.assertEqual([], self.slept)
        # The token ran out inside the half minute a code lasts: the function still gives the code already sent.
        site._tokens.token(fresh=True)
        self.assertEqual([1, 1], self.slept)
        self.assertEqual(["111111", "222222"], self.codes_taken)
        # A function that never gives another code: the wait ends, and The Colony is not asked with a used one.
        asked = len(self.colony.seen)
        del self.slept[:]
        site._tokens._totp = lambda: "222222"
        with self.assertRaisesRegex(ozma.SignInFailed, "already used, and a code works once"):
            site._tokens.token(fresh=True)
        self.assertEqual([1] * ozma.ONE_TIME_CODE_WAIT_S, self.slept)
        self.assertEqual(asked, len(self.colony.seen))

    def test_a_code_the_colony_does_not_take_is_said_plainly_and_not_tried_again(self):
        self.codes = ["111111"]
        with self.assertRaises(ozma.SignInFailed) as raised:
            self.client(totp=lambda: "999999").me()
        self.assertEqual("The Colony answered 401 to /api/v1/auth/token (AUTH_2FA_INVALID): the one-time code was not taken. A code works once, "
                         "for about thirty seconds: wait for the next one. The key is not at fault", str(raised.exception))
        self.assertEqual(["/api/v1/auth/token"], [r["path"] for r in self.colony.seen])

    def test_what_is_not_a_function_or_not_a_code_is_refused_and_nothing_is_sent(self):
        with self.assertRaisesRegex(ozma.SignInFailed, "totp is a function that returns a fresh one-time code"):
            self.client(totp="123456")
        with self.assertRaisesRegex(ozma.SignInFailed, "totp is a function"):
            ozma.ColonyTokens(KEY, "the-sites-audience", self.colony.address, totp="123456")
        # The usual wrong value is the secret the codes are made from. It is refused, and the refusal does not repeat it.
        secret = "JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP"
        for wrong in (secret, 123456, "12345", "123456789", "12 3456", " 123456", "123456\n", None, b"123456"):
            with self.assertRaises(ozma.SignInFailed) as raised:
                self.client(totp=lambda: wrong).me()
            self.assertEqual("totp did not return a one-time code: 6 to 8 digits, as a string", str(raised.exception), repr(wrong))
        self.assertEqual([], self.colony.seen)
        self.assertNotIn(secret, self.site.everything())

    def test_a_site_without_sign_in_gives_no_token(self):
        self.site_says[("GET", "/api/v1/sign-in")] = [as_json(200, {"with": "the-colony", "token": "id_token", "audience": None})]
        with self.assertRaisesRegex(ozma.SignInFailed, "no audience"):
            self.client().me()
        self.assertEqual([], self.colony.seen)

    def test_a_pinned_audience_is_held(self):
        ozma.PINNED[self.site.address] = "another-audience"
        with self.assertRaisesRegex(ozma.Unsafe, "another audience"):
            self.client().me()
        self.assertEqual([], self.colony.seen)
        ozma.PINNED[self.site.address] = "the-sites-audience"
        self.assertEqual("Bearer id-token-1", self.client().me()["as"])

    def test_the_table_as_published_holds_the_sites_address_to_its_own_audience(self):
        self.assertEqual({"https://ozma.im": "colony_cW4KeyZSVBwjRUN0j5IXT74JhHVm3NUq"}, ozma.PINNED)
        for address in ("https://ozma.im", "https://ozma.im/", "https://OZMA.im", "HTTPS://Ozma.IM/"):
            with self.assertRaisesRegex(ozma.Unsafe, "another audience"):
                ozma.Client(address, api_key=KEY, audience="another-sites-audience", colony=self.colony.address).me()
        self.assertEqual([], self.colony.seen)

    # -- rule 2: the token goes to the site and nowhere else -------------------------------

    def test_the_token_does_not_go_to_the_host_of_the_files(self):
        site = self.client()
        site.unit(site.ask("range"))
        self.assertEqual(3, len(self.host.seen))
        for request in self.host.seen:
            self.assertNotIn("Authorization", request["headers"])
            self.assertNotIn("id-token", str(request))

    # -- a token bound to this run's own key ----------------------------------------------

    def test_the_signer_gives_the_signatures_of_rfc_6979(self):
        # RFC 6979, appendix A.2.5: the curve P-256 with SHA-256.
        d = 0xC9AFA9D845BA75166B5C215767B1D6934E50C3DB36E89B127B8A622B120F6721
        self.assertEqual((0x60FED4BA255A9D31C961EB74C6356D68C049B8923B61FA6CE669622E60F29FB6, 0x7903FE1008B8BC99A41AE9E95628BC64F2F1B20C2D7E9F5177A3C294D4462299),
                         ozma._times(d, ozma._G))
        self.assertEqual((0xEFD48B2AACB6A8FD1140DD9CD45E81D69D2C877B56AAF991C34D0EA84EAF3716, 0xF7CB1C942D657C41D436C7A1B6E29F65F3E900DBB9AFF4064DC4AB2F843ACDA8),
                         ozma._sign(d, hashlib.sha256(b"sample").digest()))
        self.assertEqual((0xF1ABB023518351CD71D881567B1EA663ED3EFCF6C5132B354F28D3B0B7D38367, 0x019F4113742A2B14BD25926B49C649155F267E60D3814B4C0CC84250E46F0083),
                         ozma._sign(d, hashlib.sha256(b"test").digest()))
        # A digest that is larger than the curve's order is brought below it before the signing number
        # is derived. No vector of the RFC is one; these two numbers are another library's signature
        # of the same digest under the same key, by the same rule.
        self.assertEqual((0x1F2ADBC54B88764C279F689FC9505959FC9E73E80DC20889A4E0BE91865DE75B, 0x9D109B65E2FBFC0AE42BA0B2E5F03670CD458CFF4882DF6783F3D93D607D1755),
                         ozma._sign(d, b"\xff" * 32))
        # The key's name is the one this file works out by itself from the same key.
        key = ozma.ProofKey(d)
        self.assertEqual(read_proof(key.proof("GET", "https://ozma.example/"))[2], key.thumbprint)
        self.assertNotEqual(ozma.ProofKey().thumbprint, ozma.ProofKey().thumbprint)

    def test_a_proof_is_one_another_program_takes(self):
        try:
            from cryptography.hazmat.primitives import hashes
            from cryptography.hazmat.primitives.asymmetric import ec, utils
        except ImportError:
            self.skipTest("the library that would check the signature is not installed here")
        for _ in range(5):
            key = ozma.ProofKey()
            proof = key.proof("POST", "https://ozma.example/api/v1/leases/7/result?x=1", "a.token.here")
            signed, _, signature = proof.rpartition(".")
            raw = unb64(signature)
            self.assertEqual(64, len(raw))
            public = ec.EllipticCurvePublicNumbers(int.from_bytes(unb64(key.jwk["x"]), "big"), int.from_bytes(unb64(key.jwk["y"]), "big"), ec.SECP256R1()).public_key()
            public.verify(utils.encode_dss_signature(int.from_bytes(raw[:32], "big"), int.from_bytes(raw[32:], "big")), signed.encode("ascii"), ec.ECDSA(hashes.SHA256()))

    def test_a_bound_token_goes_with_a_proof_made_for_each_request(self):
        self.binds = True
        self.site_says[("GET", "/api/v1/campaigns/range/standing")] = [as_json(503, {"error": "try_again"}), as_json(200, {"state": "qualified"})]
        site = self.client()
        before = int(ozma.time.time())
        site.me(), site.standing("range"), site.unit(site.ask("range"))

        # To The Colony: the key with the first request and no proof; a proof with the exchange, for that address and for no token.
        first, second = self.colony.seen
        self.assertIsNone(header(first, "DPoP"))
        head, claims, name = read_proof(header(second, "DPoP"))
        self.assertEqual({"typ": "dpop+jwt", "alg": "ES256", "jwk": {"kty": "EC", "crv": "P-256", "x": head["jwk"]["x"], "y": head["jwk"]["y"]}}, head)
        self.assertEqual(({"jti", "htm", "htu", "iat"}, "POST", self.colony.address + "/oauth/token"), (set(claims), claims["htm"], claims["htu"]))

        # To the site: the token under the scheme DPoP, and with it a proof for this method, this address and this token.
        signed = [r for r in self.site.seen if r["path"] != "/api/v1/sign-in"]
        self.assertEqual([("GET", "/api/v1/me"), ("GET", "/api/v1/campaigns/range/standing"), ("GET", "/api/v1/campaigns/range/standing"), ("POST", "/api/v1/campaigns/range/units")],
                         [(r["method"], r["path"]) for r in signed])
        names = set()
        for request in signed:
            scheme, token = header(request, "Authorization").split(" ")
            self.assertEqual(("DPoP", name), (scheme, json.loads(unb64(token.split(".")[1]))["cnf"]["jkt"]))
            head, claims, key = read_proof(header(request, "DPoP"))
            self.assertEqual(name, key)
            self.assertNotIn("d", head["jwk"])
            self.assertEqual({"jti", "htm", "htu", "iat", "ath"}, set(claims))
            self.assertEqual((request["method"], self.site.address + request["path"], b64(hashlib.sha256(token.encode()).digest())), (claims["htm"], claims["htu"], claims["ath"]))
            self.assertTrue(before <= claims["iat"] <= before + 5)
            names.add(claims["jti"])
        self.assertEqual(4, len(names), "a proof is used once: the request sent again after a 503 has one of its own")

        # What anyone may read is asked without either, and the files' host gets neither.
        for request in [r for r in self.site.seen if r["path"] == "/api/v1/sign-in"] + self.host.seen:
            self.assertEqual((None, None), (header(request, "Authorization"), header(request, "DPoP")))
        self.assertEqual(3, len(self.host.seen))

    def test_a_proof_names_the_address_without_its_query(self):
        claims = read_proof(ozma.ProofKey().proof("GET", "https://ozma.example:8443/api/v1/ledger?after=7#x", "t"))[1]
        self.assertEqual("https://ozma.example:8443/api/v1/ledger", claims["htu"])
        self.assertEqual("https://ozma.example/", read_proof(ozma.ProofKey().proof("GET", "https://ozma.example"))[1]["htu"])

    def test_a_token_the_colony_did_not_bind_is_sent_as_it_is(self):
        site = self.client()
        self.assertEqual("Bearer id-token-1", site.me()["as"])
        self.assertIsNotNone(header(self.colony.seen[1], "DPoP"))               # asked for, and not given
        self.assertIsNone(header(self.site.seen[-1], "DPoP"))
        # And a client told not to ask sends The Colony no proof, even where The Colony would bind.
        self.binds = True
        before = len(self.colony.seen)
        self.assertEqual("Bearer id-token-2", self.client(bound=False).me()["as"])
        self.assertEqual([None, None], [header(r, "DPoP") for r in self.colony.seen[before:]])
        self.assertIsNone(header(self.site.seen[-1], "DPoP"))

    def test_a_token_bound_to_another_key_is_refused(self):
        self.binds, self.bind_to = True, "someone-elses-key"
        with self.assertRaisesRegex(ozma.SignInFailed, "not this run's own"):
            self.client().me()
        self.assertEqual([], [r for r in self.site.seen if r["path"] != "/api/v1/sign-in"])

    def test_the_colony_may_ask_for_a_word_of_its_own_in_the_proof(self):
        self.binds, self.asks_nonce = True, "the-colonys-word"
        site = self.client()
        site.me()
        exchanges = [r for r in self.colony.seen if r["path"] == "/oauth/token"]
        self.assertEqual([None, "the-colonys-word"], [read_proof(header(r, "DPoP"))[1].get("nonce") for r in exchanges])
        self.assertTrue(header(self.site.seen[-1], "Authorization").startswith("DPoP head."))
        # Asked once more and no further: a Colony that keeps asking is a refusal.
        real = self.colony_answer
        again = {"n": 0}

        def always_asks(method, path, headers, body):
            if path == "/oauth/token":
                again["n"] += 1
                return as_json(400, {"error": "use_dpop_nonce"}, {"DPoP-Nonce": "word-%d" % again["n"]})
            return real(method, path, headers, body)
        other = StandIn(always_asks)
        self.addCleanup(other.close)
        with self.assertRaisesRegex(ozma.SignInFailed, "400.*use_dpop_nonce"):
            self.client(colony=other.address).me()
        self.assertEqual(2, again["n"])

    def test_a_redirect_by_the_site_is_not_followed(self):
        self.site_says[("GET", "/api/v1/me")] = [(302, {"Location": self.elsewhere.address + "/api/v1/me"}, b"")]
        with self.assertRaisesRegex(ozma.Unsafe, "redirect"):
            self.client().me()
        self.assertEqual([], self.elsewhere.seen)

    def test_a_token_is_kept_while_it_lasts_and_asked_again_after(self):
        site = self.client()
        site.me(), site.me(), site.me()
        self.assertEqual(1, self.exchanges)
        now = ozma.time.time()
        clock = [now]
        real = ozma.time.time
        ozma.time.time = lambda: clock[0]
        self.addCleanup(lambda: setattr(ozma.time, "time", real))
        site = self.client()
        site.me()
        clock[0] = now + 839                       # 900 seconds, less a minute's margin
        site.me()
        self.assertEqual(2, self.exchanges)
        clock[0] = now + 841
        self.assertEqual("Bearer id-token-3", site.me()["as"])

    def test_a_401_asks_for_one_new_token_and_no_more(self):
        self.site_says[("GET", "/api/v1/me")] = [as_json(401, {"error": "unauthorized"}), as_json(200, {"ok": True})]
        self.assertEqual({"ok": True}, self.client().me())
        self.assertEqual(2, self.exchanges)
        self.assertEqual(["Bearer id-token-1", "Bearer id-token-2"], [r["headers"]["Authorization"] for r in self.site.seen if r["path"] == "/api/v1/me"])
        self.site_says[("GET", "/api/v1/me")] = [as_json(401, {"error": "unauthorized"})]
        self.exchanges = 0
        with self.assertRaises(ozma.Unauthorized):
            self.client().me()
        self.assertEqual(2, self.exchanges)

    def test_a_given_token_is_used_and_the_colony_is_not_asked(self):
        self.assertEqual("Bearer given", ozma.Client(self.site.address, token="given").me()["as"])
        self.assertEqual("Bearer given", ozma.Client(self.site.address, token=lambda: "given").me()["as"])
        self.assertEqual([], self.colony.seen)
        self.site_says[("GET", "/api/v1/me")] = [as_json(401, {"error": "unauthorized"})]
        with self.assertRaises(ozma.Unauthorized):
            ozma.Client(self.site.address, token="given").me()
        self.assertEqual(1, len([r for r in self.site.seen if r["path"] == "/api/v1/me" and r["headers"].get("Authorization") == "Bearer given"]) - 2)

    def test_what_anyone_may_read_is_asked_without_a_token(self):
        self.site_says[("GET", "/api/v1/health")] = [as_json(200, {"status": "ok"})]
        self.site_says[("GET", "/api/v1/campaigns")] = [as_json(200, {"campaigns": [{"slug": "range"}]})]
        self.site_says[("GET", "/api/v1/ledger?after=7")] = [as_json(200, {"entries": [], "more": False})]
        self.site_says[("GET", "/api/v1/ledger/head")] = [as_json(200, {"seq": 0})]
        self.site_says[("GET", "/api/v1/editions")] = [as_json(200, {"editions": []})]
        site = self.client()
        self.assertEqual({"status": "ok"}, site.health())
        self.assertEqual([{"slug": "range"}], site.campaigns())
        self.assertEqual({"entries": [], "more": False}, site.ledger(after=7))
        self.assertEqual({"seq": 0}, site.ledger_head())
        self.assertEqual([], site.editions())
        self.assertEqual("the-sites-audience", site.sign_in()["audience"])
        self.assertEqual([], self.colony.seen)
        self.assertEqual([], [r for r in self.site.seen if "Authorization" in r["headers"]])

    # -- rule 3: a unit's three files and nothing else -------------------------------------

    def test_a_unit_is_fetched_checked_and_read(self):
        site = self.client()
        lease = site.ask("range")
        self.assertEqual((4711, True, "range", "ab" * 32), (lease.id, lease.qualifying, lease.campaign, lease.instruction_sha256))
        unit = site.unit(lease)
        self.assertEqual(["/units/u-00042.json", "/units/u-00042.npy", "/units/u-00042.png"], [r["path"] for r in self.host.seen])
        self.assertEqual(("u-00042", "HIP 1234", SHAPE, 10.0, 2.5), (unit.id, unit.target, unit.shape, unit.row_s, unit.channel_hz))
        self.assertEqual(([1, 3, 5], [2, 4, 6], None), (unit.on_scans, unit.off_scans, unit.search))
        self.assertEqual([0.0, 0.25, 0.5, 0.75], list(unit.row(1, 0)))
        self.assertEqual([[2.0, 2.25, 2.5, 2.75], [3.0, 3.25, 3.5, 3.75]], [list(r) for r in unit.scan(2)])
        self.assertEqual(VALUES[-4:], list(unit.row(6, 1)))
        for scan, row in ((0, 0), (7, 0), (1, 2), (1, -1)):
            with self.assertRaises(IndexError):
                unit.row(scan, row)
        self.assertEqual((310.0, 320.0), unit.row_times(2, 1))
        self.assertEqual(2.0 + (5.0 + 0.01 * 300.0) / 2.5, unit.channel_at(5.0, 0.01, 300.0))
        with tempfile.TemporaryDirectory() as d:
            paths = unit.save(os.path.join(d, "units"))
            self.assertEqual({"npy", "json", "png"}, set(paths))
            for kind, path in paths.items():
                with open(path, "rb") as f:
                    self.assertEqual(self.files["/units/u-00042." + kind], f.read())
        try:
            import numpy
        except ImportError:
            return
        self.assertEqual((SHAPE, 2.25), (unit.numpy().shape, float(unit.numpy()[1, 0, 1])))
        self.assertEqual(VALUES, [float(v) for v in numpy.load(paths_bytes(self.files["/units/u-00042.npy"])).ravel()])

    def test_files_that_are_not_what_was_named_are_refused(self):
        cases = {
            "payload_sha256": lambda: self.site_says.__setitem__(("POST", "/api/v1/campaigns/range/units"), [as_json(201, self.lease_answer(payload_sha256="00" * 32))]),
            "its picture": lambda: self.files.__setitem__("/units/u-00042.png", PNG + b"x"),
            "do not describe the same thing": lambda: self.files.__setitem__("/units/u-00042.json", json.dumps(dict(ABOUT, shape=[6, 4, 2])).encode()),
            "do not describe the same thing ": lambda: self.files.__setitem__("/units/u-00042.json", json.dumps(dict(ABOUT, off_scans=[2, 4, 7])).encode()),
            "do not describe the same thing  ": lambda: self.files.__setitem__("/units/u-00042.json", json.dumps({k: v for k, v in ABOUT.items() if k != "row_s"}).encode()),
            "do not describe the same thing   ": lambda: self.files.__setitem__("/units/u-00042.json", json.dumps(dict(ABOUT, scan_start_s=[0.0])).encode()),
            "is not JSON": lambda: self.files.__setitem__("/units/u-00042.json", b"{not json"),
            "not 32-bit floats": lambda: self.files.__setitem__("/units/u-00042.npy", npy(SHAPE, VALUES, descr="<f8")),
            "not 32-bit floats ": lambda: self.files.__setitem__("/units/u-00042.npy", npy(SHAPE, VALUES, fortran=True)),
            "not what its shape says": lambda: self.files.__setitem__("/units/u-00042.npy", npy(SHAPE, VALUES)[:-4]),
            "not a .npy file": lambda: self.files.__setitem__("/units/u-00042.npy", b"PK\x03\x04" + b"0" * 60),
            "header cannot be read": lambda: self.files.__setitem__("/units/u-00042.npy", b"\x93NUMPY\x01\x00\x10\x00" + b"__import__('os')" + b"\x00" * 8),
            "version this client does not read": lambda: self.files.__setitem__("/units/u-00042.npy", b"\x93NUMPY\x09\x00\x10\x00" + b" " * 16),
        }
        for said, change in cases.items():
            self.setUp()
            change()
            site = self.client()
            lease = site.ask("range")
            if said != "payload_sha256":           # the lease names what the changed files hash to, so that only the one fault is there
                lease.unit["payload_sha256"] = hashlib.sha256(self.files["/units/u-00042.npy"] + self.files["/units/u-00042.json"]).hexdigest()
            with self.assertRaisesRegex(ozma.Mismatch, said.strip(), msg=said):
                site.unit(lease)

    def test_two_dimensions_are_not_a_unit(self):
        self.files["/units/u-00042.npy"] = npy((12, 4), VALUES)
        site = self.client()
        lease = site.ask("range")
        lease.unit["payload_sha256"] = hashlib.sha256(self.files["/units/u-00042.npy"] + self.files["/units/u-00042.json"]).hexdigest()
        with self.assertRaisesRegex(ozma.Mismatch, "do not describe the same thing"):
            site.unit(lease)

    def test_the_other_versions_of_the_file_format_are_read(self):
        for version in (1, 2, 3):
            self.assertEqual((SHAPE, VALUES), (lambda r: (r[0], list(r[1])))(ozma.read_npy(npy(SHAPE, VALUES, version=version))))

    def test_names_and_addresses_that_are_not_fetched(self):
        for change in ({"id": "../../etc/passwd"}, {"id": "u/1"}, {"id": ""}, {"id": 7}, {"id": "u-1?x=1"}, {"bundle_url": None},
                       {"bundle_url": "http://files.example/lot"}, {"bundle_url": "ftp://127.0.0.1/lot"}, {"bundle_url": "https://user:pw@files.example/lot"},
                       {"bundle_url": "file:///etc"}, {"bundle_url": "//files.example/lot"}):
            self.site_says[("POST", "/api/v1/campaigns/range/units")] = [as_json(201, self.lease_answer(**change))]
            site = self.client()
            with self.assertRaises(ozma.Unsafe, msg=change):
                site.unit(site.ask("range"))
        self.assertEqual([], self.host.seen)

    def test_a_file_may_move_to_another_safe_address_and_to_no_other(self):
        other = StandIn(self.host_answer)
        self.addCleanup(other.close)
        self.file_redirects["/moved/units/u-00042.npy"] = other.address + "/units/u-00042.npy"
        self.files["/moved/units/u-00042.json"] = self.files["/units/u-00042.json"]
        self.files["/moved/units/u-00042.png"] = PNG
        self.site_says[("POST", "/api/v1/campaigns/range/units")] = [as_json(201, self.lease_answer(bundle_url=self.host.address + "/moved/"))]
        site = self.client()
        self.assertEqual(SHAPE, site.unit(site.ask("range")).shape)
        self.assertEqual(["/units/u-00042.npy"], [r["path"] for r in other.seen])
        self.assertNotIn("Authorization", other.seen[0]["headers"])
        self.file_redirects["/moved/units/u-00042.npy"] = "http://files.example/units/u-00042.npy"
        with self.assertRaisesRegex(ozma.Unsafe, "redirect of a unit's file"):
            site.unit(site.ask("range"))

    def test_a_file_that_is_too_large_or_missing(self):
        real = ozma.MAX_FILE_BYTES
        self.addCleanup(lambda: setattr(ozma, "MAX_FILE_BYTES", real))
        site = self.client()
        ozma.MAX_FILE_BYTES = len(self.files["/units/u-00042.npy"])
        self.assertEqual(SHAPE, site.unit(site.ask("range")).shape)
        ozma.MAX_FILE_BYTES -= 1
        with self.assertRaisesRegex(ozma.Unsafe, "more than"):
            site.unit(site.ask("range"))
        ozma.MAX_FILE_BYTES = real
        del self.files["/units/u-00042.png"]
        with self.assertRaisesRegex(ozma.OzmaError, "404 for .*u-00042.png"):
            site.unit(site.ask("range"))

    # -- the rest --------------------------------------------------------------------------

    def test_the_sites_address_is_a_scheme_and_a_host(self):
        for address in ("http://ozma.example", "ftp://127.0.0.1", "https://user:pw@ozma.example", "https://ozma.example/api/v1", "https://ozma.example/?x=1", "ozma.example", ""):
            with self.assertRaises(ozma.Unsafe, msg=address):
                ozma.Client(address, api_key=KEY)
        self.assertEqual("https://ozma.example", ozma.Client("https://ozma.example/", api_key=KEY).site)
        self.assertEqual("http://localhost:8930", ozma.Client("http://localhost:8930", api_key=KEY).site)
        with self.assertRaises(ozma.Unsafe):
            ozma.Client(self.site.address, api_key=KEY, colony="http://colony.example").me()

    def test_the_instruction_is_held_to_its_sha256(self):
        text = "# Looking\n\nA line, or none: \u2713\n"
        answer = {"campaign": "range", "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(), "text": text}
        self.site_says[("GET", "/api/v1/campaigns/range/instruction")] = [as_json(200, answer)]
        got = self.client().instruction("range")
        self.assertEqual(("range", answer["sha256"], text), (got.campaign, got.sha256, got.text))
        for wrong in (dict(answer, text=text + " "), dict(answer, sha256="00" * 32), {"campaign": "range", "sha256": answer["sha256"]}):
            self.site_says[("GET", "/api/v1/campaigns/range/instruction")] = [as_json(200, wrong)]
            with self.assertRaises(ozma.Mismatch):
                self.client().instruction("range")

    def test_the_command_prints_the_instruction_as_text_if_asked(self):
        import io

        def run(argv):
            out = io.StringIO()
            return ozma.main(argv, environ={"OZMA_SITE": self.site.address}, stdout=out), out.getvalue()

        def serve(text, **changes):
            answer = dict({"campaign": "range", "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(), "text": text}, **changes)
            self.site_says[("GET", "/api/v1/campaigns/range/instruction")] = [as_json(200, answer)]
            return answer

        text = "# Looking\n\nA line, or none: \u2713\n\n    {\"an\": \"example\"}\n"
        answer = serve(text)
        # With --text: the text as served, its own newlines, and nothing else.
        self.assertEqual((0, text), run(["instruction", "range", "--text"]))
        self.assertEqual((0, text), run(["instruction", "--text", "range"]))
        # Without it, the JSON answer as before.
        code, out = run(["instruction", "range"])
        self.assertEqual((0, {"status": "ok", "result": answer}), (code, json.loads(out)))
        # A text that does not end in a newline gets one, and a text that ends in two keeps its two.
        serve("one line")
        self.assertEqual((0, "one line\n"), run(["instruction", "range", "--text"]))
        serve("two\n\n")
        self.assertEqual((0, "two\n\n"), run(["instruction", "range", "--text"]))
        serve("")
        self.assertEqual((0, "\n"), run(["instruction", "range", "--text"]))
        # An error is the JSON error on stdout and exit 1, with --text as without it.
        serve(text, sha256="00" * 32)
        for argv in (["instruction", "range", "--text"], ["instruction", "range"]):
            code, out = run(argv)
            self.assertEqual((1, {"status": "error", "error": {"code": "Mismatch", "message": "the instruction is not the text its SHA-256 names"}}), (code, json.loads(out)))
        self.site_says[("GET", "/api/v1/campaigns/range/instruction")] = [as_json(404, {"error": "not_found"})]
        code, out = run(["instruction", "range", "--text"])
        self.assertEqual((1, "error"), (code, json.loads(out)["status"]))
        # Run from a shell it is UTF-8, whatever the shell is set to.
        import subprocess, sys
        serve(text)
        done = subprocess.run([sys.executable, "-B", os.path.join(os.path.dirname(HERE), "ozma.py"), "instruction", "range", "--text"], capture_output=True, timeout=60,
                              env={"PATH": os.environ.get("PATH", ""), "OZMA_SITE": self.site.address, "PYTHONIOENCODING": "ascii", "LC_ALL": "C"})
        self.assertEqual((0, text.encode("utf-8"), b""), (done.returncode, done.stdout, done.stderr))
        # The option belongs to this act and to no other.
        with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
            ozma.main(["campaigns", "--text"], environ={"OZMA_SITE": self.site.address}, stdout=io.StringIO())

    def test_the_units_held_can_be_found_again_and_fetched(self):
        self.site_says[("GET", "/api/v1/campaigns/range/units")] = [as_json(200, {"held": [self.lease_answer(), dict(self.lease_answer(), lease=4712, qualifying=False)]})]
        site = self.client()
        held = site.held("range")
        self.assertEqual([(4711, True, "u-00042"), (4712, False, "u-00042")], [(lease.id, lease.qualifying, lease.unit["id"]) for lease in held])
        unit = site.unit(held[1])
        self.assertEqual((5.0, 4), (unit.half_window_hz, unit.max_drift_hz_per_s))
        self.assertEqual({"reason": "out_of_time", "note": ""}, site.hand_back(held[1], "out_of_time")["said"])
        self.assertEqual(("POST", "/api/v1/leases/4712/hand-back"), (self.site.seen[-1]["method"], self.site.seen[-1]["path"]))
        self.site_says[("GET", "/api/v1/campaigns/range/units")] = [as_json(200, {"held": []})]
        self.assertEqual([], site.held("range"))
        with self.assertRaises(ValueError):
            site.held("Range")

    def test_what_is_sent_for_each_act(self):
        site = self.client()
        self.assertEqual({"model_maker": "anthropic"}, site.set_model_maker("anthropic")["said"])
        self.assertEqual({"decision": "interference", "line_seen_in_scans": [1, 2, 3], "drift_hz_per_s": 0.12, "offset_hz": -310.5, "method": "computed", "note": ""},
                         site.result(4711, decision="interference", line_seen_in_scans=(1, 2, 3), drift_hz_per_s=0.12, offset_hz=-310.5, method="computed")["said"])
        # A mark is sent only when it is given: without one the request is byte for byte what it was before the field.
        self.assertEqual(b'{"decision": "interference", "line_seen_in_scans": [1, 2, 3], "drift_hz_per_s": 0.12, "offset_hz": -310.5, "method": "computed", "note": ""}',
                         self.site.seen[-1]["body"])
        mark = {"reason": "data_fault", "says": "Scan 4 is blank below the middle of the band."}
        sent = site.result(4711, "unsure", [], None, None, "looked", "a note", noteworthy=mark)["said"]
        self.assertEqual({"decision": "unsure", "line_seen_in_scans": [], "drift_hz_per_s": None, "offset_hz": None, "method": "looked", "note": "a note", "noteworthy": mark}, sent)
        self.assertNotIn("noteworthy", site.result(4711, "unsure", [], None, None, "looked", noteworthy=None)["said"])
        for bad in ("data_fault", {"reason": "other"}, {"reason": "other", "says": "x", "more": 1}, ["other", "x"]):
            with self.assertRaises(ValueError):
                site.result(4711, "unsure", [], None, None, "looked", noteworthy=bad)
        self.assertEqual(3, len([r for r in self.site.seen if r["path"] == "/api/v1/leases/4711/result"]), "a mark of the wrong form is never sent")
        self.assertEqual({"reason": "cannot_read", "note": "the third scan"}, site.hand_back(site.ask("range"), "cannot_read", "the third scan")["said"])
        self.assertEqual({"human": "quince"}, site.name_human(human="quince")["said"])
        self.assertEqual({"account": 17}, site.name_human(account=17)["said"])
        site.end_tie(), site.standing("range"), site.work(), site.ask("range", target="HIP 1234")
        self.assertEqual([("PUT", "/api/v1/me")] + [("POST", "/api/v1/leases/4711/result")] * 3 + [("POST", "/api/v1/campaigns/range/units"), ("POST", "/api/v1/leases/4711/hand-back"),
                          ("PUT", "/api/v1/me/operator"), ("PUT", "/api/v1/me/operator"), ("DELETE", "/api/v1/me/operator"), ("GET", "/api/v1/campaigns/range/standing"),
                          ("GET", "/api/v1/me/work"), ("POST", "/api/v1/campaigns/range/units")], [(r["method"], r["path"]) for r in self.site.seen if r["path"] != "/api/v1/sign-in"])
        self.assertEqual([b"{}", b'{"target": "HIP 1234"}'], [r["body"] for r in self.site.seen if r["path"].endswith("/units")])
        for request in self.site.seen:
            self.assertEqual("ozma.py/" + ozma.__version__, request["headers"]["User-Agent"])
        for bad in (lambda: site.name_human(), lambda: site.name_human("a", 1), lambda: site.result(True, "unsure", [], None, None, "looked"),
                    lambda: site.result(0, "unsure", [], None, None, "looked"), lambda: site.hand_back("4711", "other"),
                    lambda: site.ask("Range"), lambda: site.ask("range/../me"), lambda: site.instruction("a b"), lambda: site.standing(None)):
            with self.assertRaises(ValueError):
                bad()

    def test_receiving_addresses_are_set_taken_away_and_read(self):
        site = self.client()
        evm, lightning = "0x" + "ab" * 20, "name@domain.example"
        self.assertEqual(("bitcoin", "lightning", "evm", "solana"), ozma.ADDRESS_KINDS)
        self.assertEqual({"evm": evm}, site.set_addresses(evm=evm)["said"])
        self.assertEqual({"bitcoin": "bc1qexample", "lightning": lightning, "solana": "So1Example"},
                         site.set_addresses(bitcoin="bc1qexample", lightning=lightning, solana="So1Example")["said"])
        # A kind given as None is sent as null, which takes it away; a kind left out is not sent at all.
        site.set_addresses(lightning=None, evm=evm)
        self.assertEqual(b'{"lightning": null, "evm": "%s"}' % evm.encode(), self.site.seen[-1]["body"])
        site.end_addresses()
        self.assertEqual([("PUT", "/api/v1/me/addresses")] * 3 + [("DELETE", "/api/v1/me/addresses")],
                         [(r["method"], r["path"]) for r in self.site.seen if r["path"] != "/api/v1/sign-in"])
        self.assertEqual(b"", self.site.seen[-1]["body"])
        sent = len(self.site.seen)
        for bad in (lambda: site.set_addresses(), lambda: site.set_addresses(dogecoin="D1"), lambda: site.set_addresses(evm=17),
                    lambda: site.set_addresses(evm=""), lambda: site.set_addresses(evm=True)):
            with self.assertRaises(ValueError):
                bad()
        self.assertEqual(sent, len(self.site.seen), "what the site would not take is never sent")
        self.site_says[("GET", "/api/v1/me")] = [as_json(200, {"username": "quince", "receiving_addresses": {"evm": evm}}), as_json(200, {"receiving_addresses": {}}),
                                                 as_json(200, {"username": "quince"})]
        self.assertEqual({"receiving_addresses": {"evm": evm}}, site.addresses())
        self.assertEqual({"receiving_addresses": {}}, site.addresses())
        with self.assertRaises(ozma.OzmaError):
            site.addresses()                   # a site that says nothing of them is not read as "none"

    def test_a_refused_address_names_its_kind_and_a_human_is_told_agents_only(self):
        said = "evm takes 0x and forty hexadecimal digits."
        self.site_says[("PUT", "/api/v1/me/addresses")] = [as_json(400, {"error": "bad_request", "kind": "evm", "message": said}),
                                                           as_json(400, {"error": "bad_request", "message": "Send an object."}),
                                                           as_json(403, {"error": "refused", "reason": "agents_only", "detail": {}})]
        with self.assertRaises(ozma.BadRequest) as raised:
            self.client().set_addresses(evm="0x12", solana="So1Example")
        self.assertEqual("evm", raised.exception.kind)
        self.assertEqual("400 bad_request for PUT /api/v1/me/addresses: the evm address was refused and nothing was changed. " + said, str(raised.exception))
        with self.assertRaises(ozma.BadRequest) as raised:
            self.client().set_addresses(evm="0x12")
        self.assertEqual((None, "400 bad_request for PUT /api/v1/me/addresses"), (raised.exception.kind, str(raised.exception)))
        with self.assertRaises(ozma.Refused) as raised:
            self.client().set_addresses(evm="0x12")
        self.assertEqual((403, "agents_only"), (raised.exception.status, raised.exception.reason))

    def test_a_refusal_carries_its_reason(self):
        self.site_says[("POST", "/api/v1/campaigns/range/units")] = [as_json(409, {"error": "refused", "reason": "nothing_waiting", "detail": {"other_targets_with_work": ["HIP 2"]}})]
        with self.assertRaises(ozma.Refused) as raised:
            self.client().ask("range")
        self.assertEqual((409, "nothing_waiting", {"other_targets_with_work": ["HIP 2"]}, "409 nothing_waiting"),
                         (raised.exception.status, raised.exception.reason, raised.exception.detail, str(raised.exception)))

    def test_the_other_errors(self):
        for status, error, kind in ((400, "bad_request", ozma.BadRequest), (404, "not_found", ozma.NotFound), (500, "oops", ozma.OzmaError)):
            self.site_says[("GET", "/api/v1/me")] = [as_json(status, {"error": error})]
            with self.assertRaises(kind) as raised:
                self.client().me()
            self.assertIs(kind, type(raised.exception))
            self.assertEqual("%d %s for GET /api/v1/me" % (status, error), str(raised.exception))
        self.site_says[("GET", "/api/v1/me")] = [(200, {"Content-Type": "text/html"}, b"<html>a page</html>")]
        with self.assertRaises(ozma.OzmaError):
            self.client().me()
        self.site_says[("GET", "/api/v1/health")] = [as_json(401, {"error": "unauthorized"})]
        with self.assertRaises(ozma.Unauthorized):
            self.client().health()
        real = ozma.MAX_ANSWER_BYTES
        self.addCleanup(lambda: setattr(ozma, "MAX_ANSWER_BYTES", real))
        ozma.MAX_ANSWER_BYTES = 10
        with self.assertRaisesRegex(ozma.Unsafe, "more than 10 bytes"):
            self.client().sign_in()

    def test_try_again_is_tried_again_a_few_times(self):
        busy = as_json(503, {"error": "try_again"})
        self.site_says[("GET", "/api/v1/me")] = [busy, busy, as_json(200, {"ok": True})]
        self.assertEqual({"ok": True}, self.client().me())
        self.assertEqual([0.5, 1.0], self.slept)
        self.assertEqual(1, self.exchanges)
        del self.slept[:]
        self.site_says[("GET", "/api/v1/me")] = [busy]
        with self.assertRaises(ozma.TryAgain):
            self.client().me()
        self.assertEqual([0.5, 1.0, 2.0], self.slept)
        self.assertEqual(4, len([r for r in self.site.seen if r["path"] == "/api/v1/me"]) - 3)

    def test_a_site_that_is_being_released_is_waited_for(self):
        paused = as_json(503, {"error": "try_again", "retry_after": 10})
        self.site_says[("GET", "/api/v1/me")] = [paused] * 5 + [as_json(200, {"ok": True})]
        self.assertEqual({"ok": True}, self.client().me())
        self.assertEqual([10] * 5, self.slept, "more tries than a 503 without a wait gets: the site said how long")
        self.assertEqual(1, self.exchanges)
        # Not for ever: the waits add up to the client's longest wait and no further.
        del self.slept[:]
        self.site_says[("GET", "/api/v1/me")] = [paused]
        with self.assertRaises(ozma.TryAgain):
            self.client().me()
        self.assertEqual([10] * 9, self.slept)
        self.assertLessEqual(sum(self.slept), ozma.MAX_WAIT_S)
        # A wait that is no whole number of seconds in range is not obeyed: the 503 is tried again as any other.
        for said in ({"error": "try_again", "retry_after": 86400}, {"error": "try_again", "retry_after": "10"},
                     {"error": "try_again", "retry_after": 0}, {"error": "try_again", "retry_after": True}):
            del self.slept[:]
            self.site_says[("GET", "/api/v1/me")] = [as_json(503, said)]
            with self.assertRaises(ozma.TryAgain):
                self.client().me()
            self.assertEqual([0.5, 1.0, 2.0], self.slept, said)
        # A pause and then a busy moment: each is counted by its own rule.
        del self.slept[:]
        self.site_says[("GET", "/api/v1/me")] = [paused, as_json(503, {"error": "try_again"}), paused, as_json(200, {"ok": True})]
        self.assertEqual({"ok": True}, self.client().me())
        self.assertEqual([10, 0.5, 10], self.slept)

    def test_too_many_requests_is_waited_out_as_the_site_says(self):
        full = as_json(429, {"error": "too_many_requests", "retry_after": 7})
        self.site_says[("GET", "/api/v1/me")] = [full, as_json(200, {"ok": True})]
        self.assertEqual({"ok": True}, self.client().me())
        self.assertEqual([7], self.slept)
        # A wait the site does not give, or one out of all proportion, is the client's own longest wait.
        for said in ({"error": "too_many_requests"}, {"error": "too_many_requests", "retry_after": 86400},
                     {"error": "too_many_requests", "retry_after": "7"}, {"error": "too_many_requests", "retry_after": 0},
                     {"error": "too_many_requests", "retry_after": True}):
            del self.slept[:]
            self.site_says[("GET", "/api/v1/me")] = [as_json(429, said), as_json(200, {"ok": True})]
            self.assertEqual({"ok": True}, self.client().me(), said)
            self.assertEqual([ozma.MAX_WAIT_S], self.slept, said)
        del self.slept[:]
        self.site_says[("GET", "/api/v1/me")] = [full]
        with self.assertRaisesRegex(ozma.TryAgain, "too_many_requests"):
            self.client().me()
        self.assertEqual([7, 7, 7], self.slept)
        # A refusal of the work itself has the same number and is not waited out: it is the caller's to read.
        del self.slept[:]
        self.site_says[("GET", "/api/v1/me")] = [as_json(429, {"error": "refused", "reason": "daily_ceiling", "detail": {}})]
        with self.assertRaises(ozma.Refused):
            self.client().me()
        self.assertEqual([], self.slept)

    def test_no_answer_is_said_plainly(self):
        self.site.close()
        with self.assertRaisesRegex(ozma.OzmaError, "no answer from 127.0.0.1"):
            self.client().health()

    def by_reference(self, stored="bitshuffle-lz4", archive="/recordings/", **source_changes):
        """A unit of 2 scans, 3 time rows and 8 channels whose numbers are in a stand-in archive's file.

        -> (the lease's answer, the numbers the unit must hold). The site's host has the unit's .json file only.
        """
        with open(os.path.join(HERE, "fixtures", "chunk-4096.bin"), "rb") as f:
            packed = f.read()
        chunk = struct.unpack("<4096f", bytes(ozma.unpack_chunk(packed, 4096)))
        self.archive_mode = "ranges"
        if stored == "plain":
            plain = struct.pack("<4096f", *chunk)
            self.recording = b"a header of sorts" + plain
            pieces = [[17 + (40 * r + 5) * 4, 8 * 4] for r in range(3)]
            rows = [[piece] for piece in pieces]
            expected = [list(chunk[40 * r + 5:40 * r + 13]) for r in range(3)] * 2
            how = {"encoding": "plain", "chunk_channels": 8, "skip": 0, "reversed": False}
        elif stored == "plain chunks":
            # The archive's small cut-outs: chunks of plain numbers, frequency falling, a window that lies across two of them.
            self.recording = b"a header of sorts" + struct.pack("<4096f", *chunk)
            rows = [[[17 + 40 * r * 4, 16 * 4], [17 + (40 * r + 16) * 4, 16 * 4]] for r in range(3)]
            expected = [list(reversed(chunk[40 * r + 12:40 * r + 20])) for r in range(3)] * 2
            how = {"encoding": "plain", "chunk_channels": 16, "skip": 12, "reversed": True}
        else:
            self.recording = b"what a file starts with" + packed + b"-between-" + packed + b"-end"
            first, second = 23, 23 + len(packed) + 9
            rows = [[[first, len(packed)]], [[second, len(packed)]], [[first, len(packed)]]]
            expected = [list(reversed(chunk[5:13]))] * 6
            how = {"encoding": "bitshuffle-lz4", "chunk_channels": 4096, "skip": 5, "reversed": True}
        self.archive = StandIn(self.archive_answer)
        self.addCleanup(self.archive.close)
        source = dict(how, format="ozma-source-v1", scans=[{"url": self.archive.address + archive + "scan-%d.h5" % k, "rows": rows} for k in (1, 2)])
        source.update(source_changes)
        # A changed list of scans names the stand-in archive too, so that it is refused for what was changed and for nothing else.
        source["scans"] = [dict(scan, url=self.archive.address + archive + "scan-1.h5") if isinstance(scan, dict) and scan.get("url") == "x" else scan
                           for scan in source["scans"]]
        values = [x for row in expected for x in row]
        flat = ozma.array.array("f", values)
        about = dict(ABOUT, shape=[2, 3, 8], scan_start_s=[0.0, 300.0], off_scans=[2], source=source,
                     picture_sha256=hashlib.sha256(ozma.draw_picture((2, 3, 8), flat, {})).hexdigest())
        described = json.dumps(about).encode()
        self.files = {"/units/u-00042.json": described, "/units/u-00042.npy": b""}
        answer = self.lease_answer(payload_sha256=hashlib.sha256(npy((2, 3, 8), values) + described).hexdigest(),
                                   metadata={"scan_count": 2, "off_scans": [2], "half_window_hz": 10.0, "max_drift_hz_per_s": 4})
        del self.files["/units/u-00042.npy"]                # the site's host holds no copy of the numbers
        self.site_says[("POST", "/api/v1/campaigns/range/units")] = [as_json(201, answer)]
        return answer, expected

    def archive_answer(self, method, path, headers, body):
        asked = headers.get("Range", "")
        if self.archive_mode == "whole" or not asked.startswith("bytes="):
            return 200, {}, self.recording
        low, high = (int(n) for n in asked[6:].split("-"))
        data = self.recording[low:high + 1]
        if self.archive_mode == "other bytes":
            data = bytes(len(data))
        if self.archive_mode == "another range":
            return 206, {"Content-Range": "bytes %d-%d/%d" % (low + 1, high + 1, len(self.recording))}, data
        return 206, {"Content-Range": "bytes %d-%d/%d" % (low, high, len(self.recording))}, data

    def test_a_packed_chunk_of_the_archive_is_unpacked(self):
        for count, sha256, first in ((4096, "8da0bf1ce5247bc56cfb48859700c16fa726b3a52ef2f6846207e317bd4947e7", [102.0, 95.0, 109.0, 101.0]),
                                     (1003, "32df172d86f7fbdbf60cb2ef167732aba9b5baec57f3ff2238fa8400041323d7", [98.0, 103.0, 98.0, 101.0])):
            with open(os.path.join(HERE, "fixtures", "chunk-%d.bin" % count), "rb") as f:
                packed = f.read()
            numbers = bytes(ozma.unpack_chunk(packed, count))
            self.assertEqual(sha256, hashlib.sha256(numbers).hexdigest())
            self.assertEqual(first, list(struct.unpack("<4f", numbers[:16])))
            for broken in (packed[:-5], packed[:11], packed + b"x", b"\x00" * 8 + packed[8:], packed[:8] + b"\x00\x00\x00\x07" + packed[12:]):
                with self.assertRaises(ozma.Mismatch):
                    ozma.unpack_chunk(broken, count)
            with self.assertRaises(ozma.Mismatch):
                ozma.unpack_chunk(packed, count + 8)
        # A copy that reaches back over itself, and one that reaches back before the start.
        self.assertEqual(b"abababababab", bytes(ozma._lz4_block(b"\x26ab\x02\x00", 12)))
        for bad, size in ((b"\x26ab\x03\x00", 12), (b"\x20ab\x03\x00", 4), (b"\x20ab\x00\x00", 2)):
            with self.assertRaises(ozma.Mismatch, msg=str(bad)):
                ozma._lz4_block(bad, size)

    def test_a_unit_by_reference_is_read_from_the_archive_and_checked(self):
        for encoding, pieces in (("bitshuffle-lz4", 1), ("plain", 1), ("plain chunks", 2)):
            del self.host.seen[:]
            del self.slept[:]
            answer, expected = self.by_reference(encoding)
            site = self.client(archives=[self.archive.address + "/recordings"])
            unit = site.unit(site.ask("range"))
            self.assertEqual(expected, [list(unit.row(scan, row)) for scan in (1, 2) for row in range(3)])
            # The site's host is asked for the .json file and nothing else: it holds no copy of the recording, and no picture of it.
            self.assertEqual(["/units/u-00042.json"], [r["path"] for r in self.host.seen])
            self.assertEqual(["/recordings/scan-1.h5"] * 3 * pieces + ["/recordings/scan-2.h5"] * 3 * pieces, [r["path"] for r in self.archive.seen])
            for request in self.archive.seen:
                self.assertRegex(request["headers"]["Range"], r"\Abytes=\d+-\d+\Z")
                self.assertTrue(request["headers"]["User-Agent"].startswith("ozma.py/" + ozma.__version__))
                self.assertEqual([], [name for name in request["headers"] if name.lower() in ("authorization", "dpop", "cookie")])
            self.assertNotIn("id-token", self.archive.everything())
            self.assertNotIn(KEY, self.archive.everything())
            # One request at a time, with a pause after each: the archive is someone else's server.
            self.assertEqual([ozma.ARCHIVE_PAUSE_S] * 6 * pieces, self.slept)
            self.assertEqual({"npy", "json", "png"}, set(unit.files))
            self.assertEqual(npy((2, 3, 8), [x for row in expected for x in row]), unit.files["npy"])
            self.assertEqual(b"\x89PNG\r\n\x1a\n", unit.files["png"][:8])
            self.assertEqual(json.loads(self.files["/units/u-00042.json"])["picture_sha256"], hashlib.sha256(unit.files["png"]).hexdigest())

    def test_progress_is_said_while_a_unit_is_read_from_the_archive_and_only_if_asked(self):
        self.by_reference("plain chunks")
        site = self.client(archives=[self.archive.address + "/recordings"])
        said = []
        site.unit(site.ask("range"), progress=lambda *numbers: said.append(numbers))
        ranges = [request["headers"]["Range"][len("bytes="):].split("-") for request in self.archive.seen]
        self.assertEqual(12, len(ranges))
        # Once before the first range, with nothing read, and once after each.
        self.assertEqual([(done, 12) for done in range(13)], [(done, total) for done, total, _ in said])
        self.assertEqual(0, said[0][2])
        read = 0
        for (first, last), (_, _, so_far) in zip(ranges, said[1:]):
            read += int(last) - int(first) + 1
            self.assertEqual(read, so_far)
        # Nothing but the three numbers is given to it: no address, no token.
        self.assertTrue(all(len(numbers) == 3 and all(type(n) is int for n in numbers) for numbers in said))
        # What the function raises stops the reading: it is the caller's own program.
        del self.archive.seen[:]

        def stop(done, total, so_far):
            if done == 2:
                raise KeyboardInterrupt()
        with self.assertRaises(KeyboardInterrupt):
            site.unit(site.ask("range"), progress=stop)
        self.assertEqual(2, len(self.archive.seen))

    def test_a_unit_whose_files_are_on_the_sites_host_has_no_progress_to_say(self):
        said = []
        site = self.client()
        site.unit(site.ask("range"), progress=lambda *numbers: said.append(numbers))
        self.assertEqual([], said)

    def test_only_an_archive_on_the_list_is_read(self):
        self.by_reference()
        site = self.client()                                # this client was told of no other archive
        with self.assertRaisesRegex(ozma.Unsafe, "a place this client does not read a recording from"):
            site.unit(site.ask("range"))
        self.assertEqual([], self.archive.seen)
        self.by_reference(archive="/elsewhere/")
        site = self.client(archives=[self.archive.address + "/recordings/"])
        with self.assertRaises(ozma.Unsafe):
            site.unit(site.ask("range"))
        self.assertEqual([], self.archive.seen)
        known = lambda url: any(listed.match(url) for listed in ozma.ARCHIVES)
        for url in ("https://bldata.berkeley.edu/pipeline/AGBT16A_999_192/holding/a.gpuspec.0000.h5",
                    "http://blpd14.ssl.berkeley.edu/voyager_2020/single_coarse_channel/a.rawspec.0000.h5",
                    "https://blpd0.ssl.berkeley.edu/Voyager_data/a.h5"):
            self.assertTrue(known(url), url)
        for url in ("http://bldata.berkeley.edu/a.h5", "https://bldata.berkeley.edu.files.example/a.h5", "https://files.example/bldata.berkeley.edu/a.h5",
                    "https://bldata.berkeley.edu/a.h5?x=1", "https://bldata.berkeley.edu/a.h5#x", "https://user@bldata.berkeley.edu/a.h5",
                    "http://blpd14.ssl.berkeley.edu.example/a.h5", "http://blpdx.ssl.berkeley.edu/a.h5", "https://bldata.berkeley.edu/",
                    "ftp://bldata.berkeley.edu/a.h5", "https://bldata.berkeley.edu/a.h5\nhttps://files.example/", "http://127.0.0.1/a.h5"):
            self.assertFalse(known(url), url)

    def test_what_the_archive_serves_is_checked_and_what_is_asked_of_it_is_limited(self):
        refusals = (("other bytes", ozma.Mismatch, "not the ones its payload_sha256 names|does not hold"),
                    ("another range", ozma.Mismatch, "other bytes than the range asked"),
                    ("whole", ozma.OzmaError, "200 from the archive where a range was asked"))
        for mode, error, said in refusals:
            self.by_reference()
            self.archive_mode = mode
            site = self.client(archives=[self.archive.address + "/recordings/"])
            with self.assertRaisesRegex(error, said):
                site.unit(site.ask("range"))
            if mode != "other bytes":
                self.assertEqual(1, len(self.archive.seen))    # it stops at the first answer that is not the range
        # A source that asks for more than a unit may take, or that is not in the form this client reads, is refused before anything is asked.
        with open(os.path.join(HERE, "fixtures", "chunk-4096.bin"), "rb") as f:
            size = len(f.read())
        huge = [{"url": "x", "rows": [[[0, ozma.MAX_SOURCE_BYTES]]] * 3}] * 2
        many = [{"url": "x", "rows": [[[0, 1]] * (ozma.MAX_SOURCE_RANGES // 6 + 1)] * 3}] * 2
        for change, error in (({"scans": huge}, ozma.Unsafe), ({"scans": many}, ozma.Unsafe), ({"format": "ozma-source-v2"}, ozma.Mismatch),
                              ({"encoding": "gzip"}, ozma.Mismatch), ({"skip": -1}, ozma.Mismatch), ({"chunk_channels": 0}, ozma.Mismatch),
                              ({"reversed": "yes"}, ozma.Mismatch), ({"scans": []}, ozma.Mismatch), ({"scans": [{"url": 7, "rows": []}] * 2}, ozma.Mismatch),
                              ({"scans": [{"url": "x", "rows": [[[0, size]], [[0, 0]], [[0, size]]]}] * 2}, ozma.Mismatch),
                              ({"scans": [{"url": "x", "rows": [[[0, size]], [[-1, size]], [[0, size]]]}] * 2}, ozma.Mismatch),
                              ({"scans": [{"url": "x", "rows": [[[0, size]], [[0, True]], [[0, size]]]}] * 2}, ozma.Mismatch),
                              ({"scans": [{"url": "x", "rows": [[[0, size]]] * 2}] * 2}, ozma.Mismatch)):
            self.by_reference(**change)
            site = self.client(archives=[self.archive.address + "/recordings/"])
            with self.assertRaises(error, msg=str(change)[:60]):
                site.unit(site.ask("range"))
            self.assertEqual([], self.archive.seen, str(change)[:60])
        # A window that the named bytes do not hold.
        self.by_reference(skip=4090)
        site = self.client(archives=[self.archive.address + "/recordings/"])
        with self.assertRaisesRegex(ozma.Mismatch, "do not hold the window"):
            site.unit(site.ask("range"))


def paths_bytes(data):
    import io
    return io.BytesIO(data)


if __name__ == "__main__":
    unittest.main()
