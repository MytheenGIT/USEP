"""BeautifulSoup adapter: Confluence storage-format HTML to (heading, lines) sections. Implements ports.models.HtmlSections."""

from __future__ import annotations

from typing import Any

from bs4 import BeautifulSoup
from bs4.element import (
    Comment,
    Declaration,
    Doctype,
    NavigableString,
    ProcessingInstruction,
    Tag,
)

_HEADINGS = {"h1", "h2", "h3", "h4", "h5", "h6"}
_CODE = {
    "pre",
    "ac:plain-text-body",
}  # code macro bodies and rendered tables; line breaks matter, so they are kept
_BLOCKS = _HEADINGS | _CODE | {"p", "li", "td", "th"}
_SKIP = {"ac:parameter"}  # macro settings (a language name, a title), not page content
_NOT_TEXT = (
    Comment,
    Declaration,
    Doctype,
    ProcessingInstruction,
)  # CDATA is text: code macros keep their code in it
HEADING_SEPARATOR = " > "
MAX_HTML_CHARS = 5_000_000  # shortcut: refuse a bigger page body (parsing time and memory grow with size); raise it if real pages need it


MAX_SPAN = (
    50  # a colspan or rowspan above this (or one that is not a number) is not trusted
)
MAX_TABLE_CHARS = (
    2 * MAX_HTML_CHARS
)  # all tables of one page, with merged cells repeated


def _span(cell: Tag, attribute: str) -> int:
    try:
        return min(max(int(str(cell.get(attribute, "1"))), 1), MAX_SPAN)
    except (TypeError, ValueError):
        return 1


def _tables_to_text(soup: BeautifulSoup) -> None:
    """Replaces each table by one block of text: a line per row, cells joined by ' | ', so a row stays together and a
    cell is read next to its header. A merged cell (colspan, rowspan) is repeated in every row and column it covers.
    A table inside a table cell is flattened into that cell. Raises ValueError when the repeated cells of the page's
    tables would pass MAX_TABLE_CHARS, so a small table of large spans cannot run the worker out of memory.
    """
    emitted = 0

    def emit(row: list[str], text: str) -> None:
        nonlocal emitted
        emitted += len(text) + 3  # with the ' | ' separator
        if emitted > MAX_TABLE_CHARS:
            raise ValueError(
                f"Confluence page tables expand to over {MAX_TABLE_CHARS} characters"
            )
        row.append(text)

    for table in reversed(soup.find_all("table")):  # innermost first
        rows = []
        covered: dict[
            int, list[Any]
        ] = {}  # column -> [rows still covered by a rowspan, text]
        for tr in table.find_all("tr"):
            if tr.find_parent("table") is not table:  # a row of a nested table
                continue
            cells = [c for c in tr.find_all(["th", "td"]) if c.find_parent("tr") is tr]
            row: list[str] = []
            col = i = 0
            while col in covered or i < len(cells):
                if (
                    col in covered
                ):  # a cell from an earlier row reaches down into this one
                    emit(row, covered[col][1])
                    covered[col][0] -= 1
                    if covered[col][0] == 0:
                        del covered[col]
                    col += 1
                    continue
                cell = cells[i]
                i += 1
                text = " ".join(cell.get_text(" ", strip=True).split())
                rowspan = _span(cell, "rowspan")
                for _ in range(_span(cell, "colspan")):
                    emit(row, text)
                    if rowspan > 1:
                        covered[col] = [rowspan - 1, text]
                    col += 1
            if any(row):
                rows.append(" | ".join(row))
        block = soup.new_tag("pre")
        block.string = "\n".join(rows)
        table.replace_with(block)


class Bs4Sections:
    def sections(self, html: str) -> list[tuple[str, list[str]]]:
        """Each string of text belongs to its nearest block element, so a paragraph inside a list item is read once, and
        an item with a nested list keeps its own text and the nested items' text separately. A section's heading is the
        path of headings above it ('Setup > Install'), so a nested section can be understood on its own.
        """
        if (
            len(html) > MAX_HTML_CHARS
        ):  # fail loud, so the caller can set the item aside; never drop content silently
            raise ValueError(
                f"Confluence page body is {len(html)} characters, over the {MAX_HTML_CHARS} limit"
            )
        soup = BeautifulSoup(html, "html.parser")
        _tables_to_text(soup)
        entries: dict[
            int, tuple[Tag, list[str]]
        ] = {}  # block element -> its strings, in document order
        for string in soup.descendants:
            if not isinstance(string, NavigableString) or isinstance(string, _NOT_TEXT):
                continue
            if any(parent.name in _SKIP for parent in string.parents):
                continue
            owner = next(
                (p for p in string.parents if p.name in _BLOCKS), string.parent
            )
            if owner is None:  # a string outside any element is not page content
                continue
            entries.setdefault(id(owner), (owner, []))[1].append(str(string))
        sections: list[tuple[str, list[str]]] = [("", [])]
        path: list[
            tuple[int, str]
        ] = []  # (level, text) of the headings above the current section
        for owner, strings in entries.values():
            if owner.name in _CODE:
                text = "".join(strings).strip("\n")
            else:
                text = " ".join(part for part in (s.strip() for s in strings) if part)
            if not text.strip():
                continue
            if owner.name in _HEADINGS:
                level = int(owner.name[1])
                while path and path[-1][0] >= level:
                    path.pop()
                path.append((level, text))
                sections.append((HEADING_SEPARATOR.join(t for _, t in path), []))
            else:
                sections[-1][1].append(text)
        return sections
