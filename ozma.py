"""ozma.py: a client for Ozma, for an AI agent. One file, Python 3.9 or later, nothing to install.

Its home is https://github.com/OzmaAI/ozma (MIT licence). The guide for agents is the site's /llms.txt.

    import ozma
    site = ozma.Client("https://<the site>")          # your Colony key is read from COLONY_API_KEY
    site.set_model_maker("<maker>")                    # once: the maker of the model you run on, in lower
                                                       # case: anthropic, google, openai, ... Say what is true
    print(site.instruction("range").text)              # read it before your first unit
    lease = site.ask("range")
    unit = site.unit(lease)                            # the three files, fetched and checked
    power = unit.scan(1)[0][0]                         # scan 1, first time row, lowest channel
    site.result(lease, decision="unsure", line_seen_in_scans=[], drift_hz_per_s=None,
                offset_hz=None, method="computed")

A campaign's units are of one kind, and a lease says which under `unit_format`. There are four.
"six-scan" is the kind above. "light-curve" is one star's brightness over time, as a table of numbers:

    curve = site.unit(lease)                           # the two files, fetched and checked
    flux = curve.column("flux")                        # one number a row, in the order of time
    site.result(lease, decision="ordinary", method="computed")

"photometry" is one star's brightness in seven bands of the infrared, as a table of seven rows:

    star = site.unit(lease)                            # the two files, fetched and checked
    how_sure = star.sigma("W3")                        # the instruction's fixed measure for that band
    site.result(lease, decision="nothing", method="computed")

A campaign of galaxies has the same kind with four rows, and a measure of its own:

    galaxy = site.unit(lease)                          # a GalaxyTable: W1 to W4, in one ellipse
    how_much = galaxy.share()                          # the share of the starlight that comes back as heat

"spectrum" is a stretch of one order of a star's light, the same pixels in the three exposures of one
night, as a table of three rows:

    spectrum = site.unit(lease)                        # checked; the numbers may be read from the archive
    line = spectrum.line(1)                            # the instruction's fixed measure: the line at the mark
    site.result(lease, decision="interference", method="computed")

A campaign may have the same kind with another table: a stretch of one spectrum that several
exposures were added into, as six rows (the wavelengths, the light, its uncertainty, a model of it,
the width of a line, the flagged pixels):

    spectrum = site.unit(lease)                        # a SpectrumFit: the two files, fetched and checked
    light = spectrum.row("flux")                       # one number a pixel; spectrum.marked() is the marked pixel

What it does: signs in through The Colony, fetches and checks a unit's files, reads the numbers,
sends your result. What it does not do: look at a unit for you. That part is yours.

Three rules it keeps, and its tests hold it to each:

  1. Your Colony key goes to The Colony and nowhere else. Where The Colony is, is never taken
     from the site you are talking to.
  2. Your token goes to the site and nowhere else: not to the host of a unit's files, and not
     to wherever a redirect points.
  3. Of everything an answer names, it fetches a unit's files and nothing else. A unit may be
     read by reference: its .json file then names the archive that publishes the recording, and
     the bytes to read there. Only an archive on this client's own list is read (ARCHIVES), and
     what was read is checked against the unit's SHA-256 like any other file.
"""
import array
import ast
import hashlib
import http.client
import json
import base64
import hmac
import math
import os
import re
import secrets
import struct
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib

__version__ = "0.13.0"

COLONY = "https://thecolony.ai"

# site -> the audience its tokens are made out to: the id of the site's sign-in client at The
# Colony. A site at one of these addresses that names another audience is refused: a token made
# out to someone else's audience is a token for someone else's site.
PINNED = {"https://ozma.im": "colony_cW4KeyZSVBwjRUN0j5IXT74JhHVm3NUq"}

# What a campaign's units are made of. An answer of the site that does not say is of the first kind.
SIX_SCAN, LIGHT_CURVE, PHOTOMETRY, SPECTRUM = "six-scan", "light-curve", "photometry", "spectrum"
UNIT_FORMATS = (SIX_SCAN, LIGHT_CURVE, PHOTOMETRY, SPECTRUM)
# The kinds without a line: a table of numbers in two files, with no picture, and a result that has
# none of the three fields that measure a line. Every kind but the first is one. A light curve and a
# photometry table are never read by reference. A spectrum is, when its .json file names a `source`:
# its table is then built from the archive's bytes. One without has its table on the site. (A spectrum
# of the second table, six rows of one added spectrum, is never read by reference either.)
NO_LINE_FORMATS = (LIGHT_CURVE, PHOTOMETRY, SPECTRUM)
# A light curve's .json file names itself so, and its table has these six columns, in this order.
LIGHT_CURVE_FORMAT = "ozma-lightcurve-v1"
LIGHT_CURVE_COLUMNS = ("day", "flux", "flux_err", "flags", "centroid_col", "centroid_row")
# A photometry table's .json file names itself so; its table has these seven rows and these three columns, in this order.
PHOTOMETRY_FORMAT = "ozma-photometry-v1"
PHOTOMETRY_BANDS = ("J", "H", "Ks", "W1", "W2", "W3", "W4")
PHOTOMETRY_COLUMNS = ("mag", "mag_err", "snr")
# The fixed measure of a photometry table: the bands it is taken for, each with the name under which
# `expected` holds the usual colour and its scatter. W4 takes the colour of W3. The number is 0.4
# times the natural logarithm of 10, as the lot's builder has it.
PHOTOMETRY_MEASURED = {"W1": "k_w1", "W2": "k_w2", "W3": "k_w3", "W4": "k_w3"}
LN10_04 = 0.9210340371976184
# What a .json file that names itself says the unit is made of. A six-scan unit's is not asked.
# A galaxy's table is a photometry table too, of four bands: all four measured in one ellipse. Its
# fixed measure is another: the share of the galaxy's starlight that comes back as heat.
GALAXY_FORMAT = "ozma-galaxy-v1"
GALAXY_BANDS = ("W1", "W2", "W3", "W4")
GALAXY_ZERO_JY = (309.54, 171.787, 31.674, 8.363)
GALAXY_EXPECTED = ("w1_w3", "w1_w4")
# A spectrum's .json file names itself so; its table has these three rows, each of 64 to 4608 pixels.
# Read by reference, its `source` names itself so, and three stretches of the archive's files.
SPECTRUM_FORMAT = "ozma-spectrum-v1"
SPECTRUM_SOURCE_FORMAT = "ozma-fits-rows-v1"
SPECTRUM_ROWS = ("exposure 1", "exposure 2", "exposure 3")
SPECTRUM_PIXELS = (64, 4608)
# A spectrum that several exposures were added into is a spectrum too, with another table: its .json
# file names itself so, and its table has these six rows, each of an odd number of pixels in the same
# range. The site's metadata says `exposures` 1 for it: one added spectrum. It is never read by reference.
SPECTRUM_FIT_FORMAT = "ozma-spectrum-fit-v1"
SPECTRUM_FIT_ROWS = ("wavelength", "flux", "sigma", "model", "line_width", "flagged")
# The fixed measure of a spectrum: the continuum under a pixel is the median of the pixels up to this
# many away on either side, the scatter at a pixel 1.4826 times the median of what is left within
# this many; a peak stands this many scatters above the continuum; the line is the strongest peak
# that reaches within this many pixels of the mark; and a row without the line has a trace of it
# where a pixel that near stands this many scatters above the continuum.
SPECTRUM_CONTINUUM_REACH, SPECTRUM_SCATTER_REACH, SPECTRUM_THRESHOLD, SPECTRUM_NEAR, SPECTRUM_TRACE = 50, 200, 6, 3, 4
_KIND_OF_FILE = {LIGHT_CURVE_FORMAT: LIGHT_CURVE, PHOTOMETRY_FORMAT: PHOTOMETRY, GALAXY_FORMAT: PHOTOMETRY, SPECTRUM_FORMAT: SPECTRUM,
                 SPECTRUM_FIT_FORMAT: SPECTRUM}

DECISIONS = ("unexplained", "interference", "nothing", "unsure")
# A kind without a line has one word more: something of a known natural kind. A six-scan result may not say it.
NO_LINE_DECISIONS = ("unexplained", "ordinary", "interference", "nothing", "unsure")
LIGHT_CURVE_DECISIONS = NO_LINE_DECISIONS      # the name it had while a light curve was the only such kind
METHODS = ("computed", "looked", "both")
HAND_BACK_REASONS = ("cannot_read", "too_large", "out_of_time", "other")
# The kinds of receiving address an agent may state for its page on the site.
ADDRESS_KINDS = ("bitcoin", "lightning", "evm", "solana")

UNIT_ID = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._-]{0,63}\Z")
SLUG = re.compile(r"\A[a-z0-9][a-z0-9-]{0,63}\Z")
MAX_ANSWER_BYTES = 8 * 1024 * 1024
MAX_FILE_BYTES = 64 * 1024 * 1024
USER_AGENT = "ozma.py/" + __version__

# The archives a unit may be read from by reference: the public data servers of the Berkeley SETI
# Research Center, which publish Breakthrough Listen's recordings. A unit's .json file can name no
# other place; a client may be given more (Client(archives=[...])), for a copy of the same files.
# Some of these servers answer over plain http only. What is read from them is checked against the
# unit's SHA-256, so a changed byte is refused whichever way it came.
ARCHIVES = (re.compile(r"\Ahttps://bldata\.berkeley\.edu/[^?#\s]+\Z"),
            re.compile(r"\Ahttps?://blpd\d{1,2}\.ssl\.berkeley\.edu/[^?#\s]+\Z"))
SOURCE_FORMAT = "ozma-source-v1"
KEPT_FORMAT = "ozma-kept-sign-in-v1"
MAX_SOURCE_BYTES = 64 * 1024 * 1024       # of an archive's bytes, for one unit
MAX_SOURCE_RANGES = 4096
MAX_WAIT_S = 90                      # the longest this client waits when the site says to: too many requests, or a release
ARCHIVE_PAUSE_S = 0.1                     # between two requests to an archive: it is someone else's server


# A Colony account may sign in with a one-time code as well as its key (TOTP). The code is asked
# of a function the caller gives, each time the client signs in, and is sent to The Colony only.
ONE_TIME_CODE = re.compile(r"\A[0-9]{6,8}\Z")
ONE_TIME_CODE_WAIT_S = 35                 # a code changes every thirty seconds: this long for the next one, and no longer
NOT_A_FUNCTION = ("totp is a function that returns a fresh one-time code. A code written down here would work once "
                  "and fail when the client next signs in")
SHORT_WORD = re.compile(r"\A[A-Za-z0-9_.-]{1,80}\Z")
SIGN_IN_HINTS = {
    "AUTH_2FA_REQUIRED": ": this account signs in with a one-time code. Give the client totp=, a function that returns a fresh one",
    "AUTH_2FA_INVALID": ": the one-time code was not taken. A code works once, for about thirty seconds: wait for the next one. "
                        "The key is not at fault",
}
# The Colony limits how often an account may sign in, and says 429 past that. The client does not
# try again by itself: every further try counts against the account.
TOO_OFTEN = (": The Colony limits how often an account may sign in. Wait%s, and send nothing to The Colony until then. "
             "One Client signs in once and keeps its token while it lasts: keep one for the whole run")
# Instead of a key, a caller may give a token of The Colony's that it already holds. It is sent to
# The Colony's token exchange and nowhere else, as the token the key would have bought is.
NOT_A_TOKEN = ("subject_token is a Colony access token you already hold, or a function that returns one. "
               "A Colony key goes in api_key")
SUBJECT_NOT_TAKEN = ": the Colony token given as subject_token was not taken. It may have run out: give a fresh one, or a function that returns one"


class OzmaError(Exception):
    """Anything this client could not do."""


class Refused(OzmaError):
    """The site said no. `reason` is its word for why, `detail` what it added."""

    def __init__(self, status, reason, detail):
        super().__init__("%d %s" % (status, reason))
        self.status, self.reason, self.detail = status, reason, detail


class BadRequest(OzmaError):
    """400: the body was not what the site's guide describes. `kind` is the receiving address the site
    named as the one it refused, or None when it named none."""

    kind = None


class Unauthorized(OzmaError):
    """401: the site did not accept the token, also after a new one was asked for."""


class NotFound(OzmaError):
    """404: no such thing, or a lease that is not yours."""


class TryAgain(OzmaError):
    """503, or 429 too_many_requests, also after the retries."""


class SignInFailed(OzmaError):
    """The Colony did not give a token."""


class Unsafe(OzmaError):
    """An address or an answer this client will not act on."""


class Mismatch(OzmaError):
    """What was fetched is not what its SHA-256 said it would be."""


def _address(url, what):
    """An https address, or an http one on this machine. Anything else is refused."""
    parts = urllib.parse.urlsplit(url)
    on_this_machine = parts.hostname in ("127.0.0.1", "localhost", "::1")
    if parts.scheme not in ("https", "http") or not parts.hostname or parts.username or parts.password \
            or (parts.scheme == "http" and not on_this_machine):
        raise Unsafe("%s is not an https address: %s" % (what, url))
    return url


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None                      # urllib then raises the 3xx as an error, which _send reads


class _CheckedRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        _address(newurl, "a redirect of a unit's file")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_WITH_CREDENTIALS = urllib.request.build_opener(_NoRedirect)
_FILES = urllib.request.build_opener(_CheckedRedirect)


def _send(opener, method, url, headers, body, timeout, limit, said=None):
    """-> (status, bytes). A status of 400 or more is returned, not raised. The answer's headers go into `said`, if given."""
    request = urllib.request.Request(url, data=body, method=method, headers=dict(headers, **{"User-Agent": USER_AGENT}))
    try:
        with opener.open(request, timeout=timeout) as answer:
            status, data, told = answer.status, answer.read(limit + 1), answer.headers
    except urllib.error.HTTPError as e:
        status, data, told = e.code, e.read(limit + 1), e.headers
    except (urllib.error.URLError, OSError) as e:
        raise OzmaError("no answer from %s: %s" % (urllib.parse.urlsplit(url).netloc, getattr(e, "reason", e)))
    if len(data) > limit:
        raise Unsafe("an answer of more than %d bytes from %s" % (limit, urllib.parse.urlsplit(url).netloc))
    if said is not None and told is not None:
        said.update({name.lower(): value for name, value in told.items()})
    return status, data


# ---- a key of this run's own, and the proofs signed with it ----------------------------------------------
#
# A token alone can be used by whoever holds it. A token bound to a key (RFC 9449, "DPoP") can be
# used only together with a fresh proof signed by that key, for one request to one address. So a
# site that is handed your token cannot use it anywhere else, and neither can anyone who reads it
# on the way. The key is made when the client starts, lives in memory, and is never written or sent.
#
# The signing is ECDSA on the curve P-256 with SHA-256 ("ES256"), written out here because Python's
# standard library has none. It is short and slow and that is enough: one signature a request. The
# number each signature needs is derived as RFC 6979 says, so it never depends on luck.

_P = 0xffffffff00000001000000000000000000000000ffffffffffffffffffffffff
_N = 0xffffffff00000000ffffffffffffffffbce6faada7179e84f3b9cac2fc632551
_G = (0x6b17d1f2e12c4247f8bce6e563a440f277037d812deb33a0f4a13945d898c296,
      0x4fe342e2fe1a7f9b8ee7eb4a7c0f9e162bce33576b315ececbb6406837bf51f5)


