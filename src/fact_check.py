from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Callable

from src import three_opinion as t
from src.config import load_user
from src.interpreter import split_footnotes

_BARE_RE = re.compile(r"[A-Za-z0-9.-]+\.[A-Za-z]{2,}/\S*")
_COUNT_KEYS = ("SUPPORTED", "NOT_IN_SOURCES", "CONTRADICTED", "ASK_OR_OPINION")
_FOOTER = (
    "Advisory only. A pass is not proof a letter is safe to send: it checks the text "
    "against the sources listed, not whether the sources are right. Your read and "
    "your Approve click are unchanged."
)


# ---------- Part A: claims table ----------

def normalize_url(url: str) -> str:
    """Strip, add https:// when no scheme, then clean."""
    url = (url or "").strip()
    if not url:
        return ""
    if not (url.startswith("http://") or url.startswith("https://")):
        url = "https://" + url
    return t._clean_url(url)


def load_claims(path: str) -> list[dict]:
    """Load and validate a claims JSON file."""
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    msg = "claims file must be a JSON list of objects with a claim"
    if not isinstance(data, list):
        raise ValueError(msg)
    for item in data:
        if not isinstance(item, dict):
            raise ValueError(msg)
        c = item.get("claim")
        if not isinstance(c, str) or not c.strip():
            raise ValueError(msg)
    return data


CLAIM_SOURCE_CHARS = 5_000_000  # #7396: the 12,000-char letter-check cap cut a 158 KB Record page before the quotes
RESISTOR_ROOT = Path(__file__).resolve().parent.parent


def _snapshot_text(path: str) -> str:
    """Text of a saved local source snapshot (#7396): .htm/.html through html_to_text, else raw (API JSON, XML)."""
    p = Path(path)
    if not p.is_absolute():
        p = RESISTOR_ROOT / p
    raw = p.read_text(encoding="utf-8")
    return t.html_to_text(raw) if p.suffix.lower() in (".htm", ".html") else raw


def check_claims(claims: list[dict], fetch: Callable = t.fetch_sources) -> list[dict]:
    """Return copies of claims with status and why added.

    A claim may carry "file": a saved local snapshot of its source (Congress.gov API JSON, roll-call XML,
    a govinfo page) for when the public URL refuses us (#7396). The claim's "url" stays the public
    citation; the quote is looked for in the snapshot instead of the fetched page.
    """
    urls: list[str] = []
    for c in claims:
        u = normalize_url(str(c.get("url") or ""))
        if u and not c.get("file") and u not in urls:
            urls.append(u)
    by_url: dict[str, dict] = {}
    if urls:
        try:
            results = list(fetch(urls, per_source_chars=CLAIM_SOURCE_CHARS))
        except TypeError:  # a fetch stand-in without the cap argument
            results = list(fetch(urls))
        by_url = {r.get("url"): r for r in results}  # match by url only, never by position
    out: list[dict] = []
    for c in claims:
        item = dict(c)
        u = normalize_url(str(c.get("url") or ""))
        quote = t._norm(str(c.get("quote") or ""))
        if not u:
            item["status"], item["why"] = "UNSOURCED", "no source given"
        elif c.get("file"):
            try:
                text = _snapshot_text(str(c["file"]))
            except OSError as exc:
                item["status"], item["why"] = "SOURCE_UNREACHABLE", f"saved snapshot unreadable: {exc}"
            else:
                if len(quote) >= t.MIN_QUOTE_CHARS and quote in t._norm(text):
                    item["status"], item["why"] = "CONFIRMED", f"quote found in saved snapshot {c['file']}"
                else:
                    item["status"], item["why"] = "QUOTE_NOT_FOUND", "quote not found in the saved snapshot"
        else:
            rec = by_url.get(u)
            if not rec or not rec.get("ok"):
                why = (rec or {}).get("error") or "no result"
                item["status"], item["why"] = "SOURCE_UNREACHABLE", str(why)
            elif len(quote) < t.MIN_QUOTE_CHARS or quote not in t._norm(rec.get("text") or ""):
                item["status"] = "QUOTE_NOT_FOUND"
                item["why"] = "quote not found in the source"
            else:
                item["status"], item["why"] = "CONFIRMED", "quote found in source"
        out.append(item)
    return out


def unconfirmed(checked: list[dict]) -> list[dict]:
    """Items whose status is not CONFIRMED."""
    return [c for c in checked if c.get("status") != "CONFIRMED"]


