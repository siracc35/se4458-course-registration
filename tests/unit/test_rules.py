import pytest

from common import rules

VALID = {"registrationId": "REG-1001", "studentId": "STU-101", "semester": "2026-FALL",
         "courses": [{"courseId": "SE4458", "sectionId": "01"}]}


def slot(day, start, end):
    return [{"day": day, "start": start, "end": end}]


def check(course_id, order, credits=6, day="MON", start="09:00", end="11:50",
          eligible=True, code=None):
    return {"courseId": course_id, "sectionId": "01", "order": order, "credits": credits,
            "schedule": slot(day, start, end), "eligible": eligible,
            "reasonCode": code, "reason": code}


def codes(entries):
    return [(entry["courseId"], entry["reasonCode"]) for entry in entries]


def test_valid_request_has_no_errors():
    assert rules.validate_request(VALID) == []


@pytest.mark.parametrize("change", [
    {"registrationId": None}, {"registrationId": "1001"}, {"registrationId": "REG-1\n"},
    {"registrationId": "REG-" + "x" * 80},
    {"studentId": "STU-A"}, {"studentId": 101},
    {"semester": ""}, {"semester": None},
    {"courses": []}, {"courses": "SE4458"},
    {"courses": [{"courseId": "SE4458", "sectionId": "01"}] * 9},
    {"courses": [{"courseId": "SE4458"}]},
    {"courses": [{"courseId": "SE#1", "sectionId": "01"}]},
    {"courses": ["SE4458"]},
])
def test_invalid_requests_are_reported(change):
    errors = rules.validate_request({**VALID, **change})
    assert errors and {e["code"] for e in errors} == {rules.INVALID_REQUEST}


def test_request_must_be_an_object():
    assert rules.validate_request([1])[0]["code"] == rules.INVALID_REQUEST


def test_parse_courses_keeps_file_order():
    courses = rules.parse_courses({"courses": [
        {"courseId": "A", "sectionId": "1"}, "junk", {"courseId": "B", "sectionId": "2"}]})
    assert [(c["courseId"], c["order"]) for c in courses] == [("A", 0), ("B", 2)]


@pytest.mark.parametrize("student, semester, expected", [
    ({"status": "ACTIVE"}, "2026-FALL", []),
    (None, "2026-FALL", [rules.STUDENT_NOT_FOUND]),
    ({"status": "SUSPENDED"}, "2026-FALL", [rules.STUDENT_NOT_ELIGIBLE]),
    ({"status": "GRADUATED"}, "2025-FALL",
     [rules.STUDENT_NOT_ELIGIBLE, rules.INVALID_SEMESTER]),
])
def test_eligibility(student, semester, expected):
    reasons = rules.eligibility_reasons(student, semester, "2026-FALL")
    assert [r["code"] for r in reasons] == expected


@pytest.mark.parametrize("balance, owes", [(0, False), (-50, False), (1, True)])
def test_tuition(balance, owes):
    assert bool(rules.tuition_reasons({"tuitionBalance": balance})) is owes


@pytest.mark.parametrize("second, overlaps", [
    (slot("MON", "10:00", "12:00"), True),
    (slot("MON", "09:00", "11:50"), True),
    (slot("MON", "08:00", "13:00"), True),
    (slot("MON", "11:50", "13:00"), False),  # back to back
    (slot("MON", "08:00", "09:00"), False),
    (slot("TUE", "09:00", "11:50"), False),
    ([], False),
])
def test_schedule_overlap(second, overlaps):
    first = slot("MON", "09:00", "11:50")
    assert rules.schedules_overlap(first, second) is overlaps
    assert rules.schedules_overlap(second, first) is overlaps


COURSE = {"courseId": "SE4458", "prerequisites": ["SE2226"]}
SECTION = {"capacity": 2, "enrolledCount": 1}
PASSED = {"SE2226": {"status": "PASSED"}}