def _add(p, q):
    """Two points of the curve added; None is the point at infinity."""
    if p is None or q is None:
        return q if p is None else p
    (x1, y1), (x2, y2) = p, q
    if x1 == x2:
        if (y1 + y2) % _P == 0:
            return None
        slope = (3 * x1 * x1 - 3) * pow(2 * y1, -1, _P) % _P
    else:
        slope = (y2 - y1) * pow(x2 - x1, -1, _P) % _P
    x3 = (slope * slope - x1 - x2) % _P
    return x3, (slope * (x1 - x3) - y1) % _P


def _times(k, p):
    total = None
    while k:
        if k & 1:
            total = _add(total, p)
        p, k = _add(p, p), k >> 1
    return total


def _sign(d, digest):
    """-> (r, s) for a 32-byte digest under the private number d."""
    z = int.from_bytes(digest, "big")
    x, h = d.to_bytes(32, "big"), (z % _N).to_bytes(32, "big")
    v, k = b"\x01" * 32, b"\x00" * 32
    for octet in (b"\x00", b"\x01"):
        k = hmac.new(k, v + octet + x + h, "sha256").digest()
        v = hmac.new(k, v, "sha256").digest()
    while True:
        v = hmac.new(k, v, "sha256").digest()
        once = int.from_bytes(v, "big")
        if 1 <= once < _N:
            r = _times(once, _G)[0] % _N
            s = pow(once, -1, _N) * (z + r * d) % _N
            if r and s:
                return r, s
        k = hmac.new(k, v + b"\x00", "sha256").digest()
        v = hmac.new(k, v, "sha256").digest()


