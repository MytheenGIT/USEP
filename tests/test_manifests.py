"""Dependency manifests (Code parser row): formats, safety, and how the chunker uses them."""

from pipeline.adapters.treesitter import TreeSitterSymbols
from pipeline.domain.chunking import chunk_gitlab_file
from pipeline.domain.manifests import (
    MAX_MANIFEST_CHARS,
    is_lock_file,
    manifest_kind,
    parse_manifest,
)


def deps(path, text):
    manifest = parse_manifest(path, text)
    assert manifest is not None, f"{path} did not parse"
    return [(d.name, d.version, d.scope) for d in manifest.dependencies]


def test_requirements_names_versions_extras_and_skipped_lines():
    text = (
        "# comment\nrequests>=2.31,<3\nfastapi[standard] == 0.115\n-r other.txt\n--index-url https://x\n"
        "flask ; python_version<'3.12'\ngit+https://github.com/a/b.git#egg=b\nuvicorn  # server\n"
    )
    assert deps("requirements.txt", text) == [
        ("requests", ">=2.31,<3", "runtime"),
        ("fastapi", "== 0.115", "runtime"),
        ("flask", "", "runtime"),
        ("uvicorn", "", "runtime"),
    ]
    assert deps("requirements-dev.txt", "pytest\n") == [("pytest", "", "dev")]


def test_pyproject_project_optional_and_poetry_tables():
    text = (
        '[project]\ndependencies = ["httpx>=0.27", "pydantic"]\n[project.optional-dependencies]\ndev = ["pytest>=8"]\n'
        '[tool.poetry.dependencies]\npython = "^3.12"\nrequests = "^2.31"\nfoo = {version = "1.0", extras = ["x"]}\n'
    )
    assert deps("pyproject.toml", text) == [
        ("httpx", ">=0.27", "runtime"),
        ("pydantic", "", "runtime"),
        ("pytest", ">=8", "dev"),
        ("requests", "^2.31", "runtime"),
        ("foo", "1.0", "runtime"),
    ]  # python itself is not a dependency


def test_package_json_all_four_scopes():
    text = (
        '{"name": "x", "dependencies": {"react": "^18"}, "devDependencies": {"jest": "^29"}, '
        '"peerDependencies": {"react-dom": "^18"}, "optionalDependencies": {"fsevents": "^2"}}'
    )
    assert deps("web/package.json", text) == [
        ("react", "^18", "runtime"),
        ("jest", "^29", "dev"),
        ("react-dom", "^18", "peer"),
        ("fsevents", "^2", "optional"),
    ]


def test_go_mod_block_single_and_indirect_requires():
    text = (
        "module example.com/m\n\ngo 1.22\n\nrequire (\n\tgithub.com/a/b v1.2.3\n\tgolang.org/x/net v0.20.0 // indirect\n)\n"
        "require github.com/c/d v0.1.0\n"
    )
    assert deps("go.mod", text) == [
        ("github.com/a/b", "v1.2.3", "runtime"),
        ("golang.org/x/net", "v0.20.0", "indirect"),
        ("github.com/c/d", "v0.1.0", "runtime"),
    ]


def test_pom_with_namespace_scopes_and_dependency_management():
    text = (
        '<project xmlns="http://maven.apache.org/POM/4.0.0"><dependencies><dependency><groupId>org.x</groupId>'
        "<artifactId>core</artifactId><version>1.0</version></dependency><dependency><groupId>junit</groupId>"
        "<artifactId>junit</artifactId><version>4.13</version><scope>test</scope></dependency></dependencies>"
        "<dependencyManagement><dependencies><dependency><groupId>org.y</groupId><artifactId>bom</artifactId>"
        "<version>2</version></dependency></dependencies></dependencyManagement></project>"
    )
    assert deps("pom.xml", text) == [
        ("org.x:core", "1.0", "runtime"),
        ("junit:junit", "4.13", "test"),
        ("org.y:bom", "2", "managed"),
    ]


def test_csproj_package_references_as_attribute_or_child():
    text = (
        '<Project Sdk="Microsoft.NET.Sdk"><ItemGroup><PackageReference Include="Newtonsoft.Json" Version="13.0.3" />'
        '<PackageReference Include="Serilog"><Version>3.1.1</Version></PackageReference></ItemGroup></Project>'
    )
    assert deps("src/App.csproj", text) == [
        ("Newtonsoft.Json", "13.0.3", "runtime"),
        ("Serilog", "3.1.1", "runtime"),
    ]


def test_gradle_groovy_and_kotlin_scripts():
    groovy = "dependencies {\n  implementation 'org.slf4j:slf4j-api:2.0.9'\n  testImplementation(\"junit:junit:4.13\")\n}\n"
    assert deps("build.gradle", groovy) == [
        ("org.slf4j:slf4j-api", "2.0.9", "runtime"),
        ("junit:junit", "4.13", "dev"),
    ]
    assert manifest_kind("build.gradle.kts") == "gradle"  # not the Kotlin grammar
    assert deps(
        "build.gradle.kts",
        'dependencies { implementation("io.ktor:ktor-server:2.3.0") }',
    ) == [("io.ktor:ktor-server", "2.3.0", "runtime")]


