"""Run the test scenarios against the deployed stack and write docs/TEST_RESULTS.md.

Usage:
    python scripts/seed.py --reset
    python scripts/run_scenarios.py                 # all scenarios, one after another
    python scripts/run_scenarios.py --only T1 T9    # a few of them
    python scripts/run_scenarios.py --start-report  # T13: do not wait for the scheduler

Every request file is uploaded to s3://<incoming>/incoming/, so the workflow is
started by the S3 event exactly as in production. Results are read back from
Step Functions, DynamoDB and S3.
"""
import argparse
import json
import time
import uuid
from collections import Counter
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path

import boto3
from boto3.dynamodb.conditions import Key

from scenarios import REPORT_SCENARIO, SCENARIOS
from seed import DEFAULT_REGION, DEFAULT_STACK, open_tables, read_data, stack_outputs

ROOT = Path(__file__).resolve().parent.parent
SAMPLES = ROOT / "samples"
RESULTS_FILE = ROOT / "docs" / "TEST_RESULTS.md"
SEMESTER = "2026-FALL"


class Stack:
    """The deployed application, seen from the outside."""

    def __init__(self, outputs, region=None):
        self.outputs = outputs
        self.tables = open_tables(outputs, region)
        self.s3 = boto3.client("s3", region_name=region)
        self.sfn = boto3.client("stepfunctions", region_name=region)
        self.machine = outputs["RegistrationStateMachineArn"]
        self._inputs = {}  # execution ARN -> object key that started it

    # -- trigger and wait -------------------------------------------------
    def upload(self, key, body):
        self.s3.put_object(Bucket=self.outputs["IncomingBucketName"], Key=key,
                           Body=body, ContentType="application/json")

    def find_execution(self, key, timeout=120):
        """Return the ARN of the execution that the upload of `key` started."""
        deadline = time.time() + timeout
        while time.time() < deadline:
            page = self.sfn.list_executions(stateMachineArn=self.machine, maxResults=20)
            for execution in page["executions"]:
                arn = execution["executionArn"]
                if arn not in self._inputs:
                    described = self.sfn.describe_execution(executionArn=arn)
                    event = json.loads(described["input"])
                    self._inputs[arn] = event.get("detail", {}).get("object", {}).get("key")
                if self._inputs[arn] == key:
                    return arn
            time.sleep(2)
        raise TimeoutError(f"no execution was started for {key}; check the EventBridge rule")

    def wait(self, arn, timeout=300):
        deadline = time.time() + timeout
        while time.time() < deadline:
            described = self.sfn.describe_execution(executionArn=arn)
            if described["status"] != "RUNNING":
                return described
            time.sleep(1)
        raise TimeoutError(f"execution still running: {arn}")

    def history(self, arn):
        events, token = [], {}
        while True:
            page = self.sfn.get_execution_history(executionArn=arn, maxResults=1000, **token)
            events += page["events"]
            if not page.get("nextToken"):
                return History(events)
            token = {"nextToken": page["nextToken"]}

    # -- reporting ---------------------------------------------------------
    def scheduled_report_run(self, since, timeout=420):
        """Wait for a reporting execution that EventBridge Scheduler started."""
        machine = self.outputs["ReportingStateMachineArn"]
        deadline = time.time() + timeout
        while time.time() < deadline:
            page = self.sfn.list_executions(stateMachineArn=machine, maxResults=20)
            for execution in page["executions"]:
                if execution["startDate"] > since and not execution["name"].startswith("manual-"):
                    return self.wait(execution["executionArn"])
            time.sleep(10)
        raise SystemExit("No scheduled report within 7 minutes. Is ScheduleState ENABLED? "
                         "(or use --start-report)")

    def manual_report_run(self):
        arn = self.sfn.start_execution(
            stateMachineArn=self.outputs["ReportingStateMachineArn"],
            name=f"manual-{uuid.uuid4().hex[:8]}", input="{}")["executionArn"]
        return self.wait(arn)

    def read_report(self, key):
        bucket = self.outputs["ReportsBucketName"]
        return self.s3.get_object(Bucket=bucket, Key=key)["Body"].read().decode("utf-8")

    # -- database ----------------------------------------------------------
    def scan(self, table):
        items, start = [], {}
        while True:
            page = self.tables[table].scan(ConsistentRead=True, **start)
            items += page["Items"]
            if "LastEvaluatedKey" not in page:
                return items
            start = {"ExclusiveStartKey": page["LastEvaluatedKey"]}

    def registration(self, registration_id):
        key = {"registrationId": registration_id}
        return self.tables["registrations"].get_item(Key=key, ConsistentRead=True).get("Item")

    def items_of(self, registration_id):
        return self.tables["items"].query(
            KeyConditionExpression=Key("registrationId").eq(registration_id),
            ConsistentRead=True)["Items"]

    def snapshot(self):
        sections = {s["sectionKey"]: s for s in self.scan("sections") if s["semester"] == SEMESTER}
        enrollments = {(e["studentId"], e["sectionKey"]): e for e in self.scan("enrollments")}
        loads = {(l["studentId"], l["semester"]): int(l["registeredCredits"])
                 for l in self.scan("loads")}
        return sections, enrollments, loads


