"""Shared test setup: a fresh database, a fixed "today" and a fixed policy mode."""

import pytest

from data.seed import seed


@pytest.fixture(autouse=True)
def fresh_db(tmp_path, monkeypatch):
    path = seed(tmp_path / "billing.db")
    monkeypatch.setenv("BILLING_DB", str(path))
    monkeypatch.setenv("BILLING_TODAY", "2026-12-19")
    monkeypatch.setenv("POLICY_MODE", "rag")  # tests never depend on your .env
    return path
