"""Build a Pantheon review card for a batch of queued letters (#8419).

Standing rule: a multi-recipient batch is one shared body plus one personal
paragraph per rep. The card shows paragraphs identical in EVERY letter once,
under "Shared text", then each letter's own paragraphs (greeting, personal
paragraph) with a line saying how that letter is put together.

Hidden marker lines (<!-- p:ID --> before each paragraph, <!-- assemble #N: ... -->
per letter) let verify_card() here, and Pantheon's approve-button guard, rebuild
every letter from the card and compare it byte for byte with the queued body.

    python -m src.review_card --ids 50,51,52 --title "..." --filename <card>.md \
        --intro-file intro.md --expires 2026-10-26 [--attach]
"""

import argparse
import re
import subprocess
import sys
from pathlib import Path

from src.config import load_user, local_setting
from src.db import get_letter_by_id
from src import fact_check
from src.delivery.router import get_delivery_info
from src.interpreter import split_footnotes

PANTHEON = Path(local_setting("host_root", "PANTHEON_ROOT", "host-app"))
REVIEW_DIR = PANTHEON / "notes" / "review"
VIA = {"fax": "fax", "email": "email", "web_form": "web form"}
P_RE = re.compile(r"^<!-- p:(\w+) -->\n(.*?)(?=\n\n|\n?\Z)", re.S | re.M)


def _via(letter: dict) -> str:
    if letter["channel"] != "mail":
        return VIA.get(letter["channel"], letter["channel"])
    city = (get_delivery_info(letter["recipient"]).get("mail_address") or {}).get("address_city")
    return f"Lob mail, {city} office" if city else "Lob mail"


def _span(ids: list[str]) -> str:
    return ids[0] if len(ids) == 1 else f"{ids[0]}-{ids[-1]}"


# #5525: cross-batch dedupe of address/date/sign-off
def common_paragraphs(groups: list[list[dict]]) -> dict[str, str]:
    """Paragraphs identical in EVERY letter of EVERY batch (address, date, sign-off), id X1, X2..."""
    letters = [l for g in groups for l in g]
    if len(groups) < 2:
        return {}
    first = letters[0]["body"].split("\n\n")
    everywhere = [p for p in first if all(p in l["body"].split("\n\n") for l in letters)]
    return {p: f"X{i + 1}" for i, p in enumerate(dict.fromkeys(everywhere))}


def common_block(common: dict[str, str], n_letters: int) -> str:
    if not common:
        return ""
    out = [f"## Common to every letter (identical in all {n_letters} letters)", ""]
    for p, cid in common.items():
        out += [f"**{cid}**", f"<!-- p:{cid} -->", p, ""]
    return "\n".join(out + ["---", ""])


def build_card(letters: list[dict], intro: str = "", tag: str = "S", topic: str = "",
               common: dict[str, str] | None = None, common_md: str = "",
               buttons: bool = False) -> str:
    u = load_user()
    sender = f"{u['name']}, {u['city']}, {u['state']} {u['zip']}"
    paras = {l["id"]: l["body"].split("\n\n") for l in letters}
    first = paras[letters[0]["id"]]
    common = common or {}
    shared = [p for p in first if len(letters) > 1 and p not in common
              and all(p in paras[l["id"]] for l in letters)]
    sid = {p: f"{tag}{i + 1}" for i, p in enumerate(shared)} | common
    out = [intro.strip(), ""] if intro.strip() else []
    if common_md:
        out += [common_md, ""]
    if shared:
        out += [f"## Shared text{topic} (identical in all {len(letters)} letters)", ""]
        for p in shared:
            out += [f"**{sid[p]}**", f"<!-- p:{sid[p]} -->", p, ""]
        out += ["---", ""]
    for l in letters:
        lid, refs, own, parts = l["id"], [], [], []
        for j, p in enumerate(paras[lid]):
            if p in sid:
                ref = sid[p]
                if parts and parts[-1][0] == "S" and parts[-1][1][-1][0] == ref[0]:  # a run of one block's paragraphs
                    parts[-1][1].append(ref)
                else:
                    parts.append(["S", [ref]])
            else:
                ref = f"P{lid}{chr(97 + j)}"
                own.append((ref, p))
                parts.append(["G" if p.startswith(("Dear ", "To the ")) else "O", [ref]])
            refs.append(ref)
        n_own = sum(1 for k, _ in parts if k == "O")
        what = " + ".join(_span(r) if k == "S" else "its greeting" if k == "G"
                          else "its own paragraph" if n_own == 1 else "its own text"
                          for k, r in parts)
        out += [f"## #{lid} to {l['recipient']} ({_via(l)})", "",
                f"**From:** {sender} · **To:** {l['recipient']}  ",
                f"**This letter is:** {what}", "",
                f"<!-- assemble #{lid}: {' '.join(refs)} -->", ""]
        for ref, p in own:
            out += [f"<!-- p:{ref} -->", p, ""]
        out += record_block(l["recipient"], l.get("topic") or "")
        if buttons:  # file_for_review wants a decision card's buttons on it at filing (#12882)
            out += [f"[[action:approve:{lid}]]", ""]
        out += ["---", ""]
    return "\n".join(out).rstrip("\n-").rstrip() + "\n"


