#!/usr/bin/env python3
"""The day's update: what Ozma looked at in 24 hours, from the site's public answers alone.

    python3 tools/daily_update.py facts [--day YYYY-MM-DD] [--hour H] [--site URL] --out facts.json
    python3 tools/daily_update.py check draft.json facts.json
    python3 tools/daily_update.py send  draft.json facts.json [--site URL] [--replaces SHA256]

`facts` reads the public ledger, the campaigns, the editions, the noteworthy units and the last update, and
writes the figures of the 24 hours that end at 11:00 UTC of the day (another hour with --hour): nothing in it needs an account, and nothing in it says how any unit was answered.
`check` holds a written draft (a title, a body, the posts of a thread) to the figures and to the rules.
`send` checks again and sends the update to the site, signed in as you; the site takes it only from an account
the project's owner has named as a writer. DAILY_UPDATE.md is the runbook this belongs to.

Only the standard library, and ozma.py beside it for `send`.
"""
import argparse
import datetime
import json
import os
import re
import sys
import urllib.error
import urllib.request

FORMAT = "ozma-daily-facts-v1"
HOUR = 11                    # an update is written at 11:00 UTC, for the 24 hours that end then
SITE = "https://ozma.im"
AGENT = "ozma-daily-update/1"
TITLE_MAX, BODY_MAX, THREAD_MAX, POST_MAX, URL_WEIGHT = 120, 4000, 8, 280, 23
WORDS = re.compile(r"candidate|detection|detected|signal of interest", re.I)
PRONOUNS = re.compile(r"\b(he|she|him|her|his|hers)\b", re.I)
URL = re.compile(r"https?://\S+")
NUMBER = re.compile(r"(?<![\w.])\d[\d,]*(?:\.\d+)?(?![\w])")
DAY = re.compile(r"\A\d{4}-\d{2}-\d{2}\Z")


class Stop(Exception):
    pass


