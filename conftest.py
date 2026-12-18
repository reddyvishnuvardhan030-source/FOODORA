"""Shared pytest fixtures."""

from __future__ import annotations

from pathlib import Path

import pytest

from app import create_app
from app.config import TestingConfig


@pytest.fixture()
def app(tmp_path: Path):
    """Create a Flask application instance backed by a temporary SQLite DB."""
    db_file = tmp_path / "test_food_delivery.db"

    class LocalTestConfig(TestingConfig):
        LOCAL_DB_PATH = str(db_file)

    flask_app = create_app(LocalTestConfig)
    yield flask_app


@pytest.fixture()
def client(app):
    """Flask test client."""
    return app.test_client()


@pytest.fixture()
def repos(app):
    """Direct access to the active repository container."""
    return app.extensions["repos"]
