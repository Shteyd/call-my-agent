#!/bin/sh
# Exercise a public checkout without syncing, reading or rewriting the user's .venv.
set -eu
cd "$(dirname "$0")/.."
work="$(mktemp -d "${TMPDIR:-/tmp}/cma-check.XXXXXXXX")"
trap 'rm -rf -- "$work"' EXIT
trap 'exit 1' HUP INT TERM

unset VIRTUAL_ENV UV_PROJECT_ENVIRONMENT PYTHONPATH DEEPSEEK_API_KEY CMA_PORT CMA_DOCKER
unset CMA_LLM_PROVIDER ORCA_AGENT_SESSION_ID ORCA_CLI_COMMAND
export UV_PYTHON="${1:-3.12}" CMA_TEXT_ONLY=1 CMA_MAC_RING=0
export CMA_SECRETS_DIR="$work/secrets" CMA_DATA_DIR="$work/data" CMA_SPEECH_DIR="$work/models"
uv run --no-project --python "$UV_PYTHON" python -I scripts/release.py --output "$work/source.zip"
unzip -q "$work/source.zip" -d "$work"
cd "$work"/call-my-agent-*

uvx ruff@0.17.8 check .
uvx ruff@0.17.8 format --check .
uv sync --locked --python "$UV_PYTHON"
.venv/bin/python -m unittest discover -s tests
node tests/segments.mjs
node tests/voice_source.mjs
.venv/bin/python -I tests/installed.py --source
.venv/bin/python tests/mcp_transports.py

uv build --out-dir "$work/packages"
.venv/bin/python tests/packages.py "$work/source.zip" "$work/packages"
uv venv --python "$UV_PYTHON" "$work/installed"
uv pip install --python "$work/installed/bin/python" "$work/packages"/*.whl
uv pip check --python "$work/installed/bin/python"
"$work/installed/bin/python" -I tests/installed.py
