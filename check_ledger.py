#!/usr/bin/env python3
"""Check Ozma's ledger without trusting Ozma.

The ledger is a hash chain of every result received. This program needs only Python's standard
library. It reads entries from a file (or fetches them from a site) and checks that

  - the places run 1, 2, 3, ... with none missing;
  - every entry names the hash of the entry before it;
  - every entry hashes to what it says.

If you kept the head from an earlier day (its place and hash), pass it with --trust: the check
then also shows that nothing up to that place has been changed since.

The site answers every result with a receipt, "ledger": {"seq": N, "hash": "..."}: the entry
that commits to the result. If you kept yours, pass each with --receipt N:HASH, or a file of
them with --receipts (one JSON object a line: the receipt, or the whole answer): the chain must
still hold every one of those entries.

With a lot's edition (--edition FILE) it also opens the commitments: the edition publishes, for
every entry of the lot, the salt and the result, and each must hash to the entry's commitment.
It then works every figure of the edition out again from those results by the keep rule, and
says where the edition differs.

A real campaign's edition carries a review: before anything of the lot was published, every
real event the rule kept was delivered to a reviewer, who returned one finding for each. The
edition must hold exactly those findings. With the review itself (--review FILE, the edition's
third file) it also checks that the file is the one the edition names and says the same.

With the planted units' manifest as well (--private FILE) it checks that the file is the one
the edition names, that every unit has the key the manifest gives it, and the figures by
strength and by drift rate. If you saved the sealed fingerprint from the campaign's page while
the lot was live, pass it with --sealed: the manifest must be the file that was sealed then.

A result may say that its unit is noteworthy for a reason other than the question asked. Such a
result commits to that as well, and the edition lists the real units that two or more agents
marked in results that counted; the list is worked out again from the results.

What is said about an edition after it was published stands beside it, as notes that are never
changed (--notes FILE, the lot's notes.json): each must follow the one before it, the first the
edition's own SHA-256. If you saved the last note's place and fingerprint earlier, pass them
with --last: the list must still hold that note.

Usage:
  check_ledger.py --file ledger.jsonl [--trust SEQ:HASH] [--receipt SEQ:HASH]... [--receipts FILE]
                  [--edition edition.json [--private private-manifest.json [--sealed SHA256]]
                                          [--review review.json] [--notes notes.json [--last N:SHA256]]]
  check_ledger.py --edition edition.json --notes notes.json [--last N:SHA256]
  check_ledger.py --site https://example.org [--save ledger.jsonl] [--trust SEQ:HASH] [--receipt SEQ:HASH]...
  check_ledger.py --selftest VECTORS.json

The bytes that are hashed (UTF-8, lines joined by one line feed, none at the end):

  entry:       ozma-ledger-v1 / seq / prev / campaign / lot / account / commitment / at
  commitment:  ozma-result-v1 / salt / unit / account / decision / line_seen_in_scans /
               drift_hz_per_s / offset_hz / method / received_at
               and, only on a result that calls its unit noteworthy, two more:
               noteworthy_reason / noteworthy_says
  note:        ozma-edition-note-v1 / edition / n / at / prev / text

each line after the first written as name:value. Numbers are the decimal text Ozma stores
(six places) or the word null; line_seen_in_scans is the scan numbers in rising order joined
by commas; times are UTC as 2027-01-10T12:00:00Z.

A lot of light curves (one star's brightness over time) is checked by the same lines. A result
on a light curve measures no line: its line_seen_in_scans is empty and its two numbers are null,
and it commits to them so. Its decision may be the word ordinary, which votes to dismiss. For
its planted units the manifest's strength band is a depth and its drift band a duration.
"""
import argparse
import hashlib
import json
import math
import re
import sys
import urllib.request

GENESIS = "0" * 64


def sha(lines):
    return hashlib.sha256("\n".join(lines).encode("utf-8")).hexdigest()


def entry_hash(e):
    return sha([
        "ozma-ledger-v1",
        "seq:%d" % e["seq"],
        "prev:" + e["prev"],
        "campaign:" + e["campaign"],
        "lot:" + e["lot"],
        "account:%d" % e["account"],
        "commitment:" + e["commitment"],
        "at:" + e["at"],
    ])


