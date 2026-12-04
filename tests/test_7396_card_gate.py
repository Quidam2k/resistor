"""#7396: a send card is refused at filing when unconfirmed claims are still in the letters; saved snapshots
confirm claims a 403 would zero out; a big batch is checked per letter; one call pulls a bad card."""
import json
import subprocess

import pytest

from src import fact_check as fc
from src import review_card as rc

BAD_BODY = ("Dear Senator Wyden,\n\nH.R. 7008 exempts the President and Vice President. S.2877 has no cosponsors [1].\n\n"
            "Sincerely,\nPat\n\nSources\n[1] Congress.gov: congress.gov/119/bills/s2877/BILLS-119s2877is.htm")
LETTERS = [{"id": 1, "recipient": "Ron Wyden", "body": BAD_BODY}]


def bad(claim, status="SOURCE_UNREACHABLE", quote=""):
    return {"claim": claim, "kind": "law", "url": "congress.gov/x", "quote": quote, "status": status, "why": "403"}


def good(claim="Some confirmed fact"):
    return {"claim": claim, "kind": "law", "url": "congress.gov/y", "quote": "q", "status": "CONFIRMED", "why": ""}


# --- tokens and leak detection ---

def test_claim_tokens_find_bill_numbers_and_figures():
    toks = fc.claim_tokens("S.2877 and H.R. 7008, roll call 253, 27 percent, $14, 1,200 people")
    assert {"s2877", "hr7008", "rollcall253", "27percent", "$14", "1,200"} <= toks


def test_todays_bad_card_leaks_every_unconfirmed_claim_in_the_letter():
    checked = [bad("H.R.7008 exempts the President and Vice President"), bad("S.2877 has no cosponsors")]
    assert [c["claim"] for c in fc.leaked_claims(checked, LETTERS)] == [c["claim"] for c in checked]


def test_unconfirmed_claim_not_in_letter_is_not_a_leak():
    assert fc.leaked_claims([bad("H.R.9999 passed in 1999")], LETTERS) == []


def test_verbatim_quote_in_letter_is_a_leak():
    checked = [bad("A thing Wyden said", quote="President and Vice President. S.2877 has no")]
    assert fc.leaked_claims(checked, LETTERS)[0]["leak"] == "text"


# --- the gate ---

def test_gate_refuses_unconfirmed_claims_in_letters():
    errs, leaked = rc.claims_gate([good(), bad("S.2877 has no cosponsors")], LETTERS, "", "")
    assert len(leaked) == 1 and "still in the letter text" in errs[0]


def test_gate_refuses_zero_confirmed():
    errs, _ = rc.claims_gate([bad("H.R.9999 passed in 1999")], LETTERS, "", "")
    assert errs and "0 claims confirmed" in errs[0]


def test_gate_passes_clean_claims():
    assert rc.claims_gate([good(), bad("H.R.9999 passed in 1999")], LETTERS, "", "") == ([], [])


def test_gate_fails_closed_when_claims_cannot_be_checked():
    errs, _ = rc.claims_gate(None, LETTERS, "", "", "ValueError: bad json")
    assert errs and "could not be checked" in errs[0]


def test_waiver_clears_both_refusals():
    errs, leaked = rc.claims_gate([bad("S.2877 has no cosponsors")], LETTERS, "", "the API data is in the folder")
    assert errs == [] and len(leaked) == 1


def test_waiver_cannot_cover_prose_that_says_claims_are_out():
    intro = "These claims stay out of the letters unless you tell me where you heard them."
    errs, _ = rc.claims_gate([good(), bad("S.2877 has no cosponsors")], LETTERS, intro, "waived")
    assert errs and "contradiction" in errs[0]


def test_waived_claims_section_does_not_promise_they_stay_out():
    plain = fc.render_claims_section([good(), bad("S.2877 has no cosponsors")])
    waived = fc.render_claims_section([good(), bad("S.2877 has no cosponsors")], waived=True)
    assert "stay out of the letters" in plain
    assert "stay out of the letters" not in waived and "still in the letters" in waived


def test_waiver_line_names_the_counts():
    line = rc.waiver_line("why", [good(), bad("S.2877 has no cosponsors")], [{"x": 1}])
    assert "Confirmed 1, not confirmed 1, of which 1 appear" in line and line.startswith("**Filed with unconfirmed")


def test_main_refuses_before_filing_and_files_nothing(tmp_path, monkeypatch):
    claims = tmp_path / "claims.json"
    claims.write_text(json.dumps([{"claim": "S.2877 has no cosponsors", "url": "congress.gov/x", "quote": "none"}]),
                      encoding="utf-8")
    monkeypatch.setattr(rc, "get_letter_by_id", lambda i: dict(LETTERS[0], id=i))
    monkeypatch.setattr(rc.fact_check, "check_claims", lambda cl: [bad("S.2877 has no cosponsors")])
    called = []
    monkeypatch.setattr(rc.subprocess, "run", lambda *a, **k: called.append(a))
    with pytest.raises(SystemExit) as e:
        rc.main(["--ids", "1", "--title", "t", "--filename", "x.md", "--expires", "2026-12-10",
                 "--claims", str(claims)])
    assert "REFUSED" in str(e.value) and called == []


