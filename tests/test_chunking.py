"""The chunker (Chunker row): chunk rules per source, deterministic IDs, symbols from the full file."""

from __future__ import annotations

from pipeline.adapters.beautifulsoup import Bs4Sections
from pipeline.adapters.treesitter import TreeSitterSymbols
from pipeline.domain.chunking import (
    FILE_WINDOW_LINES,
    MAX_CHUNK_CHARS,
    _pieces,
    chunk_confluence,
    chunk_figma,
    chunk_gitlab,
    chunk_gitlab_file,
    chunk_jira,
)

from usep.code_terms import NoSymbols


def test_jira_chunks_split_description_acceptance_criteria_and_comments():
    issue = {
        "key": "P-1",
        "fields": {
            "summary": "Retry payments",
            "description": {
                "type": "doc",
                "content": [
                    {
                        "type": "paragraph",
                        "content": [{"type": "text", "text": "Add retries."}],
                    },
                    {
                        "type": "paragraph",
                        "content": [
                            {
                                "type": "text",
                                "text": "Acceptance Criteria: retry 3 times.",
                            }
                        ],
                    },
                ],
            },
            "comment": {
                "comments": [
                    {
                        "body": {
                            "type": "doc",
                            "content": [
                                {
                                    "type": "paragraph",
                                    "content": [
                                        {"type": "text", "text": "Looks good."}
                                    ],
                                }
                            ],
                        }
                    }
                ]
            },
        },
    }
    chunks = chunk_jira(issue, "raw/jira/x.json")
    assert len(chunks) == 3
    assert chunks[1].text.startswith("Acceptance Criteria")
    assert chunks[2].text == "Looks good."


def test_confluence_chunks_split_by_heading_and_carry_title_version():
    filler = "x" * 700  # long enough that the sections are not packed together
    page = {
        "id": "9",
        "title": "Runbook",
        "version": {"number": 4},
        "body": {
            "storage": {
                "value": f"<h1>Setup</h1><p>Install. {filler}</p><h1>Deploy</h1><p>Ship it. {filler}</p>"
            }
        },
    }
    chunks = chunk_confluence(page, "raw/confluence/x.json", Bs4Sections())
    texts = [c.text for c in chunks]
    assert len(texts) == 2
    assert texts[0].startswith("Setup") and "Install." in texts[0]
    assert texts[1].startswith("Deploy") and "Ship it." in texts[1]
    assert all(c.context == "Runbook (v4)" for c in chunks)


def adf(*blocks):
    return {"type": "doc", "content": list(blocks)}


def para(*inline):
    return {"type": "paragraph", "content": list(inline)}


def text(value):
    return {"type": "text", "text": value}


def test_confluence_reads_nested_lists_and_table_cells_once_and_keeps_code_macros():
    html = (
        "<h2>Setup</h2><ul><li><p>Install it</p></li><li>Run it<ul><li>fast</li></ul></li></ul>"
        "<table><tr><td><p>cell A</p></td><td>cell B</td></tr></table>"
        '<ac:structured-macro ac:name="code"><ac:parameter ac:name="language">python</ac:parameter>'
        "<ac:plain-text-body><![CDATA[def f():\n    return 1]]></ac:plain-text-body></ac:structured-macro>"
    )
    (_, before), (heading, lines) = Bs4Sections().sections(html)
    assert heading == "Setup" and before == []
    assert lines == [
        "Install it",
        "Run it",
        "fast",
        "cell A | cell B",
        "def f():\n    return 1",
    ]  # nothing twice, no macro setting


def test_confluence_headings_carry_their_path_and_tables_keep_their_rows():
    html = (
        "<h1>A</h1><p>a</p><h2>B</h2><table><thead><tr><th>Name</th><th>Role</th></tr></thead>"
        "<tbody><tr><td><p>x</p></td><td>y</td></tr></tbody></table><h2>C</h2><h3>D</h3><p>deep</p>"
        "<h1>E</h1><h3>F</h3><p>skips a level</p>"
    )
    sections = dict(Bs4Sections().sections(html))
    assert list(sections) == ["", "A", "A > B", "A > C", "A > C > D", "E", "E > F"]
    assert sections["A > B"] == [
        "Name | Role\nx | y"
    ]  # header and row stay together, cells side by side