def commitment(r):
    """A result that calls its unit noteworthy commits to that as well: two more lines, at the end.
    A result that does not has the ten lines it always had."""
    def number(v):
        return "null" if v is None else str(v)

    mark = r.get("noteworthy")
    return sha([
        "ozma-result-v1",
        "salt:" + r["salt"],
        "unit:" + r["unit"],
        "account:%d" % r["account"],
        "decision:" + r["decision"],
        "line_seen_in_scans:" + ",".join(str(n) for n in sorted(r["line_seen_in_scans"])),
        "drift_hz_per_s:" + number(r["drift_hz_per_s"]),
        "offset_hz:" + number(r["offset_hz"]),
        "method:" + r["method"],
        "received_at:" + r["received_at"],
    ] + ([] if mark is None else ["noteworthy_reason:" + mark["reason"], "noteworthy_says:" + mark["says"]]))


def check_chain(entries, trust=None):
    """Return (ok, message). entries: dicts in any order."""
    entries = sorted(entries, key=lambda e: e["seq"])
    prev = GENESIS
    for place, e in enumerate(entries, 1):
        if e["seq"] != place:
            return False, "entry %d is missing" % place
        if e["prev"] != prev:
            return False, "entry %d does not follow the one before it" % place
        if entry_hash(e) != e["hash"]:
            return False, "entry %d does not hash to what it says" % place
        prev = e["hash"]
        if trust and trust[0] == place and trust[1] != prev:
            return False, "entry %d is not the one you kept: the chain was rewritten" % place
    if trust and trust[0] > len(entries):
        return False, "the chain is shorter than the head you kept: entries were removed"
    return True, "%d entries, head %s" % (len(entries), prev)


def read_receipts(given, path):
    """Receipts as {"seq", "hash"}: from SEQ:HASH texts, and from a file of JSON lines, each a receipt
    or a site's whole answer to a result (which holds the receipt under "ledger")."""
    out = []
    for text in given or []:
        seq, _, h = text.partition(":")
        out.append({"seq": int(seq) if seq.isdigit() else seq, "hash": h})
    if path:
        with open(path, encoding="utf-8") as f:
            for line in f:
                if line.strip():
                    r = json.loads(line)
                    out.append(r["ledger"] if isinstance(r, dict) and isinstance(r.get("ledger"), dict) else r)
    for r in out:
        if not (isinstance(r, dict) and isinstance(r.get("seq"), int) and not isinstance(r["seq"], bool) and r["seq"] >= 1
                and isinstance(r.get("hash"), str) and len(r["hash"]) == 64 and all(c in "0123456789abcdef" for c in r["hash"])):
            raise ValueError("a receipt is SEQ:HASH, a place from 1 and 64 hexadecimal characters, as the site answered a result")
    return [{"seq": r["seq"], "hash": r["hash"]} for r in out]


def check_receipts(entries, receipts):
    """Return (ok, message). Each receipt names an entry by its place and its hash: the chain must hold that entry."""
    by_seq = {e["seq"]: e for e in entries}
    for r in sorted(receipts, key=lambda r: r["seq"]):
        e = by_seq.get(r["seq"])
        if e is None:
            return False, "the chain has no entry %d: it is shorter than your receipt says" % r["seq"]
        if e["hash"] != r["hash"]:
            return False, "entry %d is not the one your receipt names: the chain was rewritten" % r["seq"]
    places = ", ".join(str(n) for n in sorted(r["seq"] for r in receipts))
    return True, ("%d receipts are entries of this chain: %s" if len(receipts) != 1 else "%d receipt is an entry of this chain: %s") % (len(receipts), places)


def check_edition(entries, edition):
    """Return (ok, message). The edition lists, per entry of its lot, the salt and the result."""
    by_seq = {e["seq"]: e for e in entries}
    lot = edition["lot"]
    opened = 0
    for r in edition["results"]:
        e = by_seq.get(r["seq"])
        if e is None:
            return False, "the edition opens entry %d, which the ledger does not have" % r["seq"]
        if e["lot"] != lot or e["account"] != r["account"]:
            return False, "entry %d is not of this lot and account" % r["seq"]
        if commitment(r) != e["commitment"]:
            return False, "entry %d does not commit to the result the edition gives" % r["seq"]
        opened += 1
    in_lot = sum(1 for e in entries if e["lot"] == lot and e["campaign"] == edition["campaign"])
    if opened != in_lot:
        return False, "the ledger has %d entries for this lot and the edition opens %d" % (in_lot, opened)
    return True, "%d commitments opened" % opened


