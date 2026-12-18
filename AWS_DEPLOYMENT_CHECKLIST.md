# AWS Deployment Checklist — Savorya Food Delivery Platform

Use this checklist when your authorized AWS account is ready to move Savorya from **Local SQLite Mode** (`STORAGE_BACKEND=local`) to **AWS Cloud Production Mode** (`STORAGE_BACKEND=dynamodb`).

---

## Phase 1 — IAM Least-Privilege Role Setup (Zero Static Access Keys)

- [ ] Open **AWS IAM → Policies → Create Policy (JSON)** using [deploy/iam-policy.json](iam-policy.json).
- [ ] Replace placeholders `<AWS_REGION>`, `<AWS_ACCOUNT_ID>`, `<TABLE_PREFIX>` (e.g., `Prod_` or empty string), and `<SNS_TOPIC_NAME>`.
- [ ] Name the policy **`SavoryaEC2LeastPrivilegePolicy`**.
- [ ] Create IAM Role **`SavoryaEC2Role`** with EC2 trust relationship ([deploy/iam-trust-policy.json](iam-trust-policy.json)) and attach `SavoryaEC2LeastPrivilegePolicy`.
- [ ] Verify **no** `AWS_ACCESS_KEY_ID` or `AWS_SECRET_ACCESS_KEY` strings exist in `.env`, git history, or frontend code.

---

## Phase 2 — Amazon SNS Topic & Subscriptions

- [ ] Open **Amazon SNS → Topics → Create Topic** (`Standard`, e.g., `savorya-order-updates`).
- [ ] Record the Topic ARN (`arn:aws:sns:<region>:<account-id>:<topic-name>`).
- [ ] Add required Email / SMS / SQS / Lambda subscriptions and **confirm** each subscription.
- [ ] Confirm notifications trigger cleanly for `Placed`, `Confirmed`, `Ready for Pickup`, `Out for Delivery`, `Delivered`, `Cancelled`, and `Refunded` without blocking orders if SNS temporarily errors.

---

## Phase 3 — Amazon DynamoDB Tables & Data Migration

- [ ] Ensure `STORAGE_BACKEND=dynamodb`, `AWS_REGION`, and `DYNAMODB_TABLE_PREFIX` are configured.
- [ ] Provision all **8 tables + GSIs** (`Users`, `Restaurants`, `FoodItems`, `Orders`, `Payments`, `Coupons`, `AuditLogs`, `PlatformSettings`) in `PAY_PER_REQUEST` billing mode:
  ```bash
  .venv/bin/python scripts/create_dynamodb_tables.py
  ```
- [ ] *(If migrating existing local SQLite data)* Run dry-run first, then migrate safely without modifying SQLite:
  ```bash
  .venv/bin/python scripts/migrate_sqlite_to_dynamodb.py --dry-run
  .venv/bin/python scripts/migrate_sqlite_to_dynamodb.py
  ```
- [ ] *(Fresh install only)* Seed partner kitchens & create initial Admin account:
  ```bash
  .venv/bin/python scripts/seed_data.py
  .venv/bin/python scripts/create_admin.py --email admin@yourdomain.com
  ```

---

## Phase 4 — EC2 Server, Gunicorn, Nginx & HTTPS Cutover

- [ ] Launch Ubuntu 24.04 LTS EC2 instance (`t3.small` or `t3.micro`) with Instance Profile **`SavoryaEC2Role`**.
- [ ] Restrict EC2 Security Group inbound traffic: `80` (HTTP) and `443` (HTTPS) open; `22` (SSH) limited to **My IP**.
- [ ] Install system packages (`python3-venv`, `python3-pip`, `nginx`, `certbot`, `python3-certbot-nginx`) and clone/deploy code to `/opt/savorya`.
- [ ] Create `/opt/savorya/.venv` and install pinned dependencies (`pip install -r requirements.txt`).
- [ ] Copy `deploy/.env.aws.example` to `/opt/savorya/.env` and generate unique 64-char hex keys for `SECRET_KEY` and `PAYMENT_SIGNING_SECRET`.
- [ ] Configure [deploy/food-delivery.service](food-delivery.service) (`systemd` Gunicorn service on `127.0.0.1:8000`) and enable it:
  ```bash
  sudo systemctl daemon-reload && sudo systemctl enable --now food-delivery
  ```
- [ ] Install [deploy/nginx.conf](nginx.conf), enable Certbot TLS 443 (`sudo certbot --nginx -d yourdomain.com`), set `SESSION_COOKIE_SECURE=true` and `TRUST_PROXY=true` in `.env`, and restart both `nginx` and `food-delivery`.

---

## Phase 5 — Razorpay Gateway Cutover (Test Mode First)

- [ ] Start with **Razorpay Test Keys** (`RAZORPAY_ENABLED=true`, `RAZORPAY_MODE=test`, `RAZORPAY_ALLOW_LIVE=false`, `RAZORPAY_KEY_ID=rzp_test_...`, `RAZORPAY_KEY_SECRET=...`).
- [ ] Place a real end-to-end Razorpay Test checkout order via the EC2 site and verify:
  - Backend Order ID creation
  - Signature + server-side amount verification
  - Duplicate callback idempotency
  - PDF receipt generation & download
  - Admin refund execution
- [ ] Only switch to **Live Mode** after explicit approval by updating `RAZORPAY_MODE=live`, `RAZORPAY_ALLOW_LIVE=true`, and replacing credentials with authorized `rzp_live_...` keys.

---

## Phase 6 — Live AWS Verification Sign-Off

- [ ] On the EC2 host, run the non-destructive readiness check and verify `credentials.status == "authorized"`, all 8 DynamoDB tables `"ACTIVE"`, and `sns_topic.status == "ready"`:
  ```bash
  .venv/bin/python scripts/verify_aws_readiness.py
  ```
- [ ] Verify `/health` returns `200 OK` with `"status": "healthy"`, `"backend": "dynamodb"`, `"sns_enabled": true`, and expected `"razorpay"` state.
- [ ] Verify live Customer (`/auth/login`), Employee (`/employee/login`), and Admin (`/admin/login`) workflows and inspect `journalctl -u food-delivery -n 100` for zero errors.
