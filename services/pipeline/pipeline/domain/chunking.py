"""Module 3 chunking rules (spec section 4).

Each chunk carries: chunk_id, source type, source item id, source object key,
parent entity id, position, content hash, token count, chunker version.
Token count is an approximation (about 4 characters per token) until a real
tokenizer is chosen for the model (see README).
"""

from __future__ import annotations

import hashlib
import math
import re
import uuid
from collections.abc import Iterable, Iterator, Sequence
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any

from pipeline.domain.manifests import is_lock_file, manifest_kind, parse_manifest
from usep.chunk import Chunk
from usep.code_model import Constant, Definition
from usep.code_terms import extract_refs
from usep.pii import redact
from usep.ports.models import HtmlSections, SymbolExtractor
from usep.search_filter import repo_path

NAMESPACE = uuid.UUID("6f0c2b7e-0000-4000-8000-00000000c0de")

# Where `_make` adds the counts of what it redacts (by kind), when the caller wants them. A context variable, so
# chunking on several threads each counts into its own caller's dict.
REDACTIONS: ContextVar[dict[str, int] | None] = ContextVar("chunk_redactions", default=None)


def approx_tokens(text: str) -> int:
    return max(1, math.ceil(len(text) / 4))


def _redacted(value: str, count: bool = True) -> str:
    result = redact(value)
    sink = REDACTIONS.get()
    if count and sink is not None:
        for kind, n in result.counts.items():
            sink[kind] = sink.get(kind, 0) + n
    return result.text


def _make(
    source_type: str,
    item_id: str,
    object_key: str,
    parent: str,
    position: int,
    text: str,
    context: str,
    id_context: str | None = None,
) -> Chunk:
    """`id_context` is the part of the context that names the chunk: no page version, commit ref or line range, so an
    edit elsewhere in the object leaves this chunk's ID, row and vector alone. It defaults to the context.

    The text and context are redacted first, so the ID and the content hash come from what is stored and embedded,
    never from a secret or a personal number. A chunk the filter changes gets a new ID, so its old row and vector
    (built from the unredacted text) are replaced, not kept.
    """
    text, context = _redacted(text), _redacted(context)
    if id_context is not None:
        id_context = _redacted(id_context, count=False)  # a part of the context, already counted
    body = f"{context}\n{text}".strip()
    digest = hashlib.sha256(body.encode()).hexdigest()
    named = f"{context if id_context is None else id_context}\n{text}".strip()
    name_digest = hashlib.sha256(named.encode()).hexdigest()
    chunk_id = str(uuid.uuid5(NAMESPACE, f"{object_key}|{position}|{name_digest}"))
    return Chunk(
        chunk_id=chunk_id,
        source_type=source_type,
        source_item_id=item_id,
        source_object_key=object_key,
        parent_entity_id=parent,
        position=position,
        text=text.strip(),
        context=context,
        content_hash=digest,
        token_count=approx_tokens(body),
    )


_AC = re.compile(r"acceptance criteria", re.IGNORECASE)

MAX_CHUNK_CHARS = 4000  # about 1000 tokens: the largest Jira or Confluence chunk
MIN_SECTION_CHARS = 600  # Confluence sections are packed together until the chunk reaches this size


def _pieces(text: str, limit: int = MAX_CHUNK_CHARS) -> list[str]:
    """Cuts text into pieces of at most `limit` characters, at line breaks. A single line longer than the limit is cut
    mid-line (shortcut: no sentence-aware cut; revisit if the golden set shows split sentences hurting retrieval).
    """
    if len(text) <= limit:
        return [text]
    pieces: list[str] = []
    current = ""
    for line in text.split("\n"):
        while len(line) > limit:
            if current:
                pieces.append(current)
                current = ""
            pieces.append(line[:limit])
            line = line[limit:]
        if current and len(current) + 1 + len(line) > limit:
            pieces.append(current)
            current = line
        else:
            current = f"{current}\n{line}" if current else line
    if current:
        pieces.append(current)
    return pieces


def _jira_facts(fields: dict[str, Any]) -> str:
    """One line of issue facts (type, status, priority, labels, components, fix versions) so a question such as
    'open bugs about payments' has something to match. Names of people are not included.
    """

    def name(field: str) -> str:
        value = fields.get(field)
        return value.get("name", "") if isinstance(value, dict) else ""

    def names(field: str) -> str:
        return ", ".join(
            v.get("name", "") if isinstance(v, dict) else str(v) for v in fields.get(field) or []
        )

    facts = [
        ("Type", name("issuetype")),
        ("Status", name("status")),
        ("Priority", name("priority")),
        ("Labels", names("labels")),
        ("Components", names("components")),
        ("Fix versions", names("fixVersions")),
    ]
    return " | ".join(f"{label}: {value}" for label, value in facts if value)