# The words that vote to dismiss an event. "ordinary" is a light curve's word: a dip of a known natural kind.
DISMISSING = ("interference", "ordinary", "nothing")
FINAL = ("kept", "dismissed", "unresolved")
Z = 1.959964  # a 95 % interval
NEAR = 0.00006  # shares are printed with four places


def word(decision):
    return "unexplained" if decision == "unexplained" else "dismissing" if decision in DISMISSING else "unsure"


def keep_rule(decisions, s):
    """What the keep rule makes of an event's counted decisions, oldest first.
    Returns (event, dismissed_at_first_look)."""
    first, total = s["first_looks"], s["first_looks"] + s["further_looks"]
    if len(decisions) < first:
        return "open", False
    if all(word(d) == "dismissing" for d in decisions[:first]):
        return "dismissed", True
    if len(decisions) < total:
        return "second_look", False
    words = [word(d) for d in decisions[:total]]
    if words.count("unexplained") >= s["keep_at_least"]:
        return "kept", False
    if words.count("dismissing") >= s["dismiss_at_least"]:
        return "dismissed", False
    return "unresolved", False


def share(k, n):
    """A share and its Wilson score interval, or (None, None) with nothing to divide by."""
    if n == 0:
        return None, None
    p, z2 = k / n, Z * Z
    centre = (p + z2 / (2 * n)) / (1 + z2 / n)
    half = Z * math.sqrt(p * (1 - p) / n + z2 / (4 * n * n)) / (1 + z2 / n)
    return p, (max(0.0, centre - half), min(1.0, centre + half))


def near(text, value):
    if text is None or value is None:
        return text is None and value is None
    return abs(float(text) - value) < NEAR


def answers(decisions):
    words = [word(d) for d in decisions]
    return {"counted": len(words), "unexplained": words.count("unexplained"),
            "dismissing": words.count("dismissing"), "unsure": words.count("unsure")}


def outcome_differs(said, units):
    """Compare one row of what became of a group of units. Returns the name of the first
    figure that differs, or None."""
    events = [u["event"] for u in units]
    want = {"units": len(units), "kept": events.count("kept"), "dismissed": events.count("dismissed"),
            "unresolved": events.count("unresolved")}
    want["finished"] = want["kept"] + want["dismissed"] + want["unresolved"]
    want["not_finished"] = want["units"] - want["finished"]
    for name, value in want.items():
        if said.get(name) != value:
            return name
    p, interval = share(want["kept"], want["finished"])
    if not near(said.get("share_kept"), p):
        return "share_kept"
    said_interval = said.get("interval_95")
    if interval is None or said_interval is None:
        return None if interval is None and said_interval is None else "interval_95"
    if len(said_interval) != 2 or not near(said_interval[0], interval[0]) or not near(said_interval[1], interval[1]):
        return "interval_95"
    return None


