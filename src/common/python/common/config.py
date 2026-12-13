"""Environment variables, read on demand so each function only needs its own."""
import os


def table_name(env_var):
    return os.environ[env_var]


def reports_bucket():
    return os.environ["REPORTS_BUCKET"]


def notification_topic_arn():
    return os.environ["NOTIFICATION_TOPIC_ARN"]


def active_semester():
    return os.environ.get("ACTIVE_SEMESTER", "2026-FALL")


def fault_injection_enabled():
    return os.environ.get("ENABLE_FAULT_INJECTION", "false").lower() == "true"
