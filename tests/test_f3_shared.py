from scripts.f3_shared_cases import JUDGE, TUNE, right
from twinloop.f3_shared import named, shares


def found(answer, own, **rise):
    return {"answer": answer, "own_s": own, "rise_s": rise}


def test_a_sure_v4_answer_is_never_changed():
    assert named("A", found("B", 5.0, B=5.0, C=4.0)) == ("B",)
    assert named("A", found("NON_LOAD", 5.0, B=5.0)) == ("NON_LOAD",)


def test_unsure_names_every_large_part_and_only_those():
    assert named("A", found("UNSURE", 0.5, B=5.0, C=4.5)) == ("B", "C")
    assert named("A", found("UNSURE", 5.0, B=4.5, C=0.5)) == ("SELF", "B")
    assert named("A", found("UNSURE", 0.0, B=0.0, C=0.0)) == ("UNSURE",)
    assert shares({"A": 1.0, "B": 3.0, "C": -2.0}) == {"A": 0.25, "B": 0.75, "C": 0.0}


def test_right_needs_the_largest_part_and_no_innocent_team():
    parts = {"AIML": 1.0, "CSE": 5.0, "OPS": 4.0}
    assert right(("CSE", "OPS"), 10.0, parts) and right(("CSE",), 10.0, parts)
    assert not right(("OPS",), 10.0, parts)  # misses the largest
    assert not right(("CSE", "SELF"), 10.0, parts)  # the victim caused only 10%
    assert not right(("CSE",), 0.5, parts) and right(("OK",), 0.5, parts)  # nothing was slow


def test_tuning_and_judge_cases_do_not_overlap():
    assert not set(TUNE) & set(JUDGE)