def check_figures(edition, private=None):
    """Return (ok, message). Work everything the edition says out again from its results.
    private: the planted units' manifest, parsed, or None."""
    rule = edition["rule"]["keep"]
    results = sorted(edition["results"], key=lambda r: r["seq"])
    units = {u["id"]: u for u in edition["units"]}
    if len(units) != len(edition["units"]):
        return False, "the edition lists a unit twice"
    counted = {}
    for r in results:
        if r["unit"] not in units:
            return False, "entry %d is on unit %s, which the edition does not list" % (r["seq"], r["unit"])
        if r["state"] not in ("qualifying", "counted", "set_aside"):
            return False, "entry %d has a state the rule does not know" % r["seq"]
        if r["state"] == "counted":
            counted.setdefault(r["unit"], []).append(r["decision"])
    for uid, u in units.items():
        decisions = counted.get(uid, [])
        event, at_first = (None, False) if u["for_qualifying"] else keep_rule(decisions, rule)
        want = dict(answers(decisions), event=event, at_first_look=at_first)
        for name, value in want.items():
            if u.get(name) != value:
                return False, "unit %s: the edition says %s is %r, and its results give %r" % (uid, name, u.get(name), value)

    figures = edition["figures"]
    states = [r["state"] for r in results]
    want = {"received": len(results), "qualifying": states.count("qualifying"), "counted": states.count("counted"),
            "set_aside": states.count("set_aside")}
    if figures["results"] != want:
        return False, "the count of results by state is not what the results give"
    events = [u for u in units.values() if not u["for_qualifying"]]
    # A planted unit with a second line beside the track (instruction version 4) is a class of its own: it is in
    # none of the figures by key, by band or of the search, and is counted and listed under figures.beside.
    for u in units.values():
        if "beside" in u and (u["beside"], u["key"]) not in (("near", "dismiss"), ("far", "keep")):
            return False, "unit %s: a line beside the track is near with the key dismiss, or far with the key keep" % u["id"]
    beside = [u for u in events if "beside" in u]
    for key in ("keep", "dismiss", None):
        differs = outcome_differs(figures["by_key"]["none" if key is None else key], [u for u in events if u["key"] == key and "beside" not in u])
        if differs:
            return False, "units keyed %s: %s is not what the units give" % (key, differs)
    said = figures.get("beside")
    if not beside:
        if said is not None:
            return False, "beside: the edition gives figures, and no unit has a line beside its track"
    else:
        if not isinstance(said, dict) or sorted(said) != ["far", "near", "units"]:
            return False, "beside: units have a line beside the track, and the edition does not count them apart"
        for which in ("near", "far"):
            differs = outcome_differs(said[which], [u for u in beside if u["beside"] == which])
            if differs:
                return False, "beside, %s: %s is not what the units give" % (which, differs)
        listed = {row.get("id"): row for row in said["units"]}
        if len(listed) != len(said["units"]) or set(listed) != {u["id"] for u in beside}:
            return False, "beside: the units listed are not the ones with a line beside the track"
        for u in beside:
            row = listed[u["id"]]
            if sorted(row) != ["class", "event", "gap_channels", "id"] or row["class"] != u["beside"] or row["event"] != u["event"] or not isinstance(row["gap_channels"], str):
                return False, "beside: unit %s is not listed as the edition's own units give it" % u["id"]
    finished = [u for u in events if u["event"] in FINAL]
    looks = sum(u["counted"] for u in finished)
    second = sum(1 for u in finished if not u["at_first_look"])
    unresolved = sum(1 for u in finished if u["event"] == "unresolved")
    labour = figures["labour"]
    want = {"events": len(finished), "counted_results": looks, "needed_second_look": second, "unresolved": unresolved,
            "not_finished": len(events) - len(finished)}
    for name, value in want.items():
        if labour.get(name) != value:
            return False, "labour: %s is not what the units give" % name
    if not near(labour.get("results_per_event"), looks / len(finished) if finished else None) \
            or not near(labour.get("share_second_look"), share(second, len(finished))[0]) \
            or not near(labour.get("share_unresolved"), share(unresolved, len(finished))[0]):
        return False, "labour: a share is not what the units give"

    by_account, by_maker = {}, {}
    for r in results:
        v = by_account.setdefault(r["account"], {"received": 0, "qualifying": 0, "counted": 0, "set_aside": 0, "keep": [], "dismiss": []})
        v["received"] += 1
        v[r["state"]] += 1
        if r["state"] != "counted":
            continue
        maker = "not stated" if r["model_maker"] is None else r["model_maker"]
        m = by_maker.setdefault(maker, {"counted": 0, "keep": [], "dismiss": []})
        m["counted"] += 1
        u = units[r["unit"]]
        if u["key"] is not None and not u["for_qualifying"]:
            v[u["key"]].append(r["decision"])
            m[u["key"]].append(r["decision"])
    said = {v["account"]: v for v in edition["volunteers"]}
    if len(said) != len(edition["volunteers"]) or set(said) != set(by_account):
        return False, "the edition's list of agents is not the accounts its results come from"
    for account, v in by_account.items():
        row = said[account]
        if any(row.get(n) != v[n] for n in ("received", "qualifying", "counted", "set_aside")) \
                or row.get("on_keep") != answers(v["keep"]) or row.get("on_dismiss") != answers(v["dismiss"]):
            return False, "account %d: the edition's counts are not what its results give" % account
    said = {m["maker"]: m for m in edition["makers"]}
    if len(said) != len(edition["makers"]) or set(said) != set(by_maker):
        return False, "the edition's list of model makers is not the makers its counted results name"
    for maker, m in by_maker.items():
        row = said[maker]
        if row.get("counted") != m["counted"] or row.get("on_keep") != answers(m["keep"]) or row.get("on_dismiss") != answers(m["dismiss"]):
            return False, "maker %s: the edition's counts are not what its results give" % maker
    ledger = edition["ledger"]
    seqs = [r["seq"] for r in results]
    if ledger["entries"] != len(seqs) or ledger["first_seq"] != (seqs[0] if seqs else None) or ledger["last_seq"] != (seqs[-1] if seqs else None):
        return False, "the edition's count of ledger entries is not what its results give"
    if private is None:
        return True, "every figure follows from the %d results (not checked without --private: the keys, and the figures by strength and drift)" % len(results)

    planted = {u["id"]: u for u in private["units"]}
    if set(planted) != set(units):
        return False, "the manifest and the edition do not list the same units"
    for uid, u in units.items():
        if u["key"] != planted[uid]["key"] or u["for_qualifying"] != planted[uid]["for_qualifying"]:
            return False, "unit %s: the edition's key is not the manifest's" % uid
        planting = planted[uid].get("planting") or {}
        if u.get("beside") != (planting.get("beside") or {}).get("class"):
            return False, "unit %s: the edition and the manifest do not agree on a line beside the track" % uid
        if "beside" in u and not u["for_qualifying"] and listed[uid]["gap_channels"] != planting["beside"].get("gap_channels"):
            return False, "unit %s: the gap the edition lists is not the manifest's" % uid
    for which, name in (("strength_band", "completeness_by_strength"), ("drift_band", "completeness_by_drift")):
        groups = {}
        for u in events:
            if u["key"] == "keep" and "beside" not in u:
                groups.setdefault(planted[u["id"]]["planting"][which], []).append(u)
        said = {row["band"]: row for row in figures[name]}
        if len(said) != len(figures[name]) or set(said) != set(groups):
            return False, "%s: the bands are not the manifest's" % name
        for band, of in groups.items():
            differs = outcome_differs(said[band], of)
            if differs:
                return False, "%s, band %s: %s is not what the units give" % (name, band, differs)
    # The search program's own completeness: of the hidden units keyed keep that the manifest
    # gives the search's hits for, those with a hit in every scan the line was planted in.
    bands, everything = {}, {"searched": 0, "found": 0, "not_searched": 0}
    for u in units.values():
        if u["for_qualifying"] or u["key"] != "keep" or "beside" in u:
            continue
        planting = planted[u["id"]]["planting"]
        scans, hits = planting.get("scans"), planting.get("search_hit_scans")
        row = bands.setdefault(planting["strength_band"], {"searched": 0, "found": 0})
        if not isinstance(scans, list) or not scans or not isinstance(hits, list):
            everything["not_searched"] += 1
            continue
        found = all(k in hits for k in scans)
        for count in (row, everything):
            count["searched"] += 1
            count["found"] += 1 if found else 0
    said = figures.get("search")
    if everything["searched"] == 0:
        if said is not None:
            return False, "search: the edition gives figures, and the manifest gives no hits"
    else:
        if not isinstance(said, dict):
            return False, "search: the manifest gives the search's hits, and the edition gives no figures"
        if any(said.get(name) != value for name, value in everything.items()):
            return False, "search: the counts are not what the manifest gives"
        rows = {row["band"]: row for row in said.get("by_strength", [])}
        wanted = {band: row for band, row in bands.items() if row["searched"]}
        if len(rows) != len(said.get("by_strength", [])) or set(rows) != set(wanted):
            return False, "search: the bands are not the manifest's"
        for where, row, want in [("all", said, everything)] + [("band " + band, rows[band], wanted[band]) for band in sorted(wanted)]:
            p, interval = share(want["found"], want["searched"])
            if row.get("searched") != want["searched"] or row.get("found") != want["found"] or not near(row.get("share_found"), p) \
                    or len(row.get("interval_95") or []) != 2 or not near(row["interval_95"][0], interval[0]) or not near(row["interval_95"][1], interval[1]):
                return False, "search, %s: not what the manifest gives" % where
    return True, "every figure follows from the %d results and the manifest" % len(results)