def record_block(recipient: str, topic: str) -> list[str]:
    """Reviewer-only lines (#5863): the rep's own record on this topic, so the reviewer can see
    whether a public statement already answers the ask. Never part of the letter text."""
    from src.rep_record import format_record_context, record_items
    items = record_items(recipient, topic)
    if not items:
        return []
    return ["**Their record on this topic** (reviewer only; does any of it already answer the ask?)", "",
            *format_record_context(items), ""]


def verify_card(card_text: str, letters: list[dict]) -> list[str]:
    """Rebuild each letter from the card's markers; return a list of failures."""
    found = P_RE.findall(card_text)
    paras = dict(found)
    errors = [] if len(paras) == len(found) else ["duplicate paragraph ids on the card"]
    for l in letters:
        m = re.search(rf"^<!-- assemble #{l['id']}: ([\w ]+) -->$", card_text, flags=re.M)
        if not m:
            errors.append(f"#{l['id']}: no assemble line")
            continue
        refs = m.group(1).split()
        if any(r not in paras for r in refs):
            errors.append(f"#{l['id']}: missing paragraph(s)")
        elif "\n\n".join(paras[r] for r in refs) != l["body"]:
            errors.append(f"#{l['id']}: reassembled text differs from the queued body")
    return errors


def attach_extras(a) -> list[str]:  # #7369
    return ["--hold-words-ok", a.hold_words_ok] if a.hold_words_ok else []


