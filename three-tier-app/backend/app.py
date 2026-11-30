"""
Server Inventory API - the backend (tier 2) of the three-tier app.

Endpoints
---------
GET    /health                      liveness: is the app process running?
GET    /ready                       readiness: can the app reach the database?
GET    /api/servers                 list servers (optional ?environment=prod)
GET    /api/servers/<id>            get one server
POST   /api/servers                 create a server
PUT    /api/servers/<id>            update a server
DELETE /api/servers/<id>            delete a server

Configuration comes from environment variables (never hard-code passwords):
    DB_HOST, DB_PORT, DB_NAME, DB_USER, DB_PASSWORD, APP_PORT, LOG_LEVEL

Run locally (development):
    DB_PASSWORD=apppass python app.py

Run in production:
    gunicorn --bind 0.0.0.0:8000 --workers 2 app:app
"""

import atexit
import ipaddress
import logging
import os
import sys

from flask import Flask, jsonify, request
from psycopg import OperationalError
from psycopg import errors as pg_errors
from psycopg.conninfo import make_conninfo
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool, PoolTimeout

# ---------------------------------------------------------------------------
# Configuration (from environment variables, with safe defaults)
# ---------------------------------------------------------------------------
DB_HOST = os.getenv("DB_HOST", "localhost")
DB_PORT = int(os.getenv("DB_PORT", "5432"))
DB_NAME = os.getenv("DB_NAME", "appdb")
DB_USER = os.getenv("DB_USER", "appuser")
DB_PASSWORD = os.getenv("DB_PASSWORD")
APP_PORT = int(os.getenv("APP_PORT", "8000"))
LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO").upper()

ALLOWED_ENVIRONMENTS = ("prod", "staging", "dev")
MAX_NAME_LENGTH = 100

# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------
logging.basicConfig(
    level=LOG_LEVEL,
    format="%(asctime)s %(levelname)-7s [%(name)s] %(message)s",
)
log = logging.getLogger("inventory-api")

if not DB_PASSWORD:
    log.error("DB_PASSWORD environment variable is not set. Refusing to start.")
    sys.exit(1)

# ---------------------------------------------------------------------------
# Database connection pool
# ---------------------------------------------------------------------------
# A pool keeps a few connections open and lends them out per request,
# which is much faster than opening a new connection every time.
pool = ConnectionPool(
    conninfo=make_conninfo(
        host=DB_HOST, port=DB_PORT, dbname=DB_NAME, user=DB_USER, password=DB_PASSWORD
    ),
    min_size=1,
    max_size=5,
    timeout=5,                       # wait max 5s for a free connection
    kwargs={"row_factory": dict_row},  # rows come back as dictionaries
    open=True,
)
atexit.register(pool.close)

app = Flask(__name__)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def error(message, status, details=None):
    """Return a consistent JSON error response."""
    body = {"error": message}
    if details:
        body["details"] = details
    return jsonify(body), status


def to_json(row):
    """Convert a database row to JSON-friendly values (ISO dates)."""
    row = dict(row)
    if row.get("created_at") is not None:
        row["created_at"] = row["created_at"].isoformat()
    return row


def validate_server(data):
    """Check incoming JSON. Returns (clean_data, errors)."""
    if not isinstance(data, dict):
        return None, {"body": "must be a JSON object"}

    errors = {}
    clean = {}

    name = data.get("name")
    if not isinstance(name, str) or not name.strip():
        errors["name"] = "is required and must be non-empty text"
    elif len(name.strip()) > MAX_NAME_LENGTH:
        errors["name"] = f"must be at most {MAX_NAME_LENGTH} characters"
    else:
        clean["name"] = name.strip()

    ip = data.get("ip_address")
    if ip is None or ip == "":
        clean["ip_address"] = None
    elif not isinstance(ip, str):
        errors["ip_address"] = "must be text, e.g. \"10.0.1.10\""
    else:
        try:
            clean["ip_address"] = str(ipaddress.ip_address(ip.strip()))
        except ValueError:
            errors["ip_address"] = "must be a valid IPv4 or IPv6 address"

    environment = data.get("environment")
    if environment not in ALLOWED_ENVIRONMENTS:
        errors["environment"] = f"must be one of: {', '.join(ALLOWED_ENVIRONMENTS)}"
    else:
        clean["environment"] = environment

    return clean, errors


# ---------------------------------------------------------------------------
# Health checks (used by Docker, Kubernetes and AWS load balancers)
# ---------------------------------------------------------------------------
@app.get("/health")
def health():
    """Liveness: the process is up. Never touches the database."""
    return jsonify({"status": "ok"})