_TOKEN_RE = re.compile(
    r"\b(?:H\.?\s?R\.?|S\.?|H\.?\s?J\.?\s?Res\.?|H\.?\s?Res\.?)\s?\d{2,5}\b"  # bill numbers
    r"|\$[\d,.]+\w*|\b\d[\d,.]*\s?(?:percent|%)|\b\d{1,3}(?:,\d{3})+\b"  # money, percents, big numbers
    r"|\b(?:roll(?:\s+call)?|vote|petition)\s+\d+\b", re.I)  # roll calls, petitions


def claim_tokens(text: str) -> set[str]:
    """Distinctive facts in a claim (bill numbers, figures, roll calls), lowercased with spaces and dots removed."""
    return {re.sub(r"[\s.]", "", m.group(0)).lower().rstrip(",").replace("%", "percent") for m in _TOKEN_RE.finditer(text or "")}


def leaked_claims(checked: list[dict], letters: list[dict]) -> list[dict]:
    """Unconfirmed claims that still show up in a letter (#7396): the claim's quote or text appears
    verbatim, or one of its distinctive tokens does. A net, not a proof: a paraphrase with no bill
    number, figure or quote can slip through."""
    bodies = [str(L.get("body") or "") for L in letters]
    joined = t._norm(" ".join(bodies))
    letter_tokens = claim_tokens(" ".join(bodies))
    out = []
    for c in unconfirmed(checked):
        quote, text = t._norm(str(c.get("quote") or "")), t._norm(str(c.get("claim") or ""))
        hit = [x for x in (quote, text) if len(x) >= t.MIN_QUOTE_CHARS and x in joined]
        toks = claim_tokens(str(c.get("claim") or "")) & letter_tokens
        if hit or toks:
            out.append({**c, "leak": "text" if hit else "tokens: " + ", ".join(sorted(toks))})
    return out


def _cell(text: Any) -> str:
    return re.sub(r"[|\r\n]", " ", str(text))


def render_claims_section(checked: list[dict], waived: bool = False) -> str:
    """Markdown section for the claims check."""
    if not checked:
        return ""
    lines = ["## Claims and sources (checked before drafting)", ""]
    ok = [c for c in checked if c.get("status") == "CONFIRMED"]
    if ok:
        lines += ["| Claim | Kind | Source |", "| --- | --- | --- |"]
        for c in ok:
            lines.append(
                f"| {_cell(_san(c.get('claim')))} | {_cell(_san(c.get('kind', '')))} | "
                f"{_cell(normalize_url(str(c.get('url') or '')))}"
                f"{' (saved snapshot ' + _cell(Path(str(c['file'])).name) + ')' if c.get('file') else ''} |"
            )
    else:
        lines.append("(none confirmed)")
    bad = unconfirmed(checked)
    if bad:
        lines += [
            "",
            "## Couldn't confirm, where did you hear this?",
            "",
            ("These are NOT confirmed, and some of them are still in the letters (see the waiver line at the top). "
             "Read them as unchecked." if waived else
             "These stay out of the letters unless you tell me where you heard them. "
             "If you remember the source, say so; if not, they remain out."),
            "",
        ]
        for c in bad:
            lines.append(f"- {_san(c.get('claim'))} ({c.get('status')}: {_san(c.get('why'))})")
    return "\n".join(lines)


# ---------- Part B: fact check of letters ----------

def _find_url(text: str) -> str:
    m = t.URL_RE.search(text)
    if m:
        return m.group(0)
    m = _BARE_RE.search(text)
    return m.group(0) if m else ""


def claim_excerpts(claims: list[dict] | None) -> dict[str, str]:
    """url -> the quotes check_claims verified there. A letter carries only two links (#7715),
    so this is how the rest of its facts still reach the reviewers (and past a 403)."""
    out: dict[str, list[str]] = {}
    for c in claims or []:
        u = normalize_url(str(c.get("url") or ""))
        q = str(c.get("quote") or "").strip()
        if u and q and c.get("status") == "CONFIRMED" and q not in out.setdefault(u, []):
            out[u].append(q)
    # "[...]" between quotes so a reviewer's quote cannot be verified across two of them
    return {u: "Verified excerpts from this source:\n" + "\n[...]\n".join(qs) for u, qs in out.items() if qs}


def _with_excerpts(urls: list[str], excerpts: dict[str, str], fetched: list[dict]) -> list[dict]:
    """Source records for footnote urls (fetched live) plus the claims-table urls (excerpts only)."""
    have = {s.get("url"): s for s in fetched}
    out = []
    for u in dict.fromkeys([*urls, *excerpts]):
        rec = dict(have.get(u) or {"url": u, "ok": False, "text": "", "error": None})
        if u in excerpts:
            rec["text"] = "\n\n".join(x for x in [rec.get("text") if rec.get("ok") else "", excerpts[u]] if x)
            rec["ok"], rec["error"] = True, None
        out.append({**rec, "n": len(out) + 1})
    return out