def test_merged_table_cells_are_repeated_in_every_row_and_column_they_cover():
    html = (
        '<table><tr><th rowspan="2">Env</th><th colspan="2">Limits</th></tr>'
        "<tr><td>soft</td><td>hard</td></tr><tr><td>prod</td><td>1</td><td>2</td></tr></table>"
    )
    assert Bs4Sections().sections(html)[0][1] == [
        "Env | Limits | Limits\nEnv | soft | hard\nprod | 1 | 2"
    ]


def test_junk_or_huge_spans_are_capped_and_never_blow_up():
    from pipeline.adapters.beautifulsoup import MAX_SPAN

    html = (
        '<table><tr><td colspan="abc">a</td><td colspan="999999999">b</td><td rowspan="-3">c</td></tr>'
        '<tr><td rowspan="999999999">d</td></tr><tr><td>e</td></tr></table>'
    )
    rows = Bs4Sections().sections(html)[0][1][0].split("\n")
    assert rows[0].split(" | ").count("b") == MAX_SPAN and rows[0].startswith("a | b")
    assert (
        len(rows) == 3 and rows[1] == "d" and rows[2].startswith("d | e")
    )  # the huge rowspan reaches down, the table stays small


def test_small_confluence_sections_are_packed_together_with_their_headings_and_big_ones_are_not():
    small = "".join(f"<h2>Part {i}</h2><p>short note {i}</p>" for i in range(6))
    page = {
        "id": "9",
        "title": "T",
        "version": {"number": 1},
        "body": {"storage": {"value": f"<h1>Top</h1>{small}"}},
    }
    chunks = chunk_confluence(page, "raw/c/9.json", Bs4Sections())
    assert (
        len(chunks) == 1 and chunks[0].text.count("Top > Part") == 6
    )  # one chunk, every heading path kept
    big = (
        "<h2>Big</h2>"
        + "".join(f"<p>{'w' * 900}</p>" for _ in range(6))
        + "<h2>Tail</h2><p>tail</p>"
    )  # over the cap
    page["body"]["storage"]["value"] = f"<h2>Intro</h2><p>hi</p>{big}"
    texts = [c.text for c in chunk_confluence(page, "raw/c/9.json", Bs4Sections())]
    assert (
        texts[0] == "Intro\nhi"
    )  # a section that must be cut stands apart: the small one before it is not mixed in
    assert all(len(t) <= MAX_CHUNK_CHARS for t in texts) and texts[-1] == "Tail\ntail"
    assert all(t.startswith("Big") for t in texts[1:-1]) and len(texts) >= 4


def test_a_long_confluence_section_is_cut_at_line_breaks_and_every_piece_repeats_the_heading():
    body = "".join(
        f"<p>line {i} " + "x" * 90 + "</p>" for i in range(120)
    )  # about 12,000 characters
    page = {
        "id": "9",
        "title": "T",
        "version": {"number": 1},
        "body": {"storage": {"value": f"<h1>Big</h1>{body}"}},
    }
    chunks = chunk_confluence(page, "raw/c/9.json", Bs4Sections())
    assert len(chunks) >= 3 and all(
        len(c.text) <= MAX_CHUNK_CHARS and c.text.startswith("Big\n") for c in chunks
    )
    assert [c.position for c in chunks] == list(range(len(chunks)))
    kept = [line for c in chunks for line in c.text.split("\n")[1:]]
    assert kept == [
        f"line {i} " + "x" * 90 for i in range(120)
    ]  # every line, once, in order


def test_pieces_never_exceed_the_limit_and_lose_nothing():
    assert _pieces("short") == ["short"]
    assert _pieces("a\nb\nc", 3) == ["a\nb", "c"]
    huge = "y" * 25
    parts = _pieces(huge, 10)
    assert parts == ["y" * 10, "y" * 10, "y" * 5]
    mixed = "\n".join(["ab"] * 7 + [huge])
    assert all(len(p) <= 10 for p in _pieces(mixed, 10)) and "".join(
        _pieces(mixed, 10)
    ).replace("\n", "") == mixed.replace("\n", "")


