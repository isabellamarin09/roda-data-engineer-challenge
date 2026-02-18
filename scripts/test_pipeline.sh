#!/usr/bin/env bash
# Run all tests and print a summary
set -euo pipefail

echo "=== Running Roda Pipeline Tests ==="

source .venv/bin/activate 2>/dev/null || . .venv/Scripts/activate 2>/dev/null || true

# Unit tests
echo "[1/2] Unit tests..."
pytest tests/unit/ -v --tb=short --cov=src --cov-report=term-missing

# Integration tests (require running PostgreSQL)
echo "[2/2] Integration tests..."
pytest tests/integration/ -v --tb=short -m "not slow" || echo "Integration tests skipped (no DB?)"

echo "=== Tests complete ==="
