# Serverless University Course Registration System

SE 4458 Software for Large Scale Systems - Assignment 3 (Group B) - Sirac Ketenoğlu

An event-driven registration system on AWS: a student's request is uploaded to S3 as a JSON file,
EventBridge starts a Step Functions workflow that validates it and enrols the student course by
course, and EventBridge Scheduler produces a summary report every five minutes. All data is
fictional.

Contents: [Overview](#1-application-overview) | [Architecture](#2-system-architecture) |
[Workflows](#3-workflows) | [Database](#4-database-design-and-selection) |
[Assumptions](#5-business-assumptions-and-design-decisions) |
[Deployment](#6-deployment-and-configuration) | [Testing and monitoring](#7-testing-and-monitoring) |
[Scalability answers](#8-architecture-and-scalability-questions) | [Cost analysis](#9-cost-analysis) | [Limitations](#10-known-limitations)

## 1. Application overview

| Area | Implementation |
|---|---|
| Trigger (registration) | S3 `Object Created` event, filtered by an EventBridge rule |
| Trigger (report) | EventBridge Scheduler, `rate(5 minutes)` |
| Orchestration | Two Step Functions **Standard** workflows |
| Compute | 12 Lambda functions (Python 3.13, arm64, 256 MB) and one shared layer |
| Data | 8 DynamoDB tables (on-demand) |
| Files | One S3 bucket for incoming requests, a second one for reports |
| Notification | Amazon SNS topic (simulated; an e-mail subscription is optional) |
| Extras | SQS dead-letter queue, 3 CloudWatch alarms, 1 dashboard, HTML and CSV reports |
| Infrastructure | One AWS SAM template, region `eu-north-1` |

A registration request looks like this. The order of `courses` is the student's priority.

```json
{
  "registrationId": "REG-1001",
  "studentId": "STU-101",
  "semester": "2026-FALL",
  "courses": [
    { "courseId": "SE4458", "sectionId": "01" },
    { "courseId": "SE3355", "sectionId": "02" }
  ]
}
```

## 2. System architecture

![System architecture](docs/architecture.png)

(Vector version: [docs/architecture.svg](docs/architecture.svg).)

```mermaid
flowchart LR
    U["Student / test"] -->|"PUT incoming/*.json"| IN[("S3 incoming bucket")]
    IN -->|"Object Created"| R["EventBridge rule<br/>bucket and key filter"]
    R -->|"StartExecution"| REG["Step Functions<br/>registration workflow"]
    R -.->|"undeliverable"| DLQ["SQS dead-letter queue"]
    REG --> L["Lambda functions"]
    IN -.->|"validate_request reads the file"| L
    L <--> DB[("DynamoDB<br/>8 tables")]
    L -->|"publish"| SNS["SNS topic"]
    SCH["EventBridge Scheduler<br/>rate 5 minutes"] --> REP["Step Functions<br/>reporting workflow"]
    SCH -.->|"failed invocation"| DLQ
    REP --> RL["report Lambdas"]
    DB --> RL
    RL --> OUT[("S3 reports bucket<br/>JSON, HTML, CSV")]
    CW["CloudWatch<br/>alarms, dashboard, logs"]
```

How a request travels through the system:

1. A JSON file is uploaded under `incoming/` in the incoming bucket. The bucket has EventBridge
   notifications switched on.
2. The EventBridge rule matches only `source = aws.s3`, `detail-type = Object Created`, this
   bucket, and a key matching `incoming/*.json`. Reports are written to a **different** bucket, so
   the system can never trigger itself recursively.
3. The rule starts the registration state machine with the S3 event as input. Delivery is retried
   (up to 10 attempts within one hour); an event that still cannot be delivered goes to the SQS
   dead-letter queue.
4. The Lambda functions read and write DynamoDB, and the student is notified through SNS.
5. Independently, EventBridge Scheduler starts the reporting workflow, which writes its report to
   the reports bucket.

### Lambda functions

| Function (`src/functions/...`) | Single responsibility |
|---|---|
| `validate_request` | Read the S3 file, validate it, claim the `registrationId` (idempotency) |
| `check_eligibility` | Student exists, is `ACTIVE`, semester is open |
| `check_tuition` | Student has no outstanding tuition balance |
| `check_course` | Read-only checks for one course: section exists, not completed or enrolled, prerequisites, free seat |
| `evaluate_plan` | Timetable and credit limit across the whole request, in priority order |
| `enroll_course` | Reserve one seat and its credits in one DynamoDB transaction |
| `finalize_registration` | Write the per-course results and the final status |
| `notify_student` | Publish the notification and record `notificationStatus` |
| `handle_failure` | Compensation after a technical failure, mark `FAILED` |
| `report_registrations` | Count registration requests of a semester |
| `report_occupancy` | Occupancy of every section of a semester |
| `generate_report` | Combine both and write JSON, HTML and CSV to S3 |

The business rules are pure functions in
[`src/common/python/common/rules.py`](src/common/python/common/rules.py), shared through a Lambda
layer. Each function has its own IAM policy limited to the tables and actions it uses.

## 3. Workflows

Both definitions are Amazon States Language (JSON) files:
[`statemachines/registration.asl.json`](statemachines/registration.asl.json) and
[`statemachines/reporting.asl.json`](statemachines/reporting.asl.json). The trigger configuration is
in [`template.yaml`](template.yaml), with readable copies in
[`infrastructure/eventbridge-rule.json`](infrastructure/eventbridge-rule.json) and
[`infrastructure/scheduler.json`](infrastructure/scheduler.json).

### 3.1 Registration workflow

```mermaid
flowchart TD
    S([Start: S3 event]) --> V["ValidateRequest"]
    V --> RO{"RequestOutcome"}
    RO -->|DUPLICATE| DI([DuplicateIgnored])
    RO -->|INVALID| FR["FinalizeRejection"]
    RO -->|VALID| P
    subgraph P["StudentChecks (Parallel)"]
        E["CheckEligibility"]
        T["CheckTuition"]
    end
    P --> IE{"IsStudentEligible"}
    IE -->|no| FR
    IE -->|yes| M1
    subgraph M1["EvaluateCourses (Map, up to 3 at once)"]
        C["CheckCourse"]
    end
    M1 --> EP["EvaluatePlan"]
    EP --> HE{"HasEligibleCourses"}
    HE -->|yes| M2
    subgraph M2["EnrollCourses (Map, one at a time)"]
        EC["EnrollCourse"]
    end
    M2 --> F["FinalizeRegistration"]
    HE -->|no| F
    F --> N["NotifyStudent"]
    FR --> N
    N -->|error| NF["NotificationFailed<br/>record notificationStatus"]
    N --> OUT{"RegistrationOutcome"}
    NF --> OUT
    OUT -->|REJECTED| RR([RegistrationRejected])
    OUT -->|otherwise| RC([RegistrationCompleted])
    V & P & M1 & EP & M2 & F & FR -.->|"Catch States.ALL"| H["HandleFailure<br/>compensate"]
    H --> X([RegistrationFailed: Fail state])
```

| Requirement | Where it is |
|---|---|
| Task states | Every Lambda step, plus `NotificationFailed` (direct DynamoDB `updateItem`) |
| Choice | `RequestOutcome`, `IsStudentEligible`, `HasEligibleCourses`, `RegistrationOutcome` |
| Parallel | `StudentChecks` |
| Map | `EvaluateCourses` (concurrency 3), `EnrollCourses` (concurrency 1) |
| Retry | Every Lambda task has two retriers (interval 2 s, backoff 2, full jitter): throttling (`Lambda.TooManyRequestsException`) up to 10 retries with delays capped at 30 s; `TransientServiceError`, Lambda service errors, `Sandbox.Timedout` and `States.Timeout` up to 4 retries |
| Catch | Every step up to finalisation goes to `HandleFailure`; `NotifyStudent` has its own catch |
| Terminal states | `DuplicateIgnored`, `RegistrationCompleted`, `RegistrationRejected` (Succeed), `RegistrationFailed` (Fail) |

A business rejection ends in a **Succeed** state because the system worked correctly. Only a
technical failure ends the execution as **Failed**.

**Data passed between states.** `ValidateRequest` produces the state object (`outcome`,
`registrationId`, `studentId`, `semester`, `courses[]` with their `order`, `rejectionReasons`,
`simulate`, `executionArn`). Later steps only add to it: `$.checks`, `$.courseChecks`, `$.plan`,
`$.enrollments`, `$.result`, `$.notification`, and `$.error` after a failure.

### 3.2 Reporting workflow

```mermaid
flowchart TD
    S([Scheduler, every 5 minutes]) --> P{"PrepareReport<br/>semester given?"}
    P -->|no| A["UseActiveSemester"]
    P -->|yes| C
    A --> C
    subgraph C["CollectReportData (Parallel)"]
        R["ReportRegistrations"]
        O["ReportOccupancy"]
    end
    C --> G["GenerateReport"]
    G --> OK([ReportGenerated])
    C & G -.->|"Catch States.ALL"| F([ReportingFailed])
```

The report is written to `reports/<semester>/<timestamp>.json`, `.html`, `.csv` and
`reports/<semester>/latest.json`. It contains the processed, fully approved, partially approved,
rejected, failed and in-progress counts, duplicate attempts, failed notifications, the five most
frequent rejection reasons, per-section enrolled, capacity, remaining and occupancy percentage, the
list of full sections, the generation time, and the changes since the previous report.

To report another semester, start the reporting state machine manually with
`{"semester": "2026-SPRING"}`.

## 4. Database design and selection

### 4.1 Why DynamoDB

* Every access in the workflow is by a known key (student, course, section, registration), so no
  joins or ad-hoc queries are needed.
* `TransactWriteItems` with condition expressions gives exactly the guarantee this problem needs:
  take a seat, charge the credits and create the enrolment together, or do none of it.
* Lambda talks to DynamoDB over HTTPS, so there are no database connections to exhaust and no VPC
  to manage, unlike a single RDS instance behind many concurrent functions.
* On-demand billing costs almost nothing when the system is idle, which suits a workload that is
  concentrated in registration periods.

The price is that reporting and integrity rules are the application's job: there are no foreign
keys, and every new query pattern needs a key or an index designed for it.

### 4.2 Data model

| Table | Partition key / sort key | Main attributes |
|---|---|---|
| Students | `studentId` | `name`, `status` (ACTIVE, SUSPENDED, GRADUATED), `tuitionBalance`, `maxCredits` |
| Courses | `courseId` | `courseName`, `credits`, `prerequisites` (list of course ids) |
| Sections | `semester` / `sectionKey` (`courseId#sectionId`) | `capacity`, `enrolledCount`, `schedule` (list of day, start, end) |
| AcademicHistory | `studentId` / `courseId` | `status` (PASSED, FAILED, WITHDRAWN), `grade`, `semester` |
| Registrations | `registrationId`; GSI `semester-index` on `semester` | `studentId`, `status`, `rejectionReasons`, `rejectedCourseCodes`, `receivedAt`, `processedAt`, `executionArn`, `sourceKey`, `requestHash`, `notificationStatus`, `duplicateAttempts`, `failure` |
| RegistrationItems | `registrationId` / `sectionKey` | `courseId`, `sectionId`, `status`, `reasonCode`, `reason`, `executionArn` |
| Enrollments | `studentId` / `enrollmentKey` (`semester#courseId`) | `sectionId`, `sectionKey`, `registrationId`, `credits`, `schedule`, `enrolledAt` |
| StudentLoads | `studentId` / `semester` | `registeredCredits`, `version` |

Course prerequisites are stored as a list on the course item, so no separate table is needed. The
`enrollmentKey` contains the course but not the section, so the database itself refuses a second
section of the same course in the same semester.

### 4.3 Stored or calculated capacity and credits

Both are **stored**: `enrolledCount` on the section and `registeredCredits` on StudentLoads.

* Reason: a condition expression can only test an attribute of the item being written. Counting
  enrolment rows and then writing would leave a gap in which another request takes the same seat.
* Implementation: the counters change only inside the same transaction that creates or deletes the
  enrolment row (`enroll_course`, `handle_failure`).
* Limitation: anything that edits Enrollments by another route would leave the counters wrong. The
  seed script derives both counters from the seeded enrolments, and the end-to-end tests check that
  they still match.

Seed data is in [`data/`](data) and is loaded by [`scripts/seed.py`](scripts/seed.py).

## 5. Business assumptions and design decisions

**Partial approval is supported.** Problems with the request or the student reject the whole
request. Problems with one course reject only that course. The final status is `APPROVED`,
`PARTIALLY_APPROVED`, `REJECTED` or `FAILED` (technical), with `PROCESSING` while running.

Reason codes: `INVALID_REQUEST`, `STUDENT_NOT_FOUND`, `STUDENT_NOT_ELIGIBLE`,
`OUTSTANDING_TUITION`, `INVALID_SEMESTER`, `SECTION_NOT_FOUND`, `DUPLICATE_COURSE_IN_REQUEST`,
`ALREADY_COMPLETED`, `ALREADY_ENROLLED`, `PREREQUISITE_NOT_MET`, `SECTION_FULL`,
`TIMETABLE_CONFLICT`, `CREDIT_LIMIT_EXCEEDED`. After a technical failure: `ROLLED_BACK` (reserved,
then released) and `TECHNICAL_FAILURE` (not processed).

### 5.1 What is a valid registration request?

* **Ambiguity:** the assignment shows an example but no format rules.
* **Decision:** a JSON object of at most 64 KB with `registrationId` like `REG-1001`, `studentId`
  like `STU-101`, a `semester`, and 1 to 8 courses, each with `courseId` and `sectionId`.
* **Reason:** strict input keeps keys clean (for example `#` cannot appear in an id) and bounds the
  size of the Map state.
* **Implementation:** `rules.validate_request`, called by `validate_request`. A bad file is stored
  as `REJECTED` with `INVALID_REQUEST`. Without a usable id (for example malformed JSON) the record
  gets `INVALID-<hash of object key and ETag>`.
* **Limitation:** the identity in the file is trusted; there is no authentication. A rejected
  request with a valid id cannot be corrected under the same id (see 5.10).

### 5.2 What makes a student eligible?

* **Ambiguity:** "eligible" is not defined.
* **Decision:** the student exists, `status` is `ACTIVE`, the tuition balance is not above zero, and
  the requested semester equals the active semester (parameter `ActiveSemester`, `2026-FALL`).
* **Reason:** these are the facts the database holds; suspended and graduated students must not
  register, and only one registration window is open at a time.
* **Implementation:** `CheckEligibility` and `CheckTuition` in the Parallel state; either failure
  leads to `FinalizeRejection`.
* **Limitation:** any positive balance blocks registration; there are no instalment plans, holds or
  registration time slots.

### 5.3 What counts as completing a prerequisite?

* **Ambiguity:** a course may have been taken, failed or withdrawn.
* **Decision:** only history status `PASSED` counts. A prerequisite that is currently being taken
  does not.
* **Reason:** it is the only status that proves the knowledge.
* **Implementation:** `rules.has_passed`, used by `check_course`.
* **Limitation:** grades are stored but not compared with a minimum, there are no co-requisites or
  equivalent courses, and only direct prerequisites are checked.

### 5.4 Can a student retake a completed course?

* **Ambiguity:** grade improvement is not mentioned.
* **Decision:** a `PASSED` course is rejected (`ALREADY_COMPLETED`); `FAILED` or `WITHDRAWN`
  courses may be taken again.
* **Reason:** repeating a passed course would use a seat other students need.
* **Implementation:** `rules.course_rejection`.
* **Limitation:** grade-improvement retakes are not possible without changing the history record.

### 5.5 Multiple sections of the same course?

* **Ambiguity:** a request may list two sections of one course, or a section of a course the
  student already has.
* **Decision:** not allowed. In one request only the **first** listed entry of a course is
  considered and later ones get `DUPLICATE_COURSE_IN_REQUEST`, even if the first one is rejected.
  An existing enrolment in the course gives `ALREADY_ENROLLED`.
* **Reason:** a student attends one section; keeping the first choice is predictable.
* **Implementation:** `rules.build_plan`, and the `semester#courseId` sort key of Enrollments.
* **Limitation:** a second section cannot be used as a fallback, and changing section needs a drop
  operation that does not exist.

### 5.6 What if only some of the requested courses are available?

* **Ambiguity:** all-or-nothing or partial.
* **Decision:** approve the courses that pass and reject the others (`PARTIALLY_APPROVED`). A
  missing, full or blocked course never affects an unrelated one.
* **Reason:** during registration seats disappear quickly; keeping the available ones helps the
  student most.
* **Implementation:** each course is checked in its own Map iteration and reserved in its own
  transaction; `rules.overall_status` derives the status.
* **Limitation:** a student who only wants courses as a package cannot say so.

### 5.7 Two courses in the same request conflict

* **Ambiguity:** which of the two is kept.
* **Decision:** the one listed first. A conflict is the same day with intersecting times;
  back-to-back classes (one ends when the next starts) are allowed. Existing enrolments are checked
  too.
* **Reason:** file order is the only priority information the student gives.
* **Implementation:** `evaluate_plan` walks the courses in order against existing enrolments and
  courses already accepted; `enroll_course` checks again on fresh data.
* **Limitation:** travel time is ignored and there is no optimisation of the combination.

### 5.8 Which courses are chosen when the credit limit is exceeded?

* **Ambiguity:** reject everything, or choose.
* **Decision:** greedy in file order. A course that would exceed `maxCredits` is rejected, and a
  later, smaller course may still fit.
* **Reason:** it respects priority and fills the allowance.
* **Implementation:** `rules.build_plan`, re-checked in `enroll_course`.
* **Limitation:** not the combination with the most credits. In addition, if a planned course is
  lost at enrolment time (someone took the last seat), courses that the plan had rejected because
  of it are **not** reconsidered.

### 5.9 When is course capacity updated?

* **Ambiguity:** at submission, at approval, or later.
* **Decision:** at the moment of enrolment, one seat per approved course. Rejected courses never
  touch capacity.
* **Reason:** the check and the reservation must be one atomic step.
* **Implementation:** `enroll_course` runs one transaction: `enrolledCount + 1` if
  `enrolledCount < capacity`, update StudentLoads if its `version` is unchanged, and create the
  enrolment if it does not exist. The check in `check_course` is only an early read-only filter.
* **Limitation:** there is no waiting list, and seats are held while the rest of the workflow runs.

### 5.10 How are duplicate requests identified?

* **Ambiguity:** same id, same content, or same file.
* **Decision:** by `registrationId`. A second submission is ignored unless the first one ended
  `FAILED`, in which case it may be processed again.
* **Reason:** the id is the client's idempotency key. A technical failure must not block the
  student; a business decision must not be silently replaced.
* **Implementation:** `validate_request` claims the id with a conditional write (`attribute_not_exists`
  or `status = FAILED` or the same `executionArn`). Otherwise the workflow ends at
  `DuplicateIgnored`; only `duplicateAttempts` changes. The same rule covers an S3 event delivered
  twice.
* **Limitation:** content is not compared (`requestHash` is stored for auditing only), so a reused
  id with different courses is ignored too. Two different ids with the same courses are two
  requests; the second one gets `ALREADY_ENROLLED`.

### 5.11 What if registration succeeds but the notification fails?

* **Ambiguity:** undo, retry or ignore.
* **Decision:** the registration stands. The record gets `notificationStatus = FAILED` and the
  execution succeeds.
* **Reason:** a message problem must not cost the student their seat or repeat the enrolment.
* **Implementation:** `NotifyStudent` comes after `FinalizeRegistration`, has its own Retry, and its
  Catch goes to `NotificationFailed`, never back to enrolment. `notify_student` skips sending if the
  status is already `SENT`.
* **Limitation:** nothing resends a failed notification automatically. A crash between publishing
  and recording `SENT` could send the message twice.

### 5.12 Many students, one section, at the same time

* **Ambiguity:** who gets the last seat.
* **Decision:** whichever transaction commits first. Upload order gives no guarantee.
* **Reason:** the database decides atomically without a lock that could be left behind.
* **Implementation:** the capacity condition inside the transaction; the loser receives
  `SECTION_FULL`. Conflicting transactions are retried inside the function and then by Step
  Functions. See [question 8.5](#85-data-consistency-and-reliability).
* **Limitation:** not strictly first come, first served; a very popular section causes transaction
  conflicts and therefore retries.

### 5.13 Which period does the report cover?

* **Ambiguity:** last interval, last day or whole semester.
* **Decision:** cumulative for one semester (the active one by default) up to the generation time,
  with the change since the previous report.
* **Reason:** occupancy is a current total, so the request counts should use the same base; the
  difference shows recent activity.
* **Implementation:** `report_registrations` queries `semester-index`; `generate_report` compares
  with `latest.json`. An unreadable file with no semester is counted under the active semester.
* **Limitation:** not a consistent snapshot (registrations can finish while it is built, and the
  index is eventually consistent).

### 5.14 What if no requests were processed?

* **Ambiguity:** skip the report or publish an empty one.
* **Decision:** publish a normal report with zero counts and the current section occupancy.
* **Reason:** "nothing happened" is different from "the job did not run".
* **Implementation:** the report Lambdas work on empty query results; covered by
  `tests/unit/test_reporting.py`.
* **Limitation:** one report every five minutes adds files even when nothing changes; no lifecycle
  rule removes old reports.

### 5.15 Additional rule: permanent technical failure

* **Ambiguity:** some courses may already be committed when a later step fails.
* **Decision:** release everything this registration reserved, mark it `FAILED` and end the
  execution in a Fail state.
* **Reason:** the student should never be left with an unexplained half registration.
* **Implementation:** `handle_failure` stores one RegistrationItems row per requested course
  (`ROLLED_BACK`, `TECHNICAL_FAILURE`, or the business reason already found), then returns each seat
  in a transaction that also deletes the enrolment and lowers the credits, so running it twice
  releases nothing twice.
* **Limitation:** this is a saga, not one transaction: other students can briefly see the seat as
  taken. If `handle_failure` itself keeps failing, the record stays `PROCESSING` and needs manual
  repair.

## 6. Deployment and configuration

> The running reference deployment was created with the [console path](#alternative-deploy-from-the-console-only)
> below. CloudShell stayed unavailable while AWS was verifying the new account, so `deploy.sh` and
> `destroy.sh` have not been run against AWS.

Deployment runs from **AWS CloudShell** in `eu-north-1`, which already has the AWS CLI, SAM CLI,
Python and boto3. No Docker or local build is needed. The signed-in user needs permission to create
the resources in `template.yaml`, including IAM roles.

```bash
git clone https://github.com/siracc35/se4458-course-registration.git course-registration
cd course-registration
bash scripts/deploy.sh                      # or: bash scripts/deploy.sh NotificationEmail=you@example.com
AWS_REGION=eu-north-1 python3 scripts/seed.py --reset
```

`deploy.sh` runs `sam deploy` for the stack `course-registration` and prints the stack outputs
(bucket names, state machine ARNs, table names). If you give an e-mail address, confirm the SNS
subscription message.

| Template parameter | Default | Meaning |
|---|---|---|
| `ActiveSemester` | `2026-FALL` | Semester that accepts registrations |
| `EnableFaultInjection` | `true` | Honour the `simulate` field, for the demonstration only |
| `ScheduleState` | `ENABLED` | Set `DISABLED` to stop the five-minute report |
| `NotificationEmail` | empty | Optional SNS e-mail subscriber |

Submit a request:

```bash
BUCKET=$(aws cloudformation describe-stacks --stack-name course-registration --region eu-north-1 \
  --query "Stacks[0].Outputs[?OutputKey=='IncomingBucketName'].OutputValue" --output text)
aws s3 cp samples/T01_valid.json "s3://$BUCKET/incoming/"
```

### Alternative: deploy from the console only

CloudShell can be unavailable, for example while AWS is still verifying a new account. The same
stack can then be created from the console. This is how the run in
[docs/TEST_RESULTS.md](docs/TEST_RESULTS.md) was deployed.

1. Create a private S3 bucket in `eu-north-1` for the artifacts.
2. Run `python scripts/console/package.py <artifact-bucket>` and upload every file in `build/`
   except the two `.yaml` files to that bucket.
3. In CloudFormation create the stack `course-registration` from `build/course-registration.yaml`
   and tick the capability boxes.
4. Create the stack `course-registration-tools` from `build/tools.yaml`. It holds one helper Lambda
   that is not part of the application.
5. In the Lambda console test `course-registration-tools` with `{"action": "seed"}`, then
   `{"action": "run"}`. The second call runs all scenarios in about five minutes and stores the
   report in the reports bucket under `tools/`.

To stop the schedule, update the `course-registration` stack with `ScheduleState=DISABLED`. To clean
up, delete the tools stack, empty the incoming and reports buckets, delete the main stack, then
delete the artifact bucket.

**Fault injection** (used by T9 and T10): a request may contain
`"simulate": {"transientFailure": "<State>"}` (fails twice, then succeeds) or
`{"permanentFailure": "<State>", "failOnCourse": "<courseId>"}`. Supported states:
`CheckEligibility`, `CheckTuition`, `CheckCourse`, `EnrollCourse`, `FinalizeRegistration`,
`NotifyStudent`. Deploy with `EnableFaultInjection=false` outside a demonstration.

**Clean up** after use, to avoid charges:

```bash
bash scripts/deploy.sh ScheduleState=DISABLED   # only stop the schedule
bash scripts/destroy.sh                         # delete buckets, stack and Lambda log groups
```

The shared SAM deployment bucket (stack `aws-sam-cli-managed-default`) is left in place.

## 7. Testing and monitoring

* [docs/TEST_SCENARIOS.md](docs/TEST_SCENARIOS.md): T1-T13 inputs, expected results and the results
  of the **local** run.
* [docs/TEST_RESULTS.md](docs/TEST_RESULTS.md): results from the **deployed AWS stack**, generated
  by `scripts/run_scenarios.py`. Latest run (2026-12-13, `eu-north-1`): 21 of 21 scenarios passed,
  including T13 started by EventBridge Scheduler.

```bash
# Local, no AWS account needed
pip install -r tests/unit/requirements.txt -r tests/integration/requirements.txt
python -m pytest tests/unit
python -m pytest tests/integration

# Against the deployed stack (writes docs/TEST_RESULTS.md)
AWS_REGION=eu-north-1 python3 scripts/seed.py --reset
AWS_REGION=eu-north-1 python3 scripts/run_scenarios.py
```

The integration tests execute the real ASL files with [moto](https://github.com/getmoto/moto) and
call the real Lambda handlers in process. GitHub Actions runs both test suites
([.github/workflows/tests.yml](.github/workflows/tests.yml)).

**Finding and explaining a failure**

1. Step Functions console: open the state machine, pick the execution. The graph shows the failed
   state, and the *Events* view shows each attempt, the error name and the retry.
2. The input of `HandleFailure` contains `$.error` (error name and cause). Its output lists the
   released sections, and the Registrations item stores `failure`.
3. CloudWatch Logs: `/aws/lambda/course-registration-<function>`.
4. CloudWatch dashboard `course-registration-eu-north-1` (executions, Lambda errors and throttles)
   and alarms for failed registration executions, failed reporting executions and messages in the
   dead-letter queue.

### Repository layout

```text
template.yaml        SAM template (all resources)
statemachines/       the two ASL definitions
infrastructure/      readable copies of the EventBridge rule and schedule
src/                 Lambda functions and the shared layer
data/                seed data (fictional)
samples/             registration request files (T.. and extra X.. cases)
scripts/             deploy, destroy, seed, run_scenarios, console/ (deploy without a CLI)
tests/               unit and integration tests
docs/                diagram and test documents
```

## 8. Architecture and scalability questions

### 8.1 Workflow selection: why Standard?

Both workflows are Standard.

* **Reliability.** Standard Workflows run each execution exactly once. Asynchronous Express
  Workflows are at-least-once, so the same registration could run again. Our conditional writes
  would survive that, but we do not want to depend on it.
* **Observability.** Standard keeps the execution history for 90 days with a graph in the console.
  That answers "which step failed and how was it handled" directly. Express needs CloudWatch Logs.
* **Duration.** One registration takes seconds; with retries, well under the 5 minute Express limit.
  Duration alone would not rule Express out.
* **Volume.** 50,000 requests in ten minutes is possible for Standard only with the queueing and
  quota changes in 8.4.
* **Cost** is the argument for Express. Rough estimate for 50,000 registrations with 3 courses each,
  about 21 state transitions per execution, at the Stockholm list prices ($0.025 per 1,000
  transitions; Express $1.00 per million requests and $0.00001667 per GB-second), free tier
  ignored:

| | Calculation | Estimate |
|---|---|---|
| Standard | 50,000 x 21 x $0.000025 | about **$26** |
| Express (assumed 3 s at 64 MB) | 50,000 x ($0.000001 + 3 x 0.0625 x $0.00001667) | about **$0.21** |

Lambda, DynamoDB and S3 cost the same either way and together are estimated at a few dollars, so
Step Functions is the largest part of the bill with Standard. For a few registration periods a year
about $26 is acceptable for the simpler reliability and debugging. At much higher volume, the
checking part would be a good candidate for Express, with Standard kept for enrolment and
compensation.

The reporting workflow (288 runs a day, about 8 transitions) costs under $2 a month.

### 8.2 Database selection and concurrency

DynamoDB, for the reasons in [section 4.1](#41-why-dynamodb). With more concurrent Lambdas:

* There is no connection pool to run out of; each call is an independent HTTPS request.
* On-demand mode scales capacity automatically. A new on-demand table can serve about 4,000 writes
  and 12,000 reads per second at once, and grows from the traffic it has seen.
* Correctness does not depend on the number of Lambdas: seats and credits are protected by
  condition expressions inside transactions, and `StudentLoads.version` serialises writes of one
  student.
* Throttling and transaction conflicts become `TransientServiceError` or are retried in the
  function, then retried by Step Functions.
* The limit is not the table but the **key**. One partition serves about 1,000 writes per second.
  Every `semester-index` entry has the same partition key, all Sections items share the partition
  key `semester`, and a popular section is one single item.

### 8.3 Parallel and sequential operations

| Operations | How | Why |
|---|---|---|
| Eligibility and tuition | Parallel | Both only read the student and do not use each other's result |
| Course checks (section, history, prerequisite, seat) | Map, 3 at a time | Each course is independent and read-only |
| Registration counts and occupancy (report) | Parallel | Different tables, no dependency |
| Validation before everything | Sequential | Nothing may run for an invalid or duplicate request |
| Student checks before course checks | Sequential | No point checking courses for an ineligible student |
| `EvaluatePlan` after all course checks | Sequential | Timetable and credit limit depend on which **earlier** courses were accepted |
| Enrolment | Map, 1 at a time | Priority must be kept, and every course changes the same StudentLoads item |
| Finalize, then notify | Sequential | A notification must describe a saved result |

### 8.4 Scalability: 50,000 requests in ten minutes

That is about 83 requests per second on average, with higher peaks. **The current design would not
process this load within ten minutes, and some requests would fail.**

Assumptions: 3 courses per request, about 12 Lambda invocations and 21 state transitions per
registration, 100-200 ms per invocation. Quotas are the published defaults for `eu-north-1`; they
can be checked and raised in Service Quotas.

| Possible bottleneck | Demand | Limit | What happens |
|---|---|---|---|
| Lambda concurrency | about 1,000 invocations/s, so 100-200 concurrent (more with cold starts) | 1,000 by default, but new accounts can be as low as 5 | At 5, only about 2-4 registrations/s: several hours. A throttled task waits at most about 3.5 minutes in total over its 10 retries, so many executions would give up |
| Step Functions state transitions | about 1,750/s | Standard: 800/s outside the three largest regions (lower for new accounts) | Throttled; about 40 registrations/s, so roughly 20 minutes to drain |
| `StartExecution` | 83/s average | 800 burst, 150/s refill | Fine on average; peaks are retried by EventBridge for at most an hour, then go to the dead-letter queue |
| DynamoDB writes | about 2,000-2,500 write units/s (a transaction costs double) | about 4,000 for a new on-demand table | Peaks above it are throttled until it scales |
| Hot partition keys | `semester-index`, Sections `semester`, one popular section | about 1,000 writes/s per partition | Throttling and transaction conflicts, then retries |

The failure mode matters. If a task exhausts its retries because of throttling, the execution goes
to `HandleFailure`, which is itself a Lambda that can be throttled; the record can then stay
`PROCESSING` with seats held. If `ValidateRequest` gives up, no record is written at all.

**How SQS would help.** Send the EventBridge rule's events to an SQS queue instead of starting the
state machine directly, and let a small starter Lambda consume it:

* The queue absorbs the burst and keeps every request durably (up to 14 days), instead of relying
  on a one hour retry window.
* The consumer starts executions at a rate the downstream quotas can sustain (batch size and
  maximum concurrency of the event source mapping), so tasks stop competing for Lambda concurrency.
  For Standard Workflows this limits the **start rate**, so it has to be chosen from the measured
  execution time and the quotas.
* A request that cannot be started returns to the queue; repeated failures land in a dead-letter
  queue.
* Queue depth and message age show the backlog.

SQS does not make the system faster: it turns failures into waiting. To finish sooner we would also
raise the Lambda and Step Functions quotas, pre-warm the DynamoDB tables, use `courseId` in the
Sections partition key, spread the report index over several partition keys, and possibly move the
read-only part to Express. A FIFO queue grouped by student would also process one student's
requests in order, at the price of lower throughput. None of this is implemented.

### 8.5 Data consistency and reliability

**Two students want the last seat.** Both may pass `check_course`, because it only reads. In
`enroll_course` each sends a transaction containing
`ADD enrolledCount 1` with the condition `enrolledCount < capacity`. DynamoDB serialises writes to
the item, so only one condition can be true. If the two transactions collide, one is cancelled with
a transaction conflict, the function reads again and retries. The loser's transaction writes
nothing at all (no seat, no credits, no enrolment) and the course is recorded as `SECTION_FULL`.
The sample files `X01a`/`X01b` show this; the integration test forces both executions to reach the
enrolment step together.

**One student sends two requests that together exceed the limit.** Both `evaluate_plan` calls can
see the same current load. The protection is the optimistic lock on StudentLoads: each transaction
requires the `version` it read. The first commit increments it, so the second transaction is
cancelled; the function reads the new load and enrolments, checks the limit and timetable again,
and rejects the course with `CREDIT_LIMIT_EXCEEDED`. Samples `X02a`/`X02b` (limit 9, two 6-credit
courses) show this. Which of the two wins is not defined.

**Related cases.** A Lambda retried after its commit finds its own enrolment and reports success
without taking a second seat. Compensation also increments the version, so it cannot be overwritten
by a concurrent enrolment.

## 9. Cost analysis

These are estimates from list prices and free-tier allowances, not a measured bill. Check them in
AWS Billing / Cost Explorer after the demo. Prices change and differ by region.

### Platform choice

AWS was chosen because the assignment is defined on Lambda, Step Functions and EventBridge. Azure
Functions and Logic Apps were offered as an alternative for students who want to spend Azure credit.
At this project's volume the AWS cost is a few cents, so porting would save very little.

### Demo and development (a few hundred registrations, schedule switched off afterwards)

| Service | Expected use | Expected cost |
|---|---|---|
| Step Functions (Standard) | about 21 transitions per registration, 8 per report; 4,000 free per month | $0 to a few cents |
| Lambda (256 MB) | a few thousand invocations; 1 million requests and 400,000 GB-s free per month | $0 |
| DynamoDB (on-demand, 8 tables) | a few thousand small reads and writes | under $0.01 |
| S3 (incoming, reports) | small JSON, HTML and CSV files | under $0.01 |
| EventBridge rule and Scheduler | S3 events and a few hundred schedule runs | $0 |
| SNS, SQS | far below the free allowances | $0 |
| CloudWatch | 3 alarms, 1 dashboard, small logs | $0 within the free tier |

**Main risk: a schedule left on.** At `rate(5 minutes)` the reporting workflow runs 288 times a day,
about 69,000 transitions a month, which is roughly **$1.60** for Step Functions alone, and report
files keep accumulating in S3. After the demo, disable it (`bash scripts/deploy.sh
ScheduleState=DISABLED`) or remove the stack (`bash scripts/destroy.sh`). An hourly schedule in
production would be about 5,800 transitions a month.

### One registration peak (50,000 requests, 3 courses each, free tier ignored)

| Service | Assumption | Estimate |
|---|---|---|
| Step Functions | 50,000 x 21 transitions at $0.025 per 1,000 | about $26 |
| Lambda | about 600,000 invocations, 0.2 s each at 256 MB | about $1 |
| DynamoDB | about 1.5 million write units plus reads | about $1.50 |
| S3, SNS, SQS, CloudWatch logs | 50,000 uploads and notifications | under $1 |
| **Total** | | **about $30** |

Step Functions transitions dominate, so it is the first place to optimise (see the Standard versus
Express comparison in section 8.1).

## 10. Known limitations

* No authentication or authorisation: anyone who can write to the incoming bucket can register any
  student, and can use `simulate` while fault injection is enabled.
* No drop, withdrawal, section change or waiting list.
* A `registrationId` can only be reused after `FAILED`, not after `REJECTED`.
* A record can remain `PROCESSING` if the execution is stopped or `HandleFailure` cannot complete;
  there is no automatic reconciliation, and such an id is treated as a duplicate.
* If `ValidateRequest` itself fails, the failure is visible in Step Functions but may have no
  database record.
* Courses rejected because of a planned course that is later lost are not reconsidered (5.8).
* Failed notifications are not resent; the dead-letter queue has no automatic redrive.
* The semester is a single partition key in two places, which limits write scale (8.4).
* The report reads all registrations of the semester every time, so it grows with the semester.
* No state machine logging or tracing is configured; Standard execution history and Lambda logs are
  used instead.
* Times are compared as `HH:MM` text and assume zero-padded values in one time zone.
* The local tests use an emulation: IAM is not enforced there and quotas are not simulated.
