"""Shared fixtures: an in-memory AWS account (moto) with the tables of template.yaml."""
import importlib.util
import json
import sys
from pathlib import Path

import boto3
import pytest
from moto import mock_aws

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src" / "common" / "python"))
sys.path.insert(0, str(ROOT / "src" / "functions" / "generate_report"))

from common import aws  # noqa: E402

REGION = "eu-north-1"
SEMESTER = "2026-FALL"
TABLES = {  # env var: (partition key, sort key)
    "STUDENTS_TABLE": ("studentId", None),
    "COURSES_TABLE": ("courseId", None),
    "SECTIONS_TABLE": ("semester", "sectionKey"),
    "HISTORY_TABLE": ("studentId", "courseId"),
    "REGISTRATIONS_TABLE": ("registrationId", None),
    "ITEMS_TABLE": ("registrationId", "sectionKey"),
    "ENROLLMENTS_TABLE": ("studentId", "enrollmentKey"),
    "LOADS_TABLE": ("studentId", "semester"),
}
_modules = {}


def load_function(name):
    """Every function is called app.py, so import each under its own module name."""
    if name not in _modules:
        path = ROOT / "src" / "functions" / name / "app.py"
        spec = importlib.util.spec_from_file_location(f"{name}_app", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        _modules[name] = module
    return _modules[name]


def invoke(name, event):
    """Call a handler and prove the output survives JSON serialisation."""
    return json.loads(json.dumps(load_function(name).handler(event, None)))


def _create_table(env_var, partition_key, sort_key):
    keys = [(partition_key, "HASH")] + ([(sort_key, "RANGE")] if sort_key else [])
    attributes = {name for name, _ in keys}
    arguments = {}
    if env_var == "REGISTRATIONS_TABLE":
        attributes.add("semester")
        arguments["GlobalSecondaryIndexes"] = [{
            "IndexName": "semester-index",
            "KeySchema": [{"AttributeName": "semester", "KeyType": "HASH"}],
            "Projection": {"ProjectionType": "ALL"}}]
    boto3.client("dynamodb").create_table(
        TableName=env_var.lower(),
        BillingMode="PAY_PER_REQUEST",
        KeySchema=[{"AttributeName": n, "KeyType": t} for n, t in keys],
        AttributeDefinitions=[{"AttributeName": n, "AttributeType": "S"}
                              for n in sorted(attributes)],
        **arguments)


class Database:
    """Small helpers to seed and inspect the mocked account."""

    def put(self, env_var, item):
        aws.table(env_var).put_item(Item=item)

    def get(self, env_var, **key):
        return aws.table(env_var).get_item(Key=key).get("Item")

    def all(self, env_var):
        return aws.table(env_var).scan()["Items"]

    def student(self, student_id="STU-101", status="ACTIVE", balance=0, max_credits=30):
        self.put("STUDENTS_TABLE", {"studentId": student_id, "name": "Test Student",
                                    "status": status, "tuitionBalance": balance,
                                    "maxCredits": max_credits})

    def course(self, course_id, credits=6, prerequisites=()):
        self.put("COURSES_TABLE", {"courseId": course_id, "courseName": f"Name {course_id}",
                                   "credits": credits,
                                   "prerequisites": list(prerequisites)})

    def section(self, course_id, section_id="01", day="MON", start="09:00",
                end="11:50", capacity=30, enrolled=0):
        self.put("SECTIONS_TABLE", {
            "semester": SEMESTER, "sectionKey": f"{course_id}#{section_id}",
            "courseId": course_id, "sectionId": section_id, "capacity": capacity,
            "enrolledCount": enrolled,
            "schedule": [{"day": day, "start": start, "end": end}]})

    def passed(self, student_id, course_id, status="PASSED"):
        self.put("HISTORY_TABLE", {"studentId": student_id, "courseId": course_id,
                                   "status": status})

    def registration(self, registration_id="REG-1", execution="arn:exec:1",
                     student_id="STU-101", status="PROCESSING", **extra):
        self.put("REGISTRATIONS_TABLE", {
            "registrationId": registration_id, "executionArn": execution,
            "studentId": student_id, "semester": SEMESTER, "status": status,
            "duplicateAttempts": 0, **extra})

    def seats(self, course_id, section_id="01"):
        return self.get("SECTIONS_TABLE", semester=SEMESTER,
                        sectionKey=f"{course_id}#{section_id}")["enrolledCount"]

    def load(self, student_id="STU-101"):
        return self.get("LOADS_TABLE", studentId=student_id, semester=SEMESTER)


@pytest.fixture
def db(monkeypatch):
    for name in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN"):
        monkeypatch.setenv(name, "testing")
    monkeypatch.delenv("AWS_PROFILE", raising=False)
    monkeypatch.setenv("AWS_DEFAULT_REGION", REGION)
    monkeypatch.setenv("ACTIVE_SEMESTER", SEMESTER)
    monkeypatch.setenv("ENABLE_FAULT_INJECTION", "true")
    monkeypatch.setenv("INCOMING_BUCKET", "incoming-bucket")
    monkeypatch.setenv("REPORTS_BUCKET", "reports-bucket")
    for env_var in TABLES:
        monkeypatch.setenv(env_var, env_var.lower())

    with mock_aws():
        aws.reset_clients()
        for env_var, (partition_key, sort_key) in TABLES.items():
            _create_table(env_var, partition_key, sort_key)
        for bucket in ("incoming-bucket", "reports-bucket"):
            boto3.client("s3").create_bucket(
                Bucket=bucket, CreateBucketConfiguration={"LocationConstraint": REGION})
        topic = boto3.client("sns").create_topic(Name="notifications")["TopicArn"]
        monkeypatch.setenv("NOTIFICATION_TOPIC_ARN", topic)
        yield Database()
    aws.reset_clients()


@pytest.fixture
def catalogue(db):
    """An eligible student and a few courses."""
    db.student()
    db.course("SE2226")
    db.course("SE4458", prerequisites=["SE2226"])
    db.course("SE3355", prerequisites=["SE2226"])
    db.course("ENG3001", credits=3)
    db.section("SE4458", day="MON")
    db.section("SE3355", day="TUE")
    db.section("ENG3001", day="WED")
    db.passed("STU-101", "SE2226")
    return db
