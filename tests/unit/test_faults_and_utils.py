from decimal import Decimal

import pytest
from botocore.exceptions import ClientError, EndpointConnectionError

from common.errors import PermanentServiceError, TransientServiceError
from common.faults import inject_fault
from common.lambda_utils import lambda_handler, to_json_safe


@pytest.fixture(autouse=True)
def enabled(monkeypatch):
    monkeypatch.setenv("ENABLE_FAULT_INJECTION", "true")


def test_transient_failure_happens_twice_then_succeeds():
    simulate = {"transientFailure": "CheckTuition"}
    for retry_count in (0, 1):
        with pytest.raises(TransientServiceError):
            inject_fault("CheckTuition", simulate, retry_count)
    inject_fault("CheckTuition", simulate, 2)
    inject_fault("CheckEligibility", simulate, 0)  # other states are unaffected


def test_permanent_failure_can_target_one_course():
    simulate = {"permanentFailure": "EnrollCourse", "failOnCourse": "B"}
    inject_fault("EnrollCourse", simulate, 0, "A")
    with pytest.raises(PermanentServiceError):
        inject_fault("EnrollCourse", simulate, 3, "B")


def test_faults_are_ignored_when_disabled(monkeypatch):
    monkeypatch.setenv("ENABLE_FAULT_INJECTION", "false")
    inject_fault("CheckTuition", {"permanentFailure": "CheckTuition"}, 0)


def test_decimals_become_json_numbers():
    assert to_json_safe({"a": [Decimal("6"), Decimal("2.5")]}) == {"a": [6, 2.5]}
    assert isinstance(to_json_safe(Decimal("6")), int)


def raising(error):
    @lambda_handler
    def handler(event, context):
        raise error

    return handler


@pytest.mark.parametrize("error", [
    ClientError({"Error": {"Code": "ThrottlingException", "Message": "slow"}}, "GetItem"),
    ClientError({"Error": {"Code": "InternalServerError", "Message": "oops"}}, "GetItem"),
    EndpointConnectionError(endpoint_url="https://example.invalid"),
])
def test_temporary_aws_errors_are_marked_for_retry(error):
    with pytest.raises(TransientServiceError):
        raising(error)({}, None)


def test_other_errors_are_not_retried():
    error = ClientError({"Error": {"Code": "AccessDeniedException", "Message": "no"}}, "Get")
    with pytest.raises(ClientError):
        raising(error)({}, None)