def check_private(edition, private_bytes, sealed=None):
    """Return (ok, message). The manifest must be the file the edition names, and the file
    that was sealed while the lot was live if you kept that fingerprint."""
    digest = hashlib.sha256(private_bytes).hexdigest()
    if digest != edition["manifests"]["private_sha256"]:
        return False, "this is not the manifest the edition names"
    if sealed is not None and digest != sealed.strip().lower():
        return False, "the manifest is not the one that was sealed: its fingerprint is not the one you kept"
    return True, "the manifest is the one the edition names" + (" and the one that was sealed" if sealed is not None else "")


def one_line(text, most):
    """One line of text a page can show, as the site reads it: nothing to trim, no control character."""
    return (isinstance(text, str) and text != "" and text == text.strip(" \n\r\t\v\0") and len(text) <= most
            and not any(ord(c) < 32 or ord(c) == 127 or c in "\u2028\u2029" for c in text))


def finding_ok(f):
    if f.get("finding") == "explained":
        return one_line(f.get("explanation"), 500)
    return f.get("finding") == "not_explained" and f.get("explanation") is None


def check_review(edition, review_bytes=None):
    """Return (ok, message). The edition of a real campaign holds one finding for every real
    event the rule kept, and for no other unit; a test range's edition holds no review.
    Call it after check_figures, which shows that the units' events follow from the results.
    review_bytes: review.json as the site serves it, or None."""
    kind = edition.get("campaign_kind")
    said = edition.get("review")
    if kind not in ("real", "test_range"):
        return False, "the edition does not say whether its campaign is real or a test range"
    if kind == "test_range":
        if said is not None or review_bytes is not None:
            return False, "a test range's edition has no review"
        return True, "a test range: its edition has no review"
    if not isinstance(said, dict):
        return False, "a real campaign's edition must carry its review, and this one has none"
    units = {u["id"]: u for u in edition["units"]}
    kept = sorted(uid for uid, u in units.items() if u["key"] is None and not u["for_qualifying"] and u["event"] == "kept")
    findings = said.get("findings")
    if not isinstance(findings, list) or not all(isinstance(f, dict) for f in findings):
        return False, "the review's findings are not a list"
    if [f.get("unit") for f in findings] != kept:
        return False, "the review's findings are not on exactly the %d real events the rule kept, in order" % len(kept)
    for f in findings:
        if sorted(f) != ["explanation", "finding", "target", "unit"] or not finding_ok(f):
            return False, "unit %s: the finding is neither explained (by a line of text) nor not_explained" % f["unit"]
        if f["target"] != units[f["unit"]]["target"]:
            return False, "unit %s: the finding names another target than the unit" % f["unit"]
    explained = sum(1 for f in findings if f["finding"] == "explained")
    if said.get("explained") != explained or said.get("not_explained") != len(findings) - explained:
        return False, "the review's counts are not what its findings give"
    if not one_line(said.get("reviewer"), 120):
        return False, "the review does not name its reviewer"
    message = "the review by %s has a finding for each of the %d real events the rule kept: %d explained, %d not yet explained" % (
        said["reviewer"], len(kept), explained, len(kept) - explained)
    if review_bytes is None:
        return True, message + " (review.json itself not checked without --review)"
    if hashlib.sha256(review_bytes).hexdigest() != said.get("sha256") or len(review_bytes) != said.get("bytes"):
        return False, "this is not the review the edition names"
    try:
        review = json.loads(review_bytes.decode("utf-8"))
    except ValueError:
        return False, "the review is not JSON"
    if not isinstance(review, dict) or not isinstance(review.get("findings"), list):
        return False, "the review is not an object with findings"
    for name in ("campaign", "lot"):
        if review.get(name) != edition[name]:
            return False, "the review is of another %s" % name
    for name in ("reviewer", "reviewed_on", "delivery_sha256"):
        if review.get(name) != said.get(name):
            return False, "review.json and the edition differ on %s" % name
    theirs = sorted(((f.get("unit"), f.get("finding"), f.get("explanation")) for f in review["findings"] if isinstance(f, dict)), key=lambda t: str(t[0]))
    if len(theirs) != len(review["findings"]) or theirs != [(f["unit"], f["finding"], f["explanation"]) for f in findings]:
        return False, "review.json and the edition differ on the findings"
    return True, message + "; review.json is the file the edition names and says the same"


