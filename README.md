# Savorya — Enterprise Cloud Food Delivery Platform

A modular, enterprise-style online food delivery platform built with **Python Flask**, **Bootstrap 5**, **Amazon DynamoDB**, **Amazon SNS**, **AWS IAM**, and **AWS EC2**, featuring three strictly separated user roles (**Customer**, **Employee**, **Admin**), a **Sandbox HMAC-verified Payment Workflow**, and automated **PDF Receipt Generation**.

---

## 1. Architecture & Technology Stack

- **Frontend:** HTML5, CSS3 (custom enterprise SaaS design system), ES6+ JavaScript, Bootstrap 5, Chart.js
- **Backend:** Python 3.11+ / Flask Application Factory (`create_app`), modular Blueprints (`main`, `auth`, `cart`, `orders`, `employee`, `admin`), Repository + Service Layer pattern, `Flask-WTF` CSRF protection, sliding-window rate limiting (`429`)
- **Role-Based Access Control (Backend-Enforced):**
  - **Customer (`/auth/login`):** Browse restaurants, manage saved addresses, upload profile photo, save favorites, apply coupons, place orders, pay via Cash on Delivery or Sandbox Online Payment, track real-time fulfillment status, view & download PDF receipts.
  - **Employee (`/employee/login`):** Dedicated staff portal scoped to assigned restaurant (or platform-wide dispatch), view menu (read-only), accept/prepare/dispatch/deliver assigned orders via role-constrained status transitions, edit limited personal profile fields. Strictly blocked from modifying prices, menu items, discounts, financial settings, or employee accounts.
  - **Admin (`/admin/login`):** Full catalog & pricing CRUD (restaurants, dishes, regular & discounted prices, prep times, featured flags, uploaded images, categories), coupons & tax/delivery fee settings, employee & customer account management, order assignment, refunds (`Refund Pending` / `Refunded`), real DB analytics charts, and immutable audit logs.
- **Storage Abstraction (`STORAGE_BACKEND`):**
  - `local` — persistent SQLite database (`instance/food_delivery.db`) with automatic schema column migrations
  - `dynamodb` — Amazon DynamoDB via `boto3` across **8 tables** (`Users`, `Restaurants`, `FoodItems`, `Orders`, `Payments`, `Coupons`, `AuditLogs`, `PlatformSettings`) with targeted GSIs
- **Payments & PDF Receipts:**
  - Supports **Cash on Delivery** and **Sandbox Online Payment (Test Gateway)** using server-side amount verification and HMAC-SHA256 signatures (no card numbers or CVVs are stored)
  - Pure-Python PDF 1.4 receipt generator (`app/services/pdf_receipt.py`) with line items, subtotal, discount, tax, delivery fee, final total, payment transaction reference, and status
- **Notifications (`SNS_ENABLED`):**
  - Amazon SNS (`boto3`) publishing order lifecycle events (**Placed / Pending**, **Confirmed**, **Ready for Pickup**, **Out for Delivery**, **Delivered**, **Cancelled**, **Refunded**) with non-fatal error handling and per-order audit logging
- **Cloud Hosting & Security:** AWS EC2 (Gunicorn + `systemd` + Nginx reverse proxy), least-privilege EC2 IAM Instance Profile role (no hardcoded credentials)

---

## 2. Project Structure

