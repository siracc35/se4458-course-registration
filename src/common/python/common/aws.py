"""Lazily created boto3 clients, reused between warm invocations."""
from functools import lru_cache

import boto3
from botocore.config import Config

from common import config

_BOTO_CONFIG = Config(retries={"mode": "standard", "max_attempts": 3})


@lru_cache(maxsize=None)
def dynamodb():
    return boto3.resource("dynamodb", config=_BOTO_CONFIG)


@lru_cache(maxsize=None)
def s3():
    return boto3.client("s3", config=_BOTO_CONFIG)


@lru_cache(maxsize=None)
def sns():
    return boto3.client("sns", config=_BOTO_CONFIG)


def table(env_var):
    """DynamoDB table named by an environment variable such as STUDENTS_TABLE."""
    return dynamodb().Table(config.table_name(env_var))


def transact_write(operations):
    """All-or-nothing write. The resource's client accepts plain Python values."""
    dynamodb().meta.client.transact_write_items(TransactItems=operations)


def reset_clients():
    for factory in (dynamodb, s3, sns):
        factory.cache_clear()