REASONS = ("regular_structure", "unusual_interference", "data_fault", "other")
NOTEWORTHY_AT_LEAST = 2


def mark_ok(mark):
    """What a result may say is noteworthy, as the site takes it: a reason from the list and one line without an address."""
    if not isinstance(mark, dict) or sorted(mark) != ["reason", "says"] or mark["reason"] not in REASONS:
        return False
    says = mark["says"]
    return one_line(says, 200) and "http" not in says.lower() and "www." not in says.lower()


def check_noteworthy(edition):
    """Return (ok, message). The edition lists the real units that two or more different agents marked as
    noteworthy, in results that counted; work that list out again from the units and the results.
    An edition from before the field has no list, and then no result of it may carry a mark."""
    marked = [r for r in sorted(edition["results"], key=lambda r: r["seq"]) if "noteworthy" in r]
    for r in marked:
        if not mark_ok(r["noteworthy"]):
            return False, "entry %d: what it says is noteworthy is not a reason from the list and one line" % r["seq"]
    said = edition.get("noteworthy")
    if said is None:
        if marked:
            return False, "entry %d calls its unit noteworthy, and the edition has no list of such units" % marked[0]["seq"]
        return True, "an edition from before a result could call its unit noteworthy"
    if not isinstance(said, dict) or sorted(said) != ["at_least", "since", "units"] or not isinstance(said["units"], list):
        return False, "noteworthy: not a day, a number and a list of units"
    if said["at_least"] != NOTEWORTHY_AT_LEAST or not isinstance(said["since"], str) or not re.match(r"^\d{4}-\d{2}-\d{2}$", said["since"]):
        return False, "noteworthy: a unit is listed at %d marks, since a day" % NOTEWORTHY_AT_LEAST
    names = {v["account"]: v["username"] for v in edition["volunteers"]}
    marks = {}
    for r in marked:
        if r["state"] == "counted":
            marks.setdefault(r["unit"], []).append(
                {"account": r["account"], "username": names.get(r["account"]), "seq": r["seq"], "reason": r["noteworthy"]["reason"], "says": r["noteworthy"]["says"]})
    want = [{"unit": u["id"], "target": u["target"], "event": u["event"], "marks": marks[u["id"]]} for u in edition["units"]
            if u["key"] is None and len(set(m["account"] for m in marks.get(u["id"], []))) >= NOTEWORTHY_AT_LEAST]
    if said["units"] != want:
        listed = [u.get("unit") if isinstance(u, dict) else None for u in said["units"]]
        if listed != [u["unit"] for u in want]:
            return False, "noteworthy: the edition lists %d units, and its results give %d: %s" % (len(listed), len(want), ", ".join(u["unit"] for u in want) or "none")
        differs = next(w["unit"] for s, w in zip(said["units"], want) if s != w)
        return False, "noteworthy: unit %s is not listed with the marks its results give" % differs
    return True, "%d results call their unit noteworthy; %d real units were marked by %d or more agents, as listed" % (len(marked), len(want), NOTEWORTHY_AT_LEAST)