class History:
    """The parts of an execution history that the tests care about."""

    def __init__(self, events):
        by_id = {e["id"]: e for e in events}
        self.entered, self.succeeded, self.failures = [], Counter(), Counter()
        self.compensation = None
        for event in events:
            kind = event["type"]
            if "stateEnteredEventDetails" in event:
                self.entered.append(event["stateEnteredEventDetails"]["name"])
            elif kind in ("LambdaFunctionSucceeded", "TaskSucceeded"):
                self.succeeded[self._state_of(event, by_id)] += 1
            elif kind in ("LambdaFunctionFailed", "TaskFailed", "LambdaFunctionTimedOut"):
                detail = next((v for k, v in event.items() if k.endswith("EventDetails")), {})
                self.failures[(self._state_of(event, by_id), detail.get("error"))] += 1
            exited = event.get("stateExitedEventDetails")
            if exited and exited["name"] == "HandleFailure":
                self.compensation = json.loads(exited["output"]).get("compensation")

    @staticmethod
    def _state_of(event, by_id):
        while event and "stateEnteredEventDetails" not in event:
            event = by_id.get(event.get("previousEventId"))
        return event["stateEnteredEventDetails"]["name"] if event else "?"

    def failure_text(self):
        return ", ".join(f"{state}: {error} x{count}"
                         for (state, error), count in self.failures.items()) or "none"


class Checks:
    """A list of (description, expected, actual, passed) rows."""

    def __init__(self):
        self.rows = []

    def equal(self, what, expected, actual):
        self.rows.append((what, expected, actual, expected == actual))

    @property
    def passed(self):
        return all(row[3] for row in self.rows)


# -- additional checks named in scenarios.py ---------------------------------
def parallel_checks(c, runs):
    entered = runs[0]["history"].entered
    c.equal("Parallel branches executed", True,
            {"CheckEligibility", "CheckTuition"} <= set(entered))


def all_courses_evaluated(c, runs):
    c.equal("CheckCourse iterations", len(runs[0]["request"]["courses"]),
            runs[0]["history"].entered.count("CheckCourse"))


def retried_check_tuition(c, runs):
    history = runs[0]["history"]
    c.equal("Failed CheckTuition attempts", 2,
            history.failures[("CheckTuition", "TransientServiceError")])
    c.equal("CheckTuition finally succeeded", 1, history.succeeded["CheckTuition"])


def retried_enroll_course(c, runs):
    history = runs[0]["history"]
    courses = len(runs[0]["request"]["courses"])
    c.equal("Failed EnrollCourse attempts", 2 * courses,
            history.failures[("EnrollCourse", "TransientServiceError")])
    c.equal("Successful EnrollCourse calls", courses, history.succeeded["EnrollCourse"])


def compensated(c, runs):
    history = runs[0]["history"]
    c.equal("Courses committed before the failure", 1, history.succeeded["EnrollCourse"])
    c.equal("EnrollCourse failed permanently", True,
            history.failures[("EnrollCourse", "PermanentServiceError")] >= 1)
    c.equal("HandleFailure (compensation) executed", True, "HandleFailure" in history.entered)
    c.equal("Status and reason stored per course",
            {"SE4458#01": "ROLLED_BACK", "SE4402#01": "TECHNICAL_FAILURE"},
            {item["sectionKey"]: item.get("reasonCode") for item in runs[0]["items"]})


def duplicate_counted(c, runs):
    first, second = runs[0]["record"], runs[1]["record"]
    c.equal("duplicateAttempts", 1, int(second.get("duplicateAttempts", 0)))
    unchanged = [k for k in ("status", "processedAt", "executionArn", "sourceKey")
                 if first.get(k) == second.get(k)]
    c.equal("Original record fields unchanged", 4, len(unchanged))


