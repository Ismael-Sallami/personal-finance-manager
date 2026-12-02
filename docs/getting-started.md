# Getting started

Personal Finance Manager is a single-user FastAPI web application paired with an optional Telegram bot. You can try it locally in two minutes using SQLite, run it self-hosted with Docker Compose and PostgreSQL, or deploy it to a managed host.

## Prerequisites

- **Local Python**: Python 3.12+ and `pip`
- **Docker Compose**: Docker and Docker Compose v2
- **Production**: An HTTPS reverse proxy (or managed host TLS) so `COOKIE_SECURE=true` and the Telegram webhook work

---

## Option 1: Docker Compose (self-hosted)

`docker-compose.yml` starts two services: `db` (`postgres:16-alpine` with a `pgdata` volume) and `app` (FastAPI listening on port `8080` with `USE_SCHEDULER=true`).

1. Clone the repository and prepare `.env`:

    ```bash
    git clone https://github.com/Ismael-Sallami/personal-finance-manager.git
    cd personal-finance-manager
    cp .env.example .env
    ```

2. Generate a `SECRET_KEY` and edit `.env` (`SECRET_KEY`, `APP_USER_EMAIL`, `APP_USER_PASSWORD`, and optionally `TELEGRAM_*` or `EB_*`):

    ```bash
    python3 -c "import secrets; print(secrets.token_hex(32))"
    ```

    !!! tip "Leave `DATABASE_URL` empty in `.env`"
        `docker-compose.yml` overrides `DATABASE_URL` for the `app` container so it connects directly to the `db` Postgres service. You can optionally set `POSTGRES_PASSWORD` in `.env` (defaults to `finance`).

3. Start the stack, run database migrations, and seed the single user account:

    ```bash
    docker compose up -d
    docker compose exec app alembic upgrade head
    docker compose exec app python -m scripts.seed
    ```

4. Open `http://localhost:8080` and sign in with `APP_USER_EMAIL` and `APP_USER_PASSWORD`.

When placing a TLS reverse proxy (Caddy, nginx, Traefik) in front of `:8080` for production, set `IS_PROD=true` and `COOKIE_SECURE=true` in `.env` and restart the container.

---

## Option 2: Local Python (SQLite)

Leaving `DATABASE_URL` empty falls back to a local SQLite database file (`dev.db`) at the repository root—ideal for trying out every feature without running Postgres.

```bash
git clone https://github.com/Ismael-Sallami/personal-finance-manager.git
cd personal-finance-manager

python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

cp .env.example .env
# Edit .env with your desired APP_USER_EMAIL and APP_USER_PASSWORD

alembic upgrade head
python -m scripts.seed
uvicorn app.main:app --reload
```

Visit `http://localhost:8000` and log in.

---

## Option 3: Managed host (Render / Fly.io)

Blueprints for managed hosting are included at the repository root:

- **`render.yaml`**: Deploy via **New > Blueprint** on Render. Sets `IS_PROD=true`, `COOKIE_SECURE=true`, and `USE_SCHEDULER=false` (because free Render instances sleep after ~15 minutes of inactivity). Provide `DATABASE_URL`, `SECRET_KEY`, `PUBLIC_BASE_URL`, `TASKS_TOKEN`, and credentials in the dashboard, then run `alembic upgrade head` and `python -m scripts.seed` once from the Render Shell.
- **`fly.toml`**: Configured for Fly.io (`min_machines_running = 1`, port `8080`, automatic `alembic upgrade head` via `release_command`).

See [Deployment](DEPLOYMENT.md) and [Scheduled Tasks & Keep-Alive](scheduled-tasks.md) for the full production checklist.

---

## Verify the installation

Check both health endpoints once the server is running:

```bash
curl http://localhost:8080/health     # process liveness (does not query DB)
curl http://localhost:8080/health/db  # readiness check (runs SELECT 1)
```

Both return `{"status": "ok", "db": "postgres"}` (or `"sqlite"`).
