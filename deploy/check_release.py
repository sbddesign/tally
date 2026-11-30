"""Validate the source release and its cross-language version mapping; no dependencies."""

import argparse
import ast
import re
import tomllib
from pathlib import Path


def read_toml(path):
    return tomllib.loads(path.read_text())


def check(root: Path, tag: str | None = None, publish: bool = False):
    release = read_toml(root / "release.toml")
    declared = release["tag"]
    match = re.fullmatch(r"v(0\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*))-alpha\.([1-9][0-9]*)", declared)
    if not match or (tag is not None and tag != declared):
        raise ValueError(f"Expected the declared alpha tag {declared!r}; received {tag!r}")
    python_version = f"{match[1]}a{match[2]}"
    rust_version = declared[1:]
    projects = [root / "pyproject.toml", *sorted((root / "packages").glob("*/pyproject.toml"))]
    if len(projects) != 5:
        raise ValueError("Source release must contain the workspace and all four Python packages")
    for path in projects:
        if read_toml(path)["project"]["version"] != python_version:
            raise ValueError(f"Version mismatch: {path}")
        if path.parent == root:
            continue
        module = read_toml(path)["project"]["name"].replace("-", "_")
        tree = ast.parse((path.parent / "src" / module / "__init__.py").read_text())
        versions = [
            ast.literal_eval(node.value)
            for node in tree.body
            if isinstance(node, ast.Assign)
            and any(isinstance(target, ast.Name) and target.id == "__version__" for target in node.targets)
        ]
        if versions != [python_version]:
            raise ValueError(f"Runtime version mismatch: {module}")
    locked = {p["name"]: p["version"] for p in read_toml(root / "uv.lock")["package"]}
    for path in projects:
        if locked.get(read_toml(path)["project"]["name"]) != python_version:
            raise ValueError(f"uv.lock version mismatch: {path}")
    if read_toml(root / "tui/Cargo.toml")["package"]["version"] != rust_version:
        raise ValueError("Cargo.toml version mismatch")
    cargo = {p["name"]: p["version"] for p in read_toml(root / "tui/Cargo.lock")["package"]}
    if cargo.get("tally-tui") != rust_version:
        raise ValueError("Cargo.lock version mismatch")
    for path in [
        "flake.nix",
        "flake.lock",
        "nix/module.nix",
        "nix/test.nix",
        "deploy/NIXOS.md",
        "deploy/install.sh",
        "deploy/write_manifest.py",
        "deploy/check_mcp.py",
        "packages/tally-server/src/tally_server/ui/templates/login.html",
        "packages/tally-server/src/tally_server/ui/static/tally.css",
        "packages/tally-agent/src/tally_agent/prompts/ollama__gemma4-e4b-it-qat.json",
        f"docs/releases/{declared}.md",
    ]:
        if not (root / path).is_file():
            raise ValueError(f"Source release is missing {path}")
    if publish and release.get("publication_ready") is not True:
        raise ValueError("Publication blocked: resolve the release-note gates and review publication_ready first")
    notes = (root / f"docs/releases/{declared}.md").read_text()
    if publish and re.search(r"(?im)^##\s+Publication gates\b", notes):
        raise ValueError("Publication blocked: candidate notes still contain Publication gates")
    return declared


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--tag")
    parser.add_argument("--publish", action="store_true")
    args = parser.parse_args()
    print(check(args.root, args.tag, args.publish))