def footnote_urls(body: str) -> list[str]:
    """URLs found in the footnotes of a letter body, de-duplicated in order."""
    out: list[str] = []
    for _n, note in split_footnotes(body)[1]:
        found = ""
        if ": " in note:
            found = _find_url(note.split(": ", 1)[1])
        if not found:
            found = _find_url(note)
        if found:
            u = normalize_url(found)
            if u and u not in out:
                out.append(u)
    return out


def _paragraphs(body: str, user: Any) -> list[str]:
    prose = split_footnotes(body)[0]
    prose = re.sub(r"\s*\[\d{1,2}\]", "", prose)
    prose = t.strip_constituent(prose, user)
    paras = [p.strip() for p in re.split(r"\n\s*\n", prose)]
    return [p for p in paras if p and not p.startswith(("Dear ", "Sincerely"))]


def review_text(letters: list[dict], user: Any, always_label: bool = False) -> str:
    """One text for the batch: shared paragraphs once, then each letter's own."""
    per = [_paragraphs(str(L.get("body", "")), user) for L in letters]
    if not per:
        return ""
    shared = [p for p in dict.fromkeys(per[0]) if all(p in other for other in per)]
    out = list(shared)
    if len(letters) > 1 or always_label:  # #14868: without a label, one rep's "you said" reads as another's
        for L, paras in zip(letters, per):
            out.append(f"(The following letter is addressed to {_addressee(L)}.)")
            out += [p for p in dict.fromkeys(paras) if p not in shared]
        return "\n\n".join(out)
    seen = set(out)
    for p in per[0]:
        if p not in seen:
            seen.add(p)
            out.append(p)
    return "\n\n".join(out)


def _addressee(letter: dict) -> str:
    """'Senator Wyden' from the greeting (title matters: House votes vs Senate votes), else the recipient."""
    m = re.search(r"^Dear (.+?),\s*$", str(letter.get("body", "")), flags=re.M)
    return m.group(1) if m else str(letter.get("recipient") or "an unnamed recipient")


def _sev(v: str) -> int:
    return t.SEVERITY.get(v, -1)


def _verdicts(row: dict) -> list[str]:
    return [str(v) for v in (row.get("verdicts") or {}).values() if v and v != t.NO_CLAIM]


def _counts(rows: list[dict]) -> dict:
    counts = {k: 0 for k in _COUNT_KEYS}
    for row in rows:
        vs = _verdicts(row)
        if not vs:
            continue
        worst = max(vs, key=_sev)
        if worst in counts:
            counts[worst] += 1
    return counts


PROMPT_BUDGET = 60_000  # #7396: chars of letter text + sources in one Codex prompt; the audience gate stops at 100K and the prompt adds wrapper text, URLs and labels


def merge_results(parts: list[dict]) -> dict:
    """Merge per-letter check_letters results into one (#7396). Never raises; all-error parts return the first."""
    ok = [p for p in parts if p.get("status") not in ("ERROR", "NO_SOURCES")]
    if not ok:
        return parts[0] if parts else {"status": "ERROR", "error": "nothing to check"}
    stats = [p["status"] for p in ok]
    status = "INCOMPLETE" if "INCOMPLETE" in stats or len(ok) < len(parts) else (
        "FLAGS" if "FLAGS" in stats else stats[0])
    out: dict = {"status": status, "ran": [], "not_ran": [], "sources": [], "counts": {}, "flags": [],
                 "contradicted": False}
    for n, p in enumerate(parts, 1):  # a letter that could not be checked says so; it is never dropped silently
        if p not in ok:
            out["not_ran"].append([f"letter {n}", p.get("error") or p.get("status")])
    seen: set = set()
    for p in ok:
        out["ran"] += [x for x in (p.get("ran") or []) if x not in out["ran"]]
        out["not_ran"] += [x for x in (p.get("not_ran") or []) if x not in out["not_ran"]]
        for src in p.get("sources") or []:
            if src.get("url") not in seen:
                seen.add(src.get("url"))
                out["sources"].append(src)
        for k, v in (p.get("counts") or {}).items():
            out["counts"][k] = out["counts"].get(k, 0) + v
        out["flags"] += [x for x in (p.get("flags") or []) if x not in out["flags"]]
        out["contradicted"] = out["contradicted"] or bool(p.get("contradicted"))
    return out


