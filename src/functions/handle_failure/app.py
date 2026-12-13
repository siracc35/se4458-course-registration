"""Compensation: release what a failed registration reserved, record why every course
was not registered and mark the registration FAILED.

Safe to run any number of times: a seat is only given back in the same
transaction that deletes the enrolment it belongs to.
"""
from botocore.exceptions import ClientError

from common import aws, config, items, repository, rules
from common.errors import PermanentServiceError, TransientServiceError
from common.lambda_utils import lambda_handler, logger, now_iso

MAX_ATTEMPTS = 5


def release_operations(enrolment):
    student_id = enrolment["studentId"]
    return [
        {"Delete": {
            "TableName": config.table_name("ENROLLMENTS_TABLE"),
            "Key": {"studentId": student_id, "enrollmentKey": enrolment["enrollmentKey"]},
            "ConditionExpression": "registrationId = :registration",
            "ExpressionAttributeValues": {":registration": enrolment["registrationId"]},
        }},
        {"Update": {
            "TableName": config.table_name("SECTIONS_TABLE"),
            "Key": {"semester": enrolment["semester"],
                    "sectionKey": enrolment["sectionKey"]},
            "UpdateExpression": "ADD enrolledCount :minus",
            "ConditionExpression": "enrolledCount > :zero",
            "ExpressionAttributeValues": {":minus": -1, ":zero": 0},
        }},
        {"Update": {
            "TableName": config.table_name("LOADS_TABLE"),
            "Key": {"studentId": student_id, "semester": enrolment["semester"]},
            # the version bump makes concurrent enrolments read the load again
            "UpdateExpression": "ADD registeredCredits :minus, #version :one",
            "ConditionExpression": "attribute_exists(studentId)",
            "ExpressionAttributeNames": {"#version": "version"},
            "ExpressionAttributeValues": {":minus": -enrolment["credits"], ":one": 1},
        }},
    ]


def release(enrolment):
    for _ in range(MAX_ATTEMPTS):
        try:
            aws.transact_write(release_operations(enrolment))
            return
        except ClientError as error:
            if error.response["Error"]["Code"] != "TransactionCanceledException":
                raise
            codes = [r.get("Code") for r in error.response.get("CancellationReasons", [])]
            if codes[:1] == ["ConditionalCheckFailed"]:
                return  # already released by an earlier run
            if "ConditionalCheckFailed" in codes:
                raise PermanentServiceError(
                    f"Cannot release {enrolment['enrollmentKey']}: {codes}") from error
    raise TransientServiceError(f"Could not release {enrolment['enrollmentKey']} yet")


def rolled_back_sections(registration_id, execution_arn, enrolments):
    """Sections this execution reserved, including those an earlier run released."""
    earlier = {item["sectionKey"] for item in repository.list_items(registration_id)
               if item["reasonCode"] == rules.ROLLED_BACK
               and item.get("executionArn") == execution_arn}
    return earlier | {enrolment["sectionKey"] for enrolment in enrolments}


def failed_course_results(request, rolled_back):
    """Status and reason of every requested course of a failed registration.

    A course already rejected by a business rule keeps that reason.
    """
    decided = [check for check in request.get("courseChecks", []) if not check["eligible"]]
    decided += request.get("plan", {}).get("rejected", [])
    decided += [result for result in request.get("enrollments", [])
                if result["status"] == rules.REJECTED]
    reasons = {entry["order"]: (entry["reasonCode"], entry["reason"]) for entry in decided}

    results = []
    for course in request.get("courses", []):
        key = repository.section_key(course["courseId"], course["sectionId"])
        if course["order"] in reasons:
            code, message = reasons[course["order"]]
        elif key in rolled_back:
            code, message = rules.ROLLED_BACK, "Released after a technical failure"
        else:
            code, message = (rules.TECHNICAL_FAILURE,
                             "Not registered because of a technical failure")
        results.append({**course, "status": rules.REJECTED,
                        "reasonCode": code, "reason": message})
    return results


@lambda_handler
def handler(event, context):
    request = event["context"]
    error = request.get("error", {})
    registration_id = request.get("registrationId")
    execution_arn = request.get("executionArn")
    logger.error("Handling failure of %s: %s", registration_id, error)

    # Without an id, ValidateRequest itself failed, so nothing was reserved.
    record = repository.get_registration(registration_id) if registration_id else None
    # Never touch a registration that belongs to another execution.
    if record is None or record.get("executionArn") != execution_arn:
        return {"registrationId": registration_id, "status": "SKIPPED", "released": []}

    enrolments = []
    if record.get("studentId"):
        enrolments = [e for e in repository.list_enrolments(record["studentId"])
                      if e.get("registrationId") == registration_id]
    # Items first: if this task is retried they still say what had been reserved.
    rolled_back = rolled_back_sections(registration_id, execution_arn, enrolments)
    items.replace_items(registration_id, execution_arn,
                        failed_course_results(request, rolled_back))
    for enrolment in enrolments:
        release(enrolment)

    aws.table("REGISTRATIONS_TABLE").update_item(
        Key={"registrationId": registration_id},
        UpdateExpression=("SET #status = :failed, processedAt = :now, failure = :failure "
                          "REMOVE rejectedCourseCodes"),
        ConditionExpression="executionArn = :arn",
        ExpressionAttributeNames={"#status": "status"},
        ExpressionAttributeValues={
            ":failed": rules.FAILED, ":now": now_iso(), ":arn": execution_arn,
            ":failure": {"error": error.get("Error", "Unknown"),
                         "cause": str(error.get("Cause", ""))[:1000]},
        },
    )

    released = [enrolment["sectionKey"] for enrolment in enrolments]
    logger.info("%s marked FAILED, released %s", registration_id, released)
    return {"registrationId": registration_id, "status": rules.FAILED, "released": released}
