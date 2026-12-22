# Deployment: Docker Compose

Running SoroScan locally or in a simple production environment is easiest with **Docker Compose**. This setup includes
the Django backend, Celery workers, Redis, PostgreSQL, and the React frontend.

## Prerequisites

- [Docker](https://docs.docker.com/get-docker/) (v20.10+)
- [Docker Compose](https://docs.docker.com/compose/install/) (v2.0+)

## Quick Start

### 1. Configure Environment

Copy the example environment file:

```bash
cp django-backend/.env.example django-backend/.env
```

Edit `.env` to include your specific configurations (Database URLs, API keys, etc.).

### 2. Launch Services

Run the following command in the root directory:

```bash
docker-compose up -d --build
```

This will start:

- **db**: PostgreSQL database.
- **redis**: Task queue broker.
- **web**: Main Django API server (available at port `8000`).
- **worker**: Celery worker for background indexing tasks.
- **beat**: Celery beat for scheduled tasks.
- **frontend**: SoroScan Dashboard (available at port `3000`).

### 3. Verify Deployment

Check the status of the containers:

```bash
docker-compose ps
```

Visit `http://localhost:3000` to access the dashboard.

## Building Images

The backend `django-backend/Dockerfile` is a multi-stage build with two targets:

- **`dev`** (default) — includes build tools, test dependencies from `requirements.txt`, and
  defaults to `python manage.py runserver`. `docker-compose.yml` builds this target explicitly
  with `target: dev`.
- **`production`** — builds wheels for runtime dependencies only (`requirements-prod.txt`),
  installs only `libpq5` in the final stage, runs as the non-root `django` user, defaults to
  `gunicorn soroscan.wsgi:application`, and defines a `HEALTHCHECK` against `/health/`.

Build each target directly:

```bash
# Development image (also the default when no target is given)
docker build --target dev -t soroscan-backend:dev django-backend

# Production image (no compilers or test packages)
docker build --target production -t soroscan-backend:prod django-backend
```

Run the production image:

```bash
docker run --rm -p 8000:8000 --env-file django-backend/.env soroscan-backend:prod
```

The Compose backend services always use the `dev` target via `target: dev`, so
`docker compose up --build` continues to mount the source tree and run the development server.

## Management Commands

### Run Migrations

```bash
docker-compose exec web python manage.py migrate
```

### Create Superuser

```bash
docker-compose exec web python manage.py createsuperuser
```

### View Logs

```bash
docker-compose logs -f web
```

## Troubleshooting

- **Database Connection Errors**: Ensure the `db` container is healthy before the `web` container starts.
- **Port Conflicts**: If port `8000` or `3000` is already in use, modify the `ports` section in `docker-compose.yml`.
- **Environment Variables**: Double-check `.env` for incorrect database URLs or missing secrets.
