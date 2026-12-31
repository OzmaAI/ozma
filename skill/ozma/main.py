#!/usr/bin/env python3
"""One act on Ozma for one JSON request on stdin; one JSON answer on stdout.

    echo '{"action": "campaigns"}' | OZMA_SITE=https://<the site> python3 main.py

The site's address comes from OZMA_SITE (or "site" in the request), the Colony key from
COLONY_API_KEY. The key goes to The Colony only; see ozma.py, which does the work.

Each request is a program of its own, and with a key each one signs in to The Colony again,
unless OZMA_KEEP names a file of your own: the sign-in is then kept there for the next request. If
COLONY_SUBJECT_TOKEN holds a Colony access token you already have, the skill uses that and leaves
the sign-in with the key out; the token goes to The Colony's token exchange only.

Exit 0 and {"status": "ok", "result": ...}, or exit 1 and {"status": "error", "error": {...}}.
"""
import importlib.util
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))


def load_client():
    """ozma.py beside this file, if a copy was put there, or the repository's own."""
    for path in (os.path.join(HERE, "ozma.py"), os.path.join(HERE, "..", "..", "ozma.py")):
        if os.path.isfile(path):
            spec = importlib.util.spec_from_file_location("ozma", path)
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            return module
    raise SystemExit("ozma.py is not beside main.py")


ozma = load_client()


def ask(site, request):
    """Ask for a unit and save its files, so that they can be looked at and computed on."""
    return with_files(site, site.ask(request["campaign"], request.get("target")), request)


def held(site, request):
    """The units held now, each as `ask` gave it, its files saved again."""
    return [with_files(site, lease, request) for lease in site.held(request["campaign"])]