```text
food delivery/
├── app/
│   ├── __init__.py                 # Flask app factory, extensions, filters, error handlers
│   ├── config.py                   # Environment-driven configuration & 8 DynamoDB table names
│   ├── extensions.py               # Shared CSRFProtect instance
│   ├── aws/
│   │   ├── clients.py              # Boto3 DynamoDB & SNS factories (IAM role aware)
│   │   ├── dynamodb_setup.py       # Idempotent DynamoDB table & GSI provisioning (8 tables)
│   │   └── sns_notifier.py         # Configurable SNS publisher + failure handling
│   ├── repositories/
│   │   ├── __init__.py             # Storage backend factory (local vs dynamodb)
│   │   ├── base.py                 # Repository interfaces & domain exceptions
│   │   ├── local_sqlite.py         # SQLite implementation (auto-migrating schema)
│   │   └── dynamodb_repo.py        # Amazon DynamoDB implementation (Decimal safe)
│   ├── services/
│   │   ├── analytics_service.py    # Real DB revenue, daily/monthly sales, KPIs & item stats
│   │   ├── audit_service.py        # Immutable admin/employee action audit logger
│   │   ├── auth_service.py         # Customer/Employee/Admin auth, addresses, favorites
│   │   ├── cart_service.py         # Session cart, discounted prices, dynamic tax/delivery, coupons
│   │   ├── catalog_service.py      # Restaurant/menu search, discounts & admin catalog CRUD
│   │   ├── order_service.py        # Checkout, 6-step fulfillment workflow, staff scoping, SNS
│   │   ├── payment_service.py      # Payment initiation, HMAC verification, COD collect, refunds
│   │   ├── pdf_receipt.py          # Zero-dependency PDF receipt generator (bytes)
│   │   └── settings_service.py     # Persistent tax/delivery rules, categories & coupons
│   ├── routes/
│   │   ├── main.py                 # Homepage, restaurants, menu pages, /health
│   │   ├── auth.py                 # Customer login/register, profile, photo, addresses, favorites
│   │   ├── cart.py                 # Cart view, AJAX cart APIs, /api/cart/coupon
│   │   ├── orders.py               # Checkout, Sandbox payment gateway, tracking, PDF receipts
│   │   ├── employee.py             # Employee portal (/employee/login, dashboard, orders, menu, profile)
│   │   └── admin.py                # Admin console CRUD, coupons, settings, staff, refunds, logs
│   ├── utils/
│   │   ├── decorators.py           # Live active-session enforcement, @roles_required/@admin/@employee
│   │   ├── rate_limiter.py         # Sliding-window rate limiter (@rate_limit -> HTTP 429)
│   │   ├── uploads.py              # Validated PNG/JPG/WEBP/GIF image upload storage
│   │   └── validators.py           # Input validators, RBAC roles, workflow & payment constants
│   ├── static/                     # css/, js/, img/, uploads/
│   └── templates/                  # base.html, main/, auth/, orders/, employee/, admin/, errors/
├── deploy/
│   ├── .env.aws.example            # AWS EC2 + DynamoDB + SNS production environment template
│   ├── AWS_DEPLOYMENT_CHECKLIST.md # Step-by-step live AWS cutover & verification checklist
│   ├── iam-policy.json             # Least-privilege EC2 IAM policy for all 8 DynamoDB tables & SNS
│   ├── iam-trust-policy.json       # EC2 service AssumeRole trust relationship template
│   ├── food-delivery.service       # Gunicorn systemd service definition
│   └── nginx.conf                  # Nginx reverse-proxy + TLS/HTTPS configuration
├── scripts/
│   ├── seed_data.py                # Seeds restaurants, dishes (featured/prep time), coupon SAVE10
│   ├── create_admin.py             # Secure CLI admin account creator
│   ├── create_dynamodb_tables.py   # Provisions all 8 DynamoDB tables + GSIs
│   ├── migrate_sqlite_to_dynamodb.py # Copies SQLite records idempotently into DynamoDB
│   └── verify_aws_readiness.py     # Non-destructive IAM / DynamoDB / SNS pre-flight verifier
├── tests/                          # Pytest suite (phases 1–8)
├── .env.example                    # Local development environment template (zero AWS creds needed)
├── requirements.txt
└── run.py
```

---

## 3. Local Development Setup

### Windows (PowerShell)

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt

Copy-Item .env.example .env
# Edit .env and set strong SECRET_KEY and PAYMENT_SIGNING_SECRET values

# Seed sample restaurants, dishes, and promo coupon SAVE10 into local SQLite
python scripts/seed_data.py

