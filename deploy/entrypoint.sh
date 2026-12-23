#!/usr/bin/env sh
set -eu

if [ "${RUN_MIGRATIONS:-false}" = "true" ]; then
  echo "[entrypoint] Running Alembic database migrations..."
  python -m alembic upgrade head
fi

case "${1:-api}" in
  api)
    exec python -m uvicorn backend.main:app --host 0.0.0.0 --port "${PORT:-8000}"
    ;;
  worker)
    exec python -m backend.worker
    ;;
  scheduler)
    exec python -m backend.scheduler
    ;;
  *)
    exec "$@"
    ;;
esac
