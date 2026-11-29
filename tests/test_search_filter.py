"""Search filters (Retrieval row): one repo form, validation that rejects instead of widening, one story-key pattern."""

import pytest
from context_engine.domain.retrieval import normalize_query

from usep.search_filter import (
    MAX_VALUES,
    SearchFilter,
    build_filter,
    extract_story_keys,
    repo_path,
)


def test_repo_path_is_one_form_for_urls_and_bare_paths():
    assert repo_path("https://gitlab.example/group/repo") == "group/repo"
    assert repo_path("https://gitlab.example/group/sub/repo.git/") == "group/sub/repo"
    assert repo_path("  group/repo  ") == "group/repo"
    assert repo_path("/group/repo/") == "group/repo"


def test_build_filter_normalises_dedupes_and_maps_git_to_gitlab():
    flt = build_filter(
        sources=["JIRA", "git", "gitlab", " confluence "],
        repos=["https://h/g/r.git", "g/r"],
        stories=["PAY-1", "PAY-1"],
    )
    assert flt == SearchFilter(
        sources=("jira", "gitlab", "confluence"), repos=("g/r",), stories=("PAY-1",)
    )
    assert flt.as_dict() == {
        "sources": ["jira", "gitlab", "confluence"],
        "repos": ["g/r"],
        "stories": ["PAY-1"],
    }


def test_nothing_given_means_no_restriction():
    assert build_filter().is_empty() and build_filter([], [], []).is_empty()
    assert not build_filter(sources=["jira"]).is_empty()


@pytest.mark.parametrize(
    "kwargs",
    [
        {
            "sources": ["jira", "sharepoint"]
        },  # a typo or unknown system must not silently widen the search
        {"stories": ["pay-1"]},
        {"stories": ["PAY"]},
        {"stories": ["PAY-1; drop table chunk"]},
        {"repos": ["group repo"]},
        {"repos": ["g/r'--"]},
        {"repos": [""]},
        {"sources": ["jira"] * 3 + [f"s{i}" for i in range(MAX_VALUES)]},
        {"stories": [f"PAY-{i}" for i in range(MAX_VALUES + 1)]},
    ],
)
def test_build_filter_rejects_bad_values(kwargs):
    with pytest.raises(ValueError):
        build_filter(**kwargs)


def test_one_story_key_pattern_for_chunks_filters_and_queries():
    assert extract_story_keys("PAY-123 and ABC2-9, but not pay-1 or PAY-") == [
        "ABC2-9",
        "PAY-123",
    ]
    _, scope = normalize_query("which merge request implemented PAY-123?")
    assert scope.story_keys == ["PAY-123"]