@pytest.mark.parametrize("section, course, history, enrolment, expected", [
    (SECTION, COURSE, PASSED, None, None),
    (None, COURSE, PASSED, None, rules.SECTION_NOT_FOUND),
    (SECTION, None, PASSED, None, rules.SECTION_NOT_FOUND),
    (SECTION, COURSE, {**PASSED, "SE4458": {"status": "PASSED"}}, None,
     rules.ALREADY_COMPLETED),
    (SECTION, COURSE, {**PASSED, "SE4458": {"status": "FAILED"}}, None, None),
    (SECTION, COURSE, {**PASSED, "SE4458": {"status": "WITHDRAWN"}}, None, None),
    (SECTION, COURSE, PASSED, {"courseId": "SE4458"}, rules.ALREADY_ENROLLED),
    (SECTION, COURSE, {}, None, rules.PREREQUISITE_NOT_MET),
    (SECTION, COURSE, {"SE2226": {"status": "FAILED"}}, None, rules.PREREQUISITE_NOT_MET),
    ({"capacity": 2, "enrolledCount": 2}, COURSE, PASSED, None, rules.SECTION_FULL),
])
def test_course_rejection(section, course, history, enrolment, expected):
    problem = rules.course_rejection(section, course, history, enrolment)
    assert (problem and problem["code"]) == expected


def test_plan_rejects_the_later_of_two_clashing_courses():
    plan = rules.build_plan([check("B", 1), check("A", 0)], [], 0, 30)
    assert [c["courseId"] for c in plan["planned"]] == ["A"]
    assert codes(plan["rejected"]) == [("B", rules.TIMETABLE_CONFLICT)]


def test_plan_checks_existing_enrolments():
    enrolled = [{"courseId": "X", "schedule": slot("MON", "10:00", "11:00")}]
    plan = rules.build_plan([check("A", 0)], enrolled, 6, 30)
    assert codes(plan["rejected"]) == [("A", rules.TIMETABLE_CONFLICT)]


def test_credit_limit_is_greedy_in_priority_order():
    checks = [check("A", 0, day="MON"), check("B", 1, day="TUE"),
              check("C", 2, credits=3, day="WED")]
    plan = rules.build_plan(checks, [], 0, 9)
    assert [c["courseId"] for c in plan["planned"]] == ["A", "C"]
    assert codes(plan["rejected"]) == [("B", rules.CREDIT_LIMIT_EXCEEDED)]


def test_credit_limit_counts_already_registered_credits_and_allows_the_exact_limit():
    assert rules.build_plan([check("A", 0)], [], 24, 30)["rejected"] == []
    assert codes(rules.build_plan([check("A", 0)], [], 25, 30)["rejected"]) == [
        ("A", rules.CREDIT_LIMIT_EXCEEDED)]


def test_repeated_course_is_rejected_even_if_the_first_entry_failed():
    checks = [check("A", 0, eligible=False, code=rules.SECTION_FULL),
              check("A", 1, day="TUE")]
    plan = rules.build_plan(checks, [], 0, 30)
    assert codes(plan["rejected"]) == [("A", rules.SECTION_FULL),
                                       ("A", rules.DUPLICATE_COURSE_IN_REQUEST)]


def test_rejected_courses_do_not_block_time_or_credits():
    checks = [check("A", 0, eligible=False, code=rules.SECTION_FULL), check("B", 1)]
    plan = rules.build_plan(checks, [], 0, 6)
    assert [c["courseId"] for c in plan["planned"]] == ["B"]


def test_registered_credits_prefers_the_load_record():
    assert rules.registered_credits({"registeredCredits": 9}, [{"credits": 6}]) == 9
    assert rules.registered_credits(None, [{"credits": 6}, {"credits": 3}]) == 9


@pytest.mark.parametrize("statuses, expected", [
    (["APPROVED", "APPROVED"], rules.APPROVED),
    (["APPROVED", "REJECTED"], rules.PARTIALLY_APPROVED),
    (["REJECTED"], rules.REJECTED),
    ([], rules.REJECTED),
])
def test_overall_status(statuses, expected):
    assert rules.overall_status([{"status": s} for s in statuses]) == expected
