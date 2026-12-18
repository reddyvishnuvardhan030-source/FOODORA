"""CLI utility to securely create or promote an administrator account."""

from __future__ import annotations

import argparse
import getpass
import sys
from pathlib import Path

from werkzeug.security import generate_password_hash

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app import create_app
from app.utils.validators import validate_email, validate_password, validate_required_text


def main() -> int:
    parser = argparse.ArgumentParser(description="Create an admin user for Savorya.")
    parser.add_argument("--email", help="Administrator email address")
    parser.add_argument("--name", default="Platform Administrator", help="Administrator full name")
    parser.add_argument("--password", help="Administrator password (omit to prompt securely)")
    args = parser.parse_args()

    email_raw = args.email or input("Admin email: ").strip()
    password_raw = args.password or getpass.getpass("Admin password (min 8 chars): ")

    try:
        clean_email = validate_email(email_raw)
        clean_name = validate_required_text(args.name, "Name", min_len=2, max_len=100)
        clean_password = validate_password(password_raw, min_len=8)
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    app = create_app()
    repos = app.extensions["repos"]
    existing = repos.users.get_user_by_email(clean_email)
    if existing is not None:
        repos.users.update_user(
            existing["user_id"],
            {
                "full_name": clean_name,
                "password_hash": generate_password_hash(clean_password),
                "role": "admin",
            },
        )
        print(f"Updated existing account '{clean_email}' with admin privileges.")
        return 0

    repos.users.create_user(
        {
            "email": clean_email,
            "full_name": clean_name,
            "phone": "+1 555-0100",
            "address": "Savorya Operations HQ",
            "password_hash": generate_password_hash(clean_password),
            "role": "admin",
        }
    )
    print(f"Created admin account '{clean_email}' ({repos.backend_name} backend).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