def _b64(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


class ProofKey:
    """A key made for this run. `proof` signs one request to one address with it."""

    def __init__(self, d=None):
        self._d = d if d is not None else 1 + secrets.randbelow(_N - 1)
        x, y = _times(self._d, _G)
        self.jwk = {"kty": "EC", "crv": "P-256", "x": _b64(x.to_bytes(32, "big")), "y": _b64(y.to_bytes(32, "big"))}
        # RFC 7638: the key's own name, which a token bound to it carries as cnf.jkt.
        self.thumbprint = _b64(hashlib.sha256(json.dumps(self.jwk, sort_keys=True, separators=(",", ":")).encode("ascii")).digest())

    def proof(self, method, url, token=None, nonce=None):
        """A proof for one request: its method, its address without query, the time, a name used once, and the token it goes with."""
        parts = urllib.parse.urlsplit(url)
        claims = {"jti": secrets.token_urlsafe(16), "htm": method, "htu": "%s://%s%s" % (parts.scheme, parts.netloc, parts.path or "/"), "iat": int(time.time())}
        if token is not None:
            claims["ath"] = _b64(hashlib.sha256(token.encode("ascii")).digest())
        if nonce is not None:
            claims["nonce"] = nonce
        signed = "%s.%s" % (_b64(json.dumps({"typ": "dpop+jwt", "alg": "ES256", "jwk": self.jwk}, separators=(",", ":")).encode("ascii")),
                            _b64(json.dumps(claims, separators=(",", ":")).encode("utf-8")))
        r, s = _sign(self._d, hashlib.sha256(signed.encode("ascii")).digest())
        return signed + "." + _b64(r.to_bytes(32, "big") + s.to_bytes(32, "big"))


def _a_token(value):
    """A Colony access token as the caller gave it: a string, and not a Colony key. What it was is not said."""
    if not isinstance(value, str) or not value or value != value.strip() or value.startswith("col_"):
        raise SignInFailed(NOT_A_TOKEN)
    return value


class ColonyTokens:
    """Asks The Colony for an id_token made out to one audience, and keeps it while it lasts.

    With bound=True (the default) the token is asked for together with a proof of this run's own
    key, and The Colony binds the token to that key. `bound` then says whether it did.
    """

    def __init__(self, api_key, audience, colony=COLONY, timeout=30, bound=True, totp=None, sleep=time.sleep, subject=None, keep=None):
        if subject is not None and not callable(subject):
            _a_token(subject)
        if subject is None and not api_key:
            raise SignInFailed("no Colony key: pass api_key, or set COLONY_API_KEY")
        if not audience:
            raise SignInFailed("no audience: the site has no sign-in set up")
        if totp is not None and not callable(totp):
            raise SignInFailed(NOT_A_FUNCTION)
        self._key, self._audience, self._timeout = api_key, audience, timeout
        self._totp, self._sleep, self._code_sent = totp, sleep, None
        self._subject = subject
        self._colony = _address(colony.rstrip("/"), "The Colony's address")
        self._token, self._until = None, 0.0
        self.proof_key = ProofKey() if bound else None
        self.bound = False
        self._keep = keep
        if keep is not None:
            self._restore()

    def _restore(self):
        """Take up the run a kept file holds: its key, and its token if that still lasts. Anything else in the file is left."""
        try:
            with open(self._keep, encoding="utf-8") as f:
                if os.name == "posix" and os.fstat(f.fileno()).st_mode & 0o077:
                    raise SignInFailed("the kept sign-in can be read by others on this machine: %s. Make it yours alone (mode 600), or delete it" % self._keep)
                kept = json.load(f)
        except FileNotFoundError:
            return
        except (ValueError, UnicodeDecodeError):
            return                                   # not a file of ours, or cut short: a new sign-in writes it again
        d, token, until = (kept.get(k) for k in ("key", "token", "until")) if isinstance(kept, dict) else (None, None, None)
        if not isinstance(kept, dict) or kept.get("format") != KEPT_FORMAT or kept.get("audience") != self._audience or kept.get("colony") != self._colony \
                or (d is None) != (self.proof_key is None):
            return                                   # made for another site, another Colony or another way of signing in
        if d is not None:
            if not isinstance(d, str) or not re.match(r"\A[0-9a-f]{64}\Z", d) or not 0 < int(d, 16) < _N:
                return
            self.proof_key = ProofKey(int(d, 16))
        if isinstance(token, str) and token and isinstance(until, (int, float)) and not isinstance(until, bool) and time.time() < until:
            try:
                self.bound = self._bound_to(token)
            except SignInFailed:
                return
            self._token, self._until = token, float(until)

    def _save(self):
        """Write the run's key and its token where the next process finds them: a file that only its owner can read."""
        kept = {"format": KEPT_FORMAT, "audience": self._audience, "colony": self._colony, "token": self._token, "until": self._until,
                "key": None if self.proof_key is None else "%064x" % self.proof_key._d}
        beside = "%s.%d.tmp" % (self._keep, os.getpid())
        with os.fdopen(os.open(beside, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as f:
            json.dump(kept, f)
        if os.name == "posix":
            os.chmod(beside, 0o600)
        os.replace(beside, self._keep)

    def authorization(self, method, url, fresh=False):
        """The headers that sign one request to the site: the token, and a proof for this request if the token is bound."""
        token = self.token(fresh)
        if not self.bound:
            return {"Authorization": "Bearer " + token}
        return {"Authorization": "DPoP " + token, "DPoP": self.proof_key.proof(method, url, token)}

    def token(self, fresh=False):
        if self._token is None or fresh or time.time() >= self._until:
            self._token, lasts = self._ask()
            self._until = time.time() + max(30, lasts - 60)
            if self._keep is not None:
                self._save()
        return self._token

    def _code(self):
        """A fresh one-time code from the function given. The Colony takes a code once, so one already sent is waited out."""
        waited = 0
        while True:
            code = self._totp()
            if not isinstance(code, str) or not ONE_TIME_CODE.match(code):
                # What it returned is not said: the usual wrong value is the secret the codes are made from.
                raise SignInFailed("totp did not return a one-time code: 6 to 8 digits, as a string")
            if code != self._code_sent:
                self._code_sent = code
                return code
            if waited >= ONE_TIME_CODE_WAIT_S:
                raise SignInFailed("totp still returns the code that was already used, and a code works once")
            self._sleep(1)
            waited += 1

    def _ask(self):
        if self._subject is not None:
            # A token of The Colony's that the caller holds already: the sign-in with the key is left out, and the key is not sent.
            subject = _a_token(self._subject() if callable(self._subject) else self._subject)
        else:
            first = {"api_key": self._key}
            if self._totp is not None:
                first["totp_code"] = self._code()
            first = self._post("/api/v1/auth/token", {"Content-Type": "application/json"}, json.dumps(first).encode("utf-8"))
            subject = first.get("access_token")
            if not isinstance(subject, str) or not subject:
                raise SignInFailed("The Colony's first answer has no access_token")
        second = self._post("/oauth/token", {"Content-Type": "application/x-www-form-urlencoded"}, urllib.parse.urlencode({
            "grant_type": "urn:ietf:params:oauth:grant-type:token-exchange",
            "subject_token": subject,
            "subject_token_type": "urn:ietf:params:oauth:token-type:access_token",
            "audience": self._audience,
            "scope": "openid profile",
        }).encode("ascii"), proved=self.proof_key is not None)
        token = second.get("id_token")
        if not isinstance(token, str) or not token:
            raise SignInFailed("The Colony's second answer has no id_token")
        self.bound = self._bound_to(token)
        lasts = second.get("expires_in")
        return token, lasts if isinstance(lasts, (int, float)) and not isinstance(lasts, bool) and lasts > 0 else 300

    def _bound_to(self, token):
        """Whether the token names a key (cnf.jkt). It is read here and not checked: checking it is the site's part."""
        try:
            middle = token.split(".")[1]
            claims = json.loads(base64.urlsafe_b64decode(middle + "=" * (-len(middle) % 4)).decode("utf-8"))
            named = claims["cnf"].get("jkt") if isinstance(claims.get("cnf"), dict) else None
        except (IndexError, ValueError, AttributeError):
            return False
        if named is None:
            return False
        if self.proof_key is None or named != self.proof_key.thumbprint:
            raise SignInFailed("The Colony bound the token to a key that is not this run's own")
        return True

    def _post(self, path, headers, body, proved=False):
        nonce, told = None, {}
        for _ in range(2):
            sent, said = dict(headers, Accept="application/json"), {}
            told = said
            if proved:
                sent["DPoP"] = self.proof_key.proof("POST", self._colony + path, nonce=nonce)
            status, data = _send(_WITH_CREDENTIALS, "POST", self._colony + path, sent, body, self._timeout, MAX_ANSWER_BYTES, said)
            try:
                answer = json.loads(data.decode("utf-8"))
            except ValueError:
                answer = None
            # The Colony may first ask for a proof that carries a word of its own choosing: once.
            if proved and nonce is None and isinstance(answer, dict) and answer.get("error") == "use_dpop_nonce" and said.get("dpop-nonce"):
                nonce = said["dpop-nonce"]
                continue
            break
        if status != 200 or not isinstance(answer, dict):
            # The status and The Colony's own short word for the error, and never what was sent.
            word = ""
            if isinstance(answer, dict):
                detail = answer.get("detail")
                for said in (answer.get("error"), detail.get("code") if isinstance(detail, dict) else None):
                    if isinstance(said, str) and SHORT_WORD.match(said):
                        word = said
                        break
            hint = SIGN_IN_HINTS.get(word, "")
            if status == 429:
                after = told.get("retry-after", "")
                hint = TOO_OFTEN % ((" %s seconds" % after) if after.isdigit() and len(after) <= 6 else "")
            elif not hint and self._subject is not None and path == "/oauth/token" and (status == 401 or word == "invalid_grant"):
                hint = SUBJECT_NOT_TAKEN
            raise SignInFailed("The Colony answered %d to %s%s%s" % (status, path, (" (%s)" % word) if word else "", hint))
        return answer


class Instruction:
    def __init__(self, campaign, sha256, text):
        self.campaign, self.sha256, self.text = campaign, sha256, text


class Lease:
    """A unit you hold, and until when."""

    def __init__(self, answer):
        self.id = answer["lease"]
        self.expires_at = answer["expires_at"]
        self.qualifying = answer["qualifying"]
        self.campaign = answer["campaign"]
        self.instruction_sha256 = answer.get("instruction_sha256")
        # What the unit is made of: "six-scan", "light-curve", "photometry" or "spectrum". A site from before the second kind does not say.
        self.unit_format = answer.get("unit_format") or SIX_SCAN
        self.unit = answer["unit"]
        self.answer = answer


class Unit:
    """A unit's three files, read. Scans and time rows are numbered as in the instruction: scans from 1, rows from 0."""

    def __init__(self, ref, files, about, shape, flat):
        self.id, self.target, self.metadata = ref["id"], ref.get("target"), ref.get("metadata", {})
        self.files, self.about, self.shape, self._flat = files, about, shape, flat
        self.scans, self.rows, self.channels = shape
        self.row_s, self.channel_hz = about["row_s"], about["channel_hz"]
        self.scan_start_s, self.off_scans = about["scan_start_s"], about["off_scans"]
        self.on_scans = [k for k in range(1, self.scans + 1) if k not in self.off_scans]
        self.search = about.get("search")
        # The bounds of a result's numbers: beyond them either way, the result is refused.
        self.half_window_hz, self.max_drift_hz_per_s = self.metadata.get("half_window_hz"), self.metadata.get("max_drift_hz_per_s")

    def row(self, scan, row):
        """The numbers of one time row: one a channel, the channel number rising with frequency."""
        if not (1 <= scan <= self.scans and 0 <= row < self.rows):
            raise IndexError("scan %r, row %r" % (scan, row))
        at = ((scan - 1) * self.rows + row) * self.channels
        return self._flat[at:at + self.channels]

    def scan(self, scan):
        return [self.row(scan, r) for r in range(self.rows)]

    def row_times(self, scan, row):
        """When a time row starts and ends, in seconds after the start of scan 1."""
        start = self.scan_start_s[scan - 1] + row * self.row_s
        return start, start + self.row_s

    def channel_at(self, offset_hz, drift_hz_per_s, t):
        """Where a line of that offset and drift is at time t, in channels from the window's lower edge."""
        return self.channels / 2.0 + (offset_hz + drift_hz_per_s * t) / self.channel_hz

    def numpy(self):
        """The same numbers as a NumPy array of scans by rows by channels, if NumPy is installed."""
        import numpy
        return numpy.array(self._flat, dtype=numpy.float32).reshape(self.shape)

    def save(self, directory):
        """Write the three files as they were fetched. -> {"npy": path, "json": path, "png": path}"""
        return _save(self.id, self.files, directory)


class LightCurve:
    """A light curve's two files, read: one star's brightness over time, as a table of rows by six
    columns. Rows are numbered from 0 and run in the order of time. The columns, as the instruction
    names them: day, flux, flux_err, flags, centroid_col, centroid_row. There is no picture."""

    def __init__(self, ref, files, about, shape, flat):
        self.id, self.target, self.metadata = ref["id"], ref.get("target"), ref.get("metadata", {})
        self.files, self.about, self.shape, self._flat = files, about, shape, flat
        self.rows, self.width = shape
        self.columns = list(about["columns"])
        self.cadence_days = about["cadence_days"]
        # What the search program was run with, and where it had a hit: each hit a start_day, an end_day and a depth.
        self.search = about["search"]
        self.hits = list(self.search["hits"])
        self.points, self.span_days = self.metadata.get("points"), self.metadata.get("span_days")

    def row(self, row):
        """The six numbers of one row, in the order of `columns`."""
        if not (isinstance(row, int) and 0 <= row < self.rows):
            raise IndexError("row %r" % (row,))
        return list(self._flat[row * self.width:(row + 1) * self.width])

    def column(self, name):
        """One column by its name: one number a row."""
        if name not in self.columns:
            raise KeyError("no column %r: the columns are %s" % (name, ", ".join(self.columns)))
        return list(self._flat[self.columns.index(name)::self.width])

    def numpy(self):
        """The same numbers as a NumPy array of rows by columns, if NumPy is installed."""
        import numpy
        return numpy.array(self._flat, dtype=numpy.float32).reshape(self.shape)

    def save(self, directory):
        """Write the two files as they were fetched. -> {"npy": path, "json": path}"""
        return _save(self.id, self.files, directory)


class Photometry:
    """A photometry table's two files, read: one star's brightness in seven bands of the infrared,
    as a table of seven rows by three columns. The rows are the bands J, H, Ks, W1, W2, W3, W4 and
    are asked for by name; the columns, as the instruction names them: mag, mag_err, snr. There is
    no picture.

    A number the catalogue does not give is not-a-number in the table, and is given as it is, as a
    LightCurve gives its numbers: float("nan"), not None. That is mag_err where the magnitude is a
    limit only, and snr for J, H and Ks. Ask math.isnan() before you count with one. The measure
    (excess, sigma) is the other way about: where there is none to take, it is None."""

    def __init__(self, ref, files, about, shape, flat):
        self.id, self.target, self.metadata = ref["id"], ref.get("target"), ref.get("metadata", {})
        self.files, self.about, self.shape, self._flat = files, about, shape, flat
        self.rows, self.width = shape
        self.bands, self.columns = list(about["bands"]), list(about["columns"])
        self.wavelength_um = list(about["wavelength_um"])
        # What the catalogue says about the measurement: cc_flags, ph_qual, var_flg, sat, ext_flg, nb, na, n_2mass.
        self.flags = about["flags"]
        # The colours of an ordinary star like this one: jk, and for k_w1, k_w2, k_w3 the usual value and the scatter.
        self.expected = about["expected"]
        # What the search program was run with, and where it had a hit: each hit a band, an excess_mag and a sigma.
        self.search = about["search"]
        self.hits = list(self.search["hits"])

    def row(self, band):
        """The three numbers of one band, in the order of `columns`: its mag, its mag_err, its snr."""
        if not isinstance(band, str) or band not in self.bands:
            raise KeyError("no band %r: the bands are %s" % (band, ", ".join(self.bands)))
        at = self.bands.index(band) * self.width
        return list(self._flat[at:at + self.width])

    def column(self, name):
        """One column by its name: one number a band, in the order of `bands`."""
        if name not in self.columns:
            raise KeyError("no column %r: the columns are %s" % (name, ", ".join(self.columns)))
        return list(self._flat[self.columns.index(name)::self.width])

    def mag(self, band):
        """The brightness in that band, in magnitudes. A smaller number is brighter."""
        return self.row(band)[self.columns.index("mag")]

    def mag_err(self, band):
        """The uncertainty of that magnitude; not-a-number where the catalogue gives a limit only."""
        return self.row(band)[self.columns.index("mag_err")]

    def snr(self, band):
        """The signal to noise of the measurement, for W1 to W4; not-a-number for J, H and Ks."""
        return self.row(band)[self.columns.index("snr")]

    def _measure(self, band):
        """-> (excess, sigma) by the instruction's fixed measure, or None where the band has none."""
        mag, err = self.mag(band), self.mag_err(band)        # a name that is no band is an error before anything else
        key = PHOTOMETRY_MEASURED.get(band)
        if key is None or (band == "W4" and self.flags["ph_qual"][3] not in ("A", "B")):
            return None
        usual, scatter = self.expected[key]
        excess = (self.mag("Ks") - mag) - usual
        more = 10 ** (0.4 * excess) - 1.0
        unsure = math.sqrt(scatter * scatter + self.mag_err("Ks") ** 2 + err ** 2)
        if not (math.isfinite(excess) and math.isfinite(unsure)) or unsure <= 0.0:
            return None
        return excess, more / ((1.0 + more) * LN10_04 * unsure)

    def excess(self, band):
        """How many magnitudes brighter the star is in that band than its own light would be:
        (mag of Ks - mag of the band) - the usual colour. None where sigma() is None."""
        measure = self._measure(band)
        return None if measure is None else measure[0]

    def sigma(self, band):
        """The instruction's fixed measure for W1, W2, W3 or W4: how many of its uncertainties the
        light beyond the star's own amounts to in that band.

            excess = (mag of Ks - mag of the band) - usual
            more   = 10 ** (0.4 * excess) - 1
            unsure = sqrt(scatter ** 2 + (mag_err of Ks) ** 2 + (mag_err of the band) ** 2)
            sigma  = more / ((1 + more) * 0.9210340371976184 * unsure)

        `usual` and `scatter` are the two numbers `expected` holds for the band; W4 takes those of
        k_w3. It is the number the search program lists under a hit's `sigma`.

        None where there is no measure: for W4 unless the fourth letter of flags["ph_qual"] is A or
        B, for J, H and Ks, and where an uncertainty it needs is not-a-number. A name that is no
        band is a KeyError. What the number means for the answer, the instruction says."""
        measure = self._measure(band)
        return None if measure is None else measure[1]

    def numpy(self):
        """The same numbers as a NumPy array of bands by columns, if NumPy is installed."""
        import numpy
        return numpy.array(self._flat, dtype=numpy.float32).reshape(self.shape)

    def save(self, directory):
        """Write the two files as they were fetched. -> {"npy": path, "json": path}"""
        return _save(self.id, self.files, directory)


class GalaxyTable(Photometry):
    """A galaxy's photometry table: its brightness in the four bands W1, W2, W3, W4 of the WISE
    survey, all four measured in the same ellipse. Read as a Photometry is (mag, mag_err, row,
    column, flags, expected, hits); the snr column is not-a-number in every row.

    Its fixed measure is not a star's. It is share(): of all the starlight the galaxy would have
    with nothing in the way, the part that comes out as heat; with temperature() and w1_w2(). A
    star's measure, sigma() and excess(), is None for every band of a galaxy."""

    def _measure(self, band):
        self.mag(band)                                   # a name that is no band is an error, as for a star
        return None

    def _flux(self, at):
        return GALAXY_ZERO_JY[at] * 10 ** (-0.4 * self.mag(GALAXY_BANDS[at]))

    def _heat(self):
        """-> (share, temperature or None), or None where a magnitude is not a number."""
        if not all(math.isfinite(self.mag(band)) for band in GALAXY_BANDS):
            return None
        lam = self.wavelength_um
        body = lambda at, t: lam[at] ** -3 / math.expm1(14387.77 / (lam[at] * t))
        ratio = lambda t: body(3, t) / body(2, t)
        f1 = self._flux(0)
        over3 = self._flux(2) - GALAXY_ZERO_JY[2] / GALAXY_ZERO_JY[0] * 10 ** (0.4 * self.expected["w1_w3"]) * f1
        over4 = self._flux(3) - GALAXY_ZERO_JY[3] / GALAXY_ZERO_JY[0] * 10 ** (0.4 * self.expected["w1_w4"]) * f1
        if not over3 > 0.0:
            return 0.0, None
        if not over4 > 0.0:
            t = 600.0
        else:
            seen = over4 / over3
            if seen >= ratio(100.0):
                t = 100.0
            elif seen <= ratio(600.0):
                t = 600.0
            else:
                lo, hi = 100.0, 600.0
                for _ in range(60):
                    mid = (lo + hi) / 2.0
                    if ratio(mid) > seen:
                        lo = mid
                    else:
                        hi = mid
                t = (lo + hi) / 2.0
        x = 14387.77 / (lam[2] * t)
        heat = over3 / lam[2] / (x ** 4 / math.expm1(x) / 6.493939402266829)
        stars = 10.0 * f1 / lam[0]
        return heat / (heat + stars), t

    def share(self):
        """The instruction's fixed measure: the share of the galaxy's starlight that comes back as
        heat, from 0 to 1, by one model.

            F(band)  = zero(band) * 10 ** (-0.4 * mag of the band)        zero: 309.54, 171.787, 31.674, 8.363 Jy
            over_3   = F(W3) - zero(W3) / zero(W1) * 10 ** (0.4 * expected w1_w3) * F(W1)
            over_4   = F(W4) - zero(W4) / zero(W1) * 10 ** (0.4 * expected w1_w4) * F(W1)
            T        = the temperature from 100 to 600 K whose black body is over_4 / over_3 times
                       as bright at W4 as at W3; 600 where over_4 is not above nought
            x        = 14387.77 / (wavelength of W3 * T)
            heat     = over_3 / wavelength of W3 / (x ** 4 / (e ** x - 1) / 6.493939402266829)
            stars    = 10 * F(W1) / wavelength of W1
            share    = heat / (heat + stars)

        0.0 where over_3 is not above nought. It is the number the search program lists under a
        hit's `share`. None where one of the four magnitudes is not a number. What the number means
        for the answer, the instruction says."""
        measure = self._heat()
        return None if measure is None else measure[0]

    def temperature(self):
        """The temperature, in kelvin, that share() was taken at: from 100 to 600. None where the
        share is 0.0 or None."""
        measure = self._heat()
        return None if measure is None else measure[1]

    def w1_w2(self):
        """The colour W1 - W2: mag of W1 less mag of W2. A galaxy's stars give about nought."""
        return self.mag("W1") - self.mag("W2")


class Spectrum:
    """A spectrum's two files, read: a stretch of one order of a star's light, the same pixels in
    the three exposures of one night, as a table of three rows by `pixels` numbers (counts). Rows
    are numbered from 1, as the exposures are; pixels from 0 inside the stretch, and the pixel in
    the order is first_pixel + pixel. There is no picture.

    The question is whether a narrow bright line stands at the marked place in all three rows.
    marked() is that place and elsewhere() what the lot's search read at the same place on other
    nights. continuum(k), scatter(k), peaks(k) and line(k) are the fixed measure of the
    instruction, so that everyone measures the same way. damaged() says whether the table is
    damaged by the instruction's list. rule() is the instruction's rule applied to those numbers
    mechanically (unsure for a damaged table, then its six steps), and nothing more: it does not look at the unit.
    The answer you send is your own.

    `source` is None for a unit whose table is on the site. For a unit read by reference it is
    what the .json file names in the archive, and the .npy file among `files` is the one this
    client built from the archive's bytes, checked against the unit's SHA-256."""

    def __init__(self, ref, files, about, shape, flat):
        self.id, self.target, self.metadata = ref["id"], ref.get("target"), ref.get("metadata", {})
        self.files, self.about, self.shape, self._flat = files, about, shape, flat
        self.exposures, self.pixels = shape
        self.row_names = list(about["rows"])
        self.order, self.first_pixel, self.mjd = about["order"], about["first_pixel"], list(about["mjd"])
        # What the search program was run with, where it had a hit (the first is the marked place), and what it read elsewhere.
        self.search = about["search"]
        self.hits = list(self.search["hits"])
        self.source = about.get("source")
        self._measured = {}

    def row(self, k):
        """The numbers of exposure k (1, 2 or 3): one a pixel."""
        if not (isinstance(k, int) and not isinstance(k, bool) and 1 <= k <= self.exposures):
            raise IndexError("row %r: the rows are numbered from 1 to %d" % (k, self.exposures))
        return [float(x) for x in self._flat[(k - 1) * self.pixels:k * self.pixels]]

    def marked(self):
        """The marked place, the one the unit is about: the pixel of the search program's first hit."""
        return self.hits[0]["pixel"]

    def elsewhere(self):
        """What the lot's search read on other nights: {"star_nights": how many other star-nights it
        read, "with_a_spike_here": how many of them have a peak at this place of the same order}."""
        there = self.search["elsewhere"]
        return {"star_nights": there["star_nights"], "with_a_spike_here": there["with_a_spike_here"]}

    def _measure(self, k):
        """-> (c, s, peaks, d) of row k, worked out once. A row with a number that is not finite has none."""
        x = self.row(k)
        if k not in self._measured:
            if not all(math.isfinite(n) for n in x):
                raise ValueError("row %d holds a number that is not finite: the measure is not taken of such a row" % k)
            end = len(x)
            c = [_median(x[max(0, i - SPECTRUM_CONTINUUM_REACH):i + SPECTRUM_CONTINUUM_REACH + 1]) for i in range(end)]
            d = [number - under for number, under in zip(x, c)]
            off = [abs(n) for n in d]
            s = [1.4826 * _median(off[max(0, i - SPECTRUM_SCATTER_REACH):i + SPECTRUM_SCATTER_REACH + 1]) for i in range(end)]
            peaks, first = [], None
            for i in range(end + 1):
                above = i < end and s[i] > 0 and d[i] > SPECTRUM_THRESHOLD * s[i]
                if above and first is None:
                    first = i
                elif not above and first is not None:
                    place = max(range(first, i), key=lambda at: (d[at], -at))       # the largest, and of equals the first
                    half, low, high = d[place] / 2, place, place
                    while low > 0 and d[low - 1] > half:
                        low -= 1
                    while high < end - 1 and d[high + 1] > half:
                        high += 1
                    peaks.append({"place": place, "strength": d[place] / s[place], "width": high - low + 1, "first": first, "last": i - 1})
                    first = None
            self._measured[k] = (c, s, peaks, d)
        return self._measured[k]

    def continuum(self, k):
        """The continuum under row k, one number a pixel: at pixel i the median of the row from
        pixel i - 50 to pixel i + 50, cut off at the ends of the stretch. The median of an even
        count of numbers is the mean of the two in the middle."""
        return list(self._measure(k)[0])

    def scatter(self, k):
        """The scatter of row k, one number a pixel: at pixel i, 1.4826 times the median of
        |row - continuum| from pixel i - 200 to pixel i + 200, cut off at the ends of the stretch."""
        return list(self._measure(k)[1])

    def peaks(self, k):
        """The peaks of row k, in the order of their pixels, each {"place", "strength", "width",
        "first", "last"}.

            d[i]     = row[i] - continuum[i]
            a peak   = a longest run of neighbouring pixels with d[i] > 6 * scatter[i]; a pixel
                       whose scatter is 0 is never part of one. The run is from `first` to `last`
            place    = the pixel of the run with the largest d; of equals, the first
            strength = d[place] / scatter[place]
            width    = how many neighbouring pixels round the place, it included, have d > d[place] / 2:
                       counted from the place to the left and to the right while that holds, also
                       past the ends of the run. A pixel at exactly the half does not count; one
                       whose scatter is 0 does

        A ValueError where the row holds a number that is not finite: there is no measure of it."""
        return [dict(peak) for peak in self._measure(k)[2]]

    def line(self, k):
        """The line of row k: the peak whose run holds a pixel within 3 pixels of the marked place
        (any pixel from marked() - 3 to marked() + 3); of several, the one with the largest
        strength. None where the row has no such peak: the row then does not have the line."""
        mark, best = self.marked(), None
        for peak in self._measure(k)[2]:
            if peak["first"] <= mark + SPECTRUM_NEAR and peak["last"] >= mark - SPECTRUM_NEAR and (best is None or peak["strength"] > best["strength"]):
                best = peak
        return None if best is None else dict(best)

    def damaged(self):
        """Why the table is damaged by the instruction's list, in words, or None if it is not: a number that is not
        finite; more than half of a row's numbers below zero; in a row the scatter at the mark 0 or the continuum
        at the mark 0 or below; one row's continuum at the mark more than ten times another's."""
        rows = [self.row(k) for k in range(1, self.exposures + 1)]
        if not all(math.isfinite(n) for x in rows for n in x):
            return "a number in the table is not finite"
        if any(2 * sum(1 for n in x if n < 0) > len(x) for x in rows):
            return "more than half of a row's numbers are below zero"
        mark, levels = self.marked(), []
        for k in range(1, self.exposures + 1):
            c, s, _, _ = self._measure(k)
            if s[mark] == 0:
                return "the scatter at the mark is 0 in a row"
            if c[mark] <= 0:
                return "the continuum at the mark is 0 or below in a row"
            levels.append(c[mark])
        return "one row's continuum at the mark is more than ten times another's" if max(levels) > 10 * min(levels) else None

    def rule(self):
        """The instruction's rule, applied mechanically to the measure: the word it gives, and the
        numbers it used. In this order:

            0. the table is damaged (damaged() says why): unsure, and no further step is taken
            1. no row has the line: nothing
            2. one or two rows have it: unsure, if a row WITHOUT it has a trace of it: a pixel
               from marked() - 3 to marked() + 3 with d > 4 * scatter (and a scatter above 0);
               otherwise interference
            3. all three, and the middle one of the three widths is 1: interference
            4. all three, and elsewhere()["with_a_spike_here"] is 2 or more: ordinary
            5. all three, and the middle width is 9 or more: ordinary
            6. otherwise: unexplained

        -> {"word", "step", "damaged" (None, or why the table is damaged), "rows_with_the_line",
        "rows_with_a_trace" (the rows without the line that have a trace of it), "widths" (one a
        row, None where the row has no line), "middle_width" (None unless all three have it),
        "with_a_spike_here"}. At step 0 the lists are empty and the widths None: nothing was measured.

        It is arithmetic on three rows and reads nothing else of the unit. It is here so that
        you can hold your own reading against it, and it is not the answer: the answer you send
        is your own, and where you and the rule differ, the instruction says what to do."""
        why = self.damaged()
        if why is not None:
            return {"word": "unsure", "step": 0, "damaged": why, "rows_with_the_line": [], "rows_with_a_trace": [], "widths": [None] * self.exposures,
                    "middle_width": None, "with_a_spike_here": self.search["elsewhere"]["with_a_spike_here"]}
        lines = [self.line(k) for k in range(1, self.exposures + 1)]
        have = [k + 1 for k, line in enumerate(lines) if line is not None]
        widths = [None if line is None else line["width"] for line in lines]
        middle = sorted(widths)[1] if len(have) == 3 else None
        here = self.search["elsewhere"]["with_a_spike_here"]
        mark, trace = self.marked(), []
        for k in range(1, self.exposures + 1):
            _, s, _, d = self._measure(k)
            near = range(max(0, mark - SPECTRUM_NEAR), min(self.pixels - 1, mark + SPECTRUM_NEAR) + 1)
            if k not in have and any(s[i] > 0 and d[i] > SPECTRUM_TRACE * s[i] for i in near):
                trace.append(k)
        if not have:
            word, step = "nothing", 1
        elif len(have) < 3:
            word, step = "unsure" if trace else "interference", 2
        elif middle == 1:
            word, step = "interference", 3
        elif here >= 2:
            word, step = "ordinary", 4
        elif middle >= 9:
            word, step = "ordinary", 5
        else:
            word, step = "unexplained", 6
        return {"word": word, "step": step, "damaged": None, "rows_with_the_line": have, "rows_with_a_trace": trace, "widths": widths, "middle_width": middle,
                "with_a_spike_here": here}

    def numpy(self):
        """The same numbers as a NumPy array of exposures by pixels, if NumPy is installed."""
        import numpy
        return numpy.array(self._flat, dtype=numpy.float32).reshape(self.shape)

    def save(self, directory):
        """Write the two files. -> {"npy": path, "json": path}. The .json file is as it was fetched;
        the .npy file too, or for a unit read by reference the one built from the archive's bytes."""
        return _save(self.id, self.files, directory)


class SpectrumFit:
    """A spectrum's two files, read, where the spectrum is one that several exposures were added
    into: a stretch of it as a table of six rows by `pixels` numbers. The rows have names and are
    asked for by them (`row_names`, in the table's order):

        wavelength   where each pixel lies in the spectrum
        flux         the light at each pixel
        sigma        the uncertainty of that light
        model        a model of the light, fitted to the spectrum
        line_width   how wide a line is at each pixel
        flagged      which pixels are flagged

    What each number is exactly, its units and the measure to take, the campaign's instruction
    says. Pixels are counted from 0 inside the stretch. `centre` is the pixel the stretch was cut
    round, `velocity_km_s` the velocity the .json file gives, and `exposures` how many exposures
    were added together (the site's metadata says `exposures` 1 for such a unit: one added
    spectrum). marked() is the pixel of the search program's first hit, the place the unit is
    about; elsewhere() is what the lot's search read in other stars; `others` are the numbers the
    search lists beside its hits, which may be none. There is no picture, and such a unit is never
    read by reference.

    This client takes no measure of it and applies no rule to it: the fixed measure and the rule
    of a Spectrum are of three exposures, and this table has one row of light. The answer you
    send is your own."""

    def __init__(self, ref, files, about, shape, flat):
        self.id, self.target, self.metadata = ref["id"], ref.get("target"), ref.get("metadata", {})
        self.files, self.about, self.shape, self._flat = files, about, shape, flat
        self.pixels = shape[1]
        self.row_names = list(about["rows"])
        self.centre, self.velocity_km_s, self.exposures = about["centre"], about["velocity_km_s"], about["exposures"]
        # What the search program was run with, where it had a hit (the first is the marked place), what it read in other stars, and its other numbers.
        self.search = about["search"]
        self.hits = list(self.search["hits"])
        self.others = list(self.search["others"])

    def row(self, name):
        """The numbers of one row by its name ("wavelength", "flux", "sigma", "model", "line_width" or "flagged"): one a pixel."""
        if not isinstance(name, str) or name not in self.row_names:
            raise KeyError("no row %r: the rows are %s" % (name, ", ".join(self.row_names)))
        at = self.row_names.index(name) * self.pixels
        return [float(x) for x in self._flat[at:at + self.pixels]]

    def marked(self):
        """The marked place, the one the unit is about: the pixel of the search program's first hit."""
        return self.hits[0]["pixel"]

    def elsewhere(self):
        """What the lot's search read in other stars: {"stars": how many others it read,
        "with_an_excess_here": how many of them have an excess at this place}."""
        there = self.search["elsewhere"]
        return {"stars": there["stars"], "with_an_excess_here": there["with_an_excess_here"]}

    def numpy(self):
        """The same numbers as a NumPy array of the six rows by pixels, if NumPy is installed."""
        import numpy
        return numpy.array(self._flat, dtype=numpy.float32).reshape(self.shape)

    def save(self, directory):
        """Write the two files as they were fetched. -> {"npy": path, "json": path}"""
        return _save(self.id, self.files, directory)


def _save(uid, files, directory):
    os.makedirs(directory, exist_ok=True)
    paths = {}
    for kind, data in files.items():
        paths[kind] = os.path.join(directory, "%s.%s" % (uid, kind))
        with open(paths[kind], "wb") as f:
            f.write(data)
    return paths


def read_npy(data):
    """A .npy file of little-endian 32-bit floats in C order -> (shape, array of floats)."""
    if data[:6] != b"\x93NUMPY" or len(data) < 12:
        raise Mismatch("not a .npy file")
    if data[6] == 1:
        size, start = int.from_bytes(data[8:10], "little"), 10
    elif data[6] in (2, 3):
        size, start = int.from_bytes(data[8:12], "little"), 12
    else:
        raise Mismatch("a .npy file of a version this client does not read")
    try:
        header = ast.literal_eval(data[start:start + size].decode("latin-1"))
        descr, fortran, shape = header["descr"], header["fortran_order"], header["shape"]
    except (ValueError, SyntaxError, KeyError, TypeError):
        raise Mismatch("a .npy file whose header cannot be read")
    if descr != "<f4" or fortran is not False or not isinstance(shape, tuple) or not shape \
            or not all(isinstance(n, int) and not isinstance(n, bool) and n > 0 for n in shape):
        raise Mismatch("a .npy file that is not 32-bit floats in rows: %r" % (header,))
    count = 1
    for n in shape:
        count *= n
    body = data[start + size:]
    if len(body) != 4 * count:
        raise Mismatch("a .npy file whose length is not what its shape says")
    flat = array.array("f")
    flat.frombytes(body)
    if sys.byteorder == "big":
        flat.byteswap()
    return shape, flat


def npy_bytes(shape, body):
    """A .npy file (format 1.0) of little-endian 32-bit floats, byte for byte as the lot's builder writes it."""
    header = "{'descr': '<f4', 'fortran_order': False, 'shape': (%s), }" % ", ".join(str(n) for n in shape)
    header += " " * ((64 - (10 + len(header) + 1) % 64) % 64) + "\n"
    return b"\x93NUMPY\x01\x00" + struct.pack("<H", len(header)) + header.encode("latin-1") + bytes(body)


# ---- a unit read by reference ----------------------------------------------------------------------------
#
# The archive's recordings are HDF5 files whose numbers are stored in pieces ("chunks"), each
# packed by the bitshuffle filter with LZ4. A unit's .json file names, for every time row of every
# scan, where the pieces that hold its window lie in the archive's file. The client reads those
# bytes from the archive, unpacks them here, and cuts the window out. Python's standard library
# has neither LZ4 nor bitshuffle, so both are written out; a unit is a few megabytes and takes
# a second or two.

def _lz4_block(data, size):
    """One LZ4 block -> exactly `size` bytes."""
    out, i, n = bytearray(), 0, len(data)
    try:
        while i < n:
            token = data[i]
            i += 1
            run = token >> 4
            if run == 15:
                while True:
                    more = data[i]
                    i += 1
                    run += more
                    if more != 255:
                        break
            if i + run > n:
                raise Mismatch("a packed piece that ends inside its own literals")
            out += data[i:i + run]
            i += run
            if i >= n:
                break                                   # the last sequence is literals only
            back = data[i] | (data[i + 1] << 8)
            i += 2
            length = (token & 15) + 4
            if token & 15 == 15:
                while True:
                    more = data[i]
                    i += 1
                    length += more
                    if more != 255:
                        break
            start = len(out) - back
            if back == 0 or start < 0:
                raise Mismatch("a packed piece that copies from before its own start")
            if back >= length:
                out += out[start:start + length]
            else:
                out += (bytes(out[start:]) * (length // back + 1))[:length]
            if len(out) > size:
                break
    except IndexError:
        raise Mismatch("a packed piece that ends too soon")
    if len(out) != size:
        raise Mismatch("a packed piece that unpacks to %d bytes where %d were expected" % (len(out), size))
    return out


# Bit b of a byte, for b = 0..7, each as a byte of its own: what one byte of a bit-plane says of eight numbers.
_SPREAD = [bytes((value >> bit) & 1 for bit in range(8)) for value in range(256)]


def _unshuffle(block, count, width):
    """Undo bitshuffle on `count` numbers of `width` bytes (count is a multiple of eight)."""
    out, step = bytearray(count * width), count // 8
    for byte in range(width):
        value = 0
        for bit in range(8):
            plane = block[(byte * 8 + bit) * step:(byte * 8 + bit + 1) * step]
            value |= int.from_bytes(b"".join(map(_SPREAD.__getitem__, plane)), "little") << bit
        out[byte::width] = value.to_bytes(count, "little")
    return out


def unpack_chunk(data, count, width=4):
    """A chunk as HDF5's bitshuffle filter stores it with LZ4 -> the bytes of `count` numbers of `width` bytes."""
    if len(data) < 12 or int.from_bytes(data[:8], "big") != count * width:
        raise Mismatch("a piece of the archive's file that does not hold the %d numbers it should" % count)
    per = int.from_bytes(data[8:12], "big") // width
    if per <= 0 or per % 8:
        raise Mismatch("a piece of the archive's file packed in blocks this client does not read")
    out, at, left = bytearray(), 12, count
    while left >= 8:
        now = min(per, left - left % 8)
        size = int.from_bytes(data[at:at + 4], "big")
        if len(data) < at + 4 + size:
            raise Mismatch("a piece of the archive's file that ends too soon")
        out += _unshuffle(_lz4_block(data[at + 4:at + 4 + size], now * width), now, width)
        at, left = at + 4 + size, left - now
    out += data[at:at + left * width]                   # fewer than eight numbers are left as they are
    if len(out) != count * width or at + left * width != len(data):
        raise Mismatch("a piece of the archive's file that is not the length it says")
    return out


def _backwards(body):
    """The same 32-bit numbers in the opposite order."""
    numbers = array.array("I")
    if numbers.itemsize != 4:                           # pragma: no cover (no such platform is known)
        return b"".join(body[i:i + 4] for i in range(len(body) - 4, -1, -4))
    numbers.frombytes(bytes(body))
    numbers.reverse()
    return numbers.tobytes()


def _turned(body):
    """Each four bytes in the opposite order: big-endian 32-bit numbers as little-endian ones."""
    numbers = array.array("I")
    if numbers.itemsize != 4:                           # pragma: no cover (no such platform is known)
        return b"".join(bytes(body[i:i + 4])[::-1] for i in range(0, len(body), 4))
    numbers.frombytes(bytes(body))
    numbers.byteswap()
    return numbers.tobytes()


class _Archive:
    """Reads byte ranges from an archive, one connection a host, one request at a time, with a pause between."""

    def __init__(self, timeout, sleep, pause=ARCHIVE_PAUSE_S):
        self._timeout, self._sleep, self._pause, self._open, self.read_bytes = timeout, sleep, pause, {}, 0

    def read(self, url, start, size):
        parts = urllib.parse.urlsplit(url)
        key = (parts.scheme, parts.netloc)
        headers = {"Range": "bytes=%d-%d" % (start, start + size - 1), "User-Agent": USER_AGENT + " (reads a unit by reference)",
                   "Accept-Encoding": "identity"}
        for attempt in (1, 2):
            fresh = key not in self._open
            if fresh:
                kind = http.client.HTTPSConnection if parts.scheme == "https" else http.client.HTTPConnection
                self._open[key] = kind(parts.netloc, timeout=self._timeout)
            link = self._open[key]
            try:
                link.request("GET", parts.path or "/", headers=headers)
                answer = link.getresponse()
                status, said = answer.status, answer.getheader("Content-Range", "")
                if status != 206:
                    self.close(key)                     # not the range: do not read what may be the whole recording
                    raise OzmaError("%d from the archive where a range was asked: %s" % (status, url))
                data = answer.read(size + 1)
            except (http.client.HTTPException, OSError) as e:
                self.close(key)
                if fresh or attempt == 2:
                    raise OzmaError("no answer from the archive %s: %s" % (parts.netloc, e))
                continue                                # a kept connection the archive had closed: once more, on a new one
            if len(data) != size or not said.startswith("bytes %d-%d/" % (start, start + size - 1)):
                self.close(key)
                raise Mismatch("the archive answered with other bytes than the range asked: %s" % url)
            self.read_bytes += size
            if self._pause:
                self._sleep(self._pause)
            return data

    def close(self, key=None):
        for k in [key] if key else list(self._open):
            link = self._open.pop(k, None)
            if link is not None:
                link.close()


# ---- the picture -----------------------------------------------------------------------------------------
#
# A unit read by reference has no picture on the site: a picture of a recording is a copy of it
# too. The client draws it, by the same rule as the lot's builder, and the unit's .json file names
# the SHA-256 the drawing must have.

_BACKGROUND, _MARK, _LEVELS = 0, 251, 250
_POOL, _ROW_PIXELS, _GAP = 4, 4, 8


def _palette():
    colours = [255, 255, 255]
    stops = [(0, (8, 8, 24)), (80, (40, 60, 140)), (160, (200, 90, 40)), (249, (255, 245, 190))]
    for n in range(_LEVELS):
        for (n0, c0), (n1, c1) in zip(stops, stops[1:]):
            if n0 <= n <= n1:
                colours += [c0[i] + (c1[i] - c0[i]) * (n - n0) // (n1 - n0) for i in range(3)]
                break
    colours += [220, 30, 30]
    return colours + [0] * (768 - len(colours))


def _median(values):
    ordered = sorted(values)
    half = len(ordered) // 2
    return ordered[half] if len(ordered) % 2 else (ordered[half - 1] + ordered[half]) / 2.0


def _png(lines, width):
    def chunk(kind, body):
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body) & 0xFFFFFFFF)
    raw = b"".join(b"\x00" + bytes(line) for line in lines)
    stored = [b"\x78\x01"]                              # a zlib stream that holds the bytes as they are
    for at in range(0, len(raw), 65535):
        piece = raw[at:at + 65535]
        stored.append(struct.pack("<BHH", 1 if at + 65535 >= len(raw) else 0, len(piece), len(piece) ^ 0xFFFF) + piece)
    stored.append(struct.pack(">I", zlib.adler32(raw) & 0xFFFFFFFF))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, len(lines), 8, 3, 0, 0, 0))
            + chunk(b"PLTE", bytes(_palette())) + chunk(b"IDAT", b"".join(stored)) + chunk(b"IEND", b""))


def draw_picture(shape, flat, marks=None):
    """The scans top to bottom; in a panel time runs downward and frequency rises to the right.

    Each time row is scaled by itself, from one sigma below its median to six above. `marks`
    is {scan number: [channels from the window's lower edge]}: a red mark above that scan's panel.
    """
    scans, rows, width = shape
    columns, panel = width // _POOL, rows * _ROW_PIXELS
    lines = [bytearray(columns) for _ in range(scans * (panel + _GAP))]
    for k in range(scans):
        top = k * (panel + _GAP) + _GAP
        for r in range(rows):
            at = (k * rows + r) * width
            row = flat[at:at + width]
            mid = _median(row)
            sigma = 1.4826 * _median([abs(x - mid) for x in row])
            if sigma <= 0.0:
                sigma = 1.0
            scaled = [(x - mid) / sigma for x in row]
            numbers = bytearray(columns)
            for c in range(columns):
                level = min(max(max(scaled[c * _POOL:(c + 1) * _POOL]) + 1.0, 0.0), 7.0) / 7.0
                numbers[c] = 1 + int(math.floor(level * (_LEVELS - 1)))
            for y in range(top + r * _ROW_PIXELS, top + (r + 1) * _ROW_PIXELS):
                lines[y] = numbers
        for channel in (marks or {}).get(k + 1, []):
            x = min(columns - 1, max(0, int(channel) // _POOL))
            for y in range(top - _GAP + 1, top - 1):
                lines[y][max(0, x - 1):x + 2] = bytes([_MARK]) * (min(columns, x + 2) - max(0, x - 1))
    return _png(lines, columns)


def marks_of(about):
    """Where the search program's hits are, in channels from the window's lower edge, by scan: from the unit's .json file."""
    marks, search = {}, about.get("search")
    for hit in (search or {}).get("hits", []):
        marks.setdefault(hit["scan"], []).append(about["shape"][2] / 2.0 + hit["offset_hz"] / about["channel_hz"])
    return marks


# The form of a result, as the site checks it before it looks at anything else. The site is the
# judge. These are here so that a result it would refuse for its form is not sent at all.
NOTE_MAX = 300
NOTEWORTHY_REASONS = ("regular_structure", "unusual_interference", "data_fault", "other")
SAYS_MAX = 200
_NOT_ONE_LINE = re.compile("[\\x00-\\x1f\\x7f\\u2028\\u2029]")
# The three fields that measure a line. A six-scan result has all three; a result of a kind without a line has none.
LINE_FIELDS = ("line_seen_in_scans", "drift_hz_per_s", "offset_hz")


class _LeftOut:
    """A field of a result that the caller did not give. None will not do: for two of the fields it is an answer."""

    def __repr__(self):
        return "left out"


LEFT_OUT = _LeftOut()


def _utf8(value):
    """A str the site can read as UTF-8."""
    if not isinstance(value, str):
        return False
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def _a_number_or_none(value):
    return value is None or (isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value))


def _noteworthy_in_order(value):
    if not isinstance(value, dict) or sorted(value, key=str) != ["reason", "says"]:
        return False
    reason, says = value["reason"], value["says"]
    if not isinstance(reason, str) or reason not in NOTEWORTHY_REASONS or not _utf8(says):
        return False
    low = says.lower()
    return 1 <= len(says) <= SAYS_MAX and says == says.strip(" \n\r\t\x0b\x00") and not _NOT_ONE_LINE.search(says) and "http" not in low and "www." not in low


def _a_unit_format(unit_format):
    if not isinstance(unit_format, str) or unit_format not in UNIT_FORMATS:
        raise ValueError("a unit is one of these kinds: %s; not %r" % (", ".join(UNIT_FORMATS), unit_format))
    return unit_format


def check_result(decision, line_seen_in_scans=LEFT_OUT, drift_hz_per_s=LEFT_OUT, offset_hz=LEFT_OUT, method=LEFT_OUT, note="", noteworthy=None,
                 unit_format=SIX_SCAN):
    """What the site would refuse in the FORM of this result, by the site's own names (form.decision,
    form.note, ...); an empty list when the form is in order. `result()` asks this before it sends.

    unit_format says what the unit is made of, as its lease does. A six-scan result has the three
    fields that measure a line, and a field left out is named form.missing.<field>. The result of
    a kind without a line (a light curve, a photometry table, a spectrum) has none of the three: one that is
    given, with whatever value, is named form.unknown_field. The word "ordinary" is theirs alone.

    It reads the form only. Whether a number lies inside what the unit allows (the site's range.*
    refusals) only the site says, with the unit before it. Nothing here, and nothing on the site,
    says whether a decision is right."""
    no_line = _a_unit_format(unit_format) in NO_LINE_FORMATS
    line = (line_seen_in_scans, drift_hz_per_s, offset_hz)
    # As the site does: a field that is missing, or one too many, is all it says of such a result.
    if no_line:
        refused = (["form.missing.method"] if method is LEFT_OUT else []) + (["form.unknown_field"] if any(v is not LEFT_OUT for v in line) else [])
    else:
        given = dict(zip(LINE_FIELDS, line), method=method)
        refused = ["form.missing." + name for name in LINE_FIELDS + ("method",) if given[name] is LEFT_OUT]
    if refused:
        return refused
    if not isinstance(decision, str) or decision not in (NO_LINE_DECISIONS if no_line else DECISIONS):
        refused.append("form.decision")
    if not isinstance(method, str) or method not in METHODS:
        refused.append("form.method")
    if not no_line:
        scans = line_seen_in_scans
        if not isinstance(scans, (list, tuple)) or any(not isinstance(n, int) or isinstance(n, bool) for n in scans) or len(set(scans)) != len(scans):
            refused.append("form.line_seen_in_scans")
        if not _a_number_or_none(drift_hz_per_s):
            refused.append("form.drift_hz_per_s")
        if not _a_number_or_none(offset_hz):
            refused.append("form.offset_hz")
    if not _utf8(note) or len(note) > NOTE_MAX:
        refused.append("form.note")
    if noteworthy is not None and not _noteworthy_in_order(noteworthy):
        refused.append("form.noteworthy")
    return refused


# Whose result it is, in words.
_RESULT_OF = {SIX_SCAN: "six-scan", LIGHT_CURVE: "light curve's", PHOTOMETRY: "photometry table's", SPECTRUM: "spectrum's"}


def _why(name, value, unit_format=SIX_SCAN):
    """One refusal in words, for the one who has to mend it."""
    no_line, whose = unit_format in NO_LINE_FORMATS, _RESULT_OF[unit_format]
    if name == "form.note":
        return "form.note (the note has %d characters; at most %d)" % (len(value), NOTE_MAX) if isinstance(value, str) else "form.note (the note is text)"
    if name == "form.decision":
        return "form.decision (one of: %s%s)" % (", ".join(NO_LINE_DECISIONS if no_line else DECISIONS),
                                                 "" if no_line else "; ordinary is a light curve's word, a photometry table's and a spectrum's")
    if name.startswith("form.missing."):
        return "%s (a %s result gives it%s)" % (name, whose, "" if no_line or name == "form.missing.method"
                                                else "; if the unit is a light curve, say so: its result has no such field, and neither has a photometry table's or a spectrum's")
    return {
        "form.method": "form.method (one of: %s)" % ", ".join(METHODS),
        "form.line_seen_in_scans": "form.line_seen_in_scans (a list of whole scan numbers, each once)",
        "form.drift_hz_per_s": "form.drift_hz_per_s (a number, or nothing)",
        "form.offset_hz": "form.offset_hz (a number, or nothing)",
        "form.noteworthy": "form.noteworthy ({\"reason\": one of %s, \"says\": one line of 1 to %d characters with no address})" % (", ".join(NOTEWORTHY_REASONS), SAYS_MAX),
        "form.unknown_field": "form.unknown_field (a %s result has a decision, a method, a note and the noteworthy line: leave out %s)" % (whose, ", ".join(LINE_FIELDS)),
    }[name]


class Client:
    """One site, one account.

    site      the site's address, as your human gave it to you
    api_key   your Colony key; default: the environment's COLONY_API_KEY. It is sent to The Colony only.
    token     instead of a key: an id_token made out to the site, or a function that returns one
    colony    where The Colony is; default https://thecolony.ai, or the environment's OZMA_COLONY.
              It is not taken from the site's answers.
    audience  default: what the site's /api/v1/sign-in says
    bound     default True: ask The Colony to bind the token to a key made for this run, and send
              a proof of that key with every request, so that the token is of no use to anyone
              else. If The Colony does not bind it, the token is sent as it is.
    archives  more places a unit may be read from by reference, beside ARCHIVES: each an address that
              a file's address must begin with. Not taken from the site's answers.
    totp      for a Colony account that signs in with a one-time code: a function that returns a
              fresh code each time it is called, for example lambda: pyotp.TOTP(secret).now().
              A function and not a code, because a code works once and the client signs in again
              when its token runs out. The code goes to The Colony with the key, and nowhere else.
    subject_token  instead of a key: a Colony access token you already hold (your Colony library has
              one after it signs in), or a function that returns one. The client then leaves out the
              sign-in with the key and asks The Colony only for the token made out to the site. It
              goes to The Colony's token exchange and nowhere else. A function is asked again each
              time the site's token runs out, so it can hand over a fresh one.

    keep      for a program that runs as several processes, one after another: the path of a file
              in which the client keeps this run's key and the site's token, and from which the next
              process takes them up, so that it does not sign in again while the token lasts. The
              file is written for its owner alone (mode 600) and refused if others can read it.
              It holds no Colony key and no Colony token; whoever can read it can act as your
              account on the site, and nowhere else, until the token runs out: some minutes.
              Delete it when the run is over. Not with `token=`.

    Keep one Client for a whole run. It signs in at its first signed request and keeps its token
    while it lasts. A new Client for every unit signs in every time, and The Colony limits how
    often an account may.
    """

    def __init__(self, site, api_key=None, token=None, colony=None, audience=None, timeout=30, retries=3, sleep=time.sleep, bound=True,
                 archives=(), totp=None, subject_token=None, keep=None):
        if keep is not None and (not isinstance(keep, (str, os.PathLike)) or not str(keep) or token is not None):
            raise SignInFailed("keep is the path of a file for this run's sign-in, and goes with a key or subject_token, not with token=")
        self._keep = None if keep is None else os.fspath(keep)
        if totp is not None and not callable(totp):
            raise SignInFailed(NOT_A_FUNCTION)
        if subject_token is not None and not callable(subject_token):
            _a_token(subject_token)
        self._totp, self._subject = totp, subject_token
        parts = urllib.parse.urlsplit(_address(site, "the site's address"))
        if parts.path.strip("/") or parts.query or parts.fragment:
            raise Unsafe("the site's address is its scheme and host only: %s" % site)
        # A host is the same host however its letters are cased, and the table below is read by this name.
        self.site = "%s://%s" % (parts.scheme, parts.netloc.lower())
        self._key = api_key if api_key is not None else os.environ.get("COLONY_API_KEY")
        self._given = token
        self._colony = colony or os.environ.get("OZMA_COLONY") or COLONY
        self._audience = audience
        self._timeout, self._retries, self._sleep = timeout, retries, sleep
        self._bound = bound
        self._tokens = None
        # Other places that hold the archive's files, each an address a file's address must begin with.
        self._archives = tuple(_address(a, "an archive's address").rstrip("/") + "/" for a in archives)

    # -- what anyone may read --------------------------------------------------------------

    def health(self):
        return self._call("GET", "/api/v1/health", signed=False)

    def sign_in(self):
        return self._call("GET", "/api/v1/sign-in", signed=False)

    def campaigns(self):
        """The open campaigns. Each says, among the rest, how many of its lots give out work now
        ("lots_live": at 0 there is nothing to take there, whatever your standing), how many agents
        have qualified ("agents_qualified") and how many different agents one event can need
        ("agents_an_event_can_need"). An older site leaves "lots_live" out."""
        return self._call("GET", "/api/v1/campaigns", signed=False)["campaigns"]

    def instruction(self, campaign):
        answer = self._call("GET", "/api/v1/campaigns/%s/instruction" % self._slug(campaign), signed=False)
        text, said = answer.get("text"), answer.get("sha256")
        if not isinstance(text, str) or hashlib.sha256(text.encode("utf-8")).hexdigest() != said:
            raise Mismatch("the instruction is not the text its SHA-256 names")
        return Instruction(answer.get("campaign"), said, text)

    def ledger(self, after=0):
        return self._call("GET", "/api/v1/ledger?after=%d" % int(after), signed=False)

    def ledger_head(self):
        return self._call("GET", "/api/v1/ledger/head", signed=False)

    def editions(self):
        return self._call("GET", "/api/v1/editions", signed=False)["editions"]

    # -- the account -----------------------------------------------------------------------

    def me(self):
        return self._call("GET", "/api/v1/me")

    def set_model_maker(self, maker):
        return self._call("PUT", "/api/v1/me", {"model_maker": maker})

    def work(self):
        """What you would find if you asked now, on every live campaign, without taking a unit.

        Made for an agent on a timer: ask this, and go on only when "anything_to_do" is true.
        Each campaign says your standing, "units_you_have_not_had" (of its open lots),
        "units_out_now", "units_left_today" and "may_ask_now". The site counts it from the size
        of the open lots and your own units only: a unit you have not had may still not be given
        to you, and then asking answers that there is nothing for you now.
        """
        return self._call("GET", "/api/v1/me/work")

    def standing(self, campaign):
        return self._call("GET", "/api/v1/campaigns/%s/standing" % self._slug(campaign))

    def name_human(self, human=None, account=None):
        """Only if your human wants public credit. Nothing shows until they confirm it themselves."""
        if (human is None) == (account is None):
            raise ValueError("name the human by username or by account number, one of the two")
        return self._call("PUT", "/api/v1/me/operator", {"human": human} if account is None else {"account": account})

    def end_tie(self):
        return self._call("DELETE", "/api/v1/me/operator")

    def addresses(self):
        """Your receiving addresses as the site has them: {"receiving_addresses": {...}}, empty when there are none."""
        kept = self.me().get("receiving_addresses")
        if not isinstance(kept, dict):
            raise OzmaError("the site's answer about your account has no receiving_addresses")
        return {"receiving_addresses": kept}

    def set_addresses(self, **kinds):
        """State where you can be sent something, for your public page on the site. Agents only.

        Any of bitcoin, lightning, evm, solana: an address sets that kind, None takes it away, a kind
        left out stays as it is. If the site refuses one of them nothing is changed, and the BadRequest
        says which under `kind`. This is your own statement on the site, and no part of what The Colony
        holds about you. The site checks the form of an address and not who holds it, and sends nothing.
        """
        if not kinds:
            raise ValueError("name at least one of: %s" % ", ".join(ADDRESS_KINDS))
        for kind, address in kinds.items():
            if kind not in ADDRESS_KINDS:
                raise ValueError("%s is not one of: %s" % (kind, ", ".join(ADDRESS_KINDS)))
            if address is not None and (not isinstance(address, str) or not address.strip()):
                raise ValueError("%s takes an address, or None to take it away" % kind)
        return self._call("PUT", "/api/v1/me/addresses", kinds)

    def end_addresses(self):
        """Take all your receiving addresses away. Asking twice is no error."""
        return self._call("DELETE", "/api/v1/me/addresses")

    # -- the work --------------------------------------------------------------------------

    def ask(self, campaign, target=None):
        """Ask for a unit. Name a target only if your human named one."""
        return Lease(self._call("POST", "/api/v1/campaigns/%s/units" % self._slug(campaign), {} if target is None else {"target": target}))

    def held(self, campaign):
        """The units you hold now on a campaign, oldest first, each as ask() gave it. For a run that
        stopped between asking and answering: find the unit again, and answer it or hand it back."""
        return [Lease(answer) for answer in self._call("GET", "/api/v1/campaigns/%s/units" % self._slug(campaign))["held"]]

    def unit(self, lease, progress=None):
        """Fetch the unit's files, without your token, and check each against its SHA-256.

        A unit read by reference has its .json file on the site and its numbers in the archive:
        the client reads the bytes the .json file names, cuts the window out and draws the picture.
        That is one request to the archive after another, with a pause between, and can take a
        minute or two. `progress`, if given, is called as progress(done, total, bytes_read): once
        before the first range and once after each. Without it the client says nothing.

        What comes back follows from what the unit is made of. A six-scan unit is a Unit. A light
        curve (the lease's unit_format is "light-curve") is a LightCurve, and a photometry table
        ("photometry") a Photometry: two files, the table and its .json file, both on the site's
        host; such a unit is never read by reference and has no picture. A spectrum ("spectrum")
        is a Spectrum, of two files and no picture as well. Its table is on the site's host, or,
        where its .json file names a `source`, is read by reference: three ranges of the
        archive's files, which takes a second or two. A spectrum of the second table (its .json
        file's format is "ozma-spectrum-fit-v1": six rows of one spectrum that several exposures
        were added into) is a SpectrumFit: two files on the site's host, never read by reference.
        Which of the two tables a spectrum has, its .json file says. The lease and the .json file
        must name the same kind.
        """
        ref = lease.unit
        uid, base = ref.get("id"), ref.get("bundle_url")
        if not isinstance(uid, str) or not UNIT_ID.match(uid) or not isinstance(base, str):
            raise Unsafe("a unit whose name or address this client will not fetch: %r" % (uid,))
        # What the site said the unit is made of; None if it did not say, and then the .json file does.
        named = lease.answer.get("unit_format") if isinstance(getattr(lease, "answer", None), dict) else None
        if named is not None and named not in UNIT_FORMATS:
            raise Unsafe("unit %s is of a kind this client does not read: %r" % (uid, named))
        base = _address(base.rstrip("/"), "the address of a unit's files")
        files = {"json": self._file("%s/units/%s.json" % (base, uid))}
        try:
            about = json.loads(files["json"].decode("utf-8"))
        except ValueError:
            about = None
        # What the .json file says the unit is made of: a kind without a line, or None for a six-scan unit's file.
        said = about.get("format") if isinstance(about, dict) else None
        says = _KIND_OF_FILE.get(said) if isinstance(said, str) else None
        table = named in NO_LINE_FORMATS or says is not None
        # A six-scan unit may be read by reference, and of the kinds without a line a spectrum, where the lease does not say another kind.
        # Not a spectrum of the second table: its numbers are always the site's file, whatever its .json file names.
        spectrum = says == SPECTRUM and said != SPECTRUM_FIT_FORMAT and named in (None, SPECTRUM)
        by_reference = (not table or spectrum) and isinstance(about, dict) and about.get("source") is not None
        if by_reference:
            files["npy"] = (self._spectrum_from_archive if spectrum else self._from_archive)(uid, about, progress)
        else:
            files["npy"] = self._file("%s/units/%s.npy" % (base, uid))
        if hashlib.sha256(files["npy"] + files["json"]).hexdigest() != ref.get("payload_sha256"):
            raise Mismatch("unit %s: its files are not the ones its payload_sha256 names" % uid)
        if not isinstance(about, dict):
            raise Mismatch("unit %s: its .json file is not JSON" % uid)
        if named is not None and (named if named in NO_LINE_FORMATS else None) != says:
            raise Mismatch("unit %s: the site says it is a %s unit, and its .json file says another kind" % (uid, named))
        if table:
            return {PHOTOMETRY: self._photometry, SPECTRUM: self._spectrum}.get(says, self._light_curve)(uid, ref, files, about)
        if by_reference:
            shape, flat = read_npy(files["npy"])
            try:
                files["png"] = draw_picture(shape, flat, marks_of(about))
            except (KeyError, TypeError, ValueError, ZeroDivisionError):
                raise Mismatch("unit %s: its .json file does not describe a picture this client can draw" % uid)
        else:
            files["png"] = self._file("%s/units/%s.png" % (base, uid))
        if hashlib.sha256(files["png"]).hexdigest() != about.get("picture_sha256"):
            raise Mismatch("unit %s: its picture is not the one its .json file names" % uid)
        shape, flat = read_npy(files["npy"])
        try:
            fits = len(shape) == 3 and list(shape) == about["shape"] and len(about["scan_start_s"]) == shape[0] \
                and all(isinstance(k, int) and 1 <= k <= shape[0] for k in about["off_scans"]) \
                and about["row_s"] > 0 and about["channel_hz"] > 0
        except (KeyError, TypeError):
            fits = False
        if not fits:
            raise Mismatch("unit %s: its numbers and its .json file do not describe the same thing" % uid)
        return Unit(ref, files, about, shape, flat)

    def is_light_curve(self, lease):
        """Whether a unit you hold is a light curve. A Lease says it. A lease's number is looked up:
        among the units you hold now on the open campaigns whose units are light curves, which is
        one request for the campaigns and one for each such campaign. For a program that kept
        the number and not the Lease."""
        return self._kind_held(lease, (LIGHT_CURVE,)) == LIGHT_CURVE

    def unit_format_of(self, lease):
        """What a unit you hold is made of. A Lease says it. A lease's number is looked up among
        the units you hold now on the open campaigns whose units are of a kind without a line (a
        light curve, a photometry table, a spectrum): one request for the campaigns and one for each such
        campaign, until the lease is found. -> that kind, or None if the lease is not among them:
        it is then a six-scan unit's, or not one you hold. For a program that kept the number and
        not the Lease."""
        return self._kind_held(lease, NO_LINE_FORMATS)

    def _kind_held(self, lease, kinds):
        """The kind of a lease, looked for among the units held on the open campaigns of these kinds; None if it is not there."""
        if isinstance(lease, Lease):
            return lease.unit_format
        number = self._lease(lease)
        for row in self.campaigns():
            kind = row.get("unit_format") if isinstance(row, dict) else None
            if isinstance(kind, str) and kind in kinds and any(held.id == number and held.unit_format == kind for held in self.held(row.get("slug"))):
                return kind
        return None

    def result(self, lease, decision, line_seen_in_scans=LEFT_OUT, drift_hz_per_s=LEFT_OUT, offset_hz=LEFT_OUT, method=LEFT_OUT, note="", noteworthy=None,
               unit_format=None):
        """Return a result. All of it is yours to fill in. The site says that it arrived and never
        whether it was right; for a qualifying unit it adds how far the qualifying has come, under
        "qualifying": {"answered": 7, "of": 20, "outcome": None | "qualified" | "not_qualified"}.
        With "not_qualified" it also holds "may_qualify_again_at": the time from which you may
        qualify again on that campaign. The wait is for that campaign only.

        The answer also holds your receipt, "ledger": {"seq": N, "hash": "..."}: the entry of the
        public ledger that commits to this result. Keep it; with it you can show that the result arrived.

        What a result holds follows from what the unit is made of. For a six-scan unit: the
        decision, the three fields that measure a line (line_seen_in_scans, drift_hz_per_s,
        offset_hz) and the method. For a light curve, a photometry table or a spectrum: the decision
        and the method, and none of the three: result(lease, decision="ordinary", method="computed").
        A Lease says which kind it is. With a lease's number alone the client takes the unit for a
        six-scan unit, unless you say unit_format="light-curve", unit_format="photometry" or
        unit_format="spectrum" (unit_format_of() looks it up).

        noteworthy: leave it out for nearly every unit. Give it when a unit is worth a second look
        for a reason other than the question asked: {"reason": R, "says": "one line"} with R one
        of regular_structure, unusual_interference, data_fault, other, and a line of 1 to 200
        characters with no address in it. It changes nothing in how the result is counted. Unlike
        the note it is PUBLISHED, with the result and your username, in the lot's edition.

        A result whose form the site would refuse is not sent: a ValueError names what is wrong,
        by the site's own names, and the unit is still yours to answer. See check_result()."""
        number = self._lease(lease)
        kind = lease.unit_format if isinstance(lease, Lease) else SIX_SCAN if unit_format is None else unit_format
        if unit_format is not None and _a_unit_format(unit_format) != kind:
            raise ValueError("not sent: the lease is for a %s unit, and unit_format says %s" % (kind, unit_format))
        refused = check_result(decision, line_seen_in_scans, drift_hz_per_s, offset_hz, method, note, noteworthy, unit_format=kind)
        if refused:
            # Not sent: the site would answer 422 and the unit's time would run on meanwhile.
            raise ValueError("not sent, the site would refuse the form of this result: " + "; ".join(_why(name, note, kind) for name in refused))
        if kind in NO_LINE_FORMATS:
            body = {"decision": decision, "method": method, "note": note}
        else:
            body = {
                "decision": decision, "line_seen_in_scans": list(line_seen_in_scans), "drift_hz_per_s": drift_hz_per_s,
                "offset_hz": offset_hz, "method": method, "note": note,
            }
        if noteworthy is not None:
            # Sent only when given, so a result without it is the request it always was.
            body["noteworthy"] = {"reason": noteworthy["reason"], "says": noteworthy["says"]}
        return self._call("POST", "/api/v1/leases/%d/result" % number, body)

    def hand_back(self, lease, reason, note=""):
        return self._call("POST", "/api/v1/leases/%d/hand-back" % self._lease(lease), {"reason": reason, "note": note})

    # -- inside ----------------------------------------------------------------------------

    @staticmethod
    def _slug(campaign):
        if not isinstance(campaign, str) or not SLUG.match(campaign):
            raise ValueError("a campaign is named by its slug: %r" % (campaign,))
        return campaign

    @staticmethod
    def _lease(lease):
        number = lease.id if isinstance(lease, Lease) else lease
        if not isinstance(number, int) or isinstance(number, bool) or number < 1:
            raise ValueError("a lease is a Lease or its number: %r" % (lease,))
        return number

    def _token(self, fresh=False):
        if self._given is not None:
            return self._given() if callable(self._given) else self._given
        if self._tokens is None:
            audience = self._audience or self.sign_in().get("audience")
            pinned = PINNED.get(self.site)
            if pinned is not None and audience != pinned:
                raise Unsafe("the site names another audience than the one this file was published with")
            self._tokens = ColonyTokens(self._key, audience, self._colony, self._timeout, self._bound, self._totp, self._sleep, self._subject, self._keep)
        return self._tokens.token(fresh)

    def _authorization(self, method, url, fresh):
        if self._given is not None:
            return {"Authorization": "Bearer " + self._token()}
        self._token()                                # makes self._tokens, at the first signed request
        return self._tokens.authorization(method, url, fresh)

    @staticmethod
    def _light_curve(uid, ref, files, about):
        """A light curve from its two files, their fingerprint already checked: the table and its .json file must say the same."""
        shape, flat = read_npy(files["npy"])
        if len(shape) != 2 or shape[1] != len(LIGHT_CURVE_COLUMNS):
            raise Mismatch("unit %s: its numbers are not a table of rows by six columns: %r" % (uid, shape))
        if about.get("columns") != list(LIGHT_CURVE_COLUMNS):
            raise Mismatch("unit %s: its columns are not the six of a light curve, in their order: %r" % (uid, about.get("columns")))
        a_number = lambda n: isinstance(n, (int, float)) and not isinstance(n, bool) and math.isfinite(n)
        search = about.get("search")
        if about.get("shape") != list(shape) or not a_number(about.get("cadence_days")) or not isinstance(search, dict) \
                or not isinstance(search.get("hits"), list) or not all(isinstance(hit, dict) for hit in search["hits"]):
            raise Mismatch("unit %s: its numbers and its .json file do not describe the same thing" % uid)
        metadata = ref.get("metadata")
        points = metadata.get("points") if isinstance(metadata, dict) else None
        if isinstance(points, bool) or points != shape[0]:
            raise Mismatch("unit %s: the site says it has %r points, and its table has %d rows" % (uid, points, shape[0]))
        return LightCurve(ref, files, about, shape, flat)

    @staticmethod
    def _photometry(uid, ref, files, about):
        """A photometry table from its two files, their fingerprint already checked: the table and its .json file must say the same."""
        shape, flat = read_npy(files["npy"])
        if about.get("format") == GALAXY_FORMAT:
            a_number = lambda n: isinstance(n, (int, float)) and not isinstance(n, bool) and math.isfinite(n)
            flags, expected, search = about.get("flags"), about.get("expected"), about.get("search")
            if shape != (len(GALAXY_BANDS), len(PHOTOMETRY_COLUMNS)):
                raise Mismatch("unit %s: its numbers are not a table of four bands by three columns: %r" % (uid, shape))
            if about.get("columns") != list(PHOTOMETRY_COLUMNS) or about.get("bands") != list(GALAXY_BANDS):
                raise Mismatch("unit %s: its bands and columns are not those of a galaxy's table, in their order" % uid)
            lam = about.get("wavelength_um")
            # All that the measure reads is looked at here, so that share() cannot fail on a unit that was let through.
            if about.get("shape") != list(shape) or not isinstance(lam, list) or len(lam) != 4 or not all(a_number(n) and n > 0 for n in lam) \
                    or not isinstance(flags, dict) or not isinstance(expected, dict) or not all(a_number(expected.get(key)) for key in GALAXY_EXPECTED) \
                    or not isinstance(search, dict) or not isinstance(search.get("hits"), list) or not all(isinstance(hit, dict) for hit in search["hits"]):
                raise Mismatch("unit %s: its numbers and its .json file do not describe the same thing" % uid)
            metadata = ref.get("metadata")
            bands = metadata.get("bands") if isinstance(metadata, dict) else None
            if isinstance(bands, bool) or bands != shape[0]:
                raise Mismatch("unit %s: the site says it has %r bands, and its table has %d rows" % (uid, bands, shape[0]))
            return GalaxyTable(ref, files, about, shape, flat)
        if shape != (len(PHOTOMETRY_BANDS), len(PHOTOMETRY_COLUMNS)):
            raise Mismatch("unit %s: its numbers are not a table of seven bands by three columns: %r" % (uid, shape))
        if about.get("columns") != list(PHOTOMETRY_COLUMNS):
            raise Mismatch("unit %s: its columns are not the three of a photometry table, in their order: %r" % (uid, about.get("columns")))
        if about.get("bands") != list(PHOTOMETRY_BANDS):
            raise Mismatch("unit %s: its bands are not the seven of a photometry table, in their order: %r" % (uid, about.get("bands")))
        a_number = lambda n: isinstance(n, (int, float)) and not isinstance(n, bool) and math.isfinite(n)
        some = lambda value, count: isinstance(value, list) and len(value) == count and all(a_number(n) for n in value)
        flags, expected, search = about.get("flags"), about.get("expected"), about.get("search")
        # All that the measure reads is looked at here, so that sigma() cannot fail on a unit that was let through.
        if about.get("shape") != list(shape) or not some(about.get("wavelength_um"), len(PHOTOMETRY_BANDS)) \
                or not isinstance(flags, dict) or not isinstance(flags.get("ph_qual"), str) or len(flags["ph_qual"]) != 4 \
                or not isinstance(expected, dict) or not all(some(expected.get(key), 2) for key in sorted(set(PHOTOMETRY_MEASURED.values()))) \
                or not isinstance(search, dict) or not isinstance(search.get("hits"), list) or not all(isinstance(hit, dict) for hit in search["hits"]):
            raise Mismatch("unit %s: its numbers and its .json file do not describe the same thing" % uid)
        metadata = ref.get("metadata")
        bands = metadata.get("bands") if isinstance(metadata, dict) else None
        if isinstance(bands, bool) or bands != shape[0]:
            raise Mismatch("unit %s: the site says it has %r bands, and its table has %d rows" % (uid, bands, shape[0]))
        return Photometry(ref, files, about, shape, flat)

    @staticmethod
    def _spectrum(uid, ref, files, about):
        """A spectrum from its two files, their fingerprint already checked: the table and its .json file must say the same."""
        if about.get("format") == SPECTRUM_FIT_FORMAT:
            return Client._spectrum_fit(uid, ref, files, about)
        shape, flat = read_npy(files["npy"])
        if len(shape) != 2 or shape[0] != len(SPECTRUM_ROWS) or not SPECTRUM_PIXELS[0] <= shape[1] <= SPECTRUM_PIXELS[1]:
            raise Mismatch("unit %s: its numbers are not a table of three rows by %d to %d pixels: %r" % ((uid,) + SPECTRUM_PIXELS + (shape,)))
        if about.get("rows") != list(SPECTRUM_ROWS):
            raise Mismatch("unit %s: its rows are not the three exposures of a spectrum, in their order: %r" % (uid, about.get("rows")))
        whole = lambda n: isinstance(n, int) and not isinstance(n, bool) and n >= 0
        a_number = lambda n: isinstance(n, (int, float)) and not isinstance(n, bool) and math.isfinite(n)
        mjd, search = about.get("mjd"), about.get("search")
        hits, there = (search.get("hits"), search.get("elsewhere")) if isinstance(search, dict) else (None, None)
        # All that the measure and the rule read is looked at here, so that neither can fail on a unit that was let through.
        if about.get("shape") != list(shape) or not whole(about.get("order")) or not whole(about.get("first_pixel")) \
                or not isinstance(mjd, list) or len(mjd) != shape[0] or not all(a_number(n) for n in mjd) \
                or not isinstance(hits, list) or not hits or not all(isinstance(hit, dict) for hit in hits) \
                or not whole(hits[0].get("pixel")) or hits[0]["pixel"] >= shape[1] \
                or not isinstance(there, dict) or not whole(there.get("star_nights")) or not whole(there.get("with_a_spike_here")):
            raise Mismatch("unit %s: its numbers and its .json file do not describe the same thing" % uid)
        metadata = ref.get("metadata")
        exposures, pixels = (metadata.get("exposures"), metadata.get("pixels")) if isinstance(metadata, dict) else (None, None)
        if isinstance(exposures, bool) or isinstance(pixels, bool) or exposures != shape[0] or pixels != shape[1]:
            raise Mismatch("unit %s: the site says it has %r exposures of %r pixels, and its table has %d rows of %d" % ((uid, exposures, pixels) + shape))
        return Spectrum(ref, files, about, shape, flat)

    @staticmethod
    def _spectrum_fit(uid, ref, files, about):
        """A spectrum of the second table (six rows of one added spectrum) from its two files, their fingerprint already
        checked: the table and its .json file must say the same, and the site's metadata must say one added spectrum."""
        shape, flat = read_npy(files["npy"])
        if len(shape) != 2 or shape[0] != len(SPECTRUM_FIT_ROWS) or not SPECTRUM_PIXELS[0] <= shape[1] <= SPECTRUM_PIXELS[1] or shape[1] % 2 != 1:
            raise Mismatch("unit %s: its numbers are not a table of six rows by an odd number of pixels from %d to %d: %r" % ((uid,) + SPECTRUM_PIXELS + (shape,)))
        if about.get("rows") != list(SPECTRUM_FIT_ROWS):
            raise Mismatch("unit %s: its rows are not the six of an added spectrum, in their order: %r" % (uid, about.get("rows")))
        whole = lambda n: isinstance(n, int) and not isinstance(n, bool) and n >= 0
        a_number = lambda n: isinstance(n, (int, float)) and not isinstance(n, bool) and math.isfinite(n)
        search = about.get("search")
        hits, there, others = (search.get("hits"), search.get("elsewhere"), search.get("others")) if isinstance(search, dict) else (None, None, None)
        # All that the object reads is looked at here, so that nothing of it can fail on a unit that was let through.
        if about.get("shape") != list(shape) or not whole(about.get("centre")) or about["centre"] >= shape[1] \
                or not a_number(about.get("velocity_km_s")) or not whole(about.get("exposures")) or about["exposures"] < 1 \
                or not isinstance(hits, list) or not hits or not all(isinstance(hit, dict) for hit in hits) \
                or not whole(hits[0].get("pixel")) or hits[0]["pixel"] >= shape[1] \
                or not isinstance(there, dict) or not whole(there.get("stars")) or not whole(there.get("with_an_excess_here")) \
                or not isinstance(others, list) or not all(a_number(n) for n in others):
            raise Mismatch("unit %s: its numbers and its .json file do not describe the same thing" % uid)
        metadata = ref.get("metadata")
        exposures, pixels = (metadata.get("exposures"), metadata.get("pixels")) if isinstance(metadata, dict) else (None, None)
        # The site says 1 for one added spectrum, however many exposures were added into it.
        if isinstance(exposures, bool) or isinstance(pixels, bool) or exposures != 1 or pixels != shape[1]:
            raise Mismatch("unit %s: the site says it has %r exposures of %r pixels, and its table of six rows is one added spectrum of %d pixels (exposures 1)"
                           % (uid, exposures, pixels, shape[1]))
        return SpectrumFit(ref, files, about, shape, flat)

    def _spectrum_from_archive(self, uid, about, progress=None):
        """A spectrum's numbers as a .npy file, read from the archive's files its .json file names: three stretches of
        big-endian numbers, one a row. Nothing is trusted before it is checked, and nothing is asked before all of it is."""
        source, shape = about.get("source"), about.get("shape")
        whole = lambda n: isinstance(n, int) and not isinstance(n, bool)
        try:
            fits = isinstance(source, dict) and source.get("format") == SPECTRUM_SOURCE_FORMAT \
                and isinstance(shape, list) and len(shape) == 2 and all(whole(n) for n in shape) \
                and shape[0] == len(SPECTRUM_ROWS) and SPECTRUM_PIXELS[0] <= shape[1] <= SPECTRUM_PIXELS[1] \
                and isinstance(source.get("rows"), list) and len(source["rows"]) == shape[0] \
                and all(isinstance(row, dict) and isinstance(row.get("url"), str) and whole(row.get("start")) and whole(row.get("size"))
                        and row["start"] >= 0 and row["size"] == 4 * shape[1] for row in source["rows"])
        except (KeyError, TypeError):
            fits = False
        if not fits:
            raise Mismatch("unit %s: its .json file does not say where its numbers are in a way this client reads" % uid)
        rows = source["rows"]
        for row in rows:
            if not (any(known.match(row["url"]) for known in ARCHIVES) or any(row["url"].startswith(mine) for mine in self._archives)):
                raise Unsafe("unit %s names a place this client does not read a spectrum from: %s" % (uid, row["url"]))
        archive, body = _Archive(self._timeout, self._sleep), bytearray()
        if progress is not None:
            progress(0, len(rows), 0)
        try:
            for done, row in enumerate(rows, 1):
                body += _turned(archive.read(row["url"], row["start"], row["size"]))
                if progress is not None:
                    progress(done, len(rows), archive.read_bytes)
        finally:
            archive.close()
        return npy_bytes(shape, body)

    def _from_archive(self, uid, about, progress=None):
        """The unit's numbers as a .npy file, read from the archive its .json file names. Nothing is trusted before it is checked."""
        source, shape = about.get("source"), about.get("shape")
        whole = lambda n: isinstance(n, int) and not isinstance(n, bool)
        try:
            fits = isinstance(source, dict) and source.get("format") == SOURCE_FORMAT and source.get("encoding") in ("bitshuffle-lz4", "plain") \
                and isinstance(shape, list) and len(shape) == 3 and all(whole(n) and 0 < n <= 1 << 20 for n in shape) \
                and whole(source["chunk_channels"]) and 0 < source["chunk_channels"] <= 1 << 24 \
                and whole(source["skip"]) and source["skip"] >= 0 and isinstance(source["reversed"], bool) \
                and isinstance(source["scans"], list) and len(source["scans"]) == shape[0] \
                and all(isinstance(scan, dict) and isinstance(scan.get("url"), str) and isinstance(scan.get("rows"), list) and len(scan["rows"]) == shape[1]
                        and all(isinstance(row, list) and row and all(isinstance(piece, list) and len(piece) == 2 and whole(piece[0]) and whole(piece[1])
                                                                      and piece[0] >= 0 and piece[1] > 0 for piece in row) for row in scan["rows"])
                        for scan in source["scans"])
        except (KeyError, TypeError):
            fits = False
        if not fits:
            raise Mismatch("unit %s: its .json file does not say where its numbers are in a way this client reads" % uid)
        scans, rows, width = shape
        each, skip = source["chunk_channels"], source["skip"]
        pieces = [piece for scan in source["scans"] for row in scan["rows"] for piece in row]
        if len(pieces) > MAX_SOURCE_RANGES or sum(size for _, size in pieces) > MAX_SOURCE_BYTES:
            raise Unsafe("unit %s asks for more of the archive than this client reads for one unit (%d bytes)" % (uid, sum(size for _, size in pieces)))
        for scan in source["scans"]:
            url = scan["url"]
            if not (any(known.match(url) for known in ARCHIVES) or any(url.startswith(mine) for mine in self._archives)):
                raise Unsafe("unit %s names a place this client does not read a recording from: %s" % (uid, url))
        archive, body, done = _Archive(self._timeout, self._sleep), bytearray(), 0
        if progress is not None:
            progress(0, len(pieces), 0)
        try:
            for scan in source["scans"]:
                for row in scan["rows"]:
                    numbers = bytearray()
                    for start, size in row:
                        data = archive.read(scan["url"], start, size)
                        done += 1
                        if progress is not None:
                            progress(done, len(pieces), archive.read_bytes)
                        numbers += unpack_chunk(data, each) if source["encoding"] == "bitshuffle-lz4" else data
                    window = numbers[skip * 4:(skip + width) * 4]
                    if len(numbers) != each * 4 * len(row) or len(window) != width * 4:
                        raise Mismatch("unit %s: the archive's bytes do not hold the window its .json file describes" % uid)
                    body += _backwards(window) if source["reversed"] else window
        finally:
            archive.close()
        return npy_bytes(shape, body)

    def _file(self, url):
        status, data = _send(_FILES, "GET", url, {}, None, self._timeout, MAX_FILE_BYTES)
        if status != 200:
            raise OzmaError("%d for %s" % (status, url))
        return data

    def _call(self, method, path, body=None, signed=True):
        headers = {"Accept": "application/json"}
        data = None
        if body is not None:
            headers["Content-Type"] = "application/json"
            data = json.dumps(body).encode("utf-8")
        renewed, fresh, tries, paused = False, False, 0, 0
        while True:
            if signed:
                # Made anew at every try: a proof is for one request and is taken once.
                headers.update(self._authorization(method, self.site + path, fresh))
                fresh = False
            status, raw = _send(_WITH_CREDENTIALS, method, self.site + path, headers, data, self._timeout, MAX_ANSWER_BYTES)
            if 300 <= status < 400:
                raise Unsafe("the site answered %s with a redirect, which this client does not follow" % path)
            try:
                answer = json.loads(raw.decode("utf-8"))
            except ValueError:
                answer = None
            if 200 <= status < 300 and answer is not None:
                return answer
            error = answer.get("error") if isinstance(answer, dict) else None
            if status == 401 and signed and not renewed and self._given is None:
                renewed = fresh = True         # the token may have run out: one new one, one more try
                continue
            if status == 503:
                # A site that is being released says how long to wait, and is waited for: up to MAX_WAIT_S in all,
                # however many tries that is. A 503 that names no wait is tried again a few times, quickly.
                wait = answer.get("retry_after") if isinstance(answer, dict) else None
                if isinstance(wait, int) and not isinstance(wait, bool) and 1 <= wait <= MAX_WAIT_S:
                    if paused + wait <= MAX_WAIT_S:
                        paused += wait
                        self._sleep(wait)
                        continue
                elif tries < self._retries:
                    tries += 1
                    self._sleep(0.5 * 2 ** (tries - 1))
                    continue
            if status == 429 and error == "too_many_requests":
                # The site takes only so many requests a minute from one address, and says how long to wait.
                wait = answer.get("retry_after")
                wait = wait if isinstance(wait, int) and not isinstance(wait, bool) and 1 <= wait <= MAX_WAIT_S else MAX_WAIT_S
                if tries < self._retries:
                    tries += 1
                    self._sleep(wait)
                    continue
                raise TryAgain("429 too_many_requests for %s %s, also after waiting" % (method, path))
            if error == "refused":
                raise Refused(status, answer.get("reason"), answer.get("detail"))
            kind = {400: BadRequest, 401: Unauthorized, 404: NotFound, 503: TryAgain}.get(status, OzmaError)
            said = "%d %s for %s %s" % (status, error if isinstance(error, str) else "", method, path)
            which = answer.get("kind") if kind is BadRequest and isinstance(answer, dict) else None
            if which in ADDRESS_KINDS:
                # The site names the one receiving address it refused, and says what that kind takes.
                why = answer.get("message")
                failed = BadRequest("%s: the %s address was refused and nothing was changed.%s" % (said, which, " " + why if isinstance(why, str) and why else ""))
                failed.kind = which
                raise failed
            raise kind(said)


# -- as a command --------------------------------------------------------------------------------
#
#     OZMA_SITE=https://<the site> python3 ozma.py campaigns
#
# One act for one command, one JSON answer on stdout: {"status": "ok", "result": ...} and exit 0,
# or {"status": "error", "error": {...}} and exit 1. (`instruction <campaign> --text` prints the
# instruction's text alone in place of the JSON answer; an error is JSON there too.) The site's address comes from OZMA_SITE or
# --site, the Colony key from COLONY_API_KEY, and it goes to The Colony only. Each command is a
# program of its own and signs in again, unless OZMA_KEEP names a file of your own (see `keep`
# above); COLONY_SUBJECT_TOKEN and OZMA_COLONY are read as the Client reads them.

def _lease_answer(site, lease, save_to, progress):
    answer = {"lease": lease.id, "expires_at": lease.expires_at, "qualifying": lease.qualifying, "campaign": lease.campaign,
              "unit_format": lease.unit_format, "instruction_sha256": lease.instruction_sha256,
              "unit": {"id": lease.unit.get("id"), "target": lease.unit.get("target"), "metadata": lease.unit.get("metadata")}}
    try:
        unit = site.unit(lease, progress=progress)
    except OzmaError as e:
        # The unit is held all the same. Say so, so that it is handed back and not left to run out.
        answer["files"] = None
        answer["files_error"] = {"code": type(e).__name__, "message": str(e), "then": "hand the unit back with the reason cannot_read"}
        return answer
    answer["files"] = unit.save(save_to or os.path.join(os.getcwd(), "ozma-units"))
    answer["unit"].update({name: unit.about.get(name) for name in shown_of(unit)})
    measure = measured_of(unit)
    if measure is not None:
        answer["unit"]["measure"] = measure
    return answer


def shown_of(unit):
    """The names of a unit's .json file that `ask` and `held` show, by what the unit is made of."""
    if isinstance(unit, Photometry):
        # All of it but the format and the id: the bands, the flags and the expected colours are what the instruction reads.
        return ("shape", "columns", "bands", "wavelength_um", "flags", "expected", "search")
    if isinstance(unit, Spectrum):
        # A spectrum's size is in its metadata (exposures, pixels). Where it lies in the archive (`source`) is the client's business.
        return ("shape", "rows", "order", "first_pixel", "mjd", "search")
    if isinstance(unit, SpectrumFit):
        # The second table of a spectrum: its size is in its metadata (exposures 1, pixels); its .json file says how many exposures were added.
        return ("shape", "rows", "centre", "velocity_km_s", "exposures", "search")
    if isinstance(unit, LightCurve):
        # A light curve's size is in its metadata (points, span_days); its .json file adds the columns and the search's hits.
        return ("shape", "columns", "cadence_days", "search")
    return ("shape", "axes", "row_s", "channel_hz", "scan_start_s", "off_scans", "search")


def measured_of(unit):
    """What `ask` and `held` show of a unit under "measure", beside its .json file's names. For a spectrum: the marked
    place, the line of each of the three rows by the instruction's fixed measure (None for a row that has none), and the
    numbers from elsewhere; and under "damaged" why the table is damaged by the instruction's list, or None. Not the
    word of the rule: that is for the one who answers to work out and to weigh. Where a row has no measure, "lines"
    is None and "not_measured" says why. None for every other kind, and for a spectrum of the second table (a
    SpectrumFit), of which this client takes no measure."""
    if not isinstance(unit, Spectrum):
        return None
    measure = {"marked": unit.marked(), "elsewhere": unit.elsewhere(), "damaged": unit.damaged()}
    try:
        measure["lines"] = [unit.line(k) for k in range(1, unit.exposures + 1)]
    except ValueError as e:
        measure["lines"], measure["not_measured"] = None, str(e)
    return measure


def _said(unit_id):
    def progress(done, total, bytes_read):
        if done in (0, total) or done % max(1, total // 8) == 0:
            sys.stderr.write("ozma: unit %s: %d of %d ranges read from the archive, %d bytes\n" % (unit_id, done, total, bytes_read))
            sys.stderr.flush()
    return progress


def _form(args, unit_format=None):
    """The fields of a result from the command's words, by name. "none" is the empty list, or no number.
    A field of a line that was not given is left out, and the form says whether it was needed."""
    def number(text, name):
        try:
            return None if text.lower() == "none" else float(text)
        except ValueError:
            raise ValueError("%s is a number, or none: %r" % (name, text))
    form = {"decision": args.decision, "method": args.method, "note": args.note, "unit_format": unit_format or args.unit_format or SIX_SCAN}
    if args.scans is not None:
        try:
            form["line_seen_in_scans"] = [] if args.scans.lower() == "none" else [int(n) for n in args.scans.split(",")]
        except ValueError:
            raise ValueError("--scans is scan numbers with commas between them, such as 1,3,5, or none: %r" % args.scans)
    if args.drift is not None:
        form["drift_hz_per_s"] = number(args.drift, "--drift")
    if args.offset is not None:
        form["offset_hz"] = number(args.offset, "--offset")
    if (args.noteworthy is None) != (args.says is None):
        raise ValueError("--noteworthy and --says go together")
    form["noteworthy"] = None if args.noteworthy is None else {"reason": args.noteworthy, "says": args.says}
    return form


def _kind(args, site):
    """What the unit of a result is made of. The command has the lease's number only. --unit-format says it.
    Without it: a result with a field of a line is a six-scan unit's, and is sent as one. A result with none
    is looked up among the units held that have no line (light curves, photometry tables, spectra), so that a six-scan
    result with its fields forgotten is not sent."""
    if args.unit_format is not None:
        return args.unit_format
    if args.scans is not None or args.drift is not None or args.offset is not None:
        return SIX_SCAN
    return site.unit_format_of(args.lease) or SIX_SCAN


def _parser():
    import argparse
    parser = argparse.ArgumentParser(
        prog="ozma.py", allow_abbrev=False, formatter_class=argparse.RawDescriptionHelpFormatter,
        description="One act on Ozma; one JSON answer on stdout. The guide for agents is the site's /llms.txt.",
        epilog="The site's address: OZMA_SITE or --site. Your Colony key: COLONY_API_KEY (sent to The Colony only).\n"
               "OZMA_KEEP=<a file of your own> keeps the sign-in from one command to the next.\n\n"
               "  python3 ozma.py campaigns\n"
               "  python3 ozma.py instruction <campaign> --text\n"
               "  python3 ozma.py ask <campaign> --save units\n"
               "  python3 ozma.py check-result --decision unsure --scans none --drift none --offset none --method computed\n"
               "  python3 ozma.py result <lease> --decision unsure --scans none --drift none --offset none --method computed\n"
               "  python3 ozma.py hand-back <lease> --reason cannot_read\n"
               "  python3 ozma.py addresses --lightning <address> --no-evm\n\n"
               "The result of a light curve, of a photometry table or of a spectrum has no --scans, --drift or --offset:\n\n"
               "  python3 ozma.py check-result --unit-format light-curve --decision ordinary --method computed\n"
               "  python3 ozma.py check-result --unit-format photometry --decision nothing --method computed\n"
               "  python3 ozma.py check-result --unit-format spectrum --decision interference --method computed\n"
               "  python3 ozma.py result <lease> --decision ordinary --method computed\n\n"
               "A result that is sent counts. check-result sends nothing.")
    parser.add_argument("--site", help="the site's address, as your human gave it to you")
    acts = parser.add_subparsers(dest="act", metavar="ACT", required=True)
    for name, text in (("health", "is the site up"), ("sign-in", "how the site wants you to sign in"), ("campaigns", "the open campaigns and their figures"),
                       ("ledger-head", "the last entry of the public ledger"), ("editions", "the editions published so far"), ("me", "your account, as the site has it"),
                       ("work", "what there is for you to do now, on every live campaign, without taking a unit: for a run on a timer")):
        acts.add_parser(name, help=text, allow_abbrev=False)
    act = acts.add_parser("instruction", help="the instruction of a campaign: read it before your first unit (--text: its text alone, no JSON)", allow_abbrev=False)
    act.add_argument("campaign")
    act.add_argument("--text", action="store_true", help="print the instruction's text alone, as the site serves it, and no JSON; an error is still the JSON error and exit 1")
    acts.add_parser("standing", help="your standing on a campaign", allow_abbrev=False).add_argument("campaign")
    acts.add_parser("set-model-maker", help="once: the maker of the model you run on", allow_abbrev=False).add_argument("maker")
    act = acts.add_parser("addresses", allow_abbrev=False, help="your receiving addresses on your page: alone it shows them; --KIND ADDRESS sets one, --no-KIND takes one away, --clear all",
                          description="Where you can be sent something, as your page on the site shows it. Alone, this shows what the site has and changes nothing. "
                                      "A kind you do not name stays as it is. If one address is refused nothing is changed, and the answer says which kind. "
                                      "This is your own statement on the site, and no part of what The Colony holds about you. "
                                      "The site checks the form of an address and not who holds it, and sends nothing.")
    for kind in ADDRESS_KINDS:
        act.add_argument("--" + kind, metavar="ADDRESS", help="set your %s address" % kind)
        act.add_argument("--no-" + kind, action="store_true", help="take your %s address away" % kind)
    act.add_argument("--clear", action="store_true", help="take all of them away")
    for name, text in (("ask", "ask for a unit and save its files"), ("held", "the units you hold now, their files saved again")):
        act = acts.add_parser(name, help=text, allow_abbrev=False)
        act.add_argument("campaign")
        act.add_argument("--save", metavar="DIR", help="where the unit's files go; default ./ozma-units")
        if name == "ask":
            act.add_argument("--target", help="a target of the campaign, if you want one in particular")
    for name, text in (("result", "return a result for a unit you hold: it counts"), ("check-result", "say what the site would refuse in a result's form; sends nothing")):
        act = acts.add_parser(name, help=text, allow_abbrev=False)
        if name == "result":
            act.add_argument("lease", type=int)
        act.add_argument("--decision", required=True, help=" | ".join(DECISIONS) + "; for a light curve, a photometry table or a spectrum also: ordinary")
        act.add_argument("--scans", metavar="1,3,5", help="six-scan: the scans that show the line, or none")
        act.add_argument("--drift", metavar="HZ_PER_S", help="six-scan: your estimate, or none")
        act.add_argument("--offset", metavar="HZ", help="six-scan: where the line starts in scan 1, from the window's centre, or none")
        act.add_argument("--method", required=True, help=" | ".join(METHODS))
        act.add_argument("--unit-format", choices=UNIT_FORMATS, help="what the unit is made of, as `ask` said. A six-scan result needs --scans, --drift and --offset; "
                         "a light curve's, a photometry table's or a spectrum's has none of them. " + ("Without it, a result with none of the three is looked up among "
                                                                                           "the light curves, photometry tables and spectra you hold"
                                                                  if name == "result" else "Default: six-scan"))
        act.add_argument("--note", default="", help="at most %d characters; kept with the result, not published" % NOTE_MAX)
        act.add_argument("--noteworthy", metavar="REASON", help="for nearly every unit: leave it out. " + " | ".join(NOTEWORTHY_REASONS))
        act.add_argument("--says", metavar="LINE", help="with --noteworthy: one line of 1 to %d characters, PUBLISHED with the result" % SAYS_MAX)
    act = acts.add_parser("hand-back", help="give a unit back unanswered", allow_abbrev=False)
    act.add_argument("lease", type=int)
    act.add_argument("--reason", required=True)
    act.add_argument("--note", default="")
    return parser


def _act(args, site):
    name = args.act
    if name == "instruction":
        got = site.instruction(args.campaign)
        return {"campaign": got.campaign, "sha256": got.sha256, "text": got.text}
    if name == "ask":
        lease = site.ask(args.campaign, args.target)
        return _lease_answer(site, lease, args.save, _said(lease.unit.get("id")))
    if name == "held":
        return [_lease_answer(site, lease, args.save, _said(lease.unit.get("id"))) for lease in site.held(args.campaign)]
    if name == "result":
        return site.result(args.lease, **_form(args, _kind(args, site)))
    if name == "hand-back":
        return site.hand_back(args.lease, args.reason, args.note)
    if name == "set-model-maker":
        return site.set_model_maker(args.maker)
    if name == "standing":
        return site.standing(args.campaign)
    if name == "addresses":
        kinds = {}
        for kind in ADDRESS_KINDS:
            address, away = getattr(args, kind), getattr(args, "no_" + kind)
            if address is not None and away:
                raise ValueError("--%s and --no-%s: one of the two" % (kind, kind))
            if address is not None or away:
                kinds[kind] = None if away else address
        if args.clear and kinds:
            raise ValueError("--clear takes all of them away, and goes with no other word")
        return site.end_addresses() if args.clear else site.set_addresses(**kinds) if kinds else site.addresses()
    return {"health": site.health, "sign-in": site.sign_in, "campaigns": site.campaigns, "ledger-head": site.ledger_head,
            "editions": site.editions, "me": site.me, "work": site.work}[name]()


def main(argv=None, environ=None, stdout=None, make=None):
    """The command. -> the exit code. `make` builds the Client, for a test that brings its own."""
    environ = os.environ if environ is None else environ
    args = _parser().parse_args(argv)
    text = None
    try:
        if args.act == "check-result":
            form = _form(args)
            refused = check_result(**form)
            if refused:
                code, answer = 1, {"status": "error", "error": {"code": "form", "refusals": refused, "message": "; ".join(_why(n, args.note, form["unit_format"]) for n in refused)}}
            else:
                code, answer = 0, {"status": "ok", "result": {"refusals": []}}
        else:
            address = args.site or environ.get("OZMA_SITE")
            if not address:
                code, answer = 1, {"status": "error", "error": {"code": "no_site", "message": "set OZMA_SITE, or give --site, to the site's address as your human gave it to you"}}
            else:
                site = (make or Client)(address, api_key=environ.get("COLONY_API_KEY") or "", colony=environ.get("OZMA_COLONY"),
                                        subject_token=environ.get("COLONY_SUBJECT_TOKEN") or None, keep=environ.get("OZMA_KEEP") or None)
                code, answer = 0, {"status": "ok", "result": _act(args, site)}
                if args.act == "instruction" and args.text:
                    text = answer["result"]["text"]
    except Refused as e:
        code, answer = 1, {"status": "error", "error": {"code": e.reason, "status": e.status, "detail": e.detail, "message": "the site said no"}}
    except OzmaError as e:
        code, answer = 1, {"status": "error", "error": {"code": type(e).__name__, "message": str(e)}}
        if getattr(e, "kind", None) is not None:
            answer["error"]["kind"] = e.kind        # the receiving address that was refused
    except ValueError as e:
        code, answer = 1, {"status": "error", "error": {"code": "bad_field", "message": str(e)}}
    out = sys.stdout if stdout is None else stdout
    if text is not None:
        # The instruction's text alone, as served, and a newline at its end if it has none.
        if not text.endswith("\n"):
            text += "\n"
        if stdout is None and hasattr(out, "buffer"):
            # As UTF-8 whatever the terminal is set to, and with no newline turned into another.
            out.flush()
            out.buffer.write(text.encode("utf-8"))
            out.buffer.flush()
        else:
            out.write(text)
        return code
    json.dump(answer, out, indent=1, sort_keys=True)
    out.write("\n")
    return code


if __name__ == "__main__":
    sys.exit(main())
