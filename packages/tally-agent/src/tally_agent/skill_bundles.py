"""Export bundled, portable agent skills without connecting to a server or model."""

from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

SKILLS = Path(__file__).with_name("skills")


def export_skills(output: str | None = None) -> int:
    sources = sorted(path.parent for path in SKILLS.glob("*/SKILL.md"))
    if output is None:
        print(json.dumps({"skills": [{"name": p.name, "path": str(p / "SKILL.md")} for p in sources]}))
        return 0
    target = Path(output).expanduser()
    # Check every destination before copying anything: an export must never overwrite customized guidance.
    for source in sources:
        destination = target / source.name
        if destination.exists() or destination.is_symlink():
            existing = destination / "SKILL.md"
            if (
                destination.is_symlink()
                or not existing.is_file()
                or existing.read_bytes() != (source / "SKILL.md").read_bytes()
            ):
                print(f"ERROR: existing skill differs: {destination}; choose a new output directory", file=sys.stderr)
                return 1
    target.mkdir(parents=True, exist_ok=True)
    for source in sources:
        destination = target / source.name
        if not destination.exists():
            # Nix packages are read-only; exported guidance must remain editable by its owner.
            for file in source.rglob("*"):
                if file.is_file():
                    copied = destination / file.relative_to(source)
                    copied.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(file, copied)
    print(json.dumps({"output": str(target.resolve()), "skills": [source.name for source in sources]}))
    return 0