def test_malformed_oversized_and_unrecognised_files_give_none_and_never_raise():
    assert parse_manifest("package.json", "{not json") is None
    assert parse_manifest("package.json", '["a list"]') is None
    assert parse_manifest("pyproject.toml", "[project\nbroken") is None
    assert (
        parse_manifest("pyproject.toml", '[project]\ndependencies = "not a list"')
        is None
    )
    assert parse_manifest("pom.xml", "<project><dependencies>") is None
    assert (
        parse_manifest(
            "package.json", '{"dependencies": {}}' + " " * MAX_MANIFEST_CHARS
        )
        is None
    )
    assert parse_manifest("README.md", "# hi") is None


def test_xml_with_doctype_or_entities_is_refused():
    bomb = '<!DOCTYPE p [<!ENTITY a "aaaa"><!ENTITY b "&a;&a;&a;&a;">]><project><dependencies>&b;</dependencies></project>'
    assert parse_manifest("pom.xml", bomb) is None
    assert parse_manifest("App.csproj", "<!DOCTYPE x><Project/>") is None


def test_lock_files_are_recognised_by_name():
    assert (
        is_lock_file("web/package-lock.json")
        and is_lock_file("poetry.lock")
        and is_lock_file("go.sum")
    )
    assert not is_lock_file("package.json")


# ---------- how the chunker uses them ----------


def chunks_of(path, text):
    item = {
        "web_url": "https://gitlab.example/g/r",
        "path": path,
        "ref": "main",
        "text": text,
    }
    return chunk_gitlab_file(item, "raw/gitlab/f.json", "g/r", TreeSitterSymbols())


def test_a_manifest_chunk_keeps_the_file_text_and_carries_the_package_names_as_symbols():
    chunks = chunks_of("requirements.txt", "requests>=2.31\nfastapi\n")
    assert len(chunks) == 1
    assert (
        chunks[0].symbols == ["fastapi", "requests"]
        and "requests>=2.31" in chunks[0].text
    )  # names are searchable text too
    assert "dependency manifest pypi" in chunks[0].context and chunks[0].paths == [
        "requirements.txt"
    ]


def test_a_gradle_kotlin_script_is_a_manifest_not_kotlin_code():
    chunks = chunks_of(
        "build.gradle.kts",
        'plugins { }\nfun helper() {}\ndependencies { implementation("io.ktor:ktor-server:2.3.0") }\n',
    )
    assert chunks[0].symbols == [
        "io.ktor:ktor-server"
    ]  # no Kotlin definitions such as helper
    assert "dependency manifest gradle" in chunks[0].context


def test_lock_files_give_no_chunks():
    assert (
        chunks_of("web/package-lock.json", '{"dependencies": {"a": {"version": "1"}}}')
        == []
    )


def test_a_malformed_manifest_falls_back_to_plain_text_chunks():
    chunks = chunks_of("package.json", '{"dependencies": {"react": ')
    assert (
        len(chunks) == 1
        and chunks[0].symbols == []
        and chunks[0].context == "package.json @ main (lines 1-1)"
    )


def test_a_long_manifest_windows_carry_only_the_names_inside_each_window():
    text = "\n".join(f"package{i}==1.0" for i in range(300)) + "\n"
    chunks = chunks_of("requirements.txt", text)
    assert len(chunks) == 2
    assert "package0" in chunks[0].symbols and "package299" not in chunks[0].symbols
    assert "package299" in chunks[1].symbols and "package0" not in chunks[1].symbols


def test_maven_chunks_carry_group_artifact_symbols_found_through_the_artifact_id():
    pom = (
        '<project xmlns="http://maven.apache.org/POM/4.0.0"><dependencies><dependency><groupId>org.x</groupId>'
        "<artifactId>core</artifactId><version>1.0</version></dependency><dependency><groupId>org.y</groupId>"
        "<artifactId>core-utils</artifactId></dependency></dependencies></project>"
    )
    chunks = chunks_of("pom.xml", pom)
    assert chunks[0].symbols == [
        "org.x:core",
        "org.y:core-utils",
    ]  # group:artifact never appears literally in a pom
    assert "dependency manifest maven" in chunks[0].context


def test_a_window_names_a_package_only_when_the_whole_name_is_in_it():
    lines = (
        ["package200==1"]
        + [f"filler{i}==1" for i in range(199)]
        + ["package2==1"]
        + [f"other{i}==1" for i in range(50)]
    )
    chunks = chunks_of("requirements.txt", "\n".join(lines) + "\n")
    assert len(chunks) == 2
    assert (
        "package200" in chunks[0].symbols and "package2" not in chunks[0].symbols
    )  # no match inside package200
    assert "package2" in chunks[1].symbols


def test_a_url_requirement_names_no_package_but_a_direct_reference_does():
    text = "git+ssh://git@host/repo.git\nhttps://example.org/y.whl\nrequests\npkg @ https://example.org/pkg.whl\n"
    assert deps("requirements.txt", text) == [
        ("requests", "", "runtime"),
        ("pkg", "", "runtime"),
    ]


def test_go_mod_ignores_exclude_replace_and_retract_entries():
    text = (
        "module m\nrequire a.b/c v1.0.0\nexclude (\n\tx.y/z v0.3.0\n)\nexclude p.q/r v1.0.0\n"
        "replace s.t/u v1.0.0 => ./u\nretract v1.0.1\nrequire (\n\td.e/f v2.0.0 // indirect\n)\n"
    )
    assert deps("go.mod", text) == [
        ("a.b/c", "v1.0.0", "runtime"),
        ("d.e/f", "v2.0.0", "indirect"),
    ]
