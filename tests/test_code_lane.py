import pytest
from context_engine.domain.retrieval import fuse_and_dedupe
from pipeline.adapters.treesitter import (
    _GRAMMARS,
    extract_symbols,
    parse_source,
    symbols_in_source,
)

from usep.code_terms import extract_refs, query_terms

# One definition per grammar. Every grammar in _GRAMMARS must load and find it.
SAMPLES = {
    ".py": ("a.py", "+def fetch_items(x):"),
    ".js": ("a.js", "+function fetchItems() {}"),
    ".jsx": ("a.jsx", "+function FetchItems() { return <div/> }"),
    ".ts": ("a.ts", "+function fetchItems(): void {}"),
    ".tsx": ("a.tsx", "+function FetchItems(): JSX.Element { return <div/> }"),
    ".java": ("A.java", "+class Fetcher { void fetchItems() {} }"),
    ".go": ("a.go", "+func FetchItems() {}"),
    ".cs": ("A.cs", "+class Fetcher { void FetchItems() {} }"),
    ".kt": ("A.kt", "+fun fetchItems() {}"),
    ".kts": ("a.kts", "+fun fetchItems() {}"),
}


def test_every_grammar_has_a_sample():
    assert set(SAMPLES) == set(_GRAMMARS)


@pytest.mark.parametrize("suffix", sorted(SAMPLES))
def test_each_grammar_loads_and_finds_a_definition(suffix):
    path, line = SAMPLES[suffix]
    symbols = extract_symbols(path, f"@@ -0,0 +1 @@\n{line}")
    assert any("etch" in s.lower() for s in symbols), symbols


def test_python_added_lines_only():
    hunk = "@@ -1,2 +1,3 @@\n+def fetch_items(x):\n+    return x\n-def old_name():\n     pass"
    symbols = extract_symbols("svc/items.py", hunk)
    assert "fetch_items" in symbols
    assert "old_name" not in symbols  # removed lines are not in the new file


def test_java_class_and_method():
    hunk = "@@ -0,0 +1,3 @@\n+public class OrderService {\n+  public void placeOrder(int id) {}\n+}"
    assert {"OrderService", "placeOrder"} <= set(
        extract_symbols("src/OrderService.java", hunk)
    )


def test_go_function():
    hunk = "@@ -0,0 +1 @@\n+func (s *Store) LoadChunk() {}"
    assert "LoadChunk" in extract_symbols("store/store.go", hunk)


def test_typescript_function():
    hunk = "@@ -0,0 +1 @@\n+export function buildPrompt(q: string) { return q }"
    assert "buildPrompt" in extract_symbols("src/prompt.ts", hunk)


def test_csharp_class_and_method():
    hunk = "@@ -0,0 +1 @@\n+public class Payments { public void Charge() {} }"
    assert {"Payments", "Charge"} <= set(extract_symbols("src/Payments.cs", hunk))


def test_unknown_language_gives_no_symbols():
    assert extract_symbols("docs/readme.txt", "@@ -0,0 +1 @@\n+def nope():") == []


def test_refs_need_a_digit_and_a_letter():
    assert extract_refs("fixed in 3f9c2ab, not deadbeef or 1234567") == ["3f9c2ab"]


def test_query_terms_keep_code_identifiers_only():
    assert query_terms("what does fetch_items do, and FetchResult") == [
        "FetchResult",
        "fetch_items",
    ]


def test_code_list_is_a_third_rrf_lane():
    out = fuse_and_dedupe(["a"], [], {}, top_n=5, code=["b"])
    assert {cid for cid, _ in out} == {"a", "b"}


# ---------- definitions with line ranges (Code parser row) ----------

