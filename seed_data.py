"""Idempotent CLI seed script for restaurants, menu items, and optional admin user."""

from __future__ import annotations

import sys
from pathlib import Path

# Ensure project root is on sys.path when invoked directly via python scripts/seed_data.py
PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app import create_app
from app.services.seed_service import SAMPLE_RESTAURANTS, seed_sample_catalog

__all__ = ["SAMPLE_RESTAURANTS", "seed_sample_catalog", "main"]


def main() -> None:
    app = create_app()
    repos = app.extensions["repos"]
    summary = seed_sample_catalog(repos)
    print(
        f"Seed complete ({repos.backend_name} backend): "
        f"{summary['restaurants_created']} restaurants added, "
        f"{summary['items_created']} dishes added, "
        f"{summary['admin_created']} admin bootstrapped."
    )


if __name__ == "__main__":
    main()
