"""Wrapper used by every handler: error mapping and JSON-safe output."""
import functools
import logging
from datetime import datetime, timezone
from decimal import Decimal

from botocore.exceptions import ClientError, ConnectionError, HTTPClientError

from common.errors import TransientServiceError

logger = logging.getLogger()
logger.setLevel(logging.INFO)

TRANSIENT_ERROR_CODES = {
    "InternalError",
    "InternalServerError",
    "ProvisionedThroughputExceededException",
    "RequestLimitExceeded",
    "RequestTimeout",
    "ServiceUnavailable",
    "SlowDown",
    "Throttling",
    "ThrottlingException",
    "TransactionConflictException",
    "TransactionInProgressException",
}


def now_iso():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def to_json_safe(value):
    """DynamoDB returns numbers as Decimal, which Lambda cannot serialise."""
    if isinstance(value, dict):
        return {key: to_json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [to_json_safe(item) for item in value]
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    return value


def lambda_handler(function):
    """Turn temporary AWS errors into TransientServiceError so they are retried."""

    @functools.wraps(function)
    def wrapper(event, context):
        try:
            return to_json_safe(function(event, context))
        except ClientError as error:
            if error.response["Error"]["Code"] in TRANSIENT_ERROR_CODES:
                raise TransientServiceError(str(error)) from error
            raise
        except (ConnectionError, HTTPClientError) as error:
            raise TransientServiceError(str(error)) from error

    return wrapper
