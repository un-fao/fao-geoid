"""Replay a migration's own SQL inside a test transaction (never a copy of it)."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Literal

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

_VERSIONS = Path(__file__).resolve().parents[2] / "migrations" / "versions"


def _load(revision: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        f"migration_{revision}", _VERSIONS / f"{revision}.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def captured_sql(revision: str, direction: Literal["upgrade", "downgrade"]) -> list[str]:
    """The statements ``direction`` executes, captured with a recording ``op``."""
    module = _load(revision)
    statements: list[str] = []
    module.op = SimpleNamespace(execute=statements.append)
    getattr(module, direction)()
    return statements


async def replay(
    session: AsyncSession, revision: str, direction: Literal["upgrade", "downgrade"]
) -> None:
    for statement in captured_sql(revision, direction):
        await session.execute(text(statement))
