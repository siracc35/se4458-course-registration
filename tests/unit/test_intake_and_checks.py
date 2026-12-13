"""validate_request and the read-only checks."""
import json

import boto3
import pytest

from common.errors import TransientServiceError
from conftest import SEMESTER, invoke

REQUEST = {"registrationId": "REG-1", "studentId": "STU-101", "semester": SEMESTER,
           "courses": [{"courseId": "SE4458", "sectionId": "01"}]}


def upload(body, key="incoming/request.json"):
    body = body if isinstance(body, (str, bytes)) else json.dumps(body)
    result = boto3.client("s3").put_object(Bucket="incoming-bucket", Key=key, Body=body)
    return {"detail": {"bucket": {"name": "incoming-bucket"},
                       "object": {"key": key, "etag": result["ETag"].strip('"')}}}


def validate(body, execution="arn:exec:1", **upload_arguments):
    return invoke("validate_request",
                  {"event": upload(body, **upload_arguments), "executionArn": execution})


STATE_KEYS = {"outcome", "registrationId", "studentId", "semester", "courses",
              "rejectionReasons", "simulate", "executionArn"}


def test_valid_request_is_claimed(db):
    state = validate(REQUEST)

    assert set(state) == STATE_KEYS
    assert state["outcome"] == "VALID"
    assert state["courses"] == [{"courseId": "SE4458", "sectionId": "01", "order": 0}]
    record = db.get("REGISTRATIONS_TABLE", registrationId="REG-1")
    assert record["status"] == "PROCESSING"
    assert record["executionArn"] == "arn:exec:1"
    assert record["requestHash"] and record["receivedAt"]


def test_a_file_with_a_byte_order_mark_is_accepted(db):
    assert validate(b"\xef\xbb\xbf" + json.dumps(REQUEST).encode())["outcome"] == "VALID"


def test_retry_of_the_same_execution_is_not_a_duplicate(db):
    validate(REQUEST)
    assert validate(REQUEST)["outcome"] == "VALID"


@pytest.mark.parametrize("status", ["PROCESSING", "APPROVED", "REJECTED"])
def test_duplicate_leaves_the_original_untouched(db, status):
    db.registration(status=status, receivedAt="then")

    state = validate(REQUEST, execution="arn:exec:2")
    validate(REQUEST, execution="arn:exec:2")  # retried task: counted once

    assert state["outcome"] == "DUPLICATE" and set(state) == STATE_KEYS
    record = db.get("REGISTRATIONS_TABLE", registrationId="REG-1")
    assert (record["status"], record["executionArn"], record["receivedAt"]) == (
        status, "arn:exec:1", "then")
    assert record["duplicateAttempts"] == 1

    validate(REQUEST, execution="arn:exec:3")
    assert db.get("REGISTRATIONS_TABLE",
                  registrationId="REG-1")["duplicateAttempts"] == 2


def test_failed_registration_can_be_resubmitted(db):
    db.registration(status="FAILED", failure={"error": "x"}, notificationStatus="SENT")

    assert validate(REQUEST, execution="arn:exec:2")["outcome"] == "VALID"
    record = db.get("REGISTRATIONS_TABLE", registrationId="REG-1")
    assert record["status"] == "PROCESSING" and record["executionArn"] == "arn:exec:2"
    assert "failure" not in record and "notificationStatus" not in record


def test_malformed_file_gets_a_stable_invalid_id(db):
    state = validate("{not json")

    assert state["outcome"] == "INVALID"
    assert state["registrationId"].startswith("INVALID-")
    assert state["studentId"] == "" and state["semester"] == SEMESTER
    assert state["courses"] == []
    assert state["rejectionReasons"][0]["code"] == "INVALID_REQUEST"
    again = validate("{not json", execution="arn:exec:2")
    assert again["registrationId"] == state["registrationId"]
    assert again["outcome"] == "DUPLICATE"


def test_invalid_fields_are_recorded_under_the_given_id(db):
    state = validate({**REQUEST, "studentId": 5, "semester": None, "simulate": "no"})

    assert state["outcome"] == "INVALID" and state["registrationId"] == "REG-1"
    assert (state["studentId"], state["semester"], state["simulate"]) == ("", SEMESTER, {})


