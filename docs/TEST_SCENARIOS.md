# Test scenarios

Inputs, expected results and actual results of the mandatory scenarios T1-T13 (plus extra cases).

> **The actual results in this file come from a LOCAL run**, not from AWS: the real ASL
> definitions and Lambda handlers executed against [moto](https://github.com/getmoto/moto)
> (`python -m pytest tests/integration`, run on 2026-12-13, all scenarios passed).
> IAM and service quotas are not enforced there, Retry delays are not slept, and the S3 to
> EventBridge link and the scheduler are emulated.
> The results of the **deployed stack** are in [TEST_RESULTS.md](TEST_RESULTS.md), which
> `scripts/run_scenarios.py` generates from the real AWS run.

Seed data: [`data/`](../data). Each scenario uses its own student, so the order does not matter.
Run `python3 scripts/seed.py --reset` before repeating them.

## Summary

| Test | Scenario | Sample file(s) | Expected result | Local result |
|---|---|---|---|---|
| T1 | Valid registration request | [T01_valid](../samples/T01_valid.json) | Registration APPROVED and persisted; both eligibility checks run in parallel. | PASS (11/11 checks) |
| T2 | Invalid or ineligible student | [T02_suspended_student](../samples/T02_suspended_student.json), [X11_graduated_student](../samples/X11_graduated_student.json), [X08_unknown_student](../samples/X08_unknown_student.json) | A SUSPENDED, a GRADUATED and an unknown student are rejected. | PASS (23/23 checks) |
| T3 | Student with outstanding tuition payments | [T03_outstanding_tuition](../samples/T03_outstanding_tuition.json) | Registration REJECTED with OUTSTANDING_TUITION; no seat is taken. | PASS (11/11 checks) |
| T4 | Course prerequisite not satisfied | [T04_missing_prerequisite](../samples/T04_missing_prerequisite.json) | SE4461 rejected (SE3355 was failed, not passed), ENG3001 approved. | PASS (10/10 checks) |
| T5 | Course section with no available capacity | [T05_full_section](../samples/T05_full_section.json) | Full section ART1001#01 rejected, ENG3001 approved. | PASS (10/10 checks) |
| T6 | Registration containing multiple courses | [T06_multiple_courses](../samples/T06_multiple_courses.json) | All five courses are evaluated by the Map state and each gets its own result. | PASS (11/11 checks) |
| T7 | Timetable conflict | [T07_timetable_conflict](../samples/T07_timetable_conflict.json) | Conflicts inside the request and with an existing enrolment are rejected; a back-to-back course is accepted. | PASS (10/10 checks) |
| T8 | Maximum credit limit exceeded | [T08_credit_limit](../samples/T08_credit_limit.json) | Limit 15: 6+6 accepted, the next 6 rejected, a later 3 still fits (file order). | PASS (10/10 checks) |
| T9 | Temporary service failure | [T09_transient_failure](../samples/T09_transient_failure.json) | CheckTuition fails twice with TransientServiceError, is retried and succeeds. | PASS (12/12 checks) |
| T9b | Temporary failure during enrolment | [X10_transient_enrolment](../samples/X10_transient_enrolment.json) | EnrollCourse is retried for each course; nothing is enrolled twice. | PASS (12/12 checks) |
| T10 | Permanent service failure | [T10_permanent_failure](../samples/T10_permanent_failure.json) | SE4458 is committed, SE4402 fails permanently: the seat and credits are released, the registration is FAILED and the execution ends in a Fail state. | PASS (13/13 checks) |
| T11 | Duplicate registration request | [T11_duplicate_request](../samples/T11_duplicate_request.json) | The second upload ends in DuplicateIgnored; no extra enrolment or seat, original record unchanged apart from duplicateAttempts. | PASS (14/14 checks) |
| T12 | Successful course registration | [T12_successful_enrolment](../samples/T12_successful_enrolment.json) | Each section's enrolledCount grows by one, enrolment rows are created and the student's registered credits become 12. | PASS (10/10 checks) |
| T13 | Scheduled workflow execution | none (scheduler input `{}`) | The scheduler starts the reporting workflow; reports are written to S3 and match the database. | PASS (11/11 checks) |

## T1 - Valid registration request

**Precondition:** STU-101 is ACTIVE, owes nothing, limit 30, passed SE2226.

**Expected:** Registration APPROVED and persisted; both eligibility checks run in parallel.

**Input**

`samples/T01_valid.json`

```json
{"registrationId": "REG-T01", "studentId": "STU-101", "semester": "2026-FALL", "courses": [{"courseId": "SE4458", "sectionId": "01"}, {"courseId": "ENG3001", "sectionId": "01"}]}
```

**Actual (local run)**

Upload 1: `T01_valid.json`

- Execution: **SUCCEEDED**, final state `RegistrationCompleted`
- Registration `REG-T01`: **APPROVED** (notification SENT, duplicate attempts 0)
  - ENG3001#01: APPROVED
  - SE4458#01: APPROVED
- Failed task attempts: none

**Verdict:** PASS, 11 of 11 checks (execution, records, seats, enrolments and credits).

## T2 - Invalid or ineligible student

**Precondition:** STU-102 is SUSPENDED, STU-113 is GRADUATED, STU-999 does not exist.

**Expected:** A SUSPENDED, a GRADUATED and an unknown student are rejected.

**Input**

`samples/T02_suspended_student.json`

```json
{"registrationId": "REG-T02", "studentId": "STU-102", "semester": "2026-FALL", "courses": [{"courseId": "SE4458", "sectionId": "01"}]}
```

`samples/X11_graduated_student.json`

```json
{"registrationId": "REG-X11", "studentId": "STU-113", "semester": "2026-FALL", "courses": [{"courseId": "SE4458", "sectionId": "01"}]}
```

`samples/X08_unknown_student.json`

```json
{"registrationId": "REG-X08", "studentId": "STU-999", "semester": "2026-FALL", "courses": [{"courseId": "SE4458", "sectionId": "01"}]}
```

**Actual (local run)**

Upload 1: `T02_suspended_student.json`

- Execution: **SUCCEEDED**, final state `RegistrationRejected`
- Registration `REG-T02`: **REJECTED** (notification SENT, duplicate attempts 0)
  - SE4458#01: REJECTED - STUDENT_NOT_ELIGIBLE
  - request reason: STUDENT_NOT_ELIGIBLE - Student status is SUSPENDED
- Failed task attempts: none

Upload 2: `X11_graduated_student.json`

- Execution: **SUCCEEDED**, final state `RegistrationRejected`
- Registration `REG-X11`: **REJECTED** (notification SENT, duplicate attempts 0)
  - SE4458#01: REJECTED - STUDENT_NOT_ELIGIBLE
  - request reason: STUDENT_NOT_ELIGIBLE - Student status is GRADUATED
- Failed task attempts: none

Upload 3: `X08_unknown_student.json`

- Execution: **SUCCEEDED**, final state `RegistrationRejected`
- Registration `REG-X08`: **REJECTED** (notification SENT, duplicate attempts 0)
  - SE4458#01: REJECTED - STUDENT_NOT_FOUND
  - request reason: STUDENT_NOT_FOUND - Student does not exist
- Failed task attempts: none

**Verdict:** PASS, 23 of 23 checks (execution, records, seats, enrolments and credits).

## T3 - Student with outstanding tuition payments

**Precondition:** STU-103 has a tuition balance of 12500.

**Expected:** Registration REJECTED with OUTSTANDING_TUITION; no seat is taken.

**Input**

`samples/T03_outstanding_tuition.json`

```json
{"registrationId": "REG-T03", "studentId": "STU-103", "semester": "2026-FALL", "courses": [{"courseId": "SE4458", "sectionId": "01"}]}
```

**Actual (local run)**

Upload 1: `T03_outstanding_tuition.json`

- Execution: **SUCCEEDED**, final state `RegistrationRejected`
- Registration `REG-T03`: **REJECTED** (notification SENT, duplicate attempts 0)
  - SE4458#01: REJECTED - OUTSTANDING_TUITION
  - request reason: OUTSTANDING_TUITION - Outstanding tuition balance: 12500
- Failed task attempts: none

**Verdict:** PASS, 11 of 11 checks (execution, records, seats, enrolments and credits).

## T4 - Course prerequisite not satisfied

**Precondition:** STU-104 failed SE3355, which SE4461 requires.

**Expected:** SE4461 rejected (SE3355 was failed, not passed), ENG3001 approved.

**Input**

`samples/T04_missing_prerequisite.json`

```json
{"registrationId": "REG-T04", "studentId": "STU-104", "semester": "2026-FALL", "courses": [{"courseId": "SE4461", "sectionId": "01"}, {"courseId": "ENG3001", "sectionId": "01"}]}
```

**Actual (local run)**

Upload 1: `T04_missing_prerequisite.json`

- Execution: **SUCCEEDED**, final state `RegistrationCompleted`
- Registration `REG-T04`: **PARTIALLY_APPROVED** (notification SENT, duplicate attempts 0)
  - ENG3001#01: APPROVED
  - SE4461#01: REJECTED - PREREQUISITE_NOT_MET
- Failed task attempts: none

**Verdict:** PASS, 10 of 10 checks (execution, records, seats, enrolments and credits).

## T5 - Course section with no available capacity

**Precondition:** ART1001#01 has capacity 2 and already holds two seeded students.

**Expected:** Full section ART1001#01 rejected, ENG3001 approved.

**Input**

`samples/T05_full_section.json`

```json
{"registrationId": "REG-T05", "studentId": "STU-105", "semester": "2026-FALL", "courses": [{"courseId": "ART1001", "sectionId": "01"}, {"courseId": "ENG3001", "sectionId": "01"}]}
```

**Actual (local run)**

Upload 1: `T05_full_section.json`

- Execution: **SUCCEEDED**, final state `RegistrationCompleted`
- Registration `REG-T05`: **PARTIALLY_APPROVED** (notification SENT, duplicate attempts 0)
  - ART1001#01: REJECTED - SECTION_FULL
  - ENG3001#01: APPROVED
- Failed task attempts: none

**Verdict:** PASS, 10 of 10 checks (execution, records, seats, enrolments and credits).

## T6 - Registration containing multiple courses

**Precondition:** STU-106 already passed SE2226; SE4999 does not exist.

**Expected:** All five courses are evaluated by the Map state and each gets its own result.

**Input**

`samples/T06_multiple_courses.json`

```json
{"registrationId": "REG-T06", "studentId": "STU-106", "semester": "2026-FALL", "courses": [{"courseId": "SE4458", "sectionId": "01"}, {"courseId": "SE3355", "sectionId": "02"}, {"courseId": "SE4402", "sectionId": "01"}, {"courseId": "SE2226", "sectionId": "01"}, {"courseId": "SE4999", "sectionId": "01"}]}
```

**Actual (local run)**

Upload 1: `T06_multiple_courses.json`

- Execution: **SUCCEEDED**, final state `RegistrationCompleted`
- Registration `REG-T06`: **PARTIALLY_APPROVED** (notification SENT, duplicate attempts 0)
  - SE2226#01: REJECTED - ALREADY_COMPLETED
  - SE3355#02: APPROVED
  - SE4402#01: APPROVED
  - SE4458#01: APPROVED
  - SE4999#01: REJECTED - SECTION_NOT_FOUND
- Failed task attempts: none

**Verdict:** PASS, 11 of 11 checks (execution, records, seats, enrolments and credits).

## T7 - Timetable conflict

**Precondition:** STU-107 is already enrolled in MATH2261 (WED 09:00-11:50). SE4453 overlaps SE4458 (MON); ENG3001#02 starts exactly when SE4458 ends; PHIL1001 overlaps MATH2261.

**Expected:** Conflicts inside the request and with an existing enrolment are rejected; a back-to-back course is accepted.

**Input**

`samples/T07_timetable_conflict.json`

```json
{"registrationId": "REG-T07", "studentId": "STU-107", "semester": "2026-FALL", "courses": [{"courseId": "SE4458", "sectionId": "01"}, {"courseId": "SE4453", "sectionId": "01"}, {"courseId": "ENG3001", "sectionId": "02"}, {"courseId": "PHIL1001", "sectionId": "01"}]}
```

**Actual (local run)**

Upload 1: `T07_timetable_conflict.json`

- Execution: **SUCCEEDED**, final state `RegistrationCompleted`
- Registration `REG-T07`: **PARTIALLY_APPROVED** (notification SENT, duplicate attempts 0)
  - ENG3001#02: APPROVED
  - PHIL1001#01: REJECTED - TIMETABLE_CONFLICT
  - SE4453#01: REJECTED - TIMETABLE_CONFLICT
  - SE4458#01: APPROVED
- Failed task attempts: none

**Verdict:** PASS, 10 of 10 checks (execution, records, seats, enrolments and credits).

## T8 - Maximum credit limit exceeded

**Precondition:** STU-108 has a credit limit of 15.

**Expected:** Limit 15: 6+6 accepted, the next 6 rejected, a later 3 still fits (file order).

**Input**

`samples/T08_credit_limit.json`

```json
{"registrationId": "REG-T08", "studentId": "STU-108", "semester": "2026-FALL", "courses": [{"courseId": "SE4458", "sectionId": "01"}, {"courseId": "SE3355", "sectionId": "02"}, {"courseId": "SE4402", "sectionId": "01"}, {"courseId": "ENG3001", "sectionId": "01"}]}
```

**Actual (local run)**

Upload 1: `T08_credit_limit.json`

- Execution: **SUCCEEDED**, final state `RegistrationCompleted`
- Registration `REG-T08`: **PARTIALLY_APPROVED** (notification SENT, duplicate attempts 0)
  - ENG3001#01: APPROVED
  - SE3355#02: APPROVED
  - SE4402#01: REJECTED - CREDIT_LIMIT_EXCEEDED
  - SE4458#01: APPROVED
- Failed task attempts: none

**Verdict:** PASS, 10 of 10 checks (execution, records, seats, enrolments and credits).

## T9 - Temporary service failure

**Precondition:** CheckTuition is made to fail twice with `TransientServiceError`.

**Expected:** CheckTuition fails twice with TransientServiceError, is retried and succeeds.

**Input**

`samples/T09_transient_failure.json`

```json
{"registrationId": "REG-T09", "studentId": "STU-109", "semester": "2026-FALL", "courses": [{"courseId": "SE4458", "sectionId": "01"}, {"courseId": "SE4402", "sectionId": "01"}], "simulate": {"transientFailure": "CheckTuition"}}
```

**Actual (local run)**

Upload 1: `T09_transient_failure.json`

- Execution: **SUCCEEDED**, final state `RegistrationCompleted`
- Registration `REG-T09`: **APPROVED** (notification SENT, duplicate attempts 0)
  - SE4402#01: APPROVED
  - SE4458#01: APPROVED
- Failed task attempts: CheckTuition: TransientServiceError x2

**Verdict:** PASS, 12 of 12 checks (execution, records, seats, enrolments and credits).

## T9b - Temporary failure during enrolment

**Precondition:** EnrollCourse is made to fail twice per course.

**Expected:** EnrollCourse is retried for each course; nothing is enrolled twice.

**Input**

`samples/X10_transient_enrolment.json`

```json
{"registrationId": "REG-X10", "studentId": "STU-127", "semester": "2026-FALL", "courses": [{"courseId": "SE4458", "sectionId": "02"}, {"courseId": "ENG3001", "sectionId": "01"}], "simulate": {"transientFailure": "EnrollCourse"}}
```

**Actual (local run)**

Upload 1: `X10_transient_enrolment.json`

- Execution: **SUCCEEDED**, final state `RegistrationCompleted`
- Registration `REG-X10`: **APPROVED** (notification SENT, duplicate attempts 0)
  - ENG3001#01: APPROVED
  - SE4458#02: APPROVED
- Failed task attempts: EnrollCourse: TransientServiceError x4

**Verdict:** PASS, 12 of 12 checks (execution, records, seats, enrolments and credits).

## T10 - Permanent service failure

**Precondition:** EnrollCourse fails permanently on SE4402, after SE4458 was committed.

**Expected:** SE4458 is committed, SE4402 fails permanently: the seat and credits are released, the registration is FAILED and the execution ends in a Fail state.

**Input**

`samples/T10_permanent_failure.json`

```json
{"registrationId": "REG-T10", "studentId": "STU-110", "semester": "2026-FALL", "courses": [{"courseId": "SE4458", "sectionId": "01"}, {"courseId": "SE4402", "sectionId": "01"}], "simulate": {"permanentFailure": "EnrollCourse", "failOnCourse": "SE4402"}}
```

**Actual (local run)**

Upload 1: `T10_permanent_failure.json`

- Execution: **FAILED**, final state `RegistrationFailed`
- Registration `REG-T10`: **FAILED** (notification -, duplicate attempts 0)
  - SE4402#01: REJECTED - TECHNICAL_FAILURE
  - SE4458#01: REJECTED - ROLLED_BACK
- Failed task attempts: EnrollCourse: PermanentServiceError x1
- Compensation result: `{"registrationId": "REG-T10", "status": "FAILED", "released": ["SE4458#01"]}`

**Verdict:** PASS, 13 of 13 checks (execution, records, seats, enrolments and credits).

## T11 - Duplicate registration request

**Precondition:** The same file is uploaded twice.

**Expected:** The second upload ends in DuplicateIgnored; no extra enrolment or seat, original record unchanged apart from duplicateAttempts.

**Input**

`samples/T11_duplicate_request.json`

```json
{"registrationId": "REG-T11", "studentId": "STU-111", "semester": "2026-FALL", "courses": [{"courseId": "SE3355", "sectionId": "02"}, {"courseId": "ENG3001", "sectionId": "01"}]}
```

**Actual (local run)**

Upload 1: `T11_duplicate_request.json`

- Execution: **SUCCEEDED**, final state `RegistrationCompleted`
- Registration `REG-T11`: **APPROVED** (notification SENT, duplicate attempts 0)
  - ENG3001#01: APPROVED
  - SE3355#02: APPROVED
- Failed task attempts: none

Upload 2: `T11_duplicate_request.json`

- Execution: **SUCCEEDED**, final state `DuplicateIgnored`
- Registration `REG-T11`: **APPROVED** (notification SENT, duplicate attempts 1)
  - ENG3001#01: APPROVED
  - SE3355#02: APPROVED
- Failed task attempts: none

**Verdict:** PASS, 14 of 14 checks (execution, records, seats, enrolments and credits).

## T12 - Successful course registration

**Precondition:** STU-112 has no enrolments before the test.

**Expected:** Each section's enrolledCount grows by one, enrolment rows are created and the student's registered credits become 12.

**Input**

`samples/T12_successful_enrolment.json`

```json
{"registrationId": "REG-T12", "studentId": "STU-112", "semester": "2026-FALL", "courses": [{"courseId": "SE3355", "sectionId": "03"}, {"courseId": "SE4402", "sectionId": "02"}]}
```

**Actual (local run)**

Upload 1: `T12_successful_enrolment.json`

- Execution: **SUCCEEDED**, final state `RegistrationCompleted`
- Registration `REG-T12`: **APPROVED** (notification SENT, duplicate attempts 0)
  - SE3355#03: APPROVED
  - SE4402#02: APPROVED
- Failed task attempts: none

**Verdict:** PASS, 10 of 10 checks (execution, records, seats, enrolments and credits).

## T13 - Scheduled workflow execution

**Precondition:** the other scenarios ran first, so the database holds their registrations.

**Expected:** EventBridge Scheduler (`rate(5 minutes)`) starts the reporting workflow without manual action; JSON, HTML and CSV reports are written to S3 and their figures match the database.

**Input:** `{}` (the scheduler's target input).

**Actual (local run; the scheduler is emulated by starting the workflow with that input)**

Written: `reports/2026-FALL/<timestamp>.json`, `.html`, `.csv` and `reports/2026-FALL/latest.json`.

```json
{
  "semester": "2026-FALL",
  "generatedAt": "2026-12-13T12:05:19.304Z",
  "reportingPeriod": "All requests for 2026-FALL up to the generation time",
  "registrations": {
    "semester": "2026-FALL",
    "totalProcessed": 24,
    "approved": 9,
    "partiallyApproved": 6,
    "rejected": 8,
    "failed": 1,
    "inProgress": 0,
    "duplicateAttempts": 1,
    "notificationFailures": 1,
    "topRejectionReasons": [
      {
        "code": "CREDIT_LIMIT_EXCEEDED",
        "count": 2
      },
      {
        "code": "INVALID_REQUEST",
        "count": 2
      },
      {
        "code": "SECTION_FULL",
        "count": 2
      },
      {
        "code": "STUDENT_NOT_ELIGIBLE",
        "count": 2
      },
      {
        "code": "TIMETABLE_CONFLICT",
        "count": 2
      }
    ]
  },
  "sincePreviousReport": null
}
```

| Section | Enrolled | Capacity | Remaining | Occupancy % |
|---|---|---|---|---|
| ART1001#01 | 2 | 2 | 0 | 100.0 |
| COMP4350#01 | 0 | 30 | 30 | 0.0 |
| ENG3001#01 | 9 | 50 | 41 | 18.0 |
| ENG3001#02 | 1 | 50 | 49 | 2.0 |
| MATH2261#01 | 1 | 45 | 44 | 2.2 |
| PHIL1001#01 | 0 | 40 | 40 | 0.0 |
| SE2226#01 | 0 | 60 | 60 | 0.0 |
| SE3355#01 | 1 | 30 | 29 | 3.3 |
| SE3355#02 | 3 | 35 | 32 | 8.6 |
| SE3355#03 | 1 | 25 | 24 | 4.0 |
| SE4402#01 | 2 | 30 | 28 | 6.7 |
| SE4402#02 | 1 | 25 | 24 | 4.0 |
| SE4453#01 | 0 | 30 | 30 | 0.0 |
| SE4458#01 | 5 | 40 | 35 | 12.5 |
| SE4458#02 | 3 | 30 | 27 | 10.0 |
| SE4461#01 | 0 | 30 | 30 | 0.0 |
| SE4475#01 | 1 | 1 | 0 | 100.0 |

Full sections: ART1001#01, SE4475#01

**Verdict:** PASS, 11 of 11 checks.

## Extra cases

| Id | Case | Sample files | Expected result | Local result |
|---|---|---|---|---|
| X1 | Two students, one last seat (concurrent) | [X01a_last_seat](../samples/X01a_last_seat.json), [X01b_last_seat](../samples/X01b_last_seat.json) | Exactly one is APPROVED, the other REJECTED with SECTION_FULL. | PASS (15/15) |
| X2 | One student, two requests over the credit limit (concurrent) | [X02a_credit_race](../samples/X02a_credit_race.json), [X02b_credit_race](../samples/X02b_credit_race.json) | Limit 9, two 6-credit requests: exactly one is APPROVED. | PASS (15/15) |
| X3 | Notification failure | [X03_notification_failure](../samples/X03_notification_failure.json) | Enrolment is kept, notificationStatus is FAILED and the execution succeeds. | PASS (11/11) |
| X4 | Malformed JSON file | [X04_malformed](../samples/X04_malformed.json) | A REJECTED record with an `INVALID-<hash>` id is stored. | PASS (12/12) |
| X5 | Invalid request content | [X05_no_courses](../samples/X05_no_courses.json), [X06_wrong_semester](../samples/X06_wrong_semester.json) | An empty course list and a wrong semester are rejected. | PASS (17/17) |
| X7 | Course level rules | [X07_course_level_rules](../samples/X07_course_level_rules.json) | Already enrolled course and second section of the same course rejected; a previously withdrawn course may be retaken. | PASS (10/10) |
| X9 | Resubmission of a FAILED registration | [X09a_failed_first_attempt](../samples/X09a_failed_first_attempt.json), [X09b_resubmission](../samples/X09b_resubmission.json) | The first attempt fails after enrolment and is compensated; the same registrationId can then be submitted again and is APPROVED. | PASS (14/14) |

X1 and X2 are also run by `tests/integration/test_races.py`, which holds both executions just before
`EnrollCourse` so that only the DynamoDB transaction can decide the outcome. Which request wins is not
defined.

## Unit tests

`python -m pytest tests/unit` covers the business rules, each handler, compensation, reporting and the
state machine definitions (115 tests passed locally; the integration suite has 32).
