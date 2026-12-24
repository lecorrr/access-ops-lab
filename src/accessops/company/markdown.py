"""Our Markdown: how a link names a section, and where a link between two of our files leads."""

import re
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from itertools import pairwise
from urllib.parse import quote, unquote

from markdown_it import MarkdownIt
from markdown_it.token import Token

# Raw HTML stays text. The files are ours, and still nobody needs it there.
_PARSER = MarkdownIt("commonmark", {"html": False}).enable(["table", "strikethrough"])
# A file beside this one, a section of it, or a section of this one.
_OURS = re.compile(r"(?:([a-z0-9-]+)\.md)?(?:#(.+))?")


@dataclass(frozen=True, slots=True)
class Link:
    address: str
    file: str = ""  # without .md; empty when the link stays in its own file
    section: str = ""

    @property
    def is_elsewhere(self) -> bool:
        return self.address.startswith(("http://", "https://"))


def section_id(heading: str) -> str:
    """As GitHub names it, so that a link to a section works there and on our page alike."""
    return re.sub(r"[^\w\- ]", "", heading.strip().lower()).replace(" ", "-")


def sections(text: str) -> frozenset[str]:
    return frozenset(name for _, name in _headings(_PARSER.parse(text)))


def links(text: str) -> list[Link]:
    return [link for _, link in _links(_PARSER.parse(text))]


# On a phone a table is wider than the screen. The class is the one that our pages use for that.
_PARSER.add_render_rule("table_open", lambda *_: '<div class="wide"><table>\n')
_PARSER.add_render_rule("table_close", lambda *_: "</table></div>\n")


def to_html(text: str, address_of: Callable[[str], str]) -> str:
    """`address_of` says where one of our files is shown."""
    tokens = _PARSER.parse(text)
    for token, name in _headings(tokens):
        token.attrSet("id", name)
    for token, link in _links(tokens):
        if link.file:
            section = f"#{quote(link.section)}" if link.section else ""
            token.attrSet("href", address_of(link.file) + section)
    return str(_PARSER.renderer.render(tokens, _PARSER.options, {}))


def _headings(tokens: list[Token]) -> Iterator[tuple[Token, str]]:
    for token, inside in pairwise(tokens):
        if token.type == "heading_open":
            yield token, section_id(inside.content)


def _links(tokens: Iterable[Token]) -> Iterator[tuple[Token, Link]]:
    for token in tokens:
        for inner in token.children or ():
            if inner.type == "link_open":
                address = unquote(str(inner.attrs["href"]))
                found = _OURS.fullmatch(address)
                yield (
                    inner,
                    Link(address, found[1] or "", found[2] or "") if found else Link(address),
                )
