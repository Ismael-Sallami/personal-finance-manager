# Scheduled tasks & keep-alive

The application supports two ways to run recurring background jobs:

1. **In-process scheduler (`USE_SCHEDULER=true`)**: Runs APScheduler (`app/scheduler.py`) inside the FastAPI process using `TIMEZONE`. Recommended for Docker Compose, VPS deployments, or Fly.io with `min_machines_running = 1`.
2. **External cron (`USE_SCHEDULER=false`)**: Triggers `POST /tasks/{job}` endpoints (`app/routers/tasks.py`) authenticated with `TASKS_TOKEN`. Designed for free-tier hosts that put the container to sleep.

---

## Cron endpoints (`POST /tasks/{job}`)

Set `TASKS_TOKEN` in `.env` (leave it empty to keep `/tasks/*` disabled with HTTP `403`).

| Endpoint | Recommended schedule | What it does | Failure status |
|---|---|---|---|
| `POST /tasks/prices` | Daily, `03:00` | Refreshes market prices via `yfinance` for positions with `auto_value=True` and updates `current_value` & `profit`. | `200` (per-symbol errors returned in payload) |
| `POST /tasks/banksync` | Daily, `08:00` | *(Bank mode only)* Syncs connected banks and sends Telegram alerts for unusual charges, subscriptions, 80%/100% budgets, expiring consents, mirror pairs, advances and possible duplicates. On day 1 it also asks you to confirm the balances no bank can read. | `500` if bank mode is off or any account fails |
| `POST /tasks/snapshot` | Daily, `23:00` | Upserts today's row in `net_worth_snapshots` (investments + banks) to build the evolution chart. | `200` |
| `POST /tasks/contributions` | 1st of month, `06:00` | Applies `monthly_contribution` to every configured investment position and updates today's net worth snapshot. | `200` |
| `POST /tasks/reminder` | Days 28–31, `20:00` | Sends the month-end Telegram close (with donut chart in bank mode, or paste reminder in manual mode) **only on the last day of the month**. Pass `?force=1` to send immediately. | `200` |
| `POST /tasks/backup` | Weekly | Dumps the database to a gzipped JSON file and sends it as a document to `TELEGRAM_CHAT_ID`. | `500` if Telegram delivery fails |

### Authentication & HTTPS note

Pass `TASKS_TOKEN` either in the `X-Tasks-Token` header or as a `?token=` query parameter:

```bash
curl -X POST -H "X-Tasks-Token: $TASKS_TOKEN" https://<your-app>/tasks/prices
```

- **GitHub Actions / `curl`**: Prefer the `X-Tasks-Token` header so the token stays out of URLs and access logs.
- **cron-job.org**: Use `?token=<TASKS_TOKEN>` in the URL because cron-job.org does not forward custom headers cleanly, which otherwise yields `403`.
- **Always use `https://`**: Calling `http://` causes a redirect that drops the `POST` body/method.

---

## Keeping free-tier hosts awake

Free hosting tiers often sleep after ~15 minutes of idle time, and free managed Postgres databases may pause after several days without queries. If a Telegram webhook arrives while the app is asleep, the cold boot can cause Telegram to drop the update.

Point an external uptime monitor (such as UptimeRobot) at:

```text
GET https://<your-app>/health/db   (every 5 minutes)
```

### `/health` vs `/health/db`

- **`GET /health`**: Process liveness check used by the hosting platform (`render.yaml`, `fly.toml`). Never touches the database so a brief DB hiccup does not cause the host to kill the container.
- **`GET /health/db`**: Readiness check that runs `SELECT 1` and returns HTTP `503` if the database is unreachable. Pinging `/health/db` keeps both the app awake and the database active, and immediately alerts you if the database goes down.

---

## Manual CLI backups

You can also run database dumps and restores directly from the CLI (`scripts/backup.py`):

```bash
python -m scripts.backup dump                    # writes finance_backup_<date>.json.gz
python -m scripts.backup restore copy.json.gz    # dry run (writes nothing)
python -m scripts.backup restore copy.json.gz --write
```

!!! warning "Restoring overwrites existing tables and excludes passwords"
    Running `--write` deletes existing rows in every table included in the backup before inserting. Backups intentionally exclude `users.password_hash`, so after restoring into an empty database, re-create your login with `python -m scripts.seed`.
