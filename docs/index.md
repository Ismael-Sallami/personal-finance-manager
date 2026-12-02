---
title: Personal Finance Manager
template: home.html
hide:
  - navigation
  - toc
---

=== "Docker Compose"

    ```bash
    git clone https://github.com/Ismael-Sallami/personal-finance-manager.git
    cd personal-finance-manager
    cp .env.example .env
    # Set SECRET_KEY, APP_USER_EMAIL, APP_USER_PASSWORD in .env

    docker compose up -d
    docker compose exec app alembic upgrade head
    docker compose exec app python -m scripts.seed
    # Open http://localhost:8080
    ```

=== "Local Python (SQLite)"

    ```bash
    git clone https://github.com/Ismael-Sallami/personal-finance-manager.git
    cd personal-finance-manager
    python3 -m venv .venv && source .venv/bin/activate
    pip install -r requirements.txt

    cp .env.example .env
    alembic upgrade head
    python -m scripts.seed
    uvicorn app.main:app --reload
    # Open http://localhost:8000
    ```
