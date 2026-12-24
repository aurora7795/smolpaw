#!/usr/bin/env bash
# Run once to create the .venv and install the dependencies (macOS or Linux).
set -euo pipefail

cd "$(dirname "$0")"  # always act on this folder's .venv, whatever the caller's directory

echo "-> Removing any existing .venv (it may have been built on another platform)..."
rm -rf .venv

echo "-> Creating a fresh venv..."
python3 -m venv .venv

echo "-> Installing dependencies from requirements.lock..."
.venv/bin/pip install --upgrade pip --quiet
.venv/bin/pip install -r requirements.lock --quiet

echo ""
echo "Done. To run:"
echo "  .venv/bin/python agent.py"
