"""The test scenarios T1..T13 and the extra cases, with their expected results.

Used by scripts/run_scenarios.py (deployed stack) and tests/integration (local).

`items` maps "<courseId>#<sectionId>" to None when the course must be approved,
or to the expected rejection reason code.
"""
from dataclasses import dataclass, field


@dataclass(frozen=True)
class Upload:
    """One request file and what the system must do with it."""
    sample: str
    status: str                      # final status of the registration record
    end_state: str                   # last state of the execution
    items: dict = field(default_factory=dict)
    reasons: tuple = ()              # request-level rejection codes
    execution: str = "SUCCEEDED"
    notification: str = "SENT"


@dataclass(frozen=True)
class Scenario:
    test_id: str
    title: str
    expected: str
    uploads: tuple
    concurrent: bool = False         # upload all files at once
    either_order: bool = False       # concurrent: which request wins is not defined
    checks: tuple = ()               # names of additional checks in run_scenarios.py


def completed(sample, status="APPROVED", **items):
    return Upload(sample, status, "RegistrationCompleted", _keys(items))


def rejected(sample, *reasons, **items):
    return Upload(sample, "REJECTED", "RegistrationRejected", _keys(items), reasons)


def failed(sample):
    return Upload(sample, "FAILED", "RegistrationFailed", execution="FAILED", notification=None)


def _keys(items):
    """SE4458_01=None -> {"SE4458#01": None} (keyword names cannot contain '#')."""
    return {name.replace("_", "#"): code for name, code in items.items()}