def test_jira_head_chunk_carries_the_issue_facts_but_no_people():
    issue = {
        "key": "P-1",
        "fields": {
            "summary": "Retry payments",
            "description": adf(para(text("Add retries."))),
            "issuetype": {"name": "Story"},
            "status": {"name": "In Progress"},
            "priority": {"name": "High"},
            "labels": ["payments", "retry"],
            "components": [{"name": "billing"}],
            "fixVersions": [],
            "assignee": {"displayName": "A Person"},
            "reporter": {"displayName": "B Person"},
        },
    }
    head = chunk_jira(issue, "raw/j")[0]
    assert head.text == (
        "Retry payments\nType: Story | Status: In Progress | Priority: High | Labels: payments, retry | "
        "Components: billing\nAdd retries."
    )
    assert "Person" not in head.text
    bare = chunk_jira(
        {"key": "P-2", "fields": {"summary": "s", "description": None}}, "raw/j"
    )[0]
    assert bare.text == "s"  # no facts: no empty facts line


def test_jira_text_keeps_code_links_and_line_breaks_and_leaves_out_mentions():
    description = adf(
        para(
            text("See "),
            {"type": "inlineCard", "attrs": {"url": "https://jira.example/browse/P-9"}},
            {"type": "mention", "attrs": {"id": "u1", "text": "@Some Person"}},
            text(" now"),
        ),
        {"type": "codeBlock", "content": [text("x = 1")]},
        para(text("one"), {"type": "hardBreak"}, text("two")),
    )
    body = chunk_jira(
        {"key": "P-1", "fields": {"summary": "s", "description": description}}, "raw/j"
    )[0].text
    assert "https://jira.example/browse/P-9" in body and "Some Person" not in body
    assert (
        "\nx = 1\n" in f"\n{body}\n" and "one\ntwo" in body
    )  # code on its own line, the break kept


def heading(value):
    return {"type": "heading", "attrs": {"level": 2}, "content": [text(value)]}


def test_the_acceptance_criteria_block_ends_at_the_next_heading():
    description = adf(
        para(text("Add retries.")),
        heading("Acceptance Criteria"),
        para(text("retry 3 times")),
        para(text("back off")),
        heading("Notes"),
        para(text("see the runbook")),
    )
    issue = {"key": "P-1", "fields": {"summary": "s", "description": description}}
    texts = [c.text for c in chunk_jira(issue, "raw/j")]
    assert texts == [
        "s\nAdd retries.",
        "Acceptance Criteria\nretry 3 times\nback off",
        "Notes\nsee the runbook",
    ]
    inline = adf(
        para(text("Add retries.")),
        para(text("Acceptance Criteria: retry 3 times.")),
        para(text("more criteria")),
    )
    texts = [
        c.text
        for c in chunk_jira(
            {"key": "P-2", "fields": {"summary": "s", "description": inline}}, "raw/j"
        )
    ]
    assert texts == [
        "s\nAdd retries.",
        "Acceptance Criteria: retry 3 times.\nmore criteria",
    ]  # no heading after it: the rest belongs to it
    plain = "Add retries.\nh2. Acceptance Criteria\nretry 3 times\nh2. Notes\nsee the runbook"  # a non-ADF description
    texts = [
        c.text
        for c in chunk_jira(
            {"key": "P-3", "fields": {"summary": "s", "description": plain}}, "raw/j"
        )
    ]
    assert texts == [
        "s\nAdd retries.",
        "h2. Acceptance Criteria\nretry 3 times",
        "h2. Notes\nsee the runbook",
    ]
    none = chunk_jira(
        {
            "key": "P-4",
            "fields": {
                "summary": "s",
                "description": adf(para(text("nothing special"))),
            },
        },
        "raw/j",
    )
    assert [c.text for c in none] == ["s\nnothing special"]