def test_simulate_is_dropped_when_fault_injection_is_off(db, monkeypatch):
    monkeypatch.setenv("ENABLE_FAULT_INJECTION", "false")
    state = validate({**REQUEST, "simulate": {"transientFailure": "CheckTuition"}})
    assert state["simulate"] == {}


def context(**changes):
    return {"context": {**REQUEST, "simulate": {}, **changes}, "retryCount": 0}


def test_eligibility_and_tuition(db):
    db.student(status="SUSPENDED", balance=100)

    eligibility = invoke("check_eligibility", context())
    tuition = invoke("check_tuition", context())

    assert eligibility["passed"] is False
    assert [r["code"] for r in eligibility["reasons"]] == ["STUDENT_NOT_ELIGIBLE"]
    assert [r["code"] for r in tuition["reasons"]] == ["OUTSTANDING_TUITION"]


def test_good_student_passes_both_checks(db):
    db.student()
    assert invoke("check_eligibility", context()) == {"passed": True, "reasons": []}
    assert invoke("check_tuition", context()) == {"passed": True, "reasons": []}


def test_injected_fault_reaches_the_handler(db):
    db.student()
    event = context(simulate={"transientFailure": "CheckTuition"})
    with pytest.raises(TransientServiceError):
        invoke("check_tuition", event)
    assert invoke("check_tuition", {**event, "retryCount": 2})["passed"]


def course_event(course_id, order=0, section_id="01"):
    return {"course": {"courseId": course_id, "sectionId": section_id, "order": order},
            "studentId": "STU-101", "semester": SEMESTER, "registrationId": "REG-1",
            "simulate": {}, "retryCount": 0}


def test_check_course(catalogue):
    result = invoke("check_course", course_event("SE4458"))

    assert result == {
        "courseId": "SE4458", "sectionId": "01", "order": 0, "eligible": True,
        "reasonCode": None, "reason": None, "credits": 6,
        "schedule": [{"day": "MON", "start": "09:00", "end": "11:50"}]}
    missing = invoke("check_course", course_event("SE4458", section_id="09"))
    assert missing["reasonCode"] == "SECTION_NOT_FOUND" and missing["schedule"] == []


def test_check_course_uses_history_and_enrolments(catalogue):
    catalogue.passed("STU-101", "SE4458")
    catalogue.passed("STU-101", "SE2226", status="FAILED")
    catalogue.put("ENROLLMENTS_TABLE", {
        "studentId": "STU-101", "enrollmentKey": f"{SEMESTER}#ENG3001",
        "courseId": "ENG3001", "sectionId": "01"})

    assert [invoke("check_course", course_event(c))["reasonCode"]
            for c in ("SE4458", "SE3355", "ENG3001")] == [
        "ALREADY_COMPLETED", "PREREQUISITE_NOT_MET", "ALREADY_ENROLLED"]


def test_evaluate_plan_reads_load_and_credit_limit(catalogue):
    catalogue.student(max_credits=12)
    catalogue.put("LOADS_TABLE", {"studentId": "STU-101", "semester": SEMESTER,
                                  "registeredCredits": 6, "version": 1})
    checks = [invoke("check_course", course_event(course_id, order))
              for order, course_id in enumerate(["SE4458", "SE3355", "ENG3001"])]

    plan = invoke("evaluate_plan", {"context": {**REQUEST, "courseChecks": checks}})

    assert [c["courseId"] for c in plan["planned"]] == ["SE4458"]
    assert [c["reasonCode"] for c in plan["rejected"]] == ["CREDIT_LIMIT_EXCEEDED"] * 2


def test_only_known_simulate_settings_enter_the_workflow_state(db):
    simulate = {"transientFailure": "CheckTuition", "failOnCourse": 7, "junk": 1e400}
    state = validate({**REQUEST, "simulate": simulate})
    assert state["simulate"] == {"transientFailure": "CheckTuition"}