def note_hash(edition_sha256, note):
    return sha(["ozma-edition-note-v1", "edition:" + edition_sha256, "n:%d" % note["n"], "at:" + note["at"], "prev:" + note["prev"], "text:" + note["text"]])


def check_notes(edition_bytes, notes, last=None):
    """Return (ok, message). notes: notes.json of a published lot, parsed. The notes stand beside the
    edition whose bytes these are, each follows the one before it, and none was changed.
    last: "N:SHA256" of the last note you kept earlier, if you kept one; a list that was cut or made again is then seen."""
    digest = hashlib.sha256(edition_bytes).hexdigest()
    if not isinstance(notes, dict) or not isinstance(notes.get("notes"), list):
        return False, "the notes are not an object with a list of notes"
    if notes.get("edition_sha256") != digest:
        return False, "the notes are beside another edition than this file"
    prev = digest
    for place, note in enumerate(notes["notes"], 1):
        if not isinstance(note, dict) or sorted(note) != ["at", "n", "prev", "sha256", "text"]:
            return False, "note %d does not have the form of a note" % place
        if note["n"] != place:
            return False, "note %d is missing" % place
        if note["prev"] != prev:
            return False, "note %d does not follow the one before it" % place
        if not isinstance(note["text"], str) or not isinstance(note["at"], str) or note_hash(digest, note) != note["sha256"]:
            return False, "note %d does not hash to what it says" % place
        prev = note["sha256"]
    if last is not None:
        n, _, kept = last.partition(":")
        if not n.isdigit() or int(n) < 1:
            return False, "--last is N:SHA256, the place and the fingerprint of a note you kept"
        if int(n) > len(notes["notes"]):
            return False, "there are fewer notes than when you kept note %s: notes were removed" % n
        if notes["notes"][int(n) - 1]["sha256"] != kept.strip().lower():
            return False, "note %s is not the one you kept: the notes were made again" % n
    return True, "%d notes beside the edition, each following the one before" % len(notes["notes"])