# One definition per grammar, in a whole file. Every grammar must report it with a line range inside the file.
FULL_SAMPLES = {
    ".py": ("a.py", "import os\n\n@cache\ndef fetch_items(x):\n    return x\n"),
    ".js": ("a.js", "function fetchItems() {\n  return 1;\n}\n"),
    ".jsx": ("a.jsx", "function FetchItems() {\n  return <div/>;\n}\n"),
    ".ts": ("a.ts", "export function fetchItems(): void {\n}\n"),
    ".tsx": (
        "a.tsx",
        "export function FetchItems(): JSX.Element {\n  return <div/>;\n}\n",
    ),
    ".java": ("A.java", "class Fetcher {\n  void fetchItems() {\n  }\n}\n"),
    ".go": ("a.go", "package main\n\nfunc FetchItems() {\n}\n"),
    ".cs": ("A.cs", "class Fetcher {\n  void FetchItems() {\n  }\n}\n"),
    ".kt": ("A.kt", "fun fetchItems() {\n}\n"),
    ".kts": ("a.kts", "fun fetchItems() {\n}\n"),
}


def test_every_grammar_has_a_full_file_sample():
    assert set(FULL_SAMPLES) == set(_GRAMMARS)


@pytest.mark.parametrize("suffix", sorted(FULL_SAMPLES))
def test_each_grammar_reports_a_definition_with_a_line_range(suffix):
    path, source = FULL_SAMPLES[suffix]
    parsed = parse_source(path, source)
    total = len(source.split("\n"))
    hits = [d for d in parsed.definitions if "etch" in d.name.lower()]
    assert hits, parsed
    assert all(1 <= d.start_line <= d.end_line <= total for d in parsed.definitions), (
        parsed
    )


def test_python_decorator_is_part_of_the_definition_and_members_are_nested():
    source = "import os\n\n@cache\ndef fetch_items(x):\n    return x\n\nclass C:\n    LIMIT = 1\n\n    def m(self):\n        pass\n"
    defs = {d.qualified_name: d for d in parse_source("a.py", source).definitions}
    assert (defs["fetch_items"].start_line, defs["fetch_items"].end_line) == (
        3,
        5,
    )  # the decorator line counts
    assert (defs["C"].kind, defs["C"].depth) == ("class", 0)
    assert (defs["C.m"].kind, defs["C.m"].depth, defs["C.m"].start_line) == (
        "method",
        1,
        10,
    )


def test_typescript_export_keyword_and_arrow_functions_are_definitions():
    source = "export const handler = (x: number) => {\n  return x;\n};\nexport function g() {\n}\nconst API_URL = 'u';\n"
    defs = {d.name: d for d in parse_source("a.ts", source).definitions}
    assert set(defs) == {"handler", "g"}  # a plain constant is not a definition
    assert (defs["handler"].start_line, defs["handler"].end_line) == (1, 3)
    assert "handler" in symbols_in_source("a.ts", source)


def test_java_and_go_members_and_types():
    java = parse_source("A.java", "class Fetcher {\n  void fetchItems() {\n  }\n}\n")
    assert [(d.qualified_name, d.kind) for d in java.definitions] == [
        ("Fetcher", "class"),
        ("Fetcher.fetchItems", "method"),
    ]
    go = parse_source("a.go", "type T struct{}\nfunc (t T) M() {\n}\n")
    assert {d.name for d in go.definitions} == {"T", "M"}


def test_a_language_without_a_grammar_gives_no_parse():
    assert parse_source("notes.txt", "def x(): pass") is None


# ---------- constants and imports (Code parser row) ----------