def enrolled_once(c, runs):
    c.equal("EnrollCourse calls", 1, runs[0]["history"].succeeded["EnrollCourse"])


EXTRA_CHECKS = {f.__name__: f for f in (
    parallel_checks, all_courses_evaluated, retried_check_tuition, retried_enroll_course,
    compensated, duplicate_counted, enrolled_once)}


# -- running one scenario ------------------------------------------------------
def read_sample(name):
    text = (SAMPLES / f"{name}.json").read_text(encoding="utf-8")
    try:
        return text, json.loads(text)
    except json.JSONDecodeError:
        return text, None


def submit(stack, sample):
    text, request = read_sample(sample)
    key = f"incoming/{sample}-{uuid.uuid4().hex[:8]}.json"
    stack.upload(key, text.encode("utf-8"))
    return {"sample": sample, "text": text, "request": request, "key": key}


def collect(stack, run):
    """Wait for the execution of one upload and read what it left behind."""
    arn = stack.find_execution(run["key"])
    execution = stack.wait(arn)
    if run["request"] is None:  # malformed file: the id is derived by the system
        record = next((r for r in stack.scan("registrations")
                       if r.get("sourceKey") == run["key"]), None)
        registration_id = record["registrationId"] if record else None
    else:
        registration_id = run["request"]["registrationId"]
        record = stack.registration(registration_id)
    run.update(arn=arn, execution=execution, history=stack.history(arn),
               registration_id=registration_id, record=record or {},
               items=stack.items_of(registration_id) if registration_id else [])
    return run


def resolve_either_order(uploads, runs):
    """Two concurrent requests: give the APPROVED expectation to whoever won."""
    winner, loser = uploads
    if runs[0]["record"].get("status") != "APPROVED":
        key_a, key_b = next(iter(winner.items)), next(iter(loser.items))
        code = loser.items[key_b]
        return (replace(loser, sample=winner.sample, items={key_a: code}),
                replace(winner, sample=loser.sample, items={key_b: None}))
    return uploads


def check_upload(c, expected, run, show_record):
    label = expected.sample
    history, record = run["history"], run["record"]
    c.equal(f"{label}: execution status", expected.execution, run["execution"]["status"])
    c.equal(f"{label}: final state", expected.end_state,
            history.entered[-1] if history.entered else None)
    if not show_record:  # ignored duplicate: the record belongs to the first upload
        return
    c.equal(f"{label}: registration status", expected.status, record.get("status"))
    if expected.status == "INVALID" or run["request"] is None:
        c.equal(f"{label}: INVALID- id", True, str(run["registration_id"]).startswith("INVALID-"))

    approved = {i["sectionKey"] for i in run["items"] if i["status"] == "APPROVED"}
    if expected.reasons or expected.status == "FAILED":
        codes = {r["code"] for r in record.get("rejectionReasons", [])}
        for code in expected.reasons:
            c.equal(f"{label}: rejection reason {code}", True, code in codes)
        c.equal(f"{label}: approved items", [], sorted(approved))
    else:
        actual = {i["sectionKey"]: None if i["status"] == "APPROVED" else i.get("reasonCode")
                  for i in run["items"]}
        c.equal(f"{label}: course results", expected.items, actual)
    if expected.notification:
        c.equal(f"{label}: notificationStatus", expected.notification,
                record.get("notificationStatus"))


def check_database(c, uploads, runs, before, after):
    """Seats, enrolment rows and credit totals changed exactly as expected."""
    sections_before, enrolled_before, loads_before = before
    sections_after, enrolled_after, loads_after = after
    credits = {course["courseId"]: int(course["credits"]) for course in read_data("courses")}

    new_rows = set()
    for expected, run in zip(uploads, runs):
        if expected.status in ("APPROVED", "PARTIALLY_APPROVED") \
                and expected.end_state != "DuplicateIgnored":
            student = run["request"]["studentId"]
            new_rows |= {(student, key) for key, code in expected.items.items() if code is None}

    c.equal("Enrolments added", sorted(new_rows),
            sorted(set(enrolled_after) - set(enrolled_before)))
    c.equal("Enrolments removed", [], sorted(set(enrolled_before) - set(enrolled_after)))

    seats = Counter(section for _, section in new_rows)
    changed = {key: int(sections_after[key]["enrolledCount"] - item["enrolledCount"])
               for key, item in sections_before.items()
               if sections_after[key]["enrolledCount"] != item["enrolledCount"]}
    c.equal("enrolledCount changes", dict(sorted(seats.items())), dict(sorted(changed.items())))

    expected_credits = Counter()
    for student, section in new_rows:
        expected_credits[student] += credits[section.split("#")[0]]
    actual_credits = Counter({
        student: value - loads_before.get((student, semester), 0)
        for (student, semester), value in loads_after.items()
        if value != loads_before.get((student, semester), 0)})
    c.equal("Registered credits changes", dict(sorted(expected_credits.items())),
            dict(sorted(actual_credits.items())))

    rows_per_section = Counter(section for _, section in enrolled_after)
    wrong = [key for key, s in sections_after.items()
             if s["enrolledCount"] != rows_per_section[key] or s["enrolledCount"] > s["capacity"]]
    c.equal("Sections whose seat count is inconsistent or over capacity", [], wrong)


