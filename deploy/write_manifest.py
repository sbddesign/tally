#!/usr/bin/env python3
"""Write dist/manifest.json: version + sha256/size/kind/target for every artifact. Used by `make release`."""

from __future__ import annotations

import hashlib
import json
import re
import sys
import zipfile
from pathlib import Path

TARGET_RE = re.compile(r"^tally-tui-(?P<version>.+?)-(?P<target>[a-z0-9_]+-[a-z]+-[a-z0-9]+)$")


def main(dist: Path, version: str) -> int:
    files: dict[str, dict] = {}
    capabilities = []
    for p in sorted(dist.iterdir()):
        if p.name == "manifest.json" or p.name.startswith(".") or not p.is_file():
            continue
        entry = {"sha256": hashlib.sha256(p.read_bytes()).hexdigest(), "size": p.stat().st_size}
        if p.suffix == ".whl":
            entry["kind"] = "wheel"
            entry["package"] = p.name.split("-", 1)[0]
            if entry["package"] == "tally_agent":
                with zipfile.ZipFile(p) as wheel:
                    if "tally_agent/mcp.py" in wheel.namelist():
                        capabilities.append("mcp-stdio-v1")
        elif p.name == "install.sh":
            entry["kind"] = "installer"
        elif m := TARGET_RE.match(p.name):
            entry["kind"] = "tui"
            entry["target"] = m.group("target")
        else:
            entry["kind"] = "other"
        files[p.name] = entry
    manifest = {"version": version, "files": files, "capabilities": capabilities}
    (dist / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    print(f"manifest: version {version}, {len(files)} file(s)")
    return 0


if __name__ == "__main__":
    sys.exit(main(Path(sys.argv[1]), sys.argv[2]))
