"""Controlled failures to demonstrate Retry and Catch (off unless enabled)."""
from common import config
from common.errors import PermanentServiceError, TransientServiceError

TRANSIENT_FAILURES_BEFORE_SUCCESS = 2


def inject_fault(state_name, simulate, retry_count, course_id=None):
    """Raise the failure a request asks for. Call this before any write."""
    if not config.fault_injection_enabled() or not isinstance(simulate, dict):
        return

    if simulate.get("permanentFailure") == state_name:
        only_course = simulate.get("failOnCourse")
        if state_name != "EnrollCourse" or not only_course or only_course == course_id:
            raise PermanentServiceError(f"Simulated permanent failure in {state_name}")

    if (simulate.get("transientFailure") == state_name
            and retry_count < TRANSIENT_FAILURES_BEFORE_SUCCESS):
        raise TransientServiceError(
            f"Simulated temporary failure in {state_name} (attempt {retry_count + 1})")
