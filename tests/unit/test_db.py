"""Connecting: every network failure reaches the app as one error type."""

from __future__ import annotations

import socket
import ssl

import asyncpg
import pytest

from geoid.config import Settings
from geoid.db import _build_engine

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    ("failure", "expected"),
    [
        (ConnectionRefusedError("refused"), ConnectionRefusedError),
        (OSError("Multiple exceptions: [Errno 61] ('::1', 5432), [Errno 61]"), ConnectionError),
        (socket.gaierror(8, "name not known"), ConnectionError),
        (TimeoutError(), ConnectionError),
        (FileNotFoundError(2, "no such certificate file"), FileNotFoundError),
        (ssl.SSLCertVerificationError("certificate verify failed"), ssl.SSLCertVerificationError),
    ],
    ids=["one-address", "several-addresses", "name-lookup", "timeout", "no-file", "certificate"],
)
async def test_network_failures_while_connecting_become_connection_errors(
    monkeypatch, failure, expected
):
    async def connect(*args, **kwargs):
        raise failure

    monkeypatch.setattr(asyncpg, "connect", connect)
    engine = _build_engine(Settings())

    with pytest.raises(OSError) as raised:
        async with engine.connect():
            pass
    assert type(raised.value) is expected


async def test_missing_database_socket_is_a_connection_error():
    url = "postgresql+asyncpg://geoid:geoid@/geoid?host=/no-such-folder"
    engine = _build_engine(Settings(database_url=url))

    with pytest.raises(ConnectionError, match="FileNotFoundError"):
        async with engine.connect():
            pass
