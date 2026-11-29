"""Tree-sitter adapter: definitions (symbols) from source code. Implements ports.models.SymbolExtractor.

Only the extracted names and line ranges are indexed, never the full diff text. Languages without a grammar
produce nothing; their chunks still reach the keyword and vector lanes.
"""

from __future__ import annotations

import importlib
import re
from collections.abc import Iterable
from functools import cache
from pathlib import PurePosixPath

from tree_sitter import Language, Node, Parser

from usep.code_model import Constant, Definition, Import, ParsedSource
from usep.code_terms import diff_to_source

# suffix -> (grammar module, function that returns the language pointer)
_GRAMMARS: dict[str, tuple[str, str]] = {
    ".py": ("tree_sitter_python", "language"),
    ".js": ("tree_sitter_javascript", "language"),
    ".jsx": ("tree_sitter_javascript", "language"),
    ".ts": ("tree_sitter_typescript", "language_typescript"),
    ".tsx": ("tree_sitter_typescript", "language_tsx"),
    ".java": ("tree_sitter_java", "language"),
    ".go": ("tree_sitter_go", "language"),
    ".cs": ("tree_sitter_c_sharp", "language"),
    ".kt": ("tree_sitter_kotlin", "language"),
    ".kts": ("tree_sitter_kotlin", "language"),
}

SUPPORTED_SUFFIXES = frozenset(_GRAMMARS)

# Node types that declare a named symbol, across the grammars above, and the kind they report.
_KINDS = {
    "function_definition": "function",
    "function_declaration": "function",
    "method_declaration": "method",
    "method_definition": "method",
    "constructor_declaration": "method",
    "class_definition": "class",
    "class_declaration": "class",
    "record_declaration": "class",
    "object_declaration": "class",
    "interface_declaration": "interface",
    "struct_declaration": "type",
    "type_spec": "type",
    "enum_declaration": "enum",
}
_NAME_TYPES = {
    "identifier",
    "simple_identifier",
    "type_identifier",
    "property_identifier",
}
# A decorator (Python) or an export keyword (JavaScript, TypeScript) is part of the definition's lines.
_WRAPPERS = {"decorated_definition", "export_statement"}
_DECLARATIONS = {"lexical_declaration", "variable_declaration"}
_FUNCTION_VALUES = {"arrow_function", "function_expression", "function"}


@cache
def _parser(suffix: str) -> Parser | None:
    spec = _GRAMMARS.get(suffix)
    if spec is None:
        return None
    module, fn = spec
    lang = Language(getattr(importlib.import_module(module), fn)())
    return Parser(lang)


def _name_of(node: Node) -> str | None:
    name = node.child_by_field_name("name")
    if name is None:
        name = next((c for c in node.children if c.type in _NAME_TYPES), None)
    return _text(name) if name is not None else None


def _definition(node: Node) -> tuple[str, str, Node] | None:
    """(name, kind, the node whose lines are the definition) for a node that declares a symbol."""
    if node.type in _KINDS:
        name, kind, ranged = _name_of(node), _KINDS[node.type], node
    elif node.type == "variable_declarator":  # const handler = () => {...}
        value = node.child_by_field_name("value")
        if value is None or value.type not in _FUNCTION_VALUES:
            return None
        parent = node.parent
        name, kind = _name_of(node), "function"
        ranged = parent if parent is not None and parent.type in _DECLARATIONS else node
    else:
        return None
    if name is None:
        return None
    if ranged.parent is not None and ranged.parent.type in _WRAPPERS:
        ranged = ranged.parent
    return name, kind, ranged


def _end_line(node: Node) -> int:
    row, col = node.end_point
    return max(row + 1 if col > 0 else row, node.start_point[0] + 1)


_UPPER = re.compile(r"^[A-Z][A-Z0-9_]*$")
_JS_FAMILY = {".js", ".jsx", ".ts", ".tsx"}
_FUNCTION_SCOPES = {
    "function_definition",
    "function_declaration",
    "method_declaration",
    "method_definition",
    "constructor_declaration",
    "arrow_function",
    "function_expression",
    "function",
    "lambda",
    "function_body",
}


def _text(node: Node) -> str:
    return (node.text or b"").decode("utf-8")


def _field_names(nodes: Iterable[Node]) -> list[str]:
    """The text of the `name` field of every node that has one."""
    return [
        _text(name)
        for d in nodes
        if (name := d.child_by_field_name("name")) is not None
    ]


def _unquote(text: str) -> str:
    return text.strip("\"'`")


def _imports_of(node: Node, suffix: str) -> list[str]:
    """Module names imported by this node (a statement can import several)."""
    t = node.type
    if suffix == ".py":
        if t == "import_statement":
            out = []
            for child in node.children_by_field_name("name"):
                target = (
                    child.child_by_field_name("name")
                    if child.type == "aliased_import"
                    else child
                )
                if target is not None:
                    out.append(_text(target))
            return out
        if t == "import_from_statement":
            module = node.child_by_field_name("module_name")
            return [_text(module)] if module is not None else []
    elif suffix in _JS_FAMILY:
        if t in ("import_statement", "export_statement"):
            source = node.child_by_field_name("source")
            return [_unquote(_text(source))] if source is not None else []
        if t == "call_expression":  # require("x")
            function, arguments = (
                node.child_by_field_name("function"),
                node.child_by_field_name("arguments"),
            )
            if (
                function is not None
                and _text(function) == "require"
                and arguments is not None
            ):
                first = next(
                    (c for c in arguments.children if c.type == "string"), None
                )
                return [_unquote(_text(first))] if first is not None else []
    elif suffix == ".java":
        if t == "import_declaration":
            match = re.match(r"import\s+(?:static\s+)?([\w.*]+)\s*;", _text(node))
            return [match.group(1)] if match else []
    elif suffix == ".go":
        if t == "import_spec":
            literal = next(
                (
                    c
                    for c in node.children
                    if c.type in ("interpreted_string_literal", "raw_string_literal")
                ),
                None,
            )
            return [_unquote(_text(literal))] if literal is not None else []
    elif suffix == ".cs":
        if t == "using_directive":
            match = re.match(
                r"using\s+(?:static\s+)?(?:\w+\s*=\s*)?([\w.]+)\s*;", _text(node)
            )
            return [match.group(1)] if match else []
    elif (
        suffix in (".kt", ".kts")
        and t == "import"
        and any(c.type == "qualified_identifier" for c in node.children)
    ):
        match = re.match(r"import\s+([\w.]*\w(?:\.\*)?)", _text(node))
        return [match.group(1)] if match else []
    return []