def test_numbered_list_lines_in_a_plain_text_description_do_not_end_the_criteria():
    plain = "Intro\nh2. Acceptance Criteria\n# retry 3 times\n# back off\nh2. Notes\nsee runbook"  # '#' is a list item in Jira markup
    texts = [
        c.text
        for c in chunk_jira(
            {"key": "P-1", "fields": {"summary": "s", "description": plain}}, "raw/j"
        )
    ]
    assert texts == [
        "s\nIntro",
        "h2. Acceptance Criteria\n# retry 3 times\n# back off",
        "h2. Notes\nsee runbook",
    ]


def test_criteria_with_sub_headings_stay_together_until_a_heading_of_the_same_or_a_higher_level():
    def sub(level, value):
        return {"type": "heading", "attrs": {"level": level}, "content": [text(value)]}

    description = adf(
        para(text("Intro")),
        sub(2, "Acceptance Criteria"),
        sub(3, "Scenario 1"),
        para(text("given a")),
        sub(3, "Scenario 2"),
        para(text("given b")),
        sub(2, "Notes"),
        para(text("n")),
    )
    texts = [
        c.text
        for c in chunk_jira(
            {"key": "P-1", "fields": {"summary": "s", "description": description}},
            "raw/j",
        )
    ]
    assert texts == [
        "s\nIntro",
        "Acceptance Criteria\nScenario 1\ngiven a\nScenario 2\ngiven b",
        "Notes\nn",
    ]
    inside_paragraph = adf(
        para(text("Acceptance Criteria: all of these")),
        sub(3, "Scenario 1"),
        para(text("given a")),
    )
    texts = [
        c.text
        for c in chunk_jira(
            {"key": "P-2", "fields": {"summary": "s", "description": inside_paragraph}},
            "raw/j",
        )
    ]
    assert texts == [
        "s",
        "Acceptance Criteria: all of these",
        "Scenario 1\ngiven a",
    ]  # a paragraph start ends at any heading


def test_a_confluence_body_over_the_size_limit_is_refused_not_cut():
    import pytest
    from pipeline.adapters.beautifulsoup import MAX_HTML_CHARS

    with pytest.raises(ValueError, match="limit"):
        Bs4Sections().sections("x" * (MAX_HTML_CHARS + 1))
    assert Bs4Sections().sections("<p>ok</p>") == [("", ["ok"])]


def test_jira_tables_keep_each_row_on_one_line():
    def cell(value):
        return {"type": "tableCell", "content": [para(text(value))]}

    table = {
        "type": "table",
        "content": [
            {"type": "tableRow", "content": [cell("Env"), cell("Limit")]},
            {"type": "tableRow", "content": [cell("prod"), cell("100")]},
        ],
    }
    body = chunk_jira(
        {"key": "P-1", "fields": {"summary": "s", "description": adf(table)}}, "raw/j"
    )[0].text
    assert body == "s\nEnv | Limit\nprod | 100"


def test_a_long_jira_description_and_a_long_comment_are_split():
    long = "\n".join(
        f"line {i} " + "z" * 90 for i in range(100)
    )  # about 10,000 characters
    issue = {
        "key": "P-1",
        "fields": {
            "summary": "s",
            "description": adf(para(text("start"))),
            "comment": {"comments": [{"body": adf(para(text(long)))}]},
        },
    }
    chunks = chunk_jira(issue, "raw/j")
    assert len(chunks) >= 4 and all(len(c.text) <= MAX_CHUNK_CHARS for c in chunks)
    assert [c.position for c in chunks] == list(range(len(chunks))) and all(
        c.story_keys == ["P-1"] for c in chunks
    )
    assert len({c.chunk_id for c in chunks}) == len(chunks)


def test_gitlab_mr_chunks_description_and_each_hunk():
    mr = {
        "iid": 12,
        "title": "Add retry",
        "description": "Adds retry.",
        "changes": [
            {"new_path": "a.py", "diff": "@@ -1 +1 @@\n-x\n+y\n@@ -9 +9 @@\n-p\n+q\n"}
        ],
    }
    chunks = chunk_gitlab(
        mr,
        "merge_request",
        "raw/gitlab/x.json",
        "https://gitlab.example/g/r",
        TreeSitterSymbols(),
    )
    assert len(chunks) == 3  # description + 2 hunks
    assert chunks[0].parent_entity_id.endswith("!12")


