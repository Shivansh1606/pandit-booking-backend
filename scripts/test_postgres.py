"""Run tests in a newly named, disposable PostgreSQL database (never app data)."""
import argparse
import os
from pathlib import Path
import subprocess
import sys
from urllib.parse import urlsplit, urlunsplit
import uuid

import environ
import psycopg


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--from-local-env", action="store_true", help="Read connection credentials from backend/.env; never reuse its database")
    args, test_args = parser.parse_known_args()
    backend = Path(__file__).resolve().parents[1]
    if args.from_local_env:
        environ.Env.read_env(backend / ".env")
    base_url = os.environ.get("TEST_DATABASE_URL") or (os.environ.get("DATABASE_URL") if args.from_local_env else None)
    if not base_url:
        parser.error("Set TEST_DATABASE_URL or explicitly pass --from-local-env.")
    parts = urlsplit(base_url)
    if parts.scheme not in {"postgres", "postgresql", "psql"}:
        parser.error("A PostgreSQL connection URL is required.")
    database_name = "test_hawankarao_" + uuid.uuid4().hex
    maintenance_url = urlunsplit(("postgresql", parts.netloc, "/postgres", parts.query, ""))
    try:
        with psycopg.connect(maintenance_url, connect_timeout=5) as connection:
            with connection.cursor() as cursor:
                cursor.execute("SELECT 1 FROM pg_database WHERE datname = %s", [database_name])
                if cursor.fetchone():
                    parser.error("Generated test database already exists; refusing to use it.")
    except psycopg.Error:
        parser.error("Cannot connect to PostgreSQL maintenance database. Check connectivity and test-role permissions; credentials are not logged.")
    environment = os.environ.copy()
    environment["TEST_DATABASE_URL"] = urlunsplit(("postgresql", parts.netloc, "/" + database_name, parts.query, ""))
    environment["PYTHONDONTWRITEBYTECODE"] = "1"
    print(f"Isolated PostgreSQL tests: {database_name}", flush=True)
    return subprocess.call(
        [sys.executable, "manage.py", "test", "--settings=config.test_settings", "--noinput", *test_args],
        cwd=backend, env=environment,
    )


if __name__ == "__main__":
    raise SystemExit(main())