# --- snapshots and big batches ---

def test_saved_snapshot_confirms_a_claim_the_public_page_refuses(tmp_path):
    snap = tmp_path / "s2877_cosponsors.json"
    snap.write_text('{"cosponsors": [], "pagination": {"count": 0}}', encoding="utf-8")
    c = {"claim": "S.2877 has no cosponsors", "kind": "record", "url": "congress.gov/bill/s2877/cosponsors",
         "file": str(snap), "quote": '"cosponsors": [], "pagination": {"count": 0'}

    def dead(urls, **kw):
        raise AssertionError("must not fetch when a snapshot is saved")
    assert fc.check_claims([c], fetch=dead)[0]["status"] == "CONFIRMED"


def test_long_source_is_not_cut_at_12000_chars(tmp_path):
    snap = tmp_path / "crec.htm"
    snap.write_text("<p>" + "x " * 20000 + "congressional stock trading is profoundly corrupt</p>", encoding="utf-8")
    c = {"claim": "quote", "url": "govinfo.gov/x", "file": str(snap),
         "quote": "congressional stock trading is profoundly corrupt"}
    assert fc.check_claims([c])[0]["status"] == "CONFIRMED"


def test_big_batch_is_checked_per_letter_and_merged(monkeypatch):
    big = "x" * 40000
    sources = lambda urls, **kw: [{"n": n, "url": u, "ok": True, "text": big, "error": None} for n, u in enumerate(urls, 1)]
    seen = []

    def runner(kind, prompt):
        seen.append(len(prompt))
        return True, json.dumps({"claims": [{"sentence": 1, "claim": "c", "verdict": "SUPPORTED",
                                             "source": 1, "quote": "x" * 20, "note": ""}]})
    ls = []
    for i in (1, 2, 3):
        body = (f"Dear Senator {i},\n\nOwn {i}.\n\nSincerely,\nPat\n\nSources\n[1] A: a{i}.example.com/p")
        ls.append({"id": i, "recipient": f"Rep {i}", "body": body})
    res = fc.check_letters(ls, runner=runner, fetch=sources, user={"name": "Pat", "address": "1 A St", "city": "X", "state": "OR", "zip": "97000"})
    assert res["ran"] and len(res["sources"]) == 3
    assert max(seen) < fc.PROMPT_BUDGET + 20000 and len(seen) >= 3 * len(res["ran"])


def test_merge_results_sums_counts_and_dedupes():
    a = {"status": "CLEAN", "ran": ["Codex"], "not_ran": [["Sonnet", "x"]], "sources": [{"url": "u"}],
         "counts": {"SUPPORTED": 2}, "flags": [], "contradicted": False}
    b = {"status": "CLEAN", "ran": ["Codex"], "not_ran": [["Sonnet", "x"]], "sources": [{"url": "u"}, {"url": "v"}],
         "counts": {"SUPPORTED": 1, "NOT_IN_SOURCES": 3}, "flags": [], "contradicted": True}
    m = fc.merge_results([a, b])
    assert m["ran"] == ["Codex"] and len(m["sources"]) == 2 and m["counts"] == {"SUPPORTED": 3, "NOT_IN_SOURCES": 3}
    assert m["contradicted"] is True


# --- pull ---

def test_pull_rejects_pending_letters_and_archives(tmp_path, monkeypatch):
    monkeypatch.setattr(rc, "REVIEW_DIR", tmp_path)
    (tmp_path / "c.md").write_text("<!-- assemble #10: S1 -->\n<!-- assemble #11: S1 -->\n<!-- assemble #12: S1 -->\n",
                                   encoding="utf-8")
    db = {10: {"status": "pending_approval"}, 11: {"status": "pending_approval"}, 12: {"status": "sent"}}
    calls = []
    res = rc.pull_card("c.md", "bad card", "orolo", getter=lambda i: db.get(i),
                       rejector=lambda i, note: db[i].update(status="rejected", note=note),
                       run=lambda cmd, **k: calls.append(cmd) or subprocess.CompletedProcess(cmd, 0))
    assert res["rejected"] == [10, 11] and res["left_alone"] == {12: "sent"} and res["archive_exit"] == 0
    assert not [i for i, r in db.items() if r["status"] == "pending_approval"]
    assert calls and "archive" in calls[0] and "c.md" in calls[0] and db[10]["note"] == "card pulled: bad card"


# --- fixes from the Codex review ---

def test_percent_sign_and_word_are_one_token():
    assert fc.claim_tokens("27%") == fc.claim_tokens("27 percent")


