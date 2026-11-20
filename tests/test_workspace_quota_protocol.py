"""Storage quota wire code, user guidance, and device naming during pairing."""

from __future__ import annotations

import pytest

from aikito.remote_cli import _explain_remote_error
from aikito.workspace.remote_pairing import _device_name
from aikito.workspace.remote_protocol import (
    ERROR_CODES,
    ERROR_EXCEPTIONS,
    ERROR_MESSAGES,
    QUOTA_EXCEEDED,
    Operation,
    decode_response,
    encode_error,
    error_code_for,
)
from aikito.workspace.remote_store import QuotaExceeded, StoreError


def test_quota_rejection_is_a_definite_coded_error():
    response = decode_response(encode_error(Operation.COMMIT, QUOTA_EXCEEDED))

    assert response.ok is False
    assert response.error_code == QUOTA_EXCEEDED
    assert QUOTA_EXCEEDED in ERROR_CODES
    assert ERROR_EXCEPTIONS[QUOTA_EXCEEDED] is QuotaExceeded
    assert issubclass(QuotaExceeded, StoreError)
    assert ERROR_MESSAGES[QUOTA_EXCEEDED] == "Storage quota exceeded"
    assert error_code_for(QuotaExceeded("rejected"), Operation.COMMIT) == QUOTA_EXCEEDED


def test_quota_error_tells_the_user_what_to_do():
    message = _explain_remote_error(QuotaExceeded("rejected"))

    assert "plan limit" in message
    assert "Remove content or upgrade the plan" in message


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Laptop", "Laptop"),
        ("  padded name  ", "padded name"),
        ("bad\nname\x00", "badname"),
        ("", "Device"),
        ("x" * 80, "x" * 64),
    ],
)
def test_device_name_is_sanitized_for_the_service(monkeypatch, raw, expected):
    monkeypatch.setattr("socket.gethostname", lambda: raw)

    name = _device_name()

    assert name == expected
    assert len(name) <= 64
    assert name.isprintable()