def test_figma_chunks_group_text_by_frame():
    payload = {
        "pages": [
            {
                "name": "Checkout",
                "children": [
                    {
                        "type": "FRAME",
                        "id": "1:2",
                        "name": "Pay",
                        "children": [
                            {"type": "TEXT", "characters": "Pay now"},
                            {"type": "TEXT", "characters": "Cancel"},
                        ],
                    }
                ],
            }
        ]
    }
    chunks = chunk_figma(payload, "raw/figma/x.json", "FILE")
    assert len(chunks) == 1
    assert chunks[0].context == "Checkout / Pay"
    assert "Pay now" in chunks[0].text and "Cancel" in chunks[0].text


def test_chunk_ids_are_deterministic():
    issue = {"key": "P-1", "fields": {"summary": "s", "description": None}}
    a = chunk_jira(issue, "k")[0].chunk_id
    b = chunk_jira(issue, "k")[0].chunk_id
    assert a == b


def test_gitlab_chunks_use_the_full_file_so_untouched_symbols_are_found():
    file_text = (
        "def fetch_items(x):\n    return x\n\ndef untouched_helper():\n    return 1\n"
    )
    payload = {
        "iid": 3,
        "sha": "abc1234",
        "title": "t",
        "description": "d",
        "changes": [
            {
                "new_path": "svc/items.py",
                "diff": "@@ -0,0 +1,2 @@\n+def fetch_items(x):\n+    return x",
            }
        ],
        "files": {"svc/items.py": file_text},
    }
    chunks = chunk_gitlab(
        payload, "merge_request", "raw/gitlab/mr.json", "g/r", TreeSitterSymbols()
    )
    hunk = next(c for c in chunks if c.paths)
    assert {"fetch_items", "untouched_helper"} <= set(hunk.symbols)


# ---------- symbol-based file chunks (Chunker row) ----------


def file_item(text, path="svc/mod.py"):
    return {
        "web_url": "https://gitlab.example/g/r",
        "path": path,
        "ref": "main",
        "text": text,
    }


def chunks_of(text, path="svc/mod.py", extractor=None):
    return chunk_gitlab_file(
        file_item(text, path),
        "raw/gitlab/f.json",
        "g/r",
        extractor or TreeSitterSymbols(),
    )


def nonblank(text):
    """Non-blank lines, ignoring indentation (a chunk's text is stripped, so its first line loses its indent)."""
    return [line.strip() for line in text.split("\n") if line.strip()]


def func(name, body_lines):
    return [f"def {name}():"] + [f"    v{i} = {i}" for i in range(body_lines)]


def test_each_definition_is_its_own_chunk_with_only_its_own_symbols():
    header = [f"import mod{i}" for i in range(6)]
    text = "\n".join(header + [""] + func("alpha", 24) + [""] + func("beta", 24) + [""])
    chunks = chunks_of(text)
    assert [c.symbols for c in chunks] == [
        [],
        ["alpha"],
        ["beta"],
    ]  # six import lines are a chunk of their own
    assert "function alpha" in chunks[1].context and chunks[1].context.endswith(
        "lines 8-32)"
    )
    assert all(c.paths == ["svc/mod.py"] for c in chunks)


def test_a_fragment_of_a_few_lines_joins_its_neighbour_instead_of_being_a_chunk():
    text = "\n".join(
        ["import os", "import sys", ""]
        + func("alpha", 24)
        + [""]
        + func("beta", 24)
        + [""]
    )
    chunks = chunks_of(text)
    assert [c.symbols for c in chunks] == [["alpha"], ["beta"]]
    assert "import os" in chunks[0].text and chunks[0].context.endswith("lines 1-28)")


