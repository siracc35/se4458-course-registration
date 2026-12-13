import pytest

from local_aws import local_stack


@pytest.fixture(scope="module")
def stack():
    """One seeded application per test module; scenarios use separate students."""
    with local_stack() as application:
        yield application