def filing_extras(update: bool, a) -> list[str]:  # #7369
    """Extra file_for_review flags: --update, the dedup answer, and the card-lint waiver."""
    extra = ["--update"] if update else []
    if a.not_duplicate_of:
        extra += ["--not-duplicate-of", a.not_duplicate_of, "--why", a.why]
    if a.card_lint_waiver:
        extra += ["--card-lint-waiver", a.card_lint_waiver]
    return extra


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m src.review_card")
    ap.add_argument("--ids", required=True,
                    help="comma-separated ids; separate batches (one shared body each) with /")
    ap.add_argument("--title", required=True)
    ap.add_argument("--filename", required=True, help="card file in Pantheon notes/review")
    ap.add_argument("--intro-file")
    ap.add_argument("--type", default="decision")
    ap.add_argument("--expires", required=True)
    ap.add_argument("--attach", action="store_true",
                    help="re-attach approve buttons (letters must be pending_approval)")
    ap.add_argument("--claims", help="claims-and-sources JSON built BEFORE drafting (fact_check.py)")
    ap.add_argument("--no-claims", metavar="WHY",
                    help="no claims table: say why (e.g. the letter leans on no outside fact)")
    ap.add_argument("--skip-fact-check", metavar="WHY",
                    help="do not run the automatic fact check; the card says why")
    ap.add_argument("--not-duplicate-of", help="card the dedup guard matched, when this is a new subject")
    ap.add_argument("--why", help="one line: why it is not a duplicate (with --not-duplicate-of)")
    ap.add_argument("--hold-words-ok", metavar="WHY",
                    help="the card says 'not yet' etc. about the letters' subject, not about holding the send")  # #7369
    ap.add_argument("--card-lint-waiver", metavar="WHY",
                    help="file_for_review's wall-of-rows lint: the letters' own record/source lists are the rows")  # #7369
    a = ap.parse_args(argv)
    if bool(a.not_duplicate_of) != bool(a.why):
        raise SystemExit("--not-duplicate-of and --why go together")
    groups = [[get_letter_by_id(int(x)) for x in g.split(",")] for g in a.ids.split("/")]
    letters = [l for g in groups for l in g]
    if None in letters:
        raise SystemExit(f"unknown letter id in {a.ids}")
    if bool(a.claims) == bool(a.no_claims):
        raise SystemExit("give exactly one of --claims FILE or --no-claims WHY")
    unsourced = [l["id"] for l in letters if not split_footnotes(l["body"])[1]]
    if unsourced and not a.skip_fact_check:
        raise SystemExit(f"letters {unsourced} have no Sources list; add footnotes first (#6825)")
    intro = Path(a.intro_file).read_text(encoding="utf-8") if a.intro_file else ""
    sections = []
    if a.claims:
        try:
            sections.append(fact_check.render_claims_section(
                fact_check.check_claims(fact_check.load_claims(a.claims))))
        except Exception as exc:  # advisory: say so on the card, never abort filing
            sections.append("## Claims and sources (checked before drafting)\n\n"
                            f"The claims table could not be checked ({type(exc).__name__}: "
                            f"{fact_check._san(exc)[:200]}). Treat every outside fact in the letters as unchecked.")
    if a.skip_fact_check:
        note = f"\n\nThese letters have NO Sources list: {unsourced}." if unsourced else ""
        sections.append("## Fact check (advisory)\n\n"
                        f"Skipped: {fact_check._san(a.skip_fact_check)}{note}")
    else:
        result = fact_check.check_letters(letters)
        sections.append(fact_check.render_fact_check_section(result))
        a.title = fact_check.title_prefix(result) + a.title
    intro = "\n\n".join(x for x in [intro.strip(), *sections] if x)
    common = common_paragraphs(groups)
    body = "\n---\n\n".join(
        build_card(g, intro if i == 0 else "", tag="S" if len(groups) == 1 else chr(65 + i),
                   topic="" if len(groups) == 1 else f" for {g[0]['topic']}", common=common,
                   common_md=common_block(common, len(letters)) if i == 0 else "",
                   buttons=a.attach)
        for i, g in enumerate(groups))
    if a.attach and len(letters) > 1:  # same placement card_action_attach uses
        body = body.rstrip("\n") + "\n\n---\n\n[[action:approve_all]]\n"
    ids = ",".join(str(l["id"]) for l in letters)
    errs = verify_card(body, letters)
    if errs:
        raise SystemExit("card does not reassemble: " + "; ".join(errs))
    tmp = REVIEW_DIR.parent / f".review_card_{a.filename}"
    tmp.write_text(body, encoding="utf-8")
    try:
        # --update only rewrites an existing card; file_for_review refuses it for a new one.
        update = filing_extras((REVIEW_DIR / a.filename).exists(), a)  # #7369
        subprocess.run([sys.executable, str(PANTHEON / "scripts" / "file_for_review.py"),
                        *update, "--filename", a.filename, "--type", a.type,
                        "--title", a.title, "--expires", a.expires, "--body-file", str(tmp)],
                       check=True, cwd=PANTHEON)
    finally:
        tmp.unlink(missing_ok=True)
    filed = (REVIEW_DIR / a.filename).read_text(encoding="utf-8")
    errs = verify_card(filed, letters)
    if errs:
        raise SystemExit("filed card does not reassemble: " + "; ".join(errs))
    print(f"VERIFIED: {len(letters)} letters reassemble byte for byte from {a.filename}")
    if a.attach:
        subprocess.run([sys.executable, str(PANTHEON / "scripts" / "card_action_attach.py"),
                        "resistor", a.filename, "--ids", ids, "--expires", a.expires,
                        *attach_extras(a)],
                       check=True, cwd=PANTHEON)
    return 0


if __name__ == "__main__":
    sys.exit(main())