def chunk_jira(issue: dict[str, Any], object_key: str) -> list[Chunk]:
    """One chunk for summary, facts and description; one for the acceptance-criteria block; one per comment.

    A part longer than MAX_CHUNK_CHARS becomes several chunks.
    """
    key = issue["key"]
    fields = issue.get("fields", {})
    summary = fields.get("summary") or ""
    head, criteria, tail = _split_description(fields.get("description"))
    context = f"{key}: {summary}"
    chunks: list[Chunk] = []

    def add(text: str) -> None:
        for piece in _pieces(text):
            chunks.append(_make("jira", key, object_key, key, len(chunks), piece, context))

    facts = _jira_facts(fields)
    add("\n".join(part for part in (summary, facts, head) if part))
    for part in (criteria, tail):
        if part.strip():
            add(part)
    for comment in (fields.get("comment") or {}).get("comments", []):
        text = _adf_to_text(comment.get("body"))
        if text.strip():
            add(text)
    for chunk in chunks:
        chunk.story_keys = [
            key
        ]  # the chunk's own issue key; keys mentioned elsewhere are the link resolver's job
    return chunks


_WIKI_HEADING = re.compile(
    r"^h([1-6])\.\s"
)  # a heading line in a plain-text (non-ADF) description; '#' is a list item there


def _split_description(description: Any) -> tuple[str, str, str]:
    """(before, acceptance criteria, after). The criteria block starts at the first block that mentions 'acceptance
    criteria'. If that block is a heading, the block runs until the next heading of the same or a higher level, so its
    sub-headings (one per scenario) stay with it; if it is a paragraph, it runs until the next heading of any level.
    What follows is kept apart instead of being swallowed by the criteria.
    """
    if isinstance(description, dict):
        blocks = [
            (
                (n.get("attrs") or {}).get("level", 1) if n.get("type") == "heading" else 0,
                _adf_to_text(n),
            )
            for n in description.get("content", [])
        ]  # (heading level, or 0 for other blocks; text)
    else:
        blocks = []
        for line in _adf_to_text(description).split("\n"):
            heading = _WIKI_HEADING.match(line)
            blocks.append((int(heading.group(1)) if heading else 0, line))

    def join(part: list[tuple[int, str]]) -> str:
        return "\n".join(text for _, text in part).strip()

    start = next((i for i, (_, text) in enumerate(blocks) if _AC.search(text)), None)
    if start is None:
        return join(blocks), "", ""
    reach = blocks[start][0] or 6  # a paragraph start is ended by a heading of any level
    end = next(
        (i for i in range(start + 1, len(blocks)) if 0 < blocks[i][0] <= reach),
        len(blocks),
    )
    return join(blocks[:start]), join(blocks[start:end]), join(blocks[end:])


def _adf_to_text(node: Any) -> str:
    """Jira descriptions are ADF JSON. Walk it and keep the text."""
    if node is None:
        return ""
    if isinstance(node, str):
        return node
    parts: list[str] = []

    def walk(n: Any) -> None:
        if isinstance(n, dict):
            kind = n.get("type")
            if kind == "tableRow":  # a row stays on one line, cells joined by ' | '
                cells = [" ".join(_adf_to_text(cell).split()) for cell in n.get("content", [])]
                parts.append("\n" + " | ".join(cells))
                return
            if kind == "text":
                parts.append(n.get("text", ""))
            elif kind in (
                "inlineCard",
                "blockCard",
            ):  # a link to an issue or page: keep the URL
                parts.append(n.get("attrs", {}).get("url", ""))
            # a "mention" node is left out on purpose: it holds a person's name
            if kind in (
                "paragraph",
                "heading",
                "listItem",
                "codeBlock",
                "hardBreak",
                "blockCard",
            ):
                parts.append("\n")
            for child in n.get("content", []):
                walk(child)
        elif isinstance(n, list):
            for child in n:
                walk(child)

    walk(node)
    return "".join(parts).strip()


