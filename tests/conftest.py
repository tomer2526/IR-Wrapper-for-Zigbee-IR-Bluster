"""Shared fixtures."""

import pytest


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    """Load custom_components from this repository."""
    yield


@pytest.fixture
def expected_lingering_timers() -> bool:
    """The MQTT test client leaves a periodic timer running; that is expected."""
    return True
