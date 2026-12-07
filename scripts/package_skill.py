"""Package the skill without dependencies, videos, or user data."""
from pathlib import Path
import zipfile

project = Path(__file__).resolve().parents[1]
source = project / "reelunfold"
destination = project / "dist"
destination.mkdir(exist_ok=True)
bundle = destination / "reelunfold-0.4.0.zip"
with zipfile.ZipFile(bundle, "w", zipfile.ZIP_DEFLATED) as archive:
    for path in sorted(source.rglob("*")):
        relative = path.relative_to(source)
        if path.is_file() and not any(p in (".venv", "__pycache__") for p in relative.parts) and path.suffix != ".pyc":
            archive.write(path, Path("reelunfold") / relative)
print(bundle)