def _constants_of(node: Node, suffix: str, in_function: bool) -> list[str]:
    """Names of constants declared by this node. Python and JavaScript family: UPPER_CASE names only."""
    t = node.type
    if in_function:
        return []
    if suffix == ".py" and t == "assignment":
        left = node.child_by_field_name("left")
        return (
            [_text(left)]
            if left is not None
            and left.type == "identifier"
            and _UPPER.match(_text(left))
            else []
        )
    if suffix in _JS_FAMILY and t == "lexical_declaration":
        kind = node.child_by_field_name("kind")
        if kind is None or kind.type != "const":
            return []
        out = []
        for declarator in (c for c in node.children if c.type == "variable_declarator"):
            name, value = (
                declarator.child_by_field_name("name"),
                declarator.child_by_field_name("value"),
            )
            if (
                name is not None
                and _UPPER.match(_text(name))
                and (value is None or value.type not in _FUNCTION_VALUES)
            ):
                out.append(_text(name))
        return out
    if suffix == ".java" and t == "field_declaration":
        modifiers = next((c for c in node.children if c.type == "modifiers"), None)
        if modifiers is not None and {"static", "final"} <= set(
            _text(modifiers).split()
        ):
            return _field_names(node.children_by_field_name("declarator"))
    if suffix == ".go" and t == "const_spec":
        return [_text(c) for c in node.children if c.type == "identifier"]
    if (
        suffix == ".cs"
        and t == "field_declaration"
        and any(c.type == "modifier" and _text(c) == "const" for c in node.children)
    ):
        declaration = next(
            (c for c in node.children if c.type == "variable_declaration"), None
        )
        if declaration is not None:
            return _field_names(
                d for d in declaration.children if d.type == "variable_declarator"
            )
    if suffix in (".kt", ".kts") and t == "property_declaration":
        modifiers = next((c for c in node.children if c.type == "modifiers"), None)
        if modifiers is not None and "const" in _text(modifiers).split():
            variable = next(
                (c for c in node.children if c.type == "variable_declaration"), None
            )
            return [_text(variable)] if variable is not None else []
    return []


def parse_source(path: str, source: str) -> ParsedSource | None:
    suffix = PurePosixPath(path).suffix.lower()
    parser = _parser(suffix)
    if parser is None:
        return None
    tree = parser.parse(source.encode("utf-8"))
    found: list[Definition] = []
    constants: list[Constant] = []
    imports: list[Import] = []
    # explicit stack, so a deeply nested tree cannot hit the recursion limit
    stack: list[tuple[Node, tuple[str, ...], int, bool]] = [
        (tree.root_node, (), 0, False)
    ]
    while stack:
        node, container, depth, in_function = stack.pop()
        line = node.start_point[0] + 1
        constants += [
            Constant(name, line) for name in _constants_of(node, suffix, in_function)
        ]
        imports += [Import(module, line) for module in _imports_of(node, suffix)]
        in_function = in_function or node.type in _FUNCTION_SCOPES
        hit = _definition(node)
        if hit is not None:
            name, kind, ranged = hit
            if kind == "function" and container:
                kind = "method"
            found.append(
                Definition(
                    name=name,
                    qualified_name=".".join((*container, name)),
                    kind=kind,
                    start_line=ranged.start_point[0] + 1,
                    end_line=_end_line(ranged),
                    depth=depth,
                )
            )
            container, depth = (*container, name), depth + 1
        stack.extend(
            (child, container, depth, in_function) for child in reversed(node.children)
        )
    found.sort(key=lambda d: (d.start_line, d.depth, d.end_line))
    return ParsedSource(
        definitions=tuple(found),
        constants=tuple(sorted(set(constants), key=lambda c: (c.line, c.name))),
        imports=tuple(sorted(set(imports), key=lambda i: (i.line, i.module))),
    )


def extract_symbols(path: str, hunk: str) -> list[str]:
    """Symbols from a diff hunk only. Use symbols_in_source for the whole file."""
    return symbols_in_source(path, diff_to_source(hunk))


def symbols_in_source(path: str, source: str) -> list[str]:
    parsed = parse_source(path, source)
    return sorted({d.name for d in parsed.definitions}) if parsed is not None else []


class TreeSitterSymbols:
    suffixes = SUPPORTED_SUFFIXES

    def symbols_in_source(self, path: str, source: str) -> list[str]:
        return symbols_in_source(path, source)

    def extract_symbols(self, path: str, hunk: str) -> list[str]:
        return extract_symbols(path, hunk)

    def parse_source(self, path: str, source: str) -> ParsedSource | None:
        return parse_source(path, source)