def test_a_fragment_that_would_push_a_chunk_past_the_limit_stays_a_chunk_of_its_own():
    text = "\n".join(
        ["print('start')", ""] + func("long_one", 199) + [""] + func("tail", 24)
    )
    chunks = chunks_of(text)
    assert all(len(c.text.split("\n")) <= FILE_WINDOW_LINES for c in chunks)
    assert [line for c in chunks for line in nonblank(c.text)] == nonblank(text)


def brace_class(name, members, member_lines=24):
    body = ""
    for i in range(members):
        body += (
            f"    void m{i}() {{\n"
            + "".join(f"        int y{j} = {j};\n" for j in range(member_lines))
            + "    }\n"
        )
    return f"public class {name} {{\n    static final int SIZE = 10;\n\n{body}}}\n"


def test_a_long_java_class_splits_into_members_and_its_closing_brace_is_not_a_chunk():
    text = "import java.util.List;\n\n" + brace_class("Big", 9)
    chunks = chunks_of(text, path="Big.java")
    assert [line for c in chunks for line in nonblank(c.text)] == nonblank(
        text
    )  # none lost, none doubled, in order
    assert all(len(c.text.split("\n")) <= FILE_WINDOW_LINES for c in chunks)
    assert all(
        len(nonblank(c.text)) > 1 for c in chunks
    )  # no one-line chunk such as a lone closing brace
    assert (
        chunks[0].symbols == ["Big", "SIZE"]
        and "import java.util.List;" in chunks[0].text
    )
    assert chunks[-1].text.rstrip().endswith("}") and {"m8", "Big"} <= set(
        chunks[-1].symbols
    )  # the trailer joins the last member
    assert [[s for s in c.symbols if s.startswith("m")] for c in chunks[1:]] == [
        [f"m{i}"] for i in range(9)
    ]


def test_a_long_typescript_class_keeps_every_line_exactly_once():
    body = "".join(
        f"  method{i}(): number {{\n"
        + "".join(f"    const v{j} = {j};\n" for j in range(24))
        + "    return 1;\n  }\n"
        for i in range(9)
    )
    text = f"import {{ a }} from './a';\nexport class Big {{\n  static LIMIT = 3;\n{body}}}\n"
    chunks = chunks_of(text, path="big.ts")
    assert [line for c in chunks for line in nonblank(c.text)] == nonblank(text)
    assert (
        all(len(c.text.split("\n")) <= FILE_WINDOW_LINES for c in chunks)
        and len(chunks) >= 9
    )
    assert all(len(nonblank(c.text)) > 1 for c in chunks)


def test_every_non_blank_line_lands_in_exactly_one_chunk_and_no_chunk_is_too_long():
    big_class = ["class Big:"]
    for i in range(10):
        big_class += [f"    def m{i}(self):"] + [f"        y = {j}" for j in range(24)]
    text = "\n".join(
        ["import os", "", "X = 1", ""]
        + big_class
        + ["", "print('between')", ""]
        + func("long_one", 259)
        + ["", "if __name__ == '__main__':", "    pass"]
    )
    chunks = chunks_of(text)
    assert [line for c in chunks for line in nonblank(c.text)] == nonblank(
        text
    )  # none lost, none doubled, in order
    assert all(len(c.text.split("\n")) <= FILE_WINDOW_LINES for c in chunks)
    symbols = [c.symbols for c in chunks]
    assert any("Big" in s for s in symbols) and all(
        any(f"m{i}" in s for s in symbols) for i in range(10)
    )  # the class splits into its members
    long_windows = [c for c in chunks if c.symbols == ["long_one"]]
    assert len(long_windows) == 2  # one long function: windows that all carry its name


def test_small_neighbours_are_packed_but_keep_all_their_symbols():
    text = "\n\n".join(f"def f{i}():\n    return {i}" for i in range(10)) + "\n"
    chunks = chunks_of(text)
    assert 1 < len(chunks) < 10
    assert sorted(s for c in chunks for s in c.symbols) == sorted(
        f"f{i}" for i in range(10)
    )
    assert [line for c in chunks for line in nonblank(c.text)] == nonblank(text)


