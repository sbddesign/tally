"""Export the already-built x86_64-linux Nix adapter and its complete runtime closure."""

import argparse
import gzip
import hashlib
import json
import re
import shutil
import subprocess
from pathlib import Path

from check_release import check


def build(root: Path, package: Path, output: Path, revision: str):
    tag = check(root)
    if not re.fullmatch(r"[0-9a-f]{40}", revision):
        raise ValueError("revision must be the exact 40-character source commit")
    system = subprocess.check_output(
        ["nix", "eval", "--impure", "--raw", "--expr", "builtins.currentSystem"], text=True
    )
    if system != "x86_64-linux":
        raise ValueError("Prebuilt MCP delivery currently supports x86_64-linux only")
    package = package.resolve(strict=True)
    if not re.fullmatch(r"/nix/store/[0-9a-z]{32}-tally-agent", str(package)):
        raise ValueError("expected the built tally-agent store output")
    expected = tag.removeprefix("v").replace("-alpha.", "a")
    actual = subprocess.check_output([str(package / "bin/tally-agent"), "--version"], text=True).strip()
    if actual != f"tally-agent {expected}":
        raise ValueError(f"Adapter version differs from release: {actual}")
    output.mkdir(parents=True, exist_ok=False)
    archive = output / f"tally-mcp-{tag}-{system}.nar.gz"
    paths = subprocess.check_output(["nix-store", "--query", "--requisites", str(package)], text=True).splitlines()
    # Export topologically orders the closure; it contains runtime outputs, not build derivations.
    with subprocess.Popen(["nix-store", "--export", *paths], stdout=subprocess.PIPE) as process:
        with archive.open("wb") as raw, gzip.GzipFile(filename="", fileobj=raw, mode="wb", mtime=0) as compressed:
            shutil.copyfileobj(process.stdout, compressed)
        if process.wait():
            raise RuntimeError("nix-store export failed")
    (output / "mcp-store-path").write_text(str(package) + "\n")
    (output / "release-tag").write_text(tag + "\n")
    (output / "mcp-release.json").write_text(
        json.dumps(
            {
                "tag": tag,
                "revision": revision,
                "system": system,
                "store_path": str(package),
                "archive": archive.name,
                "runtime_paths": len(paths),
            },
            indent=2,
        )
        + "\n"
    )
    shutil.copy2(root / "deploy/install-mcp-nix.sh", output / "install-mcp-nix.sh")
    checksums = []
    for path in sorted(output.iterdir()):
        with path.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        checksums.append(f"{digest}  {path.name}\n")
    (output / "SHA256SUMS").write_text("".join(checksums))
    print(json.dumps({"tag": tag, "revision": revision, "archive_bytes": archive.stat().st_size}))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--package", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--revision", required=True)
    args = parser.parse_args()
    build(Path(__file__).resolve().parents[1], args.package, args.output, args.revision)
