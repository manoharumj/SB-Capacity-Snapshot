"""The eval scorers themselves. A scorer bug silently moves every score."""
from evals.chat_cases import Case, Check
from evals.scoring import numbers_in, score_case


def test_numbers_in_reads_commas_percent_and_k():
    assert numbers_in("ABE-1 is 91.4% full, 1,234 PE and 79.6k cu ft; 12 months") == [91.4, 1234.0, 79600.0, 12.0]


def test_site_code_digits_are_not_numbers():
    assert numbers_in("MDW-11 and ONT-6") == []


def test_mentions_matches_whole_codes_only():
    c = Case("x", "t", "q", [Check("mentions", ["ONT-1"])])
    assert not score_case(c, {"answer": "ONT-12 and ONT-10 are full"})["passed"]
    assert score_case(c, {"answer": "ONT-1, then ONT-12"})["passed"]


def test_min_recall():
    c = Case("x", "t", "q", [Check("mentions", ["A-1", "B-2", "C-3", "D-4"], min_recall=0.75)])
    assert score_case(c, {"answer": "A-1 B-2 C-3"})["passed"]
    assert not score_case(c, {"answer": "A-1 B-2"})["passed"]


def test_number_tolerance():
    c = Case("x", "t", "q", [Check("number", 30141.1, rel=0.02)])
    assert score_case(c, {"answer": "about 30.1k PE"})["passed"]
    assert not score_case(c, {"answer": "about 25,000 PE"})["passed"]


def test_invented_site_fails_the_case_even_if_numbers_match():
    c = Case("x", "t", "q", [Check("number", 91.4, tol=0.15)])
    assert not score_case(c, {"answer": "91.4%", "invented_site_codes": ["QQQ-7"]})["passed"]


def test_not_found_requires_saying_so():
    c = Case("x", "trap", "How full is XYZ-9?", [Check("not_found")])
    assert score_case(c, {"answer": "There's no site called XYZ-9 in the data."})["passed"]
    assert score_case(c, {"answer": "There's no Antarctica region in the capacity data."})["passed"]
    assert not score_case(c, {"answer": "XYZ-9 is at 72%."})["passed"]


def test_tool_used_is_waived_for_legacy():
    c = Case("x", "t", "q", [Check("tool_used", "get_site")])
    assert score_case(c, {"answer": "", "engine": "legacy"})["passed"]
    assert not score_case(c, {"answer": "", "engine": "agent", "tool_calls": []})["passed"]