def test_code_between_definitions_is_chunked_and_belongs_to_no_symbol():
    gap = [
        "setting = load()",
        "run(setting)",
        "log(setting)",
        "audit(setting)",
        "report(setting)",
    ]
    text = "\n".join(func("alpha", 24) + [""] + gap + [""] + func("beta", 24))
    chunks = chunks_of(text)
    between = [c for c in chunks if "setting = load()" in c.text]
    assert (
        len(between) == 1 and between[0].symbols == []
    )  # a lowercase assignment is not a constant
    assert "code outside definitions" in between[0].context


def test_a_language_without_a_parser_falls_back_to_fixed_windows():
    code = "def alpha():\n    return 1\n" + "x = 0\n" * 450
    chunks = chunks_of(code, extractor=NoSymbols())
    assert len(chunks) == 3 and all(
        c.symbols == [] for c in chunks
    )  # 452 lines in 200-line windows
    assert chunks[0].context == "svc/mod.py @ main (lines 1-200)"
    assert chunks_of("some text\n" * 5, path="notes.txt")[0].context.endswith(
        "(lines 1-5)"
    )  # no grammar for .txt


def test_windows_after_a_definition_carry_no_symbols_and_blank_or_empty_files_give_no_chunks():
    code = "def alpha():\n    return 1\n" + "x = 0\n" * 450
    chunks = chunks_of(code)
    assert [c.symbols for c in chunks] == [
        ["alpha"],
        [],
        [],
        [],
    ]  # the definition, then 450 lines in 3 windows
    assert chunks_of("") == [] and chunks_of("\n\n   \n") == []


def test_windows_line_endings_and_ids_are_stable():
    text = "def a():\r\n    return 1\r\n"
    first, second = chunks_of(text), chunks_of(text)
    assert "\r" not in first[0].text
    assert [c.chunk_id for c in first] == [c.chunk_id for c in second]


def test_constant_names_are_symbols_of_the_chunk_that_holds_them():
    cls = ["class Tuning:", "    LIMIT = 2", ""] + [
        f"    def m{i}(self):\n        return {i}" for i in range(2)
    ]
    text = "\n".join(
        ["import os", "MAX_TRIES = 3", ""] + func("alpha", 24) + [""] + cls
    )
    chunks = chunks_of(text)
    by_text = {tuple(c.symbols): c for c in chunks}
    header = next(c for c in chunks if "MAX_TRIES = 3" in c.text)
    assert (
        {"MAX_TRIES", "alpha"} <= set(header.symbols) and "import os" in header.text
    )  # the short header joined alpha; imports stay in the text
    holder = next(c for c in chunks if "LIMIT = 2" in c.text)
    assert {"Tuning", "LIMIT"} <= set(holder.symbols)
    assert by_text  # every chunk has a symbol set, possibly empty


def test_a_long_class_header_keeps_its_name_and_constants():
    members = []
    for i in range(10):
        members += [f"    def m{i}(self):"] + [f"        y = {j}" for j in range(24)]
    text = "\n".join(["class Big:", "    SIZE = 10", ""] + members)
    chunks = chunks_of(text)
    header = next(c for c in chunks if "SIZE = 10" in c.text)
    assert {"Big", "SIZE"} <= set(header.symbols)
    assert [line for c in chunks for line in nonblank(c.text)] == nonblank(text)


# ---------- repo and story on chunks (the data a search filter works on) ----------


def test_jira_chunks_carry_their_own_issue_key_and_no_repo():
    issue = {
        "key": "PAY-7",
        "fields": {
            "summary": "Rounding",
            "description": "Totals round half up. See PAY-9.",
            "comment": {"comments": []},
        },
    }
    chunks = chunk_jira(issue, "raw/jira/pay7.json")
    assert chunks and all(
        c.story_keys == ["PAY-7"] and c.repo == "" for c in chunks
    )  # PAY-9 in the text is not copied