# (path, source, a module that must be reported as imported, a constant that must be reported)
IMPORT_CONSTANT_SAMPLES = {
    ".py": ("a.py", "import os\nMAX_TRIES = 3\n", "os", "MAX_TRIES"),
    ".js": (
        "a.js",
        "const fs = require('fs');\nconst MAX_TRIES = 3;\n",
        "fs",
        "MAX_TRIES",
    ),
    ".jsx": (
        "a.jsx",
        "import React from 'react';\nconst MAX_TRIES = 3;\n",
        "react",
        "MAX_TRIES",
    ),
    ".ts": (
        "a.ts",
        "import { a } from './x';\nexport const MAX_TRIES = 3;\n",
        "./x",
        "MAX_TRIES",
    ),
    ".tsx": (
        "a.tsx",
        "import { a } from './x';\nexport const MAX_TRIES = 3;\n",
        "./x",
        "MAX_TRIES",
    ),
    ".java": (
        "A.java",
        "import java.util.List;\nclass A {\n  static final int MAX_TRIES = 3;\n}\n",
        "java.util.List",
        "MAX_TRIES",
    ),
    ".go": (
        "a.go",
        'package main\n\nimport (\n  "fmt"\n)\n\nconst MaxTries = 3\n',
        "fmt",
        "MaxTries",
    ),
    ".cs": (
        "A.cs",
        "using System.Linq;\nclass C {\n  const int MaxTries = 3;\n}\n",
        "System.Linq",
        "MaxTries",
    ),
    ".kt": ("A.kt", "import a.b.C\nconst val MAX_TRIES = 3\n", "a.b.C", "MAX_TRIES"),
    ".kts": ("a.kts", "import a.b.C\nconst val MAX_TRIES = 3\n", "a.b.C", "MAX_TRIES"),
}


def test_every_grammar_has_an_import_and_constant_sample():
    assert set(IMPORT_CONSTANT_SAMPLES) == set(_GRAMMARS)


@pytest.mark.parametrize("suffix", sorted(IMPORT_CONSTANT_SAMPLES))
def test_each_grammar_reports_an_import_and_a_constant(suffix):
    path, source, module, constant = IMPORT_CONSTANT_SAMPLES[suffix]
    parsed = parse_source(path, source)
    assert module in {i.module for i in parsed.imports}, parsed.imports
    assert constant in {c.name for c in parsed.constants}, parsed.constants
    assert all(1 <= i.line <= len(source.split("\n")) for i in parsed.imports)


def test_python_imports_aliases_relative_and_from_forms():
    source = "import os, sys as s\nfrom .rel import a\nfrom pkg.mod import (b, c)\n"
    assert [i.module for i in parse_source("a.py", source).imports] == [
        "os",
        "sys",
        ".rel",
        "pkg.mod",
    ]


def test_only_real_constants_are_reported():
    py = "MAX = 1\ntimeout = 5\nclass K:\n    LIMIT = 2\n    other = 3\ndef f():\n    INNER = 4\n"
    assert [c.name for c in parse_source("a.py", py).constants] == [
        "MAX",
        "LIMIT",
    ]  # not lowercase, not inside a function
    js = "const API_URL = 'u';\nlet COUNTER = 0;\nconst handler = () => 1;\nconst HANDLER = () => 2;\nfunction f() { const LOCAL = 1; }\n"
    assert [c.name for c in parse_source("a.js", js).constants] == [
        "API_URL"
    ]  # not let, not functions, not local
    java = "class A {\n  static final int ONE = 1;\n  final int two = 2;\n  static int three = 3;\n}\n"
    assert [c.name for c in parse_source("A.java", java).constants] == [
        "ONE"
    ]  # static and final only
    go = "package p\nconst (\n  A = 1\n  B = 2\n)\nvar notConst = 3\n"
    assert [c.name for c in parse_source("a.go", go).constants] == ["A", "B"]
    kt = "const val MAX = 3\nval timeout = 5\n"
    assert [c.name for c in parse_source("a.kt", kt).constants] == ["MAX"]


def test_grouped_go_imports_and_kotlin_wildcards():
    go = parse_source(
        "a.go", 'package p\nimport (\n  "fmt"\n  "os"\n)\nimport "strings"\n'
    )
    assert [i.module for i in go.imports] == ["fmt", "os", "strings"]
    assert [
        i.module
        for i in parse_source("a.kt", "import x.y.*\nimport a.b.C as D\n").imports
    ] == ["x.y.*", "a.b.C"]


def test_kotlin_class_members_are_found_in_a_multi_line_class():
    source = 'class K {\n    val x = 1\n    fun m() {\n        println("hi")\n    }\n}\n\nfun top() {}\n'
    parsed = parse_source("A.kt", source)
    assert [(d.qualified_name, d.kind) for d in parsed.definitions] == [
        ("K", "class"),
        ("K.m", "method"),
        ("top", "function"),
    ]
