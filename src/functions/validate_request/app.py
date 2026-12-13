"""Read the uploaded file, validate it and claim its registrationId."""
import hashlib
import json

from botocore.exceptions import ClientError

from common import config, rules
from common.aws import s3, table
from common.lambda_utils import lambda_handler, logger, now_iso

MAX_FILE_BYTES = 64 * 1024
SIMULATE_KEYS = ("transientFailure", "permanentFailure", "failOnCourse")


def read_request(bucket, key):
    """Return (payload, errors). A file that cannot be parsed is a rejected request."""
    response = s3().get_object(Bucket=bucket, Key=key)
    if response["ContentLength"] > MAX_FILE_BYTES:
        return {}, [rules.reason(rules.INVALID_REQUEST, "The file is too large")]
    try:
        payload = json.loads(response["Body"].read().decode("utf-8-sig"))
    except (ValueError, RecursionError):
        return {}, [rules.reason(rules.INVALID_REQUEST, "The file is not valid JSON")]
    errors = rules.validate_request(payload)
    return (payload if isinstance(payload, dict) else {}), errors


def fault_request(payload):
    """The known "simulate" settings only: nothing else from the file enters the state."""
    simulate = payload.get("simulate")
    if not config.fault_injection_enabled() or not isinstance(simulate, dict):
        return {}
    return {name: simulate[name] for name in SIMULATE_KEYS
            if isinstance(simulate.get(name), str)}


def invalid_registration_id(key, etag):
    """Stable id for a file that has no usable registrationId of its own."""
    return "INVALID-" + hashlib.sha256(f"{key}|{etag}".encode()).hexdigest()[:12]


def request_hash(payload):
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


def claim(state, source_key, digest):
    """Idempotency: only a new or previously FAILED registrationId can be processed.

    The executionArn clause lets a retry of this same task succeed.
    """
    try:
        table("REGISTRATIONS_TABLE").update_item(
            Key={"registrationId": state["registrationId"]},
            UpdateExpression=(
                "SET studentId = :student, semester = :semester, #status = :processing, "
                "receivedAt = :now, executionArn = :arn, sourceKey = :source, "
                "requestHash = :hash, rejectionReasons = :none, "
                "duplicateAttempts = if_not_exists(duplicateAttempts, :zero) "
                "REMOVE processedAt, notificationStatus, rejectedCourseCodes, failure"),
            ConditionExpression=(
                "attribute_not_exists(registrationId) OR #status = :failed "
                "OR executionArn = :arn"),
            ExpressionAttributeNames={"#status": "status"},
            ExpressionAttributeValues={
                ":student": state["studentId"], ":semester": state["semester"],
                ":processing": rules.PROCESSING, ":failed": rules.FAILED,
                ":now": now_iso(), ":arn": state["executionArn"],
                ":source": source_key, ":hash": digest, ":none": [], ":zero": 0,
            },
        )
        return True
    except ClientError as error:
        if error.response["Error"]["Code"] != "ConditionalCheckFailedException":
            raise
        return False


def count_duplicate(registration_id, execution_arn):
    """Count the attempt once, even if this task is retried."""
    try:
        table("REGISTRATIONS_TABLE").update_item(
            Key={"registrationId": registration_id},
            UpdateExpression="SET lastDuplicateArn = :arn ADD duplicateAttempts :one",
            ConditionExpression=(
                "attribute_not_exists(lastDuplicateArn) OR lastDuplicateArn <> :arn"),
            ExpressionAttributeValues={":arn": execution_arn, ":one": 1},
        )
    except ClientError as error:
        if error.response["Error"]["Code"] != "ConditionalCheckFailedException":
            raise


@lambda_handler
def handler(event, context):
    detail = event["event"]["detail"]
    key = detail["object"]["key"]
    payload, errors = read_request(detail["bucket"]["name"], key)

    registration_id = payload.get("registrationId")
    if not rules.is_valid_registration_id(registration_id):
        registration_id = invalid_registration_id(key, detail["object"].get("etag", ""))

    student_id = payload.get("studentId")
    semester = payload.get("semester")
    state = {
        "outcome": "INVALID" if errors else "VALID",
        "registrationId": registration_id,
        "studentId": student_id if isinstance(student_id, str) else "",
        # semester is an index key, so it must never be empty
        "semester": (semester if rules.is_valid_semester(semester)
                     else config.active_semester()),
        "courses": rules.parse_courses(payload),
        "rejectionReasons": errors,
        "simulate": fault_request(payload),
        "executionArn": event["executionArn"],
    }

    if not claim(state, key, request_hash(payload)):
        count_duplicate(registration_id, state["executionArn"])
        state["outcome"] = "DUPLICATE"

    logger.info("%s -> %s", registration_id, state["outcome"])
    return state