def test_gitlab_chunks_carry_the_repository_in_one_normalised_form():
    mr = {
        "iid": 3,
        "title": "PAY-7 add retry",
        "description": "Adds retry for PAY-7.",
        "source_branch": "PAY-7-retry",
        "changes": [{"new_path": "a.py", "diff": "@@ -1 +1 @@\n-x\n+y\n"}],
    }
    for project in (
        "https://gitlab.example/group/repo",
        "https://gitlab.example/group/repo.git/",
        "group/repo",
    ):
        chunks = chunk_gitlab(
            mr, "merge_request", "raw/gitlab/mr.json", project, TreeSitterSymbols()
        )
        assert chunks and all(c.repo == "group/repo" for c in chunks)
    assert all(
        c.story_keys == [] for c in chunks
    )  # keys in a merge request title or branch are the link resolver's job
    files = chunks_of("def f():\n    return 1\n")
    assert files and all(c.repo == "g/r" and c.story_keys == [] for c in files)


def test_confluence_and_figma_chunks_have_no_repo_and_no_story():
    page = {
        "id": "9",
        "title": "Runbook PAY-7",
        "version": {"number": 1},
        "body": {"storage": {"value": "<p>See PAY-7 and group/repo.</p>"}},
    }
    figma = {
        "pages": [
            {
                "name": "P",
                "children": [
                    {
                        "type": "FRAME",
                        "id": "1:2",
                        "name": "F",
                        "children": [{"type": "TEXT", "characters": "PAY-7"}],
                    }
                ],
            }
        ]
    }
    for chunk in chunk_confluence(page, "raw/c/9.json", Bs4Sections()) + chunk_figma(
        figma, "raw/f/x.json", "FILE"
    ):
        assert chunk.repo == "" and chunk.story_keys == []


def test_a_minified_or_generated_file_gives_no_chunks_and_long_lines_never_make_a_huge_chunk():
    from pipeline.domain.chunking import MAX_CODE_CHARS, MAX_FILE_CHARS

    item = {
        "path": "dist/app.min.js",
        "ref": "main",
        "text": "var a=" + "1," * (MAX_FILE_CHARS // 2) + "1;",
    }
    assert chunk_gitlab_file(item, "raw/f", "g/r", NoSymbols()) == []
    item = {
        "path": "data/table.txt",
        "ref": "main",
        "text": "\n".join("x" * 30_000 for _ in range(5)),
    }  # five very long lines
    chunks = chunk_gitlab_file(item, "raw/f", "g/r", NoSymbols())
    assert chunks and all(len(c.text) <= MAX_CODE_CHARS for c in chunks)
    assert (
        "".join(c.text.replace("\n", "") for c in chunks) == "x" * 150_000
    )  # nothing lost
    assert [c.position for c in chunks] == list(range(len(chunks)))


def test_a_huge_merge_request_hunk_and_description_are_cut_and_a_file_is_parsed_once_for_all_its_hunks():
    from pipeline.domain.chunking import MAX_CODE_CHARS

    parsed = []

    class Counting(NoSymbols):
        def symbols_in_source(self, path, source):
            parsed.append(path)
            return ["whole_file_symbol"]

    hunks = "".join(f"@@ -{i} +{i} @@\n+line {i}\n" for i in range(5))
    huge = "@@ -1 +1 @@\n" + "".join(f"+{'y' * 90}\n" for _ in range(600))
    mr = {
        "iid": 1,
        "title": "t",
        "description": "d" * 9000,
        "files": {"a.py": "def f():\n    pass\n"},
        "changes": [{"new_path": "a.py", "diff": hunks + huge}],
    }
    chunks = chunk_gitlab(mr, "merge_request", "raw/g", "g/r", Counting())
    assert parsed == ["a.py"]  # six hunks, one parse
    assert all(c.symbols == ["whole_file_symbol"] for c in chunks if c.paths)
    assert (
        all(len(c.text) <= MAX_CODE_CHARS for c in chunks if c.paths)
        and len([c for c in chunks if c.paths]) >= 8
    )
    assert [len(c.text) for c in chunks[:3]] == [
        4000,
        4000,
        1000,
    ]  # the description, cut like prose
    assert [c.position for c in chunks] == list(range(len(chunks)))
