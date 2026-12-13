"""Reserve one seat and its credits in a single DynamoDB transaction."""
import random
import time

from botocore.exceptions import ClientError

from common import aws, config, repository, rules
from common.errors import PermanentServiceError, TransientServiceError
from common.faults import inject_fault
from common.lambda_utils import lambda_handler, logger, now_iso

MAX_ATTEMPTS = 5
THROTTLE_CODES = {"ThrottlingError", "ProvisionedThroughputExceeded"}


def seat_update(semester, course_id, section_id):
    """Take a seat, only while one is free."""
    return {"Update": {
        "TableName": config.table_name("SECTIONS_TABLE"),
        "Key": {"semester": semester,
                "sectionKey": repository.section_key(course_id, section_id)},
        "UpdateExpression": "ADD enrolledCount :one",
        "ConditionExpression": "attribute_exists(sectionKey) AND enrolledCount < #capacity",
        "ExpressionAttributeNames": {"#capacity": "capacity"},
        "ExpressionAttributeValues": {":one": 1},
    }}


def load_update(student_id, semester, load, total_credits):
    """Optimistic lock: fails if the student's load changed since it was read."""
    values = {":credits": total_credits, ":next": 1}
    if load is None:
        condition = "attribute_not_exists(studentId)"
    elif "version" not in load:  # seeded record that was never updated
        condition = "attribute_not_exists(#version)"
    else:
        condition = "#version = :read"
        values.update({":read": load["version"], ":next": load["version"] + 1})
    return {"Update": {
        "TableName": config.table_name("LOADS_TABLE"),
        "Key": {"studentId": student_id, "semester": semester},
        "UpdateExpression": "SET registeredCredits = :credits, #version = :next",
        "ConditionExpression": condition,
        "ExpressionAttributeNames": {"#version": "version"},
        "ExpressionAttributeValues": values,
    }}


def enrolment_put(item):
    return {"Put": {
        "TableName": config.table_name("ENROLLMENTS_TABLE"),
        "Item": item,
        "ConditionExpression": "attribute_not_exists(enrollmentKey)",
    }}


def read_cancellation(error):
    """Decide what a cancelled transaction means (None: read again and retry)."""
    if error.response["Error"]["Code"] != "TransactionCanceledException":
        raise error
    # Same order as the operations: seat, student load, enrolment
    codes = [r.get("Code", "None") for r in error.response.get("CancellationReasons", [])]
    logger.info("Transaction cancelled: %s", codes)
    seat, load, enrolment = (codes + ["None"] * 3)[:3]

    if enrolment == "ConditionalCheckFailed":
        return None  # this course was enrolled meanwhile; reading again tells by whom
    if seat == "ConditionalCheckFailed":
        return rules.reason(rules.SECTION_FULL, "No seats left in this section")
    if load == "ConditionalCheckFailed" or "TransactionConflict" in codes:
        return None  # concurrent writer; try again on fresh data
    if THROTTLE_CODES.intersection(codes):
        raise TransientServiceError(f"DynamoDB throttled the transaction: {codes}")
    raise PermanentServiceError(f"Transaction failed: {codes}")


def try_reserve(registration_id, student_id, semester, course_id, section_id):
    """One attempt on fresh data.

    Returns False when the course is reserved, a rejection reason when a rule
    forbids it, or None when a concurrent change means we must read again.
    """
    # Read the load before the enrolments: any later change bumps its version.
    load = repository.get_load(student_id, semester)
    enrolments = repository.list_enrolments(student_id, semester)

    existing = next((e for e in enrolments if e["courseId"] == course_id), None)
    if existing:
        if (existing.get("registrationId") == registration_id
                and existing["sectionId"] == section_id):
            return False  # this task had already committed before being retried
        return rules.reason(rules.ALREADY_ENROLLED,
                            f"Already enrolled in {course_id} this semester")

    student = repository.get_student(student_id)
    course = repository.get_course(course_id)
    section = repository.get_section(semester, course_id, section_id)
    if student is None:
        return rules.reason(rules.STUDENT_NOT_FOUND, "Student does not exist")
    if course is None or section is None:
        return rules.reason(rules.SECTION_NOT_FOUND,
                            "Course section is not offered this semester")

    current = rules.registered_credits(load, enrolments)
    candidate = {"credits": course["credits"], "schedule": section.get("schedule", [])}
    problem = rules.timetable_or_credit_rejection(
        candidate, enrolments, current, student.get("maxCredits", 0))
    if problem:
        return problem

    item = {
        "studentId": student_id,
        "enrollmentKey": repository.enrolment_key(semester, course_id),
        "semester": semester,
        "courseId": course_id,
        "sectionId": section_id,
        "sectionKey": repository.section_key(course_id, section_id),
        "registrationId": registration_id,
        "credits": course["credits"],
        "schedule": candidate["schedule"],
        "enrolledAt": now_iso(),
    }
    try:
        aws.transact_write([
            seat_update(semester, course_id, section_id),
            load_update(student_id, semester, load, current + course["credits"]),
            enrolment_put(item),
        ])
    except ClientError as error:
        return read_cancellation(error)
    return False


def reserve(*request):
    for attempt in range(MAX_ATTEMPTS):
        outcome = try_reserve(*request)
        if outcome is not None:
            return outcome
        time.sleep(random.uniform(0, 0.05 * 2 ** attempt))  # backoff with jitter
    raise TransientServiceError("Too many concurrent updates; try again")


@lambda_handler
def handler(event, context):
    course_id, section_id = event["course"]["courseId"], event["course"]["sectionId"]
    inject_fault("EnrollCourse", event.get("simulate"), event.get("retryCount", 0), course_id)

    problem = reserve(event["registrationId"], event["studentId"], event["semester"],
                      course_id, section_id)

    logger.info("%s %s#%s: %s", event["registrationId"], course_id, section_id,
                problem["code"] if problem else "enrolled")
    return {
        "courseId": course_id,
        "sectionId": section_id,
        "order": event["course"]["order"],
        "status": rules.REJECTED if problem else rules.APPROVED,
        "reasonCode": problem["code"] if problem else None,
        "reason": problem["message"] if problem else None,
    }