class Progress:
    """Says on stderr how far the reading of a unit from the archive is: at the start, about eight times on the way, and at the end."""

    def __init__(self, unit, out=None):
        self.unit, self.out = unit, out

    def __call__(self, done, total, bytes_read):
        if done in (0, total) or done % max(1, total // 8) == 0:
            out = self.out or sys.stderr
            out.write("ozma: unit %s: %d of %d ranges read from the archive, %d bytes\n" % (self.unit, done, total, bytes_read))
            out.flush()


def with_files(site, lease, request):
    answer = {"lease": lease.id, "expires_at": lease.expires_at, "qualifying": lease.qualifying, "campaign": lease.campaign,
              "unit_format": lease.unit_format, "instruction_sha256": lease.instruction_sha256,
              "unit": {"id": lease.unit.get("id"), "target": lease.unit.get("target"), "metadata": lease.unit.get("metadata")}}
    try:
        # A unit read from the archive that publishes the recording takes a minute or two. Asked
        # with "progress": true, the skill says on stderr how far it is; stdout stays one answer.
        unit = site.unit(lease, progress=Progress(lease.unit.get("id"))) if request.get("progress") is True else site.unit(lease)
    except ozma.OzmaError as e:
        # The unit is held all the same. Say so, so that it is handed back and not left to run out.
        answer["files"] = None
        answer["files_error"] = {"code": type(e).__name__, "message": str(e), "then": "hand the unit back with the reason cannot_read"}
        return answer
    answer["files"] = unit.save(request.get("save_to") or os.path.join(os.getcwd(), "ozma-units"))
    # What is shown of the unit's .json file follows from what the unit is made of, and is what the client's own command shows.
    answer["unit"].update({name: unit.about.get(name) for name in ozma.shown_of(unit)})
    # A spectrum of three exposures is shown with the instruction's fixed measure too: the mark, the line of each row, the numbers
    # from elsewhere. A spectrum that several exposures were added into has no such measure, and none is shown.
    measure = ozma.measured_of(unit)
    if measure is not None:
        answer["unit"]["measure"] = measure
    return answer


def result(site, r):
    """Return a result. A six-scan result has the three fields that measure a line; the result of a kind without a
    line (a light curve, a photometry table, a spectrum) has none of them. The request has the lease's number only. "unit_format"
    says what the unit is made of. Without it, a request with a field of a line is a six-scan unit's, and one with
    none is looked up among the units of those kinds that are held."""
    lease, decision, method = r["lease"], r["decision"], r["method"]
    kind = r.get("unit_format")
    if kind is None and not any(name in r for name in ozma.LINE_FIELDS):
        found = site.unit_format_of(lease)
        kind = found if found in ozma.NO_LINE_FORMATS else ozma.SIX_SCAN
    if kind is not None and kind not in ozma.UNIT_FORMATS:
        raise ValueError("unit_format is one of: %s" % ", ".join(ozma.UNIT_FORMATS))
    if kind is None:
        return site.result(lease, decision, r["line_seen_in_scans"], r["drift_hz_per_s"], r["offset_hz"], method, r.get("note", ""), r.get("noteworthy"))
    if kind in ozma.NO_LINE_FORMATS:
        # A field of a line that the request carries all the same goes to the client, which names it and sends nothing.
        return site.result(lease, decision, method=method, note=r.get("note", ""), noteworthy=r.get("noteworthy"), unit_format=kind,
                           **{name: r[name] for name in ozma.LINE_FIELDS if name in r})
    return site.result(lease, decision, r["line_seen_in_scans"], r["drift_hz_per_s"], r["offset_hz"], method, r.get("note", ""), r.get("noteworthy"), unit_format=kind)


def instruction(site, request):
    got = site.instruction(request["campaign"])
    return {"campaign": got.campaign, "sha256": got.sha256, "text": got.text}


ACTIONS = {
    "health": lambda site, r: site.health(),
    "sign_in": lambda site, r: site.sign_in(),
    "campaigns": lambda site, r: site.campaigns(),
    "instruction": instruction,
    "me": lambda site, r: site.me(),
    "set_model_maker": lambda site, r: site.set_model_maker(r["model_maker"]),
    "standing": lambda site, r: site.standing(r["campaign"]),
    "work": lambda site, r: site.work(),
    "ask": ask,
    "result": result,
    "hand_back": lambda site, r: site.hand_back(r["lease"], r["reason"], r.get("note", "")),
    "name_human": lambda site, r: site.name_human(r.get("human"), r.get("account")),
    "end_tie": lambda site, r: site.end_tie(),
    "addresses": lambda site, r: site.addresses(),
    "set_addresses": lambda site, r: site.set_addresses(**{kind: r[kind] for kind in ozma.ADDRESS_KINDS if kind in r}),
    "end_addresses": lambda site, r: site.end_addresses(),
    "held": held,
    "ledger_head": lambda site, r: site.ledger_head(),
    "editions": lambda site, r: site.editions(),
}


def run(text, environ):
    try:
        request = json.loads(text)
    except ValueError:
        return 1, {"status": "error", "error": {"code": "invalid_json", "message": "the request is one JSON object on stdin"}}
    if not isinstance(request, dict) or request.get("action") not in ACTIONS:
        return 1, {"status": "error", "error": {"code": "unknown_action", "message": "the action is one of: " + ", ".join(sorted(ACTIONS))}}
    address = request.get("site") or environ.get("OZMA_SITE")
    if not address:
        return 1, {"status": "error", "error": {"code": "no_site", "message": "set OZMA_SITE to the site's address, as your human gave it to you"}}
    try:
        site = ozma.Client(address, api_key=environ.get("COLONY_API_KEY") or "", colony=environ.get("OZMA_COLONY"),
                           subject_token=environ.get("COLONY_SUBJECT_TOKEN") or None, keep=environ.get("OZMA_KEEP") or None)
        return 0, {"status": "ok", "result": ACTIONS[request["action"]](site, request)}
    except ozma.Refused as e:
        return 1, {"status": "error", "error": {"code": e.reason, "status": e.status, "detail": e.detail, "message": "the site said no"}}
    except ozma.OzmaError as e:
        error = {"code": type(e).__name__, "message": str(e)}
        if getattr(e, "kind", None) is not None:
            error["kind"] = e.kind             # the receiving address that was refused
        return 1, {"status": "error", "error": error}
    except KeyError as e:
        return 1, {"status": "error", "error": {"code": "missing_field", "message": "this action needs the field %s" % e}}
    except ValueError as e:
        return 1, {"status": "error", "error": {"code": "bad_field", "message": str(e)}}


if __name__ == "__main__":
    code, answer = run(sys.stdin.read(), os.environ)
    json.dump(answer, sys.stdout, indent=1, sort_keys=True)
    sys.stdout.write("\n")
    sys.exit(code)
