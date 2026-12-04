"""What the code parser reports about one source file. Plain data; the parser adapter fills it in."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Definition:
    name: str
    qualified_name: str  # for example Fetcher.fetch_items
    kind: str  # function, method, class, interface, enum or type
    start_line: int  # 1-based, inclusive; includes decorators and an export keyword
    end_line: int  # 1-based, inclusive
    depth: int  # 0 for a top-level definition, 1 for a member, and so on


@dataclass(frozen=True)
class Constant:
    name: str
    line: int  # 1-based


@dataclass(frozen=True)
class Import:
    module: str  # for example os, ./x, java.util.List, fmt, System.Linq, a.b.C
    line: int  # 1-based


@dataclass(frozen=True)
class ParsedSource:
    definitions: tuple[Definition, ...] = ()
    constants: tuple[Constant, ...] = ()
    imports: tuple[Import, ...] = ()
