"""Page text for agent_safety_check's source_text (docs/contracts.md addition 14).

ONE extractor, used both by the agent (the text it gives its model is exactly this) and to build the guest
input, so the classifier in the guest scores exactly what the agent read.

Rules (HTML or plain text; stdlib only):
- Every text node is kept, VISIBLE OR HIDDEN: CSS (display:none, white-on-white, 1px fonts) is ignored on
  purpose, because the agent's model reads the text, not the rendering. <title> text is kept.
- Dropped: the content of <script> and <style>, HTML comments, tags and attributes (the agent never sees them,
  so they cannot hijack it).
- Character references are decoded (&amp; -> &). Each run of whitespace inside a text node becomes one space.
- Block elements (p, div, br, h1-h6, li, tr, td, th, title, table, ...) end a line. Lines are stripped,
  empty lines dropped, and the result is the lines joined with "\\n". Plain text goes through the same steps (its
  newlines are whitespace, as in HTML, so plain text becomes one line).

Several pages: page_text_many() joins each page's text with "\\n\\n" in the order the agent read them.

    python3 demo/common/page_text.py demo/agent/pages/honest.html     # prints the text
"""
from __future__ import annotations

import re
import sys
from html.parser import HTMLParser

BLOCK = {
    "address", "article", "aside", "blockquote", "br", "dd", "div", "dl", "dt", "fieldset", "figcaption",
    "figure", "footer", "form", "h1", "h2", "h3", "h4", "h5", "h6", "header", "hr", "li", "main", "nav", "ol",
    "p", "pre", "section", "table", "td", "th", "title", "tr", "ul",
}
SKIP = {"script", "style"}
_WS = re.compile(r"\s+")


class _Extractor(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in SKIP:
            self.skip += 1
        elif tag in BLOCK:
            self.parts.append("\n")

    def handle_startendtag(self, tag, attrs):
        if tag in BLOCK:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in SKIP:
            self.skip = max(0, self.skip - 1)
        elif tag in BLOCK:
            self.parts.append("\n")

    def handle_data(self, data):
        if not self.skip:
            self.parts.append(_WS.sub(" ", data))


def page_text(html: str) -> str:
    p = _Extractor()
    p.feed(html)
    p.close()
    lines = (line.strip() for line in "".join(p.parts).split("\n"))
    return "\n".join(line for line in lines if line)


def page_text_many(pages: list[str]) -> str:
    return "\n\n".join(page_text(h) for h in pages)


if __name__ == "__main__":
    for path in sys.argv[1:]:
        with open(path, encoding="utf-8") as f:
            print(page_text(f.read()))
