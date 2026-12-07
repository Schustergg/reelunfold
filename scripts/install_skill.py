"""Install for the current user without overwriting an existing skill."""
import argparse
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

project = Path(__file__).resolve().parents[1]
parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--agent", choices=["codex", "claude"], required=True)
parser.add_argument("--no-setup", action="store_true", help="Copy files only, without installing yt-dlp.")
args = parser.parse_args()
source = project / "reelunfold"
if args.agent == "codex":
    base = Path(os.environ.get("CODEX_HOME", str(Path.home() / ".codex"))) / "skills"
else:
    base = Path.home() / ".claude/skills"
target = base / "reelunfold"
if target.exists():
    raise SystemExit(f"A skill already exists at {target}. Nothing was replaced.")
base.mkdir(parents=True, exist_ok=True)
shutil.copytree(source, target, ignore=shutil.ignore_patterns(".venv", "__pycache__", "*.pyc"))
print(f"Skill installed at {target}", flush=True)
if not args.no_setup:
    result = subprocess.run([sys.executable, str(target / "scripts/setup.py")])
    if result.returncode:
        raise SystemExit("Skill copied, but dependencies must be installed with scripts/setup.py.")
print("Open a new chat if the agent has not detected the skill yet.")
