#!/usr/bin/env bash
# Setup local development environment: PostgreSQL + Python venv
set -euo pipefail

echo "=== Roda Data Engineer Challenge — Local Setup ==="

# ── 1. Python virtual environment ─────────────────────────────────────────────
if [ ! -d ".venv" ]; then
  echo "[1/4] Creating virtual environment..."
  python -m venv .venv
fi

echo "[1/4] Activating venv and installing dependencies..."
source .venv/bin/activate || . .venv/Scripts/activate 2>/dev/null || true
pip install --quiet --upgrade pip
pip install --quiet -r requirements.txt
playwright install chromium --with-deps 2>/dev/null || playwright install chromium

# ── 2. Start PostgreSQL via Docker Compose ────────────────────────────────────
echo "[2/4] Starting PostgreSQL..."
docker compose up -d postgres
echo "Waiting for PostgreSQL to be ready..."
until docker compose exec -T postgres pg_isready -U roda -d roda_db > /dev/null 2>&1; do
  sleep 1
done
echo "PostgreSQL ready."

# ── 3. Apply database schema ──────────────────────────────────────────────────
echo "[3/4] Applying database schema..."
docker compose exec -T postgres psql -U roda -d roda_db < sql/init.sql
echo "Schema applied."

# ── 4. Create local directories ───────────────────────────────────────────────
echo "[4/4] Creating local directories..."
mkdir -p staging/checkpoints examples cache docs

echo ""
echo "=== Setup complete ==="
echo "To run the pipeline locally:"
echo "  source .venv/bin/activate"
echo "  python -m src.pipeline.run_pipeline"
echo ""
echo "To run tests:"
echo "  pytest tests/ -v --tb=short"
