"""Shared pytest fixtures keeping unit tests deterministic and zero-spend by default."""

from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def _clear_live_openai_key_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    """Prevent unit tests from accidentally calling the live OpenAI API using shell env."""
    monkeypatch.setenv("OPENAI_API_KEY", "")
    monkeypatch.setenv("ENABLE_ASTRA_ESCALATION", "false")
