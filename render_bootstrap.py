"""Idempotent first-deployment bootstrapper for Render startup (DynamoDB tables + initial seed)."""

from __future__ import annotations

import sys
from pathlib import Path

from botocore.exceptions import BotoCoreError, ClientError, NoCredentialsError

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app import create_app
from app.aws.clients import create_dynamodb_client
from app.aws.dynamodb_setup import ensure_dynamodb_tables
from app.services.seed_service import bootstrap_first_deployment


def main() -> int:
    app = create_app()
    cfg = app.config
    repos = app.extensions["repos"]
    backend = str(cfg.get("STORAGE_BACKEND", "local")).strip().lower()

    if backend == "dynamodb":
        health = repos.health_check()
        if health.get("status") == "ok":
            print(f"DynamoDB tables already ACTIVE ({len(health.get('tables', {}))} tables verified).")
        elif bool(cfg.get("AUTO_CREATE_TABLES", False)):
            try:
                client = create_dynamodb_client(cfg)
                table_res = ensure_dynamodb_tables(client, cfg, wait_for_active=True)
                print(
                    f"DynamoDB tables verified (created={len(table_res['created'])}, "
                    f"existing={len(table_res['skipped'])})."
                )
            except (NoCredentialsError, ClientError, BotoCoreError) as exc:
                print(
                    f"Bootstrap failed verifying DynamoDB tables ({type(exc).__name__}). "
                    "Verify AWS credentials and IAM permissions.",
                    file=sys.stderr,
                )
                return 1
        else:
            print(
                "DynamoDB tables are not ready and AUTO_CREATE_TABLES is disabled.",
                file=sys.stderr,
            )
            return 1

    try:
        seed_res = bootstrap_first_deployment(repos, cfg)
    except Exception as exc:
        print(
            f"Bootstrap failed during initial deployment seed ({type(exc).__name__}).",
            file=sys.stderr,
        )
        return 1

    print(
        f"Render bootstrap complete (backend={repos.backend_name}, "
        f"already_seeded={seed_res['already_seeded']}, "
        f"restaurants_created={seed_res['restaurants_created']}, "
        f"items_created={seed_res['items_created']}, "
        f"admin_created={seed_res['admin_created']})."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