SCENARIOS = (
    Scenario(
        "T1", "Valid registration request",
        "Registration APPROVED and persisted; both eligibility checks run in parallel.",
        (completed("T01_valid", SE4458_01=None, ENG3001_01=None),),
        checks=("parallel_checks",)),
    Scenario(
        "T2", "Invalid or ineligible student",
        "A SUSPENDED, a GRADUATED and an unknown student are rejected.",
        (rejected("T02_suspended_student", "STUDENT_NOT_ELIGIBLE"),
         rejected("X11_graduated_student", "STUDENT_NOT_ELIGIBLE"),
         rejected("X08_unknown_student", "STUDENT_NOT_FOUND"))),
    Scenario(
        "T3", "Student with outstanding tuition payments",
        "Registration REJECTED with OUTSTANDING_TUITION; no seat is taken.",
        (rejected("T03_outstanding_tuition", "OUTSTANDING_TUITION"),)),
    Scenario(
        "T4", "Course prerequisite not satisfied",
        "SE4461 rejected (SE3355 was failed, not passed), ENG3001 approved.",
        (completed("T04_missing_prerequisite", "PARTIALLY_APPROVED",
                   SE4461_01="PREREQUISITE_NOT_MET", ENG3001_01=None),)),
    Scenario(
        "T5", "Course section with no available capacity",
        "Full section ART1001#01 rejected, ENG3001 approved.",
        (completed("T05_full_section", "PARTIALLY_APPROVED",
                   ART1001_01="SECTION_FULL", ENG3001_01=None),)),
    Scenario(
        "T6", "Registration containing multiple courses",
        "All five courses are evaluated by the Map state and each gets its own result.",
        (completed("T06_multiple_courses", "PARTIALLY_APPROVED",
                   SE4458_01=None, SE3355_02=None, SE4402_01=None,
                   SE2226_01="ALREADY_COMPLETED", SE4999_01="SECTION_NOT_FOUND"),),
        checks=("all_courses_evaluated",)),
    Scenario(
        "T7", "Timetable conflict",
        "Conflicts inside the request and with an existing enrolment are rejected; "
        "a back-to-back course is accepted.",
        (completed("T07_timetable_conflict", "PARTIALLY_APPROVED",
                   SE4458_01=None, SE4453_01="TIMETABLE_CONFLICT", ENG3001_02=None,
                   PHIL1001_01="TIMETABLE_CONFLICT"),)),
    Scenario(
        "T8", "Maximum credit limit exceeded",
        "Limit 15: 6+6 accepted, the next 6 rejected, a later 3 still fits (file order).",
        (completed("T08_credit_limit", "PARTIALLY_APPROVED",
                   SE4458_01=None, SE3355_02=None, SE4402_01="CREDIT_LIMIT_EXCEEDED",
                   ENG3001_01=None),)),
    Scenario(
        "T9", "Temporary service failure",
        "CheckTuition fails twice with TransientServiceError, is retried and succeeds.",
        (completed("T09_transient_failure", SE4458_01=None, SE4402_01=None),),
        checks=("retried_check_tuition",)),
    Scenario(
        "T9b", "Temporary failure during enrolment",
        "EnrollCourse is retried for each course; nothing is enrolled twice.",
        (completed("X10_transient_enrolment", SE4458_02=None, ENG3001_01=None),),
        checks=("retried_enroll_course",)),
    Scenario(
        "T10", "Permanent service failure",
        "SE4458 is committed, SE4402 fails permanently: the seat and credits are released, "
        "the registration is FAILED and the execution ends in a Fail state.",
        (failed("T10_permanent_failure"),),
        checks=("compensated",)),
    Scenario(
        "T11", "Duplicate registration request",
        "The second upload ends in DuplicateIgnored; no extra enrolment or seat, "
        "original record unchanged apart from duplicateAttempts.",
        (completed("T11_duplicate_request", SE3355_02=None, ENG3001_01=None),
         Upload("T11_duplicate_request", "APPROVED", "DuplicateIgnored",
                {"SE3355#02": None, "ENG3001#01": None})),
        checks=("duplicate_counted",)),
    Scenario(
        "T12", "Successful course registration",
        "Each section's enrolledCount grows by one, enrolment rows are created and the "
        "student's registered credits become 12.",
        (completed("T12_successful_enrolment", SE3355_03=None, SE4402_02=None),)),
    Scenario(
        "X1", "Two students, one last seat (concurrent)",
        "Exactly one is APPROVED, the other REJECTED with SECTION_FULL.",
        (completed("X01a_last_seat", SE4475_01=None),
         Upload("X01b_last_seat", "REJECTED", "RegistrationRejected",
                {"SE4475#01": "SECTION_FULL"})),
        concurrent=True, either_order=True),
    Scenario(
        "X2", "One student, two requests over the credit limit (concurrent)",
        "Limit 9, two 6-credit requests: exactly one is APPROVED.",
        (completed("X02a_credit_race", SE4458_02=None),
         Upload("X02b_credit_race", "REJECTED", "RegistrationRejected",
                {"SE3355#02": "CREDIT_LIMIT_EXCEEDED"})),
        concurrent=True, either_order=True),
    Scenario(
        "X3", "Notification failure",
        "Enrolment is kept, notificationStatus is FAILED and the execution succeeds.",
        (Upload("X03_notification_failure", "APPROVED", "RegistrationCompleted",
                {"ENG3001#01": None}, notification="FAILED"),),
        checks=("enrolled_once",)),
    Scenario(
        "X4", "Malformed JSON file",
        "A REJECTED record with an INVALID-<hash> id is stored.",
        (rejected("X04_malformed", "INVALID_REQUEST"),)),
    Scenario(
        "X5", "Invalid request content",
        "An empty course list and a wrong semester are rejected.",
        (rejected("X05_no_courses", "INVALID_REQUEST"),
         rejected("X06_wrong_semester", "INVALID_SEMESTER"))),
    Scenario(
        "X7", "Course level rules",
        "Already enrolled course and second section of the same course rejected; "
        "a previously withdrawn course may be retaken.",
        (completed("X07_course_level_rules", "PARTIALLY_APPROVED",
                   ENG3001_02="ALREADY_ENROLLED", SE3355_01=None,
                   SE3355_02="DUPLICATE_COURSE_IN_REQUEST"),)),
    Scenario(
        "X9", "Resubmission of a FAILED registration",
        "The first attempt fails after enrolment and is compensated; the same "
        "registrationId can then be submitted again and is APPROVED.",
        (failed("X09a_failed_first_attempt"),
         completed("X09b_resubmission", SE4458_02=None, ENG3001_01=None))),
)

# T13 has no request file: the input is the EventBridge Scheduler invocation.
REPORT_SCENARIO = Scenario(
    "T13", "Scheduled workflow execution",
    "EventBridge Scheduler starts the reporting workflow; JSON, HTML and CSV reports are "
    "written to S3 and their figures match the database.",
    uploads=())