def run_scenario(stack, scenario):
    checks = Checks()
    before = stack.snapshot()
    if scenario.concurrent:
        pending = [submit(stack, u.sample) for u in scenario.uploads]
        runs = [collect(stack, run) for run in pending]
    else:
        runs = [collect(stack, submit(stack, u.sample)) for u in scenario.uploads]
    after = stack.snapshot()

    uploads = scenario.uploads
    if scenario.either_order:
        uploads = resolve_either_order(uploads, runs)
    for expected, run in zip(uploads, runs):
        check_upload(checks, expected, run, expected.end_state != "DuplicateIgnored")
    check_database(checks, uploads, runs, before, after)
    for name in scenario.checks:
        EXTRA_CHECKS[name](checks, runs)
    return {"scenario": scenario, "checks": checks, "runs": runs}


def require_clean_state(stack, scenarios):
    wanted = {read_sample(u.sample)[1]["registrationId"]
              for s in scenarios for u in s.uploads if read_sample(u.sample)[1]}
    used = [r for r in sorted(wanted) if stack.registration(r)]
    if used:
        raise SystemExit(f"Registrations already exist ({', '.join(used[:5])} ...). "
                         "Run: python scripts/seed.py --reset")


# -- T13: the scheduled report -------------------------------------------------
def run_report_scenario(stack, manual=False):
    checks = Checks()
    since = datetime.now(timezone.utc)
    execution = stack.manual_report_run() if manual else stack.scheduled_report_run(since)
    checks.equal("Reporting execution status", "SUCCEEDED", execution["status"])
    result = {"scenario": REPORT_SCENARIO, "checks": checks, "runs": []}
    if execution["status"] != "SUCCEEDED":
        return result

    keys = json.loads(execution["output"])["report"]["keys"]
    checks.equal("Report files", [".json", ".html", ".csv", ".json"],
                 [Path(key).suffix for key in keys])
    files = {key: stack.read_report(key) for key in keys}
    report = json.loads(files[keys[0]])
    check_report(checks, stack, report)

    trigger = "started manually (--start-report)" if manual else "started by the scheduler"
    result["extra"] = [
        f"Input: `{execution['input']}` ({trigger})", "",
        "Files: " + ", ".join(f"`{key}`" for key in keys), "",
        "```json", json.dumps({k: v for k, v in report.items() if k != "occupancy"}, indent=2),
        "```", "",
        "| Section | Enrolled | Capacity | Remaining | Occupancy % |", "|---|---|---|---|---|",
        *(f"| {s['courseId']}#{s['sectionId']} | {s['enrolled']} | {s['capacity']} | "
          f"{s['remaining']} | {s['occupancyPercent']} |"
          for s in report["occupancy"]["sections"]), "",
        f"Full sections: {', '.join(report['occupancy']['fullSections']) or 'none'}", ""]
    return result


def check_report(c, stack, report):
    """Compare the report with figures recomputed here from the tables."""
    records = [r for r in stack.scan("registrations") if r.get("semester") == SEMESTER]
    status = Counter(r["status"] for r in records)
    expected = {
        "totalProcessed": len(records) - status["PROCESSING"],
        "approved": status["APPROVED"],
        "partiallyApproved": status["PARTIALLY_APPROVED"],
        "rejected": status["REJECTED"],
        "failed": status["FAILED"],
        "duplicateAttempts": sum(int(r.get("duplicateAttempts", 0)) for r in records),
    }
    for name, value in expected.items():
        c.equal(f"Report {name}", value, report["registrations"].get(name))

    sections, _, _ = stack.snapshot()
    wanted = {key: (int(s["enrolledCount"]), int(s["capacity"] - s["enrolledCount"]),
                    round(int(s["enrolledCount"]) * 100 / int(s["capacity"]), 1))
              for key, s in sections.items()}
    reported = {f"{s['courseId']}#{s['sectionId']}":
                (s["enrolled"], s["remaining"], s["occupancyPercent"])
                for s in report["occupancy"]["sections"]}
    c.equal("Sections with wrong enrolled/remaining/occupancy", [],
            sorted(k for k in wanted.keys() | reported.keys() if wanted.get(k) != reported.get(k)))
    c.equal("Full sections", sorted(k for k, v in wanted.items() if v[1] == 0),
            sorted(report["occupancy"]["fullSections"]))
    c.equal("Report has a generation timestamp", True, bool(report.get("generatedAt")))


