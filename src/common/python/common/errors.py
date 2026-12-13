"""Failure types. Step Functions matches them by class name, so do not rename."""


class TransientServiceError(Exception):
    """A temporary problem: the state machine retries the task."""


class PermanentServiceError(Exception):
    """A problem that retrying cannot fix: the state machine compensates."""
