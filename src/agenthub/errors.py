"""Structured domain exception for AgentHub Core."""
from __future__ import annotations

from typing import Any


class HubError(RuntimeError):
    """Domain or input error carrying a stable error code, message, and optional hint."""

    def __init__(
        self,
        code: str,
        message: str | None = None,
        details: dict[str, Any] | None = None,
        *,
        hint: str | None = None,
    ) -> None:
        if message is None:
            code, message = "domain.error", code
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details or {}
        self.hint = hint
