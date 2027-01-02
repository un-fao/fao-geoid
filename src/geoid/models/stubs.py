"""Stubbed table (a HINGE seam, not yet implemented).

``authority_assertion`` — a claim of authority *over* a place, append-only by
design (not yet trigger-enforced), never a mutable column *on* the place. This is
the architectural answer to "anonymous yet authority-tracked"; the seam is still
load-bearing in the provenance design.

The table exists (so links and queries are forward-compatible) but carries no
behaviour yet.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import DateTime, String, text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from geoid.db import Base


class AuthorityAssertion(Base):
    __tablename__ = "authority_assertion"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    geoid: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    asserted_by: Mapped[str | None] = mapped_column(String, nullable=True)
    authority_type: Mapped[str | None] = mapped_column(String, nullable=True)
    claim: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