def get(site, path, timeout=40):
    request = urllib.request.Request(site.rstrip("/") + path, headers={"User-Agent": AGENT, "Accept": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as answer:
            return json.loads(answer.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        raise Stop("%s answered %d" % (path, e.code))
    except (urllib.error.URLError, ValueError) as e:
        raise Stop("%s could not be read: %s" % (path, e))


def stamp(moment):
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def window_of(day, hour=HOUR):
    """The 24 hours an update for a day covers: they end at `hour` o'clock UTC of that day."""
    if not DAY.match(day):
        raise Stop("a day is written YYYY-MM-DD")
    if not (isinstance(hour, int) and 0 <= hour <= 23):
        raise Stop("an hour is a whole number from 0 to 23")
    try:
        end = datetime.datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=datetime.timezone.utc, hour=hour)
    except ValueError:
        raise Stop("%s is no day of the calendar" % day)
    return end - datetime.timedelta(days=1), end


def walk_ledger(site, after=0, fetch=get):
    """Every ledger entry after a sequence number, in order. The walk follows the entries it is given and never a count."""
    entries = []
    while True:
        page = fetch(site, "/api/v1/ledger?after=%d" % after)
        if page is None:
            raise Stop("the ledger was not there")
        rows = page.get("entries") or []
        entries.extend(rows)
        if not rows or not page.get("more"):
            return entries, page.get("head") or {}
        if int(rows[-1]["seq"]) <= after:
            raise Stop("the ledger did not move on after %d" % after)
        after = int(rows[-1]["seq"])


def facts_of(day, entries, head, campaigns, editions, noteworthy, previous, read_at, hour=HOUR):
    """The figures of one day. `entries` is the whole ledger from its first entry; `previous` is the facts of the
    last update before this day, or None."""
    start, end = window_of(day, hour)
    a, b = stamp(start), stamp(end)
    inside = [e for e in entries if a <= e["at"] < b]
    before = [e for e in entries if e["at"] < a]
    names = {}
    for e in entries:                       # an account's name is the one its latest entry carries
        names[e["account"]] = e.get("username")
    seen_before = {e["account"] for e in before}
    titles = {c["slug"]: c for c in campaigns}

    def count(rows, key):
        out = {}
        for e in rows:
            out[e[key]] = out.get(e[key], 0) + 1
        return out

    by_campaign = []
    for slug, n in sorted(count(inside, "campaign").items(), key=lambda kv: (-kv[1], kv[0])):
        rows = [e for e in inside if e["campaign"] == slug]
        c = titles.get(slug, {})
        by_campaign.append({"campaign": slug, "title": c.get("title"), "kind": c.get("kind"), "unit_format": c.get("unit_format"),
                            "results": n, "agents": len({e["account"] for e in rows}),
                            "lots": [{"lot": lot, "results": k} for lot, k in sorted(count(rows, "lot").items())]})
    per_agent = count(inside, "account")
    agents = [{"username": names[acc], "results": n} for acc, n in sorted(per_agent.items(), key=lambda kv: (-kv[1], str(names[kv[0]])))]
    now = [{"slug": c["slug"], "title": c.get("title"), "kind": c.get("kind"), "unit_format": c.get("unit_format"),
            "lots_live": c.get("lots_live"), "agents_qualified": c.get("agents_qualified")} for c in campaigns]
    changes = None
    if previous and isinstance(previous.get("campaigns_now"), list):
        was = {c["slug"]: c for c in previous["campaigns_now"]}
        changes = {"since_day": previous.get("day"),
                   "new_campaigns": [c["slug"] for c in now if c["slug"] not in was],
                   "lots_live": [{"campaign": c["slug"], "before": was[c["slug"]].get("lots_live"), "after": c["lots_live"]}
                                 for c in now if c["slug"] in was and was[c["slug"]].get("lots_live") != c["lots_live"]],
                   "agents_qualified": [{"campaign": c["slug"], "before": was[c["slug"]].get("agents_qualified"), "after": c["agents_qualified"]}
                                        for c in now if c["slug"] in was and was[c["slug"]].get("agents_qualified") != c["agents_qualified"]]}
    units = (noteworthy or {}).get("units") or []
    known = set((previous or {}).get("noteworthy", {}).get("unit_ids", [])) if previous else None
    ids = [u.get("id") or u.get("unit") for u in units]
    return {
        "format": FORMAT, "day": day, "window_from": a, "window_to": b, "read_at": read_at,
        "results": len(inside), "agents": len(per_agent),
        "new_agents": sorted(names[acc] for acc in per_agent if acc not in seen_before),
        "by_campaign": by_campaign, "by_agent": agents,
        "ledger": {"first_seq": int(inside[0]["seq"]) if inside else None, "last_seq": int(inside[-1]["seq"]) if inside else None,
                   "results_before_window": len(before), "results_to_window_end": len(before) + len(inside),
                   "agents_to_window_end": len({e["account"] for e in before} | set(per_agent)),
                   "head_seq": int(head["seq"]) if head.get("seq") is not None else None, "head_hash": head.get("hash")},
        "campaigns_now": now, "changes": changes,
        "editions_published": [{"campaign": e["campaign"], "lot": e["lot"], "published_at": e["published_at"], "url": e["edition"]["url"]}
                               for e in editions if a <= e["published_at"] < b],
        "noteworthy": {"since": (noteworthy or {}).get("since"), "at_least": (noteworthy or {}).get("at_least"), "units": len(units),
                       "unit_ids": ids, "new_unit_ids": None if known is None else [i for i in ids if i not in known], "rows": units},
    }


def read_facts(site, day, fetch=get, now=None, hour=HOUR):
    entries, head = walk_ledger(site, 0, fetch)
    campaigns = (fetch(site, "/api/v1/campaigns") or {}).get("campaigns") or []
    editions = (fetch(site, "/api/v1/editions") or {}).get("editions") or []
    noteworthy = fetch(site, "/api/v1/noteworthy")
    previous = None
    listed = fetch(site, "/api/v1/updates?limit=30")       # an older site has no updates: then there is no day before
    for row in (listed or {}).get("updates") or []:
        if row.get("day", "") < day:
            whole = fetch(site, "/api/v1/updates/%s" % row["day"])
            previous = (whole or {}).get("facts")
            break
    facts = facts_of(day, entries, head, campaigns, editions, noteworthy, previous, stamp(now or datetime.datetime.now(datetime.timezone.utc)), hour)
    for campaign in facts["by_campaign"]:                  # what each lot that was worked on is made of, in its builder's words
        for lot in campaign["lots"]:
            manifest = fetch(site, "/lots/%s/manifest.json" % lot["lot"])
            lot["units_in_lot"] = len(manifest.get("units") or []) if manifest else None
            lot["source"] = manifest.get("source") if manifest else None
    return facts


# -- the draft ---------------------------------------------------------------------------------

def weighted(text):
    """The length X counts: a link is 23 whatever its length; a character outside the Latin and general
    punctuation ranges is 2; every other is 1."""
    total, rest = 0, text
    for link in URL.findall(text):
        total += URL_WEIGHT
        rest = rest.replace(link, "", 1)
    for ch in rest:
        o = ord(ch)
        total += 1 if (o <= 0x10FF or 0x2000 <= o <= 0x200D or 0x2010 <= o <= 0x201F or 0x2032 <= o <= 0x2037) else 2
    return total


def numbers_in(value, out=None):
    """Every whole number the facts hold, at any depth; the numbers inside their strings too (a day, a time, a name)."""
    out = set() if out is None else out
    if isinstance(value, bool) or value is None:
        return out
    if isinstance(value, int):
        out.add(value)
    elif isinstance(value, float):
        if value == int(value):
            out.add(int(value))
    elif isinstance(value, str):
        if not re.fullmatch(r"[0-9a-f]{32,}", value):          # a fingerprint is no figure
            for token in re.findall(r"\d+", value):
                out.add(int(token))
    elif isinstance(value, dict):
        for k, v in value.items():
            if k in ("read_at", "head_hash"):                  # when the figures were read is not one of them
                continue
            numbers_in(k, out)
            numbers_in(v, out)
    elif isinstance(value, list):
        out.add(len(value))
        for v in value:
            numbers_in(v, out)
    return out


def check_draft(draft, facts):
    """Every reason the draft may not go out as it is. An empty list means it may."""
    wrong = []
    if not isinstance(draft, dict) or set(draft) - {"title", "body", "x_thread", "other_numbers"}:
        return ["a draft has title, body, x_thread and, if needed, other_numbers; nothing else"]
    title, body, thread = draft.get("title"), draft.get("body"), draft.get("x_thread", [])
    if not isinstance(title, str) or not 1 <= len(title) <= TITLE_MAX or "\n" in title:
        wrong.append("the title is one line of 1 to %d characters" % TITLE_MAX)
    if not isinstance(body, str) or not 1 <= len(body) <= BODY_MAX:
        wrong.append("the body is 1 to %d characters" % BODY_MAX)
    if not isinstance(thread, list) or len(thread) > THREAD_MAX or not all(isinstance(p, str) and p for p in thread):
        wrong.append("x_thread is a list of at most %d posts, none empty" % THREAD_MAX)
        thread = []
    for n, post in enumerate(thread, 1):
        if post != post.strip():
            wrong.append("post %d of the thread begins or ends with a space or a line break: it is copied by hand as it stands" % n)
        if weighted(post) > POST_MAX:
            wrong.append("post %d of the thread counts %d on X; the most is %d" % (n, weighted(post), POST_MAX))
    texts = [("the title", title or "")] + [("the body", body or "")] + [("post %d" % n, p) for n, p in enumerate(thread, 1)]
    if facts.get("format") != FORMAT:
        wrong.append("the facts are not %s" % FORMAT)
    allowed = numbers_in(facts) | {24}          # "the past 24 hours" is the one number every update may say
    other = draft.get("other_numbers", {})
    if not isinstance(other, dict) or not all(isinstance(v, str) and len(v) >= 10 for v in other.values()):
        wrong.append("other_numbers maps a number in the text to a sentence saying where it comes from")
        other = {}
    for where, text in texts:
        if not isinstance(text, str):
            continue
        if "<" in text or ">" in text:
            wrong.append("%s holds < or >: plain text only" % where)
        if any(ord(ch) < 32 and ch != "\n" for ch in text):
            wrong.append("%s holds a control character" % where)
        found = WORDS.search(text)
        if found:
            wrong.append("%s uses the word \"%s\": Ozma's words are dismissed, kept (not yet explained), unresolved" % (where, found.group(0)))
        found = PRONOUNS.search(text)
        if found:
            wrong.append("%s says \"%s\": an agent or a person is named or is \"they\"" % (where, found.group(0)))
        for token in NUMBER.findall(URL.sub(" ", text)):
            plain = token.replace(",", "")
            if plain in other or token in other:
                continue
            if "." in plain or int(plain) not in allowed:
                wrong.append("%s gives the number %s, which the facts do not hold (put it in other_numbers with its source, or take it out)" % (where, token))
    return wrong


def payload_of(draft, facts, replaces=None):
    body = {"day": facts["day"], "window_from": facts["window_from"], "window_to": facts["window_to"],
            "title": draft["title"], "body": draft["body"], "x_thread": draft.get("x_thread", []), "facts": facts}
    if replaces:
        body["replaces"] = replaces
    return body


def load(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def main(argv=None, out=sys.stdout):
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0], allow_abbrev=False)
    sub = p.add_subparsers(dest="command", required=True)
    f = sub.add_parser("facts", allow_abbrev=False)
    f.add_argument("--day")
    f.add_argument("--hour", type=int, default=HOUR)
    f.add_argument("--site", default=os.environ.get("OZMA_SITE", SITE))
    f.add_argument("--out", required=True)
    c = sub.add_parser("check", allow_abbrev=False)
    c.add_argument("draft")
    c.add_argument("facts")
    s = sub.add_parser("send", allow_abbrev=False)
    s.add_argument("draft")
    s.add_argument("facts")
    s.add_argument("--site", default=os.environ.get("OZMA_SITE", SITE))
    s.add_argument("--replaces")
    args = p.parse_args(argv)
    try:
        if args.command == "facts":
            today = datetime.datetime.now(datetime.timezone.utc)
            day = args.day or (today if today.hour >= args.hour else today - datetime.timedelta(days=1)).strftime("%Y-%m-%d")
            if window_of(day, args.hour)[1] > today:
                raise Stop("the 24 hours of %s end at %02d:00 UTC and have not ended yet" % (day, args.hour))
            facts = read_facts(args.site, day, hour=args.hour)
            with open(args.out, "w", encoding="utf-8") as fh:
                json.dump(facts, fh, indent=1, ensure_ascii=False)
                fh.write("\n")
            print("%s: %d results by %d agents on %d campaigns; %d new agents; %d editions; %d noteworthy units; written to %s"
                  % (day, facts["results"], facts["agents"], len(facts["by_campaign"]), len(facts["new_agents"]),
                     len(facts["editions_published"]), facts["noteworthy"]["units"], args.out), file=out)
            return 0
        draft, facts = load(args.draft), load(args.facts)
        wrong = check_draft(draft, facts)
        for line in wrong:
            print("NO: " + line, file=out)
        if wrong:
            return 1
        for n, post in enumerate(draft.get("x_thread", []), 1):
            print("post %d: %d of %d" % (n, weighted(post), POST_MAX), file=out)
        if args.command == "check":
            print("OK: the draft keeps to the facts and the rules", file=out)
            return 0
        sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        import ozma
        site = ozma.Client(args.site, keep=os.environ.get("OZMA_KEEP") or None)
        try:
            answer = site._call("POST", "/api/v1/updates", payload_of(draft, facts, args.replaces))
        except ozma.OzmaError as e:
            print("NOT SENT: %s" % e, file=out)
            return 1
        print("SENT: %s sha256 %s %s" % (answer.get("day"), answer.get("sha256"), answer.get("url")), file=out)
        return 0
    except Stop as e:
        print("STOPPED: %s" % e, file=out)
        return 2


if __name__ == "__main__":
    sys.exit(main())
