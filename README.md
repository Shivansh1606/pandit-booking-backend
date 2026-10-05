# Hawan Karao Django API

Production-oriented Django REST API for Hawan Karao authentication and Pandit registration.

Start with the [workspace setup](../README.md) and [Milestone 1 release notes](../docs/MILESTONE-1.md). This is not yet a real booking/payment backend.

## Stack

- Django 5.2 LTS
- Django REST Framework
- PostgreSQL 14+
- Simple JWT with short-lived access tokens
- HttpOnly refresh-token cookie with rotation and blacklist
- Gunicorn and WhiteNoise for deployment

## API endpoints

| Method | Endpoint | Access | Purpose |
|---|---|---|---|
| `GET` | `/api/health/` | Public | Health check |
| `POST` | `/api/v1/auth/otp/request/` | Public | Send mobile signup OTP |
| `POST` | `/api/v1/auth/signup/` | Public | Verify OTP and create account |
| `POST` | `/api/v1/auth/login/` | Public | Mobile/password login and refresh cookie |
| `POST` | `/api/v1/auth/token/refresh/` | Refresh cookie | Rotate refresh token |
| `POST` | `/api/v1/auth/logout/` | Public | Blacklist refresh token and clear cookie |
| `GET` | `/api/v1/auth/me/` | Bearer token | Current user |
| `PATCH` | `/api/v1/auth/me/` | Bearer token | Update name and optional email |
| `POST` | `/api/v1/auth/password/` | Bearer token | Change password and revoke refresh sessions |
| `POST` | `/api/v1/auth/password/reset/request/` | Public, rate limited | Request a recovery verification code |
| `POST` | `/api/v1/auth/password/reset/` | Purpose-bound OTP | Reset password and revoke previous sessions |
| `GET` | `/api/v1/pandits/` | Public | Verified Pandit profiles |
| `GET` | `/api/v1/pandits/{id}/` | Public | Verified Pandit profile |
| `POST` | `/api/v1/pandits/register/` | Bearer token | Create or resubmit Pandit profile |
| `GET/PATCH` | `/api/v1/pandits/me/` | Bearer token | Read or update own Pandit profile |
| `GET/POST` | `/api/v1/pandits/documents/` | Bearer token | List or upload private verification documents |
| `DELETE` | `/api/v1/pandits/documents/{id}/` | Owner | Delete own document |
| `GET` | `/api/v1/pandits/documents/{id}/download/` | Owner/admin | Protected document download |

## Local setup with PostgreSQL

1. Create a PostgreSQL database named `hawankarao`.
2. Copy `.env.example` to `.env` and change the secret/database credentials.
3. Create a Python 3.12 virtual environment and install `requirements.lock` (`requirements.txt` also references this snapshot).
4. Run migrations and create an admin user:

```powershell
python manage.py migrate
python manage.py createsuperuser
python manage.py runserver
```

The React frontend expects the API at `http://localhost:8000/api/v1` by default.

For local development, `DEBUG=True` and `OTP_RETURN_CODE=True` return the code to
the frontend. OTPs are no longer printed into logs. Production refuses to start with
those unsafe settings: configure your SMS provider class through `OTP_SMS_BACKEND`
and set `OTP_RETURN_CODE=False`.

## Docker development

Copy `.env.example` to `.env`, change `DATABASE_URL` host from `127.0.0.1` to `db`, then run:

```powershell
docker compose up -d db
docker compose run --rm backend python manage.py migrate
docker compose up --build
```

## Verification workflow

New Pandit profiles start with `pending` status. An authorised reviewer verifies identity evidence and then approves the profile. Public APIs require an active verified profile and a verified identity document. Review/download permissions are described in the release notes; being staff alone does not grant private-file access.

Identity proof is required for new Pandit onboarding. Masked Aadhaar, Voter ID,
driving licence, passport and other government ID options are supported. Documents
are stored under `private_media`, are not exposed through a public media URL, and
can only be downloaded by the owner or an authorised admin. Uploads are limited to
5 MB PDF/JPG/PNG files and checked by file signature, content type and SHA-256 hash.
The Docker setup persists these files in a dedicated `private_media` volume. For a
multi-instance deployment, replace local file storage with encrypted private object
storage and add the organisation's malware-scanning pipeline.

The Python packages use the meaningful names `user_accounts` and
`pandit_registration`. Their historical Django labels (`accounts` and `pandits`)
are intentionally retained so existing PostgreSQL tables and migration history are
not recreated during this production-safe rename.

## Production checklist

- Use a long random `SECRET_KEY` and keep `.env` out of source control.
- Use managed PostgreSQL with backups and private networking.
- Set `DEBUG=False`, real `ALLOWED_HOSTS`, CORS origins and CSRF trusted origins.
- Serve only through HTTPS and enable secure cookies/HSTS after HTTPS is confirmed.
- Run `python manage.py check --deploy` with production environment variables.
- Run migrations as a release step before starting Gunicorn.
- Put Gunicorn behind a reverse proxy/load balancer and centralise logs.

## Tests

Tests can use an isolated SQLite database without changing the PostgreSQL production default:

```powershell
python manage.py test --settings=config.test_settings
python manage.py makemigrations --check --dry-run --settings=config.test_settings
python scripts/test_postgres.py --from-local-env
```
# Milestone 2 booking core

Catalogue, requests, versioned quotes and PostgreSQL-backed temporary holds are now implemented. Read [Milestone 2 release/setup instructions](../docs/MILESTONE-2.md) before applying its additive migrations. The migration role must be able to provision `btree_gist`. Payments, notifications and confirmed ceremonies are not enabled.

## Customer and Pandit dashboards

Private summaries are available at `/api/v1/dashboards/customer/` and `/api/v1/dashboards/pandit/`. The professional dashboard explains listing visibility without changing approval. Read the [dashboard and listing runbook](../docs/DASHBOARDS-AND-LISTING.md) for routes, permissions, the empty-directory diagnosis and reviewer activation steps. This follow-up adds no migrations.
