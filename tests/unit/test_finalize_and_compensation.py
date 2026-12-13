"""finalize_registration, notify_student and handle_failure."""
import pytest

from common.errors import PermanentServiceError
from conftest import SEMESTER, invoke, load_function


def course(course_id, order, section="01"):
    return {"courseId": course_id, "sectionId": section, "order": order}


def state(courses=(), **changes):
    return {"outcome": "VALID", "registrationId": "REG-1", "studentId": "STU-101",
            "semester": SEMESTER, "courses": list(courses), "rejectionReasons": [],
            "simulate": {}, "executionArn": "arn:exec:1", **changes}


def enrol(course_id, order=0, registration="REG-1"):
    return invoke("enroll_course", {
        "course": course(course_id, order), "studentId": "STU-101", "semester": SEMESTER,
        "registrationId": registration, "simulate": {}})


def finalize(context):
    return invoke("finalize_registration", {"context": context, "retryCount": 0})


def fail(context, error="PermanentServiceError"):
    return invoke("handle_failure",
                  {"context": {**context, "error": {"Error": error, "Cause": "boom"}}})


def record(db):
    return db.get("REGISTRATIONS_TABLE", registrationId="REG-1")


def item_states(db):
    return {i["sectionKey"]: (i["status"], i["reasonCode"]) for i in db.all("ITEMS_TABLE")}


def test_partial_approval(catalogue):
    catalogue.registration()
    courses = [course("SE4458", 0), course("SE3355", 1), course("SE4458", 2)]
    rejected = [{**courses[2], "reasonCode": "DUPLICATE_COURSE_IN_REQUEST",
                 "reason": "twice", "eligible": False}]
    enrolments = [enrol("SE4458", 0), enrol("SE3355", 1)]

    result = finalize(state(courses, plan={"planned": [], "rejected": rejected},
                            enrollments=enrolments,
                            checks=[{"passed": True, "reasons": []}] * 2))

    assert result["status"] == "PARTIALLY_APPROVED"
    assert [i["status"] for i in result["items"]] == ["APPROVED", "APPROVED", "REJECTED"]
    assert item_states(catalogue) == {
        "SE4458#01": ("APPROVED", None), "SE3355#01": ("APPROVED", None),
        "SE4458#01#3": ("REJECTED", "DUPLICATE_COURSE_IN_REQUEST")}
    assert record(catalogue)["status"] == "PARTIALLY_APPROVED"
    assert record(catalogue)["rejectedCourseCodes"] == ["DUPLICATE_COURSE_IN_REQUEST"]
    assert record(catalogue)["processedAt"]


def test_request_level_rejection_marks_every_course(db):
    db.registration()
    not_found = {"code": "STUDENT_NOT_FOUND", "message": "Student does not exist"}
    checks = [{"passed": False, "reasons": [not_found]}] * 2

    result = finalize(state([course("SE4458", 0), course("SE3355", 1)], checks=checks))

    assert result["status"] == "REJECTED"
    assert result["rejectionReasons"] == [not_found]
    assert set(item_states(db).values()) == {("REJECTED", "STUDENT_NOT_FOUND")}


def test_finalize_replaces_items_of_an_earlier_attempt(db):
    db.registration()
    db.put("ITEMS_TABLE", {"registrationId": "REG-1", "sectionKey": "OLD#01",
                           "status": "REJECTED", "reasonCode": "ROLLED_BACK"})
    invalid = {"code": "INVALID_REQUEST", "message": "bad"}

    finalize(state([course("SE4458", 0)], outcome="INVALID", rejectionReasons=[invalid]))

    assert list(item_states(db)) == ["SE4458#01"]


def test_finalize_refuses_a_registration_of_another_execution(db):
    db.registration(execution="arn:exec:other")
    with pytest.raises(PermanentServiceError):
        finalize(state())
    assert record(db)["status"] == "PROCESSING"


def test_compensation_releases_everything_and_can_run_twice(catalogue):
    catalogue.registration()
    enrol("ENG3001", registration="REG-OTHER")  # belongs to an earlier registration
    enrol("SE4458")
    enrol("SE3355")

    first = fail(state())
    second = fail(state())

    assert first["status"] == second["status"] == "FAILED"
    assert sorted(first["released"]) == ["SE3355#01", "SE4458#01"]
    assert second["released"] == []
    assert catalogue.seats("SE4458") == catalogue.seats("SE3355") == 0
    assert catalogue.seats("ENG3001") == 1
    assert catalogue.load()["registeredCredits"] == 3
    assert [e["courseId"] for e in catalogue.all("ENROLLMENTS_TABLE")] == ["ENG3001"]
    assert record(catalogue)["status"] == "FAILED"
    assert record(catalogue)["failure"] == {"error": "PermanentServiceError",
                                            "cause": "boom"}