# Create an admin account for /admin/login
python scripts/create_admin.py --email admin@example.com --name "Platform Admin"

# Run the development server
python run.py
```

### Linux / macOS

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

cp .env.example .env
python scripts/seed_data.py
python scripts/create_admin.py --email admin@example.com --name "Platform Admin"
python run.py
```

Portals once running on `http://127.0.0.1:5000`:
- **Customer Storefront & Login:** `http://127.0.0.1:5000/` and `/auth/login`
- **Employee Operations Portal:** `http://127.0.0.1:5000/employee/login` (create employee accounts in **Admin Console → Employees**)
- **Admin Console:** `http://127.0.0.1:5000/admin/login`

---

## 4. Testing Instructions

Run the complete automated test suite (`pytest`):

```powershell
.venv\Scripts\python.exe -m pytest -v
```

Test coverage across modules:
- [test_phase1_foundation.py](file:///c:/Users/Vishnu/Videos/food%20delivery/tests/test_phase1_foundation.py): App factory, `/health`, error handlers, security headers, validators, SQLite repositories
- [test_phase2_auth.py](file:///c:/Users/Vishnu/Videos/food%20delivery/tests/test_phase2_auth.py): Customer registration, password hashing, login/logout, open-redirect prevention, profile updates, CSRF
- [test_phase3_catalog_cart.py](file:///c:/Users/Vishnu/Videos/food%20delivery/tests/test_phase3_catalog_cart.py): Idempotent seeding, restaurant/dish/category search, menu filters, cart pricing, single-restaurant conflict `409`, CSRF on AJAX APIs
- [test_phase4_orders.py](file:///c:/Users/Vishnu/Videos/food%20delivery/tests/test_phase4_orders.py): Checkout validation, server-side total recalculation, order history, live tracking API, IDOR `403` enforcement, `Placed`-stage cancellation
- [test_phase5_admin.py](file:///c:/Users/Vishnu/Videos/food%20delivery/tests/test_phase5_admin.py): Admin RBAC, restaurant & food CRUD, order status transitions, revenue analytics
- [test_phase6_aws.py](file:///c:/Users/Vishnu/Videos/food%20delivery/tests/test_phase6_aws.py): DynamoDB `Decimal` roundtrip across 8 tables, GSI queries, pagination, `botocore.stub.Stubber` table creation, SNS publish success/failure handling, non-fatal checkout/admin resilience
- [test_phase7_upgrade_audit.py](file:///c:/Users/Vishnu/Videos/food%20delivery/tests/test_phase7_upgrade_audit.py): 3-role RBAC enforcement, customer addresses/favorites/photo upload, employee portal & scope isolation, admin categories/coupons/settings/employees/refunds/audit logs, HMAC sandbox payment verification & tamper rejection, PDF receipt verification, and rate limiting (`429`)
- [test_phase8_razorpay_and_aws_ops.py](file:///c:/Users/Vishnu/Videos/food%20delivery/tests/test_phase8_razorpay_and_aws_ops.py): Official Razorpay SDK checkout/verify/duplicate-callback/refund lifecycle, test/live safety guards, EC2 `ProxyFix`, SQLite -> DynamoDB migration, AWS readiness pre-flight, and zero-AWS-credentials local execution

---

## 5. AWS Integration Setup

> Follow [deploy/AWS_DEPLOYMENT_CHECKLIST.md](file:///c:/Users/Vishnu/Videos/food%20delivery/deploy/AWS_DEPLOYMENT_CHECKLIST.md) and [deploy/.env.aws.example](file:///c:/Users/Vishnu/Videos/food%20delivery/deploy/.env.aws.example) when ready to connect an authorized AWS account. Locally, keep `STORAGE_BACKEND=local` and `SNS_ENABLED=false` (zero AWS credentials needed).

### A. Amazon DynamoDB Schema (8 Tables)

| Table | Partition Key | Global Secondary Indexes |
| :--- | :--- | :--- |
| `Users` | `user_id` (`S`) | `email-index` (`email` HASH) |
| `Restaurants` | `restaurant_id` (`S`) | — |
| `FoodItems` | `item_id` (`S`) | `restaurant-index` (`restaurant_id` HASH, `category` RANGE), `category-index` (`category` HASH, `item_id` RANGE) |
| `Orders` | `order_id` (`S`) | `user-orders-index` (`user_id` HASH, `created_at` RANGE), `status-orders-index` (`status` HASH, `created_at` RANGE) |
| `Payments` | `payment_id` (`S`) | `order-payments-index` (`order_id` HASH), `user-payments-index` (`user_id` HASH, `created_at` RANGE) |
| `Coupons` | `code` (`S`) | — |
| `AuditLogs` | `log_id` (`S`) | — |
| `PlatformSettings` | `setting_key` (`S`) | — |

Provision all 8 tables in `PAY_PER_REQUEST` mode using:

```bash
STORAGE_BACKEND=dynamodb AWS_REGION=us-east-1 python scripts/create_dynamodb_tables.py
```

*(Optional: copy existing local SQLite data cleanly into DynamoDB without altering SQLite:)*

```bash
STORAGE_BACKEND=dynamodb AWS_REGION=us-east-1 python scripts/migrate_sqlite_to_dynamodb.py
```

*(Optional: set `DYNAMODB_TABLE_PREFIX=Prod_` in `.env` if hosting multiple environments in one AWS account.)*

### B. Amazon SNS Notifications

1. Open **Amazon SNS Console** → **Topics** → **Create topic** (`Standard`, e.g., `savorya-order-updates`).
2. Copy the Topic ARN (`arn:aws:sns:<region>:<account-id>:savorya-order-updates`).
3. Create subscriptions (Email, SMS, or SQS/Lambda) and confirm the subscription.
4. Set in `.env`:
   ```dotenv
   SNS_ENABLED=true
   SNS_TOPIC_ARN=arn:aws:sns:us-east-1:123456789012:savorya-order-updates
   ```
5. Notifications are triggered automatically on **Placed (Pending)**, **Confirmed**, **Ready for Pickup**, **Out for Delivery**, **Delivered**, **Cancelled**, and **Refunded**. Any AWS error is caught, logged, and recorded in the order's `notification_log` without blocking order placement or status updates.

### C. AWS IAM Least-Privilege Configuration

Never place `AWS_ACCESS_KEY_ID` or `AWS_SECRET_ACCESS_KEY` on your EC2 server.

1. Open **IAM Console** → **Policies** → **Create policy** → **JSON**.
2. Paste `deploy/iam-policy.json` and replace `<AWS_REGION>`, `<AWS_ACCOUNT_ID>`, `<TABLE_PREFIX>` (empty string if unused), and `<SNS_TOPIC_NAME>`.
3. Name the policy `SavoryaEC2LeastPrivilegePolicy`.
4. Create an **IAM Role** (`SavoryaEC2Role`) using `deploy/iam-trust-policy.json` (`ec2.amazonaws.com`) and attach `SavoryaEC2LeastPrivilegePolicy`.
5. Attach `SavoryaEC2Role` to your EC2 instance (**Actions → Security → Modify IAM role**). Boto3 will automatically obtain short-lived credentials via EC2 IMDSv2.
6. Verify EC2 IAM + DynamoDB + SNS connectivity anytime with:
   ```bash
   .venv/bin/python scripts/verify_aws_readiness.py
   ```

### D. Razorpay Payment Gateway Setup (Test Mode First)

1. Obtain `rzp_test_...` credentials from the **Razorpay Dashboard (Test Mode)**.
2. Set in `.env`:
   ```dotenv
   RAZORPAY_ENABLED=true
   RAZORPAY_MODE=test
   RAZORPAY_ALLOW_LIVE=false
   RAZORPAY_KEY_ID=rzp_test_xxxxxxxxxxxx
   RAZORPAY_KEY_SECRET=xxxxxxxxxxxxxxxxxxxx
   RAZORPAY_CURRENCY=USD
   ```
3. Only activate live charges after explicit gateway authorization by setting `RAZORPAY_MODE=live`, `RAZORPAY_ALLOW_LIVE=true`, and replacing keys with `rzp_live_...`. Never expose `RAZORPAY_KEY_SECRET` to the browser.

---

## 6. AWS EC2 Deployment Instructions (Ubuntu 22.04 / 24.04)

1. **Launch EC2 Instance:**
   - AMI: Ubuntu Server 24.04 LTS (`t3.small` or `t3.micro`)
   - IAM Instance Profile: `SavoryaEC2Role`
   - Security Group inbound rules:
     - `HTTP (80)` and `HTTPS (443)` from `0.0.0.0/0`
     - `SSH (22)` from **My IP** only

2. **Install System Packages:**
   ```bash
   sudo apt update && sudo apt install -y python3-venv python3-pip nginx git
   ```

3. **Deploy Application to `/opt/savorya`:**
   ```bash
   sudo mkdir -p /opt/savorya
   sudo chown $USER:www-data /opt/savorya
   cd /opt/savorya
   python3 -m venv .venv
   .venv/bin/pip install --upgrade pip
   .venv/bin/pip install -r requirements.txt
   ```

4. **Configure Production `.env`:**
   ```bash
   cp .env.example .env
   python3 -c "import secrets; print(secrets.token_hex(32))"
   ```
   Edit `/opt/savorya/.env`:
   ```dotenv
   FLASK_ENV=production
   FLASK_DEBUG=false
   SECRET_KEY=<paste-generated-64-char-hex-secret>
   PAYMENT_SIGNING_SECRET=<paste-second-64-char-hex-secret>
   PAYMENT_GATEWAY_MODE=sandbox
   TRUST_PROXY=true
   PREFERRED_URL_SCHEME=https
   SESSION_COOKIE_SECURE=true    # After enabling HTTPS TLS block in nginx.conf
   LOG_LEVEL=INFO
   STORAGE_BACKEND=dynamodb
   AWS_REGION=us-east-1
   DYNAMODB_TABLE_PREFIX=
   SNS_ENABLED=true
   SNS_TOPIC_ARN=arn:aws:sns:us-east-1:<account-id>:<topic-name>
   ```

5. **Create Tables, Seed/Migrate Data & Create Admin:**
   ```bash
   cd /opt/savorya
   set -a && source .env && set +a
   .venv/bin/python scripts/create_dynamodb_tables.py
   .venv/bin/python scripts/seed_data.py
   # Optional: .venv/bin/python scripts/migrate_sqlite_to_dynamodb.py
   .venv/bin/python scripts/create_admin.py --email admin@yourdomain.com
   .venv/bin/python scripts/verify_aws_readiness.py
   ```

6. **Configure `systemd` (Gunicorn) and Nginx (with Optional Certbot HTTPS):**
   ```bash
   sudo cp /opt/savorya/deploy/food-delivery.service /etc/systemd/system/food-delivery.service
   sudo systemctl daemon-reload
   sudo systemctl enable --now food-delivery
   sudo systemctl status food-delivery

   sudo cp /opt/savorya/deploy/nginx.conf /etc/nginx/sites-available/savorya
   sudo ln -sf /etc/nginx/sites-available/savorya /etc/nginx/sites-enabled/savorya
   sudo rm -f /etc/nginx/sites-enabled/default
   sudo nginx -t && sudo systemctl restart nginx
   ```

7. **Verify Live Deployment:**
   - Open `https://<YOUR_DOMAIN>/health` (or `http://<EC2_PUBLIC_IP>/health`) — verify `"status": "healthy"`, `"backend": "dynamodb"`, `"sns_enabled": true`.
   - Open the storefront to browse restaurants and log in via `/auth/login`, `/employee/login`, or `/admin/login`.