def chunk_confluence(page: dict[str, Any], object_key: str, parser: HtmlSections) -> list[Chunk]:
    """Split the storage-format body by heading. Title and version are carried on each chunk."""
    page_id = str(page["id"])
    title = page.get("title") or ""
    version = (page.get("version") or {}).get("number", "")
    context = f"{title} (v{version})"
    storage = ((page.get("body") or {}).get("storage") or {}).get("value") or ""
    sections = parser.sections(storage)
    texts: list[str] = []
    current = ""  # small sections waiting to be packed together

    def flush() -> None:
        nonlocal current
        if current:
            texts.append(current)
            current = ""

    for heading, lines in sections:
        body = "\n".join(lines)
        if not (heading or body):
            continue
        text = f"{heading}\n{body}".strip()
        if len(text) > MAX_CHUNK_CHARS:
            # a long section is cut at line breaks; every piece repeats the heading so it can be understood on its own
            flush()
            room = max(MAX_CHUNK_CHARS // 2, MAX_CHUNK_CHARS - len(heading) - 1)
            texts.extend(f"{heading}\n{piece}".strip() for piece in _pieces(body, room))
        elif current and len(current) < MIN_SECTION_CHARS and len(current) + 2 + len(text) <= MAX_CHUNK_CHARS:
            current = f"{current}\n\n{text}"  # a short section joins the one before it, headings kept
        else:
            flush()
            current = text
    flush()
    return [
        _make("confluence", page_id, object_key, page_id, pos, text, context, title)
        for pos, text in enumerate(texts)
    ]


def chunk_gitlab(
    item: dict[str, Any],
    object_type: str,
    object_key: str,
    project: str,
    extractor: SymbolExtractor,
) -> list[Chunk]:
    """MR: description, then one chunk per diff hunk. Commit: message, then one chunk per diff hunk."""
    ident = str(item.get("iid") or item.get("id"))
    parent = f"{project}!{ident}" if object_type == "merge_request" else f"{project}@{ident}"
    context = item.get("title") or (item.get("message") or "")[:80]
    chunks: list[Chunk] = []
    pos = 0
    description = item.get("description") if object_type == "merge_request" else item.get("message")
    if description:
        own_refs = [item["id"], item["short_id"]] if object_type == "commit" else []
        for piece in _pieces(description):
            chunk = _make("gitlab", ident, object_key, parent, pos, piece, context)
            chunk.refs = sorted(set(own_refs) | set(extract_refs(piece)))
            chunks.append(chunk)
            pos += 1
    file_symbols: dict[
        str, list[str]
    ] = {}  # path -> symbols of the whole file, parsed once however many hunks it has
    for change in item.get("changes", []):
        diff = change.get("diff", "")
        path = change.get("new_path") or change.get("old_path") or ""
        full = item.get("files", {}).get(path)
        if full is not None and path not in file_symbols:
            file_symbols[path] = extractor.symbols_in_source(path, full)
        for hunk in _split_hunks(diff):
            symbols = file_symbols[path] if full is not None else extractor.extract_symbols(path, hunk)
            for piece in _pieces(f"{path}\n{hunk}", MAX_CODE_CHARS):
                chunk = _make("gitlab", ident, object_key, parent, pos, piece, context)
                chunk.symbols = list(symbols)
                chunk.paths = [path]
                chunk.refs = extract_refs(piece)
                chunks.append(chunk)
                pos += 1
    for chunk in chunks:
        chunk.repo = repo_path(project)
    return chunks


FILE_WINDOW_LINES = 200  # the largest chunk, in lines
MAX_CODE_CHARS = 20_000  # the largest code chunk, in characters (about 5,000 tokens): a few very long lines must not make a huge chunk
MAX_FILE_CHARS = 1_000_000  # a file longer than this is generated or minified: no chunks, like a lock file
SMALL_LINES = 20  # neighbouring blocks shorter than this are packed into one chunk (up to FILE_WINDOW_LINES)
FRAGMENT_LINES = 3  # code outside definitions this short (a closing brace, a comment) joins its neighbour


@dataclass
class _Segment:
    start: int  # 1-based, inclusive
    end: int
    names: list[str]
    label: str
    count: int = 1  # how many blocks were packed into this segment
    gap: bool = False  # lines outside any definition

    @property
    def span(self) -> int:
        return self.end - self.start + 1


def chunk_gitlab_file(
    item: dict[str, Any], object_key: str, project: str, extractor: SymbolExtractor
) -> list[Chunk]:
    """A whole code file, one chunk per definition. Falls back to fixed windows when there is no parse.

    Every non-blank line lands in exactly one chunk. A chunk's symbols are the definitions inside it, not the whole
    file's. A definition longer than FILE_WINDOW_LINES is split into its members; a long function with no members is
    split into windows that all carry its name. Short neighbours are packed together so a file of many small
    functions does not become many tiny chunks. A dependency manifest becomes plain-text chunks whose symbols are
    the package names (the file text stays the evidence); a lock file gives no chunks.
    """
    path, ref = item["path"], item.get("ref", "")
    if is_lock_file(path):  # machine-generated: nothing worth embedding
        return []
    if (
        len(item["text"]) > MAX_FILE_CHARS
    ):  # a bundle or a minified file: nothing a person would search for in it
        return []
    text = item["text"].replace("\r\n", "\n").replace("\r", "\n")
    lines = text.split("\n")
    is_manifest = (
        manifest_kind(path) is not None
    )  # matched on the base name, so a manifest never reaches a code grammar
    manifest = parse_manifest(path, text) if is_manifest else None
    parsed = None if is_manifest else extractor.parse_source(path, text)
    use_parse = parsed is not None and bool(parsed.definitions)
    manifest_label = ""
    if parsed is not None and use_parse:
        segments = _pack(_absorb(_cover(lines, parsed.definitions, 1, len(lines), 0, "", parsed.constants)))
    else:
        last = len(lines)
        while last and not lines[last - 1].strip():  # a trailing newline is not a line of code
            last -= 1
        segments = [
            _Segment(a, b, [], "") for a, b in _window_ranges(1, last) if "".join(lines[a - 1 : b]).strip()
        ]
        if manifest is not None:  # the file text stays the evidence; the package names become symbols
            for seg in segments:
                window = "\n".join(lines[seg.start - 1 : seg.end])
                seg.names = sorted(
                    {d.name for d in manifest.dependencies if _mentions(window, d.search_text)}
                )
            manifest_label = f"dependency manifest {manifest.ecosystem}"
    chunks: list[Chunk] = []
    for seg in segments:
        label = _label(seg) if use_parse else manifest_label
        context = f"{path} @ {ref} ({label + ', ' if label else ''}lines {seg.start}-{seg.end})"
        id_context = f"{path} ({label})"  # no ref or lines: a new commit or a moved block keeps the ID
        for piece in _pieces("\n".join(lines[seg.start - 1 : seg.end]), MAX_CODE_CHARS):
            chunk = _make(
                "gitlab",
                path,
                object_key,
                f"{project}:{path}",
                len(chunks),
                piece,
                context,
                id_context,
            )
            chunk.symbols = sorted(set(seg.names))
            chunk.paths = [path]
            chunk.repo = repo_path(project)
            chunks.append(chunk)
    return chunks


def _label(seg: _Segment) -> str:
    if seg.count > 1:
        shown = ", ".join(sorted(set(seg.names))[:5])
        return f"{seg.count} blocks: {shown}" if shown else f"{seg.count} blocks"
    return seg.label


def _window_ranges(start: int, end: int) -> list[tuple[int, int]]:
    return [(a, min(a + FILE_WINDOW_LINES - 1, end)) for a in range(start, end + 1, FILE_WINDOW_LINES)]


def _gap(
    lines: list[str],
    start: int,
    end: int,
    label: str,
    constants: Iterable[Constant] = (),
) -> list[_Segment]:
    """Code outside any definition (imports, constants, module code): trim blank edges, then windows."""
    while start <= end and not lines[start - 1].strip():
        start += 1
    while end >= start and not lines[end - 1].strip():
        end -= 1
    if start > end:
        return []
    return [
        _Segment(a, b, [c.name for c in constants if a <= c.line <= b], label, gap=True)
        for a, b in _window_ranges(start, end)
    ]


def _cover(
    lines: list[str],
    definitions: Sequence[Definition],
    lo: int,
    hi: int,
    depth: int,
    owner: str,
    constants: Iterable[Constant] = (),
) -> list[_Segment]:
    """Segments for lines lo..hi: the definitions at this depth inside the range, and the code between them."""
    here = [d for d in definitions if d.depth == depth and d.start_line >= lo and d.end_line <= hi]
    segments: list[_Segment] = []
    cursor = lo
    for d in here:
        if d.start_line < cursor:  # overlaps an earlier definition: already covered
            continue
        segments += _gap(
            lines,
            cursor,
            d.start_line - 1,
            f"{owner} (outside its members)" if owner else "code outside definitions",
            constants,
        )
        label = f"{d.kind} {d.qualified_name}"
        inside = sorted(
            {x.name for x in definitions if x.start_line >= d.start_line and x.end_line <= d.end_line}
            | {c.name for c in constants if d.start_line <= c.line <= d.end_line}
        )
        if d.end_line - d.start_line + 1 <= FILE_WINDOW_LINES:
            segments.append(_Segment(d.start_line, d.end_line, inside, label))
        else:
            members = [
                x
                for x in definitions
                if x.depth == depth + 1 and x.start_line > d.start_line and x.end_line <= d.end_line
            ]
            if members:  # the header, then each member
                inner = _cover(
                    lines,
                    definitions,
                    d.start_line,
                    d.end_line,
                    depth + 1,
                    label,
                    constants,
                )
                for seg in inner:
                    if seg.label.endswith("(outside its members)"):  # the owner's own lines carry its name
                        seg.names = [d.name, *seg.names]
                segments += inner
            else:  # one long function: windows that all carry its name
                segments += [
                    _Segment(a, b, [d.name], label) for a, b in _window_ranges(d.start_line, d.end_line)
                ]
        cursor = d.end_line + 1
    segments += _gap(
        lines,
        cursor,
        hi,
        f"{owner} (outside its members)" if owner else "code outside definitions",
        constants,
    )
    return segments


def _absorb(segments: list[_Segment]) -> list[_Segment]:
    """A fragment of code outside definitions (at most FRAGMENT_LINES lines) joins the next segment, or the previous
    one when it is last. So a class's closing brace is not a one-line chunk that carries the class name.
    """
    out: list[_Segment] = []
    carried: _Segment | None = None
    for seg in segments:
        if carried is not None:
            if seg.end - carried.start + 1 <= FILE_WINDOW_LINES:
                seg.start, seg.names = carried.start, carried.names + seg.names
            else:  # it does not fit: it stays a chunk of its own, so no chunk exceeds FILE_WINDOW_LINES
                out.append(carried)
            carried = None
        if seg.gap and seg.span <= FRAGMENT_LINES:
            carried = seg
            continue
        out.append(seg)
    if carried is not None:
        if out and carried.end - out[-1].start + 1 <= FILE_WINDOW_LINES:
            out[-1].end, out[-1].names = carried.end, out[-1].names + carried.names
        else:
            out.append(carried)
    return out


def _mentions(window: str, token: str) -> bool:
    """Whole-token match, so package2 does not match package200."""
    return re.search(r"(?<![\w.-])" + re.escape(token) + r"(?![\w.-])", window) is not None


def _pack(segments: list[_Segment]) -> list[_Segment]:
    packed: list[_Segment] = []
    for seg in segments:
        last = packed[-1] if packed else None
        if (
            last is not None
            and last.span < SMALL_LINES
            and seg.span < SMALL_LINES
            and seg.end - last.start + 1 <= FILE_WINDOW_LINES
        ):
            last.end, last.count = seg.end, last.count + seg.count
            last.names = last.names + seg.names
        else:
            packed.append(seg)
    return packed


def _split_hunks(diff: str) -> list[str]:
    if not diff:
        return []
    parts = re.split(r"(?m)^(?=@@ )", diff)
    return [p for p in parts if p.strip()]


def chunk_figma(file_payload: dict[str, Any], object_key: str, file_key: str) -> list[Chunk]:
    """Text layers, grouped by frame. The frame name and page name are the context."""
    chunks: list[Chunk] = []
    pos = 0
    for page in file_payload.get("pages", []):
        page_name = page.get("name", "")
        for frame in page.get("children", []):
            if frame.get("type") not in ("FRAME", "COMPONENT", "SECTION"):
                continue
            frame_name = frame.get("name", "")
            texts = [n.get("characters", "") for n in _walk(frame) if n.get("type") == "TEXT"]
            texts = [t for t in texts if t.strip()]
            if not texts:
                continue
            context = f"{page_name} / {frame_name}"
            chunks.append(
                _make(
                    "figma",
                    frame.get("id", frame_name),
                    object_key,
                    file_key,
                    pos,
                    "\n".join(texts),
                    context,
                )
            )
            pos += 1
    return chunks


def chunk_attachment(
    payload: dict[str, Any], object_key: str, item_id: str, parent: str, source: str
) -> list[Chunk]:
    """Chunks of an attachment's text, by segment. Context: file name and where in the file (page, moment).

    The source type is the source the file came from (a Confluence attachment is `confluence`), so a source filter
    finds it; the context says it is an attachment.
    """
    name = payload.get("name") or "attachment"
    chunks: list[Chunk] = []
    for segment in payload.get("segments") or []:
        for piece in _pieces(segment.get("text") or ""):
            if piece.strip():
                context = f"attachment {name} / {segment.get('label', '')}"
                chunks.append(
                    _make(
                        source,
                        item_id,
                        object_key,
                        parent,
                        len(chunks),
                        piece,
                        context,
                    )
                )
    return chunks


def _walk(node: dict[str, Any]) -> Iterator[dict[str, Any]]:
    yield node
    for child in node.get("children", []) or []:
        yield from _walk(child)
