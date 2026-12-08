"""#7097/#7278: every page resistor serves gets exactly one tab icon (Todd msg 69257)."""

import re
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
TEMPLATES = REPO / "src" / "templates"
STATIC = REPO / "src" / "static"
WEBUI = REPO / "src" / "webui.py"

RENDER = re.compile(r"""\brender_template\s*\(\s*(['"])([^'"\r\n]+\.html)\1""")
EXTENDS = re.compile(r"""{%-?\s*extends\s+(['"])([^'"]+\.html)\1\s*-?%}""")
LINK = re.compile(
    r"""<!--.*?-->|<link(?=[\s/>])((?:[^"'<>]|"[^"]*"|'[^']*')*)>""",
    re.IGNORECASE | re.DOTALL,
)
ATTR = re.compile(r"""([^\s=/>]+)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+)))?""")
STATIC_URL = re.compile(
    r"""{{-?\s*url_for\s*\(\s*(['"])static\1\s*,\s*filename\s*=\s*"""
    r"""(['"])([^'"]+)\2\s*\)\s*-?}}"""
)


def served_templates():
    names = sorted({match[2] for match in RENDER.finditer(WEBUI.read_text(encoding="utf-8"))})
    assert names, f"No render_template calls with literal HTML names found in {WEBUI}"
    return names


def resolve_chain(name):
    chain = {}
    current = name
    while True:
        assert current not in chain, f"{name}: extends cycle {' -> '.join([*chain, current])}"
        path = TEMPLATES / current
        assert path.is_file(), f"{name}: missing template in extends chain: {current}"
        text = re.sub(r"\{#.*?#\}", "", path.read_text(encoding="utf-8"), flags=re.DOTALL)
        chain[current] = text
        parent = EXTENDS.search(text)
        if parent is None:
            return chain.values()
        current = parent[2]


def icon_links(text):
    hrefs = []
    for match in LINK.finditer(text):
        if match[1] is None:
            continue
        attrs = {}
        for key, double, single, bare in ATTR.findall(match[1]):
            attrs.setdefault(key.lower(), double or single or bare)
        if "icon" in attrs.get("rel", "").lower().split():
            hrefs.append(attrs.get("href"))
    return hrefs


@pytest.mark.parametrize("name", served_templates(), ids=str)
def test_served_template_has_one_tab_icon(name):
    hrefs = [href for text in resolve_chain(name) for href in icon_links(text)]
    assert len(hrefs) == 1, f"{name}: expected one tab icon, found {len(hrefs)}: {hrefs!r}"
    href = hrefs[0]
    assert href, f"{name}: tab icon has missing or empty href: {href!r}"
    if href.lower().startswith("data:"):
        return
    match = STATIC_URL.fullmatch(href)
    assert match or href.startswith("/static/"), f"{name}: unsupported tab icon href {href!r}"
    filename = match[3] if match else href[len("/static/"):]
    path = (STATIC / filename).resolve()
    assert path.is_relative_to(STATIC.resolve()) and path.is_file(), (
        f"{name}: tab icon href {href!r} does not point to a file under {STATIC}"
    )


def test_icon_links():
    base = """<LINK href="{{ url_for('static', filename='x.svg') }}" REL='shortcut ICON'>"""
    assert len(icon_links(base)) == 1
    assert icon_links('<link rel="stylesheet" href="/static/example.css">') == []
    assert icon_links('<link rel="apple-touch-icon" href="/static/example.png">') == []
