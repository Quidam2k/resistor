"""A mailed letter carries at most two citations; the rest of the checking stays in the claims table (#7715)."""
import json

import pytest

from src import fact_check as fc
from src import interpreter, review_card

USER = {"name": "Pat Example", "address": "12 Elm Street", "city": "Springfield",
        "state": "OR", "zip": "97000"}


def body(notes, prose="Spain approved a draft decree [1]."):
    tail = f"\n\nSources\n{notes}" if notes else ""
    return f"Pat Example\n12 Elm Street\n\nDear Senator Q,\n\n{prose}\n\nSincerely,\nPat Example{tail}"


TWO = "[1] Reuters: kfgo.com/a\n[2] S.1: congress.gov/bill/1"


def test_two_citations_pass():
    assert interpreter.citation_errors(body(TWO)) == []


@pytest.mark.parametrize("notes", [
    TWO + "\n[3] AP: apnews.com/c",
    "[1] A: a.example.com/p; cosponsors: a.example.com/q\n[2] B: b.example.com/p",
    "[1] One\n[2] Two\nThree, no number",
])
def test_more_than_two_lines_or_links_refused(notes):
    assert "at most 2" in interpreter.citation_errors(body(notes))[0]


def test_host_only_links_and_a_print_cite_beside_two_links_count():
    assert interpreter.citation_errors(body("[1] A: https://a.org https://b.net https://c.com"))
    assert interpreter.citation_errors(body("[1] A: a.org/x; a.org/y\n[2] Print only"))
    assert interpreter.citation_errors("pat@example.com\n" + body(TWO)) == []


def test_excerpts_cannot_be_stitched_and_are_not_doubled():
    claims = table() + table(quote="the amendment passed ninety nine to one")
    text = fc.claim_excerpts(claims)["https://congress.gov/bill/9"]
    assert TABLE_ONLY + "\n[...]\n" in text
    one = fc._with_excerpts([], {"u": text}, [])
    assert one[0]["text"].count(TABLE_ONLY) == 1


def test_record_list_refused():
    prose = "A claim [1].\n\nWhat I found on your record\n- voted no [1]."
    assert "record" in interpreter.citation_errors(body("[1] A: a.example.com/p", prose))[0]


def test_lint_carries_the_cap_and_still_refuses_zero_sources(monkeypatch):
    monkeypatch.setattr(interpreter, "load_user", lambda: USER)
    errors, _ = interpreter.lint_letter(body(TWO + "\n[3] c.example.com/p"), {}, require_sources=True)
    assert any("at most 2" in e for e in errors)
    errors, _ = interpreter.lint_letter(body(""), {}, require_sources=True)
    assert any("no Sources list" in e for e in errors)


def test_review_card_refuses_an_over_cap_letter_before_filing(monkeypatch):
    row = {"id": 1, "recipient": "Rep Q", "body": body(TWO + "\n[3] c.example.com/p")}
    monkeypatch.setattr(review_card, "get_letter_by_id", lambda _i: row)
    with pytest.raises(SystemExit, match="#7715"):
        review_card.main(["--ids", "1", "--title", "t", "--filename", "t.md", "--expires", "2099-01-01",
                          "--no-claims", "test", "--skip-fact-check", "test"])


BACKED = "the Council of Ministers approved a decree requiring 80 percent"
TABLE_ONLY = "the committee reported the bill on December 1 by voice vote"


def fetch_footnote(urls):
    return [{"n": n, "url": u, "ok": True, "text": BACKED, "error": None} for n, u in enumerate(urls, 1)]


def runner_quoting(quote):
    def run(kind, prompt):
        import re
        m = re.search(r'<source n="(\d+)"[^>]*>[^<]*' + re.escape(quote), prompt)
        return True, json.dumps({"claims": [{"sentence": 1, "claim": "The committee reported the bill.",
                                             "verdict": "SUPPORTED", "source": int(m.group(1)) if m else 1,
                                             "quote": quote, "note": ""}]})
    return run


def table(**kw):
    return [{"claim": "The committee reported the bill.", "url": "congress.gov/bill/9", "quote": TABLE_ONLY,
             "status": "CONFIRMED"} | kw]


def check(claims):
    letter = {"id": 1, "recipient": "Rep Q", "body": body("[1] Reuters: kfgo.com/a",
              "The committee reported the bill.")}
    return fc.check_letters([letter], runner=runner_quoting(TABLE_ONLY), fetch=fetch_footnote,
                            user=USER, claims=claims)


def test_claim_backed_only_by_the_claims_table_is_supported():
    res = check(table())
    assert res["counts"]["SUPPORTED"] == 1 and res["counts"]["NOT_IN_SOURCES"] == 0


def test_unbacked_claim_still_fails():
    res = check(table(status="QUOTE_NOT_FOUND"))
    assert res["counts"]["NOT_IN_SOURCES"] == 1 and res["counts"]["SUPPORTED"] == 0
    letter = {"id": 1, "body": body("[1] Reuters: kfgo.com/a", "The committee reported H.R. 9999.")}
    errs, leaked = review_card.claims_gate(
        table(claim="The committee reported H.R. 9999.", status="QUOTE_NOT_FOUND"), [letter], "", None)
    assert leaked and errs
