"""Navigation par titre dans les deux guides HTML livrés avec l’application."""
from html.parser import HTMLParser
from urllib.parse import unquote

import pytest

from scripts import build_docs


class GuideParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.ids = []
        self.links = []
        self.headings = []

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        if "id" in values:
            self.ids.append(values["id"])
        if tag == "a" and values.get("href", "").startswith("#"):
            self.links.append(unquote(values["href"][1:]))
        if tag in {"h1", "h2", "h3", "h4", "h5", "h6"}:
            self.headings.append(int(tag[1]))


@pytest.mark.parametrize(("source", "language"), [("guide.md", "fr"), ("guide.en.md", "en")])
def test_navigation_du_guide(tmp_path, monkeypatch, source, language):
    (tmp_path / source).write_bytes((build_docs.DOCS / source).read_bytes())
    monkeypatch.setattr(build_docs, "DOCS", tmp_path)
    build_docs.build(source, "guide.html", language, "Contenu", "Guide")
    guide = GuideParser()
    guide.feed((tmp_path / "guide.html").read_text(encoding="utf-8"))
    assert guide.links[0] == "content"
    assert len(guide.ids) == len(set(guide.ids))
    assert set(guide.links) <= set(guide.ids)
    assert guide.headings[0] == 1 and guide.headings.count(1) == 1
    assert all(b <= a + 1 for a, b in zip(guide.headings, guide.headings[1:], strict=False))