def test_blank_waiver_is_no_waiver(tmp_path, monkeypatch):
    claims = tmp_path / "c.json"
    claims.write_text(json.dumps([{"claim": "S.2877 has no cosponsors", "url": "x.com/y", "quote": "none"}]), encoding="utf-8")
    monkeypatch.setattr(rc, "get_letter_by_id", lambda i: dict(LETTERS[0], id=i))
    monkeypatch.setattr(rc.fact_check, "check_claims", lambda cl: [bad("S.2877 has no cosponsors")])
    with pytest.raises(SystemExit) as e:
        rc.main(["--ids", "1", "--title", "t", "--filename", "x.md", "--expires", "2026-12-10",
                 "--claims", str(claims), "--unconfirmed-ok", "   "])
    assert "REFUSED" in str(e.value)


def test_excluded_and_omitted_prose_counts_as_saying_claims_are_out():
    for words in ("We excluded every unconfirmed claim.", "Unconfirmed claims were omitted."):
        errs, _ = rc.claims_gate([good(), bad("S.2877 has no cosponsors")], LETTERS, words, "waived")
        assert errs and "contradiction" in errs[0], words


def test_merge_marks_a_letter_that_errored_as_not_checked():
    ok = {"status": "CLEAN", "ran": ["Codex"], "not_ran": [], "sources": [], "counts": {}, "flags": [], "contradicted": False}
    m = fc.merge_results([ok, {"status": "ERROR", "error": "boom"}])
    assert m["status"] == "INCOMPLETE" and ["letter 2", "boom"] in m["not_ran"]


def test_merge_with_flags_is_not_clean():
    a = {"status": "CLEAN", "ran": ["Codex"], "not_ran": [], "sources": [], "counts": {}, "flags": [], "contradicted": False}
    b = dict(a, status="FLAGS")
    assert fc.merge_results([a, b])["status"] == "FLAGS" and fc.merge_results([b, a])["status"] == "FLAGS"


def test_split_batch_labels_each_letter_with_its_addressee():
    big = "x" * 40000
    prompts = []

    def runner(kind, prompt):
        prompts.append(prompt)
        return True, json.dumps({"claims": []})
    sources = lambda urls, **kw: [{"n": n, "url": u, "ok": True, "text": big, "error": None} for n, u in enumerate(urls, 1)]
    ls = [{"id": i, "recipient": f"Rep {i}", "body": f"Dear Senator {n},\n\nYou voted no [1].\n\nSincerely,\nPat\n\nSources\n[1] A: a{i}.example.com/p"}
          for i, n in ((1, "Wyden"), (2, "Merkley"))]
    fc.check_letters(ls, runner=runner, fetch=sources, user={"name": "Pat", "address": "1 A St", "city": "X", "state": "OR", "zip": "97000"})
    assert prompts and all("addressed to Senator" in p for p in prompts)


def test_pull_with_no_letters_on_the_card_refuses_and_archives_nothing(tmp_path, monkeypatch):
    monkeypatch.setattr(rc, "REVIEW_DIR", tmp_path)
    (tmp_path / "c.md").write_text("no markers here\n", encoding="utf-8")
    ran = []
    with pytest.raises(SystemExit):
        rc.pull_card("c.md", "bad", "orolo", run=lambda *a, **k: ran.append(a))
    assert ran == []


def test_pull_finds_letters_from_approve_buttons_too(tmp_path, monkeypatch):
    monkeypatch.setattr(rc, "REVIEW_DIR", tmp_path)
    (tmp_path / "c.md").write_text("[[action:approve:7]]\n", encoding="utf-8")
    db = {7: {"status": "pending_approval"}}
    res = rc.pull_card("c.md", "bad", "orolo", getter=db.get, rejector=lambda i, n: db[i].update(status="rejected"),
                       run=lambda cmd, **k: subprocess.CompletedProcess(cmd, 0))
    assert res["rejected"] == [7]


def test_pull_reports_a_letter_an_approval_won_the_race_on(tmp_path, monkeypatch):
    monkeypatch.setattr(rc, "REVIEW_DIR", tmp_path)
    (tmp_path / "c.md").write_text("<!-- assemble #7: S1 -->\n", encoding="utf-8")
    db = {7: {"status": "pending_approval"}}
    res = rc.pull_card("c.md", "bad", "orolo", getter=db.get, rejector=lambda i, n: db[7].update(status="approved"),
                       run=lambda cmd, **k: subprocess.CompletedProcess(cmd, 0))
    assert res["rejected"] == [] and res["left_alone"] == {7: "approved"}


def test_pull_refuses_an_empty_reason_before_rejecting_anything(tmp_path, monkeypatch):
    monkeypatch.setattr(rc, "REVIEW_DIR", tmp_path)
    (tmp_path / "c.md").write_text("<!-- assemble #7: S1 -->\n", encoding="utf-8")
    db = {7: {"status": "pending_approval"}}
    with pytest.raises(SystemExit):
        rc.pull_card("c.md", " ", "orolo", getter=db.get, rejector=lambda i, n: db[7].update(status="rejected"))
    assert db[7]["status"] == "pending_approval"