@app.get("/ready")
def ready():
    """Readiness: the app can serve traffic (database reachable)."""
    try:
        with pool.connection() as conn:
            conn.execute("SELECT 1")
        return jsonify({"status": "ready", "database": "ok"})
    except Exception as exc:  # any DB problem means "not ready"
        log.warning("Readiness check failed: %s", exc)
        return jsonify({"status": "not ready", "database": "unreachable"}), 503


# ---------------------------------------------------------------------------
# Servers API (CRUD)
# ---------------------------------------------------------------------------
@app.get("/api/servers")
def list_servers():
    environment = request.args.get("environment")
    if environment and environment not in ALLOWED_ENVIRONMENTS:
        return error("invalid environment filter", 400,
                     {"environment": f"must be one of: {', '.join(ALLOWED_ENVIRONMENTS)}"})

    with pool.connection() as conn:
        if environment:
            rows = conn.execute(
                "SELECT * FROM servers WHERE environment = %s ORDER BY id", (environment,)
            ).fetchall()
        else:
            rows = conn.execute("SELECT * FROM servers ORDER BY id").fetchall()

    return jsonify([to_json(r) for r in rows])


@app.get("/api/servers/<int:server_id>")
def get_server(server_id):
    with pool.connection() as conn:
        row = conn.execute("SELECT * FROM servers WHERE id = %s", (server_id,)).fetchone()
    if row is None:
        return error(f"server {server_id} not found", 404)
    return jsonify(to_json(row))


@app.post("/api/servers")
def create_server():
    clean, errors = validate_server(request.get_json(silent=True))
    if errors:
        return error("validation failed", 400, errors)

    try:
        with pool.connection() as conn:
            row = conn.execute(
                """
                INSERT INTO servers (name, ip_address, environment)
                VALUES (%(name)s, %(ip_address)s, %(environment)s)
                RETURNING *
                """,
                clean,
            ).fetchone()
    except pg_errors.UniqueViolation:
        return error(f"a server named '{clean['name']}' already exists", 409)

    log.info("Created server id=%s name=%s", row["id"], row["name"])
    response = jsonify(to_json(row))
    response.status_code = 201
    response.headers["Location"] = f"/api/servers/{row['id']}"
    return response


@app.put("/api/servers/<int:server_id>")
def update_server(server_id):
    clean, errors = validate_server(request.get_json(silent=True))
    if errors:
        return error("validation failed", 400, errors)

    try:
        with pool.connection() as conn:
            row = conn.execute(
                """
                UPDATE servers
                SET name = %(name)s, ip_address = %(ip_address)s, environment = %(environment)s
                WHERE id = %(id)s
                RETURNING *
                """,
                {**clean, "id": server_id},
            ).fetchone()
    except pg_errors.UniqueViolation:
        return error(f"a server named '{clean['name']}' already exists", 409)

    if row is None:
        return error(f"server {server_id} not found", 404)
    log.info("Updated server id=%s", server_id)
    return jsonify(to_json(row))


@app.delete("/api/servers/<int:server_id>")
def delete_server(server_id):
    with pool.connection() as conn:
        result = conn.execute("DELETE FROM servers WHERE id = %s", (server_id,))
    if result.rowcount == 0:
        return error(f"server {server_id} not found", 404)
    log.info("Deleted server id=%s", server_id)
    return "", 204


# ---------------------------------------------------------------------------
# JSON error pages (instead of Flask's default HTML pages)
# ---------------------------------------------------------------------------
@app.errorhandler(404)
def not_found(_exc):
    return error("not found", 404)


@app.errorhandler(405)
def method_not_allowed(_exc):
    return error("method not allowed", 405)


@app.errorhandler(OperationalError)
@app.errorhandler(PoolTimeout)
def database_unavailable(exc):
    log.error("Database unavailable: %s", exc)
    return error("database unavailable, please try again shortly", 503)


@app.errorhandler(500)
def internal_error(exc):
    log.exception("Unhandled error: %s", exc)
    return error("internal server error", 500)


@app.after_request
def log_request(response):
    log.info("%s %s -> %s", request.method, request.path, response.status_code)
    return response


# ---------------------------------------------------------------------------
# Development server (production uses gunicorn - see top of file)
# ---------------------------------------------------------------------------
if __name__ == "__main__":
    log.info("Starting development server on port %s (database %s@%s:%s/%s)",
             APP_PORT, DB_USER, DB_HOST, DB_PORT, DB_NAME)
    app.run(host="0.0.0.0", port=APP_PORT)