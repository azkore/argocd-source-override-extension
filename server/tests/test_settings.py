import pytest
from pydantic import ValidationError

from source_override_extension.settings import Settings


def test_ttl_bounds_reject_sub_minute_default():
    with pytest.raises(ValidationError):
        Settings(DEFAULT_TTL_SECONDS=30)


def test_ttl_bounds_reject_max_below_default():
    with pytest.raises(ValidationError):
        Settings(DEFAULT_TTL_SECONDS=3600, MAX_TTL_SECONDS=300)


def test_ttl_options_reject_malformed_values():
    with pytest.raises(ValidationError):
        Settings(TTL_OPTIONS_SECONDS="300,abc")


def test_ttl_options_reject_sub_minute_values():
    with pytest.raises(ValidationError):
        Settings(TTL_OPTIONS_SECONDS="30,300")