# -- report -------------------------------------------------------------------
def describe_run(run):
    record = run["record"]
    lines = [f"Upload `samples/{run['sample']}.json` as `{run['key']}`", "",
             "```json", run["text"].strip(), "```", "",
             f"- Execution: **{run['execution']['status']}**, final state "
             f"`{run['history'].entered[-1]}`",
             f"- Registration `{run['registration_id']}`: **{record.get('status')}**"
             f" (notification {record.get('notificationStatus', '-')},"
             f" duplicate attempts {record.get('duplicateAttempts', 0)})"]
    for item in run["items"]:
        reason = f" - {item.get('reasonCode')}" if item.get("reasonCode") else ""
        lines.append(f"  - {item['sectionKey']}: {item['status']}{reason}")
    for reason in record.get("rejectionReasons", []):
        lines.append(f"  - request reason: {reason['code']} - {reason.get('message', '')}")
    lines.append(f"- Failed task attempts: {run['history'].failure_text()}")
    if run["history"].compensation:
        lines.append(f"- Compensation result: `{json.dumps(run['history'].compensation)}`")
    return lines + [""]


def cell(value):
    return str(value).replace("|", "\\|")


def write_results(results, path, target):
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    passed = sum(r["checks"].passed for r in results)
    lines = ["# Test results", "",
             f"Generated by `scripts/run_scenarios.py` on {now} against {target}.",
             f"**{passed} of {len(results)} scenarios passed.**", "",
             "| Test | Scenario | Expected result | Result |", "|---|---|---|---|"]
    for r in results:
        s = r["scenario"]
        lines.append(f"| {s.test_id} | {s.title} | {cell(s.expected)} | "
                     f"{'PASS' if r['checks'].passed else 'FAIL'} |")
    for r in results:
        s = r["scenario"]
        lines += ["", f"## {s.test_id} - {s.title}", "", f"**Expected:** {s.expected}", "",
                  "### Input and actual result", ""]
        for run in r["runs"]:
            lines += describe_run(run)
        lines += r.get("extra", [])
        lines += ["### Checks", "", "| Check | Expected | Actual | OK |", "|---|---|---|---|"]
        lines += [f"| {cell(what)} | {cell(expected)} | {cell(actual)} | {'yes' if ok else 'NO'} |"
                  for what, expected, actual, ok in r["checks"].rows]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")


def print_result(result):
    checks = result["checks"]
    print(f"{result['scenario'].test_id:<4} {'PASS' if checks.passed else 'FAIL'}  "
          f"{result['scenario'].title}")
    for what, expected, actual, ok in checks.rows:
        if not ok:
            print(f"       {what}: expected {expected!r}, got {actual!r}")


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--stack", default=DEFAULT_STACK)
    parser.add_argument("--region", default=DEFAULT_REGION)
    parser.add_argument("--only", nargs="+", metavar="TEST", help="test ids, for example T1 T13")
    parser.add_argument("--output", type=Path, default=RESULTS_FILE)
    parser.add_argument("--start-report", action="store_true",
                        help="start the reporting workflow instead of waiting for the scheduler")
    args = parser.parse_args()

    stack = Stack(stack_outputs(args.stack, args.region), args.region)
    selected = [s for s in SCENARIOS if not args.only or s.test_id in args.only]
    require_clean_state(stack, selected)

    results = []
    for scenario in selected:  # one at a time: the Lambda concurrency quota may be small
        results.append(run_scenario(stack, scenario))
        print_result(results[-1])
    if not args.only or "T13" in args.only:
        print("T13  waiting for the report ...")
        results.append(run_report_scenario(stack, manual=args.start_report))
        print_result(results[-1])

    write_results(results, args.output, f"the deployed stack `{args.stack}`")
    print(f"Results written to {args.output}")
    raise SystemExit(0 if all(r["checks"].passed for r in results) else 1)


if __name__ == "__main__":
    main()
