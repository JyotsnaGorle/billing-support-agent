"""Shared test setup: every test gets a fresh database and a fixed "today"."""

import pytest

from data.seed import seed


@pytest.fixture(autouse=True)
def fresh_db(tmp_path, monkeypatch):
    path = seed(tmp_path / "billing.db")
    monkeypatch.setenv("BILLING_DB", str(path))
    monkeypatch.setenv("BILLING_TODAY", "2026-12-19")
    return path