def test_compensation_after_finalize_marks_items_rolled_back(catalogue):
    catalogue.registration()
    context = state([course("SE4458", 0)], enrollments=[enrol("SE4458")])
    finalize(context)

    fail(context)

    assert item_states(catalogue) == {"SE4458#01": ("REJECTED", "ROLLED_BACK")}
    assert catalogue.seats("SE4458") == 0


def test_releasing_the_same_enrolment_twice_returns_one_seat(catalogue):
    catalogue.registration()
    enrol("SE4458")
    enrolment = catalogue.all("ENROLLMENTS_TABLE")[0]
    module = load_function("handle_failure")

    module.release(enrolment)
    module.release(enrolment)  # stale copy, as in two overlapping runs

    assert catalogue.seats("SE4458") == 0
    assert catalogue.load()["registeredCredits"] == 0


def test_resubmission_after_failure_can_enrol_again(catalogue):
    catalogue.registration()
    enrol("SE4458")
    fail(state())

    assert enrol("SE4458")["status"] == "APPROVED"
    assert catalogue.seats("SE4458") == 1
    assert catalogue.load()["registeredCredits"] == 6


@pytest.mark.parametrize("context", [
    state(executionArn="arn:exec:duplicate"),
    {"detail": {}},  # ValidateRequest failed: the context is still the raw event
    state(registrationId="REG-UNKNOWN"),
])
def test_compensation_never_touches_someone_elses_registration(catalogue, context):
    catalogue.registration(status="APPROVED")
    enrol("SE4458")

    assert fail(context)["status"] == "SKIPPED"
    assert catalogue.seats("SE4458") == 1
    assert record(catalogue)["status"] == "APPROVED"


def result_state(**changes):
    result = {"registrationId": "REG-1", "studentId": "STU-101", "semester": SEMESTER,
              "status": "APPROVED", "rejectionReasons": [],
              "items": [{"courseId": "SE4458", "sectionId": "01", "status": "APPROVED",
                         "reasonCode": None, "reason": None}]}
    return {"context": state(result=result, **changes), "retryCount": 0}


def test_notification_is_sent_once(db, monkeypatch):
    db.registration(status="APPROVED")
    published = []
    module = load_function("notify_student")

    class Sns:
        def publish(self, **arguments):
            published.append(arguments)

    monkeypatch.setattr(module, "sns", Sns)

    assert invoke("notify_student", result_state())["notificationStatus"] == "SENT"
    invoke("notify_student", result_state())

    assert len(published) == 1 and "SE4458" in published[0]["Message"]
    assert record(db)["notificationStatus"] == "SENT"
    assert record(db)["status"] == "APPROVED"


def test_notification_publishes_to_sns(db):
    db.registration(status="APPROVED")
    invoke("notify_student", result_state())
    assert record(db)["notificationStatus"] == "SENT"


def test_notification_failure_changes_nothing(db):
    db.registration(status="APPROVED")
    with pytest.raises(PermanentServiceError):
        invoke("notify_student",
               result_state(simulate={"permanentFailure": "NotifyStudent"}))
    assert record(db)["status"] == "APPROVED"
    assert "notificationStatus" not in record(db)


def test_failed_registration_keeps_status_and_reason_of_every_course(catalogue):
    catalogue.registration()
    courses = [course("SE4458", 0), course("SE3355", 1), course("ENG3001", 2)]
    rejected = [{**courses[2], "eligible": False, "reasonCode": "TIMETABLE_CONFLICT",
                 "reason": "clash"}]
    enrol("SE4458", 0)  # SE3355 is never reserved: the Map failed there
    context = state(courses, plan={"planned": courses[:2], "rejected": rejected})
    expected = {"SE4458#01": ("REJECTED", "ROLLED_BACK"),
                "SE3355#01": ("REJECTED", "TECHNICAL_FAILURE"),
                "ENG3001#01": ("REJECTED", "TIMETABLE_CONFLICT")}

    fail(context)
    assert item_states(catalogue) == expected
    fail(context)  # a retry must not forget that SE4458 had been reserved
    assert item_states(catalogue) == expected
    assert all(item["reason"] for item in catalogue.all("ITEMS_TABLE"))


def test_failure_before_any_check_still_records_the_courses(db):
    db.registration()

    fail(state([course("SE4458", 0)]))

    assert item_states(db) == {"SE4458#01": ("REJECTED", "TECHNICAL_FAILURE")}


def test_rolled_back_rows_of_an_earlier_execution_are_not_reused(db):
    db.registration()
    db.put("ITEMS_TABLE", {"registrationId": "REG-1", "sectionKey": "SE4458#01",
                           "status": "REJECTED", "reasonCode": "ROLLED_BACK",
                           "executionArn": "arn:exec:earlier"})

    fail(state([course("SE4458", 0)]))

    assert item_states(db) == {"SE4458#01": ("REJECTED", "TECHNICAL_FAILURE")}