def check_letters(letters: list[dict], legs: tuple = t.DEFAULT_LEGS,
                  runner: Callable = t.run_leg, fetch: Callable = t.fetch_sources,
                  user: Any = None, _split: bool = False, claims: list[dict] | None = None) -> dict:
    """Run the three-opinion check over a batch. Never raises."""
    try:
        if user is None:
            user = load_user()
        urls: list[str] = []
        for L in letters:
            for u in footnote_urls(str(L.get("body", ""))):
                if u not in urls:
                    urls.append(u)
        excerpts = claim_excerpts(claims)
        if not urls and not excerpts:
            return {"status": "NO_SOURCES"}
        text = review_text(letters, user, always_label=_split)
        fetched = fetch(urls) if urls else []
        sources = _with_excerpts(urls, excerpts, fetched)
        size = len(text) + sum(len(x.get("text") or "") for x in sources if x.get("ok"))
        if len(letters) > 1 and size > PROMPT_BUDGET:  # #7396: one prompt for a big batch trips the audience gate ("text too long to judge") and no leg runs
            have = {x.get("url"): x for x in fetched}  # without excerpts: each part adds them once
            parts = [check_letters([L], legs, runner, lambda us, _h=have: [_h[u] for u in us if u in _h], user, _split=True, claims=claims)
                     for L in letters]
            return merge_results(parts)
        legs_out = t.run_review(text, sources, legs=legs, runner=runner)
        cons = t.consensus(legs_out, t.split_sentences(text))
        rows = cons.get("rows") or []
        return {
            "status": cons["status"],
            "ran": cons.get("ran"),
            "not_ran": cons.get("not_ran"),
            "sources": [{"url": s.get("url"), "ok": bool(s.get("ok")), "error": s.get("error")} for s in sources],
            "counts": _counts(rows),
            "flags": cons.get("flags") or [],
            "contradicted": any("CONTRADICTED" in _verdicts(r) for r in rows),
        }
    except Exception as e:
        return {"status": "ERROR", "error": str(e)}


def title_prefix(result: dict) -> str:
    """Title prefix when any claim is contradicted."""
    return "CHECK: " if result.get("contradicted") else ""


def _san(text: Any) -> str:
    s = re.sub(r"\s+", " ", str(text)).strip()
    s = s.replace("|", "/").replace("\u2014", "-").replace("\u2013", "-")
    s = s.replace("<", "(").replace(">", ")")  # #7396: a "<why>" in a refusal reason read as raw HTML and blocked the approve buttons
    return re.sub(r"safe to send", "[phrase removed]", s, flags=re.IGNORECASE)


def render_fact_check_section(result: dict) -> str:
    """Markdown fact check section, advisory only."""
    lines = ["## Fact check (advisory)", ""]
    status = result.get("status")
    if status == "ERROR":
        lines.append(f"The automatic check did not run ({_san(result.get('error', ''))}). "
                     "Check the facts by hand.")
    elif status == "NO_SOURCES":
        lines.append("No source links in the letters, so nothing could be checked.")
    else:
        ran = [_san(x) for x in (result.get("ran") or [])]
        lines.append("Legs that ran: " + (", ".join(ran) if ran else "none"))
        for item in result.get("not_ran") or []:
            label, reason = (list(item) + ["unknown"])[:2] if isinstance(item, (list, tuple)) else (item, "unknown")
            lines.append(f"Did not run: {_san(label)} ({_san(reason)})")
        if result.get("not_ran"):
            lines.append("Only subscription reviewers were tried. A paid one runs only if you say so.")
        srcs = result.get("sources") or []
        opened = sum(1 for s in srcs if s.get("ok"))
        lines.append(f"Sources opened: {opened} of {len(srcs)}")
        for s_ in (s_ for s_ in srcs if not s_.get("ok")):
            lines.append(f"Could not open: {_san(s_.get('url'))} ({_san(s_.get('error') or 'unknown')[:60]})")
        if opened < len(srcs):
            lines.append("A claim whose source could not be opened shows as not in sources; that is "
                         "the checker's limit, not a finding.")
        c = result.get("counts") or {}
        lines.append(
            "Claims by sentence: "
            f"{c.get('SUPPORTED', 0)} supported, {c.get('NOT_IN_SOURCES', 0)} not in sources, "
            f"{c.get('CONTRADICTED', 0)} contradicted, {c.get('ASK_OR_OPINION', 0)} asks/opinions"
        )
        if status == "INCOMPLETE":
            lines.append("Fewer than 3 legs ran, so treat this as weaker than usual.")
        flags = result.get("flags") or []
        if flags:
            lines += ["", "Flagged:"]
            for f in (f for f in flags if isinstance(f, dict)):
                sentence = _san(f.get("claim") or "")
                vs = f.get("verdicts") or {}
                detail = ", ".join(f"{_san(k)}={_san(v)}" for k, v in vs.items())
                prefix = "CONTRADICTED: " if "CONTRADICTED" in [str(v) for v in vs.values()] else ""
                lines.append(f"- {prefix}{sentence} ({detail})")
    lines += ["", _FOOTER]
    return "\n".join(lines)
