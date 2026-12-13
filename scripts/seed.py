"""Load the fictional seed data of data/*.json into the deployed DynamoDB tables.

Usage:
    python scripts/seed.py            # first load (refuses if data is already there)
    python scripts/seed.py --reset    # wipe every table and the reports, then reload

Table and bucket names are read from the CloudFormation outputs of the stack.
"""
import argparse
import json
import os
from collections import Counter
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

import boto3

DATA_DIR = Path(__file__).resolve().parent.parent / "data"
DEFAULT_STACK = "course-registration"
# Same default as deploy.sh. boto3 itself ignores AWS_REGION.
DEFAULT_REGION = os.environ.get("REGION") or os.environ.get("AWS_REGION") or "eu-north-1"

# Short name -> CloudFormation output that holds the table name.
TABLE_OUTPUTS = {
    "students": "StudentsTableName",
    "courses": "CoursesTableName",
    "sections": "SectionsTableName",
    "history": "HistoryTableName",
    "registrations": "RegistrationsTableName",
    "items": "ItemsTableName",
    "enrollments": "EnrollmentsTableName",
    "loads": "LoadsTableName",
}


def stack_outputs(stack_name, region=None):
    """Return the outputs of a deployed stack as a dictionary."""
    cloudformation = boto3.client("cloudformation", region_name=region)
    stack = cloudformation.describe_stacks(StackName=stack_name)["Stacks"][0]
    return {o["OutputKey"]: o["OutputValue"] for o in stack.get("Outputs", [])}


def open_tables(outputs, region=None):
    dynamodb = boto3.resource("dynamodb", region_name=region)
    return {name: dynamodb.Table(outputs[key]) for name, key in TABLE_OUTPUTS.items()}


def read_data(name):
    text = (DATA_DIR / f"{name}.json").read_text(encoding="utf-8")
    return json.loads(text, parse_float=Decimal)


def build_items():
    """Turn the data files into table items.

    enrolledCount and StudentLoads are derived from the seeded enrolments so that
    the data can never be inconsistent.
    """
    courses = {c["courseId"]: c for c in read_data("courses")}
    sections = read_data("sections")
    by_key = {(s["semester"], s["courseId"], s["sectionId"]): s for s in sections}

    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    enrollments, seats, loads = [], Counter(), Counter()
    for row in read_data("enrollments"):
        semester, course_id, section_id = row["semester"], row["courseId"], row["sectionId"]
        section = by_key[(semester, course_id, section_id)]
        credits = courses[course_id]["credits"]
        section_key = f"{course_id}#{section_id}"
        enrollments.append({
            **row,
            "enrollmentKey": f"{semester}#{course_id}",
            "sectionKey": section_key,
            "registrationId": "SEED",
            "credits": credits,
            "schedule": section["schedule"],
            "enrolledAt": now,
        })
        seats[(semester, section_key)] += 1
        loads[(row["studentId"], semester)] += credits

    for section in sections:
        section["sectionKey"] = f"{section['courseId']}#{section['sectionId']}"
        section["enrolledCount"] = seats[(section["semester"], section["sectionKey"])]

    return {
        "students": read_data("students"),
        "courses": list(courses.values()),
        "sections": sections,
        "history": read_data("academic_history"),
        "enrollments": enrollments,
        "loads": [
            {"studentId": student, "semester": semester, "registeredCredits": credits, "version": 1}
            for (student, semester), credits in loads.items()
        ],
    }


def wipe_table(table):
    keys = [k["AttributeName"] for k in table.key_schema]
    names = {f"#k{i}": key for i, key in enumerate(keys)}
    scan = {"ProjectionExpression": ", ".join(names), "ExpressionAttributeNames": names,
            "ConsistentRead": True}
    while True:
        page = table.scan(**scan)
        with table.batch_writer() as batch:
            for item in page["Items"]:
                batch.delete_item(Key={key: item[key] for key in keys})
        if "LastEvaluatedKey" not in page:
            return
        scan["ExclusiveStartKey"] = page["LastEvaluatedKey"]


def wipe_reports(bucket_name, region=None):
    bucket = boto3.resource("s3", region_name=region).Bucket(bucket_name)
    bucket.objects.filter(Prefix="reports/").delete()


def load(tables):
    for name, items in build_items().items():
        with tables[name].batch_writer() as batch:
            for item in items:
                batch.put_item(Item=item)
        print(f"  {name:<12} {len(items):>3} items")


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--stack", default=DEFAULT_STACK)
    parser.add_argument("--region", default=DEFAULT_REGION)
    parser.add_argument("--reset", action="store_true", help="wipe all tables and reports first")
    args = parser.parse_args()

    outputs = stack_outputs(args.stack, args.region)
    tables = open_tables(outputs, args.region)

    if args.reset:
        print("Wiping tables and reports ...")
        for table in tables.values():
            wipe_table(table)
        wipe_reports(outputs["ReportsBucketName"], args.region)
    elif tables["students"].scan(Limit=1)["Items"]:
        raise SystemExit("The tables already contain data. Run again with --reset.")

    print("Loading seed data ...")
    load(tables)
    print("Done.")


if __name__ == "__main__":
    main()
