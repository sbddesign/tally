"""Draw tally's favicon and render every size the web UI links to.

The mark is a five-bar tally gate (four strokes and the diagonal that closes the count) in white on a Ledger Green
tile: the product's name, drawn in the icon sprite's grammar (round caps, one stroke weight, a 24-unit feel on a
32-unit grid). The geometry lives here once. The bars sit on odd coordinates of the 32-unit grid so that at 16px they
land on whole pixels and stay crisp; the large sizes use a heavier stroke, the way a typeface has optical sizes.

Outputs (all under tally_server/ui/static/):
  favicon.svg             the tab icon: scalable, rounded tile, stroke tuned for 16-32px
  favicon.ico             16 + 32px rasters of the same file, for Safari and anything that ignores SVG icons
  apple-touch-icon.png    180px, full-bleed (iOS rounds the corners itself), heavier stroke
  icon-192.png, icon-512.png            rounded tile for the web manifest ("any")
  icon-maskable-512.png   full-bleed for the web manifest ("maskable"); the glyph sits inside the safe zone

Needs rsvg-convert (librsvg) and magick (ImageMagick 7) on PATH:  make icons
"""

from __future__ import annotations

import subprocess
import sys
import tempfile
from pathlib import Path

STATIC = Path(__file__).resolve().parents[1] / "src" / "tally_server" / "ui" / "static"

GREEN = "#157a5b"  # --accent (Ledger Green) in tally.css
GRID = 32
RADIUS = 7  # 22% of the tile, the same rounded-but-not-bubbly language as the app's controls
BARS = (7, 13, 19, 25)  # odd coordinates: whole pixels at 16px
BAR_TOP, BAR_BOTTOM = 9, 23
SLASH = ((5, 23.5), (27, 8.5))  # lower-left to upper-right, through all four bars
STROKE_SMALL = 2.2  # 16-32px: 1.1px bars at 16px, crisp
STROKE_LARGE = 2.8  # 180px and up: fuller, closer to the icon sprite's weight

PROVENANCE = "Rendered from tally's favicon geometry by packages/tally-server/scripts/favicons.py (rsvg-convert)."


def svg(stroke: float, rounded: bool, *, maskable: bool = False) -> str:
    rx = RADIUS if rounded else 0
    bars = "".join(f"M{x} {BAR_TOP}v{BAR_BOTTOM - BAR_TOP}" for x in BARS)
    (x1, y1), (x2, y2) = SLASH
    # Android may crop to the central circle (radius 40% of the tile). Include round stroke caps in that bound.
    transform = ' transform="translate(3.2 3.2) scale(0.8)"' if maskable else ""
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {GRID} {GRID}">\n'
        f'  <rect width="{GRID}" height="{GRID}" rx="{rx}" fill="{GREEN}"/>\n'
        f'  <g{transform} fill="none" stroke="#fff" stroke-width="{stroke}" stroke-linecap="round" stroke-linejoin="round">\n'
        f'    <path d="{bars}"/>\n'
        f'    <path d="M{x1} {y1} {x2} {y2}"/>\n'
        "  </g>\n"
        "</svg>\n"
    )


def render(source: Path, size: int, out: Path) -> None:
    raw = out.with_suffix(".raw.png")
    subprocess.run(["rsvg-convert", "-w", str(size), "-h", str(size), str(source), "-o", str(raw)], check=True)
    # Keep the provenance in the file itself and drop the timestamps so a re-run is byte-identical.
    subprocess.run(
        [
            "magick",
            str(raw),
            "-define",
            "png:exclude-chunks=date,time",
            "-define",
            "png:compression-level=9",
            "-set",
            "comment",
            PROVENANCE,
            "-set",
            "impeccable:prompt",
            PROVENANCE,
            str(out),
        ],
        check=True,
    )
    raw.unlink()


def main() -> int:
    STATIC.mkdir(parents=True, exist_ok=True)
    tab = STATIC / "favicon.svg"
    tab.write_text(svg(STROKE_SMALL, rounded=True))

    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        large_rounded = work / "large-rounded.svg"
        large_rounded.write_text(svg(STROKE_LARGE, rounded=True))
        large_bleed = work / "large-bleed.svg"
        large_bleed.write_text(svg(STROKE_LARGE, rounded=False))
        maskable = work / "maskable.svg"
        maskable.write_text(svg(STROKE_LARGE, rounded=False, maskable=True))

        ico_layers = []
        for size in (16, 32):
            layer = work / f"favicon-{size}.png"
            render(tab, size, layer)
            ico_layers.append(str(layer))
        subprocess.run(["magick", *ico_layers, str(STATIC / "favicon.ico")], check=True)

        render(large_bleed, 180, STATIC / "apple-touch-icon.png")
        render(large_rounded, 192, STATIC / "icon-192.png")
        render(large_rounded, 512, STATIC / "icon-512.png")
        render(maskable, 512, STATIC / "icon-maskable-512.png")

    for name in sorted(p.name for p in STATIC.iterdir() if p.name.startswith(("favicon", "icon-", "apple-touch"))):
        print(f"wrote {name}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
