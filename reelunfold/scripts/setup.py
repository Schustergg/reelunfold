#!/usr/bin/env python3
"""Install only yt-dlp and its dependencies in this skill's isolated environment."""
import os
import subprocess
import sys
import venv
from pathlib import Path

root = Path(__file__).resolve().parents[1]
environment = root / ".venv"
python = environment / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
if not python.exists():
    print("Creating an isolated Python environment...", flush=True)
    venv.EnvBuilder(with_pip=True).create(environment)
result = subprocess.run([
    str(python), "-m", "pip", "install", "--disable-pip-version-check",
    "-r", str(root / "requirements.txt"),
])
if result.returncode:
    sys.exit(result.returncode)
subprocess.run([sys.executable, str(root / "scripts/reelunfold.py"), "doctor"], check=True)
