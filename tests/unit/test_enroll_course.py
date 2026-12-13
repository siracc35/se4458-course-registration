"""The atomic reservation: consistency, idempotency and concurrency."""
import pytest
from botocore.exceptions import ClientError

from common import aws
from common.errors import PermanentServiceError, TransientServiceError
from conftest import SEMESTER, invoke, load_function


def event(course_id="SE4458", registration="REG-1", student="STU-101", section="01",
          **extra):
    return {"course": {"courseId": course_id, "sectionId": section, "order": 0},
            "studentId": student, "semester": SEMESTER, "registrationId": registration,
            "simulate": {}, "retryCount": 0, **extra}


def enrol(*args, **kwargs):
    return invoke("enroll_course", event(*args, **kwargs))


def before_next_transaction(monkeypatch, action):
    """Run another writer between our read and our write: a deterministic race."""
    real = aws.transact_write
    pending = [action]

    def racing(operations):
        if pending:
            pending.pop()()
        real(operations)

    monkeypatch.setattr(aws, "transact_write", racing)


def test_success_updates_seat_load_and_enrolment(catalogue):
    result = enrol()

    assert result == {"courseId": "SE4458", "sectionId": "01", "order": 0,
                      "status": "APPROVED", "reasonCode": None, "reason": None}
    assert catalogue.seats("SE4458") == 1
    assert catalogue.load()["registeredCredits"] == 6
    assert catalogue.load()["version"] == 1
    enrolment = catalogue.get("ENROLLMENTS_TABLE", studentId="STU-101",
                              enrollmentKey=f"{SEMESTER}#SE4458")
    assert enrolment["registrationId"] == "REG-1"
    assert enrolment["sectionKey"] == "SE4458#01" and enrolment["schedule"]

    enrol("SE3355")
    assert catalogue.load()["registeredCredits"] == 12
    assert catalogue.load()["version"] == 2


def test_retry_after_commit_is_idempotent(catalogue):
    enrol()
    assert enrol()["status"] == "APPROVED"
    assert catalogue.seats("SE4458") == 1
    assert catalogue.load()["registeredCredits"] == 6


def test_retry_after_commit_of_the_last_seat_is_still_approved(catalogue):
    catalogue.section("SE4458", capacity=1)
    enrol()
    assert enrol()["status"] == "APPROVED"
    assert catalogue.seats("SE4458") == 1


def test_another_registration_for_the_same_course_is_rejected(catalogue):
    enrol()
    assert enrol(registration="REG-2")["reasonCode"] == "ALREADY_ENROLLED"
    assert catalogue.seats("SE4458") == 1


def test_full_section_takes_nothing(catalogue):
    catalogue.section("SE4458", capacity=2, enrolled=2)

    assert enrol()["reasonCode"] == "SECTION_FULL"
    assert catalogue.seats("SE4458") == 2
    assert catalogue.load() is None
    assert catalogue.all("ENROLLMENTS_TABLE") == []


def test_two_students_race_for_the_last_seat(catalogue, monkeypatch):
    catalogue.section("SE4458", capacity=1)
    catalogue.student("STU-102")
    before_next_transaction(
        monkeypatch, lambda: enrol(registration="REG-2", student="STU-102"))

    assert enrol()["reasonCode"] == "SECTION_FULL"
    assert catalogue.seats("SE4458") == 1
    assert [e["studentId"] for e in catalogue.all("ENROLLMENTS_TABLE")] == ["STU-102"]
    assert catalogue.load("STU-101") is None


@pytest.mark.parametrize("already_has_load", [False, True])
def test_two_requests_of_one_student_cannot_exceed_the_credit_limit(
        catalogue, monkeypatch, already_has_load):
    catalogue.student(max_credits=9 if not already_has_load else 12)
    if already_has_load:
        enrol("ENG3001", registration="REG-0")
    before_next_transaction(monkeypatch, lambda: enrol("SE3355", registration="REG-2"))

    result = enrol("SE4458")

    assert result["reasonCode"] == "CREDIT_LIMIT_EXCEEDED"
    assert catalogue.load()["registeredCredits"] <= 12
    assert catalogue.seats("SE4458") == 0


def test_stale_load_is_reread_and_both_courses_are_kept(catalogue, monkeypatch):
    before_next_transaction(monkeypatch, lambda: enrol("SE3355", registration="REG-2"))

    assert enrol("SE4458")["status"] == "APPROVED"
    assert catalogue.load()["registeredCredits"] == 12
    assert catalogue.seats("SE4458") == catalogue.seats("SE3355") == 1


def test_timetable_is_rechecked_against_fresh_data(catalogue, monkeypatch):
    catalogue.section("SE3355", day="MON", start="10:00", end="12:00")
    before_next_transaction(monkeypatch, lambda: enrol("SE3355", registration="REG-2"))

    assert enrol("SE4458")["reasonCode"] == "TIMETABLE_CONFLICT"
    assert catalogue.seats("SE4458") == 0


def test_seeded_load_without_version_can_be_updated(catalogue):
    catalogue.put("LOADS_TABLE", {"studentId": "STU-101", "semester": SEMESTER,
                                  "registeredCredits": 6})
    assert enrol()["status"] == "APPROVED"
    assert catalogue.load()["registeredCredits"] == 12
    assert catalogue.load()["version"] == 1


def cancelled(*codes):
    return ClientError(
        {"Error": {"Code": "TransactionCanceledException", "Message": "cancelled"},
         "CancellationReasons": [{"Code": code} for code in codes]},
        "TransactWriteItems")


def fail_transactions(monkeypatch, error, times=None):
    real, calls = aws.transact_write, []

    def failing(operations):
        calls.append(operations)
        if times is None or len(calls) <= times:
            raise error
        real(operations)

    monkeypatch.setattr(aws, "transact_write", failing)
    monkeypatch.setattr(load_function("enroll_course").time, "sleep", lambda _: None)
    return calls


def test_transaction_conflict_is_retried(catalogue, monkeypatch):
    calls = fail_transactions(
        monkeypatch, cancelled("TransactionConflict", "None", "None"), times=2)
    assert enrol()["status"] == "APPROVED"
    assert len(calls) == 3


def test_endless_conflicts_become_a_transient_error(catalogue, monkeypatch):
    calls = fail_transactions(
        monkeypatch, cancelled("None", "ConditionalCheckFailed", "None"))
    with pytest.raises(TransientServiceError):
        enrol()
    assert len(calls) == 5
    assert catalogue.seats("SE4458") == 0


@pytest.mark.parametrize("error, expected", [
    (cancelled("ThrottlingError", "None", "None"), TransientServiceError),
    (cancelled("ValidationError", "None", "None"), PermanentServiceError),
])
def test_other_cancellations_raise(catalogue, monkeypatch, error, expected):
    fail_transactions(monkeypatch, error)
    with pytest.raises(expected):
        enrol()


@pytest.mark.parametrize("simulate, retry_count, expected", [
    ({"transientFailure": "EnrollCourse"}, 0, TransientServiceError),
    ({"permanentFailure": "EnrollCourse"}, 0, PermanentServiceError),
])
def test_injected_faults_happen_before_any_write(catalogue, simulate, retry_count,
                                                 expected):
    with pytest.raises(expected):
        enrol(simulate=simulate, retryCount=retry_count)
    assert catalogue.seats("SE4458") == 0 and catalogue.load() is None
