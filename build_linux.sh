#!/usr/bin/env bash
set -euo pipefail

# Verify tkinter is installed before building, otherwise --windowed silently fails at launch.
python3 -c "import tkinter" >/dev/null 2>&1 || {
  echo "Error: tkinter is missing. Install it first (e.g. sudo apt install python3-tk)." >&2
  exit 1
}

# Build a portable single-file Linux binary placed in dist/ModManager
python3 -m PyInstaller \
  --noconfirm \
  --clean \
  --onefile \
  --windowed \
  --name ModManager \
  --collect-all customtkinter \
  --hidden-import send2trash \
  main.py

echo "Built portable Linux binary: dist/ModManager"
