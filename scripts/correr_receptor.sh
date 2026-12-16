#!/usr/bin/env bash
# Arranque del receptor MoreApp en hosting (misma carpeta del proyecto / venv).
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"
if [[ -x "$ROOT/venv/bin/python" ]]; then
  PY="$ROOT/venv/bin/python"
elif [[ -x "$ROOT/venv38/Scripts/python.exe" ]]; then
  PY="$ROOT/venv38/Scripts/python.exe"
else
  PY="${PYTHON:-python}"
fi
export DJANGO_SETTINGS_MODULE="${DJANGO_SETTINGS_MODULE:-config.settings_production}"
exec "$PY" manage.py correr_receptor_moreapp "$@"