def fetch(site):
    entries, after = [], 0
    while True:
        url = "%s/api/v1/ledger?after=%d" % (site.rstrip("/"), after)
        with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "ozma-ledger-check/1"}), timeout=30) as resp:
            page = json.load(resp)
        entries.extend(page["entries"])
        if not page["more"] or not page["entries"]:
            return entries
        after = page["entries"][-1]["seq"]


def selftest(path):
    with open(path, encoding="utf-8") as f:
        vectors = json.load(f)
    bad = 0
    for v in vectors["entries"]:
        bad += entry_hash(v["entry"]) != v["hash"]
    for v in vectors["commitments"]:
        bad += commitment(v["result"]) != v["commitment"]
    total = len(vectors["entries"]) + len(vectors["commitments"])
    print("selftest: %d of %d vectors agree" % (total - bad, total))
    return 0 if bad == 0 and total > 0 else 1


def main():
    p = argparse.ArgumentParser(description="Check Ozma's ledger.", allow_abbrev=False)
    p.add_argument("--file")
    p.add_argument("--site")
    p.add_argument("--save")
    p.add_argument("--trust")
    p.add_argument("--edition")
    p.add_argument("--private")
    p.add_argument("--sealed")
    p.add_argument("--review")
    p.add_argument("--notes")
    p.add_argument("--last")
    p.add_argument("--receipt", action="append")
    p.add_argument("--receipts")
    p.add_argument("--selftest")
    a = p.parse_args()
    if a.selftest:
        return selftest(a.selftest)
    if (a.notes and not a.edition) or (a.last and not a.notes):
        p.error("--notes goes with --edition, and --last with --notes")
    if (a.receipt or a.receipts) and not a.file and not a.site:
        p.error("--receipt and --receipts go with --file or --site: a receipt is looked up in the chain")
    if a.notes and not a.file and not a.site:
        # The notes of an edition need the edition's bytes and nothing of the ledger.
        with open(a.edition, "rb") as f:
            edition_bytes = f.read()
        with open(a.notes, encoding="utf-8") as f:
            ok, message = check_notes(edition_bytes, json.load(f), a.last)
        print(("OK: " if ok else "BROKEN: ") + message)
        return 0 if ok else 1
    if bool(a.file) == bool(a.site):
        p.error("give --file or --site")
    if (a.private and not a.edition) or (a.sealed and not a.private) or (a.review and not a.edition):
        p.error("--private and --review go with --edition, and --sealed with --private")
    if a.file:
        with open(a.file, encoding="utf-8") as f:
            entries = [json.loads(line) for line in f if line.strip()]
    else:
        entries = fetch(a.site)
        if a.save:
            with open(a.save, "w", encoding="utf-8") as f:
                for e in entries:
                    f.write(json.dumps(e, sort_keys=True) + "\n")
    trust = None
    if a.trust:
        seq, _, h = a.trust.partition(":")
        trust = (int(seq), h)
    ok, message = check_chain(entries, trust)
    print(("OK: " if ok else "BROKEN: ") + message)
    if ok and (a.receipt or a.receipts):
        try:
            receipts = read_receipts(a.receipt, a.receipts)
        except (ValueError, OSError) as e:
            p.error(str(e))
        ok, message = check_receipts(entries, receipts)
        print(("OK: " if ok else "BROKEN: ") + message)
    if ok and a.edition:
        with open(a.edition, "rb") as f:
            edition_bytes = f.read()
        edition = json.loads(edition_bytes.decode("utf-8"))
        ok, message = check_edition(entries, edition)
        print(("OK: " if ok else "BROKEN: ") + message)
        private = None
        if ok and a.private:
            with open(a.private, "rb") as f:
                private_bytes = f.read()
            ok, message = check_private(edition, private_bytes, a.sealed)
            print(("OK: " if ok else "BROKEN: ") + message)
            private = json.loads(private_bytes.decode("utf-8")) if ok else None
        if ok:
            ok, message = check_figures(edition, private)
            print(("OK: " if ok else "BROKEN: ") + message)
        if ok:
            review_bytes = None
            if a.review:
                with open(a.review, "rb") as f:
                    review_bytes = f.read()
            ok, message = check_review(edition, review_bytes)
            print(("OK: " if ok else "BROKEN: ") + message)
        if ok:
            ok, message = check_noteworthy(edition)
            print(("OK: " if ok else "BROKEN: ") + message)
        if ok and a.notes:
            with open(a.notes, encoding="utf-8") as f:
                ok, message = check_notes(edition_bytes, json.load(f), a.last)
            print(("OK: " if ok else "BROKEN: ") + message)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
